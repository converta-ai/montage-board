"""Ключи агентов. Хранятся в .env одной строкой:

    AGENT_KEYS=claude-code:mbk_...;grokbot:mbk_...

Изменения .env подхватываются без перезапуска (по времени изменения файла).
Из консоли:

    python -m app.keys list
    python -m app.keys create claude-code
    python -m app.keys revoke claude-code
"""

from __future__ import annotations

import hmac
import os
import re
import secrets
import stat
import sys
import threading
from pathlib import Path
from tempfile import mkstemp

from dotenv import dotenv_values

from .config import settings

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
KEY_PREFIX = "mbk_"
RESERVED_NAMES = {"system", "admin", "human"}


def set_env_value(env_file: Path, name: str, value: str) -> None:
    """Заменяет (или добавляет) строку NAME=value в .env, остальное не трогает."""
    try:
        with env_file.open(encoding="utf-8") as current:
            mode = stat.S_IMODE(os.fstat(current.fileno()).st_mode)
            lines = current.read().splitlines()
    except FileNotFoundError:
        mode, lines = 0o600, []
    pattern = re.compile(rf"^\s*{re.escape(name)}\s*=")
    new_line = f"{name}={value}"
    for i, line in enumerate(lines):
        if pattern.match(line):
            lines[i] = new_line
            break
    else:
        lines.append(new_line)
    fd, temp_name = mkstemp(dir=env_file.parent, prefix=f"{env_file.name}.")
    tmp = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as temporary:
            temporary.write("\n".join(lines) + "\n")
        tmp.chmod(mode)
        os.replace(tmp, env_file)
    finally:
        tmp.unlink(missing_ok=True)


def parse_keys(raw: str) -> dict[str, str]:
    keys: dict[str, str] = {}
    for part in (raw or "").split(";"):
        name, _, key = part.strip().partition(":")
        if name.strip() and key.strip():
            keys[name.strip()] = key.strip()
    return keys


def mask(key: str) -> str:
    return f"{key[:8]}…{key[-4:]}" if len(key) > 14 else "…"


class AgentKeys:
    def __init__(self, env_file: Path):
        self.env_file = env_file
        self._lock = threading.Lock()
        self._mtime: int | None = None
        self._keys: dict[str, str] = {}

    def _reload(self) -> None:
        try:
            mtime = self.env_file.stat().st_mtime_ns
        except FileNotFoundError:
            mtime = None
        if mtime is not None and mtime == self._mtime:
            return
        raw = dotenv_values(self.env_file).get("AGENT_KEYS") if mtime is not None else ""
        self._keys = parse_keys(raw or "")
        self._mtime = mtime

    def all(self) -> dict[str, str]:
        with self._lock:
            self._reload()
            return dict(self._keys)

    def lookup(self, key: str) -> str | None:
        """Имя агента по ключу или None. Сравнение за постоянное время."""
        found = None
        for name, known in self.all().items():
            if hmac.compare_digest(known.encode(), key.encode()):
                found = name
        return found

    def create(self, name: str) -> str:
        name = name.strip().lower()
        if not NAME_RE.match(name) or name in RESERVED_NAMES:
            raise ValueError(
                "Имя агента: латиница в нижнем регистре, цифры и «-», от 2 до 32 знаков "
                "(например claude-code, grokbot)."
            )
        with self._lock:
            self._reload()
            if name in self._keys:
                raise ValueError(f"Агент «{name}» уже есть. Отзовите старый ключ, чтобы выдать новый.")
            key = KEY_PREFIX + secrets.token_urlsafe(24)
            keys = {**self._keys, name: key}
            set_env_value(self.env_file, "AGENT_KEYS", ";".join(f"{n}:{k}" for n, k in keys.items()))
            self._mtime = None
            return key

    def revoke(self, name: str) -> bool:
        with self._lock:
            self._reload()
            if name not in self._keys:
                return False
            keys = {n: k for n, k in self._keys.items() if n != name}
            set_env_value(self.env_file, "AGENT_KEYS", ";".join(f"{n}:{k}" for n, k in keys.items()))
            self._mtime = None
            return True


agent_keys = AgentKeys(settings.env_file)


def _cli(argv: list[str]) -> int:
    usage = "Использование: python -m app.keys list | create <имя> | revoke <имя>"
    if not argv:
        print(usage)
        return 1
    cmd, args = argv[0], argv[1:]
    if cmd == "list":
        keys = agent_keys.all()
        if not keys:
            print("Ключей пока нет.")
        for name, key in keys.items():
            print(f"{name:20} {mask(key)}")
        return 0
    if cmd == "create" and len(args) == 1:
        try:
            key = agent_keys.create(args[0])
        except ValueError as e:
            print(e, file=sys.stderr)
            return 1
        print(f"Агент: {args[0].lower()}\nКлюч:  {key}\nСохраните ключ: он показывается один раз (хранится в .env).")
        return 0
    if cmd == "revoke" and len(args) == 1:
        if agent_keys.revoke(args[0]):
            print(f"Ключ агента «{args[0]}» отозван.")
            return 0
        print(f"Агента «{args[0]}» нет.", file=sys.stderr)
        return 1
    print(usage)
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))

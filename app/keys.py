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
from dataclasses import dataclass
from pathlib import Path
from tempfile import mkstemp

from dotenv import dotenv_values

from .config import settings
from .console import configure_utf8

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
KEY_PREFIX = "mbk_"
RESERVED_NAMES = {"system", "admin", "human"}
ROLES = ("read", "comment", "generate", "admin")
LEGACY_ROLE = "generate-legacy"


@dataclass(frozen=True)
class Credential:
    key: str
    role: str
    legacy: bool


def set_env_value(env_file: Path, name: str, value: str) -> None:
    set_env_values(env_file, {name: value})


def set_env_values(env_file: Path, values: dict[str, str]) -> None:
    """Обновляет несколько переменных одной атомарной заменой файла .env."""
    try:
        with env_file.open(encoding="utf-8") as current:
            mode = stat.S_IMODE(os.fstat(current.fileno()).st_mode)
            lines = current.read().splitlines()
    except FileNotFoundError:
        mode, lines = 0o600, []
    for name, value in values.items():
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
    def __init__(self, env_file: Path, protected_file: Path | None = None):
        self.env_file = env_file
        self.protected_file = protected_file
        self._lock = threading.Lock()
        self._stamp: tuple[int, int, int] | None = None
        self._keys: dict[str, str] = {}
        self._roles: dict[str, str] = {}

    def _reload(self) -> None:
        try:
            status = (self.protected_file or self.env_file).stat()
            stamp = (status.st_ino, status.st_mtime_ns, status.st_size)
        except FileNotFoundError:
            stamp = None
        if stamp is not None and stamp == self._stamp:
            return
        if self.protected_file:
            from . import desktop_secrets

            values = desktop_secrets.read(self.protected_file)
        else:
            values = dotenv_values(self.env_file, interpolate=False, encoding="utf-8") if stamp is not None else {}
        self._keys = parse_keys(values.get("AGENT_KEYS") or "")
        self._roles = parse_keys(values.get("AGENT_ROLES") or "")
        self._stamp = stamp

    def _write(self, keys: dict[str, str], roles: dict[str, str]) -> None:
        values = {
            "AGENT_KEYS": ";".join(f"{n}:{k}" for n, k in keys.items()),
            "AGENT_ROLES": ";".join(f"{n}:{role}" for n, role in roles.items()),
        }
        if self.protected_file:
            from . import desktop_secrets

            desktop_secrets.write(self.protected_file, values)
        else:
            set_env_values(self.env_file, values)
        self._stamp = None

    def entries(self) -> dict[str, Credential]:
        with self._lock:
            self._reload()
            entries = {}
            for name, key in self._keys.items():
                role = self._roles.get(name, LEGACY_ROLE)
                legacy = role == LEGACY_ROLE
                access = "generate" if legacy else (role if role in ROLES else "read")
                entries[name] = Credential(key, access, legacy)
            return entries

    def all(self) -> dict[str, str]:
        return {name: entry.key for name, entry in self.entries().items()}

    def authenticate(self, key: str) -> tuple[str, Credential] | None:
        found = None
        for name, entry in self.entries().items():
            if hmac.compare_digest(entry.key.encode(), key.encode()):
                found = (name, entry)
        return found

    def lookup(self, key: str) -> str | None:
        found = self.authenticate(key)
        return found[0] if found else None

    def adopt_legacy(self) -> list[str]:
        """Явно записывает уровень имеющихся ключей, оставляя прежние операции доступными."""
        with self._lock:
            self._reload()
            missing = sorted(self._keys.keys() - self._roles.keys())
            if missing:
                self._write(self._keys, {**self._roles, **dict.fromkeys(missing, LEGACY_ROLE)})
            return missing

    def create(self, name: str, role: str | None = None) -> str:
        name = name.strip().lower()
        if not NAME_RE.match(name) or name in RESERVED_NAMES:
            raise ValueError("Имя агента: латиница в нижнем регистре, цифры и «-», от 2 до 32 знаков.")
        if role is not None and role not in ROLES:
            raise ValueError("Неизвестный уровень доступа.")
        with self._lock:
            self._reload()
            if name in self._keys:
                raise ValueError(f"Агент «{name}» уже есть. Отзовите старый ключ, чтобы выдать новый.")
            key = KEY_PREFIX + secrets.token_urlsafe(24)
            self._write({**self._keys, name: key}, {**self._roles, name: role or LEGACY_ROLE})
            return key

    def set_role(self, name: str, role: str) -> bool:
        if role not in ROLES:
            raise ValueError("Неизвестный уровень доступа.")
        with self._lock:
            self._reload()
            if name not in self._keys:
                return False
            if self._roles.get(name) != role:
                self._write(self._keys, {**self._roles, name: role})
            return True

    def revoke(self, name: str) -> bool:
        with self._lock:
            self._reload()
            if name not in self._keys:
                return False
            self._write({n: k for n, k in self._keys.items() if n != name},
                        {n: role for n, role in self._roles.items() if n != name})
            return True


agent_keys = AgentKeys(settings.env_file, settings.desktop_home / "agents.dpapi" if settings.desktop_home else None)


def _cli(argv: list[str]) -> int:
    configure_utf8()
    usage = "Использование: python -m app.keys list | create <имя> [read|comment|generate|admin] | revoke <имя>"
    if not argv:
        print(usage)
        return 1
    cmd, args = argv[0], argv[1:]
    if cmd == "list":
        keys = agent_keys.entries()
        if not keys:
            print("Ключей пока нет.")
        for name, entry in keys.items():
            print(f"{name:20} {mask(entry.key):15} {entry.role}" + (" (ранее выдан)" if entry.legacy else ""))
        return 0
    if cmd == "create" and len(args) in (1, 2):
        try:
            key = agent_keys.create(args[0], args[1] if len(args) == 2 else "read")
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

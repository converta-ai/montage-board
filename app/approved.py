"""Папка approved\\ — принятые фрагменты с номером порядка: 010_A2.mp4, 020_P2.mp4…

Папку ведёт сервис: при «Принято» фрагмент кладётся сюда, при перестановке строк
файлы переименовываются под новый порядок, при снятии «Принято» — убираются.
Оригиналы в clips\\ не трогаются никогда.

По умолчанию (APPROVED_MODE=hardlink) вместо копии создаётся жёсткая ссылка:
для Проводника и CapCut это обычный файл, но место на диске он не занимает.
APPROVED_MODE=copy — настоящая копия.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import settings
from .errors import ApiError
from .repo import project_dir


def _number_width(count: int) -> int:
    return max(3, len(str(count * 10)))


def _place(src: Path, dst: Path) -> None:
    if dst.exists():
        dst.unlink()
    if settings.approved_mode == "hardlink":
        try:
            os.link(src, dst)
            return
        except OSError:
            pass  # другой диск или ФС без ссылок — копируем
    shutil.copy2(src, dst)


@contextmanager
def rollback_approved():
    """Сохраняет заменяемые экспортные файлы до фиксации транзакции."""
    with ExitStack() as temporary, ExitStack() as undo:
        backups: dict[Path, Path] = {}
        seen: set[Path] = set()

        def remember(path: Path) -> None:
            if path in seen:
                return
            seen.add(path)
            if not path.exists():
                undo.callback(path.unlink, missing_ok=True)
                return
            if path.parent not in backups:
                backups[path.parent] = Path(temporary.enter_context(
                    TemporaryDirectory(prefix=".rollback-", dir=path.parent),
                ))
            backup = backups[path.parent] / path.name
            try:
                os.link(path, backup)
            except OSError:
                shutil.copy2(path, backup)
            undo.callback(os.replace, backup, path)

        yield remember
        undo.pop_all()


def sync_approved(conn: sqlite3.Connection, project_id: int, *, shot_ids: set[int] | None = None,
                  before_write: Callable[[Path], None] | None = None) -> None:
    """Приводит approved\\ в соответствие с таблицей. Вызывается внутри транзакции."""
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    root = project_dir(project)
    adir = root / "approved"
    rows = conn.execute(
        "SELECT id, code, position, status, clip_id, approved_path, approved_file_id, deleted_at "
        "FROM shots WHERE project_id = ? AND (deleted_at IS NULL OR approved_path IS NOT NULL)",
        (project_id,),
    ).fetchall()
    width = _number_width(sum(r["deleted_at"] is None for r in rows))
    if shot_ids is not None:
        rows = [r for r in rows if r["id"] in shot_ids]
    active = [r for r in rows if r["deleted_at"] is None]

    def remember(*paths: Path) -> None:
        if before_write is not None:
            for path in paths:
                before_write(path)

    clip_ids = [r["clip_id"] for r in active if r["status"] == "accepted" and r["clip_id"]]
    clips = {}
    if clip_ids:
        clips = {
            f["id"]: f for f in conn.execute(
                f"SELECT id, path FROM files WHERE id IN ({','.join('?' * len(clip_ids))})", clip_ids
            )
        }

    desired: dict[int, tuple[str, int]] = {}
    for r in active:
        if r["status"] == "accepted" and r["clip_id"] in clips:
            ext = Path(clips[r["clip_id"]]["path"]).suffix.lower()
            desired[r["id"]] = (f"approved/{r['position'] * 10:0{width}d}_{r['code']}{ext}", r["clip_id"])

    try:
        adir.mkdir(parents=True, exist_ok=True)

        # 1. Лишнее удалить, переименования отложить во временные имена
        #    (иначе при обмене местами 010↔020 один файл затрёт другой).
        staged: dict[int, Path] = {}
        for r in rows:
            cur = r["approved_path"]
            if cur is None:
                continue
            want = desired.get(r["id"])
            cur_abs = root / cur
            if want and want == (cur, r["approved_file_id"]) and cur_abs.exists():
                continue
            if want and want[1] == r["approved_file_id"] and cur_abs.exists():
                tmp = adir / f".moving_{r['id']}{cur_abs.suffix}"
                remember(cur_abs, tmp)
                os.replace(cur_abs, tmp)
                staged[r["id"]] = tmp
            elif cur_abs.exists():
                remember(cur_abs)
                cur_abs.unlink()  # наша копия/ссылка; оригинал в clips\ остаётся

        # 2. Разложить по местам.
        for r in rows:
            want = desired.get(r["id"])
            if want is None:
                if r["approved_path"] is not None:
                    conn.execute("UPDATE shots SET approved_path = NULL, approved_file_id = NULL WHERE id = ?",
                                 (r["id"],))
                continue
            rel, clip_id = want
            dst = root / rel
            if r["id"] not in staged and (r["approved_path"], r["approved_file_id"]) == want and dst.exists():
                continue
            remember(dst)
            if r["id"] in staged:
                if dst.exists():
                    dst.unlink()
                os.replace(staged[r["id"]], dst)
            else:
                _place(root / clips[clip_id]["path"], dst)
            conn.execute("UPDATE shots SET approved_path = ?, approved_file_id = ? WHERE id = ?",
                         (rel, clip_id, r["id"]))
    except OSError as e:
        raise ApiError(507, "approved_write_failed", f"Не удалось обновить папку approved\\: {e}.",
                       "Проверьте свободное место на диске и что файлы в approved\\ не открыты в другой программе.") from e

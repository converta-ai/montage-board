"""Очистка шотов из интерфейса и хранение перемещённых файлов 30 дней."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, PositiveInt
from starlette.concurrency import run_in_threadpool

from . import db, files, journal, media, prompt_history
from .auth import Actor, get_actor, require_human
from .config import settings
from .errors import ApiError
from .repo import FILE_COLS, get_project, get_selected_shots, project_dir

router = APIRouter(include_in_schema=False)
log = logging.getLogger(__name__)

FRAME_SLOTS = ("first_frame", "last_frame")
ACTIONS = {"frames": "clear_frames", "prompts": "clear_prompts", "all": "clear_all"}
RETENTION = timedelta(days=30)


class ClearIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["frames", "prompts", "all"]
    shot_ids: list[PositiveInt] = Field(min_length=1)


def _trash_root() -> Path:
    # Keep media moves on the projects volume, even with SQLite on the system drive.
    if settings.desktop_home:
        return settings.projects_root / "_montage-trash"
    return settings.data_dir / "trash"


def _sync_dir(path: Path) -> None:
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _source(root: Path, path: str) -> Path:
    src = root / path
    if not src.is_relative_to(root) or src.resolve() != src or src == root:
        raise OSError(f"Недопустимый исходный путь: {path}")
    return src


def _asset(root: Path, shot, slot: str, path: str, name: str, *, file_id: int, version: int | None,
           current: bool) -> dict:
    src = _source(root, path)
    try:
        src.stat()
    except FileNotFoundError:
        missing = True
    else:
        if not src.is_file():
            raise OSError(f"Вместо файла найден другой объект: {path}")
        missing = False
    return {
        "shot_id": shot["id"], "shot_code": shot["code"], "slot": slot, "original_path": path,
        "trash_name": name, "file_id": file_id, "version": version, "was_current": current, "missing": missing,
    }


def _assets(conn, project_id: int, root: Path, shots: dict, slots: tuple[str, ...]) -> list[dict]:
    # Чужой шот может ссылаться на тот же путь в старых импортированных данных.
    rows = conn.execute(
        "SELECT f.* FROM files f JOIN shots s ON s.id = f.shot_id "
        "WHERE s.project_id = ? AND f.deleted_at IS NULL", (project_id,),
    ).fetchall()
    selected = [f for f in rows if f["shot_id"] in shots and f["kind"] in slots]
    paths = {f["path"] for f in rows if f["shot_id"] not in shots or f["kind"] not in slots}
    assets = []
    names: dict[str, str] = {}
    for f in selected:
        path, slot = f["path"], f["kind"]
        if path in paths:
            raise ApiError(409, "shared_media_path", f"Файл «{path}» также используется вне выбранных слотов.",
                           "Проверьте ссылки на файл в шотах проекта.")
        shot = shots[f["shot_id"]]
        name = names.setdefault(path, f"{f['id']}_{Path(path).name}")
        assets.append(_asset(root, shot, slot, path, name, file_id=f["id"],
                             version=f["version"], current=shot[FILE_COLS[slot]] == f["id"]))
    if "clip" in slots:
        for shot in shots.values():
            if path := shot["approved_path"]:
                assets.append(_asset(root, shot, "approved", path, f"approved_{shot['id']}_{Path(path).name}",
                                     file_id=shot["approved_file_id"], version=None, current=True))
    return assets


def _write_manifest(batch: Path, manifest: dict) -> None:
    batch.mkdir(parents=True, mode=0o700)
    temp = batch / "manifest.tmp"
    with temp.open("w", encoding="utf-8") as out:
        json.dump(manifest, out, ensure_ascii=False, indent=2)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(batch / "manifest.json")
    for directory in (batch, batch.parent, batch.parent.parent, settings.data_dir):
        _sync_dir(directory)


def _move_assets(root: Path, batch: Path, assets: list[dict]) -> None:
    moved = set()
    for a in assets:
        src = _source(root, a["original_path"])
        if not a["missing"] and src not in moved:
            src.rename(batch / a["trash_name"])
            moved.add(src)
    for directory in {p.parent for p in moved} | {batch}:
        _sync_dir(directory)


def _maintain_batch(conn: sqlite3.Connection, batch: Path, now: datetime) -> None:
    """Незавершённая транзакция возвращается на место, завершённая ждёт срока хранения."""
    manifest_path = batch / "manifest.json"
    if not manifest_path.exists():
        # Перезапуск до записи манифеста: перемещение ещё не начиналось.
        (batch / "manifest.tmp").unlink(missing_ok=True)
        batch.rmdir()
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assets = manifest["files"]
    root = _source(settings.projects_root, manifest["project_folder"])
    marker = manifest["journal_id"]
    committed = conn.execute(
        "SELECT 1 FROM journal WHERE id = ? AND project_id = ? AND json_extract(new_value, '$.trash_batch') = ?",
        (marker, manifest["project_id"], batch.name),
    ).fetchone()
    if committed and now < datetime.fromisoformat(manifest["expires_at"]):
        return

    for a in assets:
        dst = _source(batch, a["trash_name"])
        if committed:
            dst.unlink(missing_ok=True)
            if a["slot"] != "approved":
                for size in ("s", "m"):
                    media.thumb_path(a["file_id"], size).unlink(missing_ok=True)
        elif dst.is_file():
            src = _source(root, a["original_path"])
            if src.exists():
                raise OSError(f"Исходный путь занят: {src}")
            dst.rename(src)
            _sync_dir(src.parent)
    _sync_dir(batch)
    manifest_path.unlink()
    batch.rmdir()
    _sync_dir(batch.parent)


def maintain_trash() -> None:
    conn = db.connect()
    try:
        now = datetime.now(UTC)
        for batch in _trash_root().glob("*/*"):
            if not batch.is_dir() or len(batch.name) != 32 or any(c not in "0123456789abcdef" for c in batch.name):
                continue
            try:
                with db.tx(conn):
                    if batch.exists():
                        _maintain_batch(conn, batch, now)
            except (OSError, ValueError, KeyError, sqlite3.Error):
                log.exception("Не удалось обработать корзину %s", batch)
    finally:
        conn.close()


async def maintain_periodically() -> None:
    while True:
        await asyncio.sleep(3600)
        await run_in_threadpool(maintain_trash)


def _clear(conn: sqlite3.Connection, actor: Actor, project_id: int, body: ClearIn) -> dict:
    batch = None
    assets = []
    try:
        with db.tx(conn):
            project = get_project(conn, project_id)
            shots = {s["id"]: s for s in get_selected_shots(conn, project_id, body.shot_ids)}

            slots = {"frames": FRAME_SLOTS, "prompts": (), "all": tuple(FILE_COLS)}[body.action]
            if slots:
                root = _source(settings.projects_root, project["folder"])
                assets = _assets(conn, project_id, root, shots, slots)
                if assets:
                    batch = _trash_root() / str(project_id) / uuid4().hex
            ts = db.now()
            if batch:
                conn.executemany(
                    "UPDATE files SET deleted_at = ?, trash_batch = ? WHERE id = ?",
                    [(ts, batch.name, a["file_id"]) for a in assets if a["slot"] != "approved"],
                )
            cleared_columns = [FILE_COLS[slot] for slot in slots]
            if "clip" in slots:
                cleared_columns += ["approved_path", "approved_file_id"]

            for shot in shots.values():
                if "first_frame" in slots:
                    files.note_first_change(conn, shot, None)
                if body.action != "frames":
                    prompt_history.clear_shot_prompts(conn, actor, shot)
                fields = [*(f"{col} = NULL" for col in cleared_columns), "updated_at = ?", "updated_by = ?"]
                conn.execute(f"UPDATE shots SET {', '.join(fields)} WHERE id = ?", (ts, actor.name, shot["id"]))
                marker = journal.log(conn, actor, ACTIONS[body.action], project_id=project_id, shot_id=shot["id"],
                                     new={"trash_batch": batch.name} if batch else None)
            if batch:
                _write_manifest(batch, {
                    "project_id": project_id, "project_folder": project["folder"], "journal_id": marker,
                    "cleared_by": actor.name, "cleared_at": ts,
                    "expires_at": (datetime.fromisoformat(ts) + RETENTION).isoformat(), "files": assets,
                })
                _move_assets(root, batch, assets)
    except BaseException as exc:
        if batch and batch.exists():
            try:
                with db.tx(conn):
                    _maintain_batch(conn, batch, datetime.now(UTC))
            except (OSError, sqlite3.Error):
                log.exception("Не удалось вернуть файлы из %s", batch)
        if isinstance(exc, OSError):
            log.exception("Не удалось переместить файлы шотов в корзину")
            raise ApiError(507, "trash_write_failed", "Не удалось переместить файлы в корзину проекта.",
                           "Проверьте папку проекта и доступ к диску, затем повторите.") from exc
        raise

    return {"count": len(shots), "missing_files": [a["original_path"] for a in assets if a["missing"]]}


@router.post("/p/{project_id}/clear-shots")
def clear_shots(project_id: int, body: ClearIn, actor: Actor = Depends(get_actor),
                conn: sqlite3.Connection = Depends(db.get_db)) -> dict:
    require_human(actor, "Массовая очистка шотов")
    return _clear(conn, actor, project_id, body)

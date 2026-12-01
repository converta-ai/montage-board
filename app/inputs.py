"""Вводные файлы проекта (_inputs\\): озвучка, сценарий, референсы.

В шапке хранится только путь к файлу внутри папки проекта, например
_inputs/Refs/P2_pat_dry.jpg — сам файл не копируется второй раз.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.datastructures import UploadFile

from . import db, journal
from .auth import Actor, get_actor, require_board_admin
from .config import settings
from .errors import ApiError
from .files import CHUNK, _check_space, _too_big
from .repo import get_project, project_dir

KIND_BY_EXT = {
    "audio": (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"),
    "image": (".jpg", ".jpeg", ".png", ".webp", ".gif"),
    "video": (".mp4", ".mov", ".webm", ".m4v"),
    "document": (".pdf", ".docx", ".doc", ".txt", ".md", ".rtf", ".odt"),
}
MAX_LISTED = 2000


def file_kind(name: str) -> str:
    ext = Path(name).suffix.lower()
    return next((kind for kind, exts in KIND_BY_EXT.items() if ext in exts), "other")


def project_path(proj_dir: Path, value: object, field: str) -> str | None:
    """Путь к файлу внутри папки проекта → 'папка/файл' (через /). Файл должен существовать."""
    if value in (None, ""):
        return None
    rel = str(value).replace("\\", "/").lstrip("/")
    while rel.startswith("./"):
        rel = rel[2:]
    root = proj_dir.resolve()
    full = (root / rel).resolve()
    if not full.is_relative_to(root) or not full.is_file():
        raise ApiError(400, "invalid_path", f"Файл «{value}» не найден в папке проекта.",
                       "Укажите путь относительно папки проекта (например _inputs/narration.mp3) "
                       "или загрузите файл: POST /api/projects/{id}/inputs.", field=field)
    return full.relative_to(root).as_posix()


def _safe_name(name: str | None) -> str:
    base = Path((name or "").replace("\\", "/")).name
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base).strip(" .")
    return base[:150] or "file"


def _sha256(fh) -> str:
    h = hashlib.sha256()
    while chunk := fh.read(CHUNK):
        h.update(chunk)
    return h.hexdigest()


def _item(root: Path, path: Path) -> dict:
    st = path.stat()
    rel = path.relative_to(root).as_posix()
    return {
        "path": rel,
        "name": path.name,
        "folder": Path(rel).parent.as_posix(),
        "size_bytes": st.st_size,
        "kind": file_kind(path.name),
        "modified_at": st.st_mtime,
    }


router = APIRouter(tags=["Вводные файлы"])


@router.get("/api/projects/{project_id}/inputs", summary="Файлы в _inputs проекта (озвучка, сценарий, референсы)")
def list_inputs(project_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    root = project_dir(get_project(conn, project_id))
    inputs = root / "_inputs"
    items = []
    if inputs.is_dir():
        for path in sorted(inputs.rglob("*")):
            if path.is_file() and not path.name.startswith(".") and not path.name.endswith(".part"):
                items.append(_item(root, path))
                if len(items) >= MAX_LISTED:
                    break
    return {"items": items, "count": len(items)}


def _store_input(project_id: int, upload: UploadFile, actor: Actor) -> dict:
    conn = db.connect()
    try:
        project = get_project(conn, project_id)
        root = project_dir(project)
        inputs = root / "_inputs"
        inputs.mkdir(parents=True, exist_ok=True)
        size = upload.size or 0
        if size > settings.max_upload_mb * 1024**2:
            raise _too_big()

        name = _safe_name(upload.filename)
        dest = inputs / name
        # Такой же файл уже лежит — не копируем второй раз.
        if dest.is_file() and dest.stat().st_size == size:
            with open(dest, "rb") as fh:
                same = _sha256(fh) == _sha256(upload.file)
            upload.file.seek(0)
            if same:
                return {**_item(root, dest), "reused": True}

        _check_space(inputs, size)
        stem, ext = Path(name).stem, Path(name).suffix
        n = 2
        while dest.exists():
            dest = inputs / f"{stem} ({n}){ext}"
            n += 1
        part = inputs / f".upload_{uuid.uuid4().hex}.part"
        try:
            with open(part, "wb") as out:
                while chunk := upload.file.read(CHUNK):
                    out.write(chunk)
            os.replace(part, dest)
        except OSError as e:
            raise ApiError(507, "disk_write_failed", f"Не удалось записать файл: {e}.",
                           "Проверьте свободное место на диске.") from e
        finally:
            part.unlink(missing_ok=True)

        rel = dest.relative_to(root).as_posix()
        journal.log(conn, actor, "input_upload", project_id=project_id, field="_inputs", new=rel)
        return {**_item(root, dest), "reused": False}
    finally:
        conn.close()


@router.post("/api/projects/{project_id}/inputs", status_code=201,
             summary="Загрузить вводный файл в _inputs (только владелец)",
             openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
                 "type": "object", "required": ["file"],
                 "properties": {"file": {"type": "string", "format": "binary"}}}}}}})
async def upload_input(project_id: int, request: Request, actor: Actor = Depends(get_actor)) -> dict:
    require_board_admin(actor, "Загружать вводные файлы проекта")
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise ApiError(415, "unsupported_content_type", "Нужен multipart/form-data с полем file.")
    form = await request.form()
    upload = form.get("file")
    if not isinstance(upload, UploadFile):
        raise ApiError(400, "file_missing", "В запросе нет файла.", "Передайте файл в поле file.")
    try:
        return await run_in_threadpool(_store_input, project_id, upload, actor)
    finally:
        await upload.close()


@router.get("/api/projects/{project_id}/raw/{path:path}", summary="Файл из папки проекта по пути (download=1 — скачать)")
def raw_file(project_id: int, path: str, download: bool = False, _actor: Actor = Depends(get_actor),
             conn=Depends(db.get_db)) -> FileResponse:
    root = project_dir(get_project(conn, project_id)).resolve()
    full = (root / path).resolve()
    if not full.is_relative_to(root) or not full.is_file() or full.name.startswith("."):
        raise ApiError(404, "file_missing_on_disk", f"Файла «{path}» нет в папке проекта.",
                       "Список вводных файлов: GET /api/projects/{id}/inputs.")
    return FileResponse(full, filename=full.name, content_disposition_type="attachment" if download else "inline")

"""Файлы шота: первый кадр, последний кадр, готовый фрагмент.

Имена ставит сервис: frames\\A2_first_v1.jpg, frames\\A2_last_v1.jpg, clips\\A2_v1.mp4.
Новая загрузка — всегда новая версия, старые файлы не затираются.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal
from urllib.parse import unquote, urlparse

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.datastructures import UploadFile

from . import db, journal, media, plans
from .approved import sync_approved
from .auth import Actor, get_actor, require_board_admin, require_human
from .config import settings
from .errors import KNOWN_FIELDS, ApiError, describe_validation_errors, invalid_request, not_found
from .repo import (
    FILE_COLS, chain_sources, ensure_agent_can_write, file_out, get_project, get_shot, project_dir,
)
from .statuses import label
from .system import GB, disk_status

KINDS = {
    "first_frame": ("frames", "{code}_first_v{v}", "первый кадр"),
    "last_frame": ("frames", "{code}_last_v{v}", "последний кадр"),
    "clip": ("clips", "{code}_v{v}", "видео"),
}
_KIND_ALIASES = {
    "first_frame": "first_frame", "first": "first_frame", "первыйкадр": "first_frame",
    "last_frame": "last_frame", "last": "last_frame", "последнийкадр": "last_frame",
    "clip": "clip", "video": "clip", "видео": "clip", "фрагмент": "clip",
}
IMAGE_EXT = (".jpg", ".png", ".webp")
VIDEO_EXT = (".mp4", ".mov", ".webm", ".m4v")
_EXT_ALIASES = {".jpeg": ".jpg", ".jpe": ".jpg"}
_MIME_EXT = {
    "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp",
    "video/mp4": ".mp4", "video/quicktime": ".mov", "video/webm": ".webm", "video/x-m4v": ".m4v",
}
DISK_RESERVE = 200 * 1024**2  # не заполнять диск до нуля
CHUNK = 1024 * 1024

# Когда агенту можно загружать файлы (Владельцу — всегда).
FRAME_STATUSES_AGENT = {"draft", "need_frames", "frames_ready"}
CLIP_STATUSES_AGENT = {"need_video", "video_ready"}


class FileFromSource(BaseModel):
    """Файл по ссылке (сервис скачает сам) или из папки проекта (например _inputs/…)."""
    model_config = ConfigDict(extra="forbid")
    kind: str
    url: str | None = None
    path: str | None = None


class ChainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_shot_id: int | None = None  # по умолчанию — шот из плана (chain_from)


KNOWN_FIELDS.update(FileFromSource.model_fields, ChainIn.model_fields)

# Файл версии не меняется никогда — браузер может держать его в кэше сколько угодно.
IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}


def _max_bytes() -> int:
    return settings.max_upload_mb * 1024**2


def normalize_kind(value: object) -> str:
    key = re.sub(r"[\s\-]", "", str(value or "").strip().lower())
    if key in _KIND_ALIASES:
        return _KIND_ALIASES[key]
    raise ApiError(400, "invalid_kind", f"Тип файла «{value}» не существует.",
                   "kind: first_frame (первый кадр), last_frame (последний кадр) или clip (видео).",
                   allowed=list(KINDS))


def pick_ext(kind: str, name: str | None, content_type: str | None) -> str:
    ext = _EXT_ALIASES.get(Path(name or "").suffix.lower(), Path(name or "").suffix.lower())
    if not ext and content_type:
        ext = _MIME_EXT.get(content_type.split(";")[0].strip().lower(), "")
    allowed = VIDEO_EXT if kind == "clip" else IMAGE_EXT
    if ext not in allowed:
        raise ApiError(415, "unsupported_file_type",
                       f"Файл «{name or 'без имени'}» не подходит как {KINDS[kind][2]}: нужен {', '.join(allowed)}.",
                       "Кадры — JPG, PNG или WebP; видео — MP4, MOV, WebM или M4V.")
    return ext


def check_upload_allowed(actor: Actor, shot, kind: str) -> None:
    if actor.is_human:
        return
    status, code = shot["status"], shot["code"]
    if kind == "clip":
        if status in CLIP_STATUSES_AGENT or (status == "rework" and shot["rework_target"] == "video"):
            return
        raise ApiError(403, "upload_not_allowed",
                       f"Видео для шота {code} загружать рано: кадры ещё не одобрены (статус «{label(status)}»).",
                       "Видео загружают в статусе «Нужно видео» — его ставит владелец после одобрения кадров. "
                       f"Шоты, готовые к анимации: GET /api/projects/{shot['project_id']}/shots?status=need_video")
    if status in FRAME_STATUSES_AGENT or (status == "rework" and shot["rework_target"] == "frames"):
        return
    raise ApiError(403, "upload_not_allowed",
                   f"Кадры шота {code} уже одобрены (статус «{label(status)}») — агент их не заменяет.",
                   f"Если кадры надо переделать, оставьте комментарий: POST /api/shots/{shot['id']}/comments — "
                   "Владелец вернёт шот на переделку.")


def _check_space(path: Path, need: int) -> None:
    free = shutil.disk_usage(path).free
    if free < need + DISK_RESERVE:
        raise ApiError(507, "disk_full",
                       f"На диске осталось {free / GB:.1f} ГБ — файл ({need / 1024**2:.0f} МБ) не поместится.",
                       "Освободите место на диске и повторите загрузку.")


def _too_big() -> ApiError:
    return ApiError(413, "file_too_large", f"Файл больше {settings.max_upload_mb} МБ.",
                    "Сожмите файл или попросите владельца увеличить MAX_UPLOAD_MB в .env.")


# ── Подготовка и запись ───────────────────────────────────────

def _prepare(shot_id: int, kind: str, actor: Actor) -> Path:
    """Проверки до приёма файла. Возвращает папку назначения (frames\\ или clips\\)."""
    conn = db.connect()
    try:
        shot = get_shot(conn, shot_id)
        project = get_project(conn, shot["project_id"])
        ensure_agent_can_write(actor, shot)
        check_upload_allowed(actor, shot, kind)
        target = project_dir(project) / KINDS[kind][0]
        target.mkdir(parents=True, exist_ok=True)
        return target
    finally:
        conn.close()


def _save_stream(src, part: Path, size_hint: int | None) -> int:
    if size_hint:
        if size_hint > _max_bytes():
            raise _too_big()
        _check_space(part.parent, size_hint)
    size = 0
    try:
        with open(part, "wb") as out:
            while chunk := src.read(CHUNK):
                size += len(chunk)
                if size > _max_bytes():
                    raise _too_big()
                out.write(chunk)
    except OSError as e:
        raise ApiError(507, "disk_write_failed", f"Не удалось записать файл: {e}.",
                       "Проверьте свободное место на диске.") from e
    return size


def note_first_change(conn, shot, new_first_id: int | None) -> None:
    """Первый кадр меняется: последний кадр и видео без данных о происхождении сделаны из прежнего кадра."""
    old = shot["first_frame_id"]
    if old is None or old == new_first_id:
        return
    conn.execute("UPDATE files SET based_on_first_id = ? WHERE shot_id = ? AND kind IN ('last_frame', 'clip') "
                 "AND based_on_first_id IS NULL", (old, shot["id"]))


def _commit_file(shot_id: int, kind: str, part: Path, original_name: str | None, source_url: str | None,
                 content_type: str | None, actor: Actor, *, chain_clip_id: int | None = None,
                 snapshot: dict | None = None, on_saved: Callable | None = None) -> dict:
    ext = pick_ext(kind, original_name, content_type)
    size = part.stat().st_size
    if size == 0:
        raise ApiError(400, "empty_file", "Файл пустой (0 байт).", "Проверьте файл или ссылку и повторите.")
    info = media.probe(part, kind)  # до транзакции: ffprobe может думать секунду

    conn = db.connect()
    written = None
    try:
        with db.tx(conn):
            shot = get_shot(conn, shot_id)
            project = get_project(conn, shot["project_id"])
            ensure_agent_can_write(actor, shot)  # повторно — под блокировкой базы
            check_upload_allowed(actor, shot, kind)
            proj = project_dir(project)
            subdir, pattern, _ = KINDS[kind]

            version = (conn.execute("SELECT MAX(version) FROM files WHERE shot_id = ? AND kind = ?",
                                    (shot_id, kind)).fetchone()[0] or 0) + 1
            while True:  # файл с таким именем уже лежит в папке (положили руками) — берём следующую версию
                rel = f"{subdir}/{pattern.format(code=shot['code'], v=version)}{ext}"
                if not (proj / rel).exists():
                    break
                version += 1
            os.replace(part, proj / rel)
            written = proj / rel

            ts = db.now()
            cur = conn.execute(
                "INSERT INTO files (shot_id, kind, version, path, original_name, source_url, size_bytes, media, "
                "based_on_first_id, based_on_last_id, chain_clip_id, created_at, created_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (shot_id, kind, version, rel, original_name, source_url, size,
                 json.dumps(info) if info else ("{}" if settings.ffprobe else None),
                 # из какого первого кадра сделан последний кадр или видео — чтобы заметить, что он устарел
                 (shot if snapshot is None else snapshot)["first_frame_id"] if kind != "first_frame" else None,
                 # видео сделано и по последнему кадру — только в режиме «первый + последний»
                 (shot if snapshot is None else snapshot)["last_frame_id"] if kind == "clip" and plans.active_video_stage(
                     plans.current_plan(conn, shot_id)) == "video_fl" else None,
                 chain_clip_id, ts, actor.name),
            )
            file_id = cur.lastrowid
            col = FILE_COLS[kind]
            current = snapshot is None or all(shot[field] == value for field, value in snapshot.items())
            if current and kind == "first_frame":
                note_first_change(conn, shot, file_id)
            previous = conn.execute("SELECT path FROM files WHERE id = ?", (shot[col],)).fetchone() if shot[col] else None
            if current:
                conn.execute(f"UPDATE shots SET {col} = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                             (file_id, ts, actor.name, shot_id))
            journal.log(conn, actor, "file", project_id=shot["project_id"], shot_id=shot_id, field=kind,
                        old=previous["path"] if previous else None, new={"version": version, "path": rel})
            if on_saved:
                on_saved(conn, file_id, current)
            if current and kind == "clip" and shot["status"] == "accepted":
                sync_approved(conn, shot["project_id"])

        written = None  # Транзакция и файл уже сохранены.
        row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
        out = file_out(row, proj, current=current, shot=get_shot(conn, shot_id), chain=chain_sources(conn, [row]))
        out["shot_id"] = shot_id
        out["warnings"] = media.warnings(info, kind, shot, project)
        disk = disk_status(proj, settings.disk_warn_gb)
        if disk["low"]:
            out["warnings"].append(f"На диске {disk['drive']} осталось {disk['free_bytes'] / GB:.1f} ГБ — "
                                   f"меньше порога {settings.disk_warn_gb:g} ГБ.")
        # Миниатюра для таблицы — сразу, чтобы строка показала её без ожидания.
        media.make_thumb(file_id, proj / rel, kind, "s", (info or {}).get("duration"))
        return out
    finally:
        if written is not None:
            written.unlink(missing_ok=True)
        conn.close()


# ── Скачивание по ссылке ──────────────────────────────────────

_transport: httpx.AsyncBaseTransport | None = None  # тесты подставляют свой


def _resolve(host: str) -> list[ipaddress._BaseAddress]:
    try:
        return [ipaddress.ip_address(info[4][0].split("%")[0]) for info in socket.getaddrinfo(host, None)]
    except socket.gaierror:
        raise ApiError(400, "download_failed", f"Сервер «{host}» не найден.", "Проверьте ссылку.") from None


async def _check_url(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ApiError(400, "invalid_url", f"Ссылка «{url}» не подходит.", "Нужна ссылка вида https://…")
    for ip in await run_in_threadpool(_resolve, parsed.hostname):
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ApiError(400, "url_not_allowed", "Ссылки на локальную сеть и этот компьютер не принимаются.",
                           "Дайте публичную ссылку на файл или загрузите сам файл (multipart/form-data).")


def _filename(resp: httpx.Response, url: str) -> str:
    cd = resp.headers.get("content-disposition", "")
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I) or re.search(r'filename="?([^";]+)"?', cd, re.I)
    if m:
        return unquote(m.group(1)).strip()
    return unquote(Path(urlparse(url).path).name) or "download"


async def _download(url: str, part: Path) -> tuple[str, str | None]:
    current = url
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=120.0), follow_redirects=False,
                                     transport=_transport) as client:
            for _ in range(6):
                await _check_url(current)  # и после каждого редиректа
                async with client.stream("GET", current, headers={"User-Agent": "MontageBoard"}) as resp:
                    if resp.is_redirect and resp.headers.get("location"):
                        current = str(resp.url.join(resp.headers["location"]))
                        continue
                    if resp.status_code != 200:
                        raise ApiError(400, "download_failed",
                                       f"Не удалось скачать файл: сервер ответил {resp.status_code}.",
                                       "Проверьте, что ссылка открывается без входа и ещё не истекла.")
                    length = int(resp.headers.get("content-length") or 0)
                    if length > _max_bytes():
                        raise _too_big()
                    _check_space(part.parent, length)
                    size = 0
                    with open(part, "wb") as out:
                        async for chunk in resp.aiter_bytes(CHUNK):
                            size += len(chunk)
                            if size > _max_bytes():
                                raise _too_big()
                            out.write(chunk)
                    return _filename(resp, current), resp.headers.get("content-type")
    except httpx.HTTPError as e:
        raise ApiError(400, "download_failed", f"Не удалось скачать файл: {type(e).__name__}.",
                       "Проверьте ссылку и повторите запрос.") from e
    raise ApiError(400, "download_failed", "Слишком много перенаправлений.", "Дайте прямую ссылку на файл.")


# ── Файл из папки проекта ─────────────────────────────────────

def _copy_from_project(shot_id: int, rel_path: str, part: Path) -> tuple[str, str]:
    """Копирует файл из папки проекта (_inputs, clips…) во временный .part → (имя файла, путь в проекте)."""
    from .inputs import project_path  # inputs сам импортирует files — поздний импорт

    conn = db.connect()
    try:
        proj = project_dir(get_project(conn, get_shot(conn, shot_id)["project_id"]))
    finally:
        conn.close()
    rel = project_path(proj, rel_path, "path")
    src = proj / rel
    size = src.stat().st_size
    if size > _max_bytes():
        raise _too_big()
    _check_space(part.parent, size)
    try:
        shutil.copyfile(src, part)  # копия, а не ссылка: правка исходника не должна менять версию
    except OSError as e:
        raise ApiError(507, "disk_write_failed", f"Не удалось скопировать файл: {e}.",
                       "Проверьте свободное место на диске.") from e
    return src.name, rel


def _disk_path(conn, row) -> Path:
    if row["trash_batch"]:
        raise not_found("Файл", row["id"])
    project = conn.execute("SELECT * FROM projects WHERE id = ?", (row["project_id"],)).fetchone()
    root = project_dir(project).resolve()
    path = (root / row["path"]).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ApiError(404, "file_missing_on_disk", f"Файла {row['path']} нет на диске.",
                       "Возможно, его удалили или переместили вручную. Загрузите файл заново.")
    return path


# ── Эндпоинты ─────────────────────────────────────────────────

router = APIRouter(tags=["Файлы"])

UPLOAD_DOC = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object", "required": ["kind", "file"],
                    "properties": {"kind": {"type": "string", "enum": list(KINDS)},
                                   "file": {"type": "string", "format": "binary"}},
                }
            },
            "application/json": {
                "schema": {
                    "type": "object", "required": ["kind"],
                    "properties": {"kind": {"type": "string", "enum": list(KINDS)},
                                   "url": {"type": "string", "format": "uri",
                                           "description": "ссылка — сервис скачает файл сам"},
                                   "path": {"type": "string",
                                            "description": "или файл из папки проекта, например _inputs/frame.jpg"}},
                },
                "example": {"kind": "clip", "url": "https://example.com/render.mp4"},
            },
        },
    }
}


@router.post(
    "/api/shots/{shot_id}/files", status_code=201, openapi_extra=UPLOAD_DOC,
    summary="Загрузить файл шота: first_frame / last_frame / clip (файлом или ссылкой)",
    description=(
        "multipart/form-data с полями kind и file — или JSON {\"kind\": \"clip\", \"url\": \"https://…\"}, "
        "или JSON {\"kind\": \"first_frame\", \"path\": \"_inputs/frame.jpg\"} — копия файла из папки проекта. "
        "Каждая загрузка — новая версия (A2_v1.mp4, A2_v2.mp4…), прежние файлы не затираются. "
        "В ответе warnings — если файл не совпадает с форматом проекта или видео короче шота. "
        "Агент загружает кадры в статусах draft / need_frames / frames_ready / rework (кадры), "
        "видео — в need_video / video_ready / rework (видео)."
    ),
)
async def upload_file(shot_id: int, request: Request, actor: Actor = Depends(get_actor)) -> dict:
    content_type = request.headers.get("content-type", "")
    if content_type.startswith("multipart/form-data"):
        form = await request.form()
        kind = normalize_kind(form.get("kind"))
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise ApiError(400, "file_missing", "В запросе нет файла.",
                           "multipart/form-data: поле kind и поле file с файлом. "
                           'Или JSON {"kind": "clip", "url": "https://…"}.')
        try:
            pick_ext(kind, upload.filename, upload.content_type)  # сразу отказать, если тип не тот
            target = await run_in_threadpool(_prepare, shot_id, kind, actor)
            part = target / f".upload_{uuid.uuid4().hex}.part"
            try:
                await run_in_threadpool(_save_stream, upload.file, part, upload.size)
                return await run_in_threadpool(_commit_file, shot_id, kind, part, upload.filename, None,
                                               upload.content_type, actor)
            finally:
                part.unlink(missing_ok=True)
        finally:
            await upload.close()

    if content_type and "json" not in content_type:
        raise ApiError(415, "unsupported_content_type", f"Формат запроса «{content_type}» не поддерживается.",
                       'multipart/form-data (kind + file) или application/json {"kind": ..., "url": ...}.')
    try:
        body = FileFromSource.model_validate(await request.json())
    except ValidationError as e:
        raise invalid_request(describe_validation_errors(e.errors())) from None
    except ValueError:
        raise ApiError(400, "invalid_json", "Тело запроса — некорректный JSON.",
                       'Пример: {"kind": "clip", "url": "https://…"}') from None
    kind = normalize_kind(body.kind)
    if bool(body.url) == bool(body.path):
        raise ApiError(400, "source_required", "Укажите один источник файла: url или path.",
                       'Ссылка: {"kind": "clip", "url": "https://…"}. Файл из папки проекта: '
                       '{"kind": "first_frame", "path": "_inputs/frame.jpg"}.')
    if body.path:
        pick_ext(kind, body.path, None)  # сразу отказать, если тип не тот
    target = await run_in_threadpool(_prepare, shot_id, kind, actor)
    part = target / f".download_{uuid.uuid4().hex}.part"
    try:
        if body.path:
            name, rel = await run_in_threadpool(_copy_from_project, shot_id, body.path, part)
            return await run_in_threadpool(_commit_file, shot_id, kind, part, name, rel, None, actor)
        name, ctype = await _download(body.url, part)
        return await run_in_threadpool(_commit_file, shot_id, kind, part, name, body.url, ctype, actor)
    finally:
        part.unlink(missing_ok=True)


@router.get("/api/shots/{shot_id}/files", summary="Все версии файлов шота (история)")
def shot_files(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    proj = project_dir(get_project(conn, shot["project_id"]))
    current = {shot["first_frame_id"], shot["last_frame_id"], shot["clip_id"]}
    rows = conn.execute("SELECT * FROM files WHERE shot_id = ? AND deleted_at IS NULL ORDER BY kind, version DESC",
                        (shot_id,)).fetchall()
    chain = chain_sources(conn, rows)
    items = [file_out(r, proj, current=r["id"] in current, shot=shot, chain=chain) for r in rows]
    return {"items": items, "count": len(items)}


@router.post(
    "/api/shots/{shot_id}/chain-frame", status_code=201,
    summary="Цепочка: первый кадр шота = последний кадр видео другого шота",
    description="Доска извлекает последний кадр видео ffmpeg, сохраняет отдельным файлом и делает первым кадром этого шота. "
                "Источник — шот из плана (режим «цепочка») или source_shot_id. Видео другого шота не меняется.",
)
def chain_frame(shot_id: int, body: ChainIn | None = None, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    ensure_agent_can_write(actor, shot)
    check_upload_allowed(actor, shot, "first_frame")
    plan = plans.current_plan(conn, shot_id) or {}
    source_id = (body.source_shot_id if body else None) or plan.get("chain_from")
    if not source_id:
        raise ApiError(409, "chain_source_required", f"У шота {shot['code']} не указано, из какого видео брать кадр.",
                       "Сохраните план с режимом «цепочка» или передайте source_shot_id.")
    source = conn.execute("SELECT * FROM shots WHERE id = ? AND project_id = ? AND id != ? AND deleted_at IS NULL",
                          (source_id, shot["project_id"], shot_id)).fetchone()
    if source is None:
        raise ApiError(400, "invalid_chain_source", "Источник цепочки — другой шот этого же проекта.",
                       "Список шотов: GET /api/projects/{id}/shots.")
    clip = conn.execute("SELECT * FROM files WHERE id = ? AND deleted_at IS NULL", (source["clip_id"],)).fetchone() \
        if source["clip_id"] else None
    if clip is None:
        raise ApiError(409, "missing_clip", f"У шота {source['code']} ещё нет видео — последний кадр взять неоткуда.",
                       "Дождитесь видео этого шота.")
    current = conn.execute("SELECT * FROM files WHERE id = ? AND deleted_at IS NULL", (shot["first_frame_id"],)).fetchone() \
        if shot["first_frame_id"] else None
    if current is not None and current["chain_clip_id"] == clip["id"]:  # кадр уже из этого видео — вторая копия не нужна
        out = file_out(current, project_dir(get_project(conn, shot["project_id"])), current=True, shot=shot,
                       chain=chain_sources(conn, [current]))
        return {**out, "shot_id": shot_id, "reused": True, "source_code": source["code"], "warnings": []}
    if not settings.ffmpeg:
        raise ApiError(409, "ffmpeg_missing", "Извлечь кадр нечем: ffmpeg не найден.", "Укажите путь в .env: FFMPEG=…")
    proj = project_dir(get_project(conn, shot["project_id"]))
    src = (proj / clip["path"]).resolve()
    if not src.is_relative_to(proj.resolve()) or not src.is_file():
        raise ApiError(404, "file_missing_on_disk", f"Видео {clip['path']} нет на диске.", "Загрузите видео заново.")
    folder = proj / KINDS["first_frame"][0]
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".chain_{uuid.uuid4().hex}.png"
    try:
        if not media.last_frame(src, part):
            raise ApiError(424, "frame_extract_failed", f"Не удалось извлечь последний кадр из {clip['path']}.",
                           "Проверьте, что видео открывается в плеере.")
        out = _commit_file(shot_id, "first_frame", part, f"{source['code']}_v{clip['version']}_last.png", f"chain:{clip['id']}",
                           None, actor, chain_clip_id=clip["id"])
    finally:
        part.unlink(missing_ok=True)
    return {**out, "reused": False, "source_code": source["code"]}


def _file_with_shot(conn, file_id: int):
    row = conn.execute("SELECT f.*, s.project_id, s.code AS shot_code FROM files f JOIN shots s ON s.id = f.shot_id WHERE f.id = ?",
                       (file_id,)).fetchone()
    if row is None:
        raise not_found("Файл", file_id, "Файлы шота: GET /api/shots/{id}/files.")
    return row


@router.get("/api/files/{file_id}", summary="Скачать или показать файл (поддерживает перемотку видео)")
def get_file(file_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> FileResponse:
    row = _file_with_shot(conn, file_id)
    if row["deleted_at"] and not actor.is_human:
        raise not_found("Файл", file_id)
    path = _disk_path(conn, row)
    return FileResponse(path, filename=path.name, content_disposition_type="inline", headers=IMMUTABLE)


DOWNLOAD_STAGE = {"first_frame": "first", "last_frame": "last", "clip": "video"}


def download_name(code: str, kind: str, version: int, path: Path) -> str:
    """Имя для скачивания: <код шота>_<этап>_v<N>.<расширение> (F6_first_v1.jpg). Исходное имя — в original_name."""
    return f"{code}_{DOWNLOAD_STAGE[kind]}_v{version}{path.suffix.lower()}"


@router.get("/api/files/{file_id}/download", summary="Скачать оригинал файла без пережатия, имя <код>_<этап>_v<N>")
def download_file(file_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> FileResponse:
    row = _file_with_shot(conn, file_id)
    if row["deleted_at"] and not actor.is_human:
        raise not_found("Файл", file_id)
    path = _disk_path(conn, row)
    return FileResponse(path, filename=download_name(row["shot_code"], row["kind"], row["version"], path),
                        content_disposition_type="attachment",
                        headers={"Cache-Control": "private, no-cache"})


@router.get(
    "/api/files/{file_id}/thumb", summary="Миниатюра кадра или постер видео (JPEG)",
    description="size=s — для таблицы (240 px), size=m — для панели шота (960 px). "
                "Делается ffmpeg при первом запросе и хранится в _data\\thumbs.",
)
def get_thumb(file_id: int, size: Literal["s", "m"] = "s", actor: Actor = Depends(get_actor),
              conn=Depends(db.get_db)) -> FileResponse:
    row = _file_with_shot(conn, file_id)
    if row["deleted_at"] and not actor.is_human:
        raise not_found("Файл", file_id)
    path = _disk_path(conn, row)
    info = json.loads(row["media"]) if row["media"] else {}
    thumb = media.make_thumb(file_id, path, row["kind"], size, info.get("duration"))
    if thumb:
        return FileResponse(thumb, media_type="image/jpeg", headers=IMMUTABLE)
    if row["kind"] != "clip":
        return FileResponse(path, content_disposition_type="inline")  # без ffmpeg — сам кадр
    if not settings.ffmpeg:
        raise ApiError(404, "thumb_unavailable", "Постер видео не сделать: ffmpeg не найден.",
                       "Установите ffmpeg (winget install Gyan.FFmpeg) или укажите путь в .env: FFMPEG=…, "
                       "затем перезапустите сервис.")
    raise ApiError(404, "thumb_unavailable", "Не удалось сделать постер: ffmpeg не прочитал видео.",
                   "Проверьте, что файл открывается в плеере, и загрузите его заново.")


@router.post("/api/files/{file_id}/make-current", summary="Сделать версию текущей (администратор доски)")
def make_current(file_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Выбрать текущую версию файла")
    with db.tx(conn):
        row = _file_with_shot(conn, file_id)
        if row["deleted_at"]:
            raise ApiError(409, "file_deleted", "Эта версия удалена.", "Выберите другую версию.")
        shot = get_shot(conn, row["shot_id"])
        col = FILE_COLS[row["kind"]]
        if shot[col] != file_id:
            if row["kind"] == "first_frame":
                note_first_change(conn, shot, file_id)
            conn.execute(f"UPDATE shots SET {col} = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                         (file_id, db.now(), actor.name, shot["id"]))
            journal.log(conn, actor, "file_current", project_id=shot["project_id"], shot_id=shot["id"],
                        field=row["kind"], new={"version": row["version"], "path": row["path"]})
            if row["kind"] == "clip" and shot["status"] == "accepted":
                sync_approved(conn, shot["project_id"])
    return {"file_id": file_id, "current": True}


@router.delete("/api/files/{file_id}", summary="Удалить версию файла (только владелец; файл остаётся на диске)")
def delete_file(file_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Удалить файл", "Агент не удаляет шоты и файлы — удаление только через интерфейс.")
    with db.tx(conn):
        row = _file_with_shot(conn, file_id)
        shot = get_shot(conn, row["shot_id"])
        conn.execute("UPDATE files SET deleted_at = ? WHERE id = ?", (db.now(), file_id))
        col = FILE_COLS[row["kind"]]
        if shot[col] == file_id:
            prev = conn.execute("SELECT id FROM files WHERE shot_id = ? AND kind = ? AND deleted_at IS NULL "
                                "ORDER BY version DESC LIMIT 1", (shot["id"], row["kind"])).fetchone()
            if row["kind"] == "first_frame":
                note_first_change(conn, shot, prev["id"] if prev else None)
            conn.execute(f"UPDATE shots SET {col} = ? WHERE id = ?", (prev["id"] if prev else None, shot["id"]))
        journal.log(conn, actor, "file_delete", project_id=shot["project_id"], shot_id=shot["id"],
                    field=row["kind"], old={"version": row["version"], "path": row["path"]})
        if row["kind"] == "clip" and shot["status"] == "accepted":
            sync_approved(conn, shot["project_id"])
    return {"deleted": True, "file_id": file_id, "note": "Запись удалена, сам файл остался в папке проекта."}

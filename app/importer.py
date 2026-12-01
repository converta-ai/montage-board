"""Импорт раскадровки из файла: JSON (как у POST /shots) или CSV (в т.ч. наш экспорт и таблицы Excel)."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from . import db, journal
from .auth import Actor, get_actor
from .errors import ApiError
from .fields import SHOT_TYPES, format_tc
from .inputs import project_path
from .repo import get_project, project_dir
from .shots import _existing_by_code, _parse_batch, _run_batch, _validate_batch
from .statuses import label

MAX_IMPORT_BYTES = 10 * 1024**2

# Заголовок колонки (без регистра, ё→е) → поле шота. «time» — диапазон «0:21–0:27».
_ALIASES = {
    "code": ["code", "код", "код шота", "№ и код", "#", "shot"],
    "tc_start": ["tc_start", "начало", "start"],
    "tc_end": ["tc_end", "конец", "end"],
    "time": ["время", "таймкод", "time", "таймкод начало–конец"],
    "shot_type": ["shot_type", "тип", "тип шота", "type"],
    "voiceover_text": ["voiceover_text", "текст озвучки", "озвучка", "voice-over cue", "voiceover", "vo"],
    "scene": ["scene", "шаг рецепта / сцена", "сцена", "шаг рецепта"],
    "description": ["description", "описание кадра", "что в кадре", "описание", "on screen"],
    "prompt_first": ["prompt_first", "промт первого кадра"],
    "prompt_last": ["prompt_last", "промт последнего кадра"],
    "prompt_video": ["prompt_video", "промт видео"],
    "tool": ["tool", "инструмент", "инструмент / модель", "модель"],
    "status": ["status", "статус"],
    "assignee": ["assignee", "исполнитель"],
    "cost_credits": ["cost_credits", "стоимость", "стоимость, кредиты", "кредиты", "стоимость генерации"],
}


def _norm(header: str) -> str:
    return re.sub(r"\s+", " ", header.strip().lower().replace("ё", "е"))


COLUMNS = {_norm(alias): field for field, aliases in _ALIASES.items() for alias in aliases}


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ApiError(400, "bad_encoding", "Не удалось прочитать файл: неизвестная кодировка.",
                   "Сохраните файл в UTF-8.")


def parse_csv(data: bytes) -> tuple[list[dict], list[str]]:
    text = _decode(data)
    first_line = text.split("\n", 1)[0]
    delimiter = max([";", ",", "\t"], key=first_line.count)
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    if not rows:
        raise ApiError(400, "empty_file", "Файл пустой.")
    mapping = {i: COLUMNS.get(_norm(h)) for i, h in enumerate(rows[0])}
    if not any(mapping.values()):
        raise ApiError(400, "unknown_columns", "В первой строке CSV нет знакомых заголовков колонок.",
                       "Нужны заголовки вроде: Код; Начало; Конец; Тип; Текст озвучки; Описание кадра "
                       "(как в экспорте таблицы).", columns=rows[0])
    ignored = [h for i, h in enumerate(rows[0]) if not mapping[i] and h.strip()]

    items = []
    for row in rows[1:]:
        if not any(cell.strip() for cell in row):
            continue
        item: dict = {}
        for i, cell in enumerate(row):
            field, value = mapping.get(i), cell.strip()
            if not field or not value:
                continue
            if field == "time":
                parts = re.split(r"\s*[–—-]\s*", value, maxsplit=1)
                item["tc_start"] = parts[0]
                if len(parts) > 1:
                    item["tc_end"] = parts[1]
            elif field == "cost_credits":
                try:
                    item[field] = float(value.replace(",", ".").replace(" ", ""))
                except ValueError:
                    item[field] = value  # проверка ниже даст понятную ошибку
            else:
                item[field] = value
        items.append(item)
    return items, ignored


def parse_json(data: bytes) -> list:
    try:
        doc = json.loads(_decode(data))
    except json.JSONDecodeError as e:
        raise ApiError(400, "invalid_json", f"Файл — некорректный JSON: {e.msg} (строка {e.lineno}).",
                       'Ожидается {"shots": [...]} или список шотов.') from None
    shots = doc.get("shots") if isinstance(doc, dict) else doc
    if not isinstance(shots, list):
        raise ApiError(400, "no_shots", "В JSON нет списка шотов.", 'Ожидается {"shots": [...]} или список шотов.')
    return shots


def _preview(fields: dict) -> dict:
    return {
        "code": fields.get("code") or "(авто)",
        "tc_start": format_tc(fields.get("tc_start")),
        "tc_end": format_tc(fields.get("tc_end")),
        "shot_type": SHOT_TYPES.get(fields.get("shot_type")),
        "voiceover_text": fields.get("voiceover_text"),
        "description": fields.get("description"),
        "status": label(fields.get("status") or "draft"),
    }


def _read_project_file(project_id: int, path: str) -> tuple[bytes, str]:
    conn = db.connect()
    try:
        root = project_dir(get_project(conn, project_id))
        full = root / project_path(root, path, "path")
        if full.stat().st_size > MAX_IMPORT_BYTES:
            raise ApiError(413, "file_too_large", "Файл раскадровки больше 10 МБ.")
        return full.read_bytes(), full.name
    finally:
        conn.close()


def _import(project_id: int, actor: Actor, name: str, data: bytes, on_conflict: str, dry_run: bool) -> dict:
    ext = Path(name or "").suffix.lower()
    if ext == ".csv":
        items, ignored = parse_csv(data)
    elif ext == ".json" or data.lstrip()[:1] in (b"{", b"["):
        items, ignored = parse_json(data), []
    else:
        raise ApiError(415, "unsupported_file_type", f"Файл «{name}» не подходит для импорта.",
                       "Нужен .json или .csv.")
    if not items:
        raise ApiError(400, "no_shots", "В файле нет ни одного шота.")

    batch = _parse_batch({"shots": items, "on_conflict": on_conflict})
    cleaned = _validate_batch(actor, batch)

    conn = db.connect()
    try:
        get_project(conn, project_id)
        if dry_run:
            existing = _existing_by_code(conn, project_id)
            conflicts = [f["code"] for f in cleaned if f.get("code") and f["code"].casefold() in existing]
            return {"dry_run": True, "file": name, "total": len(cleaned), "new": len(cleaned) - len(conflicts),
                    "conflicts": conflicts, "ignored_columns": ignored,
                    "preview": [_preview(f) for f in cleaned[:8]]}
        result = _run_batch(conn, actor, project_id, batch, cleaned)
        with db.tx(conn):
            journal.log(conn, actor, "import", project_id=project_id, field=name,
                        new={"created": result["count"], "updated": result["updated_count"],
                             "skipped": len(result["skipped"])})
        return {**result, "file": name, "ignored_columns": ignored}
    finally:
        conn.close()


router = APIRouter(tags=["Шоты"])


@router.post(
    "/api/projects/{project_id}/import",
    summary="Импорт раскадровки из файла JSON или CSV",
    description=(
        "multipart/form-data: file (.json или .csv) или path (файл в папке проекта, например "
        "_inputs/storyboard.json); on_conflict = error | skip | update; dry_run = true — только "
        "проверить и показать, что будет, ничего не записывая."
    ),
    openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
        "type": "object",
        "properties": {
            "file": {"type": "string", "format": "binary"},
            "path": {"type": "string", "example": "_inputs/storyboard.json"},
            "on_conflict": {"type": "string", "enum": ["error", "skip", "update"]},
            "dry_run": {"type": "boolean"},
        },
    }}}}},
)
async def import_storyboard(project_id: int, request: Request, actor: Actor = Depends(get_actor)) -> dict:
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith(("multipart/form-data", "application/x-www-form-urlencoded")):
        raise ApiError(415, "unsupported_content_type", "Нужна форма (multipart/form-data) с полем file или path.")
    form = await request.form()
    on_conflict = str(form.get("on_conflict") or "error").strip()
    dry_run = str(form.get("dry_run") or "").strip().lower() in ("1", "true", "yes", "on")
    upload, path = form.get("file"), form.get("path")
    if isinstance(upload, UploadFile):
        data, name = await upload.read(MAX_IMPORT_BYTES + 1), upload.filename or "file"
        await upload.close()
        if len(data) > MAX_IMPORT_BYTES:
            raise ApiError(413, "file_too_large", "Файл раскадровки больше 10 МБ.")
    elif isinstance(path, str) and path.strip():
        data, name = await run_in_threadpool(_read_project_file, project_id, path.strip())
    else:
        raise ApiError(400, "file_missing", "Не указан файл раскадровки.",
                       "Передайте файл в поле file или путь в папке проекта в поле path.")
    return await run_in_threadpool(_import, project_id, actor, name, data, on_conflict, dry_run)

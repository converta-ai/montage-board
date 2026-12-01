"""Проекты и шапка с вводными (раздел 3 спецификации)."""

from __future__ import annotations

import json
import shutil
import sqlite3
from datetime import date as _date
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import db, journal, passports
from .auth import Actor, get_actor, require_board_admin, require_human
from .config import settings
from .errors import KNOWN_FIELDS, ApiError
from .fields import folder_from_name, normalize_date, normalize_duration, normalize_folder
from .inputs import project_path
from .repo import get_project, project_dir
from .statuses import STATUSES

PROJECT_SUBDIRS = ("_inputs", "frames", "clips", "approved", "export")
TIMESTAMPS_EXTENSIONS = (".txt", ".md", ".csv", ".tsv", ".json", ".srt", ".vtt", ".lrc", ".cue")
JSON_FIELDS = {"characters": "[]", "style_images": "[]", "rules": "[]", "style_presets": "[]", "style_ref_roles": "{}"}
# Что переносится при «Дублировать как шаблон» (серийные эпизоды).
TEMPLATE_FIELDS = ("client", "client_link", "budget_currency", "budget_note",
                   "format_resolution", "format_fps", "format_aspect",
                   "characters", "style_text", "style_images", "rules",
                   "style_palette", "style_framing", "style_camera", "style_presets", "style_ref_roles")


class Look(BaseModel):
    """Образ персонажа: во что одет."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str | None = None
    name: str = Field(min_length=1)
    clothes: str | None = None
    colors: str | None = None
    accessories: str | None = None


class Prop(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1)
    look: str | None = None


class Character(BaseModel):
    """Паспорт персонажа. description — внешность; новые ключи необязательны (см. app/passports.py)."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str | None = None
    name: str = Field(min_length=1)
    description: str | None = None
    role: str | None = Field(None, max_length=60)  # короткая роль по-английски: the old man
    features: list[str] = []
    styling: str | None = None
    looks: list[Look] = []
    props: list[Prop] = []
    refs: list[str] = []
    ref_roles: dict[str, str | None] = {}
    draft: bool = False


class Preset(BaseModel):
    """Пресет «локация и свет»."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str | None = None
    name: str = Field(min_length=1)
    environment: str | None = None
    light: str | None = None
    atmosphere: str | None = None


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1)
    date: str | None = None


class ProjectFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(None, max_length=200)
    client: str | None = None
    client_link: str | None = None
    deadline_preview: str | None = None
    deadline_final: str | None = None
    budget_amount: float | None = None
    budget_currency: str | None = None
    budget_note: str | None = None
    brief: str | None = None
    format_resolution: str | None = None
    format_fps: float | None = None
    format_aspect: str | None = None
    duration: str | float | None = None
    voiceover_file: str | None = None
    timestamps_file: str | None = None
    script_file: str | None = None
    script_text: str | None = None
    style_text: str | None = None
    style_images: list[str] | None = None
    style_palette: str | None = None
    style_framing: str | None = None
    style_camera: str | None = None
    style_presets: list[Preset] | None = None
    style_ref_roles: dict[str, str | None] | None = None
    characters: list[Character] | None = None
    rules: list[Rule] | None = None
    notes: str | None = None


class ProjectCreate(ProjectFields):
    name: str = Field(min_length=1, max_length=200)
    folder: str | None = None


class ProjectPatch(ProjectFields):
    pass


class ProjectDuplicate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=200)
    folder: str | None = None


KNOWN_FIELDS.update(ProjectCreate.model_fields, Character.model_fields, Rule.model_fields,
                    ProjectDuplicate.model_fields, Look.model_fields, Prop.model_fields, Preset.model_fields)


def _clean(data: dict, proj_dir: Path, current: sqlite3.Row | None = None) -> dict:
    """current — сохранённая шапка (при правке): из неё берутся id и ключи, которых клиент не прислал."""
    def saved(key: str):
        return _decode(key, current[key] if current is not None else None)

    out = {}
    for key, value in data.items():
        if key in ("deadline_preview", "deadline_final"):
            out[key] = normalize_date(value, key)
        elif key == "duration":
            out[key] = normalize_duration(value)
        elif key in ("voiceover_file", "script_file", "timestamps_file"):
            path = project_path(proj_dir, value, key)
            if key == "timestamps_file" and path and Path(path).suffix.lower() not in TIMESTAMPS_EXTENSIONS:
                raise ApiError(415, "unsupported_timestamps_file", "Для таймкодов нужен текстовый файл.",
                               "Подходящие форматы: " + ", ".join(TIMESTAMPS_EXTENSIONS) + ".", field=key)
            out[key] = path
        elif key == "style_images":
            paths = [project_path(proj_dir, p, "style_images") for p in value or []]
            out[key] = json.dumps(list(dict.fromkeys(p for p in paths if p)), ensure_ascii=False)
        elif key == "characters":
            chars = passports.clean_characters(
                value or [], saved("characters"), lambda r, i: project_path(proj_dir, r, f"characters.{i}.refs"))
            out[key] = json.dumps(chars, ensure_ascii=False)
        elif key == "style_presets":
            out[key] = json.dumps(passports.clean_presets(value or [], saved("style_presets")), ensure_ascii=False)
        elif key == "style_ref_roles":
            pass  # ниже: роли сверяются с итоговым списком картинок
        elif key == "rules":
            rules = [
                {"text": r["text"], "date": normalize_date(r.get("date"), "rules.date") or _date.today().isoformat()}
                for r in value or []
            ]
            out[key] = json.dumps(rules, ensure_ascii=False)
        elif key == "name":
            if not value:
                raise ApiError(400, "name_required", "Название проекта не может быть пустым.", "Передайте name.")
            out[key] = value
        elif key in ("budget_amount", "format_fps"):
            if value is not None and value < 0:
                raise ApiError(400, "invalid_number", f"Поле {key} не может быть отрицательным.", field=key)
            out[key] = value
        else:
            out[key] = value if value != "" else None
    if "style_ref_roles" in data or "style_images" in data:
        images = json.loads(out["style_images"]) if "style_images" in out else saved("style_images")
        roles = data["style_ref_roles"] if "style_ref_roles" in data else saved("style_ref_roles")
        out["style_ref_roles"] = json.dumps(
            passports.normalize_roles(roles, images, passports.STYLE_REF_ROLES, "style_ref_roles"), ensure_ascii=False)
    return out


def _decode(key: str, value):
    return json.loads(value or JSON_FIELDS[key]) if key in JSON_FIELDS else value


def project_out(conn: sqlite3.Connection, row: sqlite3.Row) -> dict:
    out = {k: _decode(k, row[k]) for k in row.keys() if k != "deleted_at"}
    out["folder_path"] = str(project_dir(row))
    counts = dict(conn.execute(
        "SELECT status, COUNT(*) FROM shots WHERE project_id = ? AND deleted_at IS NULL GROUP BY status",
        (row["id"],),
    ).fetchall())
    out["stats"] = {
        "total": sum(counts.values()),
        "accepted": counts.get("accepted", 0),
        "by_status": {code: counts.get(code, 0) for code, _ in STATUSES},
    }
    return out


def _resolve_folder(raw_folder: str | None, name: str) -> tuple[str, Path, bool]:
    folder = normalize_folder(raw_folder) if raw_folder else folder_from_name(name)
    path = settings.projects_root / folder
    if path.exists() and not path.is_dir():
        raise ApiError(409, "folder_is_file", f"«{folder}» в {settings.projects_root} — это файл, а не папка.",
                       "Выберите другое имя папки.")
    return folder, path, path.is_dir()


def _check_folder_free(conn: sqlite3.Connection, folder: str) -> None:
    taken = conn.execute(
        "SELECT id FROM projects WHERE folder = ? COLLATE NOCASE AND deleted_at IS NULL", (folder,)
    ).fetchone()
    if taken:
        raise ApiError(409, "folder_taken", f"Проект с папкой «{folder}» уже есть (id {taken['id']}).",
                       "Выберите другое имя папки или откройте существующий проект.", project_id=taken["id"])


def _insert_project(conn: sqlite3.Connection, actor: Actor, folder: str, fields: dict) -> int:
    ts = db.now()
    cols = {**fields, "folder": folder, "created_at": ts, "created_by": actor.name,
            "updated_at": ts, "updated_by": actor.name}
    cur = conn.execute(
        f"INSERT INTO projects ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", tuple(cols.values())
    )
    return cur.lastrowid


router = APIRouter(tags=["Проекты"])


@router.get("/api/projects", summary="Список проектов с прогрессом")
def list_projects(_actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    rows = conn.execute("SELECT * FROM projects WHERE deleted_at IS NULL ORDER BY updated_at DESC").fetchall()
    items = [project_out(conn, r) for r in rows]
    return {"items": items, "count": len(items)}


@router.post("/api/projects", status_code=201, summary="Создать проект (администратор доски)")
def create_project(body: ProjectCreate, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Создать проект")
    data = body.model_dump(exclude_unset=True)
    folder, path, existed = _resolve_folder(data.pop("folder", None), body.name)

    with db.tx(conn):
        _check_folder_free(conn, folder)
        for sub in PROJECT_SUBDIRS:
            (path / sub).mkdir(parents=True, exist_ok=True)
        project_id = _insert_project(conn, actor, folder, _clean(data, path))
        journal.log(conn, actor, "project_create", project_id=project_id,
                    new={"name": body.name, "folder": folder, "folder_existed": existed})

    out = project_out(conn, get_project(conn, project_id))
    out["folder_existed"] = existed
    return out


@router.post("/api/projects/{project_id}/duplicate", status_code=201,
             summary="Дублировать как шаблон: клиент, формат, персонажи, стиль и правила (только владелец)")
def duplicate_project(project_id: int, body: ProjectDuplicate, actor: Actor = Depends(get_actor),
                      conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Дублировать проект")
    src = get_project(conn, project_id)
    src_dir = project_dir(src)
    folder, path, existed = _resolve_folder(body.folder, body.name)

    with db.tx(conn):
        _check_folder_free(conn, folder)
        for sub in PROJECT_SUBDIRS:
            (path / sub).mkdir(parents=True, exist_ok=True)

        # Референсы персонажей и картинки стиля переезжают в новый проект по тем же путям.
        refs = {r for c in json.loads(src["characters"] or "[]") for r in c.get("refs") or []}
        refs |= set(json.loads(src["style_images"] or "[]"))
        copied, missing = 0, []
        for rel in sorted(refs):
            source, target = src_dir / rel, path / rel
            if not source.is_file():
                missing.append(rel)
                continue
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
                copied += 1

        fields = {k: src[k] for k in TEMPLATE_FIELDS}
        if missing:  # ссылки на пропавшие файлы не переносим
            chars = json.loads(fields["characters"] or "[]")
            for c in chars:
                c["refs"] = [r for r in c.get("refs") or [] if r not in missing]
                c["ref_roles"] = {r: role for r, role in (c.get("ref_roles") or {}).items() if r not in missing}
            fields["characters"] = json.dumps(chars, ensure_ascii=False)
            fields["style_images"] = json.dumps(
                [r for r in json.loads(fields["style_images"] or "[]") if r not in missing], ensure_ascii=False)
            fields["style_ref_roles"] = json.dumps(
                {r: role for r, role in json.loads(fields["style_ref_roles"] or "{}").items() if r not in missing},
                ensure_ascii=False)
        fields["name"] = body.name
        new_id = _insert_project(conn, actor, folder, fields)
        journal.log(conn, actor, "project_create", project_id=new_id,
                    new={"name": body.name, "folder": folder, "template_of": src["name"]})

    out = project_out(conn, get_project(conn, new_id))
    out.update(folder_existed=existed, copied_files=copied,
               warnings=[f"Файл {m} не найден — ссылка на него не перенесена." for m in missing])
    return out


@router.get("/api/projects/{project_id}", summary="Вводные проекта целиком (агент читает перед работой)")
def read_project(project_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    return project_out(conn, get_project(conn, project_id))


@router.patch("/api/projects/{project_id}", summary="Изменить шапку проекта (администратор доски)")
def patch_project(project_id: int, body: ProjectPatch, actor: Actor = Depends(get_actor),
                  conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Изменить шапку проекта",
                  "Вводные и правки клиента меняет владелец. Предложение оставьте комментарием к шоту.")
    with db.tx(conn):
        row = get_project(conn, project_id)
        fields = _clean(body.model_dump(exclude_unset=True), project_dir(row), row)
        changes = {k: v for k, v in fields.items() if row[k] != v}
        if changes:
            sets = {**changes, "updated_at": db.now(), "updated_by": actor.name}
            conn.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                         (*sets.values(), project_id))
            for key, value in changes.items():
                journal.log(conn, actor, "project_update", project_id=project_id, field=key,
                            old=_decode(key, row[key]), new=_decode(key, value))
    return project_out(conn, get_project(conn, project_id))


@router.delete("/api/projects/{project_id}", summary="Удалить проект (только владелец; файлы остаются на диске)")
def delete_project(project_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Удалить проект", "Агент не удаляет проекты, шоты и файлы — удаление только через интерфейс.")
    with db.tx(conn):
        row = get_project(conn, project_id)
        conn.execute("UPDATE projects SET deleted_at = ? WHERE id = ?", (db.now(), project_id))
        journal.log(conn, actor, "project_delete", project_id=project_id, old={"name": row["name"]})
    return {"deleted": True, "id": project_id, "folder_path": str(project_dir(row)),
            "note": "Запись проекта удалена, файлы в папке остались на месте."}

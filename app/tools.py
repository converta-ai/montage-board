"""Реестр инструментов: что умеет модель картинок, видео или аватара.

Каждый флаг — да / нет / «не проверено» (null). Подтверждает флаги владелец.
"""

from __future__ import annotations

import sqlite3

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import db, journal
from .auth import Actor, get_actor, require_board_admin
from .errors import KNOWN_FIELDS, ApiError, not_found
from .passports import normalize_id

KINDS = {"image": "картинка", "video": "видео", "avatar": "аватар"}
FLAGS = {
    "first_frame": "принимает первый кадр",
    "last_frame": "принимает последний кадр",
    "aspect_param": "пропорции параметром",
    "audio": "генерирует звук",
}
DURATION_MODES = {"param": "параметром", "fixed": "фиксированная"}


class ToolPatch(BaseModel):
    """Флаг null — «не проверено»."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str | None = Field(None, min_length=1, max_length=80)
    kind: Literal["image", "video", "avatar"] | None = None
    first_frame: bool | None = None
    last_frame: bool | None = None
    max_refs: int | None = Field(None, ge=0, le=100)
    aspect_param: bool | None = None
    duration_mode: Literal["param", "fixed"] | None = None
    duration_fixed: float | None = Field(None, gt=0, le=600)
    audio: bool | None = None
    notes: str | None = Field(None, max_length=1000)


class ToolIn(ToolPatch):
    code: str
    name: str = Field(min_length=1, max_length=80)
    kind: Literal["image", "video", "avatar"]


KNOWN_FIELDS.update(ToolIn.model_fields)


def by_code(conn: sqlite3.Connection, code: str | None) -> dict | None:
    """Инструмент по коду (и убранный тоже: план мог сослаться на него раньше)."""
    if not code:
        return None
    row = conn.execute("SELECT * FROM tools WHERE code = ? COLLATE NOCASE ORDER BY deleted_at IS NOT NULL LIMIT 1",
                       (code,)).fetchone()
    return tool_out(row) if row else None


def tool_out(row: sqlite3.Row) -> dict:
    def flag(name):
        return None if row[name] is None else bool(row[name])

    out = {
        "id": row["id"], "code": row["code"], "name": row["name"],
        "kind": row["kind"], "kind_label": KINDS[row["kind"]],
        **{f: flag(f) for f in FLAGS},
        "max_refs": row["max_refs"],
        "duration_mode": row["duration_mode"], "duration_fixed": row["duration_fixed"],
        "deleted": row["deleted_at"] is not None,
        "notes": row["notes"], "updated_at": row["updated_at"], "updated_by": row["updated_by"],
    }
    values = {f: out[f] for f in (*FLAGS, "max_refs", "duration_mode")}
    out["unverified"] = [f for f, v in values.items() if v is None]
    return out


router = APIRouter(tags=["Инструменты"])


@router.get("/api/tools", summary="Реестр инструментов (null у флага — «не проверено»)")
def list_tools(_actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    rows = conn.execute("SELECT * FROM tools WHERE deleted_at IS NULL ORDER BY position, id").fetchall()
    items = [tool_out(r) for r in rows]
    return {"items": items, "count": len(items)}


def _values(body: ToolPatch) -> dict:
    data = body.model_dump(exclude_unset=True)
    for key in ("name", "kind"):
        if key in data and data[key] is None:
            data.pop(key)
    out = {k: (int(v) if isinstance(v, bool) else v) for k, v in data.items()}
    if out.get("duration_mode") == "param":
        out["duration_fixed"] = None
    return out


def _tool(conn: sqlite3.Connection, tool_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM tools WHERE id = ? AND deleted_at IS NULL", (tool_id,)).fetchone()
    if row is None:
        raise not_found("Инструмент", tool_id, "Реестр: GET /api/tools.")
    return row


@router.post("/api/tools", status_code=201, summary="Добавить инструмент (администратор доски)")
def create_tool(body: ToolIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Менять реестр инструментов")
    values = _values(body)
    values["code"] = normalize_id(body.code, "инструмент")
    with db.tx(conn):
        if conn.execute("SELECT 1 FROM tools WHERE code = ? COLLATE NOCASE AND deleted_at IS NULL",
                        (values["code"],)).fetchone():
            raise ApiError(409, "duplicate_code", f"Инструмент «{values['code']}» уже есть.", "Выберите другой код.")
        ts = db.now()
        position = (conn.execute("SELECT MAX(position) FROM tools").fetchone()[0] or 0) + 1
        values.update(position=position, created_at=ts, created_by=actor.name, updated_at=ts, updated_by=actor.name)
        cur = conn.execute(f"INSERT INTO tools ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                           tuple(values.values()))
        journal.log(conn, actor, "tool_create", project_id=None, field=values["code"], new=body.model_dump())
    return tool_out(_tool(conn, cur.lastrowid))


@router.patch("/api/tools/{tool_id}", summary="Подтвердить или изменить флаги инструмента (администратор доски)")
def patch_tool(tool_id: int, body: ToolPatch, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Менять реестр инструментов")
    values = _values(body)
    with db.tx(conn):
        row = _tool(conn, tool_id)
        changes = {k: v for k, v in values.items() if row[k] != v}
        if changes:
            sets = {**changes, "updated_at": db.now(), "updated_by": actor.name}
            conn.execute(f"UPDATE tools SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), tool_id))
            journal.log(conn, actor, "tool_update", project_id=None, field=row["code"],
                        old={k: row[k] for k in changes}, new=changes)
    return tool_out(_tool(conn, tool_id))


@router.delete("/api/tools/{tool_id}", summary="Убрать инструмент из реестра (администратор доски)")
def delete_tool(tool_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Менять реестр инструментов")
    with db.tx(conn):
        row = _tool(conn, tool_id)
        conn.execute("UPDATE tools SET deleted_at = ?, updated_by = ? WHERE id = ?", (db.now(), actor.name, tool_id))
        journal.log(conn, actor, "tool_delete", project_id=None, field=row["code"], old={"name": row["name"]})
    return {"deleted": True, "id": tool_id, "code": row["code"]}

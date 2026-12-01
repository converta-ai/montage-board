"""Каркасы этапов и инструкции генератора: хранятся в базе, правка — новая версия."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import db, journal
from .auth import Actor, get_actor, require_board_admin
from .errors import KNOWN_FIELDS, not_found

LABELS = {
    "instruction": "Инструкция генератора", "plan": "Инструкция «Собрать план»", "first": "Первый кадр",
    "last": "Последний кадр", "video_fl": "Видео: первый + последний", "video_f": "Видео: только первый",
    "loop": "Луп", "rework": "Правка по комментарию", "simplify": "Упростить",
}


class TemplateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    body: str = Field(min_length=1, max_length=20000)
    note: str | None = Field(None, max_length=500)


KNOWN_FIELDS.update(TemplateIn.model_fields)


def current(conn: sqlite3.Connection, key: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM prompt_templates WHERE key = ? ORDER BY version DESC LIMIT 1", (key,)).fetchone()
    if row is None:
        raise not_found("Каркас", key, "Список каркасов: GET /api/templates.")
    return row


def _out(row: sqlite3.Row) -> dict:
    return {"key": row["key"], "label": LABELS.get(row["key"], row["key"]), "version": row["version"],
            "body": row["body"], "note": row["note"], "author": row["author"], "created_at": row["created_at"]}


router = APIRouter(tags=["Промты"])


@router.get("/api/templates", summary="Каркасы этапов и инструкции — действующие версии")
def list_templates(_actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    items = [_out(current(conn, key)) for key in LABELS]
    return {"items": items, "count": len(items)}


@router.get("/api/templates/{key}", summary="Каркас: действующая версия и история")
def read_template(key: str, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    out = _out(current(conn, key))
    out["history"] = [_out(r) for r in conn.execute(
        "SELECT * FROM prompt_templates WHERE key = ? ORDER BY version DESC", (key,))]
    return out


@router.put("/api/templates/{key}", summary="Изменить каркас — новая версия (администратор доски)")
def save_template(key: str, body: TemplateIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Менять каркасы и инструкции")
    with db.tx(conn):
        row = current(conn, key)
        if body.body.strip() != row["body"].strip():
            conn.execute("INSERT INTO prompt_templates (key, version, body, note, author, author_kind, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (key, row["version"] + 1, body.body.strip(), body.note, actor.name, actor.kind, db.now()))
            journal.log(conn, actor, "template", project_id=None, field=key, old={"version": row["version"]},
                        new={"version": row["version"] + 1})
    return _out(current(conn, key))

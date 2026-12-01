"""Журнал изменений: кто, что, когда, старое и новое значение."""

from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, Query

from . import db, events
from .auth import Actor, get_actor

ACTIONS = {
    "project_create": "создал проект",
    "project_update": "изменил шапку",
    "project_delete": "удалил проект",
    "input_upload": "загрузил вводный файл",
    "create": "создал шот",
    "update": "изменил",
    "status": "сменил статус",
    "file": "загрузил файл",
    "file_current": "выбрал текущую версию",
    "file_delete": "удалил файл",
    "clear_frames": "очистил кадры",
    "clear_prompts": "очистил промты",
    "clear_all": "очистил кадры, видео и промты",
    "claim": "взял в работу",
    "release": "освободил",
    "comment": "оставил комментарий",
    "reorder": "переставил шоты",
    "plan": "сохранил план шота",
    "prompt": "сохранил версию промта",
    "prompt_proposed": "предложил версию промта",
    "prompt_current": "выбрал версию промта",
    "attachments": "изменил вложения",
    "template": "изменил каркас",
    "tool_create": "добавил инструмент",
    "tool_update": "изменил инструмент",
    "tool_delete": "убрал инструмент",
    "import": "импортировал раскадровку",
    "export": "сохранил экспорт в export\\",
    "delete": "удалил шот",
    "transcript": "сохранил расшифровку",
    "transcript_current": "выбрал версию расшифровки",
    "ai_settings_update": "изменил настройки провайдеров",
    "agent_key_create": "выдал ключ агенту",
    "agent_role_update": "изменил уровень агента",
    "agent_key_revoke": "отозвал ключ агента",
}


def _dump(value):
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _load(value):
    return None if value is None else json.loads(value)


def log(conn: sqlite3.Connection, actor: Actor, action: str, *, project_id: int | None,
        shot_id: int | None = None, field: str | None = None, old=None, new=None) -> int:
    ts = db.now()
    cur = conn.execute(
        "INSERT INTO journal (ts, actor, actor_kind, via, project_id, shot_id, action, field, old_value, new_value) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (ts, actor.name, actor.kind, actor.via, project_id, shot_id, action, field, _dump(old), _dump(new)),
    )
    event = {"id": cur.lastrowid, "ts": ts, "actor": actor.name, "actor_kind": actor.kind, "client": actor.client,
             "project_id": project_id, "shot_id": shot_id, "action": action, "field": field}
    if action == "status":  # чтобы интерфейс сразу написал «R7 → Видео готово»
        event.update(old=old, new=new)
    events.record(conn, event)
    return cur.lastrowid


def entries(conn: sqlite3.Connection, *, project_id: int | None = None, shot_id: int | None = None,
            limit: int = 100, before_id: int | None = None) -> list[dict]:
    where, args = [], []
    if project_id is not None:
        where.append("j.project_id = ?")
        args.append(project_id)
    if shot_id is not None:
        where.append("j.shot_id = ?")
        args.append(shot_id)
    if before_id is not None:
        where.append("j.id < ?")
        args.append(before_id)
    sql = ("SELECT j.*, s.code AS shot_code FROM journal j LEFT JOIN shots s ON s.id = j.shot_id"
           + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY j.id DESC LIMIT ?")
    rows = conn.execute(sql, (*args, limit)).fetchall()
    return [
        {
            "id": r["id"], "ts": r["ts"], "actor": r["actor"], "actor_kind": r["actor_kind"], "via": r["via"],
            "project_id": r["project_id"], "shot_id": r["shot_id"], "shot_code": r["shot_code"],
            "action": r["action"], "action_label": ACTIONS.get(r["action"], r["action"]),
            "field": r["field"], "old": _load(r["old_value"]), "new": _load(r["new_value"]),
        }
        for r in rows
    ]


router = APIRouter(tags=["Журнал"])


@router.get("/api/projects/{project_id}/journal", summary="Журнал изменений проекта (новые сверху)")
def project_journal(project_id: int, limit: int = Query(100, ge=1, le=1000), before_id: int | None = None,
                    _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    items = entries(conn, project_id=project_id, limit=limit, before_id=before_id)
    return {"items": items, "count": len(items)}


@router.get("/api/shots/{shot_id}/journal", summary="Журнал изменений шота (новые сверху)")
def shot_journal(shot_id: int, limit: int = Query(100, ge=1, le=1000), before_id: int | None = None,
                 _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    items = entries(conn, shot_id=shot_id, limit=limit, before_id=before_id)
    return {"items": items, "count": len(items)}

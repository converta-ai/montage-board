"""Журнал запросов агента по шаблону маршрута без тела или заголовков."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

from fastapi import Request

from . import db
from .auth import Actor, agent_token, identify_agent

RESOURCE_IDS = {"project_id", "shot_id", "version_id", "file_id", "tool_id"}


def record(conn: sqlite3.Connection, actor: Actor, action: str, target: str, status: int, *,
           resources: dict | None = None, outcome: str = "response") -> None:
    conn.execute(
        "INSERT INTO agent_audit (ts, actor, role, action, target, status, resources, outcome) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (db.now(), actor.name, actor.role, action, target, status, json.dumps(resources or {}), outcome),
    )


def response(request: Request, status: int) -> None:
    actor = getattr(request.state, "agent", None)
    if actor is None and (key := agent_token(request)):
        actor = identify_agent(request, key)
    if actor is None:
        return
    route = request.scope.get("route")
    path = getattr(route, "path", "(без маршрута)")
    resources = {name: int(value) for name, value in request.path_params.items()
                 if name in RESOURCE_IDS and isinstance(value, (str, int))
                 and str(value).isascii() and str(value).isdigit() and len(str(value)) <= 19}
    with closing(db.connect()) as conn:
        record(conn, actor, request.method, path, status, resources=resources)


def entries(conn: sqlite3.Connection, limit: int, before_id: int | None) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM agent_audit WHERE (? IS NULL OR id < ?) ORDER BY id DESC LIMIT ?",
        (before_id, before_id, limit),
    )
    return [{**dict(row), "resources": json.loads(row["resources"])} for row in rows]

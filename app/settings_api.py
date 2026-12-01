"""Управление ключами, уровнями доступа и журналом агентов."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from . import agent_audit, db, journal
from .auth import Actor, get_actor, local_human_enabled, require_human, require_local_human
from .errors import KNOWN_FIELDS, ApiError, not_found
from .keys import agent_keys, mask

Role = Literal["read", "comment", "generate", "admin"]


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    role: Role = "read"


class AgentRole(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Role


KNOWN_FIELDS.update(AgentCreate.model_fields, AgentRole.model_fields)
router = APIRouter(tags=["Настройки"])


def _require_owner(actor: Actor) -> None:
    if local_human_enabled():
        require_local_human(actor, "Настройки ключей")
    else:
        require_human(actor, "Настройки ключей")


@router.get("/api/settings/agents", summary="Агенты, уровни доступа и маски токенов")
def list_agents(actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    _require_owner(actor)
    seen = dict(conn.execute("SELECT name, last_seen_at FROM agent_activity").fetchall())
    items = [{"name": n, "key_masked": mask(entry.key), "role": entry.role, "legacy": entry.legacy,
              "last_seen_at": seen.get(n)} for n, entry in agent_keys.entries().items()]
    return {"items": items, "count": len(items)}


@router.get("/api/settings/agents/audit", summary="Действия агентов и результат запросов")
def audit(actor: Actor = Depends(get_actor), conn=Depends(db.get_db),
          limit: int = Query(50, ge=1, le=200), before_id: int | None = Query(None, gt=0)) -> dict:
    _require_owner(actor)
    items = agent_audit.entries(conn, limit, before_id)
    return {"items": items, "count": len(items)}


@router.post("/api/settings/agents", status_code=201, summary="Выдать ключ новому агенту")
def create_agent(body: AgentCreate, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    _require_owner(actor)
    with db.tx(conn):
        try:
            key = agent_keys.create(body.name, body.role)
        except ValueError as exc:
            raise ApiError(400, "invalid_agent_name", str(exc)) from None
        name = body.name.strip().lower()
        journal.log(conn, actor, "agent_key_create", project_id=None, field=name, new={"role": body.role})
    storage = "защищён Windows" if agent_keys.protected_file else "записан в .env"
    return {"name": name, "key": key, "role": body.role,
            "note": f"Ключ показывается один раз. Он {storage}. Отозвать его можно в настройках."}


@router.patch("/api/settings/agents/{name}", summary="Изменить уровень доступа агента")
def set_agent_role(name: str, body: AgentRole, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    _require_owner(actor)
    with db.tx(conn):
        old = agent_keys.entries().get(name)
        if not old or not agent_keys.set_role(name, body.role):
            raise not_found("Агент", f"«{name}»")
        if old.role != body.role or old.legacy:
            journal.log(conn, actor, "agent_role_update", project_id=None, field=name,
                        old={"role": old.role, "legacy": old.legacy}, new={"role": body.role, "legacy": False})
    return {"name": name, "role": body.role, "legacy": False}


@router.delete("/api/settings/agents/{name}", summary="Отозвать ключ агента")
def revoke_agent(name: str, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    _require_owner(actor)
    with db.tx(conn):
        if not agent_keys.revoke(name):
            raise not_found("Агент", f"«{name}»")
        journal.log(conn, actor, "agent_key_revoke", project_id=None, field=name)
    return {"revoked": True, "name": name}

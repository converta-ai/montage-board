"""Настройки: ключи агентов. Только владелец и только на самом ПК."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict

from . import db, journal
from .auth import Actor, get_actor, require_local_human
from .errors import KNOWN_FIELDS, ApiError, not_found
from .keys import agent_keys, mask


class AgentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str


KNOWN_FIELDS.update(AgentCreate.model_fields)

router = APIRouter(tags=["Настройки"])


@router.get("/api/settings/agents", summary="Агенты и их ключи (ключи скрыты)")
def list_agents(actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_local_human(actor, "Настройки ключей")
    seen = dict(conn.execute("SELECT name, last_seen_at FROM agent_activity").fetchall())
    items = [{"name": n, "key_masked": mask(k), "last_seen_at": seen.get(n)} for n, k in agent_keys.all().items()]
    return {"items": items, "count": len(items)}


@router.post("/api/settings/agents", status_code=201, summary="Выдать ключ новому агенту")
def create_agent(body: AgentCreate, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_local_human(actor, "Настройки ключей")
    try:
        key = agent_keys.create(body.name)
    except ValueError as e:
        raise ApiError(400, "invalid_agent_name", str(e)) from None
    name = body.name.strip().lower()
    journal.log(conn, actor, "agent_key_create", project_id=None, field=name)
    return {"name": name, "key": key,
            "note": "Ключ показывается один раз. Он записан в .env; отозвать — здесь же, в «Настройках»."}


@router.delete("/api/settings/agents/{name}", summary="Отозвать ключ агента")
def revoke_agent(name: str, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_local_human(actor, "Настройки ключей")
    if not agent_keys.revoke(name):
        raise not_found("Агент", f"«{name}»")
    journal.log(conn, actor, "agent_key_revoke", project_id=None, field=name)
    return {"revoked": True, "name": name}

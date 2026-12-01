"""Маршруты процессов в SQLite, параметры соединения и секреты на сервере."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
from dotenv import dotenv_values
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import db, desktop_profile, journal
from .ai_providers import PROCESSES, Connection, ProviderError, adapters
from .auth import Actor, get_actor, require_human
from .config import APP_DIR, Settings, settings
from .errors import KNOWN_FIELDS, ApiError, not_found

ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
MODEL_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_./:@+-]{0,199}$"
LEGACY_PROVIDER = "gateway"


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = Field(pattern=ID_PATTERN)
    model: str = Field(pattern=MODEL_PATTERN)


class Routing(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["simple", "advanced"] = "simple"
    default: Selection | None = None
    routes: dict[str, Selection] = Field(default_factory=dict)


KNOWN_FIELDS.update(Selection.model_fields, Routing.model_fields)


@dataclass(frozen=True)
class Provider:
    adapter: str
    url: str
    key: str
    timeout: int
    models: dict[str, frozenset[str]]

    def connection(self, transport: httpx.BaseTransport | None = None) -> Connection:
        return Connection(self.url, self.key, self.timeout, transport)


def _read_key(path: str | Path | None) -> str:
    try:
        return Path(path).read_text(encoding="utf-8").strip() if path else ""
    except (OSError, ValueError):
        return ""


def _env_object(name: str) -> dict:
    try:
        data = json.loads(os.getenv(name) or "{}")
        if isinstance(data, dict):
            return data
    except ValueError:
        pass
    raise RuntimeError(f"Некорректный JSON в {name}.")


def prompt_default_model() -> str:
    model = os.getenv("AI_PROMPT_MODEL")
    if model is None:
        model = dotenv_values(APP_DIR / ".env.example", encoding="utf-8").get("AI_PROMPT_MODEL") or ""
    return model.strip()


def valid_model(name: str) -> bool:
    return re.fullmatch(MODEL_PATTERN, name) is not None


def catalog(config: Settings | None = None, routing: Routing | None = None) -> dict[str, Provider]:
    config = config or settings
    if config.desktop_home:
        data = desktop_profile.load(config.desktop_home).get("provider")
        if not data:
            return {}
        return {desktop_profile.PROVIDER_ID: Provider(
            "openai_compatible", data["url"], data["key"], config.llm_timeout,
            {model: frozenset(processes) for model, processes in data["models"].items()},
        )}
    gateway_models = {model: frozenset({"prompt"}) for model in (config.llm_model, prompt_default_model()) if model}
    if routing:
        for choice in (routing.default, routing.routes.get("prompt")):
            if choice and choice.provider == LEGACY_PROVIDER:
                gateway_models[choice.model] = frozenset({"prompt"})
    providers = {
        LEGACY_PROVIDER: Provider("openai_compatible", config.llm_url, _read_key(config.llm_key_file),
                                  config.llm_timeout, gateway_models),
    }
    try:
        for name, item in _env_object("AI_PROVIDER_CONFIG").items():
            if not re.fullmatch(ID_PATTERN, name):
                raise ValueError
            adapter = item["adapter"]
            supported = adapters()[adapter].processes
            url = httpx.URL(item["url"])
            if url.scheme not in ("http", "https") or not url.host:
                raise ValueError
            models = {}
            for model, processes in item["models"].items():
                if not valid_model(model) or not isinstance(processes, list):
                    raise ValueError
                capabilities = frozenset(processes)
                if not capabilities or not capabilities <= supported or not capabilities <= PROCESSES.keys():
                    raise ValueError
                models[model] = capabilities
            key = os.getenv(item.get("key_env") or "", "").strip() or _read_key(item.get("key_file"))
            timeout = int(item.get("timeout", config.llm_timeout))
            if timeout < 1:
                raise ValueError
            providers[name] = Provider(adapter, str(url), key, timeout, models)
    except (KeyError, AttributeError, TypeError, ValueError, httpx.InvalidURL):
        raise RuntimeError("Некорректная запись в AI_PROVIDER_CONFIG.") from None
    return providers


def defaults() -> Routing:
    try:
        routing = _env_object("AI_DEFAULT_ROUTING")
        if not routing and (model := prompt_default_model()):
            routing = {"default": {"provider": LEGACY_PROVIDER, "model": model}}
        return Routing.model_validate(routing)
    except ValueError:
        raise RuntimeError("Некорректный маршрут в AI_DEFAULT_ROUTING.") from None


def seed(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT id FROM ai_settings WHERE id = 1").fetchone() is None:
        conn.execute("INSERT OR IGNORE INTO ai_settings (id, routing) VALUES (1, ?)", (defaults().model_dump_json(),))


def migrate_prompt_default(conn: sqlite3.Connection) -> None:
    # Обновляем стартовый маршрут первой версии, если человек его ещё не менял.
    conn.execute(
        "UPDATE ai_settings SET routing = ? WHERE id = 1 AND routing = ? "
        "AND NOT EXISTS (SELECT 1 FROM journal WHERE action = 'ai_settings_update')",
        (defaults().model_dump_json(), Routing().model_dump_json()),
    )


def load(conn: sqlite3.Connection) -> Routing:
    row = conn.execute("SELECT routing FROM ai_settings WHERE id = 1").fetchone()
    return Routing.model_validate_json(row[0])


def select(conn: sqlite3.Connection, process: str, config: Settings | None = None) -> tuple[Selection, Provider]:
    config = config or settings
    routing = load(conn)
    return _select(routing, catalog(config, routing), process, config)


def _select(routing: Routing, providers: dict[str, Provider], process: str, config: Settings) -> tuple[Selection, Provider]:
    choice = routing.default if routing.mode == "simple" else routing.routes.get(process)
    if choice is None and process == "prompt" and routing.mode == "simple":
        choice = Selection(provider=LEGACY_PROVIDER, model=config.llm_model)
    provider = providers.get(choice.provider) if choice else None
    if not provider or process not in provider.models.get(choice.model, ()):
        raise ApiError(409, "ai_process_unavailable", "Для процесса нет совместимой модели.", process=process)
    return choice, provider


def _public(conn: sqlite3.Connection) -> dict:
    routing = load(conn)
    providers = catalog(routing=routing)
    active = {}
    for process in PROCESSES:
        try:
            choice, _ = _select(routing, providers, process, settings)
            active[process] = choice.model_dump()
        except ApiError:
            active[process] = None
    return {
        **routing.model_dump(), "active": active, "processes": PROCESSES,
        "providers": [{"id": name, "adapter": provider.adapter, "key_masked": "••••••••" if provider.key else None,
                       "models": [{"id": model, "processes": sorted(processes)}
                                  for model, processes in provider.models.items()]}
                      for name, provider in providers.items()],
    }


def _validate(routing: Routing, old: Routing) -> None:
    providers = catalog(routing=old)
    for process, choice in [(None, routing.default), *routing.routes.items()]:
        if process is not None and process not in PROCESSES:
            raise ApiError(422, "ai_unknown_process", "Этот процесс не поддерживается.")
        if choice is None:
            continue
        provider = providers.get(choice.provider)
        processes = provider.models.get(choice.model, ()) if provider else ()
        if not processes or (process is not None and process not in processes):
            raise ApiError(422, "ai_invalid_route", "Модель недоступна для выбранного процесса.", process=process)


router = APIRouter(prefix="/api/settings/ai", tags=["Настройки"])


@router.get("")
def get_settings(actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Просматривать настройки провайдеров")
    return _public(conn)


@router.patch("")
def save_settings(body: Routing, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Менять настройки провайдеров")
    with db.tx(conn):
        old = load(conn)
        body = Routing.model_validate({**old.model_dump(), **body.model_dump(exclude_unset=True)})
        _validate(body, old)
        if old != body:
            conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (body.model_dump_json(),))
            journal.log(conn, actor, "ai_settings_update", project_id=None, old=old.model_dump(), new=body.model_dump())
        return _public(conn)


@router.post("/providers/{provider_id}/check")
def check_provider(provider_id: str, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Проверять подключение провайдеров")
    provider = catalog(routing=load(conn)).get(provider_id)
    if not provider:
        raise not_found("Провайдер", provider_id)
    if provider_id == LEGACY_PROVIDER and not provider.key:
        return {"reachable": False, "models": []}
    return connection_status(provider)


def connection_status(provider: Provider, transport: httpx.BaseTransport | None = None) -> dict:
    if not provider.url:
        return {"reachable": False, "models": []}
    try:
        models = adapters()[provider.adapter].check(provider.connection(transport))
    except (ProviderError, httpx.HTTPError, ValueError):
        return {"reachable": False, "models": []}
    return {"reachable": True, "models": sorted(set(models) & provider.models.keys())}

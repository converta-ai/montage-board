"""One-time setup for the installed Windows profile."""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from . import ai_settings, db, desktop_profile, journal
from .ai_providers import PROCESSES, Connection, ProviderError, adapters
from .auth import Actor, get_actor, require_local_human
from .config import APP_DIR, settings
from .errors import ApiError

_lock = threading.Lock()
Model = Annotated[str, Field(pattern=ai_settings.MODEL_PATTERN)]


class ProviderIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: str = Field(min_length=1, max_length=2048)
    key: SecretStr = Field(min_length=1, max_length=4096)


class SetupIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    projects: str = Field(min_length=1, max_length=4096)
    provider: ProviderIn | None = None
    mode: Literal["simple", "advanced"] = "simple"
    models: dict[str, Model] = Field(default_factory=dict, max_length=len(PROCESSES))


def profile(actor: Actor) -> dict:
    if not settings.desktop_home:
        raise ApiError(404, "setup_unavailable", "Мастер доступен в установленной версии для Windows.")
    require_local_human(actor, "Первый запуск")
    return desktop_profile.load(settings.desktop_home)


def connection(body: ProviderIn) -> Connection:
    try:
        url = httpx.URL(body.url)
    except httpx.InvalidURL:
        url = httpx.URL("")
    local = url.host in ("localhost", "127.0.0.1")
    if (not url.host or url.userinfo or url.fragment or
            not (url.scheme == "https" or (url.scheme == "http" and local))):
        raise ApiError(422, "setup_provider_url", "Укажите HTTPS-адрес API или HTTP-адрес на localhost.")
    return Connection(str(url), body.key.get_secret_value(), settings.llm_timeout)


router = APIRouter(prefix="/api/setup", tags=["Установка"])


@router.get("")
def status(actor: Actor = Depends(get_actor)) -> dict:
    current = profile(actor)
    return {
        "complete": bool(current), "projects": str(settings.projects_root),
        "provider_configured": bool(current.get("provider")), "processes": PROCESSES,
    }


@router.post("/check")
def check(body: ProviderIn, actor: Actor = Depends(get_actor)) -> dict:
    if profile(actor).get("provider"):
        raise ApiError(409, "setup_complete", "Провайдер уже настроен.")
    target = connection(body)
    try:
        models = adapters()["openai_compatible"].check(target)
    except (ProviderError, httpx.HTTPError, ValueError):
        return {"reachable": False, "models": []}
    return {"reachable": True, "models": sorted({
        model for model in models if ai_settings.valid_model(model) and model != target.key
    })}


@router.post("")
def complete(body: SetupIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    with _lock:
        current = profile(actor)
        if current.get("provider") or (current and not body.provider):
            raise ApiError(409, "setup_complete", "Мастер уже завершён.")
        folder = Path(current["projects"]) if current else Path(body.projects).expanduser()
        if not folder.is_absolute():
            raise ApiError(422, "setup_projects_path", "Укажите полный путь к папке проектов.")
        try:
            folder = folder.resolve()
        except (OSError, ValueError, RuntimeError):
            raise ApiError(422, "setup_projects_path", "Эту папку проектов нельзя открыть.") from None
        home = settings.desktop_home.resolve()
        program = Path(sys.executable).parent if getattr(sys, "frozen", False) else APP_DIR
        private_dirs = (settings.data_dir, settings.backup_dir, home / "logs", program)
        if home.is_relative_to(folder) or any(folder.is_relative_to(path.resolve()) for path in private_dirs):
            raise ApiError(422, "setup_projects_path", "Выберите папку за пределами системных каталогов доски.")
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise ApiError(422, "setup_projects_path", "Эту папку проектов нельзя открыть или создать.") from None

        routing = ai_settings.Routing(mode="advanced")
        provider = None
        if body.provider:
            if not body.models or not body.models.keys() <= PROCESSES.keys():
                raise ApiError(422, "setup_models", "Выберите модель хотя бы для одного процесса.")
            route_models: dict[str, list[str]] = {}
            for process, model in body.models.items():
                route_models.setdefault(model, []).append(process)
            target = connection(body.provider)
            if body.mode == "simple":
                if len(route_models) != 1:
                    raise ApiError(422, "setup_models", "В простом режиме нужна одна общая модель.")
                routing = ai_settings.Routing(default=ai_settings.Selection(
                    provider=desktop_profile.PROVIDER_ID, model=next(iter(route_models))))
            else:
                routing.routes = {
                    process: ai_settings.Selection(provider=desktop_profile.PROVIDER_ID, model=model)
                    for process, model in body.models.items()
                }
            provider = {"url": target.url, "key": target.key, "models": route_models}
        elif body.models:
            raise ApiError(422, "setup_models", "Сначала укажите провайдера ИИ.")

        with db.tx(conn):
            previous = ai_settings.load(conn)
            conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (routing.model_dump_json(),))
            journal.log(conn, actor, "ai_settings_update", project_id=None,
                        old=previous.model_dump(), new=routing.model_dump())
        try:
            desktop_profile.save(settings.desktop_home, {"projects": str(folder), "provider": provider})
        except (OSError, RuntimeError):
            with db.tx(conn):
                conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (previous.model_dump_json(),))
                journal.log(conn, actor, "ai_settings_update", project_id=None,
                            old=routing.model_dump(), new=previous.model_dump())
            raise ApiError(500, "setup_save_failed", "Windows не смогла сохранить защищённый профиль.") from None
    return {"complete": True}

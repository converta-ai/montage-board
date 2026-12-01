"""Маршрут промтов и учёт вызовов модели."""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends

from . import ai_settings, db
from .ai_providers import ProviderError, Reply, Request, adapters
from .auth import Actor, get_actor
from .config import settings
from .errors import ApiError

log = logging.getLogger("uvicorn.error")
_transport: httpx.BaseTransport | None = None  # тесты подставляют свой


def _record(conn: sqlite3.Connection, actor: Actor, purpose: str, shot_id: int | None, model: str, status: str,
            seconds: float, reply: Reply | None = None) -> None:
    conn.execute(
        "INSERT INTO llm_calls (ts, actor, purpose, shot_id, model, status, tokens_in, tokens_out, cost_usd, seconds) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (db.now(), actor.name, purpose, shot_id, model, status, reply.tokens_in if reply else None,
         reply.tokens_out if reply else None, reply.cost_usd if reply else None, round(seconds, 2)),
    )
    log.info("модель %s: %s, шот %s, %s, %.1f с", model, purpose, shot_id, status, seconds)


def _error(error: ProviderError) -> ApiError:
    if error.budget:
        return ApiError(429, "llm_budget_exceeded", "Бюджет модели для доски исчерпан.")
    if error.upstream_status == 429:
        return ApiError(429, "llm_rate_limited", "Слишком частые запросы к модели.", "Повторите через минуту.")
    if error.status in ("пусто", "обрезан", "некорректный ответ"):
        return ApiError(424, "llm_bad_answer", "Модель вернула пустой, обрезанный или некорректный ответ.")
    return ApiError(424, "llm_failed", "Не удалось получить ответ от модели.", "Повторите позже.", reason=error.status)


def _selection(conn: sqlite3.Connection, process: str):
    choice, provider = ai_settings.select(conn, process, settings)
    if not provider.url or (choice.provider == ai_settings.LEGACY_PROVIDER and not provider.key):
        raise ApiError(409, "llm_not_configured", "Генерация на доске не настроена: нет ключа модели.",
                       "Соберите промт по пакету или настройте провайдера.")
    return choice, provider


def run(conn: sqlite3.Connection, actor: Actor, *, purpose: str, shot_id: int | None, process: str, user: str,
        system: str = "", images: list[str] | None = None, temperature: float = 0.3,
        schema: dict | None = None, source: Path | None = None, timeout: int | None = None,
        destination: Path | None = None, max_bytes: int = 0) -> Reply:
    choice, provider = _selection(conn, process)
    request = Request(process, choice.model, system, user, temperature,
                      tuple(images or ()), settings.llm_thinking, schema, source, destination, max_bytes)
    connection = provider.connection(_transport)
    if timeout is not None:
        connection = replace(connection, timeout=min(timeout, connection.timeout))
    adapter = adapters()[provider.adapter]
    fallback = settings.llm_model if process == "prompt" and choice.provider == ai_settings.LEGACY_PROVIDER else None
    if fallback == choice.model:
        fallback = None
    for model in (choice.model, fallback):
        if not model:
            break
        started = time.monotonic()
        try:
            reply = adapter.run(connection, replace(request, model=model))
        except ProviderError as error:
            _record(conn, actor, purpose, shot_id, model, error.status, time.monotonic() - started)
            if error.model_missing and model == choice.model and fallback:
                continue
            raise _error(error) from None
        _record(conn, actor, purpose, shot_id, model, "ok", time.monotonic() - started, reply)
        return reply
    raise ApiError(424, "llm_failed", "Не удалось получить ответ от модели.")

def complete(conn: sqlite3.Connection, actor: Actor, *, purpose: str, shot_id: int | None, system: str, user: str,
             images: list[str] | None = None, temperature: float = 0.3, schema: dict | None = None,
             timeout: int | None = None) -> Reply:
    return run(conn, actor, purpose=purpose, shot_id=shot_id, process="prompt", system=system, user=user,
               images=images if settings.llm_vision else None, temperature=temperature, schema=schema, timeout=timeout)


router = APIRouter(tags=["Промты"])


@router.get("/api/llm/status", summary="Генерация на доске: настроена ли, отвечает ли шлюз, сколько потрачено")
def status(_actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    out = {"model": None, "vision": settings.llm_vision, "thinking": settings.llm_thinking,
           "configured": False, "reachable": False, "models": []}
    try:
        choice, provider = _selection(conn, "prompt")
        out.update(model=choice.model, configured=True)
        out.update(ai_settings.connection_status(provider, _transport))
    except ApiError:
        pass
    calls, spent = conn.execute("SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()
    # «Переписать ИИ» идёт тем же маршрутом prompt: нет маршрута — нет кнопки (правило «без заглушек»).
    out.update(calls=calls, spent_usd=round(spent, 6), prompt_edit=out["configured"])
    return out

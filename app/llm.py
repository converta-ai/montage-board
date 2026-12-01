"""Вызов модели через LiteLLM на этом сервере — по отдельному виртуальному ключу доски.

Ключ читается из файла (systemd LoadCredential) и никуда не выводится: ни в журнал, ни в ответы.
Учёт расхода — таблица llm_calls; предел расхода держит сам LiteLLM (бюджет и частота на ключе).
"""

from __future__ import annotations

import logging
import re
import sqlite3
import time
from dataclasses import dataclass

import httpx
from fastapi import APIRouter, Depends

from . import db
from .auth import Actor, get_actor
from .config import settings
from .errors import ApiError

log = logging.getLogger("uvicorn.error")
MAX_TOKENS = 10000  # рассуждающая модель тратит на скрытые рассуждения тысячи токенов

_transport: httpx.BaseTransport | None = None  # тесты подставляют свой


@dataclass(frozen=True)
class Reply:
    text: str
    model: str
    cost_usd: float | None
    tokens_in: int | None
    tokens_out: int | None
    seconds: float


def _key() -> str:
    try:
        value = settings.llm_key_file.read_text(encoding="utf-8").strip() if settings.llm_key_file else ""
    except OSError:
        value = ""
    if not value:
        raise ApiError(409, "llm_not_configured", "Генерация на доске не настроена: нет ключа модели.",
                       "Соберите промт сами: GET /api/shots/{id}/prompt-package, затем POST /api/shots/{id}/prompts.")
    return value


def _clean(text: object) -> str:
    """Сообщение шлюза без ключей и хешей — для details."""
    return re.sub(r"sk-\S+|[0-9a-f]{32,}", "***", str(text or ""))[:200]


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(base_url=settings.llm_url, timeout=httpx.Timeout(timeout, connect=5.0), trust_env=False,
                        transport=_transport, headers={"Authorization": f"Bearer {_key()}"})


def _record(conn: sqlite3.Connection, actor: Actor, purpose: str, shot_id: int | None, status: str, seconds: float,
            tokens_in=None, tokens_out=None, cost=None) -> None:
    conn.execute("INSERT INTO llm_calls (ts, actor, purpose, shot_id, model, status, tokens_in, tokens_out, cost_usd, "
                 "seconds) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (db.now(), actor.name, purpose, shot_id, settings.llm_model, status, tokens_in, tokens_out, cost,
                  round(seconds, 2)))
    log.info("модель %s: %s, шот %s, %s, %.1f с, $%s", settings.llm_model, purpose, shot_id, status, seconds, cost)


def _upstream_error(status: int, message: str) -> ApiError:
    low = message.lower()
    if "budget" in low:
        return ApiError(429, "llm_budget_exceeded", "Бюджет модели для доски исчерпан.",
                        "Соберите промт сами по пакету (GET /api/shots/{id}/prompt-package) или дождитесь нового периода.")
    if status == 429:
        return ApiError(429, "llm_rate_limited", "Слишком частые запросы к модели.", "Повторите через минуту.")
    return ApiError(424, "llm_failed", f"Модель не ответила (шлюз вернул {status}).",
                    "Повторите позже или соберите промт сами по пакету.", upstream=_clean(message))


def complete(conn: sqlite3.Connection, actor: Actor, *, purpose: str, shot_id: int | None, system: str, user: str,
             images: list[str] | None = None, temperature: float = 0.3) -> Reply:
    """Один запрос к модели. images — data:-ссылки; передаются, только если включена настройка LLM_VISION."""
    content: object = user
    if images and settings.llm_vision:
        content = [{"type": "text", "text": user},
                   *({"type": "image_url", "image_url": {"url": url}} for url in images)]
    body = {"model": settings.llm_model, "max_tokens": MAX_TOKENS, "temperature": temperature,
            "disable_fallbacks": True,  # только выбранная модель, без запасных маршрутов шлюза
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}]}
    if not settings.llm_thinking:
        body["thinking"] = {"type": "disabled"}
    started = time.monotonic()
    try:
        with _client(settings.llm_timeout) as client:
            r = client.post("/v1/chat/completions", json=body)
    except httpx.HTTPError as e:
        _record(conn, actor, purpose, shot_id, "нет связи", time.monotonic() - started)
        raise ApiError(424, "llm_failed", f"Нет связи с моделью: {type(e).__name__}.",
                       "Повторите позже или соберите промт сами по пакету.") from None
    seconds = time.monotonic() - started
    try:
        data = r.json()
    except ValueError:
        data = {}
    if r.status_code != 200:
        message = str((data.get("error") or {}).get("message") or "") if isinstance(data, dict) else ""
        _record(conn, actor, purpose, shot_id, f"ошибка {r.status_code}", seconds)
        raise _upstream_error(r.status_code, message)

    usage = data.get("usage") or {}
    try:
        cost = float(r.headers.get("x-litellm-response-cost") or "")
    except ValueError:
        cost = None
    choice = (data.get("choices") or [{}])[0]
    text = ((choice.get("message") or {}).get("content") or "").strip()
    cut = choice.get("finish_reason") == "length"
    _record(conn, actor, purpose, shot_id, "обрезан" if cut else "ok" if text else "пусто", seconds,
            usage.get("prompt_tokens"), usage.get("completion_tokens"), cost)
    if cut or not text:
        raise ApiError(424, "llm_bad_answer", "Модель вернула " + ("обрезанный" if cut else "пустой") + " ответ.",
                       "Повторите запрос.")
    return Reply(text, settings.llm_model, cost, usage.get("prompt_tokens"), usage.get("completion_tokens"), seconds)


router = APIRouter(tags=["Промты"])


@router.get("/api/llm/status", summary="Генерация на доске: настроена ли, отвечает ли шлюз, сколько потрачено")
def status(_actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    """Бесплатная проверка: список моделей ключа. Сама модель не вызывается."""
    out = {"model": settings.llm_model, "vision": settings.llm_vision, "thinking": settings.llm_thinking, "configured": True, "reachable": False,
           "models": []}
    try:
        with _client(5) as client:
            r = client.get("/v1/models")
        out["reachable"] = r.status_code == 200
        out["models"] = [m.get("id") for m in r.json().get("data", [])] if r.status_code == 200 else []
    except ApiError:
        out["configured"] = False
    except (httpx.HTTPError, ValueError):
        pass
    calls, spent = conn.execute("SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM llm_calls").fetchone()
    from . import prompt_editor
    out.update(calls=calls, spent_usd=round(spent, 6), prompt_edit=prompt_editor.configured())
    return out

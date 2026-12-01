"""ИИ-правка через внутренний вебхук n8n (PROMPT_EDIT_WEBHOOK_URL + файл секрета)."""

from __future__ import annotations

import asyncio

import httpx

from .config import settings
from .errors import ApiError

TIMEOUT = 60


def _secret() -> str:
    try:
        path = settings.prompt_edit_secret_file
        return path.read_text(encoding="utf-8").strip() if path else ""
    except OSError:
        return ""


def configured() -> bool:
    """Включена ли ИИ-правка: заданы адрес вебхука и непустой секрет. Иначе кнопки нет."""
    return bool(settings.prompt_edit_url and _secret())


async def rewrite(payload: dict) -> dict:
    secret = _secret()
    if not secret or not settings.prompt_edit_url:
        raise ApiError(503, "prompt_edit_not_configured",
                       "ИИ-правка недоступна: не заданы PROMPT_EDIT_WEBHOOK_URL или секрет вебхука.")

    try:
        async with asyncio.timeout(TIMEOUT), httpx.AsyncClient(
            timeout=httpx.Timeout(TIMEOUT, connect=5), trust_env=False, follow_redirects=False
        ) as client:
            response = await client.post(settings.prompt_edit_url, json=payload, headers={"Authorization": f"Bearer {secret}"})
    except (TimeoutError, httpx.TimeoutException):
        raise ApiError(504, "prompt_edit_timeout", "ИИ-правка не ответила за 60 секунд. Повторите позже.") from None
    except httpx.HTTPError:
        raise ApiError(502, "prompt_edit_unavailable", "Нет связи с n8n. Повторите позже.") from None

    if response.status_code in (401, 403):
        raise ApiError(502, "prompt_edit_auth", "n8n отклонил авторизацию ИИ-правки.")
    if response.status_code != 200:
        raise ApiError(502, "prompt_edit_failed", f"ИИ-правка не выполнена: n8n вернул HTTP {response.status_code}.")
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict) or data.get("ok") is not True:
        raise ApiError(502, "prompt_edit_bad_reply", "n8n вернул некорректный ответ ИИ-правки.")
    text, note = data.get("prompt"), data.get("note")
    if not isinstance(text, str) or not text.strip() or len(text) > 8000 or not isinstance(note, str):
        raise ApiError(502, "prompt_edit_bad_reply", "В ответе n8n нет корректного промта или комментария.")
    return {"text": text.strip(), "note": note.strip(), "model": data.get("model") if isinstance(data.get("model"), str) else None}

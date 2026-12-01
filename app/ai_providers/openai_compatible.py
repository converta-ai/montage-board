"""Адаптер шлюза с OpenAI-совместимым API."""

from __future__ import annotations

import base64
import binascii
import logging
import math
import mimetypes
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from . import Connection, ProviderError, Reply, Request


def endpoint(connection: Connection, operation: str) -> httpx.URL:
    url = httpx.URL(connection.url)
    path = url.path.rstrip("/")
    if not path.endswith("/v1"):
        path += "/v1"
    return url.copy_with(path=f"{path}/{operation}")


_private_request = ContextVar("ai_private_request", default=False)


class _HideProviderAddress(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return not _private_request.get()


logging.getLogger("httpx").addFilter(_HideProviderAddress())


@contextmanager
def private_request():
    token = _private_request.set(True)
    try:
        yield
    finally:
        _private_request.reset(token)


@contextmanager
def client(connection: Connection, timeout: int):
    headers = {"Authorization": f"Bearer {connection.key}"} if connection.key else {}
    with private_request(), httpx.Client(
            headers=headers, timeout=httpx.Timeout(timeout, connect=5), trust_env=False,
            follow_redirects=False, transport=connection.transport) as session:
        yield session


def response_data(response: httpx.Response) -> dict:
    try:
        data = response.json()
    except ValueError:
        data = {}
    if not response.is_success:
        error = data.get("error") if isinstance(data, dict) else None
        error = error if isinstance(error, dict) else {}
        message = str(error.get("message", "")).lower()
        unavailable = (error.get("code") == "model_not_found" or "invalid model name" in message
                       or "model not found" in message or "not allowed to access model" in message)
        raise ProviderError(f"ошибка {response.status_code}", upstream_status=response.status_code,
                            budget="budget" in message,
                            model_missing=unavailable and response.status_code in (400, 403, 404))
    if not isinstance(data, dict):
        raise ProviderError("некорректный ответ")
    return data


def response_cost(response: httpx.Response) -> float | None:
    try:
        cost = float(response.headers.get("x-litellm-response-cost", ""))
        return cost if math.isfinite(cost) and cost >= 0 else None
    except ValueError:
        return None


class OpenAICompatible:
    processes = frozenset({"prompt", "image", "video", "transcribe"})

    def check(self, connection: Connection) -> list[str]:
        with client(connection, 5) as session:
            data = response_data(session.get(endpoint(connection, "models")))
        models = data.get("data")
        if not isinstance(models, list):
            raise ProviderError("некорректный список моделей")
        return [model["id"] for model in models if isinstance(model, dict) and isinstance(model.get("id"), str)]

    def run(self, connection: Connection, request: Request) -> Reply:
        try:
            with client(connection, connection.timeout) as session:
                handler = {"prompt": self.prompt, "image": self.image, "video": self.video, "transcribe": self.transcribe}
                return handler[request.process](session, connection, request)
        except httpx.TimeoutException:
            raise ProviderError("тайм-аут") from None
        except (httpx.HTTPError, ValueError):
            raise ProviderError("нет связи") from None

    def prompt(self, session: httpx.Client, connection: Connection, request: Request) -> Reply:
        content: str | list = request.text
        if request.images:
            content = [{"type": "text", "text": request.text},
                       *({"type": "image_url", "image_url": {"url": url}} for url in request.images)]
        body = {"model": request.model, "max_tokens": 10000, "temperature": request.temperature,
                "disable_fallbacks": True,
                "messages": [{"role": "system", "content": request.system}, {"role": "user", "content": content}]}
        if not request.thinking:
            body["thinking"] = {"type": "disabled"}
        if request.schema:
            body["response_format"] = {"type": "json_schema", "json_schema": request.schema}
        response = session.post(endpoint(connection, "chat/completions"), json=body)
        data = response_data(response)
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message")
        text = message.get("content") if isinstance(message, dict) else None
        if choice.get("finish_reason") == "length":
            raise ProviderError("обрезан")
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("пусто")
        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        return Reply(request.model, text.strip(), response_cost(response),
                     usage.get("prompt_tokens"), usage.get("completion_tokens"))


    def image(self, session: httpx.Client, connection: Connection, request: Request) -> Reply:
        body = {"model": request.model, "prompt": request.text}
        if request.source:
            with request.source.open("rb") as source:
                response = session.post(endpoint(connection, "images/edits"), data=body,
                                        files={"image": (request.source.name, source, _mime(request.source))})
        else:
            response = session.post(endpoint(connection, "images/generations"), json=body)
        items = response_data(response).get("data")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise ProviderError("некорректный ответ")
        item = items[0]
        if isinstance(encoded := item.get("b64_json"), str) and request.destination:
            if len(encoded) > 4 * ((request.max_bytes + 2) // 3):
                raise ProviderError("файл превышает лимит")
            try:
                content = base64.b64decode(encoded, validate=True)
            except (ValueError, binascii.Error):
                raise ProviderError("некорректный ответ") from None
            if len(content) > request.max_bytes:
                raise ProviderError("файл превышает лимит")
            content_type = _image_type(content)
            request.destination.write_bytes(content)
            return Reply(request.model, cost_usd=response_cost(response), media_type=content_type)
        if isinstance(url := item.get("url"), str) and url:
            return Reply(request.model, cost_usd=response_cost(response), media_url=url)
        raise ProviderError("некорректный ответ")

    def video(self, session: httpx.Client, connection: Connection, request: Request) -> Reply:
        body = {"model": request.model, "prompt": request.text}
        deadline = time.monotonic() + connection.timeout
        if request.source:
            with request.source.open("rb") as source:
                response = session.post(endpoint(connection, "videos"), data=body,
                                        files={"input_reference": (request.source.name, source, _mime(request.source))})
        else:
            response = session.post(endpoint(connection, "videos"), json=body)
        cost = response_cost(response)
        data = response_data(response)
        video_id = data.get("id")
        if not isinstance(video_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,2048}", video_id):
            raise ProviderError("некорректный ответ")
        status_url = endpoint(connection, f"videos/{video_id}")
        while data.get("status") in ("queued", "in_progress", "processing"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError("тайм-аут")
            time.sleep(min(2, remaining))
            response = session.get(status_url, timeout=max(1, deadline - time.monotonic()))
            data = response_data(response)
            if (updated_cost := response_cost(response)) is not None:
                cost = updated_cost
        if data.get("status") not in ("completed", "succeeded") or not request.destination:
            raise ProviderError("провайдер не завершил видео")
        with session.stream("GET", endpoint(connection, f"videos/{video_id}/content")) as response:
            if not response.is_success:
                raise ProviderError("не удалось получить видео", upstream_status=response.status_code)
            content_type = response.headers.get("content-type", "").split(";")[0]
            if content_type not in ("video/mp4", "video/webm", "video/quicktime", "application/octet-stream"):
                raise ProviderError("некорректный ответ")
            written = 0
            with request.destination.open("wb") as target:
                for chunk in response.iter_bytes():
                    written += len(chunk)
                    if written > request.max_bytes or time.monotonic() > deadline:
                        raise ProviderError("превышен лимит загрузки видео")
                    target.write(chunk)
            content_cost = response_cost(response)
            return Reply(request.model, cost_usd=cost if content_cost is None else content_cost,
                         media_type="video/mp4" if content_type == "application/octet-stream" else content_type)

    def transcribe(self, session: httpx.Client, connection: Connection, request: Request) -> Reply:
        if not request.source:
            raise ProviderError("аудио не найдено")
        with request.source.open("rb") as source:
            response = session.post(endpoint(connection, "audio/transcriptions"),
                                    data={"model": request.model, "prompt": request.text},
                                    files={"file": (request.source.name, source, _mime(request.source))})
        text = response_data(response).get("text")
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("пусто")
        return Reply(request.model, text.strip(), response_cost(response))


def _mime(path) -> str:
    return mimetypes.guess_type(path.name)[0] or "application/octet-stream"


def _image_type(content: bytes) -> str:
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    raise ProviderError("неподдерживаемый тип кадра")


adapter = OpenAICompatible()

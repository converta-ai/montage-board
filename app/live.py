"""Поток живых изменений проекта — Server-Sent Events (EventSource в браузере, curl -N у агента)."""

from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import db
from .auth import Actor, get_actor
from .events import CLOSE, RESYNC, hub
from .repo import get_project

HEARTBEAT = 15  # секунд: прокси и Cloudflare рвут соединение, в котором долго тихо

router = APIRouter(tags=["Живые изменения"])


def _check_project(project_id: int) -> None:
    conn = db.connect()
    try:
        get_project(conn, project_id)
    finally:
        conn.close()


def _sse(event: str, data, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get(
    "/api/projects/{project_id}/events",
    summary="Живые изменения проекта (Server-Sent Events)",
    description=(
        "Поток text/event-stream. Сначала `hello`, затем `changes` — список записей журнала одной транзакции: "
        "id, ts, actor, actor_kind, shot_id, action, field (у смены статуса ещё old и new). "
        "`resync` — часть событий пропущена, перечитайте данные. Раз в 15 с — комментарий `: ping`. "
        "Пример: curl -N -H \"X-API-Key: …\" http://localhost:8765/api/projects/1/events"
    ),
)
async def project_events(project_id: int, _actor: Actor = Depends(get_actor)) -> StreamingResponse:
    await run_in_threadpool(_check_project, project_id)

    async def stream():
        sub = hub.subscribe(project_id)
        try:
            yield "retry: 3000\n" + _sse("hello", {"project_id": project_id})
            while True:
                try:
                    item = await asyncio.wait_for(sub.queue.get(), HEARTBEAT)
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
                    continue
                if item is CLOSE:
                    return
                if item is RESYNC:
                    yield _sse("resync", {})
                    continue
                yield _sse("changes", item, item[-1]["id"])
        finally:
            hub.unsubscribe(sub)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

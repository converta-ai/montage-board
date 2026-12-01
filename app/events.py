"""Живые изменения: записи журнала → подписчики (браузер, агенты) через Server-Sent Events.

Запись журнала внутри транзакции становится событием только после COMMIT: если транзакция
откатилась, подписчики о ней не узнают. Все события одной транзакции уходят одним сообщением.
Публиковать можно из любого потока: подписчик живёт в своём цикле asyncio.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading

QUEUE_SIZE = 200  # сообщений (транзакций) на подписчика; медленному — «перечитай всё»
RESYNC = object()  # подписчик отстал: часть событий потеряна
CLOSE = object()  # сервис останавливается


class Subscriber:
    def __init__(self, project_id: int):
        self.project_id = project_id
        self.loop = asyncio.get_running_loop()
        self.queue: asyncio.Queue = asyncio.Queue(QUEUE_SIZE)

    def _push(self, item) -> None:  # выполняется в цикле подписчика
        try:
            self.queue.put_nowait(item)
        except asyncio.QueueFull:
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(RESYNC)

    def push(self, item) -> None:
        try:
            self.loop.call_soon_threadsafe(self._push, item)
        except RuntimeError:  # цикл уже закрыт — подписчик ушёл
            pass


class Hub:
    def __init__(self) -> None:
        self._subs: set[Subscriber] = set()
        self._lock = threading.Lock()

    def subscribe(self, project_id: int) -> Subscriber:
        sub = Subscriber(project_id)
        with self._lock:
            self._subs.add(sub)
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            self._subs.discard(sub)

    def publish(self, events: list[dict]) -> None:
        if not events:
            return
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            mine = [e for e in events if e["project_id"] == sub.project_id]
            if mine:
                sub.push(mine)

    def close_all(self) -> None:
        """Завершить все потоки событий — чтобы остановка сервиса не ждала открытые вкладки."""
        with self._lock:
            subs = list(self._subs)
        for sub in subs:
            sub.push(CLOSE)

    @property
    def count(self) -> int:
        return len(self._subs)


hub = Hub()

# События транзакций, которые ещё не закоммичены: id подключения → список.
_pending: dict[int, list[dict]] = {}


def begin(conn: sqlite3.Connection) -> None:
    _pending[id(conn)] = []


def record(conn: sqlite3.Connection, event: dict) -> None:
    pending = _pending.get(id(conn))
    if pending is None:  # запись вне транзакции — уже сохранена
        hub.publish([event])
    else:
        pending.append(event)


def commit(conn: sqlite3.Connection) -> None:
    hub.publish(_pending.pop(id(conn), None) or [])


def rollback(conn: sqlite3.Connection) -> None:
    _pending.pop(id(conn), None)

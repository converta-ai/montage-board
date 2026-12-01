"""Запуск Montage Board.

    python run.py          запустить сервис
    python run.py --open   запустить и открыть браузер

Если сервис уже работает, второй экземпляр не стартует, а только открывает браузер.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import signal
import socket
import sys
import threading
import urllib.request
import webbrowser

import uvicorn

from app.config import BIND_HOST, settings
from app.events import hub
from app.main import app


class _Server(uvicorn.Server):
    """Сервер uvicorn без собственной обработки Ctrl+C: её делает _serve_all сразу для всех портов."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def _port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((BIND_HOST, port)) == 0


def _is_montage_board(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{BIND_HOST}:{port}/api/health", timeout=2) as r:
            return json.load(r).get("status") == "ok"
    except Exception:
        return False


async def _serve_all(servers: list[_Server]) -> None:
    def stop(*_args) -> None:
        hub.close_all()  # открытые вкладки держат поток событий — закрыть, чтобы не ждать их
        for server in servers:
            if server.should_exit:  # второй Ctrl+C — выйти, не дожидаясь запросов
                server.force_exit = True
            server.should_exit = True

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGBREAK"):  # Ctrl+Break и закрытие окна консоли в Windows
        signal.signal(signal.SIGBREAK, stop)

    await asyncio.gather(*(server.serve() for server in servers))


def main() -> int:
    parser = argparse.ArgumentParser(description="Montage Board")
    parser.add_argument("--open", action="store_true", help="открыть браузер после запуска")
    args = parser.parse_args()

    url = f"http://localhost:{settings.local_port}/"

    if _port_in_use(settings.local_port):
        if _is_montage_board(settings.local_port):
            print(f"Montage Board уже запущен: {url}")
            if args.open:
                webbrowser.open(url)
            return 0
        print(
            f"Порт {settings.local_port} занят другой программой. "
            f"Закройте её или поменяйте LOCAL_PORT в .env.",
            file=sys.stderr,
        )
        return 1

    servers = [
        _Server(uvicorn.Config(app, host=BIND_HOST, port=settings.local_port,
                               proxy_headers=False, server_header=False, log_level="info",
                               timeout_graceful_shutdown=5))
    ]
    if settings.tunnel_port:
        # Тот же app на втором порту. lifespan="off": запуск/остановка приложения
        # выполняются один раз, в первом сервере.
        servers.append(
            _Server(uvicorn.Config(app, host=BIND_HOST, port=settings.tunnel_port,
                                   proxy_headers=False, server_header=False,
                                   log_level="info", lifespan="off", timeout_graceful_shutdown=5))
        )

    print(f"Montage Board: {url}")
    if settings.tunnel_port:
        print(f"Порт для Cloudflare Tunnel: {BIND_HOST}:{settings.tunnel_port}")
    print("Остановить: Ctrl+C")

    if args.open:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()

    asyncio.run(_serve_all(servers))
    return 0


if __name__ == "__main__":
    sys.exit(main())

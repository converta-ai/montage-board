"""Контракт адаптеров и обнаружение модулей провайдеров."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules
from typing import Protocol

import httpx

PROCESSES = {"prompt": "Промты", "image": "Кадры", "video": "Видео", "transcribe": "Расшифровка"}


@dataclass(frozen=True)
class Connection:
    url: str
    key: str
    timeout: int
    transport: httpx.BaseTransport | None = None


@dataclass(frozen=True)
class Request:
    process: str
    model: str
    system: str
    text: str
    temperature: float = 0.3
    images: tuple[str, ...] = ()
    thinking: bool = True
    schema: dict | None = None
    source: Path | None = None
    destination: Path | None = None
    max_bytes: int = 0


@dataclass(frozen=True)
class Reply:
    model: str
    text: str = ""
    cost_usd: float | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    media_url: str | None = None
    media_type: str | None = None


class ProviderError(Exception):
    def __init__(self, status: str, *, upstream_status: int | None = None, budget: bool = False,
                 model_missing: bool = False):
        super().__init__(status)
        self.status = status
        self.upstream_status = upstream_status
        self.budget = budget
        self.model_missing = model_missing


class Adapter(Protocol):
    processes: frozenset[str]

    def check(self, connection: Connection) -> list[str]: ...

    def run(self, connection: Connection, request: Request) -> Reply: ...


@cache
def adapters() -> dict[str, Adapter]:
    return {
        module.name: import_module(f".{module.name}", __name__).adapter
        for module in iter_modules(__path__) if not module.name.startswith("_")
    }

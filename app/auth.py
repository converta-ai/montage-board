"""Кто делает запрос и откуда.

Кто:
  - агент — по ключу в заголовке X-API-Key (или Authorization: Bearer <ключ>);
  - Владелец — по сессии браузера (cookie). На этом ПК сессия выдаётся сама
    при открытии страницы (если LOCAL_HUMAN не выключен); через туннель — только после
    проверенного входа Cloudflare Access (app/access.py), и живёт не дольше токена Access.
Запрос без ключа и без сессии отклоняется даже с localhost.

Откуда — по порту, на который пришёл запрос:
  - LOCAL_PORT  → этот ПК;
  - любой другой (порт туннеля) → снаружи.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass

from dotenv import dotenv_values
from fastapi import Request, Security
from fastapi.security import APIKeyHeader

from . import agent_policy
from . import config as _config
from . import db
from .config import settings
from .errors import ApiError
from .keys import agent_keys, set_env_value

LOCAL = "local"
TUNNEL = "tunnel"

SESSION_COOKIE = "mb_session"
SESSION_MAX_AGE = 30 * 24 * 3600
CSRF_HEADER = "X-Requested-With"
CSRF_VALUE = "montage-board"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


@dataclass(frozen=True)
class Actor:
    name: str
    kind: str  # "human" | "agent"
    via: str  # LOCAL | TUNNEL
    client: str | None = None  # id вкладки браузера (X-Client-Id): своё изменение она не перечитывает
    role: str | None = None
    legacy: bool = False
    key_digest: str | None = None

    @property
    def is_human(self) -> bool:
        return self.kind == "human"


def request_via(request: Request) -> str:
    server = request.scope.get("server") or (None, None)
    return LOCAL if server[1] == settings.local_port else TUNNEL


def local_human_enabled() -> bool:
    """LOCAL_HUMAN=off: на LOCAL_PORT нет человека — ни выдачи сессии, ни приёма cookie."""
    return _config.settings.local_human


# ── Сессия браузера ───────────────────────────────────────────

_secret: bytes | None = None


def _session_secret() -> bytes:
    """Секрет подписи сессий. Если в .env его нет — создаётся и записывается туда."""
    global _secret
    if _secret is None:
        if settings.desktop_home:
            from . import desktop_secrets

            path = settings.desktop_home / "session.dpapi"
            value = desktop_secrets.read(path).get("secret")
            if not value:
                value = secrets.token_urlsafe(32)
                desktop_secrets.write(path, {"secret": value})
        else:
            value = ""
            if settings.env_file.exists():
                value = (dotenv_values(settings.env_file, encoding="utf-8").get("SESSION_SECRET") or "").strip()
            if not value:
                value = secrets.token_urlsafe(32)
                set_env_value(settings.env_file, "SESSION_SECRET", value)
        _secret = value.encode()
    return _secret


def _sign(payload: str) -> str:
    return hmac.new(_session_secret(), payload.encode(), hashlib.sha256).hexdigest()


def issue_session(via: str, exp: int | None = None) -> str:
    """exp — срок сессии (unix-время). Для туннеля это срок токена Access: сессия не переживает вход."""
    payload = f"human|{via}|{int(time.time())}"
    if exp is not None:
        payload += f"|{int(exp)}"
    b64 = base64.urlsafe_b64encode(payload.encode()).decode().rstrip("=")
    return f"{b64}.{_sign(payload)}"


def verify_session(token: str, via: str) -> bool:
    try:
        b64, sig = token.rsplit(".", 1)
        payload = base64.urlsafe_b64decode(b64 + "=" * (-len(b64) % 4)).decode()
        parts = payload.split("|")
        if len(parts) == 3:
            kind, token_via, issued = parts
            exp = None
        else:
            kind, token_via, issued, exp_s = parts
            exp = int(exp_s)
        issued_at = int(issued)
    except Exception:
        return False
    if not hmac.compare_digest(sig, _sign(payload)):
        return False
    now = time.time()
    if exp is not None and now >= exp:
        return False
    # Сессия, выданная на этом ПК, не действует через туннель, и наоборот.
    return kind == "human" and token_via == via and now - issued_at < SESSION_MAX_AGE


# ── Агенты: когда последний раз заходили ──────────────────────

_last_touch: dict[str, float] = {}


def _touch_agent(name: str) -> None:
    if time.time() - _last_touch.get(name, 0) < 60:
        return
    _last_touch[name] = time.time()
    conn = db.connect()
    try:
        conn.execute(
            "INSERT INTO agent_activity (name, last_seen_at) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET last_seen_at = excluded.last_seen_at",
            (name, db.now()),
        )
    finally:
        conn.close()


# ── Зависимости FastAPI ───────────────────────────────────────

api_key_scheme = APIKeyHeader(
    name="X-API-Key", auto_error=False,
    description="Ключ агента. Выдаёт владелец в «Настройках» или командой python -m app.keys create <имя>.",
)

AUTH_HINT = (
    "Передайте ключ в заголовке X-API-Key: <ключ> (или Authorization: Bearer <ключ>). "
    "Ключ выдаёт владелец в «Настройках»."
)


CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def agent_token(request: Request, x_api_key: str | None = None) -> str:
    key = (x_api_key or request.headers.get("x-api-key", "")).strip()
    if not key:
        authorization = request.headers.get("authorization", "")
        if authorization.lower().startswith("bearer "):
            key = authorization[7:].strip()
    return key


def identify_agent(request: Request, key: str) -> Actor | None:
    identity = agent_keys.authenticate(key)
    if identity is None:
        return None
    name, credential = identity
    return Actor(name, "agent", request_via(request), role=credential.role, legacy=credential.legacy,
                 key_digest=hashlib.sha256(key.encode()).hexdigest())


def check_agent_request(actor: Actor, method: str, path: str) -> None:
    minimum = agent_policy.required(method, path)
    if minimum == agent_policy.HUMAN or (actor.legacy and minimum == "admin"):
        hint = None
        if method == "DELETE" and path in {"/api/projects/{project_id}", "/api/shots/{shot_id}", "/api/files/{file_id}"}:
            hint = "Агент не удаляет проекты, шоты и файлы — удаление только через интерфейс."
        require_human(actor, "Выполнять это действие", hint)
    if (actor.legacy and (method, path) in agent_policy.SCOPED_ONLY) or not agent_policy.allowed(actor.role, minimum):
        raise ApiError(403, "agent_permission_denied", "У агента недостаточно прав для этого действия.",
                       required=minimum)


def recheck_generation(actor: Actor) -> None:
    if actor.is_human:
        return
    entry = agent_keys.entries().get(actor.name)
    if (not entry or entry.legacy or not agent_policy.allowed(entry.role, "generate")
            or not hmac.compare_digest(hashlib.sha256(entry.key.encode()).hexdigest(), actor.key_digest or "")):
        raise ApiError(403, "agent_permission_denied", "Ключ агента отозван или его права изменились.")


def get_actor(request: Request, x_api_key: str | None = Security(api_key_scheme)) -> Actor:
    via = request_via(request)
    client = request.headers.get("x-client-id")
    client = client if client and CLIENT_ID_RE.match(client) else None

    key = agent_token(request, x_api_key)
    if key:
        actor = identify_agent(request, key)
        if actor is None:
            raise ApiError(401, "invalid_key", "Ключ агента не подходит: он неверный или отозван.",
                           "Проверьте ключ в заголовке X-API-Key. Новый ключ выдаётся в настройках.")
        request.state.agent = actor
        route = request.scope.get("route")
        check_agent_request(actor, request.method, getattr(route, "path", ""))
        _touch_agent(actor.name)
        return Actor(actor.name, actor.kind, via, client, actor.role, actor.legacy, actor.key_digest)

    token = request.cookies.get(SESSION_COOKIE)
    human_allowed = via != LOCAL or local_human_enabled()
    if token and human_allowed and verify_session(token, via):
        if request.method not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != CSRF_VALUE:
            raise ApiError(403, "csrf_header_missing",
                           "Запрос с сессией браузера без служебного заголовка отклонён.",
                           f"Интерфейс сам добавляет заголовок {CSRF_HEADER}: {CSRF_VALUE}. "
                           "Агентам нужен ключ в X-API-Key.")
        return Actor(settings.human_name, "human", via, client)

    raise ApiError(401, "auth_required", "Нужен ключ агента.", AUTH_HINT)


def require_human(actor: Actor, action: str, how_to_fix: str | None = None) -> None:
    if not actor.is_human:
        raise ApiError(
            403, "human_only", f"{action} — только {settings.human_name}, через интерфейс.",
            how_to_fix or "Агенту это недоступно. Если нужно внимание владельца, оставьте комментарий "
                          "к шоту: POST /api/shots/{id}/comments.",
        )


def require_local_human(actor: Actor, action: str) -> None:
    require_human(actor, action)
    if actor.via != LOCAL:
        raise ApiError(403, "local_only", f"{action} — только на самом ПК.",
                       f"Откройте http://localhost:{settings.local_port}/ на компьютере с сервисом.")


def require_board_admin(actor: Actor, action: str, how_to_fix: str | None = None) -> None:
    if not actor.is_human and actor.role != "admin":
        require_human(actor, action, how_to_fix)

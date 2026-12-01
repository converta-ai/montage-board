"""Вход в интерфейс через туннель — только с проверенным токеном Cloudflare Access.

Замок — сам Access на маршруте. Эта проверка вторая и обязательная: до порта туннеля
на loopback может достучаться любой процесс того же компьютера, поэтому одного наличия
заголовка Cf-Access-Jwt-Assertion мало. Проверяется всё: подпись ключом команды Access
(certs), алгоритм RS256, издатель, AUD приложения интерфейса, срок и почта из списка.

Настройки — в .env: ACCESS_TEAM_DOMAIN, ACCESS_AUD, ACCESS_ALLOWED_EMAILS. Пока не заданы
все три, интерфейс через туннель закрыт («Вход закрыт»), API по ключу работает как всегда.
"""

from __future__ import annotations

import datetime as dt
import logging
import sys

import jwt
from jwt import PyJWKClient

from . import config

HEADER = "cf-access-jwt-assertion"
LEEWAY_SECONDS = 30  # расхождение часов сервера и Cloudflare

log = logging.getLogger("montage.access")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(levelname)s:     access: %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False

_clients: dict[str, PyJWKClient] = {}


class AccessDenied(Exception):
    pass


def configured() -> bool:
    s = config.settings
    return bool(s.access_team_domain and s.access_aud and s.access_allowed_emails)


def _client(domain: str) -> PyJWKClient:
    client = _clients.get(domain)
    if client is None:
        client = PyJWKClient(f"https://{domain}/cdn-cgi/access/certs",
                             cache_keys=True, lifespan=3600, timeout=10)
        _clients[domain] = client
    return client


def _diagnose(token: str) -> str:
    """Что видно в токене без доверия к нему — только для журнала. Сам токен не пишется."""
    bits = []
    try:
        head = jwt.get_unverified_header(token)
        bits.append(f"kid={head.get('kid')}")
        bits.append(f"alg={head.get('alg')}")
        claims = jwt.decode(token, options={"verify_signature": False})
        bits.append(f"iss={claims.get('iss')}")
        bits.append(f"aud={claims.get('aud')}")
        bits.append(f"email={claims.get('email')}")
        if claims.get("exp"):
            bits.append("exp=" + dt.datetime.fromtimestamp(claims["exp"], dt.UTC).isoformat())
    except Exception as exc:
        bits.append(f"токен не разобран: {type(exc).__name__}")
    return "; ".join(bits)


def verify(token: str | None) -> dict:
    """Личность из токена Access: {"email", "exp"}. Бросает AccessDenied, если токен не годен."""
    s = config.settings
    if not configured():
        raise AccessDenied("Access не настроен: нужны ACCESS_TEAM_DOMAIN, ACCESS_AUD и "
                           "ACCESS_ALLOWED_EMAILS в .env")
    if not token:
        raise AccessDenied("нет заголовка Cf-Access-Jwt-Assertion")
    try:
        key = _client(s.access_team_domain).get_signing_key_from_jwt(token).key
        claims = jwt.decode(
            token, key,
            algorithms=["RS256"],
            audience=s.access_aud,
            issuer=f"https://{s.access_team_domain}",
            leeway=LEEWAY_SECONDS,
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except Exception as exc:
        raise AccessDenied(f"токен не принят: {type(exc).__name__}: {exc} | {_diagnose(token)}") from exc

    email = (claims.get("email") or "").strip().lower()
    if email not in s.access_allowed_emails:
        raise AccessDenied(f"почта {email or '(пустая)'} не в ACCESS_ALLOWED_EMAILS")
    return {"email": email, "exp": int(claims["exp"])}

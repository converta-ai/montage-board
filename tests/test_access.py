"""Вход через Cloudflare Access (туннель) и выключенный человек на локальном порту."""

import dataclasses
import time

import jwt
import pytest
from conftest import CSRF, LOCAL_URL, agent_key, err
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt import PyJWKClient
from jwt.algorithms import RSAAlgorithm

from app import access, config
from app.auth import LOCAL, SESSION_COOKIE, TUNNEL, issue_session
from app.main import app

TEAM = "team.example.cloudflareaccess.com"
AUD = "aud-board-ui"
EMAIL = "owner@example.com"
HTTPS_TUNNEL = "https://board.example:8766"

GOOD_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
EVIL_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwk(private_key, kid):
    jwk = RSAAlgorithm.to_jwk(private_key.public_key(), as_dict=True)
    jwk.update({"kid": kid, "alg": "RS256", "use": "sig"})
    return jwk


def token(key=GOOD_KEY, kid="k1", alg="RS256", **claims):
    now = int(time.time())
    body = {"iss": f"https://{TEAM}", "aud": [AUD], "email": EMAIL, "iat": now, "nbf": now,
            "exp": now + 3600, "sub": "user-1"}
    body.update(claims)
    body = {k: v for k, v in body.items() if v is not None}
    return jwt.encode(body, key, algorithm=alg, headers={"kid": kid})


@pytest.fixture
def access_on(monkeypatch):
    monkeypatch.setattr(config, "settings", dataclasses.replace(
        config.settings, access_team_domain=TEAM, access_aud=AUD, access_allowed_emails=(EMAIL,)))
    client = PyJWKClient(f"https://{TEAM}/cdn-cgi/access/certs")
    client.fetch_data = lambda: {"keys": [_jwk(GOOD_KEY, "k1")]}  # certs команды — без сети
    monkeypatch.setitem(access._clients, TEAM, client)


@pytest.fixture
def local_human_off(monkeypatch):
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, local_human=False))


def tunnel(**headers):
    return TestClient(app, base_url=HTTPS_TUNNEL, headers=headers)


# ── Туннель: интерфейс ────────────────────────────────────────

def test_not_configured_stays_closed_even_with_valid_token():
    r = tunnel(**{"Cf-Access-Jwt-Assertion": token()}).get("/")
    assert r.status_code == 403 and "Вход закрыт" in r.text


def test_no_token_closed(access_on):
    r = tunnel().get("/")
    assert r.status_code == 403 and "Вход закрыт" in r.text
    assert SESSION_COOKIE not in r.cookies


def test_valid_token_opens_ui_and_gives_tunnel_session(access_on):
    c = tunnel(**{"Cf-Access-Jwt-Assertion": token(), **CSRF})
    r = c.get("/")
    assert r.status_code == 200
    set_cookie = r.headers["set-cookie"]
    assert SESSION_COOKIE in set_cookie and "Secure" in set_cookie and "HttpOnly" in set_cookie
    # API — по сессии, без токена (на /api Access стоит Bypass, заголовка там нет)
    api = TestClient(app, base_url=HTTPS_TUNNEL, cookies={SESSION_COOKIE: c.cookies[SESSION_COOKIE]})
    assert api.get("/api/whoami").json() == {"name": "Владелец", "kind": "human", "via": "tunnel"}
    # CSRF для сессии браузера по-прежнему обязателен
    r = api.post("/api/projects", json={"name": "x"})
    assert r.status_code == 403 and err(r)["code"] == "csrf_header_missing"


def test_static_and_docs_need_token_too(access_on):
    assert tunnel().get("/static/app.css").status_code == 403
    assert tunnel().get("/docs").status_code == 403
    assert tunnel(**{"Cf-Access-Jwt-Assertion": token()}).get("/docs").status_code == 200


@pytest.mark.parametrize("bad", [
    pytest.param(lambda: token(key=EVIL_KEY), id="чужая-подпись-тот-же-kid"),
    pytest.param(lambda: token(key=EVIL_KEY, kid="k-unknown"), id="неизвестный-kid"),
    pytest.param(lambda: token(aud=["другое-приложение"]), id="чужой-AUD"),
    pytest.param(lambda: token(iss="https://evil.cloudflareaccess.com"), id="чужой-издатель"),
    pytest.param(lambda: token(exp=int(time.time()) - 600), id="истёк"),
    pytest.param(lambda: token(email="someone@example.com"), id="чужая-почта"),
    pytest.param(lambda: token(email=None), id="без-почты-сервисный-токен"),
    pytest.param(lambda: token(exp=None), id="без-срока"),
    pytest.param(lambda: jwt.encode({"iss": f"https://{TEAM}", "aud": [AUD], "email": EMAIL,
                                     "exp": int(time.time()) + 3600, "iat": int(time.time())},
                                    "secret", algorithm="HS256", headers={"kid": "k1"}), id="HS256"),
    pytest.param(lambda: "not-a-jwt", id="мусор"),
])
def test_bad_tokens_rejected(access_on, bad):
    r = tunnel(**{"Cf-Access-Jwt-Assertion": bad()}).get("/")
    assert r.status_code == 403 and "Вход закрыт" in r.text
    assert SESSION_COOKIE not in r.headers.get("set-cookie", "")


def test_tunnel_session_expires_with_access_token(access_on):
    expired = issue_session(TUNNEL, exp=int(time.time()) - 1)
    api = TestClient(app, base_url=HTTPS_TUNNEL, cookies={SESSION_COOKIE: expired})
    assert api.get("/api/whoami").status_code == 401
    alive = issue_session(TUNNEL, exp=int(time.time()) + 60)
    api = TestClient(app, base_url=HTTPS_TUNNEL, cookies={SESSION_COOKIE: alive})
    assert api.get("/api/whoami").json()["kind"] == "human"


def test_api_by_key_through_tunnel_unchanged(access_on):
    t = tunnel()
    assert t.get("/api/health").status_code == 200
    assert t.get("/api/projects").status_code == 401
    r = t.get("/api/whoami", headers={"X-API-Key": agent_key("test-agent")})
    assert r.json() == {"name": "test-agent", "kind": "agent", "via": "tunnel"}


def test_access_token_does_not_replace_agent_key(access_on):
    """Токен Access на /api ничего не даёт: API — только ключ или сессия."""
    r = tunnel(**{"Cf-Access-Jwt-Assertion": token()}).get("/api/projects")
    assert r.status_code == 401


# ── Локальный порт при LOCAL_HUMAN=off ─────────────────────────

def test_local_human_off_no_session_no_ui(local_human_off):
    c = TestClient(app, base_url=LOCAL_URL)
    r = c.get("/")
    assert r.status_code == 403 and "Вход закрыт" in r.text
    assert SESSION_COOKIE not in r.headers.get("set-cookie", "")


def test_local_human_off_rejects_existing_local_cookie(local_human_off):
    c = TestClient(app, base_url=LOCAL_URL, cookies={SESSION_COOKIE: issue_session(LOCAL)}, headers=CSRF)
    assert c.get("/api/whoami").status_code == 401
    assert c.get("/api/settings/agents").status_code == 401


def test_local_human_off_agent_key_works(local_human_off):
    c = TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": agent_key("test-agent")})
    assert c.get("/api/whoami").json() == {"name": "test-agent", "kind": "agent", "via": "local"}

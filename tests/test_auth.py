from conftest import LOCAL_URL, TUNNEL_URL, agent_key, err
from fastapi.testclient import TestClient

from app.auth import LOCAL, SESSION_COOKIE, issue_session
from app.config import settings
from app.main import app


def test_api_requires_key_even_on_localhost():
    r = TestClient(app, base_url=LOCAL_URL).get("/api/projects")
    assert r.status_code == 401
    assert err(r)["code"] == "auth_required"
    assert "X-API-Key" in err(r)["how_to_fix"]


def test_wrong_key_rejected():
    r = TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": "mbk_wrong"}).get("/api/projects")
    assert r.status_code == 401
    assert err(r)["code"] == "invalid_key"


def test_bearer_header_works():
    c = TestClient(app, base_url=LOCAL_URL, headers={"Authorization": f"Bearer {agent_key('test-agent')}"})
    assert c.get("/api/whoami").json() == {"name": "test-agent", "kind": "agent", "via": "local"}


def test_browser_session_is_human(human):
    assert human.get("/api/whoami").json() == {"name": "Владелец", "kind": "human", "via": "local"}


def test_browser_write_without_csrf_header_rejected():
    c = TestClient(app, base_url=LOCAL_URL)
    c.get("/")
    r = c.post("/api/projects", json={"name": "x"})
    assert r.status_code == 403
    assert err(r)["code"] == "csrf_header_missing"


def test_foreign_host_rejected_on_local_port():
    r = TestClient(app, base_url="http://evil.example:8765").get("/api/health")
    assert r.status_code == 400
    assert err(r)["code"] == "bad_host"


def test_tunnel_ui_closed_api_by_key():
    t = TestClient(app, base_url=TUNNEL_URL)
    assert t.get("/").status_code == 403
    assert t.get("/docs").status_code == 403
    assert t.get("/api/health").status_code == 200
    assert t.get("/api/projects").status_code == 401
    r = t.get("/api/whoami", headers={"X-API-Key": agent_key("test-agent")})
    assert r.json() == {"name": "test-agent", "kind": "agent", "via": "tunnel"}


def test_local_session_not_accepted_via_tunnel():
    t = TestClient(app, base_url=TUNNEL_URL, cookies={SESSION_COOKIE: issue_session(LOCAL)})
    assert t.get("/api/whoami").status_code == 401


def test_agent_key_create_and_revoke(human):
    r = human.post("/api/settings/agents", json={"name": "temp-bot"})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    assert "temp-bot:" + key in settings.env_file.read_text(encoding="utf-8")  # ключ живёт в .env

    bot = TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": key})
    assert bot.get("/api/whoami").json()["name"] == "temp-bot"

    listed = {a["name"]: a for a in human.get("/api/settings/agents").json()["items"]}
    assert key not in listed["temp-bot"]["key_masked"]

    assert human.delete("/api/settings/agents/temp-bot").status_code == 200
    r = bot.get("/api/whoami")
    assert r.status_code == 401
    assert err(r)["code"] == "invalid_key"


def test_agent_cannot_manage_keys(agent):
    r = agent.get("/api/settings/agents")
    assert r.status_code == 403
    assert err(r)["code"] == "human_only"


def test_bad_agent_name(human):
    r = human.post("/api/settings/agents", json={"name": "Грок Бот"})
    assert r.status_code == 400
    assert err(r)["code"] == "invalid_agent_name"

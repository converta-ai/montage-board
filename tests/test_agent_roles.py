import dataclasses
import time

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app import agent_policy, config
from app.auth import SESSION_COOKIE, TUNNEL, get_actor, issue_session
from app.keys import AgentKeys
from app.main import app
from conftest import CSRF, LOCAL_URL, make_shots


def _agent(human, role):
    response = human.post("/api/settings/agents", json={"name": "level-" + role, "role": role})
    assert response.status_code == 201
    return TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": response.json()["key"]})


def test_agent_levels_and_denials_are_audited(human, project):
    sid = make_shots(human, project["id"], [{"code": "01"}]).json()["created"][0]["id"]
    path = f"/api/shots/{sid}"
    reader, commenter, gen, admin = (_agent(human, role) for role in ("read", "comment", "generate", "admin"))

    assert reader.get(path).status_code == 200
    assert reader.get("/api/whoami").json()["role"] == "read"
    assert reader.headers["x-api-key"] not in human.get("/api/settings/agents").text
    assert reader.post(path + "/comments", json={"text": "Forbidden."}).status_code == 403
    assert commenter.post(path + "/comments", json={"text": "Review."}).status_code == 201
    assert commenter.patch(path, json={"description": "Forbidden."}).status_code == 403
    assert gen.patch(path, json={"description": "Ready."}).status_code == 200
    assert gen.patch(f"/api/projects/{project['id']}", json={"notes": "Forbidden."}).status_code == 403
    assert admin.patch(f"/api/projects/{project['id']}", json={"notes": "Admin edit."}).status_code == 200
    assert admin.get("/api/settings/agents/audit").status_code == 403
    assert admin.delete(path).status_code == 403
    assert commenter.post(path + "/comments", content="{", headers={"Content-Type": "application/json"}).status_code == 422
    assert SESSION_COOKIE not in reader.get("/").headers.get("set-cookie", "")

    response = human.get("/api/settings/agents/audit")
    items = response.json()["items"]
    assert any(row["role"] == "read" and row["target"] == "/api/shots/{shot_id}/comments"
               and row["status"] == 403 and row["resources"] == {"shot_id": sid} for row in items)
    assert any(row["actor"] == "level-comment" and row["status"] == 201 for row in items)
    assert any(row["actor"] == "level-comment" and row["status"] == 422 for row in items)
    assert reader.headers["x-api-key"] not in response.text

    assert human.patch("/api/settings/agents/level-generate", json={"role": "read"}).status_code == 200
    assert gen.patch(path, json={"description": "Forbidden after downgrade."}).status_code == 403


def test_legacy_is_migrated_without_an_expansion(tmp_path, human, agent, project):
    path = tmp_path / "existing.env"
    path.write_text("AGENT_KEYS=existing:mbk_example\n", encoding="utf-8")
    keys = AgentKeys(path)
    assert keys.adopt_legacy() == ["existing"]
    assert keys.adopt_legacy() == []
    assert "AGENT_ROLES=existing:generate-legacy" in path.read_text(encoding="utf-8")
    credential = keys.entries()["existing"]
    assert credential.role == "generate" and credential.legacy
    sid = make_shots(human, project["id"], [{"code": "01"}]).json()["created"][0]["id"]
    assert agent.post(f"/api/shots/{sid}/regenerations", json={
        "process": "image", "target": "first_frame", "edit_request": "Fix.",
    }).status_code == 403
    assert agent.patch(f"/api/shots/{sid}", json={"description": "Still allowed."}).status_code == 200


def test_server_owner_can_manage_agents_through_verified_session(monkeypatch):
    monkeypatch.setattr(config, "settings", dataclasses.replace(config.settings, local_human=False))
    cookie = issue_session(TUNNEL, exp=int(time.time()) + 60)
    owner = TestClient(app, base_url="https://board.test:8766", cookies={SESSION_COOKIE: cookie}, headers=CSRF)
    assert owner.get("/api/settings/agents").status_code == 200


def test_policy_covers_all_mutating_routes():
    writes = set()
    for entry in app.routes:
        original = getattr(entry, "original_router", None)
        for route in original.routes if original else [entry]:
            if isinstance(route, APIRoute):
                mutation = {(method, route.path) for method in route.methods if method in {"POST", "PUT", "PATCH", "DELETE"}}
                if mutation:
                    assert any(dep.call == get_actor for dep in route.dependant.dependencies), route.path
                    writes.update(mutation)
    assert writes == set(agent_policy.WRITES)

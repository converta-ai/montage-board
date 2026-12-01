import json
import sqlite3

import pytest

from app import ai_settings, db
from app.ai_providers import adapters


@pytest.fixture
def provider(monkeypatch):
    monkeypatch.setenv("TEST_AI_TOKEN", "provider-key-private")
    monkeypatch.setenv("AI_PROVIDER_CONFIG", json.dumps({
        "demo": {
            "adapter": "openai_compatible", "url": "https://example.test/gateway?token=private-url",
            "key_env": "TEST_AI_TOKEN", "models": {"demo-model": ["prompt"]},
        },
    }))
    with db.connect() as conn:
        old = ai_settings.load(conn)
    yield
    with db.connect() as conn:
        conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (old.model_dump_json(),))


def test_ai_settings_are_persisted_audited_and_masked(human, agent, provider, monkeypatch):
    path = "/api/settings/ai"
    choice = {"provider": "demo", "model": "demo-model"}
    assert agent.get(path).status_code == 403
    assert human.patch(path, json={"routes": {"video": choice}}).status_code == 422
    response = human.patch(path, json={"mode": "advanced", "routes": {"prompt": choice}})
    assert response.status_code == 200
    assert response.json()["active"]["prompt"] == choice
    assert response.json()["active"]["video"] is None
    assert response.json()["providers"][-1]["key_masked"] == "••••••••"
    assert "private-url" not in response.text and "provider-key-private" not in response.text
    assert human.get(path).json()["routes"] == {"prompt": choice}

    def check(conn):
        assert conn.key == "provider-key-private" and "private-url" in conn.url
        return ["demo-model", "unexpected-token"]

    monkeypatch.setattr(adapters()["openai_compatible"], "check", check)
    assert human.post(path + "/providers/demo/check").json() == {"reachable": True, "models": ["demo-model"]}
    with db.connect() as conn:
        row = conn.execute("SELECT actor, ts, old_value, new_value FROM journal WHERE action='ai_settings_update' "
                           "ORDER BY id DESC LIMIT 1").fetchone()
    assert row["actor"] == "Владелец" and row["ts"]
    assert json.loads(row["old_value"])["mode"] == "simple"
    assert json.loads(row["new_value"])["routes"] == {"prompt": choice}


def test_environment_defaults_only_seed_the_first_time(monkeypatch):
    conn = sqlite3.connect(":memory:", isolation_level=None)
    monkeypatch.setenv("AI_DEFAULT_ROUTING", '{"mode":"advanced"}')
    db.apply_schema(conn)
    monkeypatch.setenv("AI_DEFAULT_ROUTING", '{"mode":"simple"}')
    db.apply_schema(conn)
    assert ai_settings.load(conn).mode == "advanced"
    conn.close()

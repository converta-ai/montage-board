import os
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from app import ai_settings, db, desktop_profile, desktop_secrets, desktop_setup, main
from app.ai_providers import adapters
from app.keys import AgentKeys


@pytest.fixture
def desktop(monkeypatch, tmp_path):
    settings = replace(main.settings, desktop_home=tmp_path / "Profile")

    def test_cipher(data, decrypt):
        return bytes(byte ^ 0xAA for byte in data)

    monkeypatch.setattr(desktop_secrets, "_crypt", test_cipher)
    for module in (main, desktop_setup, ai_settings):
        monkeypatch.setattr(module, "settings", settings)
    with closing(db.connect()) as conn:
        old = ai_settings.load(conn)
    yield settings
    with closing(db.connect()) as conn:
        conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (old.model_dump_json(),))


def test_desktop_setup_and_cross_site_protection(human, desktop, tmp_path, monkeypatch):
    assert human.get("/", follow_redirects=False).headers["location"] == "/setup"
    page = human.get("/setup")
    assert page.status_code == 200 and page.headers["x-frame-options"] == "DENY"
    assert "/static/js/components.js" in page.text
    assert human.get("/api/health").json()["app"] == "montage-board"
    assert human.get("/api/setup").json()["projects"] == str(desktop.desktop_home / "Projects")
    for headers in (
        {"Origin": "https://foreign.test"},
        {"Origin": "http://localhost:9000"},
        {"Origin": "null"},
        {"Referer": "http://localhost:9000/foreign"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ):
        assert human.get("/api/projects", headers=headers).status_code == 403
        assert human.post("/api/setup/check", json={}, headers=headers).status_code == 403
    assert human.get("/api/projects", headers={"Origin": "http://localhost:8765"}).status_code == 200
    assert human.post("/api/projects", json={"name": "Too early"}).status_code == 409
    assert human.post("/api/setup", json={"projects": str(desktop.desktop_home)}).status_code == 422

    key = "test-secret-provider-key"
    provider = {"key": key, "url": "http://127.0.0.1:19000/v1?token=private-url"}
    monkeypatch.setattr(adapters()["openai_compatible"], "check", lambda target: (
        ["mock-text", target.key] if target.key == key else []
    ))
    check = human.post("/api/setup/check", json=provider, headers={"Origin": "http://localhost:8765"})
    assert check.json() == {"reachable": True, "models": ["mock-text"]}
    assert key not in check.text
    assert human.post("/api/setup/check", json={"url": "http://example.test", "key": key}).status_code == 422

    projects = tmp_path / "Проекты с пробелами"
    body = {"projects": str(projects), "provider": provider, "mode": "advanced", "models": {"prompt": "mock-text"}}
    assert human.post("/api/setup", json=body).status_code == 200
    assert human.post("/api/setup", json=body).status_code == 409
    assert human.get("/").status_code == 200
    assert desktop.projects_root == projects
    assert desktop.db_path.is_relative_to(desktop.desktop_home)
    assert projects.is_dir()
    settings_api = human.get("/api/settings/ai")
    assert settings_api.json()["active"]["prompt"]["model"] == "mock-text"
    assert settings_api.json()["providers"][0]["key_masked"] == "••••••••"
    assert key not in settings_api.text and "private-url" not in settings_api.text
    assert key.encode() not in (desktop.desktop_home / "setup.dpapi").read_bytes()
    assert desktop_profile.load(desktop.desktop_home)["provider"]["key"] == key


def test_setup_can_defer_provider_without_changing_projects(human, desktop, tmp_path):
    projects = tmp_path / "My projects"
    assert human.post("/api/setup", json={"projects": str(projects)}).status_code == 200
    assert human.get("/api/setup").json()["complete"]
    assert human.get("/api/setup").json()["provider_configured"] is False
    assert human.get("/api/system/info").json()["desktop_setup"]
    body = {"projects": str(tmp_path / "different"), "provider": {"key": "mock", "url": "https://example.test"},
            "models": {"prompt": "mock"}}
    assert human.post("/api/setup", json=body).status_code == 200
    assert desktop.projects_root == projects
    assert not human.get("/api/system/info").json()["desktop_setup"]


def test_desktop_agent_keys_do_not_write_env(desktop):
    env_file = desktop.desktop_home / ".env"
    protected = desktop.desktop_home / "agents.dpapi"
    store = AgentKeys(env_file, protected)
    key = store.create("test-desktop-agent", "read")
    assert key.encode() not in protected.read_bytes()
    assert not env_file.exists()
    assert AgentKeys(env_file, protected).authenticate(key)[1].role == "read"


def test_backup_keeps_the_previous_schema_and_data(monkeypatch, desktop):
    with monkeypatch.context() as patch:
        patch.setattr(db, "settings", desktop)
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.execute("PRAGMA user_version=1")
            conn.execute("CREATE TABLE example(x)")
            conn.execute("INSERT INTO example VALUES ('preserved')")
            conn.commit()
            db._backup_desktop_schema(conn)
            conn.execute("PRAGMA user_version=999")
            with pytest.raises(RuntimeError, match="newer version"):
                db._backup_desktop_schema(conn)
    backup, = desktop.backup_dir.glob("*.db")
    with closing(sqlite3.connect(backup)) as conn:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("SELECT x FROM example").fetchone()[0] == "preserved"


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_real_windows_dpapi(tmp_path):
    file = tmp_path / "secret.dpapi"
    secret = "Windows secret test token"
    desktop_secrets.write(file, {"key": secret})
    assert secret.encode() not in file.read_bytes()
    assert desktop_secrets.read(file) == {"key": secret}

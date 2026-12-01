"""Тесты работают в своей временной папке и со своим .env — настоящие MONTAGE_ROOT и .env не трогаются."""

import os
import tempfile
import uuid
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="mb-test-"))
ROOT = _TMP / "Montage"
ROOT.mkdir()
ENV = _TMP / "test.env"
ENV.write_text("AGENT_KEYS=\n", encoding="utf-8")
os.environ.update({
    "MONTAGE_ROOT": str(ROOT),
    "MB_ENV_FILE": str(ENV),
    "LOCAL_PORT": "8765",
    "TUNNEL_PORT": "8766",
    "DISK_WARN_GB": "2",
    "HUMAN_NAME": "Владелец",
    "CLAIM_MINUTES": "30",
    "MAX_UPLOAD_MB": "5",
    "APPROVED_MODE": "hardlink",
    "AI_PROMPT_MODEL": "",  # Тесты исходной модели проверяют запасной маршрут.
    "AI_PROVIDER_CONFIG": "{}",
    "AI_DEFAULT_ROUTING": "{}",
})

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.keys import agent_keys  # noqa: E402
from app.main import app  # noqa: E402

LOCAL_URL = "http://localhost:8765"
TUNNEL_URL = "http://board.example.com:8766"
CSRF = {"X-Requested-With": "montage-board"}

JPG = ("frame.jpg", b"\xff\xd8\xff" + b"0" * 500)
MP4 = ("clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"1" * 800)

_keys: dict[str, str] = {}


def agent_key(name: str) -> str:
    if name not in _keys:
        _keys[name] = agent_keys.create(name)
    return _keys[name]


def err(response) -> dict:
    return response.json()["error"]


def make_shots(client, project_id, shots, **kw):
    return client.post(f"/api/projects/{project_id}/shots", json={"shots": shots, **kw})


def upload(client, shot_id, kind, file=JPG):
    name, data = file
    return client.post(f"/api/shots/{shot_id}/files", data={"kind": kind}, files={"file": (name, data)})


def set_status(client, shot_id, status, **kw):
    return client.post(f"/api/shots/{shot_id}/status", json={"status": status, **kw})


@pytest.fixture
def human():
    client = TestClient(app, base_url=LOCAL_URL, headers=CSRF)
    client.get("/")  # браузер получает сессию при открытии страницы
    return client


@pytest.fixture
def agent():
    return TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": agent_key("test-agent")})


@pytest.fixture
def other_agent():
    return TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": agent_key("other-agent")})


@pytest.fixture
def project(human):
    r = human.post("/api/projects", json={"name": "Тестовый проект", "folder": f"P-{uuid.uuid4().hex[:8]}"})
    assert r.status_code == 201, r.text
    return r.json()

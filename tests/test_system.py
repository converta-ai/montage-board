from conftest import LOCAL_URL
from fastapi.testclient import TestClient

from app.main import app
from app.system import disk_status, project_folders


def test_health_without_key():
    r = TestClient(app, base_url=LOCAL_URL).get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"


def test_index_page_gives_browser_session():
    r = TestClient(app, base_url=LOCAL_URL).get("/")
    assert r.status_code == 200
    assert '<html lang="ru">' in r.text
    assert r.headers["cache-control"] == "no-cache"
    assert "mb_session" in r.cookies


def test_disk_endpoint_is_consistent(human):
    d = human.get("/api/system/disk").json()
    assert d["total_bytes"] >= d["free_bytes"] > 0
    assert d["low"] == (d["free_bytes"] < d["warn_threshold_bytes"])


def test_disk_low_flag(tmp_path):
    assert disk_status(tmp_path, warn_gb=10**6)["low"] is True
    assert disk_status(tmp_path, warn_gb=0)["low"] is False


def test_project_folders_skip_service_dirs(tmp_path):
    for name in ["_app", "_data", "_backup", ".git", "Space-Pancakes"]:
        (tmp_path / name).mkdir()
    (tmp_path / "notes.txt").write_text("не папка")
    assert project_folders(tmp_path) == ["Space-Pancakes"]


def test_meta_lists_statuses(agent):
    meta = agent.get("/api/meta").json()
    codes = [s["code"] for s in meta["statuses"]]
    assert codes == ["draft", "need_frames", "frames_ready", "need_video", "video_ready", "rework", "accepted"]
    assert {s["code"] for s in meta["statuses"] if s["human_only"]} == {"need_video", "accepted"}

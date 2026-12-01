import sqlite3
from pathlib import Path

from conftest import LOCAL_URL, err
from fastapi.testclient import TestClient

from app import db
from app.main import app


def _upload(client, pid, name, data):
    return client.post(f"/api/projects/{pid}/inputs", files={"file": (name, data)})


def test_upload_reuses_identical_file(human, project):
    pid = project["id"]
    r = _upload(human, pid, "narration-full.mp3", b"ID3 audio")
    assert r.status_code == 201
    assert (r.json()["path"], r.json()["kind"], r.json()["reused"]) == ("_inputs/narration-full.mp3", "audio", False)
    again = _upload(human, pid, "narration-full.mp3", b"ID3 audio").json()
    assert (again["path"], again["reused"]) == ("_inputs/narration-full.mp3", True)
    other = _upload(human, pid, "narration-full.mp3", b"ID3 other").json()
    assert other["path"] == "_inputs/narration-full (2).mp3"


def test_list_inputs_includes_subfolders(human, project):
    nested = Path(project["folder_path"]) / "_inputs" / "Refs"
    nested.mkdir(parents=True)
    (nested / "Фон.png").write_bytes(b"png")
    (nested / ".hidden").write_bytes(b"x")
    items = {i["path"]: i for i in human.get(f"/api/projects/{project['id']}/inputs").json()["items"]}
    assert items["_inputs/Refs/Фон.png"]["kind"] == "image"
    assert items["_inputs/Refs/Фон.png"]["folder"] == "_inputs/Refs"
    assert "_inputs/Refs/.hidden" not in items


def test_header_files_must_exist_in_project(human, project):
    pid = project["id"]
    _upload(human, pid, "voice.wav", b"RIFF")
    _upload(human, pid, "kitchen.png", b"png")
    r = human.patch(f"/api/projects/{pid}", json={
        "voiceover_file": "_inputs\\voice.wav",  # обратные слэши Windows тоже понимаем
        "style_images": ["_inputs/kitchen.png"],
        "characters": [{"name": "Captain Ada", "refs": ["_inputs/kitchen.png"]}],
    })
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["voiceover_file"] == "_inputs/voice.wav"
    assert p["style_images"] == ["_inputs/kitchen.png"]
    assert p["characters"][0]["refs"] == ["_inputs/kitchen.png"]

    for bad in ["_inputs/nope.wav", "../../Windows/win.ini"]:
        r = human.patch(f"/api/projects/{pid}", json={"voiceover_file": bad})
        assert r.status_code == 400 and err(r)["code"] == "invalid_path", bad


def test_timestamps_attachment_is_independent_of_script_and_audio(human, agent, project):
    pid = project["id"]
    url = f"/api/projects/{pid}"
    assert project["timestamps_file"] is None
    for name, data in (("voice.wav", b"RIFF"), ("script.md", b"# script"), ("track.TXT", b"00:01 intro"),
                       ("track.lrc", b"[00:02]line")):
        assert _upload(human, pid, name, data).status_code == 201
    r = human.patch(url, json={"voiceover_file": "_inputs/voice.wav", "script_file": "_inputs/script.md",
                              "timestamps_file": "_inputs/track.TXT"})
    assert r.status_code == 200, r.text
    assert agent.get(url).json()["timestamps_file"] == "_inputs/track.TXT"

    assert human.patch(url, json={"timestamps_file": "_inputs/voice.wav"}).status_code == 415
    assert human.patch(url, json={"timestamps_file": "../../track.TXT"}).status_code == 400
    assert agent.patch(url, json={"timestamps_file": None}).status_code == 403
    assert human.patch(url, json={"timestamps_file": "_inputs/track.lrc"}).status_code == 200
    assert human.get(url).json()["timestamps_file"] == "_inputs/track.lrc"

    updated = human.patch(url, json={"timestamps_file": None}).json()
    assert updated["timestamps_file"] is None
    assert updated["script_file"] == "_inputs/script.md" and updated["voiceover_file"] == "_inputs/voice.wav"
    assert human.get(f"{url}/raw/_inputs/track.lrc").content == b"[00:02]line"


def test_timestamps_column_migrates_existing_projects():
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        conn.executescript(db.SCHEMA.replace("    timestamps_file  TEXT,\n", ""))
        conn.execute("PRAGMA user_version = 13")
        conn.execute(
            "INSERT INTO projects (folder, name, script_file, voiceover_file, created_at, created_by, updated_at, updated_by) "
            "VALUES ('Old', 'Старый проект', 'script.md', 'track.wav', '2026-11-01', 'Владелец', '2026-11-01', 'Владелец')"
        )
        db.apply_schema(conn)
        assert conn.execute("PRAGMA user_version").fetchone() == (db.SCHEMA_VERSION,)
        assert conn.execute("SELECT script_file, voiceover_file, timestamps_file FROM projects").fetchone() == (
            "script.md", "track.wav", None,
        )
    finally:
        conn.close()


def test_raw_file_and_traversal(human, agent, project):
    pid = project["id"]
    _upload(human, pid, "ref.jpg", b"jpegdata")
    assert agent.get(f"/api/projects/{pid}/raw/_inputs/ref.jpg").content == b"jpegdata"
    assert agent.get(f"/api/projects/{pid}/raw/..%2F..%2Ftest.env").status_code == 404


def test_agent_reads_but_cannot_upload_inputs(agent, project):
    assert agent.get(f"/api/projects/{project['id']}/inputs").status_code == 200
    r = _upload(agent, project["id"], "x.mp3", b"x")
    assert r.status_code == 403 and err(r)["code"] == "human_only"


def test_duplicate_as_template(human, project):
    pid = project["id"]
    _upload(human, pid, "ada.jpg", b"face")
    _upload(human, pid, "voice.mp3", b"audio")
    human.patch(f"/api/projects/{pid}", json={
        "client": "Paul F", "format_resolution": "1920×1080", "format_fps": 25, "brief": "эпизод 1",
        "voiceover_file": "_inputs/voice.mp3", "style_text": "тёплая деревенская кухня",
        "characters": [{"name": "Captain Ada", "refs": ["_inputs/ada.jpg"]}],
        "rules": [{"text": "без искажённых пальцев"}],
    })
    r = human.post(f"/api/projects/{pid}/duplicate", json={"name": "Эпизод 2", "folder": project["folder"] + "-ep2"})
    assert r.status_code == 201, r.text
    copy = r.json()
    assert (copy["client"], copy["format_fps"], copy["style_text"]) == ("Paul F", 25, "тёплая деревенская кухня")
    assert copy["characters"][0]["refs"] == ["_inputs/ada.jpg"]
    assert copy["rules"][0]["text"] == "без искажённых пальцев"
    assert copy["brief"] is None and copy["voiceover_file"] is None  # эпизодное не переносится
    assert copy["copied_files"] == 1
    assert (Path(copy["folder_path"]) / "_inputs" / "ada.jpg").read_bytes() == b"face"


def test_pages_served_with_session():
    client = TestClient(app, base_url=LOCAL_URL)
    for page in ["/", "/p/1", "/settings"]:
        r = client.get(page)
        assert r.status_code == 200 and "mb_session" in r.cookies, page

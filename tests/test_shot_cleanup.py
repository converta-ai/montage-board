import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from conftest import MP4, make_shots, set_status, upload

from app import db, prompt_history, shot_cleanup


def _shot(human, project, **fields):
    return make_shots(human, project["id"], [{"code": "01", **fields}]).json()["created"][0]["id"]


def _clear(human, project, action, *shot_ids):
    return human.post(f"/p/{project['id']}/clear-shots", json={"action": action, "shot_ids": shot_ids})


def test_only_browser_session_and_shots_from_the_project(human, agent, project):
    sid = _shot(human, project, prompt_first="сохранить")
    assert _clear(agent, project, "prompts", sid).status_code == 403
    rejected = _clear(human, project, "prompts", sid, sid + 1_000_000)
    assert rejected.status_code == 409
    assert human.get(f"/api/shots/{sid}").json()["prompt_first"] == "сохранить"
    assert "/p/{project_id}/clear-shots" not in human.get("/api/openapi.json").json()["paths"]


def test_every_prompt_stage_has_empty_current_and_restorable_history(human, project):
    sid = _shot(human, project, prompt_first="первый", prompt_video="общее видео")
    conn = db.connect()
    with db.tx(conn):
        conn.execute("UPDATE shots SET prompt_last = 'старый последний' WHERE id = ?", (sid,))
        for stage in ("video_fl", "video_f", "loop", "rework"):
            prompt_history.add_version(conn, sid, stage, stage, origin="manual", author="Владелец",
                                       author_kind="human", created_by="Владелец")
    conn.close()
    assert _clear(human, project, "prompts", sid).status_code == 200
    shot = human.get(f"/api/shots/{sid}").json()
    assert [shot[f] for f in prompt_history.FIELD_STAGE] == ["", "", ""]
    versions = human.get(f"/api/shots/{sid}/prompts").json()["items"]
    for stage in prompt_history.STAGES:
        current = [v for v in versions if v["stage"] == stage and v["current"]]
        assert len(current) == 1
        assert current[0]["text"] == ""
        old = next(v for v in versions if v["stage"] == stage and not v["current"])
        assert old["text"]
        assert human.post(f"/api/prompts/{old['id']}/make-current").status_code == 200
    shot = human.get(f"/api/shots/{sid}").json()
    assert [shot[f] for f in prompt_history.FIELD_STAGE] == ["первый", "старый последний", "общее видео"]


def test_clear_all_moves_history_and_approved_then_expires(human, project):
    sid = _shot(human, project, prompt_video="движение", description="описание", scene="сцена",
                voiceover_text="озвучка", tc_start=0, tc_end=3, shot_type="b_roll", assignee="Владелец")
    ids = [upload(human, sid, slot, MP4).json()["id"] if slot == "clip" else upload(human, sid, slot).json()["id"]
           for slot in ("first_frame", "first_frame", "last_frame", "clip")]
    assert set_status(human, sid, "accepted").status_code == 200
    before = human.get(f"/api/shots/{sid}").json()
    root = Path(project["folder_path"])
    originals = {f["path"]: (root / f["path"]).read_bytes() for f in before["files"]}
    approved = next((root / "approved").glob("*.mp4"))
    originals[approved.relative_to(root).as_posix()] = approved.read_bytes()

    response = _clear(human, project, "all", sid)
    assert response.status_code == 200, response.text
    assert response.json() == {"count": 1, "missing_files": []}
    after = human.get(f"/api/shots/{sid}").json()
    for field in ("id", "description", "voiceover_text", "tc_start_sec", "tc_end_sec", "shot_type", "scene",
                  "assignee", "status"):
        assert after[field] == before[field]
    assert after["status"] == "accepted"
    assert after["files"] == [] and after["prompt_video"] == ""
    assert all(after[kind] is None for kind in ("first_frame", "last_frame", "clip"))
    assert all(human.get(f"/api/files/{fid}").status_code == 404 for fid in ids)

    manifest_path, = (shot_cleanup._trash_root() / str(project["id"])).glob("*/manifest.json")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest["files"]:
        assert entry["shot_id"] == sid and entry["shot_code"] == "01"
        source = entry["original_path"]
        assert not (root / source).exists()
        assert (manifest_path.parent / entry["trash_name"]).read_bytes() == originals.pop(source)
    assert not originals
    entry = human.get(f"/api/shots/{sid}/journal").json()["items"][0]
    assert (entry["action"], entry["actor"], entry["ts"]) == ("clear_all", "Владелец", manifest["cleared_at"])

    shot_cleanup.maintain_trash()
    assert manifest_path.exists()
    manifest["expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    shot_cleanup.maintain_trash()
    assert not manifest_path.parent.exists()
    assert not approved.exists()


def test_failed_move_restores_files_and_rolls_back_entire_batch(human, project, monkeypatch):
    sid = _shot(human, project, prompt_first="оставить")
    first = upload(human, sid, "first_frame").json()
    upload(human, sid, "last_frame")
    root = Path(project["folder_path"])
    original = root / first["path"]
    before = original.read_bytes()
    move = shot_cleanup._move_assets

    def fail_after_first(root, batch, assets):
        move(root, batch, assets[:1])
        raise OSError("test: ошибка второго перемещения")

    monkeypatch.setattr(shot_cleanup, "_move_assets", fail_after_first)
    assert _clear(human, project, "all", sid).status_code == 507
    shot = human.get(f"/api/shots/{sid}").json()
    assert len(shot["files"]) == 2
    assert shot["prompt_first"] == "оставить"
    assert original.read_bytes() == before
    assert not list((shot_cleanup._trash_root() / str(project["id"])).glob("*"))
    assert "clear_all" not in {e["action"] for e in human.get(f"/api/shots/{sid}/journal").json()["items"]}


def test_cleanup_recovers_a_move_interrupted_before_commit(human, project):
    sid = _shot(human, project)
    uploaded = upload(human, sid, "first_frame").json()
    root = Path(project["folder_path"])
    source = root / uploaded["path"]
    file_bytes = source.read_bytes()
    batch = shot_cleanup._trash_root() / str(project["id"]) / uuid4().hex
    entry = {"original_path": uploaded["path"], "trash_name": source.name, "missing": False}
    shot_cleanup._write_manifest(batch, {
        "project_id": project["id"], "project_folder": project["folder"], "journal_id": -1, "files": [entry],
    })
    shot_cleanup._move_assets(root, batch, [entry])
    assert not source.exists()
    shot_cleanup.maintain_trash()
    assert source.read_bytes() == file_bytes
    assert not batch.exists()

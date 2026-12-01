from pathlib import Path

from conftest import MP4, err, make_shots, set_status, upload
from test_live import _collect

from app import approved, db


def _change(client, project, status, *ids):
    return client.post(f"/p/{project['id']}/shot-status", json={"status": status, "shot_ids": ids})


def _records(ids):
    conn = db.connect()
    try:
        return [dict(conn.execute("SELECT * FROM shots WHERE id = ?", (sid,)).fetchone()) for sid in ids]
    finally:
        conn.close()


def test_bulk_status_preserves_other_fields_and_publishes_one_batch(human, project):
    payload = {"description": "описание", "voiceover_text": "текст", "tc_start": 1, "tc_end": 4,
               "prompt_first": "кадр", "scene": "сцена", "assignee": "Исполнитель"}
    statuses = ["draft", "need_frames", "video_ready", "draft"]
    shots = make_shots(human, project["id"], [
        {"code": f"0{i}", "status": status, **payload} for i, status in enumerate(statuses, 1)
    ]).json()["created"]
    ids = [s["id"] for s in shots]
    conn = db.connect()
    with db.tx(conn):
        conn.execute("UPDATE shots SET rework_target = 'video', rework_comment = 'Прежняя правка', "
                     "claimed_by = 'test-agent', claimed_until = ? WHERE id = ?", (db.now_plus(5), ids[0]))
    conn.close()
    before = _records(ids)
    got = _collect(lambda: _change(human, project, "rework", *ids[:3]))
    assert len(got) == 1
    assert [(e["shot_id"], e["actor"], e["old"], e["new"]) for e in got[0]] == [
        (sid, "Владелец", previous, "rework") for sid, previous in zip(ids, statuses[:3])
    ]
    after = _records(ids)
    assert after[-1] == before[-1]
    for old, new in zip(before[:3], after[:3]):
        assert new["status"] == "rework"
        assert new == {**old, "status": "rework", "updated_at": new["updated_at"], "updated_by": "Владелец"}
        entry = human.get(f"/api/shots/{new['id']}/journal").json()["items"][0]
        assert (entry["actor"], entry["ts"], entry["old"], entry["new"]) == (
            "Владелец", new["updated_at"], old["status"], "rework",
        )
    assert _collect(lambda: _change(human, project, "rework", *ids[:3])) == []


def test_bulk_status_is_human_only_and_rejects_invalid_selection(human, agent, project):
    sid = make_shots(human, project["id"], [{"code": "01"}]).json()["created"][0]["id"]
    denied = _change(agent, project, "need_frames", sid)
    assert denied.status_code == 403 and err(denied)["code"] == "human_only"
    rejected = _change(human, project, "need_frames", sid, sid + 1_000_000)
    assert rejected.status_code == 409 and err(rejected)["code"] == "selection_changed"
    assert _records([sid])[0]["status"] == "draft"
    assert "/p/{project_id}/shot-status" not in human.get("/api/openapi.json").json()["paths"]


def test_bulk_accept_syncs_only_selected_approved_clips(human, project):
    shots = make_shots(human, project["id"], [{"code": code} for code in ("01", "02", "03")]).json()["created"]
    ids = [s["id"] for s in shots]
    clips = [upload(human, sid, "clip", MP4).json()["path"] for sid in ids]
    set_status(human, ids[2], "accepted")
    root = Path(project["folder_path"])
    path = root / "approved" / "030_03.mp4"
    inode = path.stat().st_ino

    response = _change(human, project, "accepted", *ids[:2])
    assert response.status_code == 200, response.text
    assert {p.name for p in path.parent.iterdir()} == {"010_01.mp4", "020_02.mp4", "030_03.mp4"}

    assert _change(human, project, "draft", *ids[:2]).status_code == 200
    assert list(path.parent.iterdir()) == [path]
    assert path.stat().st_ino == inode
    assert all((root / clip).read_bytes() == MP4[1] for clip in clips)


def test_approved_export_failure_rolls_back_the_status_batch(human, project, monkeypatch):
    shots = make_shots(human, project["id"], [{"code": code} for code in ("01", "02")]).json()["created"]
    ids = [s["id"] for s in shots]
    for sid in ids:
        assert upload(human, sid, "clip", MP4).status_code == 201
    before = _records(ids)
    original = approved._place

    def fail_second(src, dst):
        if dst.name == "020_02.mp4":
            raise OSError("test: cannot write second export file")
        original(src, dst)

    monkeypatch.setattr(approved, "_place", fail_second)
    response = _change(human, project, "accepted", *ids)
    assert response.status_code == 507 and err(response)["code"] == "approved_write_failed"
    assert _records(ids) == before
    assert list((Path(project["folder_path"]) / "approved").iterdir()) == []
    for sid in ids:
        assert all(e["action"] != "status" for e in human.get(f"/api/shots/{sid}/journal").json()["items"])

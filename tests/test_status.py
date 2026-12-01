import os
from pathlib import Path

from conftest import MP4, err, make_shots, set_status, upload


def test_full_workflow_agent_and_human(agent, human, project):
    pid, folder = project["id"], Path(project["folder_path"])
    sid = make_shots(agent, pid, [{"code": "P2"}]).json()["created"][0]["id"]

    assert set_status(agent, sid, "need_frames").status_code == 200
    r = set_status(agent, sid, "frames_ready")
    assert r.status_code == 409 and err(r)["code"] == "missing_file"

    r = upload(agent, sid, "first_frame")
    assert r.status_code == 201 and r.json()["path"] == "frames/P2_first_v1.jpg"
    assert (folder / "frames" / "P2_first_v1.jpg").is_file()

    r = upload(agent, sid, "clip", MP4)  # кадры ещё не одобрены
    assert r.status_code == 403 and err(r)["code"] == "upload_not_allowed"

    assert set_status(agent, sid, "frames_ready").status_code == 200

    r = set_status(agent, sid, "need_video")
    assert r.status_code == 403
    e = err(r)
    assert e["code"] == "forbidden_transition"
    assert "«Нужно видео»" in e["message"] and "владелец" in e["message"].lower()
    assert e["how_to_fix"] and e["details"]["allowed"] == ["rework"]

    assert set_status(human, sid, "need_video").status_code == 200

    v1 = upload(agent, sid, "clip", MP4).json()
    v2 = upload(agent, sid, "clip", ("render.mp4", MP4[1] + b"v2")).json()
    assert (v1["path"], v2["path"]) == ("clips/P2_v1.mp4", "clips/P2_v2.mp4")
    assert (folder / "clips" / "P2_v1.mp4").is_file()  # старая версия не затёрта
    assert agent.get(f"/api/shots/{sid}").json()["version"] == 2

    assert set_status(agent, sid, "video_ready").status_code == 200

    r = set_status(agent, sid, "accepted")
    assert r.status_code == 403
    assert err(r)["code"] == "forbidden_transition" and "«Принято»" in err(r)["message"]

    r = set_status(human, sid, "accepted")
    assert r.status_code == 200
    approved = folder / "approved" / "010_P2.mp4"
    assert approved.read_bytes() == MP4[1] + b"v2"
    assert r.json()["approved_path"] == str(approved)
    assert os.stat(approved).st_nlink == 2  # жёсткая ссылка: места на диске не занимает

    statuses = [(e["actor"], e["old"], e["new"])
                for e in reversed(agent.get(f"/api/shots/{sid}/journal").json()["items"]) if e["action"] == "status"]
    assert statuses == [
        ("test-agent", "draft", "need_frames"),
        ("test-agent", "need_frames", "frames_ready"),
        ("Владелец", "frames_ready", "need_video"),
        ("test-agent", "need_video", "video_ready"),
        ("Владелец", "video_ready", "accepted"),
    ]

    r = agent.patch(f"/api/shots/{sid}", json={"description": "x"})
    assert r.status_code == 403 and err(r)["code"] == "shot_accepted"
    assert upload(agent, sid, "clip", MP4).status_code == 403

    export = agent.get(f"/api/projects/{pid}/export").json()
    assert export["complete"] is True
    assert [(i["number"], i["code"], i["clip_version"]) for i in export["items"]] == [("010", "P2", 2)]


def test_rework_video_cycle(agent, human, project):
    sid = make_shots(human, project["id"], [{"code": "B1", "status": "need_video"}]).json()["created"][0]["id"]
    upload(agent, sid, "clip", MP4)
    assert set_status(agent, sid, "video_ready").status_code == 200

    r = set_status(agent, sid, "rework")
    assert r.status_code == 400 and err(r)["code"] == "comment_required"

    r = set_status(agent, sid, "rework", comment="пальцы слиплись на 0:03")
    assert r.status_code == 200
    shot = r.json()
    assert (shot["rework_target"], shot["rework_comment"]) == ("video", "пальцы слиплись на 0:03")
    assert agent.get(f"/api/shots/{sid}/comments").json()["items"][-1]["kind"] == "rework"

    r = set_status(agent, sid, "frames_ready")
    assert r.status_code == 403 and err(r)["details"]["allowed"] == ["video_ready"]

    assert upload(agent, sid, "clip", MP4).json()["version"] == 2
    r = set_status(agent, sid, "video_ready")
    assert r.status_code == 200 and r.json()["rework_target"] is None


def test_rework_frames_cycle(agent, human, project):
    sid = make_shots(human, project["id"], [{"code": "B2", "status": "frames_ready"}]).json()["created"][0]["id"]
    r = set_status(human, sid, "rework", comment="другой ракурс")
    assert r.json()["rework_target"] == "frames"
    assert upload(agent, sid, "clip", MP4).status_code == 403
    assert upload(agent, sid, "first_frame").status_code == 201
    assert set_status(agent, sid, "frames_ready").status_code == 200


def test_unaccept_and_reorder_keep_approved_in_sync(human, project):
    pid, folder = project["id"], Path(project["folder_path"])
    a, b = [s["id"] for s in make_shots(human, pid, [{"code": "A", "status": "need_video"},
                                                     {"code": "B", "status": "need_video"}]).json()["created"]]
    upload(human, a, "clip", ("a.mp4", b"AAAA"))
    upload(human, b, "clip", ("b.mp4", b"BBBB"))
    set_status(human, a, "accepted")
    set_status(human, b, "accepted")
    names = lambda: sorted(p.name for p in (folder / "approved").iterdir())  # noqa: E731
    assert names() == ["010_A.mp4", "020_B.mp4"]

    human.put(f"/api/projects/{pid}/order", json={"shot_ids": [b, a]})
    assert names() == ["010_B.mp4", "020_A.mp4"]
    assert (folder / "approved" / "010_B.mp4").read_bytes() == b"BBBB"

    set_status(human, b, "rework", comment="переснять")
    assert names() == ["020_A.mp4"]
    assert (folder / "clips" / "B_v1.mp4").read_bytes() == b"BBBB"  # оригинал на месте


def test_same_status_is_noop(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    r = set_status(agent, sid, "draft")
    assert r.status_code == 200 and r.json()["changed"] is False


def test_unknown_status_lists_allowed(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    r = set_status(agent, sid, "done")
    assert r.status_code == 400 and "accepted" in err(r)["details"]["allowed"]


def test_russian_status_label_accepted(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    assert set_status(agent, sid, "Нужны кадры").json()["status"] == "need_frames"


def test_submitting_work_releases_claim(agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1", "status": "need_frames"}]).json()["created"][0]["id"]
    agent.post(f"/api/shots/{sid}/claim")
    upload(agent, sid, "first_frame")
    assert set_status(agent, sid, "frames_ready").json()["claimed_by"] is None


def test_claimed_shot_status_blocked_for_other(agent, other_agent, project):
    sid = make_shots(agent, project["id"], [{"code": "A1"}]).json()["created"][0]["id"]
    agent.post(f"/api/shots/{sid}/claim")
    r = set_status(other_agent, sid, "need_frames")
    assert r.status_code == 409 and err(r)["code"] == "shot_claimed"

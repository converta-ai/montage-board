from conftest import MP4, JPG, make_shots, set_status, upload

from app import db


def _history(client, sid, stage="first"):
    items = client.get(f"/api/shots/{sid}/prompts").json()["items"]
    return [(v["version"], v["text"], v["origin"], v["author"], v["current"]) for v in items if v["stage"] == stage]


def _shot(client, project, **kw):
    return make_shots(client, project["id"], [{"code": "A1", **kw}]).json()["created"][0]["id"]


def test_every_write_is_a_version_and_field_stays_current(human, agent, project):
    sid = _shot(agent, project, prompt_first="v1")
    agent.patch(f"/api/shots/{sid}", json={"prompt_first": "v2", "prompt_video": "motion"})
    human.patch(f"/api/shots/{sid}", json={"prompt_first": "v3"})
    agent.patch(f"/api/shots/{sid}", json={"prompt_first": "v3"})  # тот же текст — версии нет
    assert _history(human, sid) == [
        (3, "v3", "manual", "Владелец", True), (2, "v2", "api", "test-agent", False), (1, "v1", "api", "test-agent", False)]
    assert _history(human, sid, "video") == [(1, "motion", "api", "test-agent", True)]
    assert agent.get(f"/api/shots/{sid}").json()["prompt_first"] == "v3"


def test_clearing_prompt_keeps_history(human, agent, project):
    sid = _shot(agent, project, prompt_first="v1")
    human.patch(f"/api/shots/{sid}", json={"prompt_first": None})
    assert _history(human, sid) == [(1, "v1", "api", "test-agent", False)]
    assert human.get(f"/api/shots/{sid}").json()["prompt_first"] is None


def test_import_and_batch_update_are_recorded(human, agent, project):
    sid = _shot(human, project, prompt_first="из импорта")
    make_shots(agent, project["id"], [{"code": "A1", "prompt_first": "пачкой"}], on_conflict="update")
    assert [(h[0], h[2]) for h in _history(human, sid)] == [(2, "api"), (1, "import")]


def test_text_without_history_is_saved_as_legacy_first(human, agent, project):
    sid = _shot(agent, project)
    conn = db.connect()
    conn.execute("UPDATE shots SET prompt_last = 'старый' WHERE id = ?", (sid,))
    conn.close()
    human.patch(f"/api/shots/{sid}", json={"prompt_last": "новый"})
    assert [(h[0], h[1], h[2], h[4]) for h in _history(human, sid, "last")] == [
        (2, "новый", "manual", True), (1, "старый", "legacy", False)]


def test_status_and_other_fields_do_not_create_versions(agent, project):
    sid = _shot(agent, project, prompt_first="v1")
    agent.patch(f"/api/shots/{sid}", json={"description": "x", "tool": "Kling"})
    set_status(agent, sid, "need_frames")
    assert agent.get(f"/api/shots/{sid}/prompts").json()["count"] == 1


def test_files_remember_their_first_frame(human, project):
    sid = _shot(human, project)
    first = upload(human, sid, "first_frame", JPG).json()["id"]
    last = upload(human, sid, "last_frame", JPG).json()["id"]
    clip = upload(human, sid, "clip", MP4).json()["id"]
    second = upload(human, sid, "first_frame", JPG).json()["id"]
    conn = db.connect()
    based = dict(conn.execute("SELECT id, based_on_first_id FROM files WHERE shot_id = ?", (sid,)).fetchall())
    conn.close()
    assert based == {first: None, last: first, clip: first, second: None}

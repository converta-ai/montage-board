"""Шаг 6: живые изменения — события журнала после COMMIT, поток Server-Sent Events."""

import asyncio
import json
import sqlite3
import threading
import time

from conftest import CSRF, err, make_shots, set_status
from fastapi.testclient import TestClient

from app import events
from app.events import hub
from app.main import app


def _collect(action):
    """Подписаться на все проекты, выполнить action() и вернуть то, что пришло подписчику."""
    async def run():
        subs = [hub.subscribe(pid) for pid in range(1, 400)]
        try:
            await asyncio.get_running_loop().run_in_executor(None, action)
            await asyncio.sleep(0.05)
            got = []
            for sub in subs:
                while not sub.queue.empty():
                    got.append(sub.queue.get_nowait())
            return got
        finally:
            for sub in subs:
                hub.unsubscribe(sub)

    return asyncio.run(run())


def test_status_change_is_one_message_with_details(human, agent, project):
    sid = make_shots(human, project["id"], [{"code": "S1"}]).json()["created"][0]["id"]
    got = _collect(lambda: set_status(agent, sid, "need_frames"))
    assert len(got) == 1, got
    (event,) = got[0]
    assert event["action"] == "status" and event["shot_id"] == sid and event["project_id"] == project["id"]
    assert (event["actor"], event["actor_kind"], event["old"], event["new"]) == ("test-agent", "agent", "draft", "need_frames")


def test_batch_transaction_arrives_as_one_message(human, project):
    shots = [{"code": f"B{i}"} for i in range(5)]
    got = _collect(lambda: make_shots(human, project["id"], shots))
    assert len(got) == 1 and [e["action"] for e in got[0]] == ["create"] * 5


def test_client_id_is_passed_through(human, project):
    sid = make_shots(human, project["id"], [{"code": "C1"}]).json()["created"][0]["id"]
    got = _collect(lambda: human.patch(f"/api/shots/{sid}", json={"scene": "x"}, headers={"X-Client-Id": "tab-42"}))
    assert got[0][0]["client"] == "tab-42"
    got = _collect(lambda: human.patch(f"/api/shots/{sid}", json={"scene": "y"}, headers={"X-Client-Id": "bad id!"}))
    assert got[0][0]["client"] is None


def test_failed_request_publishes_nothing(human, agent, project):
    sid = make_shots(human, project["id"], [{"code": "F1"}]).json()["created"][0]["id"]
    got = _collect(lambda: set_status(agent, sid, "accepted"))  # агенту нельзя
    assert got == []


def test_rollback_drops_pending_events():
    conn = sqlite3.connect(":memory:")
    published = []
    original = hub.publish
    hub.publish = published.append
    try:
        events.begin(conn)
        events.record(conn, {"project_id": 1, "id": 1})
        events.rollback(conn)
        events.commit(conn)
        events.begin(conn)
        events.record(conn, {"project_id": 1, "id": 2})
        events.commit(conn)
    finally:
        hub.publish = original
    # После отката публикуется пустой список (подписчики его не получают), после коммита — событие.
    assert published == [[], [{"project_id": 1, "id": 2}]]


def test_sse_stream_sends_hello_and_changes(human, agent, project):
    sid = make_shots(human, project["id"], [{"code": "L1"}]).json()["created"][0]["id"]

    def later():
        for _ in range(100):  # дождаться, пока поток подпишется
            if hub.count:
                break
            time.sleep(0.05)
        set_status(agent, sid, "need_frames")
        time.sleep(0.2)
        hub.close_all()

    threading.Thread(target=later, daemon=True).start()
    r = human.get(f"/api/projects/{project['id']}/events")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    blocks = [b for b in r.text.split("\n\n") if b.strip()]
    assert blocks[0].startswith("retry: 3000\nevent: hello")
    change = next(b for b in blocks if "event: changes" in b)
    data = json.loads(change.split("data: ", 1)[1])
    assert data[0]["action"] == "status" and data[0]["new"] == "need_frames" and data[0]["actor"] == "test-agent"
    assert change.startswith(f"id: {data[-1]['id']}\n")


def test_sse_needs_auth():
    anon = TestClient(app, base_url="http://localhost:8765", headers=CSRF)
    r = anon.get("/api/projects/1/events")
    assert r.status_code == 401 and err(r)["code"] == "auth_required"


def test_sse_unknown_project(human):
    r = human.get("/api/projects/99999/events")
    assert r.status_code == 404

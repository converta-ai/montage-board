import base64
import json
from contextlib import closing

import httpx
import pytest

from app import ai_settings, db, llm
from app.ai_providers import Reply
from conftest import make_shots, upload

PNG = b"\x89PNG\r\n\x1a\n" + b"preview"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"clip"


@pytest.fixture
def routes(monkeypatch):
    models = {process: f"model-{process}" for process in ("prompt", "image", "video", "transcribe")}
    monkeypatch.setenv("AI_PROVIDER_CONFIG", json.dumps({
        "demo": {"adapter": "openai_compatible", "url": "https://provider.test",
                 "models": {model: [process] for process, model in models.items()}},
    }))
    routing = ai_settings.Routing(mode="advanced", routes={
        process: ai_settings.Selection(provider="demo", model=model) for process, model in models.items()
    })
    with closing(db.connect()) as conn:
        old = ai_settings.load(conn)
        conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (routing.model_dump_json(),))
    yield
    with closing(db.connect()) as conn:
        conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (old.model_dump_json(),))


@pytest.fixture
def shot_api(human, project):
    shot = make_shots(human, project["id"], [
        {"code": "01", "prompt_first": "A frame.", "prompt_video": "A slow pan."},
    ]).json()["created"][0]
    return int(shot["id"]), f"/api/shots/{shot['id']}"


def start(human, path, process, target, **body):
    result = human.post(path + "/regenerations", json={
        "process": process, "target": target, "edit_request": "Мягкий свет", **body,
    })
    assert result.status_code == 202, result.text
    return human.get(path + "/regenerations").json()["items"][0]


def test_media_routes_and_transcript_rollback(human, shot_api, routes, monkeypatch):
    sid, path = shot_api
    calls = []

    def provider(request):
        calls.append(request.url.path)
        if request.url.path.endswith("/generations"):
            assert json.loads(request.content)["model"] == "model-image"
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})
        if request.url.path.endswith("/videos"):
            assert b"model-video" in request.content and b"input_reference" in request.content
            return httpx.Response(200, json={"id": "test-video", "status": "completed"})
        if request.url.path.endswith("/content"):
            return httpx.Response(200, headers={"content-type": "video/mp4"}, content=MP4)
        assert request.url.path.endswith("/transcriptions")
        assert b"model-transcribe" in request.content and b"ftypmp42" in request.content
        return httpx.Response(200, json={"text": f"Версия {len(calls)}"})

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(provider))
    image = start(human, path, "image", "first_frame")
    assert image["status"] == "succeeded", image
    assert human.get(f"/api/files/{image['result_id']}").content == PNG
    video = start(human, path, "video", "clip")
    assert video["status"] == "succeeded", video
    assert human.get(f"/api/files/{video['result_id']}").content == MP4
    first = start(human, path, "transcribe", "audio")
    second = start(human, path, "transcribe", "audio")
    assert [first["status"], second["status"]] == ["succeeded", "succeeded"]
    assert human.post(f"/api/transcripts/{first['result_id']}/make-current").status_code == 200
    older, current = human.get(path + "/transcripts").json()["items"]
    assert not older["is_current"] and current["is_current"]
    assert human.get(path + "/regenerations").json()["has_audio"]


def test_prompt_keeps_manual_change_and_shows_historical_result(human, shot_api, routes, monkeypatch):
    sid, path = shot_api
    version = next(v for v in human.get(path + "/prompts").json()["items"] if v["stage"] == "first")

    def provider(request):
        assert json.loads(request.content)["model"] == "model-prompt"
        assert human.patch(path, json={"prompt_first": "Changed while waiting."}).status_code == 200
        return httpx.Response(200, json={"choices": [{"message": {
            "content": '{"prompt": "Edited by AI.", "note": "Свет."}',
        }}]})

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(provider))
    job = start(human, path, "prompt", "first", version_id=version["id"])
    assert job["status"] == "succeeded" and job["is_current"] == 0
    versions = [v for v in human.get(path + "/prompts").json()["items"] if v["stage"] == "first"]
    assert [v["text"] for v in versions] == ["Edited by AI.", "Changed while waiting.", "A frame."]
    assert human.post(f"/api/prompts/{version['id']}/make-current").status_code == 200


def test_media_history_uses_source_snapshot_and_failed_job_can_be_retried(human, shot_api, routes, monkeypatch):
    sid, path = shot_api
    assert upload(human, sid, "first_frame").status_code == 201

    def change_file(_conn, _actor, **request):
        assert upload(human, sid, "first_frame").status_code == 201
        request["destination"].write_bytes(PNG)
        return Reply("model-image", media_type="image/png")

    with monkeypatch.context() as patch:
        patch.setattr(llm, "run", change_file)
        version = start(human, path, "image", "first_frame")
    assert version["status"] == "succeeded" and not version["is_current"]
    assert human.get(path).json()["first_frame"]["id"] != version["result_id"]

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(lambda _request: httpx.Response(503)))
    failed = start(human, path, "image", "first_frame")
    retry = start(human, path, "image", "first_frame")
    assert failed["status"] == retry["status"] == "failed"
    assert retry["id"] > failed["id"] and not failed["result_id"]


def test_scoped_agent_job_audits_completion_and_checks_revocation(human, shot_api, routes, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app
    from conftest import LOCAL_URL

    sid, path = shot_api
    response = human.post("/api/settings/agents", json={"name": "job-agent", "role": "generate"})
    assert response.status_code == 201
    agent = TestClient(app, base_url=LOCAL_URL, headers={"X-API-Key": response.json()["key"]})

    def output(_request):
        return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]})

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(output))
    job = start(agent, path, "image", "first_frame")
    assert job["status"] == "succeeded"

    def revoke_during_request(request):
        assert human.delete("/api/settings/agents/job-agent").status_code == 200
        return output(request)

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(revoke_during_request))
    assert agent.post(path + "/regenerations", json={
        "process": "image", "target": "first_frame", "edit_request": "Мягкий свет",
    }).status_code == 202
    revoked = human.get(path + "/regenerations").json()["items"][0]
    assert revoked["status"] == "failed" and revoked["result_id"] is None
    assert human.get(path).json()["first_frame"]["id"] == job["result_id"]
    audit = human.get("/api/settings/agents/audit").json()["items"]
    assert {row["outcome"] for row in audit if row["actor"] == "job-agent" and row["action"] == "regeneration"} == {
        "succeeded", "failed",
    }

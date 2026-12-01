import pytest

from app import prompt_editor
from app.errors import ApiError
from conftest import make_shots, upload


def setup_prompt(human, project, **fields):
    shot = make_shots(human, project['id'], [{"code": "01", **fields}]).json()['created'][0]
    path = f"/api/shots/{shot['id']}/prompts"
    return shot['id'], path, human.get(path).json()['items']


@pytest.mark.parametrize('stage,prompt_field,last,expected', [
    ('first', 'prompt_first', False, 'first_frame'),
    ('last', 'prompt_last', False, 'last_frame'),
    ('video', 'prompt_video', False, 'video_first_only'),
    ('video', 'prompt_video', True, 'video_first_last'),
])
def test_human_rewrite_versions_and_context(human, agent, project, monkeypatch, stage, prompt_field, last, expected):
    human.patch(f"/api/projects/{project['id']}", json={"style_text": "Grayscale", "characters": [
        {"name": "Она", "description": "Dark wavy hair"},
    ]})
    sid, path, before = setup_prompt(human, project, tc_start="0:01", tc_end="0:05", **{prompt_field: "original"})
    if last:
        assert upload(human, sid, "last_frame").status_code == 201
    calls = []

    async def edit(payload, **_):
        calls.append(payload)
        return {"text": "rewritten", "note": "changed", "model": "test"}

    monkeypatch.setattr(prompt_editor, "rewrite", edit)
    body = {"stage": stage, "version_id": before[0]['id'], "text": "local draft", "edit_request": "take two"}
    assert agent.post(path + "/rewrite", json=body).status_code == 403
    assert not calls
    response = human.post(path + "/rewrite", json=body)
    assert response.status_code == 201, response.text
    saved, previous = human.get(path).json()['items']
    assert (saved['origin_label'], saved['author'], saved['text'], saved['edit_request'], saved['note']) == (
        'правка ИИ', 'Владелец', 'rewritten', 'take two', 'changed')
    assert saved['current'] and not previous['current'] and previous['text'] == 'original'
    assert calls[0]['prompt_type'] == expected and calls[0]['current_prompt'] == 'local draft'
    assert calls[0]['shot']['duration_s'] == 4
    assert calls[0]['project_style'] == 'Grayscale'
    assert 'Dark wavy hair' in calls[0]['characters'][0]['passport']
    if last:
        assert calls[0]['references'] == [{"role": "end", "description": "Последний кадр"}]
    assert human.post(path + "/rewrite", json=body).status_code == 409
    assert len(calls) == 1


def test_failed_rewrite_does_not_create_version(human, project, monkeypatch):
    _, path, before = setup_prompt(human, project, prompt_first="original")

    async def unavailable(_, **_context):
        raise ApiError(502, "prompt_edit_unavailable", "Нет связи с провайдером. Повторите позже.")

    monkeypatch.setattr(prompt_editor, "rewrite", unavailable)
    body = {"stage": "first", "version_id": before[0]['id'], "text": "original", "edit_request": "свет"}
    response = human.post(path + "/rewrite", json=body)
    assert response.status_code == 502
    assert 'Нет связи с провайдером' in response.json()['error']['message']
    assert human.get(path).json()['items'] == before


def test_concurrent_manual_save_wins(human, project, monkeypatch):
    sid, path, before = setup_prompt(human, project, prompt_first="original")

    async def edit(_, **_context):
        assert human.patch(f"/api/shots/{sid}", json={"prompt_first": "manual"}).status_code == 200
        return {"text": "rewritten", "note": "changed", "model": "test"}

    monkeypatch.setattr(prompt_editor, "rewrite", edit)
    response = human.post(path + "/rewrite", json={"stage": "first", "version_id": before[0]['id'],
                          "text": "original", "edit_request": "свет"})
    assert response.status_code == 409
    assert [v['text'] for v in human.get(path).json()['items']] == ['manual', 'original']


def test_rewrite_uses_default_alias_and_schema(human, project, monkeypatch, tmp_path):
    import dataclasses
    import json
    from contextlib import closing

    import httpx

    from app import ai_settings, db, llm

    monkeypatch.delenv("AI_PROMPT_MODEL")
    route = ai_settings.defaults()
    assert route.default.model == "montage-prompt-edit"
    key = tmp_path / "key"
    key.write_text("test-key", encoding="utf-8")
    monkeypatch.setattr(llm, "settings", dataclasses.replace(llm.settings, llm_key_file=key))
    sid, path, before = setup_prompt(human, project, prompt_first="original")
    calls = []

    def fake(request):
        body = json.loads(request.content)
        calls.append(body)
        if len(calls) == 1:
            return httpx.Response(404, json={"error": {"code": "model_not_found"}})
        return httpx.Response(200, headers={"x-litellm-response-cost": "0.001"}, json={
            "choices": [{"message": {"content": '{"prompt": "rewritten", "note": "Свет."}'}}],
        })

    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(fake))
    with closing(db.connect()) as conn:
        old = ai_settings.load(conn)
        conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (route.model_dump_json(),))
    try:
        result = human.post(path + "/rewrite", json={"stage": "first", "version_id": before[0]["id"],
                            "text": "original", "edit_request": "свет"})
        assert result.status_code == 201, result.text
        assert result.json()["cost_usd"] == 0.001
        assert [call["model"] for call in calls] == [route.default.model, llm.settings.llm_model]
        assert calls[0]["temperature"] == 0.3
        assert calls[0]["response_format"]["json_schema"]["strict"]
        assert "CURRENT_PROMPT\noriginal" in calls[0]["messages"][1]["content"]
    finally:
        with closing(db.connect()) as conn:
            conn.execute("UPDATE ai_settings SET routing = ? WHERE id = 1", (old.model_dump_json(),))

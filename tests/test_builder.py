"""Сборщик промтов: план, пакет, генерация (модель подменена), запись агента, защита ручной правки."""

import dataclasses
import json
import logging
import sqlite3
from pathlib import Path

import httpx
import pytest
from conftest import JPG, err, make_shots, set_status, upload

from app import db, llm, prompt_builder
from app.config import settings

KEY = "sk-test-secret-value-1234567890"
PLAN = {
    "characters": [{"id": "boxer", "look": "ring"}, {"id": "gator"}], "preset": "neon", "framing": "средний план",
    "start": "стоят в стойках", "action": "УДАР-ДЕЙСТВИЕ", "final": "УКЛОН-ФИНАЛ", "camera": "фиксированная",
    "frame_mode": "first_last", "image_tool": "nano_banana_pro", "video_tool": "veo_3",
    "assumptions": ["«ныряет» = ДОПУЩЕНИЕ"],
}


class FakeModel:
    """Шлюз вместо LiteLLM: отвечает заданным текстом и помнит запросы."""

    def __init__(self):
        self.answer, self.status, self.error, self.requests = "Two fighters.\nNo text.", 200, "", []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {KEY}"
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "brain-deepseek"}]})
        self.requests.append(json.loads(request.content))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": self.error}})
        return httpx.Response(200, headers={"x-litellm-response-cost": "0.0042"}, json={
            "choices": [{"message": {"content": self.answer}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100}})

    @property
    def last(self) -> dict:
        return self.requests[-1]

    @property
    def user(self) -> str:
        return self.last["messages"][1]["content"]


@pytest.fixture
def model(monkeypatch, tmp_path):
    key = tmp_path / "litellm_key"
    key.write_text(KEY, encoding="utf-8")
    fake = FakeModel()
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(fake))
    monkeypatch.setattr(llm, "settings", dataclasses.replace(settings, llm_key_file=key))
    return fake


@pytest.fixture
def stage_project(human, project):
    """Проект с паспортами, пресетом и правилами; шоты S0, S1 (рабочий), S2."""
    inputs = Path(project["folder_path"]) / "_inputs"
    for n in ("face.jpg", "suit.jpg", "gator.jpg", "light.png", "other.png"):
        (inputs / n).write_bytes(b"img")
    r = human.patch(f"/api/projects/{project['id']}", json={
        "format_aspect": "9:16", "style_text": "жирные контуры", "style_palette": "циан", "style_camera": "наезды",
        "style_images": ["_inputs/light.png", "_inputs/other.png"], "style_ref_roles": {"_inputs/light.png": "light"},
        "style_presets": [{"id": "neon", "name": "Неон", "environment": "ринг", "light": "неон"}],
        "rules": [{"text": "ПОЗДНЕЕ", "date": "2026-11-20"}, {"text": "РАННЕЕ", "date": "2026-11-01"}],
        "characters": [
            {"id": "boxer", "name": "Боксёр", "role": "The  Boxer", "description": "ВНЕШНОСТЬ", "features": ["ПРИЗНАК"], "styling": "СТИЛИЗАЦИЯ",
             "props": [{"name": "РЕКВИЗИТ"}], "looks": [{"id": "ring", "name": "Ринг", "clothes": "шорты"}],
             "refs": ["_inputs/suit.jpg", "_inputs/face.jpg"], "ref_roles": {"_inputs/suit.jpg": "costume", "_inputs/face.jpg": "face"}},
            {"id": "gator", "name": "Аллигатор", "refs": ["_inputs/gator.jpg"]},
            {"id": "extra", "name": "ЛИШНИЙ"}]})
    assert r.status_code == 200, r.text
    shots = make_shots(human, project["id"], [
        {"code": "S0", "description": "ДО"},
        {"code": "S1", "description": "ОПИСАНИЕ-ШОТА", "tc_start": 0, "tc_end": 6, "voiceover_text": "голос"},
        {"code": "S2", "description": "ПОСЛЕ"}]).json()["created"]
    return {**project, "sid": shots[1]["id"], "others": [shots[0]["id"], shots[2]["id"]]}


def put_plan(client, sid, base=0, **changes):
    r = client.put(f"/api/shots/{sid}/plan", json={**PLAN, **changes, "base_version": base})
    assert r.status_code == 200, r.text
    return r.json()


def generate(client, sid, stage, **kw):
    r = client.post(f"/api/shots/{sid}/prompts/generate", json={"stage": stage, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def package(client, sid, stage, **kw):
    r = client.get(f"/api/shots/{sid}/prompt-package", params={"stage": stage, **kw})
    assert r.status_code == 200, r.text
    return r.json()


def shot(client, sid):
    return client.get(f"/api/shots/{sid}").json()


# ── План ──────────────────────────────────────────────────────

def test_plan_versions_and_conflict(human, agent, stage_project):
    sid = stage_project["sid"]
    assert human.get(f"/api/shots/{sid}/plan").json()["version"] == 0
    p = put_plan(agent, sid)
    assert (p["version"], p["author"], p["video_stage"]) == (1, "test-agent", "video_fl")
    assert p["plan"]["characters"] == [{"id": "boxer", "look": "ring"}, {"id": "gator", "look": None}]
    assert put_plan(human, sid, 1)["version"] == 1  # тот же план — версии нет
    put_plan(human, sid, 1, start="иначе")
    r = agent.put(f"/api/shots/{sid}/plan", json=PLAN)
    assert r.status_code == 409 and err(r)["code"] == "plan_changed"
    r = agent.put(f"/api/shots/{sid}/plan", json={**PLAN, "base_version": 1})
    assert r.status_code == 409 and err(r)["details"]["current_version"] == 2
    assert [v["version"] for v in human.get(f"/api/shots/{sid}/plan/history").json()["items"]] == [2, 1]


def test_plan_rejects_unknown_references(human, stage_project):
    sid = stage_project["sid"]
    for bad in ({"characters": [{"id": "nobody"}]}, {"characters": [{"id": "gator", "look": "ring"}]}, {"preset": "x"},
                {"video_tool": "nano_banana_pro"}, {"frame_mode": "chain"}, {"frame_mode": "chain", "chain_from": sid}):
        r = human.put(f"/api/shots/{sid}/plan", json={**PLAN, **bad})
        assert r.status_code == 400 and err(r)["code"] == "invalid_plan", bad
    p = put_plan(human, sid, frame_mode="chain", chain_from=stage_project["others"][0], chain_with_last=True)
    assert p["video_stage"] == "video_fl"


def test_agent_does_not_touch_accepted_shot(human, agent, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    set_status(human, sid, "accepted")
    assert agent.put(f"/api/shots/{sid}/plan", json={**PLAN, "base_version": 1}).status_code == 403
    assert agent.post(f"/api/shots/{sid}/prompts/generate", json={"stage": "first"}).status_code == 403
    assert model.requests == []


def test_draft_is_not_saved_and_uses_scenario(human, model, stage_project):
    sid = stage_project["sid"]
    model.answer = "```json\n" + json.dumps({
        "characters": [{"id": "boxer", "look": "ring"}, {"id": "выдуман"}], "preset": "нет", "framing": "средний",
        "start": "стойки", "action": "удар", "final": "уклон", "camera": "фиксированная", "frame_mode": "first_last",
        "on_screen_text": None, "speech": None, "assumptions": ["«ныряет» = уклон"]}, ensure_ascii=False) + "\n```"
    r = human.post(f"/api/shots/{sid}/plan/draft").json()
    assert r["saved"] is False and r["draft"]["assumptions"] == ["«ныряет» = уклон"] and r["cost_usd"] == 0.0042
    assert r["draft"]["characters"] == [{"id": "boxer", "look": "ring"}] and r["draft"]["preset"] is None
    assert any("выдуман" in w for w in r["warnings"]) and any("Сценарий целиком" in w for w in r["warnings"])
    assert all(w in model.user for w in ("ДО", "ПОСЛЕ", "ОПИСАНИЕ-ШОТА", "голос", "ПОЗДНЕЕ"))
    assert human.get(f"/api/shots/{sid}/plan").json()["version"] == 0


def test_draft_keeps_human_choices_and_bad_answers(human, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid, frame_mode="chain", chain_from=stage_project["others"][0])
    model.answer = json.dumps({"characters": "мусор", "frame_mode": "first", "start": 5, "video_tool": "kling"})
    d = human.post(f"/api/shots/{sid}/plan/draft").json()["draft"]
    assert (d["video_tool"], d["frame_mode"], d["characters"], d["start"]) == ("veo_3", "chain", [], None)
    model.answer = "не json"
    r = human.post(f"/api/shots/{sid}/plan/draft")
    assert r.status_code == 424 and err(r)["code"] == "llm_bad_answer"
    r = human.post(f"/api/shots/{make_shots(human, stage_project['id'], [{'code': 'E'}]).json()['created'][0]['id']}/plan/draft")
    assert r.status_code == 409 and err(r)["code"] == "description_required"


def test_script_is_read_from_text_and_docx(human, model, stage_project):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", "<w:p><w:t>ИЗ-DOCX &amp; всё</w:t></w:p>")
    folder = Path(stage_project["folder_path"]) / "_inputs"
    (folder / "s.docx").write_bytes(buf.getvalue())
    (folder / "s.pdf").write_bytes(b"%PDF")
    model.answer = "{}"
    human.patch(f"/api/projects/{stage_project['id']}", json={"script_file": "_inputs/s.docx"})
    human.post(f"/api/shots/{stage_project['sid']}/plan/draft")
    assert "ИЗ-DOCX & всё" in model.user
    human.patch(f"/api/projects/{stage_project['id']}", json={"script_file": "_inputs/s.pdf"})
    r = human.post(f"/api/shots/{stage_project['sid']}/plan/draft").json()
    assert any("s.pdf" in w for w in r["warnings"])


# ── Пакет ─────────────────────────────────────────────────────

def test_package_needs_plan(agent, stage_project):
    r = agent.get(f"/api/shots/{stage_project['sid']}/prompt-package", params={"stage": "first"})
    assert r.status_code == 409 and err(r)["code"] == "plan_required"


def test_first_frame_never_sees_the_result(human, agent, stage_project):
    put_plan(human, stage_project["sid"])
    p = package(agent, stage_project["sid"], "first")
    text = p["message"]
    for hidden in ("УДАР-ДЕЙСТВИЕ", "УКЛОН-ФИНАЛ", "ДОПУЩЕНИЕ", "ОПИСАНИЕ-ШОТА", "голос", "ЛИШНИЙ", "фиксированная"):
        assert hidden not in text, hidden
    assert "стоят в стойках" in text and "шорты" in text and "жирные контуры" in text and '"light": "неон"' in text
    assert text.index("РАННЕЕ") < text.index("ПОЗДНЕЕ") and "later date wins" in text
    assert p["templates"] == {"instruction": 3, "first": 2} and "Never name real people" in p["instruction"]
    assert [(a["number"], a["path"]) for a in p["attachments"]] == [
        (1, "_inputs/face.jpg"), (2, "_inputs/suit.jpg"), (3, "_inputs/gator.jpg"), (4, "_inputs/light.png")]
    assert "image 1: Боксёр — лицо" in text and any("роли" in w for w in p["warnings"])


def test_last_and_video_packages(human, agent, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    r = agent.get(f"/api/shots/{sid}/prompt-package", params={"stage": "last"})
    assert r.status_code == 409 and err(r)["code"] == "missing_first_frame"
    first = upload(human, sid, "first_frame", JPG).json()
    p = package(agent, sid, "last")
    assert (p["attachments"][0]["number"], p["attachments"][0]["file_id"]) == (1, first["id"])
    assert "УКЛОН-ФИНАЛ" in p["message"] and "Use image 1 as the base" in p["skeleton"]
    p = package(agent, sid, "video_fl")
    assert [(a["number"], a["role"]) for a in p["attachments"]] == [(None, "start")]
    assert "Последнего кадра ещё нет." in p["warnings"] and "do not write" in p["message"]
    last = upload(human, sid, "last_frame", JPG).json()
    assert [a["file_id"] for a in package(agent, sid, "video_fl")["attachments"]] == [first["id"], last["id"]]
    assert [a["role"] for a in package(agent, sid, "video_f")["attachments"]] == ["start"]
    loop = package(agent, sid, "loop")["attachments"]
    assert [(a["role"], a["file_id"]) for a in loop] == [("start", first["id"]), ("end", first["id"])]


def test_video_never_sees_appearance_light_or_style(human, agent, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    for stage in ("video_fl", "video_f", "loop"):
        p = package(agent, sid, stage)
        for hidden in ("ВНЕШНОСТЬ", "ПРИЗНАК", "СТИЛИЗАЦИЯ", "РЕКВИЗИТ", "шорты", "жирные контуры", "циан", "наезды", "неон", "ринг\""):
            assert hidden not in json.dumps(p["context"], ensure_ascii=False) and hidden not in p["message"], (stage, hidden)
        assert p["context"]["characters"] == [{"role": "the boxer"}, {"role": "Аллигатор"}]
        assert "Do not describe appearance" in p["message"] and p["templates"][stage] == (2 if stage == "loop" else 3)


def test_role_replaces_the_name_and_is_preserved(human, agent, stage_project):
    sid, pid = stage_project["sid"], stage_project["id"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    p = package(agent, sid, "video_f")
    assert "the boxer" in p["message"] and "Боксёр" not in p["message"]
    assert any("«Аллигатор» не указана роль" in w for w in p["warnings"]) and not any("«Боксёр»" in w and "роль" in w for w in p["warnings"])
    r = human.patch(f"/api/projects/{pid}", json={"characters": [{"id": "boxer", "name": "Боксёр", "refs": []}, {"id": "gator", "name": "Аллигатор", "role": "Alligator"}]})
    assert [c["role"] for c in r.json()["characters"]] == ["the boxer", "the alligator"]  # старый клиент роль не стёр
    r = human.patch(f"/api/projects/{pid}", json={"characters": [{"id": "x", "name": "X", "role": "старик"}]})
    assert r.status_code == 400 and err(r)["code"] == "invalid_role"


def test_image_prompts_do_not_mention_the_camera(human, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    model.answer = "Medium shot, camera at chest level.\nNo text."
    assert any("слово о камере" in w for w in generate(human, sid, "first")["warnings"])
    model.answer = "Use image 1 as the base. Show it. Medium shot, chest-level angle.\nNo text."
    assert not any("слово о камере" in w for w in generate(human, sid, "last")["warnings"])
    assert "do not invent poses" in model.user and "one short phrase per character" in model.user


def test_assumptions_omitted_format(human, model, stage_project):
    model.answer = json.dumps({"assumptions": ["Опущено - обмен ударами", "«ныряет» = уклон", "пропущена: подножка"]}, ensure_ascii=False)
    r = human.post(f"/api/shots/{stage_project['sid']}/plan/draft").json()
    assert r["draft"]["assumptions"] == ["опущено: обмен ударами", "«ныряет» = уклон", "опущено: подножка"]
    system = model.last["messages"][0]["content"]
    assert "starts with «опущено: »" in system and "no crouching" in system


def test_last_gets_only_features_and_outfit(human, agent, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    p = package(agent, sid, "last")
    assert p["context"]["characters"][0] == {"name": "Боксёр", "constant_features": ["ПРИЗНАК"], "outfit": {"clothes": "шорты"}}
    for hidden in ("ВНЕШНОСТЬ", "СТИЛИЗАЦИЯ", "РЕКВИЗИТ"):
        assert hidden not in p["message"], hidden
    assert "one short phrase per character" in p["message"] and "неон" in p["message"]
    assert "ВНЕШНОСТЬ" in package(agent, sid, "first")["message"]  # первому кадру паспорт нужен целиком


def test_start_is_not_checked_against_the_frame(human, agent, model, monkeypatch, stage_project):
    sid, note = stage_project["sid"], "Старт не сверен с кадром — проверь руками."
    model.answer = json.dumps({"action": "удар"})
    assert note not in human.post(f"/api/shots/{sid}/plan/draft").json()["warnings"]
    assert note not in put_plan(human, sid)["warnings"]
    upload(human, sid, "first_frame", JPG)
    assert note in human.post(f"/api/shots/{sid}/plan/draft").json()["warnings"]
    assert note in human.get(f"/api/shots/{sid}/plan").json()["warnings"]
    assert note in package(agent, sid, "video_f")["warnings"] and note not in package(agent, sid, "first")["warnings"]
    monkeypatch.setattr(prompt_builder, "frame_image", lambda *a: ["data:image/jpeg;base64,AAAA"])
    monkeypatch.setattr(llm, "settings", dataclasses.replace(llm.settings, llm_vision=True))
    assert note not in human.post(f"/api/shots/{sid}/plan/draft").json()["warnings"]
    assert model.last["messages"][1]["content"][1]["type"] == "image_url"  # тогда кадр видит сама модель


def test_camera_is_fixed_unless_the_row_moves_it(human, model, stage_project):
    sid = stage_project["sid"]

    def camera(answer, **fields):
        if fields:
            human.patch(f"/api/shots/{sid}", json=fields)
        model.answer = json.dumps({"camera": answer}, ensure_ascii=False)
        r = human.post(f"/api/shots/{sid}/plan/draft").json()
        return r["draft"]["camera"], any("движение камеры" in w for w in r["warnings"])

    assert camera("медленный наезд вперёд") == ("фиксированная", True)
    assert camera("Фиксированная камера") == ("фиксированная", False)
    assert camera(None) == ("фиксированная", False)
    assert camera("наезд вперёд", description="Камера наезжает на боксёра") == ("наезд вперёд", False)
    assert camera("dolly left", description="slow dolly left along the ring") == ("dolly left", False)
    assert camera("наезд", description="Компания за столом, панель на стене") == ("фиксированная", True)


def test_plan_instruction_asks_for_one_event(human, model, stage_project):
    model.answer = "{}"
    human.post(f"/api/shots/{stage_project['sid']}/plan/draft")
    system = model.last["messages"][0]["content"]
    assert "exactly ONE main event" in system and "name the hand" in system and "опущено" in system and "наезды" not in model.user


def test_attachments_override_and_limit(human, agent, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    url = f"/api/shots/{sid}/attachments"
    r = agent.put(url, json={"stage": "first", "items": [{"path": "_inputs/other.png", "role": "фон"}]})
    assert r.status_code == 200 and r.json()["source"] == "manual"
    assert [(a["number"], a["path"], a["role"]) for a in r.json()["items"]] == [(1, "_inputs/other.png", "фон")]
    assert "image 1: фон" in package(agent, sid, "first")["message"]
    assert agent.put(url, json={"stage": "first", "items": [{"path": "../x.png", "role": "x"}]}).status_code == 400
    assert agent.put(url, json={"stage": "first", "items": [{"file_id": 999999, "role": "x"}]}).status_code == 404
    assert agent.put(url, json={"stage": "first", "items": None}).json()["source"] == "auto"
    tool = next(t for t in human.get("/api/tools").json()["items"] if t["code"] == "nano_banana_pro")
    human.patch(f"/api/tools/{tool['id']}", json={"max_refs": 2})
    try:
        assert len(package(agent, sid, "first")["attachments"]) == 2
    finally:
        human.patch(f"/api/tools/{tool['id']}", json={"max_refs": None})


# ── Предупреждения об инструменте ─────────────────────────────

def test_tool_warnings(human, stage_project):
    sid = stage_project["sid"]
    veo = next(t for t in human.get("/api/tools").json()["items"] if t["code"] == "veo_3")
    w = put_plan(human, sid)["warnings"]
    assert any("не проверено — последний кадр" in x for x in w)
    human.patch(f"/api/tools/{veo['id']}", json={"last_frame": False, "first_frame": True, "duration_mode": "fixed", "duration_fixed": 8})
    try:
        w = human.get(f"/api/shots/{sid}/plan").json()["warnings"]
        assert any("Veo 3 не поддерживает: последний кадр" in x for x in w) and any("лишнее режем" in x for x in w)
        w = put_plan(human, sid, 1, frame_mode="first")["warnings"]
        assert not any("последний кадр" in x for x in w)
    finally:
        human.patch(f"/api/tools/{veo['id']}", json={"last_frame": None, "first_frame": None, "duration_mode": None, "duration_fixed": None})


def test_avatar_has_no_video_prompt(human, stage_project):
    sid = stage_project["sid"]
    w = put_plan(human, sid, video_tool="heygen")["warnings"]
    assert any("аватар" in x for x in w) and any("отрезок озвучки" in x for x in w)
    r = human.get(f"/api/shots/{sid}/prompt-package", params={"stage": "video_f"})
    assert r.status_code == 409 and err(r)["code"] == "avatar_no_video_prompt"


def test_registry_is_human_only(human, agent):
    tool = agent.get("/api/tools").json()["items"][0]
    assert agent.patch(f"/api/tools/{tool['id']}", json={"audio": True}).status_code == 403
    r = human.post("/api/tools", json={"code": "test_tool", "name": "Тест", "kind": "video"})
    assert r.status_code == 201 and r.json()["last_frame"] is None
    assert human.post("/api/tools", json={"code": "TEST_TOOL", "name": "x", "kind": "video"}).status_code == 409
    assert human.patch(f"/api/tools/{r.json()['id']}", json={"last_frame": True}).json()["last_frame"] is True
    assert human.delete(f"/api/tools/{r.json()['id']}").status_code == 200


# ── Генерация ─────────────────────────────────────────────────

def test_generate_saves_version_and_cost(human, agent, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    model.answer = "```\nPrompt: Medium shot of two fighters.\nNo text.\n```"
    v = generate(agent, sid, "first")
    assert (v["text"], v["author"], v["author_kind"], v["created_by"]) == ("Medium shot of two fighters.\nNo text.", "доска-LLM", "llm", "test-agent")
    assert v["templates"] == {"instruction": 3, "first": 2} and v["cost_usd"] == 0.0042 and v["in_shot_field"] is True
    assert v["stale"] == {"stale": False, "changed": []} and len(v["attachments"]) == 4
    s = shot(agent, sid)
    assert s["prompt_first"] == v["text"] and s["status"] == "draft"  # статус сборщик не меняет
    assert model.last["model"] == "brain-deepseek" and model.last["disable_fallbacks"] is True
    assert isinstance(model.last["messages"][1]["content"], str)  # картинки не передаются: vision выключен
    st = agent.get("/api/llm/status").json()
    assert st["configured"] and st["reachable"] and st["models"] == ["brain-deepseek"] and st["spent_usd"] >= 0.0042


def test_both_video_prompts_and_mode_switch(human, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    model.answer = "FL.\nNo text."
    assert generate(human, sid, "video_fl")["in_shot_field"] is True
    model.answer = "F.\nNo text."
    assert generate(human, sid, "video_f")["in_shot_field"] is False
    assert shot(human, sid)["prompt_video"] == "FL. End the shot in the composition of the last frame.\nNo text."
    put_plan(human, sid, 1, frame_mode="first")
    assert shot(human, sid)["prompt_video"] == "F.\nNo text."


def test_legacy_video_prompt_goes_to_history(human, agent, model, stage_project):
    sid = stage_project["sid"]
    agent.patch(f"/api/shots/{sid}", json={"prompt_video": "старый"})
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    model.answer = "new.\nNo text."
    generate(human, sid, "video_fl")
    items = human.get(f"/api/shots/{sid}/prompts").json()["items"]
    assert [(v["stage"], v["text"], v["current"]) for v in items] == [
        ("video_fl", "new. End the shot in the composition of the last frame.\nNo text.", True), ("video", "старый", False)]
    assert shot(human, sid)["prompt_video"] == "new. End the shot in the composition of the last frame.\nNo text."


def test_vision_setting_passes_first_frame(human, model, monkeypatch, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    monkeypatch.setattr(prompt_builder, "frame_image", lambda *a: ["data:image/jpeg;base64,AAAA"])
    generate(human, sid, "last")
    assert isinstance(model.last["messages"][1]["content"], str)
    monkeypatch.setattr(llm, "settings", dataclasses.replace(llm.settings, llm_vision=True))
    generate(human, sid, "last")
    assert model.last["messages"][1]["content"][1]["image_url"]["url"].startswith("data:image/jpeg")


def test_rework_and_simplify(human, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    first = upload(human, sid, "first_frame", JPG).json()
    r = human.post(f"/api/shots/{sid}/prompts/generate", json={"stage": "rework"})
    assert r.status_code == 409 and err(r)["code"] == "comment_required"
    human.patch(f"/api/shots/{sid}", json={"rework_comment": "УБРАТЬ-ПАЛЕЦ"})
    v = generate(human, sid, "rework")
    assert "УБРАТЬ-ПАЛЕЦ" in model.user and v["attachments"][0]["file_id"] == first["id"] and v["field"] is None
    r = human.post(f"/api/shots/{sid}/prompts/generate", json={"stage": "simplify", "base": "last"})
    assert r.status_code == 409 and err(r)["code"] == "no_prompt"
    model.answer = "Long prompt.\nNo text."
    generate(human, sid, "first")
    model.answer = "Short.\nNo text."
    v = generate(human, sid, "simplify", base="first")
    assert "Long prompt." in model.user and (v["stage"], v["origin"], v["current"]) == ("first", "simplify", True)
    assert shot(human, sid)["prompt_first"] == "Short.\nNo text." and v["stale"]["stale"] is False


# ── Запись агента ─────────────────────────────────────────────

def test_agent_saves_by_package(human, agent, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    url = f"/api/shots/{sid}/prompts"
    r = agent.post(url, json={"stage": "first", "text": "x"})
    assert r.status_code == 409 and err(r)["code"] == "input_hash_required"
    p = package(agent, sid, "first")
    r = agent.post(url, json={"stage": "first", "text": "Agent prompt.\nNo text.", "input_hash": p["input_hash"]})
    assert r.status_code == 201, r.text
    assert (r.json()["author"], r.json()["origin"], r.json()["current"]) == ("test-agent", "agent", True)
    assert shot(agent, sid)["prompt_first"] == "Agent prompt.\nNo text."
    put_plan(human, sid, 1, start="по-другому")
    r = agent.post(url, json={"stage": "first", "text": "y", "input_hash": p["input_hash"]})
    assert r.status_code == 409 and err(r)["code"] == "package_outdated"
    p = package(agent, sid, "simplify", base="first")
    r = agent.post(url, json={"stage": "first", "text": "Short.\nNo text.", "input_hash": p["input_hash"], "simplify": True})
    assert r.status_code == 201 and r.json()["origin"] == "simplify"
    assert model.requests == []  # агент пишет сам, модель доски не вызывается


# ── Ручная правка владельца ─────────────────────────────────────

def test_manual_edit_is_not_replaced(human, agent, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    human.patch(f"/api/shots/{sid}", json={"prompt_first": "РУКАМИ"})

    v = generate(human, sid, "first")  # 1. генерация доски
    assert (v["current"], v["proposed"], v["in_shot_field"]) == (False, True, False)
    r = agent.patch(f"/api/shots/{sid}", json={"prompt_first": "агент", "scene": "сцена"})  # 2. старый API
    assert r.status_code == 200 and r.json()["scene"] == "сцена" and "предложенная" in r.json()["warnings"][0]
    r = make_shots(agent, stage_project["id"], [{"code": "S1", "prompt_first": "пачкой"}], on_conflict="update")  # 3. пачка
    assert r.status_code == 201 and r.json()["warnings"]
    p = package(agent, sid, "first")  # 4. новый API
    r = agent.post(f"/api/shots/{sid}/prompts", json={"stage": "first", "text": "по пакету", "input_hash": p["input_hash"]})
    assert r.json()["current"] is False
    r = agent.patch(f"/api/shots/{sid}", json={"prompt_first": None})  # 5. очистка агентом
    assert r.status_code == 200
    assert shot(human, sid)["prompt_first"] == "РУКАМИ"

    h = human.get(f"/api/shots/{sid}/prompts").json()
    assert h["proposed"] == 2  # последнее предложение каждого автора: доска и агент
    assert agent.post(f"/api/prompts/{v['id']}/make-current").status_code == 403
    r = human.post(f"/api/prompts/{v['id']}/make-current")
    assert r.status_code == 200 and shot(human, sid)["prompt_first"] == v["text"]
    generate(human, sid, "first")  # теперь текущий — не ручной, генерация снова становится текущей
    texts = [x["text"] for x in human.get(f"/api/shots/{sid}/prompts").json()["items"] if x["stage"] == "first"]
    assert "РУКАМИ" in texts


def test_manual_video_edit_protected_across_modes(human, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    human.patch(f"/api/shots/{sid}", json={"prompt_video": "РУКАМИ"})
    put_plan(human, sid, 1, frame_mode="first")
    v = generate(human, sid, "video_f")
    assert v["proposed"] is True and shot(human, sid)["prompt_video"] == "РУКАМИ"


def test_human_may_replace_own_edit(human, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    r = human.post(f"/api/shots/{sid}/prompts", json={"stage": "first", "text": "v1"})
    assert r.status_code == 201 and r.json()["origin"] == "manual"
    human.patch(f"/api/shots/{sid}", json={"prompt_first": "v2"})
    assert shot(human, sid)["prompt_first"] == "v2"


def test_other_agent_prompt_is_not_protected(agent, other_agent, stage_project):
    sid = stage_project["sid"]
    agent.patch(f"/api/shots/{sid}", json={"prompt_first": "a"})
    r = other_agent.patch(f"/api/shots/{sid}", json={"prompt_first": "b"})
    assert r.json()["prompt_first"] == "b" and "warnings" not in r.json()


# ── Устаревание промта ────────────────────────────────────────

def test_stale_names_what_changed(human, model, stage_project):
    sid, pid = stage_project["sid"], stage_project["id"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    generate(human, sid, "first")
    generate(human, sid, "last")

    def changed(stage):
        items = human.get(f"/api/shots/{sid}/prompts").json()["items"]
        return next(v for v in items if v["stage"] == stage and v["current"])["stale"]["changed"]

    put_plan(human, sid, 1, final="другой финал")
    assert changed("first") == [] and changed("last") == ["план"]  # финал первого кадра не касается
    put_plan(human, sid, 2)
    upload(human, sid, "first_frame", JPG)
    assert changed("first") == [] and changed("last") == ["первый кадр"]
    human.patch(f"/api/projects/{pid}", json={"rules": [{"text": "новое", "date": "2026-11-24"}], "style_palette": "маджента"})
    chars = human.get(f"/api/projects/{pid}").json()["characters"]
    chars[0]["looks"][0]["clothes"] = "халат"
    human.patch(f"/api/projects/{pid}", json={"characters": chars})
    assert changed("first") == ["паспорт «Боксёр»", "правила клиента", "паспорт видео"]
    assert "паспорт «Боксёр»" in changed("last")


def test_video_prompt_does_not_go_stale_from_passports(human, model, stage_project):
    sid, pid = stage_project["sid"], stage_project["id"]
    put_plan(human, sid)
    upload(human, sid, "first_frame", JPG)
    generate(human, sid, "video_fl")
    chars = human.get(f"/api/projects/{pid}").json()["characters"]
    chars[0]["looks"][0]["clothes"] = "халат"
    human.patch(f"/api/projects/{pid}", json={"characters": chars, "style_palette": "маджента"})
    current = lambda: human.get(f"/api/shots/{sid}/prompts").json()["items"][0]["stale"]["changed"]  # noqa: E731
    assert current() == []  # видеопромт внешность не использует
    chars[0]["name"] = "Чемпион"
    human.patch(f"/api/projects/{pid}", json={"characters": chars})
    assert current() == []  # имя в видео не идёт — идёт роль
    chars[0]["role"] = "the champion"
    human.patch(f"/api/projects/{pid}", json={"characters": chars})
    assert current() == ["паспорт «Чемпион»"]


# ── Шлюз и ключ ───────────────────────────────────────────────

def test_no_key_means_agents_write_themselves(human, agent, stage_project, monkeypatch):
    monkeypatch.setattr(llm, "settings", dataclasses.replace(settings, llm_key_file=None))
    put_plan(human, stage_project["sid"])
    r = agent.post(f"/api/shots/{stage_project['sid']}/prompts/generate", json={"stage": "first"})
    assert r.status_code == 409 and err(r)["code"] == "llm_not_configured"
    assert agent.get("/api/llm/status").json()["configured"] is False


@pytest.mark.parametrize("status,message,code,http", [
    (400, "Budget has been exceeded! Current cost: 5", "llm_budget_exceeded", 429),
    (429, "rate limit", "llm_rate_limited", 429),
    (503, f"boom {KEY} " + "a" * 40, "llm_failed", 424),
])
def test_gateway_errors_do_not_leak_the_key(human, model, stage_project, caplog, status, message, code, http):
    sid = stage_project["sid"]
    put_plan(human, sid)
    model.status, model.error = status, message
    with caplog.at_level(logging.DEBUG):
        r = human.post(f"/api/shots/{sid}/prompts/generate", json={"stage": "first"})
    assert r.status_code == http and err(r)["code"] == code
    assert KEY not in r.text and KEY not in caplog.text and "a" * 40 not in r.text
    assert shot(human, sid)["prompt_first"] is None
    conn = db.connect()
    row = conn.execute("SELECT * FROM llm_calls ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    assert row["status"] == f"ошибка {status}" and KEY not in json.dumps(dict(row))


def test_cut_answer_is_not_saved(human, model, monkeypatch, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    monkeypatch.setattr(llm, "_transport", httpx.MockTransport(lambda req: httpx.Response(200, json={
        "choices": [{"message": {"content": "обрыв"}, "finish_reason": "length"}], "usage": {}})))
    r = human.post(f"/api/shots/{sid}/prompts/generate", json={"stage": "first"})
    assert r.status_code == 424 and err(r)["code"] == "llm_bad_answer" and shot(human, sid)["prompt_first"] is None


def test_thinking_is_a_setting(human, model, monkeypatch, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    generate(human, sid, "first")
    assert "thinking" not in model.last and model.last["max_tokens"] == 10000
    monkeypatch.setattr(llm, "settings", dataclasses.replace(llm.settings, llm_thinking=False))
    generate(human, sid, "first")
    assert model.last["thinking"] == {"type": "disabled"}


# ── Каркасы ───────────────────────────────────────────────────

def test_templates_are_versioned_and_human_only(human, agent, model, stage_project):
    assert agent.put("/api/templates/first", json={"body": "x"}).status_code == 403
    was = agent.get("/api/templates/first").json()
    r = human.put("/api/templates/first", json={"body": "НОВЫЙ КАРКАС", "note": "проба"})
    assert r.json()["version"] == was["version"] + 1
    put_plan(human, stage_project["sid"])
    v = generate(human, stage_project["sid"], "first")
    assert v["templates"]["first"] == was["version"] + 1 and "НОВЫЙ КАРКАС" in model.user
    human.put("/api/templates/first", json={"body": was["body"]})
    assert len(human.get("/api/templates/first").json()["history"]) == was["version"] + 2
    assert human.put("/api/templates/nope", json={"body": "x"}).status_code == 404
    current = agent.get("/api/templates/instruction").json()
    assert current["version"] == 3 and "Never name real people" in current["body"] and "Never add racial" in current["body"]


def test_no_line_is_moved_to_its_own_line():
    tidy = prompt_builder.tidy
    assert tidy("Two fighters. Light haze. No text, no music.") == "Two fighters. Light haze.\nNo text, no music."
    assert tidy("Two fighters.\nNo text, no music.") == "Two fighters.\nNo text, no music."
    assert tidy("Two fighters.  \nNo text. No music.") == "Two fighters.\nNo text. No music."
    assert tidy("No one moves. The camera pushes in.") == "No one moves. The camera pushes in."


def test_settle_restores_fixed_phrases_and_drops_camera_from_the_no_line():
    settle = prompt_builder.settle
    assert settle("Two fighters.\nNo camera movement, no on-screen text, no speech.", "first") == "Two fighters.\nNo on-screen text, no speech."
    assert settle("Medium shot.\nNo text.", "first") == "Medium shot.\nNo text."
    assert settle("Show it.\nNo text.", "last").startswith("Use image 1 as the base. Show it.\n")
    assert settle("Use image 1 as the base, keep it.\nNo text.", "last").count("Use image 1") == 1
    assert settle("The boxer punches.\nNo text.", "video_fl") == "The boxer punches. End the shot in the composition of the last frame.\nNo text."
    assert settle("Punch. End the shot in the composition of the last frame.\nNo text.", "video_fl").count("composition") == 1
    assert settle("Sway.\nNo text.", "loop").startswith("Seamless loop")
    assert settle("From the starting frame.\nNo text.", "video_f") == "From the starting frame.\nNo text."
    assert settle("Camera locked-off.\nNo camera shake.", "video_f").endswith("No camera shake.")  # видео камеру описывает


def test_generated_prompt_is_settled(human, model, stage_project):
    sid = stage_project["sid"]
    put_plan(human, sid)
    model.answer = "Two fighters stand.\nNo camera movement, no text."
    v = generate(human, sid, "first")
    assert v["text"] == "Two fighters stand.\nNo text." and not any("камере" in w for w in v["warnings"])


def test_labels_that_the_passport_lacks_are_noticed():
    labels = prompt_builder.ethnic_labels
    assert labels("A young Black man in the ring.", "тёмная кожа, dark skin") == ["Black man"]
    assert labels("African-American athlete, a Caucasian woman", "") == ["African-American athlete", "Caucasian"]
    assert labels("small black braids, black shoes, white boxer shorts, brown skin, dark skin", "") == []
    assert labels("A Black man", "black man in a hat") == []  # слово есть в паспорте — не замечание
    note = prompt_builder.check("A Black man.\nNo text.", "first", [], "тёмная кожа")
    assert any("«Black man»" in n for n in note)


def test_label_warning_comes_with_the_generated_prompt(human, model, stage_project):
    put_plan(human, stage_project["sid"])
    model.answer = "A Black man in the ring.\nNo text."
    v = generate(human, stage_project["sid"], "first")
    assert any("«Black man»" in w for w in v["warnings"])
    assert "literally" in model.last["messages"][0]["content"] and "dark skin" in model.last["messages"][0]["content"]


def test_plan_is_steady_and_names_every_figurative_verb(human, model, stage_project):
    model.answer = "{}"
    human.post(f"/api/shots/{stage_project['sid']}/plan/draft")
    assert model.last["temperature"] == 0.0 and "EVERY figurative verb" in model.last["messages"][0]["content"]
    put_plan(human, stage_project["sid"])
    generate(human, stage_project["sid"], "first")
    assert model.last["temperature"] == 0.3


def test_prompt_written_past_the_builder_is_marked(human, agent, other_agent, model, stage_project):
    sid, pid = stage_project["sid"], stage_project["id"]
    put_plan(human, sid)

    def flags(stage="first"):
        items = human.get(f"/api/shots/{sid}/prompts").json()["items"]
        return [(v["author"], v["bypass"], v["current"]) for v in items if v["stage"] == stage]

    agent.patch(f"/api/shots/{sid}", json={"prompt_first": "прямо в поле"})
    assert flags()[0] == ("test-agent", True, True)
    make_shots(other_agent, pid, [{"code": "S1", "prompt_first": "пачкой"}], on_conflict="update")
    assert flags()[0] == ("other-agent", True, True)
    generate(agent, sid, "first")  # доска
    assert flags()[0][:2] == ("доска-LLM", False)
    p = package(agent, sid, "first")
    agent.post(f"/api/shots/{sid}/prompts", json={"stage": "first", "text": "по пакету", "input_hash": p["input_hash"]})
    assert flags()[0][:2] == ("test-agent", False)
    human.patch(f"/api/shots/{sid}", json={"prompt_first": "РУКАМИ"})  # правка владельца — не «мимо сборщика»
    assert flags()[0][:2] == ("Владелец", False)
    agent.patch(f"/api/shots/{sid}", json={"prompt_first": "поверх правки"})  # предложение — с пометкой, текущим не стало
    assert flags()[0] == ("test-agent", True, False)
    created = make_shots(agent, pid, [{"code": "N1", "prompt_first": "при создании"}]).json()["created"][0]["id"]
    v = human.get(f"/api/shots/{created}/prompts").json()["items"][0]
    assert v["bypass"] is True and v["origin_label"] == "мимо сборщика"


def test_legacy_and_import_prompts_are_not_marked(human, agent, project):
    sid = make_shots(human, project["id"], [{"code": "A1", "prompt_first": "из импорта человека"}]).json()["created"][0]["id"]
    assert agent.get(f"/api/shots/{sid}/prompts").json()["items"][0]["bypass"] is False
    conn = db.connect()
    conn.execute("UPDATE prompt_versions SET origin = 'legacy', author_kind = 'agent' WHERE shot_id = ?", (sid,))
    conn.close()
    assert agent.get(f"/api/shots/{sid}/prompts").json()["items"][0]["bypass"] is False  # прежние промты не помечаем


def test_text_checks():
    items = [{"number": 1}]
    assert prompt_builder.check("Use image 1 as the base. Show it.\nNo text.", "last", items) == []
    notes = " ".join(prompt_builder.check("Покажи image 3", "last", items))
    assert "кириллица" in notes and "image 3" in notes and "«No …»" in notes and "Use image 1" in notes
    assert prompt_builder.check('Sign reads "ПРИВЕТ".\nNo logo.', "first", []) == []


# ── Миграция 5 ────────────────────────────────────────────────

def test_migration_5_from_4(tmp_path):
    conn = sqlite3.connect(tmp_path / "v4.db", isolation_level=None)
    old = db.SCHEMA.replace("    proposed     INTEGER NOT NULL DEFAULT 0,\n", "")
    conn.executescript(old[:old.index("-- Учёт вызовов модели")] + old[old.index("-- Вложения этапа"):])
    conn.execute("PRAGMA user_version = 4")
    db.apply_schema(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert "proposed" in {r[1] for r in conn.execute("PRAGMA table_info(prompt_versions)")}
    assert conn.execute("SELECT COUNT(*) FROM llm_calls").fetchone()[0] == 0
    assert {r[0] for r in conn.execute("SELECT key FROM prompt_templates")} >= {"plan", "simplify"}

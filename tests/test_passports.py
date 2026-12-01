from pathlib import Path

import pytest
from conftest import err


@pytest.fixture
def pics(project):
    inputs = Path(project["folder_path"]) / "_inputs"
    for name in ("face.jpg", "suit.jpg", "light.png"):
        (inputs / name).write_bytes(b"img")
    return ["_inputs/face.jpg", "_inputs/suit.jpg", "_inputs/light.png"]


def _patch(client, project, **fields):
    r = client.patch(f"/api/projects/{project['id']}", json=fields)
    assert r.status_code == 200, r.text
    return r.json()


FULL = {
    "name": "Билл", "description": "высокий, седой", "features": ["красный платок", "шрам"], "styling": "толстый контур",
    "looks": [{"name": "Ринг", "clothes": "шорты", "colors": "красный", "accessories": "перчатки"}],
    "props": [{"name": "Перчатки", "look": "красные, потёртые"}],
}


def test_full_passport(human, project, pics):
    p = _patch(human, project, characters=[{**FULL, "refs": pics[:2], "ref_roles": {pics[0]: "лицо", pics[1]: "costume"}}])
    c = p["characters"][0]
    assert c["id"] == "bill" and c["looks"][0]["id"] == "ring" and c["draft"] is False
    assert c["features"] == ["красный платок", "шрам"] and c["props"] == FULL["props"]
    assert c["ref_roles"] == {pics[0]: "face", pics[1]: "costume"}


def test_old_client_does_not_lose_passport(human, project, pics):
    _patch(human, project, characters=[{**FULL, "refs": pics[:2], "ref_roles": {pics[0]: "face"}, "draft": True}])
    p = _patch(human, project, characters=[{"name": "Билл", "description": "новое", "refs": [pics[0]]}])
    c = p["characters"][0]
    assert (c["id"], c["description"], c["refs"]) == ("bill", "новое", [pics[0]])
    assert c["features"] == FULL["features"] and c["looks"][0]["clothes"] == "шорты" and c["draft"] is True
    assert c["ref_roles"] == {pics[0]: "face"}


def test_id_is_stable_on_rename_and_unique(human, project):
    c = _patch(human, project, characters=[{"name": "Билл"}])["characters"][0]
    c["name"] = "Уильям"
    chars = _patch(human, project, characters=[c, {"name": "Билл"}])["characters"]
    assert [(x["id"], x["name"]) for x in chars] == [("bill", "Уильям"), ("bill_2", "Билл")]
    r = human.patch(f"/api/projects/{project['id']}", json={"characters": [{"id": "x", "name": "A"}, {"id": "X", "name": "B"}]})
    assert r.status_code == 400 and err(r)["code"] == "duplicate_id"
    r = human.patch(f"/api/projects/{project['id']}", json={"characters": [{"id": "билл", "name": "A"}]})
    assert r.status_code == 400 and err(r)["code"] == "invalid_id"


def test_look_id_survives_rename(human, project):
    c = _patch(human, project, characters=[FULL])["characters"][0]
    c["looks"][0]["name"] = "Ночной ринг"
    c["looks"].append({"name": "Ринг"})
    looks = _patch(human, project, characters=[c])["characters"][0]["looks"]
    assert [(x["id"], x["name"]) for x in looks] == [("ring", "Ночной ринг"), ("ring_2", "Ринг")]


def test_bad_role_and_too_many_features(human, project, pics):
    r = human.patch(f"/api/projects/{project['id']}", json={
        "characters": [{"name": "Билл", "refs": [pics[0]], "ref_roles": {pics[0]: "нос"}}]})
    assert r.status_code == 400 and err(r)["code"] == "invalid_ref_role"
    r = human.patch(f"/api/projects/{project['id']}", json={"characters": [{"name": "Билл", "features": list("абвгд")}]})
    assert r.status_code == 400 and err(r)["code"] == "too_many_features"


def test_video_passport_presets_and_roles(human, project, pics):
    p = _patch(human, project, style_text="жирные контуры", style_palette="циан и маджента", style_framing="герой по центру",
               style_camera="медленный наезд", style_images=pics,
               style_ref_roles={pics[2]: "свет", pics[0]: "", "_inputs/нет.png": "palette"},
               style_presets=[{"name": "Ночной ринг", "environment": "ринг", "light": "неон", "atmosphere": "дым"}])
    assert p["style_ref_roles"] == {pics[2]: "light"}
    assert p["style_presets"] == [{"id": "nochnoy_ring", "name": "Ночной ринг", "environment": "ринг", "light": "неон",
                                   "atmosphere": "дым"}]
    p = _patch(human, project, style_images=pics[:2])  # картинку убрали — роль ушла вместе с ней
    assert p["style_ref_roles"] == {} and p["style_palette"] == "циан и маджента"


def test_agent_reads_but_does_not_edit_passports(human, agent, project):
    _patch(human, project, characters=[FULL])
    assert agent.get(f"/api/projects/{project['id']}").json()["characters"][0]["looks"][0]["id"] == "ring"
    assert agent.patch(f"/api/projects/{project['id']}", json={"style_palette": "x"}).status_code == 403


def test_duplicate_as_template_carries_passports(human, project, pics):
    _patch(human, project, characters=[{**FULL, "refs": pics[:2], "ref_roles": {pics[0]: "face", pics[1]: "costume"}}],
           style_images=[pics[2]], style_ref_roles={pics[2]: "light"}, style_presets=[{"name": "День"}])
    (Path(project["folder_path"]) / pics[1]).unlink()
    r = human.post(f"/api/projects/{project['id']}/duplicate", json={"name": "Серия 2", "folder": project["folder"] + "-2"})
    assert r.status_code == 201, r.text
    c = r.json()["characters"][0]
    assert (c["id"], c["refs"], c["ref_roles"]) == ("bill", [pics[0]], {pics[0]: "face"})
    assert r.json()["style_presets"][0]["id"] == "den" and r.json()["style_ref_roles"] == {pics[2]: "light"}


def test_meta_lists_roles(agent):
    meta = agent.get("/api/meta").json()
    assert {r["code"] for r in meta["character_ref_roles"]} == {"face", "silhouette", "costume", "prop"}
    assert {r["code"] for r in meta["style_ref_roles"]} == {"palette", "light", "texture", "environment"}


def test_tools_registry_readable_by_agent(agent):
    items = agent.get("/api/tools").json()["items"]
    assert [t["name"] for t in items] == ["nano_banana_2_1", "nano_banana_pro", "Veo 3", "Seedance", "Kling", "HeyGen"]
    assert items[2]["last_frame"] is None and "last_frame" in items[2]["unverified"]

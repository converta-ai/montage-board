from datetime import date
from pathlib import Path

from conftest import err

from app.config import settings
from app.projects import PROJECT_SUBDIRS


def test_create_project_with_header(human):
    r = human.post("/api/projects", json={
        "name": "Space Pancakes — тест", "folder": "Pancakes-T1",
        "client": "Paul F", "client_link": "https://www.upwork.com/",
        "deadline_preview": "25.11.2026", "deadline_final": "2026-11-30",
        "budget_amount": 120, "budget_currency": "USD", "budget_note": "fixed",
        "format_resolution": "1920×1080", "format_fps": 25, "format_aspect": "16:9", "duration": "12:16",
        "brief": "## Что снимаем\nЭпизод Captain Ada",
        "characters": [{"name": "Captain Ada", "description": "капитан, кухня на орбите"}],
        "rules": [{"text": "пар тонкими струйками, ~25%"}, {"text": "без искажённых пальцев", "date": "17.11.2026"}],
    })
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["deadline_preview"] == "2026-11-25"
    assert p["duration"] == "12:16"
    assert p["rules"][0]["date"] == date.today().isoformat()
    assert p["rules"][1]["date"] == "2026-11-17"
    assert p["characters"][0]["name"] == "Captain Ada"
    assert p["folder_existed"] is False
    for sub in PROJECT_SUBDIRS:
        assert (Path(p["folder_path"]) / sub).is_dir()


def test_existing_folder_is_adopted_untouched(human):
    folder = settings.montage_root / "Existing-Proj"
    (folder / "_inputs").mkdir(parents=True)
    keep = folder / "_inputs" / "voice.mp3"
    keep.write_bytes(b"audio")
    r = human.post("/api/projects", json={"name": "Старый", "folder": "Existing-Proj"})
    assert r.status_code == 201
    assert r.json()["folder_existed"] is True
    assert keep.read_bytes() == b"audio"


def test_duplicate_folder_conflict(human, project):
    r = human.post("/api/projects", json={"name": "Копия", "folder": project["folder"].lower()})
    assert r.status_code == 409
    assert err(r)["code"] == "folder_taken"


def test_invalid_folder_names(human):
    for bad in ["_hidden", "a/b", "CON", "x."]:
        r = human.post("/api/projects", json={"name": "x", "folder": bad})
        assert r.status_code == 400, bad
        assert err(r)["code"] == "invalid_folder"


def test_agent_cannot_create_or_edit_project(agent, project):
    r = agent.post("/api/projects", json={"name": "x"})
    assert r.status_code == 403
    assert err(r)["code"] == "human_only"
    assert agent.patch(f"/api/projects/{project['id']}", json={"client": "x"}).status_code == 403
    assert agent.delete(f"/api/projects/{project['id']}").status_code == 403


def test_agent_reads_full_header(agent, project):
    p = agent.get(f"/api/projects/{project['id']}").json()
    assert p["folder_path"].endswith(project["folder"])
    assert p["stats"]["total"] == 0


def test_patch_project_is_journaled(human, project):
    r = human.patch(f"/api/projects/{project['id']}", json={"client": "Paul F", "notes": "черновик"})
    assert r.status_code == 200
    j = human.get(f"/api/projects/{project['id']}/journal").json()["items"]
    client_change = next(e for e in j if e["field"] == "client")
    assert (client_change["actor"], client_change["old"], client_change["new"]) == ("Владелец", None, "Paul F")


def test_list_projects_with_progress(human, project):
    items = human.get("/api/projects").json()["items"]
    mine = next(p for p in items if p["id"] == project["id"])
    assert mine["stats"] == {"total": 0, "accepted": 0, "by_status": mine["stats"]["by_status"]}


def test_unknown_field_gets_suggestion(human):
    r = human.post("/api/projects", json={"name": "x", "clent": "Paul"})
    assert r.status_code == 422
    problem = err(r)["details"]["problems"][0]
    assert problem["field"] == "clent"
    assert problem["did_you_mean"] == "client"

import json
import sqlite3
from pathlib import Path

import pytest
from conftest import err, make_shots

from app import db

STORYBOARD = {
    "source": "Space_Pancakes_Shot_List.pdf",
    "note": "лишние поля верхнего уровня не мешают",
    "shots": [
        {"code": "H1", "tc_start": "0:00", "tc_end": "0:21", "shot_type": "a_roll", "scene": "01 Hook",
         "description": "[база A1] Ada behind the counter", "voiceover_text": "Pancakes, in orbit…"},
        {"code": "D3a", "tc_start": "4:36", "tc_end": "4:42", "shot_type": "b_roll", "scene": "04 Cornbread Dressing",
         "description": "Onion and celery into the skillet", "voiceover_text": "…two cups of chopped onion…"},
        {"code": "D3b", "tc_start": "4:42", "tc_end": "4:47", "shot_type": "b_roll",
         "description": "Vegetables soft, not browned", "voiceover_text": "Just until they're soft…"},
    ],
}


def _import(client, pid, name, data, **form):
    return client.post(f"/api/projects/{pid}/import", files={"file": (name, data)},
                       data={k: str(v) for k, v in form.items()})


def test_dry_run_then_import_json(human, project):
    pid = project["id"]
    data = json.dumps(STORYBOARD, ensure_ascii=False).encode()
    preview = _import(human, pid, "storyboard.json", data, dry_run="true").json()
    assert (preview["total"], preview["new"], preview["conflicts"]) == (3, 3, [])
    assert preview["preview"][0]["tc_end"] == "00:21.00"
    assert human.get(f"/api/projects/{pid}/shots").json()["count"] == 0  # предпросмотр ничего не пишет

    r = _import(human, pid, "storyboard.json", data)
    assert r.status_code == 200, r.text
    items = human.get(f"/api/projects/{pid}/shots").json()["items"]
    assert [(s["code"], s["position"], s["shot_type"]) for s in items] == [
        ("H1", 1, "a_roll"), ("D3a", 2, "b_roll"), ("D3b", 3, "b_roll")]
    assert any(e["action"] == "import" for e in human.get(f"/api/projects/{pid}/journal").json()["items"])

    again = _import(human, pid, "storyboard.json", data, dry_run="true").json()
    assert (again["new"], again["conflicts"]) == (0, ["H1", "D3a", "D3b"])
    r = _import(human, pid, "storyboard.json", data)
    assert r.status_code == 409 and err(r)["code"] == "duplicate_code"
    assert _import(human, pid, "storyboard.json", data, on_conflict="skip").json()["skipped"] == ["H1", "D3a", "D3b"]


def test_import_russian_excel_csv(human, project):
    csv_text = (
        "№;Код;Время;Тип;Текст озвучки;Описание кадра;Стоимость, кредиты;Что-то своё\r\n"
        "1;A1;0:00–0:21;A-roll;«Hello, my dears…»;Бабушка у стола;12,5;x\r\n"
        ";;;;;;;\r\n"
        "2;P2;0:21-0:27;B-roll;«First, pat it dry…»;Руки промокают индейку;;\r\n"
    )
    r = _import(human, project["id"], "раскадровка.csv", ("﻿" + csv_text).encode("utf-8"))
    assert r.status_code == 200, r.text
    assert "Что-то своё" in r.json()["ignored_columns"]
    a1, p2 = human.get(f"/api/projects/{project['id']}/shots").json()["items"]
    assert (a1["tc_end"], a1["cost_credits"], a1["description"]) == ("00:21.00", 12.5, "Бабушка у стола")
    assert (p2["tc_start"], p2["shot_type"]) == ("00:21.00", "b_roll")


def test_exported_csv_imports_back(human, project):
    make_shots(human, project["id"], [{"code": "A1", "tc_start": "0:00", "tc_end": "0:21.5", "shot_type": "a_roll",
                                       "voiceover_text": "Привет; мои дорогие", "description": "Бабушка\nу стола"}])
    exported = human.get(f"/api/projects/{project['id']}/export/table.csv").content
    target = human.post("/api/projects", json={"name": "Копия", "folder": project["folder"] + "-csv"}).json()
    r = _import(human, target["id"], "export.csv", exported)
    assert r.status_code == 200, r.text
    shot = human.get(f"/api/projects/{target['id']}/shots").json()["items"][0]
    assert (shot["code"], shot["tc_end"], shot["voiceover_text"], shot["description"]) == (
        "A1", "00:21.50", "Привет; мои дорогие", "Бабушка\nу стола")


def test_import_from_inputs_path(human, project):
    path = Path(project["folder_path"]) / "_inputs" / "storyboard.json"
    path.write_text(json.dumps(STORYBOARD, ensure_ascii=False), encoding="utf-8")
    r = human.post(f"/api/projects/{project['id']}/import", data={"path": "_inputs/storyboard.json"})
    assert r.status_code == 200 and r.json()["count"] == 3


def test_import_errors(human, project):
    pid = project["id"]
    assert _import(human, pid, "notes.txt", b"hello").status_code == 415
    r = _import(human, pid, "bad.json", b'{"shots": [{"code": "X1", "tc_start": "abc"}]}')
    assert r.status_code == 400 and err(r)["code"] == "invalid_timecode"
    r = _import(human, pid, "bad.csv", "Колонка;Другая\n1;2\n".encode())
    assert r.status_code == 400 and err(r)["code"] == "unknown_columns"


def test_agent_import_respects_status_rules(agent, project):
    data = json.dumps({"shots": [{"code": "Z1", "status": "accepted"}]}).encode()
    r = _import(agent, project["id"], "s.json", data)
    assert r.status_code == 403 and err(r)["code"] == "forbidden_status_on_create"


def test_migration_makes_codes_case_insensitive(tmp_path):
    conn = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    conn.executescript(db.SCHEMA.replace("code COLLATE NOCASE", "code"))  # схема версии 1
    conn.execute("PRAGMA user_version = 1")
    db.apply_schema(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    args = ("2026-01-01", "t", "2026-01-01", "t")
    conn.execute("INSERT INTO projects (id, folder, name, created_at, created_by, updated_at, updated_by) "
                 "VALUES (1, 'f', 'n', ?, ?, ?, ?)", args)
    insert = ("INSERT INTO shots (project_id, code, position, created_at, created_by, updated_at, updated_by) "
              "VALUES (1, ?, 1, ?, ?, ?, ?)")
    conn.execute(insert, ("D3a", *args))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("d3A", *args))

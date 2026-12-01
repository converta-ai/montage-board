"""Миграция версии 4 (сборщик промтов): только добавление, повторный запуск безопасен, атомарна."""

import json
import sqlite3
from pathlib import Path

import pytest

from app import db, prompt_history, tools

SCHEMA_V3 = (Path(__file__).parent / "data" / "schema_v3.sql").read_text(encoding="utf-8")
TS = ("2026-01-01T00:00:00Z", "opencode", "2026-01-02T00:00:00Z", "opencode")
CHARACTERS = [
    {"name": "Bill", "description": None, "refs": ["_inputs/bill.jpg", "_inputs/эмоции.jpg"]},
    {"name": "Она", "description": "Тёмные волосы до плеч", "refs": []},
    {"name": "Она", "description": "двойник", "refs": []},
]
OLD_COLUMNS = {
    "projects": [r for r in ("id", "folder", "name", "style_text", "style_images", "rules", "updated_at", "updated_by")],
    "shots": ["id", "code", "position", "prompt_first", "prompt_last", "prompt_video", "status", "updated_at"],
    "files": ["id", "shot_id", "kind", "version", "path", "size_bytes", "media"],
    "journal": ["id", "actor", "action", "field", "new_value"],
}


def _v3(tmp_path) -> sqlite3.Connection:
    conn = sqlite3.connect(tmp_path / "v3.db", isolation_level=None)
    conn.executescript(SCHEMA_V3)
    conn.execute("PRAGMA user_version = 3")
    conn.execute("INSERT INTO projects (id, folder, name, characters, style_text, style_images, "
                 "created_at, created_by, updated_at, updated_by) VALUES (1, 'f', 'n', ?, 'стиль', '[\"_inputs/s.png\"]', ?, ?, ?, ?)",
                 (json.dumps(CHARACTERS, ensure_ascii=False), *TS))
    for sid, code, first, video in ((1, "A1", "warm kitchen", "steam rises"), (2, "A2", "butter", None), (3, "A3", None, None)):
        conn.execute("INSERT INTO shots (id, project_id, code, position, prompt_first, prompt_video, created_at, created_by, "
                     "updated_at, updated_by) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)", (sid, code, sid, first, video, *TS))
    conn.execute("INSERT INTO files (id, shot_id, kind, version, path, size_bytes, created_at, created_by) "
                 "VALUES (1, 1, 'first_frame', 1, 'frames/A1_first_v1.jpg', 10, ?, ?)", TS[:2])
    log = ("INSERT INTO journal (ts, actor, actor_kind, via, project_id, shot_id, action, field, new_value) "
           "VALUES (?, ?, ?, 'local', 1, ?, 'update', ?, '\"x\"')")
    conn.execute(log, ("2026-01-03T00:00:00Z", "grokboss", "agent", 1, "prompt_video"))
    conn.execute(log, ("2026-01-04T00:00:00Z", "Владелец", "human", 2, "prompt_first"))
    return conn


def _snapshot(conn) -> dict:
    return {t: conn.execute(f"SELECT {', '.join(c)} FROM {t} ORDER BY id").fetchall() for t, c in OLD_COLUMNS.items()}


def test_only_adds_and_moves_characters_to_passports(tmp_path):
    conn = _v3(tmp_path)
    before = _snapshot(conn)
    db.apply_schema(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION
    assert _snapshot(conn) == before  # старые данные не изменились

    chars = json.loads(conn.execute("SELECT characters FROM projects").fetchone()[0])
    assert [{k: c[k] for k in ("name", "description", "refs")} for c in chars] == CHARACTERS
    assert [c["id"] for c in chars] == ["bill", "ona", "ona_2"]
    assert all(c["draft"] is True and c["ref_roles"] == {} and c["looks"] == [] for c in chars)


def test_seeds_tools_unverified_and_templates(tmp_path):
    conn = _v3(tmp_path)
    db.apply_schema(conn)
    conn.row_factory = sqlite3.Row
    items = [tools.tool_out(r) for r in conn.execute("SELECT * FROM tools ORDER BY position")]
    assert [(t["code"], t["kind"]) for t in items] == [
        ("nano_banana_2_1", "image"), ("nano_banana_pro", "image"), ("veo_3", "video"),
        ("seedance", "video"), ("kling", "video"), ("heygen", "avatar")]
    assert all(len(t["unverified"]) == 6 for t in items)
    versions = conn.execute("SELECT key, MAX(version) FROM prompt_templates GROUP BY key ORDER BY key").fetchall()
    assert [tuple(v) for v in versions] == [("first", 2), ("instruction", 3), ("last", 3), ("loop", 2), ("plan", 5),
                                            ("rework", 1), ("simplify", 2), ("video_f", 3), ("video_fl", 3)]
    v1, v2, v3 = [r[0] for r in conn.execute("SELECT body FROM prompt_templates WHERE key = 'instruction' ORDER BY version")]
    assert "Never name real people" not in v1 and "Never name real people" in v2
    assert "Never add racial" not in v2 and "Never add racial" in v3 and "Never name real people" in v3
    assert v2.startswith("You write one ready-to-use prompt") and v2.endswith("Return only the prompt.")


def test_existing_prompts_become_first_versions(tmp_path):
    conn = _v3(tmp_path)
    db.apply_schema(conn)
    rows = conn.execute("SELECT shot_id, stage, version, text, origin, author, author_kind, is_current, created_at "
                        "FROM prompt_versions ORDER BY shot_id, stage").fetchall()
    assert rows == [
        (1, "first", 1, "warm kitchen", "legacy", "opencode", "agent", 1, TS[0]),
        (1, "video", 1, "steam rises", "legacy", "grokboss", "agent", 1, "2026-01-03T00:00:00Z"),
        (2, "first", 1, "butter", "manual", "Владелец", "human", 1, "2026-01-04T00:00:00Z"),
    ]


def test_repeat_after_code_rollback_changes_nothing(tmp_path):
    conn = _v3(tmp_path)
    db.apply_schema(conn)
    conn.execute("UPDATE tools SET deleted_at = 'x' WHERE code = 'kling'")
    dump = lambda: {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall()  # noqa: E731
                    for t in ("projects", "shots", "files", "tools", "prompt_templates", "prompt_versions", "shot_plans")}
    before = dump()
    conn.execute("PRAGMA user_version = 3")  # так делает старый код, если его запустить на новой базе
    db.apply_schema(conn)
    assert dump() == before  # убранный инструмент не вернулся, история не задвоилась


def test_failed_migration_leaves_the_base_untouched(tmp_path, monkeypatch):
    conn = _v3(tmp_path)
    before = _snapshot(conn)
    monkeypatch.setattr(prompt_history, "migrate_legacy", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        db.apply_schema(conn)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    assert "style_palette" not in {r[1] for r in conn.execute("PRAGMA table_info(projects)")}
    assert json.loads(conn.execute("SELECT characters FROM projects").fetchone()[0]) == CHARACTERS
    assert _snapshot(conn) == before


def test_fresh_base_matches_migrated_one(tmp_path):
    migrated = _v3(tmp_path)
    db.apply_schema(migrated)
    fresh = sqlite3.connect(tmp_path / "fresh.db", isolation_level=None)
    db.apply_schema(fresh)
    columns = lambda c, t: {r[1] for r in c.execute(f"PRAGMA table_info({t})")}  # noqa: E731
    for table in ("projects", "shots", "files", "tools", "shot_plans", "prompt_templates", "prompt_versions", "shot_attachments"):
        assert columns(fresh, table) == columns(migrated, table), table
    assert fresh.execute("SELECT COUNT(*) FROM tools").fetchone()[0] == 6


def test_migration_7_adds_role_and_templates(tmp_path):
    conn = _v3(tmp_path)
    db.apply_schema(conn)
    chars = json.loads(conn.execute("SELECT characters FROM projects").fetchone()[0])
    for c in chars:
        c.pop("role")
    conn.execute("UPDATE projects SET characters = ?", (json.dumps(chars, ensure_ascii=False),))
    conn.execute("PRAGMA user_version = 6")
    db.apply_schema(conn)
    after = json.loads(conn.execute("SELECT characters FROM projects").fetchone()[0])
    assert [{k: v for k, v in c.items() if k != "role"} for c in after] == chars and all(c["role"] is None for c in after)

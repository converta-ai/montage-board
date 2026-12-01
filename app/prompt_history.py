"""История промтов шота.

Текущий текст — в полях шота prompt_first / prompt_last / prompt_video, как и раньше.
Здесь — все версии: кто написал, чем собрано и из каких данных.
"""

from __future__ import annotations

import json
import sqlite3

from . import db, journal
from .auth import Actor

# Поле шота → этап для текстов, записанных без сборщика.
FIELD_STAGE = {"prompt_first": "first", "prompt_last": "last", "prompt_video": "video"}
STAGES = {
    "first": ("prompt_first", "Первый кадр"),
    "last": ("prompt_last", "Последний кадр"),
    "video": ("prompt_video", "Видео"),
    "video_fl": ("prompt_video", "Видео: первый + последний"),
    "video_f": ("prompt_video", "Видео: только первый"),
    "loop": ("prompt_video", "Луп"),
    "rework": (None, "Правка по комментарию"),
}
ORIGINS = {
    "cleared": "очистка",
    "legacy": "до сборщика", "manual": "ручная правка", "import": "импорт", "api": "мимо сборщика",
    "generated": "собрано доской", "agent": "собрано агентом", "simplify": "упрощённая", "ai_edit": "правка ИИ",
}


def add_version(conn: sqlite3.Connection, shot_id: int, stage: str, text: str, *, origin: str, author: str,
                author_kind: str, created_by: str, current: bool = True, ts: str | None = None, **extra) -> int:
    """Новая версия этапа. current=True — она становится текущей, прежняя остаётся в истории."""
    version = (conn.execute("SELECT MAX(version) FROM prompt_versions WHERE shot_id = ? AND stage = ?",
                            (shot_id, stage)).fetchone()[0] or 0) + 1
    if current:
        clear_current(conn, shot_id, stage)
        conn.execute("UPDATE prompt_versions SET proposed = 0 WHERE shot_id = ? AND stage = ?", (shot_id, stage))
    cols = {"shot_id": shot_id, "stage": stage, "version": version, "text": text, "origin": origin,
            "author": author, "author_kind": author_kind, "is_current": int(current),
            "created_at": ts or db.now(), "created_by": created_by, **extra}
    cur = conn.execute(f"INSERT INTO prompt_versions ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                       tuple(cols.values()))
    return cur.lastrowid


def clear_current(conn: sqlite3.Connection, shot_id: int, stage: str) -> None:
    conn.execute("UPDATE prompt_versions SET is_current = 0 WHERE shot_id = ? AND stage = ? AND is_current = 1",
                 (shot_id, stage))


def stages_of(field: str) -> list[str]:
    return [stage for stage, (f, _) in STAGES.items() if f == field]


def field_stage(conn: sqlite3.Connection, shot_id: int, field: str) -> str:
    """Какой этап сейчас лежит в поле: у prompt_video — по режиму кадров плана."""
    from . import plans

    if field == "prompt_video":
        return plans.active_video_stage(plans.current_plan(conn, shot_id)) or "video"
    return FIELD_STAGE[field]


def feeds_field(conn: sqlite3.Connection, shot_id: int, stage: str) -> str | None:
    """Поле шота, в которое идёт текст этапа. None — этап не главный (другой видеорежим, правка)."""
    field = STAGES[stage][0]
    if field and field_stage(conn, shot_id, field) == stage:
        return field
    return None


# ── Защита ручной правки владельца ──────────────────────────────

def is_manual(row: sqlite3.Row | None) -> bool:
    return row is not None and row["origin"] in ("manual", "ai_edit") and row["author_kind"] == "human"


def current_version(conn: sqlite3.Connection, shot_id: int, stage: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM prompt_versions WHERE shot_id = ? AND stage = ? AND is_current = 1",
                        (shot_id, stage)).fetchone()


def field_owner(conn: sqlite3.Connection, shot: sqlite3.Row, field: str) -> sqlite3.Row | None:
    """Версия, текст которой сейчас лежит в поле шота."""
    if not shot[field]:
        return None
    stages = stages_of(field)
    return conn.execute(
        f"SELECT * FROM prompt_versions WHERE shot_id = ? AND is_current = 1 AND text = ? "
        f"AND stage IN ({','.join('?' * len(stages))}) ORDER BY id DESC LIMIT 1", (shot["id"], shot[field], *stages)).fetchone()


def is_protected(conn: sqlite3.Connection, shot: sqlite3.Row, stage: str) -> bool:
    """Текущий текст — ручная правка владельца: автоматически её никто не заменяет."""
    if is_manual(current_version(conn, shot["id"], stage)):
        return True
    field = feeds_field(conn, shot["id"], stage)
    return bool(field) and is_manual(field_owner(conn, shot, field))


def propose(conn: sqlite3.Connection, actor: Actor, shot: sqlite3.Row, stage: str, text: str, *, origin: str,
            author: str, author_kind: str, **extra) -> int:
    """Версия рядом с ручной правкой владельца: текущей станет, только если он её выберет."""
    last = conn.execute("SELECT id, text FROM prompt_versions WHERE shot_id = ? AND stage = ? AND proposed = 1 "
                        "ORDER BY id DESC LIMIT 1", (shot["id"], stage)).fetchone()
    if last and last["text"] == text and not extra.get("inputs"):
        return last["id"]
    conn.execute("UPDATE prompt_versions SET proposed = 0 WHERE shot_id = ? AND stage = ? AND author = ?",
                 (shot["id"], stage, author))  # ждёт решения только последнее предложение автора
    version_id = add_version(conn, shot["id"], stage, text, origin=origin, author=author, author_kind=author_kind,
                             created_by=actor.name, current=False, proposed=1, **extra)
    journal.log(conn, actor, "prompt_proposed", project_id=shot["project_id"], shot_id=shot["id"], field=stage,
                new={"version_id": version_id, "author": author})
    return version_id


# ── Запись ────────────────────────────────────────────────────

def _set_field(conn: sqlite3.Connection, actor: Actor, shot: sqlite3.Row, field: str, text: str) -> None:
    if shot[field] == text:
        return
    conn.execute(f"UPDATE shots SET {field} = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                 (text, db.now(), actor.name, shot["id"]))
    journal.log(conn, actor, "update", project_id=shot["project_id"], shot_id=shot["id"], field=field,
                old=shot[field], new=text)


def save_version(conn: sqlite3.Connection, actor: Actor, shot: sqlite3.Row, stage: str, text: str, *, origin: str,
                 author: str, author_kind: str, **extra) -> tuple[int, bool]:
    """Новая версия этапа → (id, стала ли текущей). Ручную правку владельца заменяет только он сам."""
    if origin not in ("manual", "ai_edit") and is_protected(conn, shot, stage):
        return propose(conn, actor, shot, stage, text, origin=origin, author=author, author_kind=author_kind, **extra), False
    version_id = add_version(conn, shot["id"], stage, text, origin=origin, author=author, author_kind=author_kind,
                             created_by=actor.name, **extra)
    journal.log(conn, actor, "prompt", project_id=shot["project_id"], shot_id=shot["id"], field=stage,
                new={"version_id": version_id, "author": author})
    if field := feeds_field(conn, shot["id"], stage):
        if field == "prompt_video" and stage != "video":
            clear_current(conn, shot["id"], "video")  # прежний общий видеопромт остаётся в истории
        _set_field(conn, actor, shot, field, text)
    return version_id, True


def clear_shot_prompts(conn: sqlite3.Connection, actor: Actor, shot: sqlite3.Row) -> None:
    shot_id = shot["id"]
    for field, stage in FIELD_STAGE.items():
        # Старые поля могли быть записаны до появления истории.
        if shot[field]:
            # «Сделать текущей» возвращает текст в поле из общего или активного этапа видео.
            active_stage = field_stage(conn, shot_id, field)
            existing = conn.execute(
                "SELECT 1 FROM prompt_versions WHERE shot_id = ? AND text = ? AND stage IN (?, ?)",
                (shot_id, shot[field], stage, active_stage),
            ).fetchone()
            if not existing:
                add_version(conn, shot_id, stage, shot[field], origin="legacy", author=shot["updated_by"],
                            author_kind="human" if shot["updated_by"] == actor.name else "agent",
                            created_by=actor.name, current=False)
        _set_field(conn, actor, shot, field, "")

    for stage, (field, _) in STAGES.items():
        if field is None and not conn.execute(
            "SELECT 1 FROM prompt_versions WHERE shot_id = ? AND stage = ?", (shot_id, stage),
        ).fetchone():
            continue
        add_version(conn, shot_id, stage, "", origin="cleared", author=actor.name, author_kind=actor.kind,
                    created_by=actor.name)


def make_current(conn: sqlite3.Connection, actor: Actor, shot: sqlite3.Row, version: sqlite3.Row) -> bool:
    """Владелец выбрал версию. True — её текст теперь в поле шота."""
    stage = version["stage"]
    clear_current(conn, shot["id"], stage)
    conn.execute("UPDATE prompt_versions SET is_current = 1, proposed = 0 WHERE id = ?", (version["id"],))
    journal.log(conn, actor, "prompt_current", project_id=shot["project_id"], shot_id=shot["id"], field=stage,
                new={"version_id": version["id"], "version": version["version"]})
    field = "prompt_video" if stage == "video" else feeds_field(conn, shot["id"], stage)
    if field:
        _set_field(conn, actor, shot, field, version["text"])
    return bool(field)


def sync_video_field(conn: sqlite3.Connection, actor: Actor, shot: sqlite3.Row) -> None:
    """После смены режима кадров в поле — текущий промт этого режима (если он есть и поле не правил владелец)."""
    if is_manual(field_owner(conn, shot, "prompt_video")):
        return
    version = current_version(conn, shot["id"], field_stage(conn, shot["id"], "prompt_video"))
    if version:
        _set_field(conn, actor, shot, "prompt_video", version["text"])


def record_field(conn: sqlite3.Connection, actor: Actor, shot_id: int, field: str, text: str | None, *,
                 origin: str | None = None, old_text: str | None = None, old_author: str | None = None) -> None:
    """Поле промта изменили напрямую (интерфейс, API, импорт): новая текущая версия в истории."""
    stage = field_stage(conn, shot_id, field)
    stages = stages_of(field)
    known = conn.execute(f"SELECT 1 FROM prompt_versions WHERE shot_id = ? AND stage IN ({','.join('?' * len(stages))})",
                         (shot_id, *stages)).fetchone()
    if old_text and not known:
        add_version(conn, shot_id, FIELD_STAGE[field], old_text, origin="legacy", author=old_author or "неизвестно",
                    author_kind="agent", created_by=actor.name)
    if stage != FIELD_STAGE[field]:
        clear_current(conn, shot_id, FIELD_STAGE[field])
    if not text:
        clear_current(conn, shot_id, stage)
        return
    if origin is None:
        origin = "manual" if actor.is_human else "api"
    add_version(conn, shot_id, stage, text, origin=origin, author=actor.name, author_kind=actor.kind,
                created_by=actor.name)


def migrate_legacy(conn: sqlite3.Connection, human_name: str) -> int:
    """Миграция: каждый уже записанный промт — первая версия в истории. Тексты шотов не меняются."""
    added = 0
    for shot in conn.execute("SELECT id, prompt_first, prompt_last, prompt_video, created_at, created_by FROM shots "
                             "WHERE deleted_at IS NULL").fetchall():
        shot_id, texts, created_at, created_by = shot[0], shot[1:4], shot[4], shot[5]
        for (field, stage), text in zip(FIELD_STAGE.items(), texts):
            if not text or conn.execute("SELECT 1 FROM prompt_versions WHERE shot_id = ? AND stage = ?",
                                        (shot_id, stage)).fetchone():
                continue
            last = conn.execute("SELECT actor, actor_kind, ts FROM journal WHERE shot_id = ? AND action = 'update' "
                                "AND field = ? ORDER BY id DESC LIMIT 1", (shot_id, field)).fetchone()
            if last:
                author, kind, ts = last
            else:
                author, kind, ts = created_by, "human" if created_by == human_name else "agent", created_at
            # Правку самого владельца генератор потом не подменяет — поэтому она помечается как ручная.
            origin = "manual" if last and kind == "human" else "legacy"
            add_version(conn, shot_id, stage, text, origin=origin, author=author, author_kind=kind,
                        created_by=author, ts=ts)
            added += 1
    return added


# ── Вид в ответах ─────────────────────────────────────────────

def version_out(row: sqlite3.Row) -> dict:
    field, label = STAGES[row["stage"]]
    return {
        "id": row["id"], "shot_id": row["shot_id"], "stage": row["stage"], "stage_label": label, "field": field,
        "version": row["version"], "current": bool(row["is_current"]), "proposed": bool(row["proposed"]),
        "text": row["text"],
        "origin": row["origin"], "origin_label": ORIGINS.get(row["origin"], row["origin"]),
        "author": row["author"], "author_kind": row["author_kind"],
        "bypass": row["origin"] == "api" and row["author_kind"] == "agent",  # записан прямо в поле, без пакета сборщика
        "plan_version": row["plan_version"],
        "templates": json.loads(row["templates"]) if row["templates"] else None,
        "input_hash": row["input_hash"],
        "attachments": json.loads(row["attachments"]) if row["attachments"] else None,
        "model": row["model"], "cost_usd": row["cost_usd"], "edit_request": row["edit_request"], "note": row["note"],
        "created_at": row["created_at"], "created_by": row["created_by"],
    }


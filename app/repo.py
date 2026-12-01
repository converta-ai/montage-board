"""Общие функции чтения: проекты, шоты, файлы и их вид в ответах API."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import db
from .auth import Actor
from .config import settings
from .errors import ApiError, not_found
from .fields import SHOT_TYPES, format_tc
from .statuses import label

TEXT_FIELDS = (
    "voiceover_text", "scene", "description",
    "prompt_first", "prompt_last", "prompt_video", "tool", "assignee",
)
FILE_COLS = {"first_frame": "first_frame_id", "last_frame": "last_frame_id", "clip": "clip_id"}

SHOT_SELECT = (
    "SELECT s.*, (SELECT MAX(f.version) FROM files f "
    "WHERE f.shot_id = s.id AND f.deleted_at IS NULL) AS version FROM shots s"
)


# ── Проекты ───────────────────────────────────────────────────

def get_project(conn: sqlite3.Connection, project_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,)).fetchone()
    if row is None:
        raise not_found("Проект", project_id, "Список проектов: GET /api/projects.")
    return row


def project_dir(project: sqlite3.Row) -> Path:
    return settings.projects_root / project["folder"]


# ── Шоты ──────────────────────────────────────────────────────

def get_shot(conn: sqlite3.Connection, shot_id: int) -> sqlite3.Row:
    row = conn.execute(SHOT_SELECT + " WHERE s.id = ? AND s.deleted_at IS NULL", (shot_id,)).fetchone()
    if row is None:
        raise not_found("Шот", shot_id, "Список шотов проекта: GET /api/projects/{id}/shots.")
    return row


def get_selected_shots(conn: sqlite3.Connection, project_id: int, shot_ids: list[int]) -> list[sqlite3.Row]:
    selected = set(shot_ids)
    rows = [
        row for row in conn.execute(
            "SELECT * FROM shots WHERE project_id = ? AND deleted_at IS NULL ORDER BY position", (project_id,),
        ) if row["id"] in selected
    ]
    if len(rows) != len(selected):
        raise ApiError(409, "selection_changed", "Некоторые выбранные шоты стали недоступны.",
                       "Обновите таблицу и повторите выбор.")
    return rows


def active_claim(shot: sqlite3.Row) -> tuple[str, str] | None:
    """(кто, до когда), если шот сейчас взят в работу."""
    if shot["claimed_by"] and shot["claimed_until"] and shot["claimed_until"] > db.now():
        return shot["claimed_by"], shot["claimed_until"]
    return None


def claimed_error(shot: sqlite3.Row, claim: tuple[str, str]) -> ApiError:
    until = datetime.strptime(claim[1], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    minutes = max(1, round((until - datetime.now(timezone.utc)).total_seconds() / 60))
    return ApiError(
        409, "shot_claimed",
        f"Шот {shot['code']} в работе у «{claim[0]}» ещё {minutes} мин (до {claim[1]}).",
        f"Возьмите другой шот: GET /api/projects/{shot['project_id']}/shots?status=need_frames&available=true "
        "— или повторите позже.",
        claimed_by=claim[0], claimed_until=claim[1],
    )


def ensure_agent_can_write(actor: Actor, shot: sqlite3.Row) -> None:
    """Агент не меняет принятые шоты и шоты, которые держит другой агент. Владелец — может всё."""
    if actor.is_human:
        return
    if shot["status"] == "accepted":
        raise ApiError(
            403, "shot_accepted", f"Шот {shot['code']} принят — агент его не меняет.",
            f"Если нужно исправление, оставьте комментарий: POST /api/shots/{shot['id']}/comments — "
            "Владелец вернёт шот на переделку.",
        )
    claim = active_claim(shot)
    if claim and claim[0] != actor.name:
        raise claimed_error(shot, claim)


# ── Вид в ответах ─────────────────────────────────────────────

def file_stale(row: sqlite3.Row, shot: sqlite3.Row, chain: dict[int, dict] | None = None) -> dict:
    """Устарел ли файл: последний кадр и видео — если первый кадр заменён после них; видео, сделанное по последнему
    кадру, — если заменён и он; первый кадр из цепочки — если видео-источник сменилось. Файлы не удаляются.
    stale: true | false | null (неизвестно, из чего сделан)."""
    if row["kind"] in ("last_frame", "clip"):
        based = [(row["based_on_first_id"], shot["first_frame_id"], "первый кадр")]
        if row["kind"] == "clip":
            based.append((row["based_on_last_id"], shot["last_frame_id"], "последний кадр"))
        known = [x for x in based if x[0] is not None]
        if not known:
            return {"stale": None, "stale_reason": None}
        reasons = [f"{name} {'убран' if now is None else 'заменён'}" for was, now, name in known if was != now]
        return {"stale": bool(reasons), "stale_reason": ", ".join(reasons) or None}
    clip_id = row["chain_clip_id"]
    if clip_id is None:
        return {"stale": None, "stale_reason": None}
    source = (chain or {}).get(clip_id)
    if source is None or source["current_clip_id"] != clip_id:
        where = f" шота {source['code']}" if source else ""
        return {"stale": True, "stale_reason": f"видео{where} заменено" if source else "видео-источник убрано"}
    return {"stale": False, "stale_reason": None}


def chain_sources(conn: sqlite3.Connection, file_rows) -> dict[int, dict]:
    """Для первых кадров из цепочки: id клипа → {код шота, текущее видео шота}."""
    ids = sorted({r["chain_clip_id"] for r in file_rows if r["kind"] == "first_frame" and r["chain_clip_id"]})
    if not ids:
        return {}
    rows = conn.execute(
        f"SELECT f.id AS clip_id, s.code, s.clip_id AS current_clip_id FROM files f JOIN shots s ON s.id = f.shot_id "
        f"WHERE f.id IN ({','.join('?' * len(ids))}) AND f.deleted_at IS NULL AND s.deleted_at IS NULL", ids).fetchall()
    return {r["clip_id"]: {"code": r["code"], "current_clip_id": r["current_clip_id"]} for r in rows}


def file_out(row: sqlite3.Row, proj_dir: Path, current: bool | None = None, *, shot: sqlite3.Row | None = None,
             chain: dict[int, dict] | None = None) -> dict:
    out = {
        "id": row["id"],
        "kind": row["kind"],
        "version": row["version"],
        "path": row["path"],
        "abs_path": str(proj_dir / row["path"]),
        "url": f"/api/files/{row['id']}",
        "thumb_url": f"/api/files/{row['id']}/thumb",
        "size_bytes": row["size_bytes"],
        "media": json.loads(row["media"]) if row["media"] else None,
        "original_name": row["original_name"],  # имя, под которым файл загрузили
        "based_on_first_id": row["based_on_first_id"],
        "based_on_last_id": row["based_on_last_id"],  # у видео в режиме «первый + последний»
        **(file_stale(row, shot, chain) if shot is not None else {}),
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }
    if current is not None:
        out["current"] = current
    return out


def load_files(conn: sqlite3.Connection, shots: list[sqlite3.Row]) -> dict[int, sqlite3.Row]:
    ids = sorted({s[c] for s in shots for c in FILE_COLS.values() if s[c]})
    if not ids:
        return {}
    rows = conn.execute(f"SELECT * FROM files WHERE id IN ({','.join('?' * len(ids))})", ids).fetchall()
    return {r["id"]: r for r in rows}


def shot_out(row: sqlite3.Row, files: dict[int, sqlite3.Row], proj_dir: Path, chain: dict[int, dict] | None = None) -> dict:
    claim = active_claim(row)
    start, end = row["tc_start"], row["tc_end"]

    def current(kind: str) -> dict | None:
        fid = row[FILE_COLS[kind]]
        return file_out(files[fid], proj_dir, shot=row, chain=chain) if fid in files else None

    return {
        "id": row["id"],
        "project_id": row["project_id"],
        "code": row["code"],
        "position": row["position"],
        "tc_start": format_tc(start),
        "tc_end": format_tc(end),
        "tc_start_sec": start,
        "tc_end_sec": end,
        "duration_sec": round(end - start, 2) if start is not None and end is not None else None,
        "shot_type": row["shot_type"],
        "shot_type_label": SHOT_TYPES.get(row["shot_type"]),
        **{f: row[f] for f in TEXT_FIELDS},
        "status": row["status"],
        "status_label": label(row["status"]),
        "rework_target": row["rework_target"],
        "rework_comment": row["rework_comment"],
        "qa": json.loads(row["qa"] or "{}"),
        "cost_credits": row["cost_credits"],
        "version": row["version"] or 0,
        "first_frame": current("first_frame"),
        "last_frame": current("last_frame"),
        "clip": current("clip"),
        "approved_path": str(proj_dir / row["approved_path"]) if row["approved_path"] else None,
        "claimed_by": claim[0] if claim else None,
        "claimed_until": claim[1] if claim else None,
        "created_at": row["created_at"],
        "created_by": row["created_by"],
        "updated_at": row["updated_at"],
        "updated_by": row["updated_by"],
    }


def shots_out(conn: sqlite3.Connection, rows: list[sqlite3.Row], proj_dir: Path) -> list[dict]:
    files = load_files(conn, rows)
    chain = chain_sources(conn, files.values())
    return [shot_out(r, files, proj_dir, chain) for r in rows]


def shot_by_id_out(conn: sqlite3.Connection, shot_id: int) -> dict:
    row = get_shot(conn, shot_id)
    project = get_project(conn, row["project_id"])
    return shots_out(conn, [row], project_dir(project))[0]

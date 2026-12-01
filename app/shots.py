"""Таблица шотов: раскадровка, правка, статусы, блокировка, комментарии, порядок."""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, PositiveInt, ValidationError

from . import db, journal, media, prompt_history
from .approved import rollback_approved, sync_approved
from .auth import Actor, get_actor, require_board_admin, require_human
from .config import settings
from .errors import KNOWN_FIELDS, ApiError, describe_validation_errors, invalid_request
from .fields import format_tc, normalize_code, normalize_qa, normalize_type, parse_tc
from .repo import (
    SHOT_SELECT, TEXT_FIELDS, active_claim, chain_sources, claimed_error, ensure_agent_can_write, file_out,
    get_project, get_selected_shots, get_shot, project_dir, shot_by_id_out, shots_out,
)
from .statuses import STATUSES, agent_targets, check_transition, label, normalize_status

# ── Схемы запросов ────────────────────────────────────────────


class ShotFields(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tc_start: str | float | None = None
    tc_end: str | float | None = None
    shot_type: str | None = None
    voiceover_text: str | None = None
    scene: str | None = None
    description: str | None = None
    prompt_first: str | None = None
    prompt_last: str | None = None
    prompt_video: str | None = None
    tool: str | None = None
    assignee: str | None = None
    cost_credits: float | None = None
    qa: dict | None = None


class ShotIn(ShotFields):
    code: str | None = None
    position: int | None = Field(None, ge=1)
    status: str | None = None


class ShotBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shots: list[ShotIn] = Field(min_length=1, max_length=1000)
    on_conflict: Literal["error", "skip", "update"] = "error"


class ShotPatch(ShotFields):
    code: str | None = None
    rework_comment: str | None = None
    # Не меняются через PATCH — объявлены, чтобы ответить понятной ошибкой, а не «неизвестное поле».
    status: Any = None
    position: Any = None


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    comment: str | None = None
    rework_target: Literal["frames", "video"] | None = None


class BulkStatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: str
    shot_ids: list[PositiveInt] = Field(min_length=1)


class CommentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str | None = None
    qa: dict | None = None


class OrderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shot_ids: list[int] = Field(min_length=1)


for _model in (ShotIn, ShotBatch, ShotPatch, StatusChange, CommentIn, OrderIn):
    KNOWN_FIELDS.update(_model.model_fields)

SEARCH_FIELDS = ("code", "voiceover_text", "scene", "description", "prompt_first", "prompt_last",
                 "prompt_video", "tool", "assignee", "rework_comment")


# ── Приведение полей ──────────────────────────────────────────

def clean_fields(data: dict) -> dict:
    out: dict[str, Any] = {}
    for key, value in data.items():
        if key == "code":
            out[key] = normalize_code(value) if value not in (None, "") else None
        elif key in ("tc_start", "tc_end"):
            out[key] = parse_tc(value, key)
        elif key == "shot_type":
            out[key] = normalize_type(value)
        elif key in TEXT_FIELDS or key == "rework_comment":
            out[key] = (value.strip() or None) if isinstance(value, str) else None
        elif key == "cost_credits":
            if value is not None and value < 0:
                raise ApiError(400, "invalid_cost", "Стоимость генерации не может быть отрицательной.",
                               "Укажите кредиты числом ≥ 0.", field=key)
            out[key] = value
        elif key == "qa":
            out[key] = normalize_qa(value) if value is not None else None
        elif key == "status":
            out[key] = normalize_status(value) if value is not None else None
        elif key == "position":
            out[key] = value
    return out


def _check_tc_order(code: str, start: float | None, end: float | None) -> None:
    if start is not None and end is not None and end < start:
        raise ApiError(400, "invalid_timecode",
                       f"Шот {code}: конец ({format_tc(end)}) раньше начала ({format_tc(start)}).",
                       "Проверьте tc_start и tc_end.")


def _use_status_endpoint(shot_id: int | str) -> ApiError:
    return ApiError(400, "use_status_endpoint", "Статус меняется отдельным запросом — с проверкой переходов.",
                    f'POST /api/shots/{shot_id}/status с телом {{"status": "frames_ready"}}.')


def _journal_value(key: str, value):
    if key in ("tc_start", "tc_end"):
        return format_tc(value)
    if key == "qa":
        return json.loads(value) if isinstance(value, str) else value
    return value


def _apply_patch(conn: sqlite3.Connection, actor: Actor, row: sqlite3.Row, fields: dict,
                 *, allow_status: bool = False, prompt_origin: str | None = None, notes: list[str] | None = None) -> bool:
    """Применяет изменения полей шота, пишет журнал по каждому полю. True — если что-то изменилось.

    Промт, который поправил владелец, агент не заменяет: текст сохраняется предложенной версией (см. notes)."""
    changes: dict[str, Any] = {}
    for key, value in fields.items():
        if key == "position":
            continue
        if key in prompt_history.FIELD_STAGE and not actor.is_human and value != row[key]:
            stage = prompt_history.field_stage(conn, row["id"], key)
            if prompt_history.is_protected(conn, row, stage):
                if value:
                    prompt_history.propose(conn, actor, row, stage, value, origin="api", author=actor.name,
                                           author_kind=actor.kind)
                if notes is not None:
                    notes.append(f"{row['code']}, {key}: текущий промт поправил {settings.human_name} — ваш текст "
                                 + ("сохранён в истории как предложенная версия, текущим не стал." if value else "не очищает его."))
                continue
        if key == "code":
            if value is None:
                raise ApiError(400, "invalid_code", "Код шота не может быть пустым.", "Передайте код, например A2.")
            if value == row["code"]:
                continue
            if not actor.is_human:
                raise ApiError(403, "human_only", "Код шота меняет только владелец.",
                               "Код не меняется при перестановке, файлы шота уже названы по нему.")
            dup = conn.execute("SELECT id FROM shots WHERE project_id = ? AND code = ? COLLATE NOCASE "
                               "AND deleted_at IS NULL AND id != ?", (row["project_id"], value, row["id"])).fetchone()
            if dup:
                raise ApiError(409, "duplicate_code", f"Шот с кодом {value} уже есть в проекте.", "Выберите другой код.")
            changes[key] = value
        elif key == "qa":
            merged = {**json.loads(row["qa"] or "{}"), **(value or {})} if value is not None else {}
            encoded = json.dumps(merged, ensure_ascii=False)
            if encoded != row["qa"]:
                changes[key] = encoded
        elif key == "status":
            if value is None or value == row["status"]:
                continue
            if not (allow_status and actor.is_human):
                raise _use_status_endpoint(row["id"])
            changes[key] = value
        elif value != row[key]:
            changes[key] = value

    _check_tc_order(changes.get("code", row["code"]),
                    changes.get("tc_start", row["tc_start"]), changes.get("tc_end", row["tc_end"]))
    if not changes:
        return False

    sets = {**changes, "updated_at": db.now(), "updated_by": actor.name}
    conn.execute(f"UPDATE shots SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?", (*sets.values(), row["id"]))
    for key, value in changes.items():
        journal.log(conn, actor, "status" if key == "status" else "update", project_id=row["project_id"],
                    shot_id=row["id"], field=key, old=_journal_value(key, row[key]), new=_journal_value(key, value))
        if key in prompt_history.FIELD_STAGE:
            prompt_history.record_field(conn, actor, row["id"], key, value, origin=prompt_origin,
                                        old_text=row[key], old_author=row["updated_by"])
    if row["status"] == "accepted" or changes.get("status") == "accepted":
        sync_approved(conn, row["project_id"])
    return True


def _renumber(conn: sqlite3.Connection, project_id: int) -> None:
    rows = conn.execute("SELECT id, position FROM shots WHERE project_id = ? AND deleted_at IS NULL "
                        "ORDER BY position, id", (project_id,)).fetchall()
    for i, r in enumerate(rows, 1):
        if r["position"] != i:
            conn.execute("UPDATE shots SET position = ? WHERE id = ?", (i, r["id"]))


def _auto_code(conn: sqlite3.Connection, project_id: int) -> str:
    n = conn.execute("SELECT COUNT(*) FROM shots WHERE project_id = ?", (project_id,)).fetchone()[0] + 1
    while conn.execute("SELECT 1 FROM shots WHERE project_id = ? AND code = ? COLLATE NOCASE AND deleted_at IS NULL",
                       (project_id, f"S{n}")).fetchone():
        n += 1
    return f"S{n}"


def _parse_batch(payload: Any) -> ShotBatch:
    if isinstance(payload, list):
        payload = {"shots": payload}
    elif isinstance(payload, dict) and "shots" not in payload:
        payload = {"shots": [payload]}
    try:
        return ShotBatch.model_validate(payload)
    except ValidationError as e:
        raise invalid_request(describe_validation_errors(e.errors())) from None


def _allowed_statuses(actor: Actor, row: sqlite3.Row) -> list[str]:
    if actor.is_human:
        return [c for c, _ in STATUSES if c != row["status"]]
    if row["status"] == "accepted":
        return []
    return agent_targets(row)


# ── Эндпоинты ─────────────────────────────────────────────────

router = APIRouter(tags=["Шоты"])

BATCH_EXAMPLE = {
    "shots": [
        {"code": "A1", "tc_start": "0:00", "tc_end": "0:21", "shot_type": "a_roll",
         "voiceover_text": "Hello, my dears…", "description": "Бабушка у стола с индейкой"},
        {"code": "P2", "tc_start": "0:21", "tc_end": "0:27", "shot_type": "b_roll",
         "voiceover_text": "First, pat it dry…", "scene": "Шаг 1: обсушить",
         "description": "Руки промокают индейку", "status": "need_frames"},
    ],
    "on_conflict": "error",
}


@router.get("/api/projects/{project_id}/shots", summary="Шоты проекта по порядку, с фильтрами")
def list_shots(
    project_id: int,
    status: str | None = Query(None, description="Через запятую: need_frames,need_video (или по-русски)"),
    shot_type: str | None = Query(None, alias="type", description="a_roll, b_roll, title, transition"),
    assignee: str | None = Query(None, description="Исполнитель"),
    q: str | None = Query(None, description="Поиск по тексту: код, озвучка, описание, промты"),
    available: bool = Query(False, description="Только шоты, не взятые в работу другим агентом"),
    actor: Actor = Depends(get_actor),
    conn=Depends(db.get_db),
) -> dict:
    project = get_project(conn, project_id)
    where, args = ["s.project_id = ?", "s.deleted_at IS NULL"], [project_id]
    if status:
        codes = [normalize_status(x) for x in status.split(",") if x.strip()]
        where.append(f"s.status IN ({','.join('?' * len(codes))})")
        args += codes
    if shot_type:
        types = [normalize_type(x) for x in shot_type.split(",") if x.strip()]
        where.append(f"s.shot_type IN ({','.join('?' * len(types))})")
        args += types
    if assignee:
        where.append("s.assignee = ? COLLATE NOCASE")
        args.append(assignee)
    if available:
        where.append("(s.claimed_by IS NULL OR s.claimed_until <= ? OR s.claimed_by = ?)")
        args += [db.now(), actor.name]
    rows = conn.execute(SHOT_SELECT + " WHERE " + " AND ".join(where) + " ORDER BY s.position", args).fetchall()
    if q:
        # Поиск в Python: LIKE в SQLite не умеет без учёта регистра для кириллицы.
        needle = q.casefold()
        rows = [r for r in rows if any(needle in (r[f] or "").casefold() for f in SEARCH_FIELDS)]
    items = shots_out(conn, rows, project_dir(project))
    return {"items": items, "count": len(items)}


@router.post(
    "/api/projects/{project_id}/shots", status_code=201,
    summary="Создать один шот или пачку (раскадровка)",
    description=(
        "Тело: {\"shots\": [...], \"on_conflict\": \"error|skip|update\"}, просто список шотов или один шот. "
        "Пачка создаётся целиком или не создаётся вовсе. on_conflict — что делать, если код уже есть: "
        "error (ошибка, по умолчанию), skip (пропустить), update (обновить поля). "
        "Агент создаёт шоты только в статусах draft или need_frames."
    ),
)
def create_shots(project_id: int, payload: Any = Body(..., examples=[BATCH_EXAMPLE]),
                 actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    batch = _parse_batch(payload)
    return _run_batch(conn, actor, project_id, batch, _validate_batch(actor, batch))


def _validate_batch(actor: Actor, batch: ShotBatch) -> list[dict]:
    """Проверяет и приводит поля всех шотов пачки. Ничего не пишет."""
    cleaned, seen = [], set()
    for i, item in enumerate(batch.shots):
        try:
            fields = clean_fields(item.model_dump(exclude_unset=True))
        except ApiError as e:
            e.message = f"Шот №{i + 1} в запросе: {e.message}"
            e.details["index"] = i
            raise
        code = fields.get("code")
        if code:
            if code.casefold() in seen:
                raise ApiError(400, "duplicate_code_in_request", f"Код {code} повторяется в запросе.",
                               "У каждого шота свой код.", index=i)
            seen.add(code.casefold())
        status = fields.get("status")
        if status and not actor.is_human and status not in ("draft", "need_frames"):
            raise ApiError(403, "forbidden_status_on_create",
                           f"Агент создаёт шоты только в статусах draft (Черновик) или need_frames "
                           f"(Нужны кадры), а не «{label(status)}».",
                           "Уберите status или поставьте draft / need_frames.", index=i)
        _check_tc_order(code or f"№{i + 1}", fields.get("tc_start"), fields.get("tc_end"))
        cleaned.append(fields)
    return cleaned


def _existing_by_code(conn, project_id: int) -> dict:
    return {r["code"].casefold(): r for r in conn.execute(
        SHOT_SELECT + " WHERE s.project_id = ? AND s.deleted_at IS NULL", (project_id,))}


def _run_batch(conn, actor: Actor, project_id: int, batch: ShotBatch, cleaned: list[dict]) -> dict:
    created, updated, skipped = [], [], []
    notes: list[str] = []
    with db.tx(conn):
        get_project(conn, project_id)
        existing = _existing_by_code(conn, project_id)
        conflicts = [f["code"] for f in cleaned if f.get("code") and f["code"].casefold() in existing]
        if conflicts and batch.on_conflict == "error":
            raise ApiError(409, "duplicate_code", f"Шоты с кодами {', '.join(conflicts)} уже есть в проекте.",
                           'Чтобы обновить их, передайте "on_conflict": "update"; пропустить — "skip".',
                           codes=conflicts)

        count = len(existing)
        for fields in cleaned:
            code = fields.get("code")
            if code and code.casefold() in existing:
                if batch.on_conflict == "skip":
                    skipped.append(code)
                    continue
                row = existing[code.casefold()]
                ensure_agent_can_write(actor, row)
                _apply_patch(conn, actor, row, fields, allow_status=True,
                             prompt_origin="import" if actor.is_human else None, notes=notes)
                updated.append(row["id"])
                continue

            code = code or _auto_code(conn, project_id)
            count += 1
            position = fields.pop("position", None)
            if position is None or position >= count:
                position = count
            else:
                conn.execute("UPDATE shots SET position = position + 1 WHERE project_id = ? "
                             "AND deleted_at IS NULL AND position >= ?", (project_id, position))
            qa = fields.pop("qa", None)
            ts = db.now()
            values = {k: v for k, v in fields.items() if k != "code"}
            cols = {**values, "project_id": project_id, "code": code, "position": position,
                    "status": values.get("status") or "draft", "qa": json.dumps(qa or {}, ensure_ascii=False),
                    "created_at": ts, "created_by": actor.name, "updated_at": ts, "updated_by": actor.name}
            cur = conn.execute(f"INSERT INTO shots ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                               tuple(cols.values()))
            snapshot = {k: _journal_value(k, v) for k, v in {**values, "code": code, "position": position}.items()
                        if v is not None}
            journal.log(conn, actor, "create", project_id=project_id, shot_id=cur.lastrowid, new=snapshot)
            for field in prompt_history.FIELD_STAGE:
                if values.get(field):
                    prompt_history.record_field(conn, actor, cur.lastrowid, field, values[field],
                                                origin="import" if actor.is_human else None)
            created.append(cur.lastrowid)
        if created:
            sync_approved(conn, project_id)  # вставка в середину сдвигает номера принятых

    def out(ids):
        return [shot_by_id_out(conn, i) for i in ids]

    result = {"created": out(created), "updated": out(updated), "skipped": skipped,
              "count": len(created), "updated_count": len(updated)}
    if notes:
        result["warnings"] = notes
    return result


@router.put("/api/projects/{project_id}/order", summary="Новый порядок шотов (администратор доски)")
def reorder_shots(project_id: int, body: OrderIn, actor: Actor = Depends(get_actor),
                  conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Менять порядок шотов",
                  "Порядок меняет владелец перетаскиванием строк. Новый шот можно вставить на место: "
                  "POST /api/projects/{id}/shots с полем position.")
    with db.tx(conn):
        project = get_project(conn, project_id)
        rows = conn.execute("SELECT id, code FROM shots WHERE project_id = ? AND deleted_at IS NULL "
                            "ORDER BY position", (project_id,)).fetchall()
        current = [r["id"] for r in rows]
        if len(set(body.shot_ids)) != len(body.shot_ids) or set(body.shot_ids) != set(current):
            raise ApiError(400, "order_mismatch", "Список шотов для нового порядка не совпадает с проектом.",
                           "Передайте id всех шотов проекта, каждый по одному разу.",
                           missing=sorted(set(current) - set(body.shot_ids)),
                           unknown=sorted(set(body.shot_ids) - set(current)))
        codes = {r["id"]: r["code"] for r in rows}
        if body.shot_ids != current:
            for i, sid in enumerate(body.shot_ids, 1):
                conn.execute("UPDATE shots SET position = ? WHERE id = ?", (i, sid))
            journal.log(conn, actor, "reorder", project_id=project_id,
                        old=[codes[i] for i in current], new=[codes[i] for i in body.shot_ids])
            sync_approved(conn, project_id)
    rows = conn.execute(SHOT_SELECT + " WHERE s.project_id = ? AND s.deleted_at IS NULL ORDER BY s.position",
                        (project_id,)).fetchall()
    return {"items": shots_out(conn, rows, project_dir(project)), "count": len(rows)}


@router.get("/api/shots/{shot_id}", summary="Шот целиком: поля, все версии файлов, комментарии")
def read_shot(shot_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    row = get_shot(conn, shot_id)
    proj = project_dir(get_project(conn, row["project_id"]))
    current = {row["first_frame_id"], row["last_frame_id"], row["clip_id"]}
    ids = [i for i in current if i]
    if ids:  # файлы, загруженные, когда ffprobe ещё не было
        media.backfill(conn, conn.execute(
            f"SELECT * FROM files WHERE id IN ({','.join('?' * len(ids))}) AND media IS NULL", ids).fetchall(), proj)
    out = shot_by_id_out(conn, shot_id)
    files = conn.execute("SELECT * FROM files WHERE shot_id = ? AND deleted_at IS NULL ORDER BY kind, version DESC",
                         (shot_id,)).fetchall()
    chain = chain_sources(conn, files)
    out["files"] = [file_out(f, proj, current=f["id"] in current, shot=row, chain=chain) for f in files]
    out["comments"] = [_comment_out(c) for c in conn.execute(
        "SELECT * FROM comments WHERE shot_id = ? ORDER BY id", (shot_id,))]
    out["allowed_statuses"] = _allowed_statuses(actor, row)
    return out


@router.patch("/api/shots/{shot_id}", summary="Изменить поля шота")
def patch_shot(shot_id: int, body: ShotPatch, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    data = body.model_dump(exclude_unset=True)
    if "status" in data:
        raise _use_status_endpoint(shot_id)
    if "position" in data:
        raise ApiError(400, "use_order_endpoint", "Порядок шотов меняет владелец перетаскиванием строк в таблице.",
                       "Новый шот можно вставить на место: POST /api/projects/{id}/shots с полем position.")
    fields = clean_fields(data)
    with db.tx(conn):
        row = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, row)
        notes: list[str] = []
        _apply_patch(conn, actor, row, fields, notes=notes)
    out = shot_by_id_out(conn, shot_id)
    if notes:
        out["warnings"] = notes
    return out


@router.delete("/api/shots/{shot_id}", summary="Удалить шот (только владелец; файлы остаются на диске)")
def delete_shot(shot_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Удалить шот",
                  "Агент не удаляет шоты и файлы — удаление только через интерфейс. "
                  "Если шот лишний, оставьте комментарий: POST /api/shots/{id}/comments.")
    with db.tx(conn):
        row = get_shot(conn, shot_id)
        conn.execute("UPDATE shots SET deleted_at = ?, updated_by = ? WHERE id = ?", (db.now(), actor.name, shot_id))
        _renumber(conn, row["project_id"])
        journal.log(conn, actor, "delete", project_id=row["project_id"], shot_id=shot_id,
                    old={"code": row["code"], "position": row["position"]})
        sync_approved(conn, row["project_id"])
    return {"deleted": True, "id": shot_id, "code": row["code"]}


@router.post("/api/shots/{shot_id}/claim",
             summary=f"Взять шот в работу (блокирует от других агентов на {settings.claim_minutes} мин)")
def claim_shot(shot_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    with db.tx(conn):
        row = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, row)
        until = db.now_plus(settings.claim_minutes)
        conn.execute("UPDATE shots SET claimed_by = ?, claimed_until = ? WHERE id = ?", (actor.name, until, shot_id))
        journal.log(conn, actor, "claim", project_id=row["project_id"], shot_id=shot_id, new={"until": until})
    return {"shot_id": shot_id, "code": row["code"], "claimed_by": actor.name, "claimed_until": until,
            "minutes": settings.claim_minutes,
            "note": "Повторный claim продлевает блокировку. Сдача работы (frames_ready / video_ready) снимает её."}


@router.post("/api/shots/{shot_id}/release", summary="Освободить шот")
def release_shot(shot_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    with db.tx(conn):
        row = get_shot(conn, shot_id)
        claim = active_claim(row)
        if not claim:
            return {"shot_id": shot_id, "released": False, "note": "Шот и так свободен."}
        if claim[0] != actor.name and not actor.is_human:
            raise claimed_error(row, claim)
        conn.execute("UPDATE shots SET claimed_by = NULL, claimed_until = NULL WHERE id = ?", (shot_id,))
        journal.log(conn, actor, "release", project_id=row["project_id"], shot_id=shot_id, old={"claimed_by": claim[0]})
    return {"shot_id": shot_id, "released": True}


@router.post(
    "/api/shots/{shot_id}/status", summary="Сменить статус (с проверкой допустимых переходов)",
    description=(
        "Агент: draft→need_frames→frames_ready, need_video→video_ready, frames_ready/video_ready→rework "
        "(с comment), rework→frames_ready или video_ready (смотря что переделывается). "
        "«Нужно видео» (need_video) и «Принято» (accepted) ставит только владелец."
    ),
)
def change_status(shot_id: int, body: StatusChange, actor: Actor = Depends(get_actor),
                  conn=Depends(db.get_db)) -> dict:
    target = normalize_status(body.status)
    comment = (body.comment or "").strip() or None
    warnings = []
    with db.tx(conn):
        row = get_shot(conn, shot_id)
        changed = target != row["status"]
        if changed:
            claim = active_claim(row)
            if not actor.is_human and claim and claim[0] != actor.name:
                raise claimed_error(row, claim)
            rework_target = check_transition(actor, row, target, comment, body.rework_target)

            sets: dict[str, Any] = {"status": target, "updated_at": db.now(), "updated_by": actor.name}
            if target == "rework":
                sets.update(rework_target=rework_target, rework_comment=comment)
            elif row["status"] == "rework":
                sets["rework_target"] = None
            if not actor.is_human and target in ("frames_ready", "video_ready") and claim and claim[0] == actor.name:
                sets.update(claimed_by=None, claimed_until=None)  # работа сдана — шот свободен
            conn.execute(f"UPDATE shots SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                         (*sets.values(), shot_id))
            journal.log(conn, actor, "status", project_id=row["project_id"], shot_id=shot_id, field="status",
                        old=row["status"], new=target)
            if comment:
                _insert_comment(conn, actor, row, "rework" if target == "rework" else "comment", comment, None)
            if target == "accepted" or row["status"] == "accepted":
                sync_approved(conn, row["project_id"])
            if target == "accepted" and not row["clip_id"]:
                warnings.append("У шота нет видео — в approved\\ ничего не положено.")
    out = shot_by_id_out(conn, shot_id)
    out["changed"] = changed
    out["warnings"] = warnings
    return out


@router.post("/p/{project_id}/shot-status", include_in_schema=False)
def bulk_status(project_id: int, body: BulkStatusIn, actor: Actor = Depends(get_actor),
                conn: sqlite3.Connection = Depends(db.get_db)) -> dict:
    require_human(actor, "Массовая смена статуса шотов")
    target = normalize_status(body.status)
    with rollback_approved() as remember, db.tx(conn):
        project = get_project(conn, project_id)
        selected = get_selected_shots(conn, project_id, body.shot_ids)
        ts = db.now()
        approved_ids = set()
        for shot in selected:
            previous = shot["status"]
            if previous == target:
                continue
            conn.execute("UPDATE shots SET status = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                         (target, ts, actor.name, shot["id"]))
            journal.log(conn, actor, "status", project_id=project_id, shot_id=shot["id"], field="status",
                        old=previous, new=target)
            if target == "accepted" or previous == "accepted":
                approved_ids.add(shot["id"])
        if approved_ids:
            sync_approved(conn, project_id, shot_ids=approved_ids, before_write=remember)
        root = project_dir(project)
        items = [
            {
                "id": row["id"], "status": row["status"], "status_label": label(row["status"]),
                "updated_at": row["updated_at"], "updated_by": row["updated_by"],
                "approved_path": str(root / row["approved_path"]) if row["approved_path"] else None,
            }
            for row in get_selected_shots(conn, project_id, body.shot_ids)
        ]
    return {"items": items}


def _comment_out(c: sqlite3.Row) -> dict:
    return {"id": c["id"], "shot_id": c["shot_id"], "author": c["author"], "kind": c["kind"], "text": c["text"],
            "qa": json.loads(c["qa"]) if c["qa"] else None, "created_at": c["created_at"]}


def _insert_comment(conn, actor: Actor, row, kind: str, text: str | None, qa: dict | None) -> int:
    cur = conn.execute("INSERT INTO comments (shot_id, author, kind, text, qa, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (row["id"], actor.name, kind, text,
                        json.dumps(qa, ensure_ascii=False) if qa else None, db.now()))
    journal.log(conn, actor, "comment", project_id=row["project_id"], shot_id=row["id"], field=kind,
                new={"text": text, "qa": qa} if qa else {"text": text})
    return cur.lastrowid


@router.post("/api/shots/{shot_id}/comments", status_code=201, summary="Оставить комментарий или отчёт QA")
def add_comment(shot_id: int, body: CommentIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    text = (body.text or "").strip() or None
    if actor.role == "comment" and body.qa is not None:
        raise ApiError(403, "agent_permission_denied", "Для отчёта QA нужен уровень generate.", required="generate")
    qa = normalize_qa(body.qa) if body.qa is not None else None
    if not text and not qa:
        raise ApiError(400, "empty_comment", "Комментарий пуст.",
                       'Передайте text и/или qa, например {"text": "пальцы ок", "qa": {"fingers": true}}.')
    with db.tx(conn):
        row = get_shot(conn, shot_id)
        comment_id = _insert_comment(conn, actor, row, "qa" if qa else "comment", text, qa)
        if qa:
            merged = json.dumps({**json.loads(row["qa"] or "{}"), **qa}, ensure_ascii=False)
            if merged != row["qa"]:
                conn.execute("UPDATE shots SET qa = ?, updated_at = ?, updated_by = ? WHERE id = ?",
                             (merged, db.now(), actor.name, shot_id))
                journal.log(conn, actor, "update", project_id=row["project_id"], shot_id=shot_id, field="qa",
                            old=json.loads(row["qa"] or "{}"), new=json.loads(merged))
    return _comment_out(conn.execute("SELECT * FROM comments WHERE id = ?", (comment_id,)).fetchone())


@router.get("/api/shots/{shot_id}/comments", summary="Комментарии и отчёты QA шота")
def list_comments(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    get_shot(conn, shot_id)
    items = [_comment_out(c) for c in conn.execute("SELECT * FROM comments WHERE shot_id = ? ORDER BY id", (shot_id,))]
    return {"items": items, "count": len(items)}

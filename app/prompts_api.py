"""API промтов: пакет, генерация на доске, запись агента, история, выбор версии, вложения."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from . import db, journal, llm, prompt_builder, prompt_editor, prompt_history
from .auth import Actor, get_actor, require_board_admin, require_human
from .errors import KNOWN_FIELDS, ApiError, not_found
from .inputs import project_path
from .repo import (
    FILE_COLS, SHOT_SELECT, chain_sources, ensure_agent_can_write, file_stale, get_project, get_shot, load_files, project_dir,
)

BOARD_AUTHOR = "доска-LLM"
Stage = Literal["first", "last", "video_fl", "video_f", "loop", "rework"]
BaseStage = Literal["first", "last", "video", "video_fl", "video_f", "loop", "rework"]


class GenerateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["first", "last", "video_fl", "video_f", "loop", "rework", "simplify"]
    base: BaseStage | None = None  # для simplify: какой этап упростить
    target: Literal["first", "last"] = "first"  # для rework: какой кадр исправить


class PromptIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: BaseStage
    text: str = Field(min_length=1, max_length=8000)
    input_hash: str | None = None  # из пакета; агенту обязателен
    simplify: bool = False  # текст — упрощённая версия текущего промта этапа
    target: Literal["first", "last"] = "first"


class RewriteIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    stage: BaseStage
    version_id: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=8000)
    edit_request: str = Field(min_length=1, max_length=4000)
    target: Literal["first", "last"] = "first"


class AttachmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    file_id: int | None = None
    path: str | None = None
    role: str = Field(min_length=1, max_length=120)


class AttachmentsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stage: Literal["first", "last", "rework"]
    items: list[AttachmentIn] | None = Field(None, min_length=1, max_length=20)  # null — снова собирать автоматически


KNOWN_FIELDS.update(GenerateIn.model_fields, PromptIn.model_fields, RewriteIn.model_fields,
                    AttachmentIn.model_fields, AttachmentsIn.model_fields)

router = APIRouter(tags=["Промты"])


def _simplify_package(conn: sqlite3.Connection, shot: sqlite3.Row, stage: str | None) -> dict:
    if not stage:
        raise ApiError(400, "base_required", "Не указано, какой промт упростить.", "Передайте base, например first.")
    base = prompt_history.current_version(conn, shot["id"], stage)
    if base is None:
        raise ApiError(409, "no_prompt", "У этого этапа ещё нет промта — упрощать нечего.", "Сначала соберите промт.")
    return prompt_builder.build_simplify(conn, shot, base)


def _source(conn: sqlite3.Connection, shot: sqlite3.Row) -> str:
    """Паспорта проекта целиком — чтобы заметить в промте ярлыки, которых в них нет."""
    return get_project(conn, shot["project_id"])["characters"] or ""


def _meta(package: dict, **extra) -> dict:
    inputs = package["inputs"]
    return {"plan_version": package["plan_version"], "templates": json.dumps(package["templates"]),
            "inputs": json.dumps(inputs, ensure_ascii=False) if inputs else None,
            "input_hash": prompt_builder.digest(inputs) if inputs else None,
            "attachments": json.dumps(package["attachments"], ensure_ascii=False), **extra}


def _version_out(conn: sqlite3.Connection, shot: sqlite3.Row, row: sqlite3.Row) -> dict:
    out = prompt_history.version_out(row)
    out["stale"] = prompt_builder.stale(conn, shot, row) if row["is_current"] or row["proposed"] else None
    return out


def _saved(conn: sqlite3.Connection, shot_id: int, version_id: int, current: bool, warnings: list[str]) -> dict:
    shot = get_shot(conn, shot_id)
    row = conn.execute("SELECT * FROM prompt_versions WHERE id = ?", (version_id,)).fetchone()
    out = _version_out(conn, shot, row)
    out["in_shot_field"] = current and prompt_history.feeds_field(conn, shot_id, row["stage"]) is not None
    if not current:
        warnings = ["Текущий промт поправил владелец: новая версия сохранена рядом и текущей не стала.", *warnings]
    out["warnings"] = warnings
    return out


@router.get("/api/shots/{shot_id}/prompt-package", summary="Пакет промта: инструкция, данные, каркас, вложения",
            description="instruction — системная инструкция, message — готовый запрос к модели; context, skeleton и "
                        "attachments — то же по частям. input_hash передайте при записи промта.")
def prompt_package(shot_id: int, stage: Literal["first", "last", "video_fl", "video_f", "loop", "rework", "simplify"],
                   base: BaseStage | None = Query(None, description="Для simplify: какой этап упростить"),
                   target: Literal["first", "last"] = Query("first", description="Для rework: какой кадр исправить"),
                   _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    return _simplify_package(conn, shot, base) if stage == "simplify" else prompt_builder.build(conn, shot, stage, target=target)


@router.get("/api/shots/{shot_id}/prompts", summary="Промты шота: все версии по этапам, новые сверху")
def list_prompts(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    rows = conn.execute("SELECT * FROM prompt_versions WHERE shot_id = ? ORDER BY id DESC", (shot_id,)).fetchall()
    items = [_version_out(conn, shot, r) for r in rows]
    return {"items": items, "count": len(items),
            "video_stage": prompt_history.field_stage(conn, shot_id, "prompt_video"),
            "proposed": sum(1 for v in items if v["proposed"])}


@router.get("/api/projects/{project_id}/stale", summary="Что устарело в проекте: промты и файлы",
            description="Промты — собранные сборщиком, у которых изменились данные. Файлы — последний кадр, видео и первые кадры "
                        "из цепочки, сделанные до замены первого кадра или видео-источника. Ничего не удаляется.")
def project_stale(project_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    project = get_project(conn, project_id)
    shots = {r["id"]: r for r in conn.execute(SHOT_SELECT + " WHERE s.project_id = ? AND s.deleted_at IS NULL", (project_id,))}
    files = load_files(conn, list(shots.values()))
    chain = chain_sources(conn, files.values())
    found: dict[int, dict] = {}

    def entry(shot) -> dict:
        return found.setdefault(shot["id"], {"shot_id": shot["id"], "code": shot["code"], "prompts": [], "files": []})

    for v in conn.execute(
            "SELECT v.* FROM prompt_versions v JOIN shots s ON s.id = v.shot_id WHERE s.project_id = ? AND s.deleted_at IS NULL "
            "AND v.is_current = 1 AND v.inputs IS NOT NULL", (project_id,)).fetchall():
        state = prompt_builder.stale(conn, shots[v["shot_id"]], v)
        if state and state["stale"]:
            entry(shots[v["shot_id"]])["prompts"].append(
                {"stage": v["stage"], "stage_label": prompt_history.STAGES[v["stage"]][1], "changed": state["changed"]})
    for shot in shots.values():
        for kind, col in FILE_COLS.items():
            if row := files.get(shot[col]):
                state = file_stale(row, shot, chain)
                if state["stale"]:
                    entry(shot)["files"].append({"kind": kind, "reason": state["stale_reason"], "file_id": row["id"]})
    items = sorted(found.values(), key=lambda x: shots[x["shot_id"]]["position"])
    return {"project_id": project["id"], "items": items, "count": len(items)}


@router.post("/api/shots/{shot_id}/prompts/generate", status_code=201,
             summary="Собрать промт моделью доски и сохранить новой версией",
             description="stage: first, last, video_fl, video_f, loop, rework (правка по комментарию) или simplify "
                         "(упростить промт этапа base). Статус шота не меняется. Ручную правку владельца новая версия "
                         "не заменяет — сохраняется рядом.")
def generate_prompt(shot_id: int, body: GenerateIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    ensure_agent_can_write(actor, shot)
    simplify = body.stage == "simplify"
    package = _simplify_package(conn, shot, body.base) if simplify else prompt_builder.build(
        conn, shot, body.stage, target=body.target)
    stage = package["stage"]
    images = [] if simplify or not llm.settings.llm_vision else prompt_builder.frame_image(conn, shot, stage)
    reply = llm.complete(conn, actor, purpose=f"prompt:{body.stage}", shot_id=shot_id, system=package["instruction"],
                         user=package["message"], images=images)
    text = prompt_builder.settle(prompt_builder.tidy(reply.text), stage)
    if not text:
        raise ApiError(424, "llm_bad_answer", "Модель вернула пустой промт.", "Повторите запрос.")
    with db.tx(conn):
        shot = get_shot(conn, shot_id)  # пока модель думала, шот могли принять или взять в работу
        ensure_agent_can_write(actor, shot)
        version_id, current = prompt_history.save_version(
            conn, actor, shot, stage, text, origin="simplify" if simplify else "generated", author=BOARD_AUTHOR,
            author_kind="llm", **_meta(package, model=reply.model, cost_usd=reply.cost_usd))
    out = _saved(conn, shot_id, version_id, current, prompt_builder.check(text, stage, package["attachments"], _source(conn, shot))
                 + package["warnings"])
    out.update(tokens_in=reply.tokens_in, tokens_out=reply.tokens_out)
    return out


@router.post("/api/shots/{shot_id}/prompts", status_code=201, summary="Сохранить свой промт (агент — по пакету)",
             description="Автор — владелец ключа. Агент передаёт input_hash из пакета: если данные с тех пор изменились, "
                         "ответ 409 package_outdated. Ручную правку владельца запись агента не заменяет — сохраняется рядом.")
def save_prompt(shot_id: int, body: PromptIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    with db.tx(conn):
        shot = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, shot)
        package = None
        if body.input_hash or not actor.is_human:
            if not body.simplify and body.stage not in prompt_builder.BUILD_STAGES:
                raise ApiError(400, "invalid_stage", f"Этап «{body.stage}» сборщиком не собирается.",
                               "Допустимо: " + ", ".join(prompt_builder.BUILD_STAGES) + ".")
            package = _simplify_package(conn, shot, body.stage) if body.simplify else prompt_builder.build(
                conn, shot, body.stage, target=body.target)
            if body.input_hash != package["input_hash"]:
                raise ApiError(409, "package_outdated" if body.input_hash else "input_hash_required",
                               "Данные проекта изменились после того, как вы взяли пакет." if body.input_hash
                               else "Не передан input_hash — непонятно, по каким данным написан промт.",
                               f"Возьмите пакет заново: GET /api/shots/{shot_id}/prompt-package?stage=… и передайте его input_hash.")
        text = prompt_builder.tidy(body.text) if not actor.is_human else body.text.strip()
        if not text:
            raise ApiError(400, "empty_prompt", "Промт пустой.", "Передайте текст в поле text.")
        origin = "manual" if actor.is_human else "simplify" if body.simplify else "agent"
        version_id, current = prompt_history.save_version(
            conn, actor, shot, body.stage, text, origin=origin, author=actor.name, author_kind=actor.kind,
            **(_meta(package) if package else {}))
    warnings = (prompt_builder.check(text, body.stage, package["attachments"], _source(conn, shot)) + package["warnings"]
                if package else [])
    return _saved(conn, shot_id, version_id, current, warnings)


def _check_rewrite_version(conn: sqlite3.Connection, shot_id: int, body: RewriteIn) -> None:
    version = prompt_history.current_version(conn, shot_id, body.stage)
    if not version or not (version["text"] or "").strip():
        raise ApiError(409, "no_prompt", "У этого блока ещё нет промта. Сначала сохраните текст.")
    if version["id"] != body.version_id:
        raise ApiError(409, "prompt_changed", "Промт изменился в другой вкладке. Откройте его текущую версию.")


@router.post("/api/shots/{shot_id}/prompts/rewrite", status_code=201, include_in_schema=False)
async def rewrite_prompt(shot_id: int, body: RewriteIn, request: Request,
                         actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_human(actor, "Переписать промт с ИИ")
    shot = get_shot(conn, shot_id)
    _check_rewrite_version(conn, shot_id, body)
    payload = prompt_builder.rewrite_context(conn, shot, body.stage, body.target)
    reply = await prompt_editor.rewrite({**payload, "current_prompt": body.text, "edit_request": body.edit_request},
                                       actor=actor, shot_id=shot_id)
    if await request.is_disconnected():
        raise ApiError(408, "prompt_edit_cancelled", "Вкладка перестала ждать ответ ИИ-правки.")
    with db.tx(conn):
        shot = get_shot(conn, shot_id)
        _check_rewrite_version(conn, shot_id, body)
        version_id, current = prompt_history.save_version(
            conn, actor, shot, body.stage, reply["text"], origin="ai_edit", author=actor.name,
            author_kind=actor.kind, edit_request=body.edit_request, note=reply["note"], model=reply["model"],
            cost_usd=reply.get("cost_usd"),
        )
    return _saved(conn, shot_id, version_id, current, [])


@router.post("/api/prompts/{version_id}/make-current", summary="Сделать версию промта текущей (администратор доски)")
def make_current(version_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Выбрать текущую версию промта")
    with db.tx(conn):
        row = conn.execute("SELECT * FROM prompt_versions WHERE id = ?", (version_id,)).fetchone()
        if row is None:
            raise not_found("Версия промта", version_id, "История: GET /api/shots/{id}/prompts.")
        shot = get_shot(conn, row["shot_id"])
        prompt_history.make_current(conn, actor, shot, row)
    return _saved(conn, row["shot_id"], version_id, True, [])


# ── Вложения ──────────────────────────────────────────────────

@router.get("/api/shots/{shot_id}/attachments", summary="Вложения этапа: номер, файл, роль")
def read_attachments(shot_id: int, stage: Stage, target: Literal["first", "last"] = "first",
                     _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    package = prompt_builder.build(conn, get_shot(conn, shot_id), stage, target=target)
    return {"shot_id": shot_id, "stage": stage, "source": package["attachments_source"], "items": package["attachments"]}


@router.put("/api/shots/{shot_id}/attachments", summary="Задать вложения этапа вручную (items: null — снова автоматически)",
            description="Для last и rework картинка 1 — всегда кадр шота, список начинается со второй.")
def save_attachments(shot_id: int, body: AttachmentsIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    with db.tx(conn):
        shot = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, shot)
        root = project_dir(get_project(conn, shot["project_id"]))
        rows = []
        for n, item in enumerate(body.items or [], 1):
            if bool(item.file_id) == bool(item.path):
                raise ApiError(400, "source_required", f"Вложение {n}: укажите одно из двух — file_id или path.")
            path = project_path(root, item.path, f"items.{n - 1}.path")
            if item.file_id and not conn.execute(
                    "SELECT 1 FROM files f JOIN shots s ON s.id = f.shot_id WHERE f.id = ? AND s.project_id = ? "
                    "AND f.deleted_at IS NULL", (item.file_id, shot["project_id"])).fetchone():
                raise not_found("Файл", item.file_id, "Подойдёт файл любого шота этого проекта.")
            rows.append((shot_id, body.stage, n, item.file_id, path, item.role.strip(), db.now(), actor.name))
        conn.execute("DELETE FROM shot_attachments WHERE shot_id = ? AND stage = ?", (shot_id, body.stage))
        conn.executemany("INSERT INTO shot_attachments (shot_id, stage, number, file_id, path, role, created_at, created_by) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        journal.log(conn, actor, "attachments", project_id=shot["project_id"], shot_id=shot_id, field=body.stage,
                    new={"count": len(rows)} if rows else {"auto": True})
    return read_attachments(shot_id, body.stage, "first", actor, conn)

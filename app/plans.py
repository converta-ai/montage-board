"""План шота — промежуточный слой между сценарием и промтами. Каждая запись — новая версия."""

from __future__ import annotations

import json
import re
import sqlite3
import zipfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import db, journal, llm, templates, tools
from .auth import Actor, get_actor
from .errors import KNOWN_FIELDS, ApiError
from .repo import ensure_agent_can_write, get_project, get_shot, project_dir

FRAME_MODES = {"first": "только первый", "first_last": "первый + последний", "loop": "луп", "chain": "цепочка"}
TEXT_KEYS = ("framing", "start", "action", "final", "camera", "on_screen_text", "speech", "avatar", "voice_span")
NEIGHBOURS = 3
SCRIPT_LIMIT = 12000
FIXED_CAMERA = "фиксированная"
# Движение камеры в описании шота. Нет ни одного слова — камера остаётся фиксированной.
CAMERA_MOVE_RE = re.compile(
    r"камер|наезд|отъезд|панорам|обл[её]т|прол[её]т|зум|трекинг|долли|сопровожда|"
    r"\b(?:camera|pan(?:s|ning)?|tilts?|dolly|zoom|tracking|crane|orbit|push[- ]?in|pull[- ]?(?:back|out)|handheld)\b", re.I)
OMITTED_RE = re.compile(r"^(?:опущен[оаы]?|пропущен[оаы]?)\s*[:—–-]\s*", re.I)
FIXED_RE = re.compile(r"^(?:фиксир|статич|неподвиж|locked|static|камера фиксир|камера неподвиж)", re.I)
DOCX_LIMIT = 5 * 1024**2


class PlanCharacter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    look: str | None = None


class Plan(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    characters: list[PlanCharacter] = Field([], max_length=12)
    preset: str | None = None
    framing: str | None = Field(None, max_length=2000)
    start: str | None = Field(None, max_length=2000)
    action: str | None = Field(None, max_length=2000)
    final: str | None = Field(None, max_length=2000)
    camera: str | None = Field(None, max_length=1000)
    frame_mode: Literal["first", "first_last", "loop", "chain"] = "first"
    chain_from: int | None = None  # id шота, из видео которого берётся последний кадр
    chain_with_last: bool = False  # цепочка: видео по первому и последнему кадру
    image_tool: str | None = None
    video_tool: str | None = None
    on_screen_text: str | None = Field(None, max_length=1000)
    speech: str | None = Field(None, max_length=2000)
    avatar: str | None = Field(None, max_length=200)
    voice_span: str | None = Field(None, max_length=200)
    assumptions: list[str] = Field([], max_length=20)


class PlanIn(Plan):
    base_version: int | None = None  # версия плана, с которой работали


KNOWN_FIELDS.update(PlanIn.model_fields, PlanCharacter.model_fields)


# ── Чтение ────────────────────────────────────────────────────

def current_row(conn: sqlite3.Connection, shot_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM shot_plans WHERE shot_id = ? ORDER BY version DESC LIMIT 1", (shot_id,)).fetchone()


def current_plan(conn: sqlite3.Connection, shot_id: int) -> dict | None:
    row = current_row(conn, shot_id)
    return json.loads(row["data"]) if row else None


def active_video_stage(plan: dict | None) -> str | None:
    """Какой видеопромт главный (лежит в prompt_video) при этом режиме кадров."""
    if not plan:
        return None
    mode = plan["frame_mode"]
    if mode == "chain":
        return "video_fl" if plan["chain_with_last"] else "video_f"
    return {"first": "video_f", "first_last": "video_fl", "loop": "loop"}[mode]


def characters_of(project: sqlite3.Row) -> dict[str, dict]:
    return {c["id"]: c for c in json.loads(project["characters"] or "[]")}


def presets_of(project: sqlite3.Row) -> dict[str, dict]:
    return {p["id"]: p for p in json.loads(project["style_presets"] or "[]")}


# ── Проверка ──────────────────────────────────────────────────

def clean_plan(conn: sqlite3.Connection, project: sqlite3.Row, shot: sqlite3.Row, data: dict, *,
               strict: bool = True) -> tuple[dict, list[str]]:
    """Приводит план к каноничному виду. strict — ссылка в никуда это ошибка, иначе — убрать и предупредить."""
    warnings: list[str] = []

    def bad(message: str, **details):
        if strict:
            raise ApiError(400, "invalid_plan", message, "Паспорта и пресеты: GET /api/projects/{id}, инструменты: GET /api/tools.",
                           **details)
        warnings.append(message)

    chars, presets = characters_of(project), presets_of(project)
    out: dict = {"characters": []}
    for item in data.get("characters") or []:
        cid, look = item.get("id"), item.get("look") or None
        if cid not in chars:
            bad(f"Персонажа «{cid}» нет в паспортах.", allowed=list(chars))
            continue
        looks = {x["id"] for x in chars[cid].get("looks") or []}
        if look and look not in looks:
            bad(f"Образа «{look}» нет у персонажа «{chars[cid]['name']}».", allowed=sorted(looks))
            look = None
        if cid not in {c["id"] for c in out["characters"]}:
            out["characters"].append({"id": cid, "look": look})

    out["preset"] = data.get("preset") or None
    if out["preset"] and out["preset"] not in presets:
        bad(f"Пресета «{out['preset']}» нет в паспорте видео.", allowed=list(presets))
        out["preset"] = None
    for key in TEXT_KEYS:
        out[key] = (data.get(key) or "").strip() or None

    out["frame_mode"] = data.get("frame_mode") or "first"
    if out["frame_mode"] not in FRAME_MODES:
        bad(f"Режима кадров «{out['frame_mode']}» нет.", allowed=list(FRAME_MODES))
        out["frame_mode"] = "first"
    out["chain_from"], out["chain_with_last"] = None, False
    if out["frame_mode"] == "chain":
        source = data.get("chain_from")
        row = conn.execute("SELECT id FROM shots WHERE id = ? AND project_id = ? AND deleted_at IS NULL AND id != ?",
                           (source, shot["project_id"], shot["id"])).fetchone() if source else None
        if row is None:
            bad("Для цепочки нужен другой шот этого проекта в chain_from.")
            out["frame_mode"] = "first"
        else:
            out["chain_from"], out["chain_with_last"] = row["id"], bool(data.get("chain_with_last"))

    for key, kinds in (("image_tool", ("image",)), ("video_tool", ("video", "avatar"))):
        code = data.get(key) or None
        tool = tools.by_code(conn, code)
        if code and (tool is None or tool["kind"] not in kinds):
            bad(f"Инструмент «{code}» не подходит для поля {key}.")
            code = None
        out[key] = tool["code"] if code else None
    out["assumptions"] = [a for a in (str(x).strip() for x in data.get("assumptions") or []) if a][:20]
    return out, warnings


# ── Предупреждения ────────────────────────────────────────────

def project_warnings(project: sqlite3.Row) -> list[str]:
    out = []
    if not (project["script_text"] or project["script_file"]):
        out.append("Сценарий целиком не заполнен — контекст взят из соседних шотов таблицы.")
    if not json.loads(project["rules"] or "[]"):
        out.append("Правила и правки клиента не заполнены.")
    if not project["format_aspect"]:
        out.append("В шапке не указан «Формат» (пропорции кадра).")
    return out


def tool_warnings(conn: sqlite3.Connection, plan: dict, shot: sqlite3.Row, refs_count: int | None = None) -> list[str]:
    """Чего выбранный инструмент не умеет или что про него не проверено."""
    out = []
    image, video = tools.by_code(conn, plan["image_tool"]), tools.by_code(conn, plan["video_tool"])

    def need(tool: dict, flag: str, what: str) -> None:
        if tool[flag] is False:
            out.append(f"{tool['name']} не поддерживает: {what}.")
        elif tool[flag] is None:
            out.append(f"{tool['name']}: не проверено — {what}.")

    for tool, label in ((image, "картинки"), (video, "видео")):
        if tool is None:
            out.append(f"Инструмент {label} не выбран.")
        elif tool["deleted"]:
            out.append(f"Инструмент «{tool['name']}» убран из реестра.")
    if image and refs_count:
        if image["max_refs"] is None:
            out.append(f"{image['name']}: не проверено — сколько референсов принимает (в списке {refs_count}).")
        elif refs_count > image["max_refs"]:
            out.append(f"{image['name']} принимает референсов: {image['max_refs']}, в списке {refs_count}.")
    if video and video["kind"] == "avatar":
        if not plan["avatar"]:
            out.append("Для аватара не указан сам аватар.")
        if not plan["voice_span"]:
            out.append("Для аватара не указан отрезок озвучки.")
    elif video:
        need(video, "first_frame", "первый кадр")
        if active_video_stage(plan) in ("video_fl", "loop"):
            mode = "луп" if plan["frame_mode"] == "loop" else "первый + последний"
            need(video, "last_frame", f"последний кадр (нужен для режима «{mode}»)")
        if plan["speech"]:
            need(video, "audio", "звук (нужен для реплики)")
        length = shot["tc_end"] - shot["tc_start"] if shot["tc_start"] is not None and shot["tc_end"] is not None else None
        if video["duration_mode"] is None:
            out.append(f"{video['name']}: не проверено — как задаётся длительность.")
        elif video["duration_mode"] == "fixed" and video["duration_fixed"] and length:
            fixed = video["duration_fixed"]
            if fixed < length:
                out.append(f"{video['name']} делает {fixed:g} с, а шот {length:g} с — не хватит.")
            elif fixed > length:
                out.append(f"{video['name']} делает {fixed:g} с, шот {length:g} с — лишнее режем на монтаже.")
    return out


def passport_warnings(project: sqlite3.Row, plan: dict) -> list[str]:
    chars, presets, out = characters_of(project), presets_of(project), []
    for item in plan["characters"]:
        c = chars.get(item["id"])
        if c is None:
            out.append(f"Персонажа «{item['id']}» из плана больше нет в паспортах.")
            continue
        if c.get("draft"):
            out.append(f"Паспорт «{c['name']}» — черновик.")
        if any(r not in (c.get("ref_roles") or {}) for r in c.get("refs") or []):
            out.append(f"Паспорт «{c['name']}»: у референсов не указаны роли.")
        if item["look"] and item["look"] not in {x["id"] for x in c.get("looks") or []}:
            out.append(f"Образа «{item['look']}» у персонажа «{c['name']}» больше нет.")
    if plan["preset"] and plan["preset"] not in presets:
        out.append(f"Пресета «{plan['preset']}» больше нет в паспорте видео.")
    return out


def frame_warnings(conn: sqlite3.Connection, shot: sqlite3.Row) -> list[str]:
    """Кадр уже есть, а модель его не видит: совпадает ли старт с кадром, решает человек."""
    if shot["first_frame_id"] and not llm.settings.llm_vision:
        return ["Старт не сверен с кадром — проверь руками."]
    return []


def settle_camera(camera: str | None, shot: sqlite3.Row) -> tuple[str, str | None]:
    """Движение камеры — только если оно есть в строке шота. (камера, предупреждение)."""
    text = (camera or "").strip()
    if not text or FIXED_RE.match(text):
        return FIXED_CAMERA, None
    if CAMERA_MOVE_RE.search(" ".join(shot[k] or "" for k in ("scene", "description"))):
        return text, None
    return FIXED_CAMERA, f"Модель предложила движение камеры «{text}», в сценарии шота его нет — камера фиксированная."


def plan_out(conn: sqlite3.Connection, shot: sqlite3.Row) -> dict:
    project = get_project(conn, shot["project_id"])
    row = current_row(conn, shot["id"])
    plan = json.loads(row["data"]) if row else None
    warnings = project_warnings(project)
    if plan:
        warnings += passport_warnings(project, plan) + frame_warnings(conn, shot) + tool_warnings(conn, plan, shot)
    return {
        "shot_id": shot["id"], "code": shot["code"], "version": row["version"] if row else 0, "plan": plan,
        "video_stage": active_video_stage(plan), "author": row["author"] if row else None,
        "author_kind": row["author_kind"] if row else None, "created_at": row["created_at"] if row else None,
        "warnings": warnings,
    }


# ── Сценарий для черновика ────────────────────────────────────

def _docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        info = z.getinfo("word/document.xml")
        if info.file_size > DOCX_LIMIT:
            return ""
        xml = z.read(info).decode("utf-8", "replace")
    xml = re.sub(r"</w:p>", "\n", xml)
    text = re.sub(r"<[^>]+>", "", xml)
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'"), ("&amp;", "&")):
        text = text.replace(a, b)
    return text


def script_of(project: sqlite3.Row) -> tuple[str, str | None]:
    """(текст сценария, предупреждение). Файл читается, если это txt, md или docx."""
    if project["script_text"]:
        return project["script_text"], None
    if not project["script_file"]:
        return "", None
    path = project_dir(project) / project["script_file"]
    try:
        if path.suffix.lower() in (".txt", ".md") and path.stat().st_size <= DOCX_LIMIT:
            return path.read_text(encoding="utf-8", errors="replace"), None
        if path.suffix.lower() == ".docx":
            return _docx_text(path), None
    except (OSError, KeyError, zipfile.BadZipFile):
        pass
    return "", f"Файл сценария {path.name} доска не читает — вставьте текст в «Сценарий целиком»."


def scenario(conn: sqlite3.Connection, project: sqlite3.Row, shot: sqlite3.Row) -> tuple[dict, list[str]]:
    rows = conn.execute("SELECT * FROM shots WHERE project_id = ? AND deleted_at IS NULL ORDER BY position",
                        (project["id"],)).fetchall()
    at = next(i for i, r in enumerate(rows) if r["id"] == shot["id"])

    def brief(r) -> dict:
        return {"code": r["code"], "scene": r["scene"], "in_frame": r["description"], "voice_over": r["voiceover_text"]}

    length = shot["tc_end"] - shot["tc_start"] if shot["tc_start"] is not None and shot["tc_end"] is not None else None
    text, note = script_of(project)
    data = {
        "shot": {**brief(shot), "duration_sec": round(length, 2) if length is not None else None},
        "shots_before": [brief(r) for r in rows[max(0, at - NEIGHBOURS):at]],
        "shots_after": [brief(r) for r in rows[at + 1:at + 1 + NEIGHBOURS]],
        "script": text[:SCRIPT_LIMIT] or None,
    }
    warnings = [note] if note else []
    if len(text) > SCRIPT_LIMIT:
        warnings.append(f"Сценарий длинный — модели передано {SCRIPT_LIMIT} знаков из {len(text)}.")
    return data, warnings


def draft_messages(conn: sqlite3.Connection, project: sqlite3.Row, shot: sqlite3.Row) -> tuple[str, str, list[str]]:
    data, warnings = scenario(conn, project, shot)
    data["passports"] = [{
        "id": c["id"], "name": c["name"], "appearance": c.get("description"), "features": c.get("features") or [],
        "looks": [{"id": x["id"], "name": x["name"]} for x in c.get("looks") or []],
        "props": [x["name"] for x in c.get("props") or []],
    } for c in characters_of(project).values()]
    data["presets"] = [{k: p[k] for k in ("id", "name", "environment", "light")} for p in presets_of(project).values()]
    data["video_style"] = {"framing": project["style_framing"]}
    data["project_rules"] = sorted(json.loads(project["rules"] or "[]"), key=lambda r: r.get("date") or "")
    user = "Project data (JSON):\n" + json.dumps(data, ensure_ascii=False, indent=1)
    return templates.current(conn, "plan")["body"], user, warnings


def parse_json(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    try:
        data = json.loads(text[start:end + 1]) if 0 <= start < end else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ApiError(424, "llm_bad_answer", "Модель вернула план не в том виде.", "Повторите запрос.")
    return data


# ── Эндпоинты ─────────────────────────────────────────────────

router = APIRouter(tags=["План шота"])


@router.get("/api/shots/{shot_id}/plan", summary="План шота: действующая версия и предупреждения")
def read_plan(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    return plan_out(conn, get_shot(conn, shot_id))


@router.get("/api/shots/{shot_id}/plan/history", summary="Все версии плана, новые сверху")
def plan_history(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    get_shot(conn, shot_id)
    items = [{"version": r["version"], "plan": json.loads(r["data"]), "author": r["author"],
              "author_kind": r["author_kind"], "created_at": r["created_at"]}
             for r in conn.execute("SELECT * FROM shot_plans WHERE shot_id = ? ORDER BY version DESC", (shot_id,))]
    return {"items": items, "count": len(items)}


@router.put("/api/shots/{shot_id}/plan", summary="Сохранить план шота (новая версия)",
            description="Агент передаёт base_version — версию плана, с которой работал (0, если плана не было): "
                        "чужая правка не потеряется незаметно.")
def save_plan(shot_id: int, body: PlanIn, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    from . import prompt_history

    data = body.model_dump()
    base = data.pop("base_version")
    with db.tx(conn):
        shot = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, shot)
        project = get_project(conn, shot["project_id"])
        plan, _ = clean_plan(conn, project, shot, data)
        row = current_row(conn, shot_id)
        version = row["version"] if row else 0
        if (base is not None or not actor.is_human) and base != version:
            raise ApiError(409, "plan_changed", f"План шота {shot['code']} сейчас версии {version}, а вы работали с "
                           f"{'неизвестной' if base is None else base}.",
                           "Прочитайте GET /api/shots/{id}/plan и передайте его version в base_version.",
                           current_version=version)
        if row is None or json.loads(row["data"]) != plan:
            conn.execute("INSERT INTO shot_plans (shot_id, version, data, author, author_kind, created_at) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (shot_id, version + 1, json.dumps(plan, ensure_ascii=False), actor.name, actor.kind, db.now()))
            journal.log(conn, actor, "plan", project_id=shot["project_id"], shot_id=shot_id,
                        old={"version": version} if row else None, new={"version": version + 1})
            prompt_history.sync_video_field(conn, actor, shot)
    return plan_out(conn, get_shot(conn, shot_id))


@router.post("/api/shots/{shot_id}/plan/draft",
             summary="Собрать черновик плана моделью (ничего не записывает)",
             description="Черновик возвращается в ответе. План появится только после PUT /api/shots/{id}/plan.")
def draft_plan(shot_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    ensure_agent_can_write(actor, shot)
    project = get_project(conn, shot["project_id"])
    if not (shot["description"] or "").strip():
        raise ApiError(409, "description_required", f"У шота {shot['code']} пусто «Что в кадре» — план собирать не из чего.",
                       "Заполните описание кадра.")
    system, user, warnings = draft_messages(conn, project, shot)
    from .prompt_builder import frame_image  # prompt_builder сам импортирует plans

    images = frame_image(conn, shot, "last") if llm.settings.llm_vision else []
    # разброс у плана минимальный: один и тот же шот должен давать один и тот же план
    reply = llm.complete(conn, actor, purpose="plan", shot_id=shot_id, system=system, user=user, images=images, temperature=0.0)
    raw = parse_json(reply.text)
    row = current_row(conn, shot_id)
    kept = json.loads(row["data"]) if row else {}
    data = {k: raw.get(k) for k in ("characters", "preset", "frame_mode")}
    data["characters"] = [c for c in data["characters"] or [] if isinstance(c, dict)] if isinstance(data["characters"], list) else []
    for key in ("framing", "start", "action", "final", "camera", "on_screen_text", "speech"):
        data[key] = raw.get(key) if isinstance(raw.get(key), str) else None
    data["assumptions"] = [OMITTED_RE.sub("опущено: ", str(a).strip()) for a in raw.get("assumptions") or []
                           ] if isinstance(raw.get("assumptions"), list) else []
    # Инструменты, аватар и цепочку выбирает человек — черновик их не трогает.
    for key in ("image_tool", "video_tool", "avatar", "voice_span"):
        data[key] = kept.get(key)
    if kept.get("frame_mode") == "chain":
        data.update({k: kept[k] for k in ("frame_mode", "chain_from", "chain_with_last")})
    data["camera"], camera_note = settle_camera(data["camera"], shot)
    plan, notes = clean_plan(conn, project, shot, data, strict=False)
    notes += ([camera_note] if camera_note else []) + frame_warnings(conn, shot)
    return {"shot_id": shot_id, "code": shot["code"], "draft": plan, "base_version": row["version"] if row else 0,
            "saved": False, "video_stage": active_video_stage(plan),
            "warnings": project_warnings(project) + warnings + notes + passport_warnings(project, plan),
            "model": reply.model, "cost_usd": reply.cost_usd, "tokens_in": reply.tokens_in, "tokens_out": reply.tokens_out}

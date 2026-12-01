"""Сборщик: «пакет промта» — инструкция, данные проекта, каркас этапа, нумерованные вложения.

Один пакет для обоих путей: по нему пишет и модель доски, и агент. План фильтруется по этапу:
в первый кадр не попадает ни действие, ни его итог.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
from pathlib import Path

from . import media, passports, plans, templates, tools
from .errors import ApiError
from .fields import format_tc
from .repo import get_project, project_dir

BUILD_STAGES = ("first", "last", "video_fl", "video_f", "loop", "rework")
VIDEO_STAGES = ("video_fl", "video_f", "loop")
STAGE_EN = {
    "first": "first frame of the shot (image model)", "last": "last frame of the shot (image model, edit of image 1)",
    "video_fl": "video from the first and the last frame", "video_f": "video from the first frame only",
    "loop": "seamless loop video", "rework": "correction of the current frame (image model, edit of image 1)",
}
# Что из плана видит этап. Главное правило: итог действия не попадает в первый кадр.
PLAN_FIELDS = {
    "first": ("framing", "start", "on_screen_text"),
    "last": ("framing", "start", "action", "final", "camera", "on_screen_text", "assumptions"),
    "video_fl": ("framing", "start", "action", "final", "camera", "on_screen_text", "speech", "assumptions"),
    "video_f": ("framing", "start", "action", "final", "camera", "on_screen_text", "speech", "assumptions"),
    "loop": ("framing", "start", "action", "camera", "on_screen_text", "speech", "assumptions"),
    "rework": ("framing",),
}
NO_APPEARANCE_STAGES = ("video_fl", "video_f", "loop")  # внешность, свет и стиль модель видео берёт из кадров
STYLE_FIELDS = {"visual_style": "style_text", "palette_and_texture": "style_palette", "framing": "style_framing"}
INPUT_LABELS = {"plan": "план", "preset": "пресет «локация и свет»", "style": "паспорт видео", "rules": "правила клиента",
                "first_frame": "первый кадр", "attachments": "вложения", "comment": "комментарий к переделке"}
CHARACTER_ROLE_ORDER = ("face", "silhouette", "costume", "prop")


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:16]


def plan_required(shot: sqlite3.Row) -> ApiError:
    return ApiError(409, "plan_required", f"У шота {shot['code']} нет плана — промт собирать не из чего.",
                    "Соберите черновик POST /api/shots/{id}/plan/draft, поправьте и сохраните PUT /api/shots/{id}/plan.")


# ── Вложения ──────────────────────────────────────────────────

def _file(conn: sqlite3.Connection, file_id: int | None) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM files WHERE id = ? AND deleted_at IS NULL", (file_id,)).fetchone() if file_id else None


def _file_item(row: sqlite3.Row, role: str, label: str, number: int | None = None) -> dict:
    return {"number": number, "role": role, "label": label, "file_id": row["id"], "path": row["path"],
            "url": f"/api/files/{row['id']}"}


def _path_item(project_id: int, path: str, role: str, label: str) -> dict:
    from urllib.parse import quote
    return {"number": None, "role": role, "label": label, "file_id": None, "path": path,
            "url": f"/api/projects/{project_id}/raw/{quote(path)}"}


def _auto_refs(project: sqlite3.Row, plan: dict, *, with_style: bool) -> list[dict]:
    """Референсы персонажей плана по порядку ролей, затем картинки стиля с указанной ролью."""
    chars, out = plans.characters_of(project), []
    for item in plan["characters"]:
        c = chars.get(item["id"])
        if not c:
            continue
        roles = c.get("ref_roles") or {}
        order = {code: i for i, code in enumerate(CHARACTER_ROLE_ORDER)}
        for path in sorted(c.get("refs") or [], key=lambda p: order.get(roles.get(p), 99)):
            role = roles.get(path)
            out.append(_path_item(project["id"], path, f"character_{role or 'reference'}",
                                  f"{c['name']} — {passports.CHARACTER_REF_ROLES.get(role, passports.ROLE_UNSET)}"))
    if with_style:
        roles = json.loads(project["style_ref_roles"] or "{}")
        for path in json.loads(project["style_images"] or "[]"):
            if path in roles:
                out.append(_path_item(project["id"], path, f"style_{roles[path]}",
                                      f"Стиль — {passports.STYLE_REF_ROLES[roles[path]]}"))
    return out


def _manual_refs(conn: sqlite3.Connection, project: sqlite3.Row, shot: sqlite3.Row, stage: str) -> list[dict] | None:
    rows = conn.execute("SELECT * FROM shot_attachments WHERE shot_id = ? AND stage = ? ORDER BY number",
                        (shot["id"], stage)).fetchall()
    if not rows:
        return None
    out = []
    for r in rows:
        if r["path"]:
            out.append(_path_item(project["id"], r["path"], r["role"], r["role"]))
        elif f := _file(conn, r["file_id"]):
            out.append(_file_item(f, r["role"], r["role"]))
    return out


def attachments(conn: sqlite3.Connection, project: sqlite3.Row, shot: sqlite3.Row, plan: dict, stage: str,
                target: str = "first", *, require_base: bool = True) -> tuple[list[dict], str]:
    """(список вложений, «auto» | «manual»). Номера — только у картинок, которые прикладывают к промту;
    у видео первый и последний кадр передаются ролями инструмента start / end."""
    first, last = _file(conn, shot["first_frame_id"]), _file(conn, shot["last_frame_id"])
    if stage in VIDEO_STAGES:
        out = []
        if first:
            out.append(_file_item(first, "start", "Первый кадр"))
        if stage == "loop" and first:
            out.append(_file_item(first, "end", "Последний кадр = первый (луп)"))
        elif stage == "video_fl" and last:
            out.append(_file_item(last, "end", "Последний кадр"))
        return out, "auto"

    manual = _manual_refs(conn, project, shot, stage)
    if stage == "first":
        refs, base = (manual if manual is not None else _auto_refs(project, plan, with_style=True)), []
    elif stage == "last":
        if first is None and require_base:
            raise ApiError(409, "missing_first_frame", f"У шота {shot['code']} нет первого кадра — последний строится из него.",
                           "Загрузите первый кадр: POST /api/shots/{id}/files с kind=first_frame.")
        refs, base = (manual if manual is not None else _auto_refs(project, plan, with_style=False)), [
            _file_item(first, "base", "Выбранный первый кадр")] if first else []
    else:  # rework
        frame, label = (last, "Текущий последний кадр") if target == "last" else (first, "Текущий первый кадр")
        if frame is None and require_base:
            raise ApiError(409, "missing_frame", f"У шота {shot['code']} нет кадра, который надо поправить.",
                           "Загрузите кадр или укажите другой target (first / last).")
        refs = manual if manual is not None else _auto_refs(project, plan, with_style=False)
        base = [_file_item(frame, "base", label)] if frame else []
    out = base + refs
    image = tools.by_code(conn, plan["image_tool"])
    if manual is None and image and image["max_refs"] is not None:
        out = out[:max(len(base), image["max_refs"])]
    for n, item in enumerate(out, 1):
        item["number"] = n
    return out, "auto" if manual is None else "manual"


# ── Данные для промта ─────────────────────────────────────────

def _character(c: dict, look_id: str | None, stage: str) -> dict:
    """Паспорт глазами этапа: видео и луп — только роль; последний кадр — признаки и образ; иначе — целиком."""
    look = next((x for x in c.get("looks") or [] if x["id"] == look_id), None)
    if stage in NO_APPEARANCE_STAGES:
        return {"role": c.get("role") or c["name"]}
    if stage == "last":
        outfit = {k: look[k] for k in ("clothes", "colors", "accessories")} if look else None
        return {"name": c["name"], "constant_features": c.get("features") or [], "outfit": outfit}
    return {"name": c["name"], "appearance": c.get("description"), "constant_features": c.get("features") or [],
            "styling": c.get("styling"), "props": c.get("props") or [],
            "outfit": {k: look[k] for k in ("name", "clothes", "colors", "accessories")} if look else None}


def _drop_empty(value):
    if isinstance(value, dict):
        return {k: v for k, v in ((k, _drop_empty(v)) for k, v in value.items()) if v not in (None, "", [], {})}
    if isinstance(value, list):
        return [_drop_empty(v) for v in value]
    return value


def _tool_hint(tool: dict | None) -> dict | None:
    if tool is None:
        return None
    known = {True: "setting", False: "not a setting", None: "treat as a setting"}
    return {"name": tool["name"], "aspect_ratio": known[tool["aspect_param"]],
            "duration": "setting" if tool["duration_mode"] else "treat as a setting"}


def _project_rules(project: sqlite3.Row) -> list[dict]:
    return sorted(({"date": r.get("date"), "rule": r["text"]} for r in json.loads(project["rules"] or "[]")),
                  key=lambda r: r["date"] or "")


def rewrite_context(conn: sqlite3.Connection, shot: sqlite3.Row, stage: str, target: str) -> dict:
    project = get_project(conn, shot["project_id"])
    characters = plans.characters_of(project)
    plan = plans.current_plan(conn, shot["id"]) or {"image_tool": None, "characters": []}
    if not plan["characters"]:
        plan = {**plan, "characters": [{"id": key, "look": None} for key in characters]}

    if stage == "video":
        stage = "video_fl" if _file(conn, shot["last_frame_id"]) else "video_f"
    prompt_type = {"first": "first_frame", "last": "last_frame", "video_fl": "video_first_last",
                   "video_f": "video_first_only", "loop": "video_first_last", "rework": f"{target}_frame"}[stage]
    refs, _ = attachments(conn, project, shot, plan, stage, target, require_base=False)
    passports = []
    for item in plan["characters"]:
        if character := characters.get(item["id"]):
            passport = _character(character, item.get("look"), "first")
            name = passport.pop("name")
            passport["role"] = character.get("role")
            passports.append({"name": name, "passport": json.dumps(_drop_empty(passport), ensure_ascii=False)})

    style = [project[key] for key in (*STYLE_FIELDS.values(), "style_camera")]
    style.extend(rule["rule"] for rule in _project_rules(project))
    start, end = shot["tc_start"], shot["tc_end"]
    return {
        "project_id": str(project["id"]), "shot_id": str(shot["id"]), "prompt_type": prompt_type,
        "shot": {"code": shot["code"], "timing": " — ".join(format_tc(t) for t in (start, end) if t is not None),
                 "duration_s": round(end - start, 2) if start is not None and end is not None else 0,
                 "shot_type": shot["shot_type"] or "", "description": shot["description"] or "",
                 "voiceover": shot["voiceover_text"] or ""},
        "project_style": "\n".join(value for value in style if value), "characters": passports,
        "references": [{"role": item["role"], "description": item["label"]} for item in refs],
    }


def _inputs(project: sqlite3.Row, shot: sqlite3.Row, plan: dict, stage: str, items: list[dict], data: dict) -> dict:
    chars = plans.characters_of(project)
    out = {"plan": digest([data["plan"], plan["characters"], plan["preset"]]),
           "style": digest(data.get("video_style")), "rules": digest(data.get("project_rules")),
           "preset": digest(data.get("light_preset"))}
    for item in plan["characters"]:
        if item["id"] in chars:
            out[f"character:{item['id']}"] = digest(_character(chars[item["id"]], item["look"], stage))
    if stage != "first":
        out["first_frame"] = str(shot["first_frame_id"] or "")
    if stage == "rework":
        out["comment"] = digest(shot["rework_comment"])
    refs = [(a["path"], a["role"]) for a in items if a["role"] not in ("base", "start", "end")]
    out["attachments"] = digest(refs)
    return out


def build(conn: sqlite3.Connection, shot: sqlite3.Row, stage: str, *, target: str = "first") -> dict:
    """Пакет промта для этапа: всё, что нужно, чтобы написать промт, и отпечаток входных данных."""
    if stage not in BUILD_STAGES:
        raise ApiError(400, "invalid_stage", f"Этапа «{stage}» нет.", "Допустимо: " + ", ".join(BUILD_STAGES) + ".",
                       allowed=list(BUILD_STAGES))
    row = plans.current_row(conn, shot["id"])
    if row is None:
        raise plan_required(shot)
    plan, project = json.loads(row["data"]), get_project(conn, shot["project_id"])
    video_tool = tools.by_code(conn, plan["video_tool"])
    if stage in VIDEO_STAGES and video_tool and video_tool["kind"] == "avatar":
        raise ApiError(409, "avatar_no_video_prompt", f"{video_tool['name']} — аватар: видеопромт для него не собирается.",
                       "Укажите в плане аватар и отрезок озвучки.")
    if stage == "rework" and not (shot["rework_comment"] or "").strip():
        raise ApiError(409, "comment_required", f"У шота {shot['code']} нет «Комментария к переделке».",
                       "Напишите, что исправить, и соберите промт правки.")

    items, source = attachments(conn, project, shot, plan, stage, target)
    chars, preset = plans.characters_of(project), plans.presets_of(project).get(plan["preset"] or "")
    style = {k: project[col] for k, col in STYLE_FIELDS.items()}
    tool = tools.by_code(conn, plan["image_tool"]) if stage not in VIDEO_STAGES else video_tool
    if stage in NO_APPEARANCE_STAGES:
        style, preset = {}, None
    elif stage in VIDEO_STAGES:
        style["typical_camera_and_tempo"] = project["style_camera"]
    elif tool and tool["aspect_param"] is False:
        style["aspect_ratio"] = project["format_aspect"]  # иначе пропорции задаются в инструменте
    data = {
        "plan": {k: plan[k] for k in PLAN_FIELDS[stage]},
        "characters": [_character(chars[i["id"]], i["look"], stage) for i in plan["characters"] if i["id"] in chars],
        "light_preset": {k: preset[k] for k in ("name", "environment", "light", "atmosphere")} if preset else None,
        "video_style": style,
        "project_rules": _project_rules(project),
        "tool": _tool_hint(tool),
    }
    if stage == "rework":
        data["correction_comment"] = shot["rework_comment"]
        data["frame_to_correct"] = "last frame" if target == "last" else "first frame"
    inputs = _inputs(project, shot, plan, stage, items, data)
    instruction, skeleton = templates.current(conn, "instruction"), templates.current(conn, stage)
    warnings = plans.project_warnings(project) + plans.passport_warnings(project, plan)
    if stage in NO_APPEARANCE_STAGES:
        warnings += [f"У персонажа «{chars[i['id']]['name']}» не указана роль по-английски — в промт пошло имя."
                     for i in plan["characters"] if i["id"] in chars and not chars[i["id"]].get("role")]
    if stage in VIDEO_STAGES:
        roles = {a["role"] for a in items}
        if "start" not in roles:
            warnings.append("Первого кадра ещё нет.")
        if stage == "video_fl" and "end" not in roles:
            warnings.append("Последнего кадра ещё нет.")
    if stage in ("last", *VIDEO_STAGES):
        warnings += plans.frame_warnings(conn, shot)
    if any(a["label"].endswith(passports.ROLE_UNSET) for a in items):
        warnings.append("У части референсов не указана роль.")
    warnings += plans.tool_warnings(conn, plan, shot, len(items) if stage not in VIDEO_STAGES else None)
    return {
        "shot_id": shot["id"], "code": shot["code"], "stage": stage, "target": target if stage == "rework" else None,
        "plan_version": row["version"],
        "templates": {"instruction": instruction["version"], stage: skeleton["version"]},
        "instruction": instruction["body"], "skeleton": skeleton["body"], "context": _drop_empty(data),
        "attachments": items, "attachments_source": source,
        "message": _message(stage, skeleton["body"], items, _drop_empty(data)),
        "inputs": inputs, "input_hash": digest(inputs), "warnings": list(dict.fromkeys(warnings)),
    }


def _message(stage: str, skeleton: str, items: list[dict], data: dict) -> str:
    numbered = [a for a in items if a["number"]]
    lines = [f"Stage: {STAGE_EN[stage]}", "",
             "Skeleton. Replace every [slot] with concrete content, drop a slot that has nothing to say, keep the order:",
             skeleton, ""]
    if numbered:
        lines.append("Attached images:")
        lines += [f"- image {a['number']}: {a['label']}" for a in numbered]
    elif stage in VIDEO_STAGES:
        roles = ", ".join(f"{a['role']} = {a['label']}" for a in items) or "not ready yet"
        lines.append(f"Frames go to the tool as inputs ({roles}); they are not numbered images, do not write \"image 1\".")
    else:
        lines.append("No images are attached: do not mention any image.")
    lines += ["", "Project data (JSON; may be in Russian, the prompt is in English). "
                  "If project rules conflict, the rule with the later date wins.",
              json.dumps(data, ensure_ascii=False, indent=1), "", "Write the prompt."]
    return "\n".join(lines)


# ── Упрощение ─────────────────────────────────────────────────

def build_simplify(conn: sqlite3.Connection, shot: sqlite3.Row, base: sqlite3.Row) -> dict:
    """Пакет «Упростить»: короткая нейтральная версия текущего промта этапа base."""
    instruction = templates.current(conn, "simplify")
    return {
        "shot_id": shot["id"], "code": shot["code"], "stage": base["stage"], "simplify": True,
        "plan_version": base["plan_version"], "templates": {"simplify": instruction["version"]},
        "instruction": instruction["body"], "skeleton": None, "context": None,
        "attachments": json.loads(base["attachments"] or "[]"), "attachments_source": "base",
        "message": f"Prompt:\n{base['text']}",
        "inputs": json.loads(base["inputs"]) if base["inputs"] else None,
        "input_hash": digest(["simplify", base["id"]]), "warnings": [],
    }


# ── Устаревание промта ────────────────────────────────────────

def stale(conn: sqlite3.Connection, shot: sqlite3.Row, version: sqlite3.Row) -> dict | None:
    """Что изменилось с момента сборки. None — неизвестно (собрано не сборщиком) или не применимо."""
    if not version["inputs"] or version["stage"] not in BUILD_STAGES or version["stage"] == "rework":
        return None
    was = json.loads(version["inputs"])
    try:
        now = build(conn, shot, version["stage"])["inputs"]
    except ApiError as e:
        return {"stale": True, "changed": [e.message]}
    chars = plans.characters_of(get_project(conn, shot["project_id"]))

    def label(key: str) -> str:
        if key.startswith("character:"):
            cid = key.split(":", 1)[1]
            return f"паспорт «{chars[cid]['name']}»" if cid in chars else f"паспорт «{cid}»"
        return INPUT_LABELS.get(key, key)

    changed = [label(k) for k in sorted(was.keys() | now.keys()) if was.get(k) != now.get(k)]
    return {"stale": bool(changed), "changed": changed}


# ── Проверка готового текста ──────────────────────────────────

def tidy(text: str) -> str:
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", text.strip()).strip()
    text = re.sub(r"^(?:\*\*)?Prompt:(?:\*\*)?\s*", "", text, flags=re.I)
    if len(text) > 1 and text[0] == text[-1] == '"' and '"' not in text[1:-1]:
        text = text[1:-1]
    text = "\n".join(x.rstrip() for x in text.strip().splitlines())
    # Модель иногда приклеивает строку «No …» к абзацу — выносим её отдельной строкой.
    m = re.fullmatch(r"(.*?[.!?\"”])[ \n]+((?:No [^.!?]*[.!?] *)+)", text, flags=re.S)
    return f"{m[1].rstrip()}\n{m[2].strip()}" if m else text


# Фразы каркаса, которые в промте обязательны: (этап → (начало, конец тела)). Модель их иногда теряет.
FIXED_START = {"last": "Use image 1 as the base.", "loop": "Seamless loop, the first and last frame are the same image."}
FIXED_END = {"video_fl": "End the shot in the composition of the last frame."}


def settle(text: str, stage: str) -> str:
    """Возвращает обязательные фразы каркаса и убирает слова о камере из строки «No …» у картинок."""
    body, _, no_line = text.rpartition("\n")
    if not no_line.startswith("No "):
        body, no_line = text, ""
    if (start := FIXED_START.get(stage)) and not body.startswith(start[:20]):
        body = f"{start} {body}"
    if (end := FIXED_END.get(stage)) and "composition of the last frame" not in body.lower():
        body = f"{body.rstrip()} {end}"
    if no_line and stage in ("first", "last"):
        items = [x.strip().rstrip(".") for x in re.split(r",\s*", no_line[3:]) if x.strip()]
        kept = [x for x in items if not CAMERA_WORD_RE.search(x)]
        no_line = "No " + ", ".join(kept) + "." if kept else ""
        no_line = re.sub(r"^No no ", "No ", no_line)
    return f"{body}\n{no_line}" if no_line else body


# Ярлыки, которых паспорт не содержит, в промт не добавляются. «black braids» — цвет, не ярлык: ловим только с человеком.
_PERSON = r"(?:man|woman|male|female|boy|girl|guy|lady|person|people|child|kid|teen|boxer|fighter|athlete|hero|heroine|character|actor|model)"
ETHNIC_RE = re.compile(
    r"\b(?:(?:black|white|brown|asian|african|european|indian|arab|latin[oa]?|hispanic|slavic|jewish|roma|chinese|japanese|korean|"
    r"mexican|russian|ukrainian|american|african[- ]american|native american)\s+" + _PERSON + r"s?(?!\s+(?:shorts|briefs|trunks|shoes|gloves|boots|jet))|"
    r"caucasian|hispanic|latino|latina|african[- ]american|afro[- ]american|negroid|mongoloid)\b", re.I)


def ethnic_labels(text: str, source: str) -> list[str]:
    """Расовые и этнические ярлыки в промте, которых нет в данных персонажей."""
    known = source.lower()
    return list(dict.fromkeys(m[0] for m in ETHNIC_RE.finditer(text) if m[0].lower() not in known))


CAMERA_WORD_RE = re.compile(r"\b(?:camera|locked[- ]off|push[- ]in|pull[- ](?:back|out)|dolly|panning|zoom|tracking|handheld)\b", re.I)


def check(text: str, stage: str, items: list[dict], source: str = "") -> list[str]:
    """Замечания к тексту промта. Не блокируют: решает человек. source — данные, по которым написан промт."""
    out = [f"В промте ярлык, которого нет в паспорте: «{x}»." for x in ethnic_labels(text, source)]
    lines = [x for x in text.splitlines() if x.strip()]
    if not lines or not lines[-1].strip().startswith("No "):
        out.append("В конце нет строки «No …».")
    if stage == "last" and not text.startswith("Use image 1 as the base"):
        out.append("Промт последнего кадра не начинается с «Use image 1 as the base».")
    if stage in ("first", "last") and (m := CAMERA_WORD_RE.search(text)):
        out.append(f"В промте картинки есть слово о камере: «{m[0]}». Нужны только крупность и ракурс.")
    if re.search(r"[А-Яа-яЁёІіЇїЄє]", re.sub(r"[\"“«][^\"”»]*[\"”»]", "", text)):
        out.append("В промте есть кириллица вне кавычек.")
    used = {int(n) for n in re.findall(r"\bimage (\d+)", text, flags=re.I)}
    numbers = {a["number"] for a in items if a["number"]}
    if extra := sorted(used - numbers):
        out.append("Промт ссылается на картинки, которых нет во вложениях: " + ", ".join(f"image {n}" for n in extra) + ".")
    if len(text) > 2500:
        out.append(f"Промт длинный: {len(text)} знаков.")
    return out


def frame_image(conn: sqlite3.Connection, shot: sqlite3.Row, stage: str) -> list[str]:
    """Первый кадр как data:-ссылка для модели, которая видит картинки (настройка LLM_VISION)."""
    if stage not in ("last", *VIDEO_STAGES):
        return []
    row = _file(conn, shot["first_frame_id"])
    if row is None:
        return []
    src = project_dir(get_project(conn, shot["project_id"])) / row["path"]
    thumb: Path | None = media.make_thumb(row["id"], src, "first_frame", "m")
    if not thumb:
        return []
    return ["data:image/jpeg;base64," + base64.b64encode(thumb.read_bytes()).decode()]

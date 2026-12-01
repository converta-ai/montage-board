"""Паспорта персонажей и паспорт видео: id, роли референсов, образы, реквизит, пресеты.

Паспорт персонажа — тот же объект, что раньше лежал в шапке (name, description, refs), плюс новые
ключи. description — это «внешность», refs — список путей, как и прежде: старые клиенты API
продолжают работать, а новые ключи, которых они не знают, сохраняются.
"""

from __future__ import annotations

import re

from .errors import ApiError

# Роль референса. Роли нет в словаре ref_roles — «не указана».
CHARACTER_REF_ROLES = {"face": "лицо", "silhouette": "силуэт", "costume": "костюм", "prop": "реквизит"}
STYLE_REF_ROLES = {"palette": "палитра", "light": "свет", "texture": "фактура", "environment": "окружение"}
ROLE_UNSET = "не указана"

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
MAX_FEATURES = 4

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "ё": "e", "є": "ye", "ж": "zh", "з": "z",
    "и": "i", "і": "i", "ї": "yi", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "",
    "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


# ── ID ────────────────────────────────────────────────────────

def slugify(name: str, fallback: str) -> str:
    """Имя → id латиницей: «Бабушка Мэй» → babushka_mey."""
    s = "".join(_TRANSLIT.get(ch, ch) for ch in (name or "").lower())
    s = re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:36].strip("_")
    return s or fallback


def unique_id(base: str, taken: set[str]) -> str:
    candidate, n = base, 2
    while candidate in taken:
        candidate = f"{base}_{n}"
        n += 1
    return candidate


def normalize_id(value: object, what: str) -> str:
    s = str(value).strip().lower()
    if not ID_RE.match(s):
        raise ApiError(400, "invalid_id", f"ID «{value}» ({what}) не подходит.",
                       "Латиница в нижнем регистре, цифры, «_» и «-», до 40 знаков: bill, night_ring.", field="id")
    return s


def _assign_ids(items: list[dict], existing: list[dict], fallback: str, what: str) -> list[dict]:
    """id стабилен: свой → по совпадению имени со старым списком → новый из имени."""
    by_name = {str(e.get("name") or "").casefold(): e for e in existing}
    used: set[str] = set()
    for item in items:
        if item.get("id"):
            item["id"] = normalize_id(item["id"], what)
            if item["id"] in used:
                raise ApiError(400, "duplicate_id", f"ID «{item['id']}» ({what}) повторяется.",
                               "У каждого элемента списка свой id.", field="id")
            used.add(item["id"])
    reserved = used | {e["id"] for e in existing if e.get("id")}
    for item in items:
        if item.get("id"):
            continue
        same = by_name.get(str(item.get("name") or "").casefold())
        if same and same.get("id") and same["id"] not in used:
            item["id"] = same["id"]
        else:
            item["id"] = unique_id(slugify(item.get("name") or "", fallback), reserved)
        used.add(item["id"])
        reserved.add(item["id"])
    return items


# ── Роли референсов ───────────────────────────────────────────

def normalize_roles(value: object, paths: list[str], roles: dict[str, str], field: str) -> dict[str, str]:
    """{путь: роль}. Пути, которых нет в списке картинок, и пустые роли отбрасываются."""
    by_label = {label.lower(): code for code, label in roles.items()}
    out: dict[str, str] = {}
    for path, role in (value or {}).items():
        key = str(path).replace("\\", "/")
        text = str(role or "").strip().lower()
        if key not in paths or text in ("", ROLE_UNSET):
            continue
        code = text if text in roles else by_label.get(text)
        if code is None:
            raise ApiError(400, "invalid_ref_role", f"Роль референса «{role}» не существует.",
                           "Допустимо: " + ", ".join(f"{c} ({l})" for c, l in roles.items()) + " или пусто.",
                           field=field, allowed=list(roles))
        out[key] = code
    return out


def _text(value: object) -> str | None:
    s = str(value).strip() if value is not None else ""
    return s or None


ROLE_RE = re.compile(r"[A-Za-z][A-Za-z0-9 '\-]{0,39}")


def _role(value: object, i: int) -> str | None:
    """Короткая роль по-английски: «the old man» — в видео и лупе идёт вместо имени."""
    s = re.sub(r"\s+", " ", _text(value) or "").lower()
    if not s:
        return None
    if not s.startswith(("the ", "a ", "an ")):
        s = f"the {s}"
    if not ROLE_RE.fullmatch(s):
        raise ApiError(400, "invalid_role", f"Роль «{value}» не подходит.",
                       "Коротко по-английски, до 40 знаков: the boxer, the old man.", field=f"characters.{i}.role")
    return s


# ── Персонаж ──────────────────────────────────────────────────

# Новые ключи паспорта: если старый клиент их не прислал — берём из сохранённого паспорта.
PASSPORT_KEYS = {"role": lambda: None, "features": list, "styling": lambda: None, "looks": list, "props": list,
                 "ref_roles": dict, "draft": lambda: False}


def clean_characters(incoming: list[dict], current: list[dict], resolve_ref) -> list[dict]:
    """incoming — то, что прислал клиент (только заданные ключи); current — сохранённые паспорта."""
    chars = _assign_ids([dict(c) for c in incoming], current, "character", "персонаж")
    saved = {c["id"]: c for c in current if c.get("id")}
    out = []
    for i, c in enumerate(chars):
        old = saved.get(c["id"], {})
        refs = list(dict.fromkeys(p for p in (resolve_ref(r, i) for r in c.get("refs") or []) if p))
        merged = {key: (c[key] if key in c else old.get(key, default())) for key, default in PASSPORT_KEYS.items()}

        features = [f for f in (_text(x) for x in merged["features"] or []) if f]
        if len(features) > MAX_FEATURES:
            raise ApiError(400, "too_many_features", f"У персонажа «{c['name']}» больше {MAX_FEATURES} неизменных признаков.",
                           f"Оставьте 2–{MAX_FEATURES} главных.", field=f"characters.{i}.features")
        old_looks = old.get("looks") or []
        looks = _assign_ids([dict(x) for x in merged["looks"] or []], old_looks, "look", "образ")
        out.append({
            "id": c["id"],
            "name": c["name"],
            "description": c.get("description"),
            "role": _role(merged["role"], i),
            "features": features,
            "styling": _text(merged["styling"]),
            "looks": [{"id": x["id"], "name": x["name"], "clothes": _text(x.get("clothes")),
                       "colors": _text(x.get("colors")), "accessories": _text(x.get("accessories"))} for x in looks],
            "props": [{"name": x["name"], "look": _text(x.get("look"))} for x in merged["props"] or []],
            "refs": refs,
            "ref_roles": normalize_roles(merged["ref_roles"], refs, CHARACTER_REF_ROLES, f"characters.{i}.ref_roles"),
            "draft": bool(merged["draft"]),
        })
    return out


def upgrade_characters(stored: list[dict]) -> list[dict]:
    """Миграция: старая запись персонажа → черновик паспорта. Прежние ключи и значения не меняются."""
    chars = _assign_ids([dict(c) for c in stored], stored, "character", "персонаж")
    out = []
    for c, was in zip(chars, stored):
        new = {**was, "id": c["id"]}
        new.setdefault("description", None)
        new.setdefault("refs", [])
        new.setdefault("role", None)
        new.setdefault("features", [])
        new.setdefault("styling", None)
        new.setdefault("looks", [])
        new.setdefault("props", [])
        new.setdefault("ref_roles", {})  # пусто — роль каждого референса «не указана»
        new.setdefault("draft", True)
        out.append(new)
    return out


# ── Паспорт видео ─────────────────────────────────────────────

def clean_presets(incoming: list[dict], current: list[dict]) -> list[dict]:
    items = _assign_ids([dict(p) for p in incoming], current, "preset", "пресет")
    return [{"id": p["id"], "name": p["name"], "environment": _text(p.get("environment")),
             "light": _text(p.get("light")), "atmosphere": _text(p.get("atmosphere"))} for p in items]

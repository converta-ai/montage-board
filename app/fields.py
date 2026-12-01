"""Проверка и приведение полей: коды шотов, таймкоды, типы, QA, даты, папки."""

from __future__ import annotations

import math
import re
from datetime import date

from .errors import ApiError

# ── Код шота ──────────────────────────────────────────────────

CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,19}$")
# Кириллица, неотличимая на глаз от латиницы: «Р2» агент мог набрать русской Р.
_LOOKALIKES = str.maketrans("АВЕКМНОРСТХаеорсх", "ABEKMHOPCTXaeopcx")


def normalize_code(value: object) -> str:
    """Регистр сохраняется (D3a как в шот-листе); уникальность в проекте — без учёта регистра."""
    code = str(value).strip().translate(_LOOKALIKES)
    if not CODE_RE.match(code):
        raise ApiError(
            400, "invalid_code", f"Код шота «{value}» не подходит.",
            "Код — латинские буквы, цифры, «-» и «_», до 20 знаков: A2, P3, B-14.",
            field="code",
        )
    return code


# ── Таймкоды ──────────────────────────────────────────────────

_TC_RE = re.compile(r"^(?:(\d+):)?(\d{1,3}):(\d{1,2}(?:\.\d+)?)$")


def parse_tc(value: object, field: str) -> float | None:
    """'0:21', '00:21.50', '1:02:03.5', '21.5' или число → секунды."""
    if value is None or value == "":
        return None
    bad = ApiError(
        400, "invalid_timecode", f"Таймкод «{value}» в поле {field} не распознан.",
        "Формат мм:сс.дд (0:21 или 00:21.50), ч:мм:сс.дд или число секунд.", field=field,
    )
    if isinstance(value, bool):
        raise bad
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        s = str(value).strip().replace(",", ".")
        if re.fullmatch(r"\d+(\.\d+)?", s):
            seconds = float(s)
        else:
            m = _TC_RE.match(s)
            if not m:
                raise bad
            hours, minutes, secs = int(m.group(1) or 0), int(m.group(2)), float(m.group(3))
            if secs >= 60 or (m.group(1) is not None and minutes >= 60):
                raise bad
            seconds = hours * 3600 + minutes * 60 + secs
    if not math.isfinite(seconds) or seconds < 0:
        raise bad
    return round(seconds, 2)


def format_tc(seconds: float | None) -> str | None:
    """Секунды → мм:сс.дд (или ч:мм:сс.дд от часа)."""
    if seconds is None:
        return None
    cs = round(seconds * 100)
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}" if h else f"{m:02d}:{s:02d}.{cs:02d}"


def normalize_duration(value: object) -> str | None:
    """Длительность ролика мм:сс → '12:16'."""
    seconds = parse_tc(value, "duration")
    if seconds is None:
        return None
    total = round(seconds)
    h, rest = divmod(total, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ── Тип шота ──────────────────────────────────────────────────

SHOT_TYPES = {"a_roll": "A-roll", "b_roll": "B-roll", "title": "Титр", "transition": "Переход"}
_TYPE_ALIASES = {
    "aroll": "a_roll", "говорящаяголова": "a_roll",
    "broll": "b_roll", "перебивка": "b_roll", "готовка": "b_roll",
    "title": "title", "титр": "title",
    "transition": "transition", "переход": "transition",
}


def normalize_type(value: object) -> str | None:
    if value is None or str(value).strip() == "":
        return None
    key = re.sub(r"[\s_\-]", "", str(value).strip().lower().replace("ё", "е"))
    if key in _TYPE_ALIASES:
        return _TYPE_ALIASES[key]
    raise ApiError(
        400, "invalid_shot_type", f"Тип шота «{value}» не существует.",
        "Допустимо: " + ", ".join(f"{c} ({l})" for c, l in SHOT_TYPES.items()),
        field="shot_type", allowed=list(SHOT_TYPES),
    )


TOOLS = ["HeyGen", "Higgsfield seedance", "Higgsfield nano banana", "Krea", "другое"]

# ── Чек-лист QA ───────────────────────────────────────────────

QA_ITEMS = {
    "hands": "Руки", "fingers": "Пальцы", "utensils": "Приборы",
    "food": "Еда", "face": "Лицо", "text": "Текст в кадре",
}
_QA_ALIASES = {label.lower(): code for code, label in QA_ITEMS.items()}


def normalize_qa(value: object) -> dict:
    """{'hands': true, 'fingers': false, 'face': null} — true = ок, false = проблема, null = не проверено."""
    if not isinstance(value, dict):
        raise ApiError(400, "invalid_qa", "QA — объект вида {\"hands\": true, \"fingers\": false}.",
                       "Ключи: " + ", ".join(QA_ITEMS) + ". Значения: true (ок), false (проблема), null.")
    out = {}
    for key, val in value.items():
        code = key if key in QA_ITEMS else _QA_ALIASES.get(str(key).strip().lower())
        if code is None:
            raise ApiError(400, "invalid_qa", f"Пункт QA «{key}» не существует.",
                           "Допустимо: " + ", ".join(f"{c} ({l})" for c, l in QA_ITEMS.items()),
                           allowed=list(QA_ITEMS))
        if val is not None and not isinstance(val, bool):
            raise ApiError(400, "invalid_qa", f"QA «{key}»: значение «{val}» не подходит.",
                           "Значения: true (ок), false (проблема), null (не проверено).")
        out[code] = val
    return out


# ── Даты ──────────────────────────────────────────────────────

def normalize_date(value: object, field: str) -> str | None:
    """'2026-11-25' или '25.11.2026' → '2026-11-25'."""
    if value is None or str(value).strip() == "":
        return None
    s = str(value).strip()
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    try:
        d = date(int(m[3]), int(m[2]), int(m[1])) if m else date.fromisoformat(s)
    except ValueError:
        raise ApiError(400, "invalid_date", f"Дата «{value}» в поле {field} не распознана.",
                       "Формат ГГГГ-ММ-ДД (2026-11-25) или ДД.ММ.ГГГГ (25.11.2026).", field=field) from None
    return d.isoformat()


# ── Папка проекта ─────────────────────────────────────────────

_FORBIDDEN_CHARS = set('<>:"/\\|?*')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def normalize_folder(value: object) -> str:
    s = str(value).strip()
    bad = (
        not s or len(s) > 80 or s[0] in "_." or s[-1] in ". "
        or any(c in _FORBIDDEN_CHARS or ord(c) < 32 for c in s)
        or s.split(".")[0].upper() in _RESERVED
    )
    if bad:
        raise ApiError(
            400, "invalid_folder", f"Имя папки «{value}» не подходит.",
            "Буквы, цифры, пробел, «-» и «_», до 80 знаков; не начинается с «_» или «.» "
            "(такие папки служебные). Пример: Space-Pancakes.", field="folder",
        )
    return s


def folder_from_name(name: str) -> str:
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", name.strip())
    s = re.sub(r"[\s\-—–]+", "-", s).strip("-_. ")
    return s[:80] or "project"

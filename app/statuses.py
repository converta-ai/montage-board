"""Статусы шота и правила переходов (раздел 4 спецификации).

Агент не может сам перевести шот в «Нужно видео» и «Принято»: эти два статуса
ставит только владелец — так кредиты не тратятся на анимацию неодобренных кадров.
"""

from __future__ import annotations

from .auth import Actor
from .errors import ApiError

STATUSES = [
    ("draft", "Черновик"),
    ("need_frames", "Нужны кадры"),
    ("frames_ready", "Кадры готовы"),
    ("need_video", "Нужно видео"),
    ("video_ready", "Видео готово"),
    ("rework", "На переделку"),
    ("accepted", "Принято"),
]
LABELS = dict(STATUSES)
ORDER = {code: i for i, (code, _) in enumerate(STATUSES)}
HUMAN_ONLY = {"need_video", "accepted"}

# Что может сделать агент: (откуда, куда).
AGENT_TRANSITIONS = [
    ("draft", "need_frames"),       # промты готовы
    ("need_frames", "frames_ready"),  # кадры сгенерированы
    ("need_video", "video_ready"),    # видео сгенерировано
    ("frames_ready", "rework"),       # агент-проверяющий нашёл брак в кадрах
    ("video_ready", "rework"),        # ... или в видео
    ("rework", "frames_ready"),       # сдал исправленные кадры (если переделка кадров)
    ("rework", "video_ready"),        # сдал исправленное видео (если переделка видео)
]

# Агенту нужен файл, чтобы сдать работу.
REQUIRED_FILE = {"frames_ready": ("first_frame_id", "first_frame"), "video_ready": ("clip_id", "clip")}

REWORK_TARGETS = {"frames": "кадры", "video": "видео"}


def label(code: str | None) -> str:
    return LABELS.get(code or "", code or "")


def described(codes: list[str]) -> str:
    return ", ".join(f"{c} ({label(c)})" for c in codes)


def normalize_status(value: object) -> str:
    s = str(value).strip().lower().replace("ё", "е")
    for code, lbl in STATUSES:
        if s in (code, lbl.lower().replace("ё", "е")):
            return code
    raise ApiError(400, "unknown_status", f"Статуса «{value}» нет.",
                   "Допустимые статусы: " + described([c for c, _ in STATUSES]),
                   allowed=[c for c, _ in STATUSES])


def agent_targets(shot) -> list[str]:
    """Куда агент может перевести шот из текущего статуса."""
    out = []
    for frm, to in AGENT_TRANSITIONS:
        if frm != shot["status"]:
            continue
        if frm == "rework":
            if to == "frames_ready" and shot["rework_target"] != "frames":
                continue
            if to == "video_ready" and shot["rework_target"] != "video":
                continue
        out.append(to)
    return out


def default_rework_target(current: str) -> str:
    return "video" if current in ("need_video", "video_ready", "accepted") else "frames"


def check_transition(actor: Actor, shot, target: str, comment: str | None,
                     rework_target: str | None) -> str | None:
    """Проверяет переход. Возвращает цель переделки (frames/video) для «На переделку»."""
    current = shot["status"]
    resolved_target = None

    if target == "rework":
        if not (comment or "").strip():
            raise ApiError(400, "comment_required", "Для «На переделку» нужен комментарий: что исправить.",
                           "Передайте поле comment, например: {\"status\": \"rework\", "
                           "\"comment\": \"искажены пальцы на левой руке\"}.")
        resolved_target = rework_target or default_rework_target(current)
        if resolved_target not in REWORK_TARGETS:
            raise ApiError(400, "invalid_rework_target", f"Цель переделки «{rework_target}» не подходит.",
                           "rework_target: frames (переделать кадры) или video (переделать видео).")
        if not actor.is_human and resolved_target != default_rework_target(current):
            raise ApiError(403, "forbidden_transition",
                           f"Из «{label(current)}» агент отправляет на переделку только "
                           f"{REWORK_TARGETS[default_rework_target(current)]}.",
                           "Не указывайте rework_target — он подставится сам.")

    if actor.is_human:
        return resolved_target

    allowed = agent_targets(shot)
    if target in HUMAN_ONLY:
        if target == "need_video":
            message = ("Агент не может ставить «Нужно видео»: этот статус ставит только владелец, "
                       "когда одобрит кадры. Так кредиты не тратятся на анимацию неодобренных кадров.")
            fix = ("Загрузите кадры и поставьте «Кадры готовы» (frames_ready) — владелец посмотрит "
                   "и сам переведёт шот в «Нужно видео».")
        else:
            message = "Агент не может ставить «Принято»: шот принимает только владелец после просмотра."
            fix = "Загрузите видео и поставьте «Видео готово» (video_ready) — владелец проверит и примет."
        raise ApiError(403, "forbidden_transition", message, fix,
                       current=current, requested=target, allowed=allowed)

    if target not in allowed:
        fix = (f"Из «{label(current)}» агент может перевести шот в: {described(allowed)}."
               if allowed else f"В статусе «{label(current)}» шот ждёт решения владельца — агенту менять нечего.")
        raise ApiError(403, "forbidden_transition",
                       f"Агент не может перевести шот из «{label(current)}» в «{label(target)}».", fix,
                       current=current, requested=target, allowed=allowed)

    need = REQUIRED_FILE.get(target)
    if need and not shot[need[0]]:
        what = "первого кадра" if need[1] == "first_frame" else "видео"
        raise ApiError(409, "missing_file", f"Нельзя поставить «{label(target)}»: у шота нет {what}.",
                       f"Сначала загрузите файл: POST /api/shots/{shot['id']}/files с kind={need[1]}.")
    return resolved_target

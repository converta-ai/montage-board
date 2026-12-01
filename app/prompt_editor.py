"""ИИ-правка промта с контекстом шота и структурированным ответом."""

from __future__ import annotations

import asyncio
import json
from contextlib import closing

from . import db, llm
from .auth import Actor
from .errors import ApiError

TIMEOUT = 60
TYPES = {"first_frame", "last_frame", "video_first_last", "video_first_only"}

INSTRUCTION = """You are the prompt editor for Montage Board, a shot-by-shot board for AI video production.

You receive:
- PROMPT_TYPE: first_frame | last_frame | video_first_last | video_first_only
- SHOT: code, timing, duration, shot type, description, voiceover line
- PROJECT_STYLE: the project's visual style guide
- CHARACTERS: character passports (appearance, wardrobe, age, traits)
- REFERENCES: reference images with their roles
- CURRENT_PROMPT: the prompt to edit
- EDIT_REQUEST: what the director wants changed (usually in Russian or Ukrainian)

Your job: rewrite CURRENT_PROMPT so that it fulfils EDIT_REQUEST.

Rules:
1. Minimal change. Change only what EDIT_REQUEST touches. Keep all other wording, details and structure as they are.
2. Write the prompt in English, whatever language the edit request is in.
3. Keep the canon. PROJECT_STYLE and CHARACTERS stay in force unless EDIT_REQUEST explicitly overrides them. If it does, follow the request and mention the conflict in the note.
4. Keep the structure: main description first, then the "NEGATIVE:" block. If the edit asks to avoid something, add it to NEGATIVE. If it asks for something NEGATIVE forbids, remove that item from NEGATIVE.
5. Respect PROMPT_TYPE. Frame prompts describe one still image: composition, subjects, light; no motion, no camera moves. Video prompts describe motion and camera within the shot's duration; keep the action achievable in that time. For video_first_last, the motion must lead from the first frame to the last frame.
6. Do not add characters, objects or story events the edit does not ask for.
7. If the edit request is ambiguous, apply the most likely reading and say which one in the note. Never ask questions.
8. Keep roughly the same length unless the edit requires otherwise.
9. People mentioned in EDIT_REQUEST ("the girl", "her", "the hero") already exist: match them to CHARACTERS or to people already present in CURRENT_PROMPT. Never add a new person unless the edit explicitly asks to add one. If it is unclear who is meant, choose the most likely existing person and name them in the note.
10. Write for the image/video model, which knows no names or roles. When the edit concerns a specific person, identify them in the prompt by one or two visible traits from their passport (e.g. "the woman with dark wavy shoulder-length hair"). Keep NEGATIVE items concrete and visual (e.g. "colored elements other than the red scarf"), not abstract (e.g. "unauthorized color accents").

Reply with JSON only, no other text:
{"prompt": "<full new prompt including the NEGATIVE block>", "note": "<one short sentence in Russian: what changed, plus any conflict with the canon>"}"""

SCHEMA = {
    "name": "prompt_edit",
    "strict": True,
    "schema": {"type": "object", "properties": {"prompt": {"type": "string"}, "note": {"type": "string"}},
               "required": ["prompt", "note"], "additionalProperties": False},
}


def _message(payload: dict) -> str:
    fields = ("prompt_type", "shot", "project_style", "characters", "references", "current_prompt", "edit_request")
    return "\n\n".join(f"{key.upper()}\n" + (value if isinstance(value, str) else
                                                  json.dumps(value, ensure_ascii=False, indent=2))
                       for key in fields if (value := payload.get(key)) is not None)


def generate(payload: dict, actor: Actor, shot_id: int) -> dict:
    if payload.get("prompt_type") not in TYPES:
        raise ApiError(400, "prompt_edit_type", "Недопустимый тип промта.")
    with closing(db.connect()) as conn:
        reply = llm.complete(conn, actor, purpose="prompt:rewrite", shot_id=shot_id, system=INSTRUCTION,
                             user=_message(payload), temperature=0.3, schema=SCHEMA, timeout=TIMEOUT)
    try:
        data = json.loads(reply.text)
    except ValueError:
        data = None
    if isinstance(data, dict) and set(data) == {"prompt", "note"}:
        text, note = data["prompt"], data["note"]
        if isinstance(text, str) and text.strip() and len(text) <= 8000 and isinstance(note, str):
            return {"text": text.strip(), "note": note.strip(), "model": reply.model, "cost_usd": reply.cost_usd}
    raise ApiError(502, "prompt_edit_bad_reply", "Провайдер вернул некорректный промт или комментарий.")


async def rewrite(payload: dict, *, actor: Actor, shot_id: int) -> dict:
    try:
        async with asyncio.timeout(TIMEOUT):
            return await asyncio.to_thread(generate, payload, actor, shot_id)
    except TimeoutError:
        raise ApiError(504, "prompt_edit_timeout", "ИИ-правка не ответила за 60 секунд. Повторите позже.") from None

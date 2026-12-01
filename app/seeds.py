"""Стартовые записи: реестр инструментов, каркасы этапов и инструкция генератора."""

from __future__ import annotations

import sqlite3

AUTHOR = "система"

# Все флаги — «не проверено» (NULL): подтверждает владелец в интерфейсе.
TOOLS = [
    ("nano_banana_2_1", "nano_banana_2_1", "image", None),
    ("nano_banana_pro", "nano_banana_pro", "image", None),
    ("veo_3", "Veo 3", "video", "Из ТЗ, не проверено: длительность фиксированная 8 с, лишнее режем на монтаже."),
    ("seedance", "Seedance", "video", None),
    ("kling", "Kling", "video", None),
    ("heygen", "HeyGen", "avatar", None),
]

INSTRUCTION_V1 = """You write one ready-to-use prompt for an image or video model: one stage of one shot.
Use the project passports, project rules and the shot plan as data.
Write in English, plain text, one paragraph, then one final "No ..." line.
Include only what is visible in this frame, what drives the motion, or what a project rule requires. Apply the selected outfit and light preset; skip passport details that are not visible at this shot size.
The first frame shows the start state only, never the result of the action.
Video prompts describe the motion of characters, camera and environment in the order it happens. Appearance, light and composition come from the attached frames; mention them only to keep them stable.
When objects change state, spell out the physical logic: what changes, where, and that nothing appears from nowhere.
One main action per shot. Camera: locked-off, or exactly one move with a direction.
Refer only to attached images, as "image 1", "image 2"..., and say what to take from each.
Turn every project rule that can affect this frame into a short clause. Default: no on-screen text, no speech, no music, unless the plan explicitly asks for visible text (quote it verbatim), dialogue or lip-sync.
Do not state duration or aspect ratio when the tool takes them as settings.
Usually 3-6 sentences. Return only the prompt."""

REAL_PEOPLE_RULE = ("Describe characters by their passport appearance and outfit. Never name real people, "
                    "even if the script, plan or voice-over mentions them.")

INSTRUCTION_V2 = INSTRUCTION_V1.replace(
    "\nDo not state duration", f"\n{REAL_PEOPLE_RULE}\nDo not state duration")

PLAN_INSTRUCTION = """You turn one shot of a video script into a shot plan. Prompts for image and video models are later written from this plan; a person reviews and edits it first.
Use the shot row as the main source. Use the script and the neighbouring shots for what happens before and after, the scene to choose the preset, the duration to judge how much can happen, the voice-over for meaning and sync.
Write every value in Russian, short and concrete: only what a camera can see. Refer to characters by their passport name. Never write names of real people.
Return one JSON object with exactly these keys:
"characters": list of {"id": passport id, "look": look id or null} for everyone visible in the shot; only ids from the passports
"preset": preset id or null
"framing": shot size and camera angle at the start
"start": who is where, poses and prop states BEFORE the event; never the result
"action": one main event and the reaction to it, in order, possible within the duration
"final": poses, prop states and composition visible AFTER the action is finished
"camera": "фиксированная" or exactly one move with a direction
"frame_mode": "first" when the video can be made from the first frame alone, "first_last" when the final pose must be exact, "loop" when the first and last frame are the same image
"on_screen_text": text that the script explicitly asks to show in the frame, verbatim, or null
"speech": line or lip-sync that the script explicitly gives to a visible character, or null; voice-over is not speech in the frame
"assumptions": list of strings: every word or place of the row that can be read in more than one way (figurative verbs, slang, unclear subject or object) and the reading you chose, as «"фраза" = как понято»
Return only the JSON object."""

PLAN_INSTRUCTION_V2 = PLAN_INSTRUCTION.replace(
    '"action": one main event and the reaction to it, in order, possible within the duration',
    '"action": exactly ONE main event and the reaction to it, possible within the duration. When the row has several '
    'events, keep only the key one, the event the shot is built towards; list every event you left out in "assumptions" '
    'as «опущено: …»',
).replace(
    '"camera": "фиксированная" or exactly one move with a direction',
    '"camera": "фиксированная"; only when the row itself describes a camera move, that one move with its direction',
)

PLAN_INSTRUCTION_V3 = PLAN_INSTRUCTION_V2.replace(
    '"framing": shot size and camera angle at the start',
    '"framing": shot size and angle at the start, without the word «камера»',
).replace(
    '"start": who is where, poses and prop states BEFORE the event; never the result',
    '"start": the neutral state before the event: who is where, ordinary poses and prop states. Nothing that anticipates the '
    'event or its result: no crouching, ducking, leaning, winding up or reacting that belongs to the action or the final',
).replace(
    'list every event you left out in "assumptions" as «опущено: …»',
    'every event you left out goes to "assumptions" as a separate string that starts with «опущено: »',
).replace(
    'and the reading you chose, as «"фраза" = как понято»',
    'and the reading you chose, as «"фраза" = как понято»; plus one «опущено: …» string per left-out event and nothing else',
)
assert all(x in PLAN_INSTRUCTION_V3 for x in ("starts with «опущено: »", "neutral state", "without the word «камера»"))

PLAN_INSTRUCTION_V4 = PLAN_INSTRUCTION_V3.replace(
    'and the reaction to it, possible within the duration.',
    'and the reaction to it, possible within the duration; name the hand, foot or body part that moves and the direction of '
    'the movement (left, right, up, down, towards whom).',
).replace(
    '"final": poses, prop states and composition visible AFTER the action is finished',
    '"final": poses, prop states and composition visible AFTER the action is finished, with the same hands and directions as in '
    'the action',
)
assert "name the hand" in PLAN_INSTRUCTION_V4 and "same hands and directions" in PLAN_INSTRUCTION_V4

PLAN_INSTRUCTION_V5 = PLAN_INSTRUCTION_V4.replace(
    'and the reading you chose, as «"фраза" = как понято»; plus one «опущено: …» string per left-out event and nothing else',
    'and the reading you chose, as «"точные слова строки" = как понято», one separate string for EVERY figurative verb or '
    'phrase (movement or contact named by metaphor, slang or a word with several meanings), also when the reading seems '
    'obvious; plus one «опущено: …» string per left-out event',
)
assert "EVERY figurative verb" in PLAN_INSTRUCTION_V5

IMAGE_RULES = ("Rules for this stage: use only details from the plan and the passports; do not invent poses, props or effects. "
               "Do not mention the camera, its movement or a lock-off; the only framing words allowed are shot size and angle.")
NO_REPEAT = ('Describe the final state once, in the "By the end" sentence only; the action before it says what happens, '
             "not how it ends.")

NO_APPEARANCE = ("Rules for this stage: describe only motion. Do not describe appearance, clothes, colors, location, light or "
                 "style at all: the model takes them from the frames. Call each character by a short role noun, for example "
                 "\"the boxer\", \"the girl\".")
SHORT_KEEP = ("Rules for this stage: in the \"Keep\" sentence give one short phrase per character, only constant features and "
              "outfit. Do not retell the passport; image 1 already shows everything else.")

SIMPLIFY_INSTRUCTION = """Rewrite the prompt below as a short neutral version for a retry after a false moderation block.
Keep the same characters, poses, main action, result, camera, location and light, and every reference to attached images exactly as written. Describe contact between characters plainly, without loaded or emphatic words. Do not add anything new and do not name real people.
Two to four sentences in one paragraph, then one final "No ..." line. Write in English. Return only the prompt."""

APPEARANCE_RULE = ("Carry appearance over in the passport's own words, translated literally: replace nothing and add nothing. "
                   "Never add racial, ethnic or national labels that the passport does not contain: «тёмная кожа» is "
                   "\"dark skin\", never \"Black man\".")
INSTRUCTION_V3 = INSTRUCTION_V2.replace(REAL_PEOPLE_RULE, f"{REAL_PEOPLE_RULE}\n{APPEARANCE_RULE}")
SIMPLIFY_INSTRUCTION_V2 = SIMPLIFY_INSTRUCTION.replace("Do not add anything new and do not name real people.",
                                                       f"Do not add anything new and do not name real people. {APPEARANCE_RULE}")
assert APPEARANCE_RULE in INSTRUCTION_V3 and APPEARANCE_RULE in SIMPLIFY_INSTRUCTION_V2

# (ключ, версия, текст, примечание)
TEMPLATES = [
    ("instruction", 1, INSTRUCTION_V1, "Из ТЗ 24.11.2026"),
    ("instruction", 2, INSTRUCTION_V2, "Добавлено: персонажи по паспорту, без имён реальных людей"),
    ("instruction", 3, INSTRUCTION_V3, "Внешность — словами паспорта, без расовых и этнических ярлыков"),
    ("first", 1, "[Shot size and angle]. [Characters, positions, poses and props at the START]. "
                 "[Location, light preset, key style traits]. [What to take from each attached image].\nNo ...",
     "Из ТЗ 24.11.2026"),
    ("last", 1, "Use image 1 as the base. Show [visible result: poses, positions, prop states]. "
                "Keep [specific appearance, outfit, location and light]. "
                "[If the camera moved: final angle and shot size].\nNo ...",
     "Из ТЗ 24.11.2026. Вложение 1 — выбранный первый кадр"),
    ("video_fl", 1, "[Action from the start pose → reaction → into the final pose]. "
                    "Camera [locked-off / one move with direction]. "
                    "End the shot in the composition of the last frame.\nNo ...",
     "Из ТЗ 24.11.2026. Первый + последний кадр"),
    ("video_f", 1, "From the starting frame, [main action → reaction]. Camera [...]. "
                   "By the end, [visible result].\nNo ...",
     "Из ТЗ 24.11.2026. Только первый кадр"),
    ("loop", 1, "Seamless loop, the first and last frame are the same image. [Only subtle motions]. "
                "Everything else stays still, locked-off camera.\nNo ...",
     "Из ТЗ 24.11.2026"),
    ("rework", 1, "Edit image 1: [fix from the comment]. Keep everything else unchanged.\nNo ...",
     "Из ТЗ 24.11.2026. Вложение 1 — текущий кадр шота, дальше референсы персонажей"),
    ("plan", 1, PLAN_INSTRUCTION, "Инструкция «Собрать план»"),
    ("plan", 2, PLAN_INSTRUCTION_V2, "Одно главное событие, остальное в допущения; камера по умолчанию фиксированная"),
    ("plan", 3, PLAN_INSTRUCTION_V3, "Старт нейтральный, без намёка на результат; «опущено: …» отдельными строками"),
    ("plan", 4, PLAN_INSTRUCTION_V4, "В действии и финале — какая рука и куда движение"),
    ("plan", 5, PLAN_INSTRUCTION_V5, "Прочтение каждого образного глагола — отдельной строкой в допущениях"),
    ("simplify", 1, SIMPLIFY_INSTRUCTION, "Кнопка «Упростить»: нейтральная версия после ложной блокировки"),
    ("simplify", 2, SIMPLIFY_INSTRUCTION_V2, "Внешность — словами паспорта, без расовых и этнических ярлыков"),
]


_V1 = {key: body for key, version, body, _ in TEMPLATES if version == 1}
TEMPLATES += [
    ("last", 2, f"{_V1['last']}\n\n{SHORT_KEEP}", "В «Keep» — только признаки и образ, по фразе на персонажа"),
    ("video_fl", 2, f"{_V1['video_fl']}\n\n{NO_APPEARANCE}", "Внешность не описывать, персонажи по роли"),
    ("video_f", 2, f"{_V1['video_f']}\n\n{NO_APPEARANCE}", "Внешность не описывать, персонажи по роли"),
]
TEMPLATES += [
    ("first", 2, f"{_V1['first']}\n\n{IMAGE_RULES}", "Только план и паспорта, без слов о камере"),
    ("last", 3, f"{_V1['last']}\n\n{IMAGE_RULES} {SHORT_KEEP.replace('Rules for this stage: ', '')}",
     "Только план и паспорта, без слов о камере; «Keep» коротко"),
    ("video_fl", 3, f"{_V1['video_fl']}\n\n{NO_APPEARANCE}", "То же, роль из паспорта вместо имени"),
    ("video_f", 3, f"{_V1['video_f']}\n\n{NO_APPEARANCE} {NO_REPEAT}", "Финал — один раз, во фразе «By the end…»"),
    ("loop", 2, f"{_V1['loop']}\n\n{NO_APPEARANCE}", "Как видео: без внешности, только движение"),
]


def seed(conn: sqlite3.Connection, ts: str) -> None:
    """Добавляет недостающие записи. Повторный вызов ничего не меняет и не возвращает удалённое."""
    for position, (code, name, kind, notes) in enumerate(TOOLS, 1):
        if not conn.execute("SELECT 1 FROM tools WHERE code = ? COLLATE NOCASE", (code,)).fetchone():
            conn.execute(
                "INSERT INTO tools (code, name, kind, notes, position, created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (code, name, kind, notes, position, ts, AUTHOR, ts, AUTHOR))
    for key, version, body, note in TEMPLATES:
        conn.execute("INSERT OR IGNORE INTO prompt_templates (key, version, body, note, author, author_kind, created_at) "
                     "VALUES (?, ?, ?, ?, ?, 'system', ?)", (key, version, body, note, AUTHOR, ts))

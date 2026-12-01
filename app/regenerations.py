"""Задания ИИ-правки на карточке и история расшифровок."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal, get_args

from fastapi import APIRouter, BackgroundTasks, Depends
from pydantic import BaseModel, ConfigDict, Field

from . import agent_audit, ai_settings, db, files, journal, llm, prompt_builder, prompt_editor, prompt_history
from .ai_providers import PROCESSES
from .auth import Actor, get_actor, recheck_generation, require_board_admin
from .config import settings
from .errors import KNOWN_FIELDS, ApiError, not_found
from .inputs import file_kind, project_path
from .prompts_api import BaseStage
from .repo import FILE_COLS, ensure_agent_can_write, get_project, get_shot, project_dir

log = logging.getLogger("uvicorn.error")
LEASE_MINUTES = 60
MAX_CALL_SECONDS = 40 * 60
MEDIA_PROMPTS = {"first_frame": "prompt_first", "last_frame": "prompt_last", "clip": "prompt_video"}
TARGETS = {"image": {"first_frame", "last_frame"}, "video": {"clip"}, "transcribe": {"audio"},
           "prompt": frozenset(get_args(BaseStage))}


class RegenerationIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    process: str
    target: str
    edit_request: str = Field(min_length=1, max_length=4000)
    version_id: int | None = Field(None, gt=0)
    text: str | None = Field(None, min_length=1, max_length=8000)
    rework_target: Literal["first", "last"] = "first"


KNOWN_FIELDS.update(RegenerationIn.model_fields)
router = APIRouter(tags=["ИИ-правка"])


def _expire(conn: sqlite3.Connection) -> None:
    conn.execute(
        "UPDATE regenerations SET status = 'failed', finished_at = ?, error = ? "
        "WHERE status IN ('queued', 'running') AND expires_at <= ?",
        (db.now(), "Задание прервано. Проверьте результат у провайдера перед повтором.", db.now()),
    )


def _finish(conn, actor, shot_id, job_id, result_id, current, model, cost):
    recheck_generation(actor)
    result = conn.execute(
        "UPDATE regenerations SET status = 'succeeded', finished_at = ?, result_id = ?, "
        "is_current = ?, model = ?, cost_usd = ? WHERE id = ? AND status = 'running'",
        (db.now(), result_id, int(current), model, cost, job_id),
    )
    if result.rowcount != 1:
        raise ApiError(409, "generation_expired", "Время выполнения задания истекло.")
    if not actor.is_human:
        agent_audit.record(conn, actor, "regeneration", "/api/shots/{shot_id}/regenerations", 200,
                           resources={"shot_id": shot_id, "job_id": job_id}, outcome="succeeded")


def _current_transcript(conn: sqlite3.Connection, shot_id: int):
    return conn.execute("SELECT id, text FROM transcript_versions WHERE shot_id = ? AND is_current = 1",
                        (shot_id,)).fetchone()


def _media_source(conn, root, file_id):
    if file_id is None:
        return None
    row = conn.execute("SELECT path FROM files WHERE id = ? AND deleted_at IS NULL", (file_id,)).fetchone()
    if not row:
        raise ApiError(409, "generation_source_unavailable", "Не найден исходный файл шота.")
    return root / project_path(root, row["path"], "source")


def _audio_snapshot(shot, project):
    return (shot["clip_id"], project["voiceover_file"], shot["tc_start"], shot["tc_end"])


def _audio_path(conn, shot, project, work: Path) -> Path:
    root = project_dir(project)
    if settings.ffmpeg and project["voiceover_file"] and shot["tc_start"] is not None and shot["tc_end"] is not None:
        start, end = shot["tc_start"], shot["tc_end"]
        if end <= start:
            raise ApiError(409, "generation_source_unavailable", "Нужны таймкоды шота и FFmpeg для отрезка озвучки.")
        source = root / project_path(root, project["voiceover_file"], "voiceover_file")
        if file_kind(source.name) != "audio":
            raise ApiError(409, "generation_source_unavailable", "В качестве озвучки нужен аудиофайл.")
    elif shot["clip_id"]:
        source = _media_source(conn, root, shot["clip_id"])
        if source.suffix.lower() in (".mp4", ".webm", ".m4v") or not settings.ffmpeg:
            return source
        start = end = None
    else:
        raise ApiError(409, "generation_source_unavailable", "Добавьте клип или озвучку проекта с таймкодами шота.")
    audio = work / "audio.mp3"
    args = [settings.ffmpeg, "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe"]
    if start is not None:
        args += ["-ss", str(start)]
    args += ["-i", str(source), "-vn"]
    if end is not None:
        args += ["-t", str(end - start)]
    try:
        subprocess.run([*args, "-fs", str(files._max_bytes()), str(audio)], stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        raise ApiError(422, "generation_audio_error", "Не удалось извлечь аудио шота.") from None
    return audio


def _prompt_job(conn, actor, shot, body, job_id):
    stage, shot_id = body.target, shot["id"]
    base = prompt_history.current_version(conn, shot_id, stage)
    if not base or base["id"] != body.version_id:
        raise ApiError(409, "prompt_changed", "Промт изменился до запуска. Откройте его текущую версию.")
    payload = prompt_builder.rewrite_context(conn, shot, stage, body.rework_target)
    reply = prompt_editor.generate({**payload, "current_prompt": body.text or base["text"],
                                    "edit_request": body.edit_request}, actor, shot_id)
    with db.tx(conn):
        shot = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, shot)
        latest = prompt_history.current_version(conn, shot_id, stage)
        eligible = latest is not None and latest["id"] == base["id"]
        text = reply["text"]
        extra = {"origin": "ai_edit", "author": actor.name, "author_kind": actor.kind,
                 "edit_request": body.edit_request, "note": reply["note"], "model": reply["model"],
                 "cost_usd": reply.get("cost_usd")}
        if eligible and (actor.is_human or not prompt_history.is_protected(conn, shot, stage)):
            version_id, current = prompt_history.save_version(conn, actor, shot, stage, text, **extra)
        else:
            version_id = prompt_history.add_version(conn, shot_id, stage, text, created_by=actor.name,
                                                    current=False, **extra)
            current = False
            journal.log(conn, actor, "prompt", project_id=shot["project_id"], shot_id=shot_id,
                        field=stage, new={"version_id": version_id, "current": False})
        _finish(conn, actor, shot_id, job_id, version_id, current, reply["model"], reply.get("cost_usd"))


def _media_job(conn, actor, shot, project, body, job_id):
    kind, shot_id = body.target, shot["id"]
    prompt_field = MEDIA_PROMPTS[kind]
    fields = {FILE_COLS[kind], "first_frame_id", "last_frame_id", prompt_field}
    snapshot = {field: shot[field] for field in fields}
    base = shot[prompt_field] or shot["description"] or ""
    text = "\n\n".join(filter(None, (base, body.edit_request)))
    root = project_dir(project)
    source = _media_source(conn, root, shot["first_frame_id"] if kind == "clip" else shot[FILE_COLS[kind]])
    target = files._prepare(shot_id, kind, actor)
    with TemporaryDirectory(prefix=".regeneration-", dir=target) as folder:
        part = Path(folder) / "result.part"
        reply = llm.run(conn, actor, purpose=f"regenerate:{kind}", shot_id=shot_id, process=body.process, user=text,
                        source=source, destination=part, max_bytes=files._max_bytes(), timeout=MAX_CALL_SECONDS)
        content_type = reply.media_type
        if reply.media_url:
            from .ai_providers.openai_compatible import private_request

            with private_request():
                _, content_type = asyncio.run(files._download(reply.media_url, part))
        if not part.is_file() or part.stat().st_size == 0:
            raise ApiError(502, "generation_missing_result", "Провайдер не вернул файл.")
        if part.stat().st_size > files._max_bytes():
            raise files._too_big()
        files._check_space(target, 0)
        files._commit_file(
            shot_id, kind, part, None, None, content_type, actor, snapshot=snapshot,
            on_saved=lambda conn, file_id, current: _finish(conn, actor, shot_id, job_id, file_id, current, reply.model, reply.cost_usd),
        )


def _transcription_job(conn, actor, shot, project, body, job_id):
    shot_id = shot["id"]
    base = _current_transcript(conn, shot_id)
    expected_audio = _audio_snapshot(shot, project)
    with TemporaryDirectory(prefix="mb-audio-") as folder:
        source = _audio_path(conn, shot, project, Path(folder))
        if source.stat().st_size > files._max_bytes():
            raise files._too_big()
        reply = llm.run(conn, actor, purpose="regenerate:audio", shot_id=shot_id, process="transcribe",
                        user=body.edit_request, source=source, timeout=MAX_CALL_SECONDS)
    with db.tx(conn):
        shot = get_shot(conn, shot_id)
        ensure_agent_can_write(actor, shot)
        project = get_project(conn, shot["project_id"])
        current = _current_transcript(conn, shot_id) == base and _audio_snapshot(shot, project) == expected_audio
        if current:
            conn.execute("UPDATE transcript_versions SET is_current = 0 WHERE shot_id = ? AND is_current = 1", (shot_id,))
        version = conn.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM transcript_versions WHERE shot_id = ?",
                               (shot_id,)).fetchone()[0]
        result = conn.execute(
            "INSERT INTO transcript_versions (shot_id, version, text, is_current, created_at, created_by) "
            "VALUES (?, ?, ?, ?, ?, ?)", (shot_id, version, reply.text, int(current), db.now(), actor.name),
        ).lastrowid
        journal.log(conn, actor, "transcript", project_id=shot["project_id"], shot_id=shot_id,
                    new={"version_id": result, "current": current})
        _finish(conn, actor, shot_id, job_id, result, current, reply.model, reply.cost_usd)


def execute(job_id: int, shot_id: int, actor: Actor, body: RegenerationIn) -> None:
    with closing(db.connect()) as conn:
        claimed = conn.execute(
            "UPDATE regenerations SET status = 'running', started_at = ?, expires_at = ? "
            "WHERE id = ? AND status = 'queued' AND expires_at > ?",
            (db.now(), db.now_plus(LEASE_MINUTES), job_id, db.now()),
        )
        if not claimed.rowcount:
            return
        try:
            recheck_generation(actor)
            shot = get_shot(conn, shot_id)
            ensure_agent_can_write(actor, shot)
            project = get_project(conn, shot["project_id"])
            if body.process == "prompt":
                _prompt_job(conn, actor, shot, body, job_id)
            elif body.process == "transcribe":
                _transcription_job(conn, actor, shot, project, body, job_id)
            else:
                _media_job(conn, actor, shot, project, body, job_id)
        except Exception as exc:
            error = exc.message if isinstance(exc, ApiError) else "Не удалось закончить задание."
            if isinstance(exc, ApiError) and (reason := exc.details.get("reason")):
                error = f"{error} ({reason})"
            if not isinstance(exc, ApiError):
                log.error("Ошибка задачи ИИ %s: %s", job_id, type(exc).__name__)
            with db.tx(conn):
                result = conn.execute("UPDATE regenerations SET status = 'failed', finished_at = ?, error = ? "
                                      "WHERE id = ? AND status = 'running'", (db.now(), error, job_id))
                if result.rowcount and not actor.is_human:
                    agent_audit.record(conn, actor, "regeneration", "/api/shots/{shot_id}/regenerations",
                                       exc.status if isinstance(exc, ApiError) else 500,
                                       resources={"shot_id": shot_id, "job_id": job_id}, outcome="failed")


@router.post("/api/shots/{shot_id}/regenerations", status_code=202)
def start(shot_id: int, body: RegenerationIn, background: BackgroundTasks,
          actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    if body.target not in TARGETS.get(body.process, ()):
        raise ApiError(422, "generation_invalid_target", "Эта цель недоступна для выбранного процесса.")
    shot = get_shot(conn, shot_id)
    ensure_agent_can_write(actor, shot)
    if body.process == "prompt":
        base = prompt_history.current_version(conn, shot_id, body.target)
        if not base or base["id"] != body.version_id:
            raise ApiError(409, "prompt_changed", "Откройте текущую версию промта перед ИИ-правкой.")
    elif body.version_id is not None or body.text is not None:
        raise ApiError(422, "generation_invalid_target", "Исходный текст и версия задаются только для промтов.")
    if body.process in ("image", "video"):
        files.check_upload_allowed(actor, shot, body.target)
    llm._selection(conn, body.process)
    with db.tx(conn):
        _expire(conn)
        active = conn.execute("SELECT id FROM regenerations WHERE shot_id = ? AND process = ? AND target = ? "
                              "AND status IN ('queued', 'running')", (shot_id, body.process, body.target)).fetchone()
        if active is not None:
            raise ApiError(409, "generation_already_running", "Для этой цели уже запущено задание.", id=active[0])
        job_id = conn.execute(
            "INSERT INTO regenerations (shot_id, process, target, edit_request, status, actor, created_at, expires_at) "
            "VALUES (?, ?, ?, ?, 'queued', ?, ?, ?)",
            (shot_id, body.process, body.target, body.edit_request, actor.name, db.now(), db.now_plus(LEASE_MINUTES)),
        ).lastrowid
    background.add_task(execute, job_id, shot_id, actor, body)
    return {"id": job_id, "status": "queued"}


@router.get("/api/shots/{shot_id}/regenerations")
def list_jobs(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    shot = get_shot(conn, shot_id)
    project = get_project(conn, shot["project_id"])
    _expire(conn)
    rows = conn.execute(
        "SELECT id, process, target, edit_request, status, actor, created_at, started_at, finished_at, "
        "result_id, is_current, model, cost_usd, error FROM regenerations WHERE shot_id = ? ORDER BY id DESC LIMIT 100",
        (shot_id,),
    ).fetchall()
    available = {}
    routing = ai_settings.load(conn)
    providers = ai_settings.catalog(llm.settings, routing)
    for process in PROCESSES:
        try:
            choice, provider = ai_settings._select(routing, providers, process, llm.settings)
            available[process] = bool(provider.url and (choice.provider != ai_settings.LEGACY_PROVIDER or provider.key))
        except ApiError:
            available[process] = False
    audio = bool(shot["clip_id"] or (project["voiceover_file"] and shot["tc_start"] is not None
                                    and shot["tc_end"] is not None and settings.ffmpeg))
    return {"items": [dict(row) for row in rows], "available": available, "has_audio": audio}


@router.get("/api/shots/{shot_id}/transcripts")
def transcripts(shot_id: int, _actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    get_shot(conn, shot_id)
    rows = conn.execute("SELECT * FROM transcript_versions WHERE shot_id = ? ORDER BY version DESC", (shot_id,))
    return {"items": [dict(row) for row in rows]}


@router.post("/api/transcripts/{version_id}/make-current")
def make_current(version_id: int, actor: Actor = Depends(get_actor), conn=Depends(db.get_db)) -> dict:
    require_board_admin(actor, "Выбрать текущую расшифровку")
    with db.tx(conn):
        row = conn.execute("SELECT shot_id, is_current FROM transcript_versions WHERE id = ?", (version_id,)).fetchone()
        if not row:
            raise not_found("Версия расшифровки", version_id)
        shot = get_shot(conn, row["shot_id"])
        if not row["is_current"]:
            conn.execute("UPDATE transcript_versions SET is_current = 0 WHERE shot_id = ? AND is_current = 1",
                         (shot["id"],))
            conn.execute("UPDATE transcript_versions SET is_current = 1 WHERE id = ?", (version_id,))
            journal.log(conn, actor, "transcript_current", project_id=shot["project_id"], shot_id=shot["id"],
                        new={"version_id": version_id})
    return {"id": version_id, "current": True}

"""SQLite: схема, подключение, транзакции.

База — один файл MONTAGE_ROOT/_data/montage.db. Файлы кадров и видео лежат
в папках проектов, в базе только пути к ним (относительно папки проекта).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from typing import Iterator

from . import events
from .config import settings

SCHEMA_VERSION = 18

# Изменения схемы для уже созданной базы: номер версии → SQL.
MIGRATIONS = {
    # Коды шотов хранятся с исходным регистром (D3a), уникальность — без учёта регистра.
    2: """
        DROP INDEX IF EXISTS shots_code;
        CREATE UNIQUE INDEX shots_code ON shots(project_id, code COLLATE NOCASE) WHERE deleted_at IS NULL;
    """,
    # Сведения о файле от ffprobe: размер кадра, длительность, fps.
    3: lambda conn: _add_column(conn, "files", "media", "TEXT"),
    # Сборщик промтов: паспорта, планы шотов, реестр инструментов, история промтов. Только добавление.
    4: lambda conn: _migrate_prompts(conn),
    # Сборщик: учёт вызовов модели, предложенные версии промтов, инструкции плана и упрощения.
    5: lambda conn: _migrate_builder(conn),
    # Новые версии каркасов (правленные вручную не трогаем: INSERT OR IGNORE по ключу и версии).
    6: lambda conn: _seed_tx(conn),
    # Роль персонажа (ключ role в паспорте появится при первом сохранении) и новые каркасы.
    7: lambda conn: _migrate_roles(conn),
    # Инструкция плана v4: какая рука и куда движение.
    8: lambda conn: _seed_tx(conn),
    # Цепочка: первый кадр, извлечённый из видео другого шота, помнит это видео.
    9: lambda conn: _add_column(conn, "files", "chain_clip_id", "INTEGER"),
    # Видео в режиме «первый + последний» помнит, из какого последнего кадра сделано.
    10: lambda conn: _add_column(conn, "files", "based_on_last_id", "INTEGER"),
    # Инструкции: образные глаголы в плане, внешность словами паспорта.
    11: lambda conn: _seed_tx(conn),
    # Запрос владельца и комментарий модели для каждой версии ИИ-правки.
    12: lambda conn: _migrate_prompt_edits(conn),
    13: lambda conn: _add_column(conn, "files", "trash_batch", "TEXT"),
    14: lambda conn: _add_column(conn, "projects", "timestamps_file", "TEXT"),
    16: lambda conn: _migrate_ai_prompt(conn),
}


def _migrate_ai_prompt(conn: sqlite3.Connection) -> None:
    from .ai_settings import migrate_prompt_default

    migrate_prompt_default(conn)


def _add_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """ALTER TABLE … ADD COLUMN, если такой колонки ещё нет (повторный запуск безопасен)."""
    if column not in {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _migrate_prompt_edits(conn: sqlite3.Connection) -> None:
    with tx(conn):
        _add_column(conn, "prompt_versions", "edit_request", "TEXT")
        _add_column(conn, "prompt_versions", "note", "TEXT")


def _migrate_prompts(conn: sqlite3.Connection) -> None:
    """Версия 4. Одной транзакцией: либо всё, либо ничего. Повторный запуск безопасен."""
    from .passports import upgrade_characters
    from .prompt_history import migrate_legacy
    from .seeds import seed

    conn.execute("BEGIN IMMEDIATE")
    try:
        _add_column(conn, "projects", "style_palette", "TEXT")
        _add_column(conn, "projects", "style_framing", "TEXT")
        _add_column(conn, "projects", "style_camera", "TEXT")
        _add_column(conn, "projects", "style_presets", "TEXT NOT NULL DEFAULT '[]'")
        _add_column(conn, "projects", "style_ref_roles", "TEXT NOT NULL DEFAULT '{}'")
        _add_column(conn, "files", "based_on_first_id", "INTEGER")
        seed(conn, now())
        for pid, raw in conn.execute("SELECT id, characters FROM projects").fetchall():
            stored = json.loads(raw or "[]")
            upgraded = upgrade_characters(stored)
            if upgraded != stored:
                conn.execute("UPDATE projects SET characters = ? WHERE id = ?",
                             (json.dumps(upgraded, ensure_ascii=False), pid))
        migrate_legacy(conn, settings.human_name)
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _migrate_roles(conn: sqlite3.Connection) -> None:
    from .seeds import seed

    conn.execute("BEGIN IMMEDIATE")
    try:
        for pid, raw in conn.execute("SELECT id, characters FROM projects").fetchall():
            stored = json.loads(raw or "[]")
            if any("role" not in c for c in stored):
                conn.execute("UPDATE projects SET characters = ? WHERE id = ?",
                             (json.dumps([{**c, "role": c.get("role")} for c in stored], ensure_ascii=False), pid))
        seed(conn, now())
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _seed_tx(conn: sqlite3.Connection) -> None:
    from .seeds import seed

    conn.execute("BEGIN IMMEDIATE")
    try:
        seed(conn, now())
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


def _migrate_builder(conn: sqlite3.Connection) -> None:
    """Версия 5. Таблица llm_calls создаётся в SCHEMA, здесь — колонка и стартовые каркасы."""
    from .seeds import seed

    conn.execute("BEGIN IMMEDIATE")
    try:
        _add_column(conn, "prompt_versions", "proposed", "INTEGER NOT NULL DEFAULT 0")
        seed(conn, now())
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id               INTEGER PRIMARY KEY,
    folder           TEXT NOT NULL,
    name             TEXT NOT NULL,
    client           TEXT,
    client_link      TEXT,
    deadline_preview TEXT,
    deadline_final   TEXT,
    budget_amount    REAL,
    budget_currency  TEXT,
    budget_note      TEXT,
    brief            TEXT,
    format_resolution TEXT,
    format_fps       REAL,
    format_aspect    TEXT,
    duration         TEXT,
    voiceover_file   TEXT,
    timestamps_file  TEXT,
    script_file      TEXT,
    script_text      TEXT,
    characters       TEXT NOT NULL DEFAULT '[]',
    style_text       TEXT,
    style_images     TEXT NOT NULL DEFAULT '[]',
    style_palette    TEXT,
    style_framing    TEXT,
    style_camera     TEXT,
    style_presets    TEXT NOT NULL DEFAULT '[]',
    style_ref_roles  TEXT NOT NULL DEFAULT '{}',
    rules            TEXT NOT NULL DEFAULT '[]',
    notes            TEXT,
    created_at       TEXT NOT NULL,
    created_by       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    updated_by       TEXT NOT NULL,
    deleted_at       TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS projects_folder ON projects(folder) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS shots (
    id               INTEGER PRIMARY KEY,
    project_id       INTEGER NOT NULL REFERENCES projects(id),
    code             TEXT NOT NULL,
    position         INTEGER NOT NULL,
    tc_start         REAL,
    tc_end           REAL,
    shot_type        TEXT,
    voiceover_text   TEXT,
    scene            TEXT,
    description      TEXT,
    prompt_first     TEXT,
    prompt_last      TEXT,
    prompt_video     TEXT,
    tool             TEXT,
    status           TEXT NOT NULL DEFAULT 'draft',
    rework_target    TEXT,
    rework_comment   TEXT,
    qa               TEXT NOT NULL DEFAULT '{}',
    assignee         TEXT,
    cost_credits     REAL,
    first_frame_id   INTEGER,
    last_frame_id    INTEGER,
    clip_id          INTEGER,
    approved_path    TEXT,
    approved_file_id INTEGER,
    claimed_by       TEXT,
    claimed_until    TEXT,
    created_at       TEXT NOT NULL,
    created_by       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    updated_by       TEXT NOT NULL,
    deleted_at       TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS shots_code ON shots(project_id, code COLLATE NOCASE) WHERE deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS shots_order ON shots(project_id, position);

CREATE TABLE IF NOT EXISTS files (
    id            INTEGER PRIMARY KEY,
    shot_id       INTEGER NOT NULL REFERENCES shots(id),
    kind          TEXT NOT NULL,
    version       INTEGER NOT NULL,
    path          TEXT NOT NULL,
    original_name TEXT,
    source_url    TEXT,
    size_bytes    INTEGER NOT NULL,
    media         TEXT,
    based_on_first_id INTEGER,
    chain_clip_id INTEGER,
    based_on_last_id INTEGER,
    trash_batch   TEXT,
    created_at    TEXT NOT NULL,
    created_by    TEXT NOT NULL,
    deleted_at    TEXT
);
CREATE INDEX IF NOT EXISTS files_shot ON files(shot_id, kind, version);

CREATE TABLE IF NOT EXISTS comments (
    id         INTEGER PRIMARY KEY,
    shot_id    INTEGER NOT NULL REFERENCES shots(id),
    author     TEXT NOT NULL,
    kind       TEXT NOT NULL,
    text       TEXT,
    qa         TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS comments_shot ON comments(shot_id, id);

CREATE TABLE IF NOT EXISTS journal (
    id          INTEGER PRIMARY KEY,
    ts          TEXT NOT NULL,
    actor       TEXT NOT NULL,
    actor_kind  TEXT NOT NULL,
    via         TEXT NOT NULL,
    project_id  INTEGER,
    shot_id     INTEGER,
    action      TEXT NOT NULL,
    field       TEXT,
    old_value   TEXT,
    new_value   TEXT
);
CREATE INDEX IF NOT EXISTS journal_project ON journal(project_id, id);
CREATE INDEX IF NOT EXISTS journal_shot ON journal(shot_id, id);

CREATE TABLE IF NOT EXISTS regenerations (
    id           INTEGER PRIMARY KEY,
    shot_id      INTEGER NOT NULL REFERENCES shots(id),
    process      TEXT NOT NULL,
    target       TEXT NOT NULL,
    edit_request TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed')),
    actor        TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    started_at   TEXT,
    finished_at  TEXT,
    result_id    INTEGER,
    is_current   INTEGER,
    model        TEXT,
    cost_usd     REAL,
    error        TEXT
);
CREATE INDEX IF NOT EXISTS regenerations_shot ON regenerations(shot_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS regeneration_running ON regenerations(shot_id, process, target)
    WHERE status IN ('queued', 'running');

CREATE TABLE IF NOT EXISTS transcript_versions (
    id           INTEGER PRIMARY KEY,
    shot_id      INTEGER NOT NULL REFERENCES shots(id),
    version      INTEGER NOT NULL,
    text         TEXT NOT NULL,
    is_current   INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    UNIQUE (shot_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS transcripts_current ON transcript_versions(shot_id) WHERE is_current = 1;

CREATE TABLE IF NOT EXISTS ai_settings (
    id      INTEGER PRIMARY KEY CHECK (id = 1),
    routing TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_audit (
    id        INTEGER PRIMARY KEY,
    ts        TEXT NOT NULL,
    actor     TEXT NOT NULL,
    role      TEXT NOT NULL,
    action    TEXT NOT NULL,
    target    TEXT NOT NULL,
    status    INTEGER NOT NULL,
    resources TEXT NOT NULL,
    outcome   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS agent_audit_actor ON agent_audit(actor, id);

CREATE TABLE IF NOT EXISTS agent_activity (
    name         TEXT PRIMARY KEY,
    last_seen_at TEXT NOT NULL
);

-- Реестр инструментов. Флаг: NULL — не проверено, 1 — да, 0 — нет.
CREATE TABLE IF NOT EXISTS tools (
    id             INTEGER PRIMARY KEY,
    code           TEXT NOT NULL,
    name           TEXT NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('image', 'video', 'avatar')),
    first_frame    INTEGER,
    last_frame     INTEGER,
    max_refs       INTEGER,
    aspect_param   INTEGER,
    duration_mode  TEXT CHECK (duration_mode IN ('param', 'fixed')),
    duration_fixed REAL,
    audio          INTEGER,
    notes          TEXT,
    position       INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    created_by     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    updated_by     TEXT NOT NULL,
    deleted_at     TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS tools_code ON tools(code COLLATE NOCASE) WHERE deleted_at IS NULL;

-- План шота: каждая запись — новая версия, действует последняя.
CREATE TABLE IF NOT EXISTS shot_plans (
    id          INTEGER PRIMARY KEY,
    shot_id     INTEGER NOT NULL REFERENCES shots(id),
    version     INTEGER NOT NULL,
    data        TEXT NOT NULL,
    author      TEXT NOT NULL,
    author_kind TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (shot_id, version)
);

-- Каркасы этапов и инструкция генератора: правка — новая версия, действует последняя.
CREATE TABLE IF NOT EXISTS prompt_templates (
    id          INTEGER PRIMARY KEY,
    key         TEXT NOT NULL,
    version     INTEGER NOT NULL,
    body        TEXT NOT NULL,
    note        TEXT,
    author      TEXT NOT NULL,
    author_kind TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (key, version)
);

-- История промтов. Текущий текст — в shots.prompt_*, здесь — все версии и из чего собраны.
CREATE TABLE IF NOT EXISTS prompt_versions (
    id           INTEGER PRIMARY KEY,
    shot_id      INTEGER NOT NULL REFERENCES shots(id),
    stage        TEXT NOT NULL,
    version      INTEGER NOT NULL,
    text         TEXT NOT NULL,
    origin       TEXT NOT NULL,
    author       TEXT NOT NULL,
    author_kind  TEXT NOT NULL,
    is_current   INTEGER NOT NULL DEFAULT 0,
    proposed     INTEGER NOT NULL DEFAULT 0,
    plan_version INTEGER,
    templates    TEXT,
    inputs       TEXT,
    input_hash   TEXT,
    attachments  TEXT,
    model        TEXT,
    cost_usd     REAL,
    edit_request TEXT,
    note         TEXT,
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL,
    UNIQUE (shot_id, stage, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS prompt_versions_current ON prompt_versions(shot_id, stage) WHERE is_current = 1;

-- Учёт вызовов модели: сколько стоило и кто запустил. Тексты запросов здесь не хранятся.
CREATE TABLE IF NOT EXISTS llm_calls (
    id         INTEGER PRIMARY KEY,
    ts         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    purpose    TEXT NOT NULL,
    shot_id    INTEGER,
    model      TEXT NOT NULL,
    status     TEXT NOT NULL,
    tokens_in  INTEGER,
    tokens_out INTEGER,
    cost_usd   REAL,
    seconds    REAL
);

-- Вложения этапа, заданные вручную. Нет строк — список собирается автоматически.
CREATE TABLE IF NOT EXISTS shot_attachments (
    id         INTEGER PRIMARY KEY,
    shot_id    INTEGER NOT NULL REFERENCES shots(id),
    stage      TEXT NOT NULL,
    number     INTEGER NOT NULL,
    file_id    INTEGER REFERENCES files(id),
    path       TEXT,
    role       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    UNIQUE (shot_id, stage, number),
    CHECK ((file_id IS NULL) <> (path IS NULL))
);
"""

_init_lock = threading.Lock()
_initialized = False


def now() -> str:
    """Текущее время UTC в ISO-формате: 2026-11-18T02:14:35Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def now_plus(minutes: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def init() -> None:
    """Создаёт папку данных и таблицы. Повторный вызов ничего не меняет."""
    global _initialized
    if _initialized:
        return
    with _init_lock:
        if _initialized:
            return
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(settings.db_path, isolation_level=None)
        try:
            if settings.desktop_home:
                _backup_desktop_schema(conn)
            conn.execute("PRAGMA journal_mode = WAL")
            apply_schema(conn)
        finally:
            conn.close()
        _initialized = True


def _backup_desktop_schema(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise RuntimeError("This database belongs to a newer version of Montage Board.")
    if not 0 < version < SCHEMA_VERSION:
        return
    settings.backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
    with closing(sqlite3.connect(settings.backup_dir / f"montage-v{version}-{stamp}.db")) as target:
        conn.backup(target)
        if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise RuntimeError("Could not verify the pre-update database backup.")


def apply_schema(conn: sqlite3.Connection) -> None:
    """Создаёт таблицы и догоняет старую базу миграциями до SCHEMA_VERSION."""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    conn.executescript(SCHEMA)
    for number in sorted(MIGRATIONS):
        if 0 < version < number:  # новая база сразу создаётся по актуальной схеме
            step = MIGRATIONS[number]
            step(conn) if callable(step) else conn.executescript(step)
    if version == 0:
        from .seeds import seed
        seed(conn, now())
    from .ai_settings import seed as seed_ai_settings

    seed_ai_settings(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def connect() -> sqlite3.Connection:
    init()
    conn = sqlite3.connect(
        settings.db_path, isolation_level=None, check_same_thread=False, timeout=15
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Транзакция с блокировкой на запись сразу (BEGIN IMMEDIATE): без гонок за номер версии."""
    conn.execute("BEGIN IMMEDIATE")
    events.begin(conn)
    try:
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        events.rollback(conn)
        raise
    else:
        events.commit(conn)  # подписчики узнают об изменениях только после записи на диск


def get_db() -> Iterator[sqlite3.Connection]:
    """Зависимость FastAPI: своё подключение на каждый запрос."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()

-- Схема версии 3 (до сборщика промтов) — для проверки миграции.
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
    script_file      TEXT,
    script_text      TEXT,
    characters       TEXT NOT NULL DEFAULT '[]',
    style_text       TEXT,
    style_images     TEXT NOT NULL DEFAULT '[]',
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

CREATE TABLE IF NOT EXISTS agent_activity (
    name         TEXT PRIMARY KEY,
    last_seen_at TEXT NOT NULL
);

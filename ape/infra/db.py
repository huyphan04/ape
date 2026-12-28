"""SQLite schema + migrations (ADR-003). Single file, WAL mode."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 3  # v3: + projects.repo_url, projects.prompt

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    objective  TEXT NOT NULL,
    workspace  TEXT NOT NULL,
    repo_url   TEXT NOT NULL DEFAULT '',
    prompt     TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'intake',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS requirements (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(id),
    seq          INTEGER NOT NULL,
    text         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'requirement',  -- requirement | acceptance
    mandatory    INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL DEFAULT 'open',          -- open | met | unmet
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id               TEXT PRIMARY KEY,
    project_id       TEXT NOT NULL REFERENCES projects(id),
    parent_id        TEXT,
    seq              INTEGER NOT NULL,
    title            TEXT NOT NULL,
    role             TEXT NOT NULL,                     -- architect|researcher|developer|tester|reviewer|verifier
    description      TEXT NOT NULL DEFAULT '',
    expected_outcome TEXT NOT NULL DEFAULT '',
    requirement_id   TEXT,
    status           TEXT NOT NULL DEFAULT 'PENDING',
    depth            INTEGER NOT NULL DEFAULT 0,
    mandatory        INTEGER NOT NULL DEFAULT 1,
    test_command     TEXT,
    verify_command   TEXT,
    started_at       TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_deps (
    task_id    TEXT NOT NULL REFERENCES tasks(id),
    depends_on TEXT NOT NULL REFERENCES tasks(id),
    PRIMARY KEY (task_id, depends_on)
);

CREATE TABLE IF NOT EXISTS task_transitions (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id    TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state   TEXT NOT NULL,
    reason     TEXT NOT NULL DEFAULT '',
    at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    task_id    TEXT,
    kind       TEXT NOT NULL,
    payload    TEXT NOT NULL DEFAULT '{}',
    at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS evidence (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    task_id    TEXT NOT NULL,
    kind       TEXT NOT NULL,               -- test_run | review | verification | acceptance
    passed     INTEGER NOT NULL,
    summary    TEXT NOT NULL DEFAULT '',
    payload    TEXT NOT NULL DEFAULT '{}',
    at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    task_id    TEXT,
    git_commit TEXT,
    reason     TEXT NOT NULL DEFAULT '',
    at         TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS inference_calls (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id        TEXT NOT NULL,
    task_id           TEXT,
    role              TEXT,
    model             TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    latency_ms        INTEGER,
    status            TEXT NOT NULL,        -- ok | timeout | error | cancelled
    error             TEXT,
    at                TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS error_signatures (
    project_id TEXT NOT NULL,
    task_id    TEXT NOT NULL,
    signature  TEXT NOT NULL,
    count      INTEGER NOT NULL DEFAULT 0,
    first_at   TEXT NOT NULL,
    last_at    TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (project_id, task_id, signature)
);

CREATE TABLE IF NOT EXISTS policy (
    project_id TEXT NOT NULL,
    key        TEXT NOT NULL,
    value      TEXT NOT NULL,
    PRIMARY KEY (project_id, key)
);

CREATE TABLE IF NOT EXISTS counters (
    project_id TEXT NOT NULL,
    name       TEXT NOT NULL,
    used       INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (project_id, name)
);

CREATE TABLE IF NOT EXISTS conversations (
    id             TEXT PRIMARY KEY,
    project_id     TEXT NOT NULL REFERENCES projects(id),
    external_id    TEXT,
    kind           TEXT NOT NULL DEFAULT 'dsh',
    started_at     TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    resume_payload TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS control (
    project_id    TEXT PRIMARY KEY,
    desired_state TEXT NOT NULL DEFAULT 'idle',   -- idle | run | paused | stopped
    generation    INTEGER NOT NULL DEFAULT 0,
    reason        TEXT NOT NULL DEFAULT '',
    updated_at    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id, status);
CREATE INDEX IF NOT EXISTS idx_events_project ON events(project_id, id);
CREATE INDEX IF NOT EXISTS idx_events_project_task ON events(project_id, task_id, id);
CREATE INDEX IF NOT EXISTS idx_evidence_task ON evidence(task_id, kind);
CREATE INDEX IF NOT EXISTS idx_checkpoints_project ON checkpoints(project_id, id);
CREATE INDEX IF NOT EXISTS idx_inference_project ON inference_calls(project_id, id);
"""


def connect(db_path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    # The backend serves handler threads, a runner thread, and a broker thread
    # from separate Store connections (rfc-v2.1 §3). Handler threads sharing
    # the API connection are serialized by ApeServer.store_lock; file-level
    # contention is handled by WAL + busy_timeout.
    return conn


def migrate(conn: sqlite3.Connection) -> int:
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if row is None:
        conn.execute("INSERT INTO meta(key,value) VALUES('schema_version',?)",
                     (str(SCHEMA_VERSION),))
        conn.commit()
        return SCHEMA_VERSION
    version = int(row["value"])
    if version < 3:
        cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(projects)").fetchall()
        }
        if "repo_url" not in cols:
            conn.execute(
                "ALTER TABLE projects ADD COLUMN repo_url TEXT NOT NULL DEFAULT ''"
            )
        if "prompt" not in cols:
            conn.execute(
                "ALTER TABLE projects ADD COLUMN prompt TEXT NOT NULL DEFAULT ''"
            )
        conn.execute(
            "UPDATE meta SET value=? WHERE key='schema_version'",
            (str(SCHEMA_VERSION),),
        )
        conn.commit()
        return SCHEMA_VERSION
    return version
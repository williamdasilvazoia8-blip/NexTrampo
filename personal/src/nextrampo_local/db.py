"""SQLite storage (stdlib only). One file, private to the user."""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS profile_versions (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL,
    source TEXT,
    is_current INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS contact (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    data TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL UNIQUE,
    config TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    min_interval_hours REAL NOT NULL,
    last_sync_at TEXT,
    last_status TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    source_name TEXT,
    external_id TEXT NOT NULL,
    url TEXT NOT NULL,
    canonical_url TEXT,
    apply_url TEXT,
    company TEXT NOT NULL,
    company_norm TEXT,
    title TEXT NOT NULL,
    title_norm TEXT,
    description_text TEXT,
    location TEXT,
    countries TEXT,
    work_mode TEXT,
    employment_type TEXT,
    seniority TEXT,
    salary_min REAL,
    salary_max REAL,
    salary_currency TEXT,
    salary_period TEXT,
    posted_at TEXT,
    valid_through TEXT,
    language TEXT,
    attribution TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    missed_syncs INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'open',
    content_hash TEXT,
    fingerprint TEXT,
    duplicate_of INTEGER,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs (fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);
CREATE TABLE IF NOT EXISTS job_requirements (
    content_hash TEXT NOT NULL,
    extractor TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (content_hash, extractor)
);
CREATE TABLE IF NOT EXISTS matches (
    job_id INTEGER NOT NULL,
    profile_version INTEGER NOT NULL,
    score INTEGER NOT NULL,
    label TEXT NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, profile_version)
);
CREATE TABLE IF NOT EXISTS transferable (
    job_id INTEGER NOT NULL,
    profile_version INTEGER NOT NULL,
    data TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, profile_version)
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    profile_version INTEGER NOT NULL,
    plan TEXT NOT NULL,
    validation TEXT NOT NULL,
    paths TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'draft',
    generator TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY,
    job_id INTEGER NOT NULL UNIQUE,
    status TEXT NOT NULL,
    resume_doc INTEGER,
    letter_doc INTEGER,
    applied_at TEXT,
    updated_at TEXT NOT NULL,
    notes TEXT
);
CREATE TABLE IF NOT EXISTS application_events (
    id INTEGER PRIMARY KEY,
    application_id INTEGER NOT NULL,
    from_status TEXT,
    to_status TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    note TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY,
    task TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    cached INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS llm_cache (
    key TEXT PRIMARY KEY,
    task TEXT NOT NULL,
    response TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    action TEXT NOT NULL,
    target TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def connect(path: Path) -> sqlite3.Connection:
    new = not path.exists()
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    if new:
        os.chmod(path, 0o600)
    return conn


def dumps(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def loads(value: str | None) -> Any:
    return json.loads(value) if value else None


def audit(conn: sqlite3.Connection, action: str, target: str = "", details: Any = None) -> None:
    conn.execute(
        "INSERT INTO audit_log (action, target, details, created_at) VALUES (?, ?, ?, ?)",
        (action, target, dumps(details) if details is not None else None, now()),
    )

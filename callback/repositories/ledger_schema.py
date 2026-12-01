"""Ledger tables and the one place that opens a SQLite ledger.

The SQLite DDL stays hand-written text so a ledger.db made here is what older callbacks made
(and read) before. `metadata` describes the same three tables for SQLAlchemy Core queries and for
building a fresh Postgres schema in tests; Alembic owns the real Postgres schema.

`runs.pdf_key` and the profile tables arrive with revision 0002. The SQLite DDL below stays at
baseline on purpose: a ledger only gets them when the user runs `callback migrate`, so code
that touches them first checks they exist.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from sqlalchemy import (
    Column,
    Connection,
    Engine,
    ForeignKey,
    Index,
    Integer,
    MetaData,
    Table,
    Text,
    create_engine,
    event,
    func,
)
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from callback.config import paths

_log = logging.getLogger(__name__)

_BUSY_TIMEOUT_S = 5.0

metadata = MetaData()

jobs = Table(
    "jobs",
    metadata,
    Column("job_key", Text, primary_key=True),
    Column("url", Text),
    Column("company", Text),
    Column("title", Text),
    Column("salary_range", Text),
    Column("first_seen", Text, nullable=False),
)
runs = Table(
    "runs",
    metadata,
    Column("session_id", Text, primary_key=True),
    Column("job_key", Text, ForeignKey("jobs.job_key"), nullable=False),
    Column("finalized_at", Text, nullable=False),
    Column("jd_text", Text),
    Column("keywords", Text),
    Column("tailored_resume_text", Text),
    Column("pdf_path", Text),
    Column("pdf_key", Text),  # revision 0002; absent from a ledger that has not migrated
    Column("render_page_count", Integer),
    Column("render_warnings", Text),
    Column("scores", Text),
    Column("uncovered_skills", Text),
    Column("outcome", Text),
)
status_events = Table(
    "status_events",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("job_key", Text, ForeignKey("jobs.job_key"), nullable=False),
    Column("status", Text, nullable=False),
    Column("recorded_at", Text, nullable=False),
    Column("note", Text),
    Column("source", Text, nullable=False),
)
# Revision 0002. `content` is the raw text exactly as the file held it (review B3).
profile_page = Table(
    "profile_page",
    metadata,
    Column("resume_label", Text, primary_key=True),
    Column("page_id", Text, primary_key=True),
    Column("content", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
profile_doc = Table(
    "profile_doc",
    metadata,
    Column("kind", Text, primary_key=True),
    Column("content", Text, nullable=False),
    Column("updated_at", Text, nullable=False),
)
resume = Table(
    "resume",
    metadata,
    Column("label", Text, primary_key=True),
    Column("blob_key", Text, nullable=False),
    Column("filename", Text, nullable=False),
)
storage_meta = Table(
    "storage_meta",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value", Text, nullable=False),
)
# One event per (job, status, time, source, note); a NULL note counts as ''. A bare
# `ON CONFLICT DO NOTHING` on insert relies on this index.
Index(
    "status_events_identity",
    status_events.c.job_key,
    status_events.c.status,
    status_events.c.recorded_at,
    status_events.c.source,
    func.coalesce(status_events.c.note, ""),
    unique=True,
)

_SQLITE_SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS jobs (
    job_key TEXT PRIMARY KEY,
    url TEXT,
    company TEXT,
    title TEXT,
    salary_range TEXT,
    first_seen TEXT NOT NULL
)""",
    """
CREATE TABLE IF NOT EXISTS runs (
    session_id TEXT PRIMARY KEY,
    job_key TEXT NOT NULL REFERENCES jobs(job_key),
    finalized_at TEXT NOT NULL,
    jd_text TEXT,
    keywords TEXT,
    tailored_resume_text TEXT,
    pdf_path TEXT,
    render_page_count INTEGER,
    render_warnings TEXT,
    scores TEXT,
    uncovered_skills TEXT,
    outcome TEXT
)""",
    """
CREATE TABLE IF NOT EXISTS status_events (
    id INTEGER PRIMARY KEY,
    job_key TEXT NOT NULL REFERENCES jobs(job_key),
    status TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    note TEXT,
    source TEXT NOT NULL
)""",
    """
CREATE UNIQUE INDEX IF NOT EXISTS status_events_identity
ON status_events (job_key, status, recorded_at, source, coalesce(note, ''))
""",
)


def sqlite_engine(path: Path) -> Engine:
    """An engine on a ledger file. WAL needs a local filesystem; a network drive will fail."""
    engine = create_engine(
        f"sqlite:///{path}", poolclass=NullPool, connect_args={"timeout": _BUSY_TIMEOUT_S}
    )

    @event.listens_for(engine, "connect")
    def _pragmas(dbapi_connection, _record):  # pyright: ignore[reportUnusedFunction]
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def connect(path: Path | None = None) -> Connection:
    """Open the SQLite ledger (creating its tables if needed). The caller closes it."""
    path = path or paths.ledger_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = sqlite_engine(path)
    conn = None
    try:
        conn = engine.connect()
        for statement in _SQLITE_SCHEMA:
            conn.exec_driver_sql(statement)
        conn.commit()
    except SQLAlchemyError as exc:
        if conn is not None:
            conn.close()
        _log.warning(
            json.dumps({"event": "ledger_open_failed", "path": str(path), "error": str(exc)})
        )
        raise
    return conn


def create_schema(engine: Engine) -> None:
    """Create the tables on any engine. For tests; Alembic owns a real Postgres schema."""
    metadata.create_all(engine)

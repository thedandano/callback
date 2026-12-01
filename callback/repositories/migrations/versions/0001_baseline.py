"""Baseline: today's ledger schema (jobs, runs, status_events).

Existing databases already have these tables, so `callback migrate` stamps this revision
instead of running it. It only runs on a machine with no ledger.db yet.
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

# Keep equal to `_SCHEMA` in callback/repositories/ledger.py (a test compares them).
SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS jobs (
        job_key TEXT PRIMARY KEY,
        url TEXT,
        company TEXT,
        title TEXT,
        salary_range TEXT,
        first_seen TEXT NOT NULL
    )
    """,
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
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS status_events (
        id INTEGER PRIMARY KEY,
        job_key TEXT NOT NULL REFERENCES jobs(job_key),
        status TEXT NOT NULL,
        recorded_at TEXT NOT NULL,
        note TEXT,
        source TEXT NOT NULL
    )
    """,
    """
    CREATE UNIQUE INDEX IF NOT EXISTS status_events_identity
    ON status_events (job_key, status, recorded_at, source, ifnull(note, ''))
    """,
)


def _for_dialect(statement: str) -> str:
    """SQLite text as is; Postgres has no `ifnull` and needs a serial id to number new events."""
    if op.get_bind().dialect.name != "postgresql":
        return statement
    return statement.replace("id INTEGER PRIMARY KEY", "id SERIAL PRIMARY KEY").replace(
        "ifnull(", "coalesce("
    )


def upgrade() -> None:
    for statement in SCHEMA:
        op.execute(_for_dialect(statement))


def downgrade() -> None:
    raise NotImplementedError("the baseline has no downgrade; restore the backup tarball")

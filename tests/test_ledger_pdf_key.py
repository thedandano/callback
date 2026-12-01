# ruff: noqa: F811  (fixtures imported from tests/fixtures_*.py are redefined as arguments)
"""`runs.pdf_key` (revision 0002): stored, found and pulled by key, and absent-safe.

A ledger that has not run `callback migrate` has no such column; every path must still work.
"""

import sqlite3
from contextlib import closing

from typer.testing import CliRunner

from callback.cli import app
from callback.config import paths
from callback.models.ledger import RecordedPdf, RunRecord
from callback.repositories import ledger, migrate
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.storage import get_storage
from tests.fixtures_ledger_sql import postgres_engine, postgres_ledger  # noqa: F401
from tests.fixtures_migrate import read_tables
from tests.fixtures_profile_sql import (  # noqa: F401
    migrated_db,
    pdf_ledger,
    postgres_pdf_ledger,
    sqlite_ledger_baseline,
    sqlite_pdf_ledger,
)

URL = "https://jobs.example.com/acme/1"
KEY = "applications/2026-10-12/acme-engineer/resume.pdf"


def _run(
    session_id="s1",
    *,
    key: str | None = KEY,
    path="/apps/resume.pdf",
    at="2026-10-12T10:00:00+00:00",
):
    return RunRecord(
        session_id=session_id,
        timestamp=at,
        jd_url=URL,
        keywords={"company": "Acme", "title": "Engineer"},
        pdf_path=path,
        pdf_key=key,
    )


def test_a_migrated_ledger_stores_the_key_and_find_job_returns_it(pdf_ledger):
    pdf_ledger.record_run(_run())

    found = pdf_ledger.find_job(url=URL, company=None, title=None)

    assert (found["pdf_key"], pdf_ledger.recorded_pdf("s1")) == (
        KEY,
        RecordedPdf(KEY, "/apps/resume.pdf"),
    )


def test_a_retry_replaces_the_key_and_the_latest_run_wins(pdf_ledger):
    pdf_ledger.record_run(_run("s1", key="applications/old.pdf", at="2026-10-01T10:00:00+00:00"))
    pdf_ledger.record_run(_run("s2", key="applications/new.pdf", at="2026-10-02T10:00:00+00:00"))
    pdf_ledger.record_run(_run("s1", key=KEY, at="2026-10-01T10:00:00+00:00"))
    job_key = pdf_ledger.find_job(url=URL, company=None, title=None)["job_key"]

    actual = (
        pdf_ledger.find_job(url=URL, company=None, title=None)["pdf_key"],
        pdf_ledger.recorded_pdf("s1"),
        pdf_ledger.recorded_pdf(job_key),
        pdf_ledger.recorded_pdf("missing"),
    )

    expected = (
        "applications/new.pdf",
        RecordedPdf(KEY, "/apps/resume.pdf"),
        RecordedPdf("applications/new.pdf", "/apps/resume.pdf"),
        None,
    )
    assert actual == expected


def test_a_run_without_a_key_reports_none(pdf_ledger):
    pdf_ledger.record_run(_run(key=None))

    assert (
        pdf_ledger.find_job(url=URL, company=None, title=None)["pdf_key"],
        pdf_ledger.recorded_pdf("s1"),
    ) == (None, RecordedPdf(None, "/apps/resume.pdf"))


def test_a_ledger_that_has_not_migrated_records_the_run_without_the_key(
    sqlite_ledger_baseline, caplog
):
    with caplog.at_level("INFO", logger=ledger.__name__):
        sqlite_ledger_baseline.record_run(_run())
    found = sqlite_ledger_baseline.find_job(url=URL, company=None, title=None)

    column_names = [column[0] for column in read_tables(paths.ledger_path())["runs"]]
    actual = (
        found["pdf_key"],
        sqlite_ledger_baseline.recorded_pdf("s1"),
        sqlite_ledger_baseline.recorded_pdf_path("s1"),
        "pdf_key" in column_names,
        '"event": "ledger_pdf_key_not_stored"' in caplog.text,
    )
    assert actual == (None, RecordedPdf(None, "/apps/resume.pdf"), "/apps/resume.pdf", False, True)


def test_a_retry_on_an_unmigrated_ledger_still_overwrites_the_run(sqlite_ledger_baseline):
    sqlite_ledger_baseline.record_run(_run(path="/apps/first.pdf"))
    sqlite_ledger_baseline.record_run(_run(path="/apps/second.pdf"))

    assert sqlite_ledger_baseline.recorded_pdf_path("s1") == "/apps/second.pdf"


def test_the_code_before_this_change_still_reads_and_writes_a_migrated_ledger(migrated_db):
    """Old callbacks send named-column INSERTs and read the old columns: both keep working."""
    new = SqliteLedger()
    new.record_run(_run())
    old_insert = (
        "INSERT INTO runs (session_id, job_key, finalized_at, jd_text, keywords, "
        "tailored_resume_text, pdf_path, render_page_count, render_warnings, scores, "
        "uncovered_skills, outcome) VALUES (?, ?, ?, NULL, NULL, NULL, ?, NULL, '[]', '{}', "
        "'[]', '{}')"
    )
    key = new.find_job(url=URL, company=None, title=None)["job_key"]

    with closing(sqlite3.connect(paths.ledger_path())) as db, db:
        db.execute(old_insert, ("old", key, "2026-10-13T10:00:00+00:00", "/apps/old.pdf"))
        rows = db.execute("SELECT session_id, pdf_path FROM runs ORDER BY session_id").fetchall()

    assert (rows, new.recorded_pdf("old")) == (
        [("old", "/apps/old.pdf"), ("s1", "/apps/resume.pdf")],
        RecordedPdf(None, "/apps/old.pdf"),
    )


def _dump_rows() -> list[tuple]:
    with closing(sqlite3.connect(paths.ledger_path())) as db:
        return db.execute(
            "SELECT session_id, job_key, finalized_at, pdf_path FROM runs ORDER BY session_id"
        ).fetchall()


def test_upgrade_leaves_a_legacy_ledgers_rows_and_columns_untouched(sqlite_ledger_baseline):
    sqlite_ledger_baseline.record_run(_run())
    before = _dump_rows()
    columns_before = read_tables(paths.ledger_path())["runs"]

    migrate.run_migration(migrate.make_plan())

    after_columns = read_tables(paths.ledger_path())["runs"]
    actual = (
        _dump_rows(),
        after_columns[: len(columns_before)],
        after_columns[len(columns_before) :],
    )
    assert actual == (before, columns_before, [("pdf_key", "TEXT", 0, 0)])


def test_pdf_pull_resolves_by_key_and_says_so(migrated_db, tmp_path, caplog):
    stored = paths.apps_dir() / "2026-10-12" / "acme-engineer" / "resume.pdf"
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"%PDF")
    get_storage().ledger.record_run(_run(path=str(tmp_path / "elsewhere.pdf"), key=KEY))

    with caplog.at_level("INFO"):
        result = CliRunner().invoke(app, ["pdf", "pull", "s1"])

    assert (result.exit_code, result.output.strip(), "resolved by pdf_key" in caplog.text) == (
        0,
        str(stored),
        True,
    )


def test_pdf_pull_falls_back_to_the_path_when_the_run_has_no_key(migrated_db, tmp_path, caplog):
    kept = tmp_path / "kept.pdf"
    kept.write_bytes(b"%PDF")
    get_storage().ledger.record_run(_run(key=None, path=str(kept)))

    with caplog.at_level("INFO"):
        result = CliRunner().invoke(app, ["pdf", "pull", "s1"])

    assert (result.exit_code, result.output.strip()) == (0, str(kept))
    assert "falling back to the recorded pdf_path" in caplog.text


def test_pdf_pull_falls_back_loudly_when_the_key_is_not_in_the_store(migrated_db, tmp_path, caplog):
    kept = tmp_path / "kept.pdf"
    kept.write_bytes(b"%PDF")
    get_storage().ledger.record_run(_run(key=KEY, path=str(kept)))

    with caplog.at_level("INFO"):
        result = CliRunner().invoke(app, ["pdf", "pull", "s1"])

    assert (result.exit_code, result.output.strip()) == (0, str(kept))
    assert f"pdf_key {KEY!r} is not in the blob store" in caplog.text

# ruff: noqa: F811  (fixtures imported from tests/fixtures_ledger_sql.py are redefined as arguments)
"""One test per SQLite-only construct the ledger used to rely on (design review B2).

Each runs through the `LedgerRepo` methods on SQLite and, marked `integration`, on Postgres.
"""

import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import create_engine

from callback.models.ledger import RunRecord, StatusUpdate
from callback.repositories.adapters.ledger_sql import SqlLedger
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.ledger_keys import earlier_timestamp
from callback.repositories.ports import StorageUnavailable
from tests.fixtures_ledger_sql import any_ledger, postgres_engine, postgres_ledger  # noqa: F401


def _status(status="Applied", *, note=None, date="2026-10-01", source="mcp", **identity):
    return StatusUpdate(status=status, recorded_at=date, note=note, source=source, **identity)


def _run(session_id, *, url="https://jobs.example.com/a", at="2026-10-12T10:00:00+00:00", total=50):
    return RunRecord(
        session_id=session_id,
        timestamp=at,
        jd_url=url,
        keywords={"company": "Acme", "title": "Engineer"},
        scores={"initial": {"total": total - 10.0}, "final": {"total": float(total)}},
        pdf_path=f"/{session_id}.pdf",
    )


def test_company_and_title_match_ignoring_case_and_spacing(any_ledger):
    any_ledger.record_status(_status(company="Acme  Corp", title="Staff ENGINEER"))

    found = any_ledger.find_job(url=None, company="acme corp", title="staff engineer")

    assert (found["found"], found["matched_by"], found["status"]) == (True, "key", "Applied")


def test_status_prefix_filter_is_case_insensitive_and_literal(any_ledger):
    any_ledger.record_status(_status("Applied - confirmed", company="A", title="One"))
    any_ledger.record_status(_status("Rejected", company="B", title="Two"))
    any_ledger.record_status(_status("100% match", company="C", title="Three"))

    actual = [
        [r["Status"] for r in any_ledger.export_jobs(status_prefix=prefix, since=None)]
        for prefix in ("APPLIED", "%", "100%")
    ]

    assert actual == [["Applied - confirmed"], [], ["100% match"]]


def test_latest_run_ties_break_on_session_id(any_ledger):
    for session_id, total in (("s2", 80), ("s1", 60), ("s3", 70)):
        any_ledger.record_run(_run(session_id, total=total))

    found = any_ledger.find_job(url="https://jobs.example.com/a", company=None, title=None)
    exported = any_ledger.export_jobs(status_prefix=None, since=None)

    # All three runs share one finalized_at, so the greatest session id (s3) is the latest.
    actual = (
        (found["score_before"], found["score_after"]),
        [(r["Score before"], r["Score after"], r["Resume PDF"]) for r in exported],
    )
    expected = ((60.0, 70.0), [(60.0, 70.0, "/s3.pdf")])
    assert actual == expected


def test_merging_a_url_job_moves_events_and_drops_exact_duplicates(any_ledger):
    any_ledger.record_status(_status(company="Acme", title="Eng", note="shared"))
    any_ledger.record_status(_status("Interview", company="Acme", title="Eng", date="2026-10-03"))
    url = "https://jobs.example.com/acme/1"
    any_ledger.record_status(_status(url=url, note="shared"))
    any_ledger.record_status(_status("Offer", url=url, date="2026-10-04"))
    pasted_key = any_ledger.find_job(url=None, company="Acme", title="Eng")["job_key"]

    any_ledger.record_status(_status("Note", job_key=pasted_key, url=url, date="2026-10-05"))

    events = any_ledger.export_events(status_prefix=None, since=None)
    jobs = any_ledger.export_jobs(status_prefix=None, since=None)
    actual = ([(e["Date"], e["Status"], e["Notes"]) for e in events], [r["URL"] for r in jobs])
    expected = (
        [
            ("2026-10-05", "Note", None),
            ("2026-10-04", "Offer", None),
            ("2026-10-03", "Interview", None),
            ("2026-10-01", "Applied", "shared"),
        ],
        [url],
    )
    assert actual == expected


def test_other_company_jobs_leave_out_the_matched_job_and_keep_all_when_none_matched(any_ledger):
    for number in (1, 2):
        any_ledger.record_status(
            _status(
                url=f"https://jobs.example.com/{number}",
                company="Acme",
                title=f"Role {number}",
                date=f"2026-10-0{number}",
            )
        )

    matched = any_ledger.find_job(url="https://jobs.example.com/1", company="Acme", title="Other")
    missing = any_ledger.find_job(url=None, company="Acme", title="Nothing like it")

    # Newest first_seen first.
    actual = (
        [j["job_key"] for j in matched["company_jobs"]],
        matched["matched_by"],
        [j["job_key"] for j in missing["company_jobs"]],
    )
    expected = (
        ["https://jobs.example.com/2"],
        "key_title_mismatch",
        ["https://jobs.example.com/2", "https://jobs.example.com/1"],
    )
    assert actual == expected


def test_an_imported_run_is_inserted_once_and_leaves_a_live_run_alone(any_ledger):
    first = any_ledger.record_imported_run_if_absent(_run("s1", total=70))
    again = any_ledger.record_imported_run_if_absent(_run("s1", total=99))

    found = any_ledger.find_job(url="https://jobs.example.com/a", company=None, title=None)

    assert (first, again, found["score_after"], any_ledger.count_jobs()) == (True, False, 70.0, 1)


def test_contact_export_keeps_reportable_events_and_drops_not_reportable_notes(any_ledger):
    notes = {
        "Contact method: Email": "keep",
        "Not reportable | Contact: Email": "drop first segment",
        "Contact method: Phone | Not reportable | x": "drop middle segment",
        "Contact method: Phone | Not reportable now": "keep, not an exact segment",
        None: "Applied row keeps no note",
    }
    for index, note in enumerate(notes):
        status = "Applied" if note is None else "Contacted"
        any_ledger.record_status(_status(status, company=f"Co{index}", title="Eng", note=note))

    actual = [
        (e["Status"], e["Notes"])
        for e in any_ledger.export_contacts(status_prefix=None, since=None)
    ]

    assert actual == [
        ("Applied", None),
        ("Contacted", "Contact method: Phone | Not reportable now"),
        ("Contacted", "Contact method: Email"),
    ]


def test_an_exact_repeat_event_is_ignored_even_when_one_note_is_empty_text(any_ledger):
    first = any_ledger.record_status(_status(company="Acme", title="Eng", note=None))
    repeat = any_ledger.record_status(_status(company="Acme", title="Eng", note=None))
    empty_note = any_ledger.record_status(_status(company="Acme", title="Eng", note=""))
    other_note = any_ledger.record_status(_status(company="Acme", title="Eng", note="call"))

    assert (first, repeat, empty_note, other_note) == (True, False, False, True)


def test_jobs_without_a_status_sort_after_jobs_with_one(any_ledger):
    any_ledger.record_run(_run("s1", url="https://jobs.example.com/run-only"))
    any_ledger.record_status(_status(url="https://jobs.example.com/old", date="2026-09-01"))
    any_ledger.record_status(_status(url="https://jobs.example.com/new", date="2026-10-01"))

    urls = [r["URL"] for r in any_ledger.export_jobs(status_prefix=None, since=None)]

    assert urls == [
        "https://jobs.example.com/new",
        "https://jobs.example.com/old",
        "https://jobs.example.com/run-only",
    ]


def test_score_totals_come_from_the_stored_json(any_ledger):
    run = _run("s1", total=80).model_copy(update={"scores": {"initial": {"total": 41.5}}})
    any_ledger.record_run(run)

    exported = any_ledger.export_jobs(status_prefix=None, since=None)

    assert [(r["Score before"], r["Score after"]) for r in exported] == [(41.5, None)]


def test_a_job_keeps_the_earliest_first_seen_and_fill_job_fills_gaps(any_ledger):
    any_ledger.upsert_job(url=None, company="Acme", title="A", seen_at="2026-10-05")
    key_a = any_ledger.upsert_job(url=None, company="Acme", title="A", seen_at="2026-10-01")
    key_b = any_ledger.upsert_job(url=None, company="Acme", title="B", seen_at="2026-10-03")
    any_ledger.fill_job(key_a, url=None, salary_range="$100", seen_at="2026-10-09")

    listed = any_ledger.find_job(url=None, company="Acme", title="No such title")

    # Newest first_seen first: B (10-03), then A, whose first_seen fell back to 10-01.
    assert (
        [j["job_key"] for j in listed["company_jobs"]],
        any_ledger.job_fields(key_a).salary_range,
    ) == ([key_b, key_a], "$100")


@pytest.mark.parametrize(
    ("existing", "new", "expected"),
    [
        ("2026-10-05T10:00:00-07:00", "2026-10-05T12:00:00+00:00", "2026-10-05T12:00:00+00:00"),
        ("2026-10-05T12:00:00+00:00", "2026-10-05T10:00:00-07:00", "2026-10-05T12:00:00+00:00"),
        ("2026-10-05", "2026-10-05T00:00:00+00:00", "2026-10-05"),
        ("", "2026-10-05", "2026-10-05"),
        ("2026-10-05", "", "2026-10-05"),
        ("soon", "2026-10-05", "2026-10-05"),
    ],
)
def test_earlier_timestamp_compares_instants_not_text(existing, new, expected):
    assert earlier_timestamp(existing, new) == expected


def test_driver_errors_become_storage_unavailable_when_the_server_is_unreachable():
    engine = create_engine("postgresql+psycopg://nobody:x@127.0.0.1:1/none?connect_timeout=2")

    with pytest.raises(StorageUnavailable):
        SqlLedger(engine).job_exists("any")


_OLD_TABLES = """
CREATE TABLE jobs (job_key TEXT PRIMARY KEY, url TEXT, company TEXT, title TEXT,
                   salary_range TEXT, first_seen TEXT NOT NULL);
CREATE TABLE runs (session_id TEXT PRIMARY KEY, job_key TEXT NOT NULL REFERENCES jobs(job_key),
                   finalized_at TEXT NOT NULL, jd_text TEXT, keywords TEXT,
                   tailored_resume_text TEXT, pdf_path TEXT, render_page_count INTEGER,
                   render_warnings TEXT, scores TEXT, uncovered_skills TEXT, outcome TEXT);
CREATE TABLE status_events (id INTEGER PRIMARY KEY, job_key TEXT NOT NULL REFERENCES jobs(job_key),
                            status TEXT NOT NULL, recorded_at TEXT NOT NULL, note TEXT,
                            source TEXT NOT NULL);
"""
_OLD_INDEX = (
    "CREATE UNIQUE INDEX status_events_identity ON status_events "
    "(job_key, status, recorded_at, source, ifnull(note, ''))"
)


def _index_sql(path):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(
            "SELECT sql FROM sqlite_master WHERE name = 'status_events_identity'"
        ).fetchone()[0]


def test_a_ledger_made_by_an_older_callback_keeps_working_and_keeps_its_index(tmp_path):
    path = tmp_path / "ledger.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript(_OLD_TABLES + _OLD_INDEX)
    store = SqliteLedger()

    first = store.record_status(_status(company="Acme", title="Eng"))
    repeat = store.record_status(_status(company="Acme", title="Eng"))

    assert (first, repeat, _index_sql(path)) == (True, False, _OLD_INDEX)


def test_a_new_ledger_still_takes_the_statements_an_older_callback_sends(tmp_path):
    path = tmp_path / "ledger.db"
    store = SqliteLedger()
    store.record_status(_status(company="Acme", title="Eng"))
    key = store.find_job(url=None, company="Acme", title="Eng")["job_key"]

    with closing(sqlite3.connect(path)) as db, db:
        cursor = db.execute(
            "INSERT INTO status_events (job_key, status, recorded_at, note, source) "
            "VALUES (?, 'Applied', '2026-10-01', NULL, 'mcp') ON CONFLICT DO NOTHING",
            (key,),
        )

    assert (cursor.rowcount, "coalesce(note, '')" in _index_sql(path)) == (0, True)


def test_equal_sort_keys_fall_back_to_job_key_in_code_point_order(any_ledger):
    # Byte order is "Acme-a" < "_x" < "acme-b"; a locale collation orders them differently.
    base = "https://jobs.example.com/"
    for name in ("acme-b", "Acme-a", "_x"):
        any_ledger.upsert_job(url=base + name, company="Acme", title="Eng", seen_at="2026-10-01")

    exported = [r["URL"] for r in any_ledger.export_jobs(status_prefix=None, since=None)]
    ambiguous = any_ledger.find_job(url=None, company="Acme", title="Eng")
    listed = any_ledger.find_job(url=None, company="Acme", title="Nothing")

    expected = [base + "Acme-a", base + "_x", base + "acme-b"]
    actual = (
        exported,
        ambiguous["candidate_job_keys"],
        [j["job_key"] for j in listed["company_jobs"]],
    )
    assert actual == (expected, expected, expected)


def test_recorded_pdf_path_resolves_a_session_or_a_jobs_latest_pdf(any_ledger):
    url = "https://jobs.example.com/a"
    any_ledger.record_run(_run("s1", url=url, at="2026-10-01T10:00:00+00:00"))
    any_ledger.record_run(_run("s3", url=url, at="2026-10-02T10:00:00+00:00"))
    any_ledger.record_run(_run("s2", url=url, at="2026-10-02T10:00:00+00:00"))
    no_pdf = _run("s4", url=url, at="2026-10-09T10:00:00+00:00").model_copy(
        update={"pdf_path": None}
    )
    any_ledger.record_run(no_pdf)

    actual = (
        any_ledger.recorded_pdf_path("s1"),
        any_ledger.recorded_pdf_path("s4"),
        any_ledger.recorded_pdf_path(url),
        any_ledger.recorded_pdf_path("missing"),
    )

    # The job's latest run with a PDF is s3 (ties on finalized_at go to the greater session id).
    assert actual == ("/s1.pdf", None, "/s3.pdf", None)

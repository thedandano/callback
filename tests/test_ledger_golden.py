"""Import then export the same data on SQLite and Postgres; both must match the golden CSVs.

Regenerate the files in `tests/fixtures/ledger_golden/` with `UPDATE_LEDGER_GOLDEN=1` on SQLite,
then read the diff: the Postgres run has to reproduce the same bytes.
"""

# ruff: noqa: F811  (fixtures imported from tests/fixtures_ledger_sql.py are redefined as arguments)

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from callback.models.ledger import StatusUpdate
from callback.repositories import ledger
from callback.services.ledger_csv import csv_text
from callback.services.ledger_import import (
    import_archives,
    import_contact_ledger,
    import_record_csv,
)
from tests.fixtures_ledger_sql import any_ledger, postgres_engine, postgres_ledger  # noqa: F401

GOLDEN_DIR = Path(__file__).parent / "fixtures" / "ledger_golden"

_RECORD_CSV = (
    "Company,Title,Recorded Date,Email Date,URL,Salary range,Status,Notes,"
    "Resume score after tailoring,Resume score before tailoring,Link to resume used,"
    "Link to cover letter used\n"
    'Acme,"Engineer, Platform",2026-10-01,,https://jobs.acme.com/1/,"$100,000-$120,000",'
    'Applied,"Notes, with comma",,,,\n'
    "Beta,Dev,2026-10-02,,https://beta.com/2,,Rejected,,,,,\n"
    "Gamma,Dev,2026-10-03,,,,Applied,Pasted posting,,,,\n"
    "Delta,Dev,2026-10-04,,,Not listed,Skipped - not fit,,,,,\n"
)


def _contacts_db(path: Path) -> None:
    rows = [
        (
            1,
            "2026-09-01",
            "Acme",
            "Engineer",
            "Online",
            "Applied",
            "https://acme.com/job/1",
            "",
            "",
        ),
        (2, "2026-09-02", "Beta", "Dev", "Email", "Emailed", "a@b.com", "Pat", "follow up"),
        (3, "2026-09-03", "Epsilon", "Dev", "Email", "Applied", "", "", ""),
    ]
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "CREATE TABLE job_search_entries (id INTEGER PRIMARY KEY, date TEXT, "
            "employer_name TEXT, type_of_work TEXT, contact_type TEXT, outcome TEXT, "
            "contact_detail TEXT, person_contacted TEXT, notes TEXT)"
        )
        db.executemany("INSERT INTO job_search_entries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)


def _seed(store, tmp_path: Path) -> None:
    archives = tmp_path / "apps"
    archives.mkdir()
    (archives / "s1.json").write_text(
        json.dumps(
            {
                "session_id": "s1",
                "timestamp": "2026-10-01T10:00:00+00:00",
                "jd_url": "https://jobs.acme.com/1",
                "keywords": {"company": "Acme", "title": "Engineer, Platform"},
                "scores": {"initial": {"total": 50.0}, "final": {"total": 70.5}},
            }
        )
    )
    csv_path = tmp_path / "record.csv"
    csv_path.write_text(_RECORD_CSV, encoding="utf-8")
    contacts = tmp_path / "old.sqlite3"
    _contacts_db(contacts)
    import_archives(store, archives)
    import_record_csv(store, csv_path)
    import_contact_ledger(store, contacts)
    store.record_status(
        StatusUpdate(
            status="Applied - confirmed",
            recorded_at="2026-10-05",
            note="=HYPERLINK(1)",
            source="mcp",
            company="Zeta",
            title="Staff Engineer",
        )
    )


def _exports(store) -> dict[str, str]:
    no_filter = {"status_prefix": None, "since": None}
    return {
        "jobs.csv": csv_text(store.export_jobs(**no_filter), ledger.EXPORT_COLUMNS),
        "events.csv": csv_text(store.export_events(**no_filter), ledger.EVENT_COLUMNS),
        "contacts.csv": csv_text(store.export_contacts(**no_filter), ledger.EVENT_COLUMNS),
    }


def test_import_then_export_matches_the_golden_csvs_on_every_dialect(any_ledger, tmp_path):
    _seed(any_ledger, tmp_path)

    actual = _exports(any_ledger)

    if os.environ.get("UPDATE_LEDGER_GOLDEN"):
        GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
        for name, text in actual.items():
            (GOLDEN_DIR / name).write_text(text, encoding="utf-8", newline="")
        pytest.skip("golden files regenerated")
    expected = {name: (GOLDEN_DIR / name).read_bytes().decode("utf-8") for name in sorted(actual)}
    assert actual == expected

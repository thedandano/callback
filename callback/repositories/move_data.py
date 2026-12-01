"""Row-level helpers for moving the ledger and profile tables between two databases.

Rows are plain dicts. A row's identity is its key (job_key, session_id, the event identity
tuple, page id ...), and its digest is a SHA-256 of the row, so two copies can be compared
without trusting row ids. `status_events.id` is never copied: the target numbers its own
events, and an event is identified by (job, status, time, source, note) like everywhere else.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from sqlalchemy import Connection, Engine, Table, inspect, select

from callback.repositories.adapters.sql import dialect_insert
from callback.repositories.ledger_schema import (
    jobs,
    profile_doc,
    profile_page,
    resume,
    runs,
    status_events,
)
from callback.repositories.profile_copy import MigrationDataError

TABLES: tuple[Table, ...] = (jobs, runs, status_events, profile_page, profile_doc, resume)
Rows = dict[str, list[dict]]
Digests = dict[str, dict[str, str]]

_KEY_COLUMNS = {
    "jobs": ("job_key",),
    "runs": ("session_id",),
    "status_events": ("job_key", "status", "recorded_at", "source", "note"),
    "profile_page": ("resume_label", "page_id"),
    "profile_doc": ("kind",),
    "resume": ("label",),
}
_LISTED = 20


def empty_rows() -> Rows:
    return {table.name: [] for table in TABLES}


def read_rows(engine: Engine) -> Rows:
    """Every row of every table that exists (a missing table or column reads as empty / None)."""
    rows = empty_rows()
    with engine.connect() as conn:
        found = inspect(conn)
        for table in TABLES:
            if not found.has_table(table.name):
                continue
            have = {c["name"] for c in found.get_columns(table.name)}
            columns = [c for c in table.c if c.name in have and c.name != "id"]
            ordered = select(*columns)
            if table.name == "status_events":
                ordered = ordered.order_by(status_events.c.id)
            for record in conn.execute(ordered).mappings():
                rows[table.name].append(
                    {c.name: record.get(c.name) for c in table.c if c.name != "id"}
                )
    return rows


def has_data(rows: Rows) -> bool:
    return any(rows[table.name] for table in TABLES)


def key_of(table: str, row: dict) -> str:
    return json.dumps([row[name] if row[name] is not None else "" for name in _KEY_COLUMNS[table]])


def digest(row: dict) -> str:
    return hashlib.sha256(json.dumps(row, sort_keys=True, default=str).encode()).hexdigest()


def digests(rows: Rows) -> Digests:
    return {name: {key_of(name, row): digest(row) for row in items} for name, items in rows.items()}


def fingerprint(rows: Rows) -> str:
    """One hash over every row, so a plan notices any change in the data."""
    flat = [(name, sorted(found.items())) for name, found in sorted(digests(rows).items())]
    return hashlib.sha256(json.dumps(flat).encode()).hexdigest()


def not_in_target(expected: Digests, actual: Digests) -> list[str]:
    """Items of `expected` that `actual` lacks or holds with different content."""
    problems = []
    for table, found in expected.items():
        for key, sha in found.items():
            if key not in actual.get(table, {}):
                problems.append(f"{table} {key} is missing from the target")
            elif actual[table][key] != sha:
                problems.append(f"{table} {key} differs in the target (SHA-256 mismatch)")
    return problems


def verify_target(conn: Connection, rows: Rows) -> None:
    """Raise `MigrationDataError` listing what the target lacks, inside the write transaction."""
    stored = digests(_read_with(conn))
    if problems := not_in_target(digests(rows), stored):
        shown = "; ".join(problems[:_LISTED])
        extra = len(problems) - _LISTED
        more = f"; and {extra} more" if extra > 0 else ""
        raise MigrationDataError(
            f"the copy did not verify, so nothing was kept ({shown}{more}). "
            "Your source data is untouched"
        )


def _read_with(conn: Connection) -> Rows:
    rows = empty_rows()
    for table in TABLES:
        rows[table.name] = [
            {c.name: record[c.name] for c in table.c if c.name != "id"}
            for record in conn.execute(select(table)).mappings()
        ]
    return rows


def insert_rows(conn: Connection, table: Table, rows: list[dict], *, update: bool) -> None:
    """Insert `rows`; on a key clash overwrite the row (`update`) or leave the target's as is.

    Events always keep the target's: their identity index makes a clash an exact repeat.
    """
    if not rows:
        return
    statement = dialect_insert(conn, table)
    if update and table.name != "status_events":
        keys = [c for c in table.c if c.primary_key]
        others = [c.name for c in table.c if not c.primary_key]
        statement = statement.on_conflict_do_update(
            index_elements=keys, set_={name: statement.excluded[name] for name in others}
        )
    else:
        statement = statement.on_conflict_do_nothing()
    conn.execute(statement, rows)


@dataclass(frozen=True)
class WriteSet:
    """What a move writes: rows per table, and whether the target's rows are overwritten."""

    rows: Rows
    update: bool


def write_all(conn: Connection, write: WriteSet) -> None:
    for table in TABLES:
        insert_rows(conn, table, write.rows[table.name], update=write.update)

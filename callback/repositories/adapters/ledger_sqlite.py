"""LedgerRepo over today's `ledger.db`, by calling the functions in `repositories/ledger.py`.

Each call opens the ledger, runs one operation and closes it, exactly as the call sites did.
`sqlite3.Error` becomes the domain `StorageError` here, at the adapter boundary.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

from callback.models.ledger import RunRecord, StatusUpdate
from callback.repositories import ledger
from callback.repositories.ports import StorageError


class SqliteLedger:
    @contextmanager
    def connection(self) -> Iterator[Any]:
        try:
            with closing(ledger.connect()) as conn:
                yield conn
        except sqlite3.Error as exc:
            raise StorageError(str(exc)) from exc

    def record_run(self, run: RunRecord) -> None:
        with self.connection() as conn:
            ledger.record_run(conn, run)

    def record_status(self, update: StatusUpdate) -> bool:
        with self.connection() as conn:
            return ledger.record_status(conn, update)

    def job_exists(self, job_key: str) -> bool:
        with self.connection() as conn:
            return ledger.job_exists(conn, job_key)

    def find_job(self, *, url: str | None, company: str | None, title: str | None) -> dict:
        with self.connection() as conn:
            return ledger.find_job(conn, url=url, company=company, title=title)

    def export_jobs(self, *, status_prefix: str | None, since: str | None) -> list[dict]:
        with self.connection() as conn:
            return ledger.export_rows(conn, status_prefix=status_prefix, since=since)

    def export_events(self, *, status_prefix: str | None, since: str | None) -> list[dict]:
        with self.connection() as conn:
            return ledger.export_events(conn, status_prefix=status_prefix, since=since)

    def export_contacts(self, *, status_prefix: str | None, since: str | None) -> list[dict]:
        with self.connection() as conn:
            return ledger.export_contacts(conn, status_prefix=status_prefix, since=since)

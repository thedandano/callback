"""LedgerRepo over SQLAlchemy Core: one class for SQLite and Postgres.

Each call opens a connection, runs one operation from `repositories/ledger.py` and closes it.
Driver errors (sqlite3, SQLAlchemy, psycopg) become the domain `StorageError` here, at the
adapter boundary, keeping the driver's own message text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager

import psycopg
from sqlalchemy import Connection, Engine
from sqlalchemy.exc import DBAPIError, DisconnectionError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from callback.models.ledger import JobFields, JobNameMatch, RecordedPdf, RunRecord, StatusUpdate
from callback.repositories import ledger
from callback.repositories.ports import StorageError, StorageUnavailable

_UNREACHABLE = (psycopg.OperationalError, psycopg.InterfaceError)


def storage_error(exc: sqlite3.Error | SQLAlchemyError) -> StorageError:
    """The domain error for a driver error: the driver's message, or Unavailable when the
    Postgres server cannot be reached (refused, timed out, dropped, statement cut off)."""
    if isinstance(exc, DisconnectionError | PoolTimeoutError):
        return StorageUnavailable(str(exc))
    cause = exc.orig if isinstance(exc, DBAPIError) and exc.orig is not None else exc
    if isinstance(cause, _UNREACHABLE):
        return StorageUnavailable(str(cause))
    return StorageError(str(cause))


class SqlLedger:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def _open(self) -> Connection:
        return self._engine.connect()

    @contextmanager
    def _session(self) -> Iterator[Connection]:
        try:
            with closing(self._open()) as conn:
                yield conn
        except (sqlite3.Error, SQLAlchemyError) as exc:
            raise storage_error(exc) from exc

    def record_run(self, run: RunRecord) -> None:
        with self._session() as conn:
            ledger.record_run(conn, run)

    def record_status(self, update: StatusUpdate) -> bool:
        with self._session() as conn:
            return ledger.record_status(conn, update)

    def job_exists(self, job_key: str) -> bool:
        with self._session() as conn:
            return ledger.job_exists(conn, job_key)

    def find_job(self, *, url: str | None, company: str | None, title: str | None) -> dict:
        with self._session() as conn:
            return ledger.find_job(conn, url=url, company=company, title=title)

    def export_jobs(self, *, status_prefix: str | None, since: str | None) -> list[dict]:
        with self._session() as conn:
            return ledger.export_rows(conn, status_prefix=status_prefix, since=since)

    def export_events(self, *, status_prefix: str | None, since: str | None) -> list[dict]:
        with self._session() as conn:
            return ledger.export_events(conn, status_prefix=status_prefix, since=since)

    def export_contacts(self, *, status_prefix: str | None, since: str | None) -> list[dict]:
        with self._session() as conn:
            return ledger.export_contacts(conn, status_prefix=status_prefix, since=since)

    def recorded_pdf_path(self, ref: str) -> str | None:
        with self._session() as conn:
            return ledger.recorded_pdf_path(conn, ref)

    def recorded_pdf(self, ref: str) -> RecordedPdf | None:
        with self._session() as conn:
            return ledger.recorded_pdf(conn, ref)

    # The one-time importers (`services/ledger_import.py`) call these.

    def count_jobs(self) -> int:
        with self._session() as conn:
            return ledger.count_jobs(conn)

    def record_imported_run_if_absent(self, run: RunRecord) -> bool:
        with self._session() as conn:
            return ledger.record_imported_run_if_absent(conn, run)

    def add_status(
        self, *, job_key: str, status: str, recorded_at: str, note: str | None, source: str
    ) -> bool:
        with self._session() as conn:
            return ledger.add_status(
                conn,
                job_key=job_key,
                status=status,
                recorded_at=recorded_at,
                note=note,
                source=source,
            )

    def upsert_job(
        self,
        *,
        url: str | None,
        company: str | None,
        title: str | None,
        seen_at: str,
        salary_range: str | None = None,
    ) -> str:
        with self._session() as conn:
            return ledger.upsert_job(
                conn,
                url=url,
                company=company,
                title=title,
                seen_at=seen_at,
                salary_range=salary_range,
            )

    def fill_job(
        self, job_key: str, *, url: str | None, salary_range: str | None, seen_at: str
    ) -> None:
        with self._session() as conn:
            ledger.fill_job(conn, job_key, url=url, salary_range=salary_range, seen_at=seen_at)

    def job_key_by_name(self, company: str, title: str) -> JobNameMatch:
        with self._session() as conn:
            return ledger.job_key_by_name(conn, company, title)

    def job_key_for_stored_url(self, url: str) -> str | None:
        with self._session() as conn:
            return ledger.job_key_for_stored_url(conn, url)

    def job_fields(self, job_key: str) -> JobFields | None:
        with self._session() as conn:
            return ledger.job_fields(conn, job_key)

    def has_status_event(
        self, *, job_key: str, status: str, recorded_at: str, source: str, note: str | None
    ) -> bool:
        with self._session() as conn:
            return ledger.has_status_event(
                conn,
                job_key=job_key,
                status=status,
                recorded_at=recorded_at,
                source=source,
                note=note,
            )

"""Fixtures that run the profile and the PDF-key ledger on a migrated SQLite file and on Postgres.

Import the fixtures you need into the test module (with `# noqa: F401`); `tests/conftest.py` is
not touched. The Postgres variants are `integration` tests and use `postgres_engine` from
`tests/fixtures_ledger_sql.py` (see its docstring for the local container command).
"""

import pytest
from sqlalchemy import Engine, text

from callback.repositories import migrate
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.ledger_sql import SqlLedger
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.legacy_files import LegacyFileProfile
from callback.repositories.adapters.sql import SqliteProfile, SqlProfile

PROFILE_BACKENDS = [
    "legacy",
    "sqlite",
    pytest.param("postgres", marks=pytest.mark.integration),
]
SQL_PROFILE_BACKENDS = [
    "sqlite",
    pytest.param("postgres", marks=pytest.mark.integration),
]


@pytest.fixture
def migrated_db() -> None:
    """The throwaway ledger file taken to head (revision 0002) the way `callback migrate` does."""
    migrate.run_migration(migrate.make_plan())


@pytest.fixture
def sqlite_ledger_baseline() -> SqliteLedger:
    """A ledger as every unmigrated install has it: tables made by `ledger.connect()`."""
    return SqliteLedger()


@pytest.fixture
def sqlite_profile(migrated_db) -> SqliteProfile:
    return SqliteProfile(LocalBlobs())


@pytest.fixture
def postgres_profile(postgres_engine: Engine) -> SqlProfile:
    with postgres_engine.begin() as conn:
        conn.execute(text("TRUNCATE profile_page, profile_doc, resume, storage_meta"))
    return SqlProfile(postgres_engine, LocalBlobs())


@pytest.fixture
def sqlite_pdf_ledger(migrated_db) -> SqliteLedger:
    return SqliteLedger()


@pytest.fixture
def postgres_pdf_ledger(postgres_ledger: SqlLedger) -> SqlLedger:
    return postgres_ledger


@pytest.fixture(params=PROFILE_BACKENDS)
def any_profile(request: pytest.FixtureRequest):
    """The profile on the legacy files and on each SQL dialect."""
    if request.param == "legacy":
        return LegacyFileProfile()
    return request.getfixturevalue(f"{request.param}_profile")


@pytest.fixture(params=SQL_PROFILE_BACKENDS)
def sql_profile(request: pytest.FixtureRequest):
    return request.getfixturevalue(f"{request.param}_profile")


@pytest.fixture(params=SQL_PROFILE_BACKENDS)
def pdf_ledger(request: pytest.FixtureRequest):
    """A ledger that has `runs.pdf_key`: a migrated SQLite file, and Postgres."""
    return request.getfixturevalue(f"{request.param}_pdf_ledger")

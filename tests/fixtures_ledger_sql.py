"""Fixtures that run the ledger on SQLite and on Postgres.

The Postgres variants are marked `integration` and read their server from
`CALLBACK_TEST_POSTGRES_URL` (CI starts a service container). Locally:

    docker run --rm -e POSTGRES_PASSWORD=callback -e POSTGRES_DB=callback_test \\
        -p 55432:5432 postgres:17
    export CALLBACK_TEST_POSTGRES_URL=\\
        postgresql+psycopg://postgres:callback@localhost:55432/callback_test

Without the variable they skip locally, and fail under CI so a missing service cannot pass quietly.
"""

import os
from collections.abc import Iterator

import pytest
from sqlalchemy import Engine, create_engine, text

from callback.repositories.adapters.ledger_sql import SqlLedger
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.ledger_schema import create_schema, metadata

POSTGRES_URL_ENV = "CALLBACK_TEST_POSTGRES_URL"

LEDGER_BACKENDS = [
    "sqlite",
    pytest.param("postgres", marks=pytest.mark.integration),
]


@pytest.fixture(scope="session")
def postgres_engine() -> Iterator[Engine]:
    url = os.environ.get(POSTGRES_URL_ENV)
    if not url:
        message = f"{POSTGRES_URL_ENV} is not set; point it at a Postgres 17 database"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    engine = create_engine(url)
    metadata.drop_all(engine)
    create_schema(engine)
    yield engine
    metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture
def postgres_ledger(postgres_engine: Engine) -> SqlLedger:
    with postgres_engine.begin() as conn:
        conn.execute(text("TRUNCATE status_events, runs, jobs RESTART IDENTITY CASCADE"))
    return SqlLedger(postgres_engine)


@pytest.fixture(params=LEDGER_BACKENDS)
def any_ledger(request: pytest.FixtureRequest) -> SqlLedger:
    """The ledger on each dialect; SQLite uses the throwaway file `conftest` points it at."""
    if request.param == "postgres":
        return request.getfixturevalue("postgres_ledger")
    return SqliteLedger()

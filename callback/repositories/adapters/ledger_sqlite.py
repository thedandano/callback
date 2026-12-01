"""LedgerRepo over today's `ledger.db`: `SqlLedger` on the local SQLite file.

The path is resolved on every call (`paths.ledger_path()`), exactly as the call sites did, and
`ledger.connect` creates the tables and the identity index if they are missing.
"""

from __future__ import annotations

from sqlalchemy import Connection

from callback.repositories import ledger
from callback.repositories.adapters.ledger_sql import SqlLedger


class SqliteLedger(SqlLedger):
    def __init__(self) -> None:  # no engine: each call opens the file at its current path
        pass

    def _open(self) -> Connection:
        return ledger.connect()

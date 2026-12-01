"""ProfileRepo and LedgerRepo over SQLAlchemy Core (SQLite or Postgres).

Stub: `repositories/storage.py` does not select it yet. A later milestone fills it in.
"""

from __future__ import annotations


class SqlAdapter:
    def __init__(self, url: str) -> None:
        raise NotImplementedError("the SQL adapter is not built yet")

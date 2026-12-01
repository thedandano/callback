"""The one place a Postgres engine is built, for the SQL ledger and profile adapters.

Settings (design: Reliability and Security):
- `sslmode=require` unless the host is localhost or 127.0.0.1 (an explicit stronger mode wins);
- 5 s connect timeout;
- 15 s statement timeout, switched off with `statement_timeout_s=None` (`callback migrate` copies
  all the data in one go and must not be cut off);
- `pool_pre_ping`, so a connection that went stale between tool calls is replaced, not reported.
"""

from __future__ import annotations

import logging

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from callback.repositories.ports import StorageError

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 5
DEFAULT_STATEMENT_TIMEOUT_S = 15
_LOCAL_HOSTS = {"localhost", "127.0.0.1"}
_STRONG_SSL_MODES = {"require", "verify-ca", "verify-full"}
_PSYCOPG_DRIVER = "postgresql+psycopg"


def _parse(url: str) -> URL:
    try:
        parsed = make_url(url)
    except ArgumentError as exc:
        # SQLAlchemy's own message quotes the whole string, password included.
        raise StorageError("CALLBACK_DATABASE_URL is not a valid database URL") from exc
    if parsed.get_backend_name() != "postgresql":
        raise StorageError("CALLBACK_DATABASE_URL must be a postgresql:// URL")
    return parsed.set(drivername=_PSYCOPG_DRIVER)


def _is_local(host: str | None) -> bool:
    return host is None or host in _LOCAL_HOSTS  # no host: a unix socket on this machine


def _ssl_mode(parsed: URL) -> str | None:
    """The sslmode to connect with: None for a local host, else at least `require`."""
    if _is_local(parsed.host):
        return None
    requested = parsed.query.get("sslmode")
    if requested in _STRONG_SSL_MODES:
        return str(requested)
    if requested is not None:
        logger.warning(
            "database URL asks for sslmode=%s on a remote host; using sslmode=require", requested
        )
    return "require"


def build_postgres_engine(
    url: str, *, statement_timeout_s: int | None = DEFAULT_STATEMENT_TIMEOUT_S
) -> Engine:
    """An engine for `url`. Pass `statement_timeout_s=None` to switch the statement timeout off."""
    parsed = _parse(url)
    connect_args: dict[str, object] = {"connect_timeout": CONNECT_TIMEOUT_S}
    if (ssl_mode := _ssl_mode(parsed)) is not None:
        connect_args["sslmode"] = ssl_mode
    if statement_timeout_s is not None:
        connect_args["options"] = f"-c statement_timeout={statement_timeout_s * 1000}"
    return create_engine(parsed, connect_args=connect_args, pool_pre_ping=True)


def redacted_target(url: str) -> str:
    """`postgresql://host/db`: no user, password, port or query. Fails closed to a fixed phrase."""
    try:
        parsed = make_url(url)
    except ArgumentError:
        return "remote database"
    if not parsed.host:
        return "remote database"
    return f"postgresql://{parsed.host}/{parsed.database or ''}"

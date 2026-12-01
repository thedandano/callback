"""Decorator that adds storage notices to every MCP tool reply.

`models.envelope.ok()` sits in the lowest layer and cannot call storage, so the tools layer
asks `get_storage().notices()` after each call and attaches the result. The stamp is re-read
every time because `callback migrate` can run in a terminal while the server is alive.
"""

import functools
import inspect
from collections.abc import Callable
from typing import Any

from callback.config.logging import log
from callback.models.envelope import Notice, err
from callback.repositories.ports import (
    StorageMigratedRestart,
    StorageSchemaNewer,
    StorageUnavailable,
)
from callback.repositories.storage import get_storage


def _schema_newer_error(exc: StorageSchemaNewer) -> dict:
    return err(
        stage="storage",
        code="storage_schema_newer",
        message=str(exc),
        retriable=False,
        host_action="Tell the user to upgrade callback on this machine, then retry.",
    )


def _migrated_restart_error(exc: StorageMigratedRestart) -> dict:
    return err(
        stage="storage",
        code="storage_migrated_restart",
        message=str(exc),
        retriable=False,
        host_action="Tell the user to restart callback (restart the MCP host), then retry.",
    )


def _check() -> tuple[list[Notice], dict | None]:
    """Return (notices, refusal). A refusal means this process is stale: the database is newer
    than this callback, or the profile moved into the database after the server started."""
    try:
        return get_storage().notices(), None
    except StorageSchemaNewer as exc:
        return [], _schema_newer_error(exc)
    except StorageMigratedRestart as exc:
        return [], _migrated_restart_error(exc)
    except (StorageUnavailable, OSError, RuntimeError) as exc:
        # RuntimeError: `Path.home()` fails without a home directory.
        # The tool reports its own storage error; a notice check must not hide the real reply.
        log("WARNING", {"event": "storage_notice_check_failed", "error": str(exc)})
        return [], None


def _attach(reply: Any, notices: list[Notice]) -> Any:
    """Add notices to a success reply. Error replies and empty lists leave the reply as is."""
    if not notices or not isinstance(reply, dict) or reply.get("status") != "ok":
        return reply
    return {**reply, "notices": [*reply.get("notices", []), *(n.model_dump() for n in notices)]}


def with_storage_notices(fn: Callable, *, guard: bool = True) -> Callable:
    """Wrap a tool so its reply carries storage notices.

    With `guard`, a database written by a newer callback refuses the call with
    `storage_schema_newer`. Tools that never touch storage (`check_update`) pass `guard=False`
    so the user can still learn that an upgrade exists.
    """

    def refusal() -> dict | None:
        return _check()[1] if guard else None

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            if (blocked := refusal()) is not None:
                return blocked
            return _attach(await fn(*args, **kwargs), _check()[0])

        return async_wrapper

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if (blocked := refusal()) is not None:
            return blocked
        return _attach(fn(*args, **kwargs), _check()[0])

    return wrapper

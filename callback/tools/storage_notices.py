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
    StorageConfigUnsafe,
    StorageError,
    StorageMigratedRestart,
    StorageNotConfigured,
    StorageSchemaNewer,
    StorageUnavailable,
)
from callback.repositories.storage import Storage, get_storage
from callback.tools.errors import storage_unavailable_error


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


def _not_configured_error(exc: StorageNotConfigured) -> dict:
    return err(
        stage="storage",
        code="storage_not_configured",
        message=str(exc),
        retriable=False,
        host_action="Tell the user to run `callback config storage remote`, then restart callback.",
    )


def _config_unsafe_error(exc: StorageConfigUnsafe) -> dict:
    return err(
        stage="storage",
        code="storage_config_unsafe",
        message=str(exc),
        retriable=False,
        host_action="Tell the user to make their callback settings file private, then restart.",
    )


def _storage_error(exc: StorageError) -> dict:
    return err(
        stage="storage",
        code="storage_error",
        message=str(exc),
        retriable=False,
        host_action="Tell the user storage failed, with this message.",
    )


def _refusal_for(exc: StorageError) -> dict:
    """The error envelope for any storage error, most specific mapping first."""
    if isinstance(exc, StorageSchemaNewer):
        return _schema_newer_error(exc)
    if isinstance(exc, StorageMigratedRestart):
        return _migrated_restart_error(exc)
    if isinstance(exc, StorageNotConfigured):
        return _not_configured_error(exc)
    if isinstance(exc, StorageConfigUnsafe):
        return _config_unsafe_error(exc)
    if isinstance(exc, StorageUnavailable):
        return storage_unavailable_error(exc)
    return _storage_error(exc)


def _notices_of(built: Storage) -> tuple[list[Notice], dict | None]:
    try:
        return built.notices(), None
    except StorageUnavailable as exc:
        # The stamp read failed: the tool reports its own storage error, and a tool that needs no
        # storage (load_jd fetches only) keeps working while the remote is down.
        log("WARNING", {"event": "storage_notice_check_failed", "error": str(exc)})
        return [], None
    except StorageError as exc:
        return [], _refusal_for(exc)


def _check() -> tuple[list[Notice], dict | None]:
    """Return (notices, refusal). A refusal means storage cannot be used as configured: not set
    up, settings unsafe, database newer than this callback, profile moved while this process ran,
    or any other storage error raised while building it. No storage exception escapes."""
    try:
        built = get_storage()
    except StorageError as exc:
        return [], _refusal_for(exc)
    except (OSError, RuntimeError) as exc:
        # RuntimeError: `Path.home()` fails without a home directory.
        log("WARNING", {"event": "storage_notice_check_failed", "error": str(exc)})
        return [], None
    try:
        return _notices_of(built)
    except (OSError, RuntimeError) as exc:
        log("WARNING", {"event": "storage_notice_check_failed", "error": str(exc)})
        return [], None


def _attach(reply: Any, notices: list[Notice]) -> Any:
    """Add notices to a success reply. Error replies and empty lists leave the reply as is."""
    if not notices or not isinstance(reply, dict) or reply.get("status") != "ok":
        return reply
    return {**reply, "notices": [*reply.get("notices", []), *(n.model_dump() for n in notices)]}


def _wrap_async(fn: Callable, refusal: Callable[[], dict | None]) -> Callable:
    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> Any:
        if (blocked := refusal()) is not None:
            return blocked
        try:
            return _attach(await fn(*args, **kwargs), _check()[0])
        except StorageUnavailable as exc:
            return storage_unavailable_error(exc)

    return wrapper


def _wrap_sync(fn: Callable, refusal: Callable[[], dict | None]) -> Callable:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if (blocked := refusal()) is not None:
            return blocked
        try:
            return _attach(fn(*args, **kwargs), _check()[0])
        except StorageUnavailable as exc:
            return storage_unavailable_error(exc)

    return wrapper


def with_storage_notices(fn: Callable, *, guard: bool = True) -> Callable:
    """Wrap a tool so its reply carries storage notices.

    With `guard`, a database written by a newer callback refuses the call with
    `storage_schema_newer`, and a remote mode that is not set up (or whose settings file is
    readable by others) refuses it too. A tool that lets an unreachable remote store escape gets
    the retriable `storage_unavailable` reply; nothing falls back to local data. Tools that never
    touch storage (`check_update`) pass `guard=False` so the user can still learn that an
    upgrade exists.
    """

    def refusal() -> dict | None:
        return _check()[1] if guard else None

    wrap = _wrap_async if inspect.iscoroutinefunction(fn) else _wrap_sync
    return wrap(fn, refusal)

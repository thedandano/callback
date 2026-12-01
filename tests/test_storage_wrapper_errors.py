"""A StorageError inside a wrapped tool body becomes an error envelope, not an exception."""

import asyncio

import pytest

from callback.repositories.ports import (
    StorageError,
    StorageMigratedRestart,
    StorageSchemaNewer,
    StorageUnavailable,
)
from callback.tools import get_search_preferences as get_prefs_module
from callback.tools import set_search_preferences as set_prefs_module
from callback.tools.storage_notices import with_storage_notices

PREFERENCES = {
    "home_location": "Anytown, USA",
    "work_types": ["remote"],
    "target_titles": ["Software Engineer"],
}
PLAIN = StorageError('relation "profile_doc" does not exist')


class _FailingStorage:
    """A storage whose profile raises the given error on first use."""

    def __init__(self, error: StorageError):
        self._error = error

    @property
    def profile(self):
        raise self._error


def _get_preferences():
    return get_prefs_module.get_search_preferences()


def _set_preferences():
    return set_prefs_module.set_search_preferences(PREFERENCES)


def _sync_tool():
    raise StorageError("permission denied for table profile_doc")


async def _async_tool():
    raise StorageError("permission denied for table profile_doc")


@pytest.mark.parametrize(
    ("call", "error", "expected"),
    [
        (_get_preferences, PLAIN, ("storage_error", False)),
        (_set_preferences, PLAIN, ("storage_error", False)),
        (_get_preferences, StorageUnavailable("db down"), ("storage_unavailable", True)),
        (_set_preferences, StorageSchemaNewer("too new"), ("storage_schema_newer", False)),
        (_get_preferences, StorageMigratedRestart("moved"), ("storage_migrated_restart", False)),
    ],
)
def test_a_storage_error_in_a_tool_body_becomes_an_error_envelope(
    call, error, expected, monkeypatch, tmp_path
):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    failing = _FailingStorage(error)
    monkeypatch.setattr(get_prefs_module, "get_storage", lambda: failing)
    monkeypatch.setattr(set_prefs_module, "get_storage", lambda: failing)

    reply = with_storage_notices(call)()

    assert (reply["error"]["code"], reply["error"]["retriable"]) == expected


def test_a_plain_storage_error_from_a_sync_tool_is_an_envelope(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    reply = with_storage_notices(_sync_tool)()

    assert (reply["status"], reply["error"]["code"]) == ("error", "storage_error")


def test_a_plain_storage_error_from_an_async_tool_is_an_envelope(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))

    reply = asyncio.run(with_storage_notices(_async_tool)())

    assert (reply["status"], reply["error"]["code"]) == ("error", "storage_error")

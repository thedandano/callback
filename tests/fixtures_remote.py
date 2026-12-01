"""Fixtures for remote mode: the environment `callback config storage remote` leaves behind.

`remote_env` points at a host that does not exist (nothing is contacted until a call is made),
`unreachable_remote_env` at a closed local port, so a real call fails fast with "refused".
"""

import pytest

from callback.repositories import storage

REMOTE_PASSWORD = "pw-never-in-a-reply"  # noqa: S105 - fake test value
REMOTE_SECRET_KEY = "s3-secret-never-in-a-reply"  # noqa: S105 - fake test value
REMOTE_KEY_ID = "key-id-never-in-a-reply"


def set_remote_env(monkeypatch: pytest.MonkeyPatch, database_url: str, **extra: str) -> None:
    values = {
        "CALLBACK_STORAGE": "remote",
        "CALLBACK_DATABASE_URL": database_url,
        "CALLBACK_BLOB_BUCKET": "callback-test",
        "CALLBACK_BLOB_PREFIX": "callback",
        "CALLBACK_S3_ENDPOINT": "",
        "CALLBACK_S3_ACCESS_KEY_ID": REMOTE_KEY_ID,
        "CALLBACK_S3_SECRET_ACCESS_KEY": REMOTE_SECRET_KEY,
        **extra,
    }
    for name, value in values.items():
        monkeypatch.setenv(name, value)


@pytest.fixture(autouse=True)
def clear_remote_caches():
    """The remote engine and the 60 s stamp cache live for the process: reset them per test."""
    storage.remote_engine.cache_clear()
    storage._remote_revisions.clear()  # pyright: ignore[reportPrivateUsage]
    storage._mode_checks.clear()  # pyright: ignore[reportPrivateUsage]
    yield
    storage.remote_engine.cache_clear()
    storage._remote_revisions.clear()  # pyright: ignore[reportPrivateUsage]
    storage._mode_checks.clear()  # pyright: ignore[reportPrivateUsage]


@pytest.fixture
def remote_env(monkeypatch):
    url = f"postgresql://callback:{REMOTE_PASSWORD}@db.example.com:5432/callback"
    set_remote_env(monkeypatch, url)
    return url


@pytest.fixture
def unreachable_remote_env(monkeypatch):
    url = f"postgresql://callback:{REMOTE_PASSWORD}@127.0.0.1:1/callback"
    set_remote_env(monkeypatch, url)
    return url

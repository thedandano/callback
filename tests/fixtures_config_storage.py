"""Fixtures for the `config storage` tests; kept out of tests/conftest.py on purpose."""

from __future__ import annotations

import os

import pytest

# The CLI copies env.json into os.environ, so restore these keys after each test
# or a `config storage remote` write leaks into later tests.
STORAGE_ENV_KEYS = (
    "CALLBACK_STORAGE",
    "CALLBACK_DATABASE_URL",
    "CALLBACK_BLOB_BUCKET",
    "CALLBACK_BLOB_PREFIX",
    "CALLBACK_S3_ENDPOINT",
    "CALLBACK_S3_ACCESS_KEY_ID",
    "CALLBACK_S3_SECRET_ACCESS_KEY",
)


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    """Point the settings file at a scratch dir."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    saved = {key: os.environ.pop(key, None) for key in STORAGE_ENV_KEYS}
    yield tmp_path
    for key, value in saved.items():
        os.environ.pop(key, None)
        if value is not None:
            os.environ[key] = value

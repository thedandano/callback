"""Fixtures for the `config storage` tests; kept out of tests/conftest.py on purpose."""

from __future__ import annotations

import pytest


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    """Point the settings file at a scratch dir."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path

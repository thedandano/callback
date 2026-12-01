"""Fixtures for the migration tests: a data folder with legacy profile files and a baseline ledger.

Import the fixtures you need into the test module; `tests/conftest.py` is not touched.
"""

import sqlite3
from pathlib import Path

import pytest

from callback.config import paths
from callback.repositories import ledger

MIGRATION_NOTICE = {
    "code": "storage_migration_available",
    "message": (
        "A storage migration is available. Tell the user, and offer to run "
        "the migrate_storage tool (dry run first) or `callback migrate`."
    ),
    "user_action": "callback migrate --dry-run",
    "severity": "info",
}

LEGACY_FILES = {
    "profile-wiki/jane/index.md": "# index\n",
    "profile-wiki/jane/experience/story-001.md": "---\ntype: story\n---\n# story\n",
    "compiled_profile.json": '{"skills": []}',
    "accomplishments.json": '{"onboard_text": "hi"}',
    "preferences.json": "{}",
    "inputs/jane.txt": "Jane Doe\n",
}


@pytest.fixture
def data_home(tmp_path, monkeypatch) -> Path:
    """Point the data folder at a throwaway place; return `data_dir()`."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "xdg"))
    return paths.data_dir()


@pytest.fixture
def legacy_profile(data_home) -> dict[str, str]:
    for name, text in LEGACY_FILES.items():
        target = data_home / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return LEGACY_FILES


@pytest.fixture
def baseline_ledger(data_home) -> Path:
    """A ledger.db as every existing install has it: tables, no Alembic version."""
    ledger.connect().close()
    return paths.ledger_path()


def read_tables(db_path: Path) -> dict[str, list[tuple]]:
    """Table name -> column rows (name, type, notnull, pk), to compare two schemas."""
    conn = sqlite3.connect(str(db_path))
    try:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
            )
        ]
        return {
            name: [
                (c[1], c[2], c[3], c[5])
                for c in conn.execute(f"PRAGMA table_info({name})")  # noqa: S608 - fixed names
            ]
            for name in names
        }
    finally:
        conn.close()


def read_revision(db_path: Path) -> str | None:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()
    return row[0] if row else None


def snapshot(root: Path) -> dict[str, tuple[int, int]]:
    """Every file under `root` -> (size, mtime_ns); equal snapshots mean nothing was written.

    SQLite's `-wal` / `-shm` side files are skipped: even a read-only open of a WAL database
    creates them, and they hold no data of their own.
    """
    return {
        str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.name.endswith(("-wal", "-shm"))
    }

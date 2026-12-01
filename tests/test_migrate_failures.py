# ruff: noqa: F811  (fixtures imported from tests/fixtures_*.py are redefined as arguments)
"""A failed migration or move says what it did, what rolled back, the backup and the way out.

Each test injects a failure at one stage, after the earlier stages really ran, and compares the
whole error text. "Nothing was changed" is only ever said when that is true.
"""

import asyncio
from datetime import UTC, datetime

import pytest
from typer.testing import CliRunner

from callback.cli import app
from callback.config import paths
from callback.repositories import migrate, move, profile_copy, remote_config
from callback.repositories.ports import StorageError, StorageUnavailable
from callback.repositories.profile_copy import MigrationDataError
from callback.tools.migrate_storage import migrate_storage
from tests.fixtures_migrate import data_home, legacy_profile  # noqa: F401
from tests.fixtures_move import (
    blank_remote_env,  # noqa: F401
    fake_remote,
    local_store,  # noqa: F401
    to_local_endpoints,
    to_remote_endpoints,
)

NOW = datetime(2026, 12, 5, 9, 0, 0, tzinfo=UTC)
BACKUP = "wrote the backup tarball"
MOVE_RECOVERY = (
    "The run is safe to repeat: fix the cause, then run the same command again; the target "
    "keeps what was copied and nothing was deleted from the source."
)


def _backup_path() -> str:
    return str(migrate.backups_dir() / "pre-migrate-20261205T090000Z.tar.gz")


def _expected(error: str, failed: str, done: list[str], recovery: str, hints: str = "") -> str:
    return (
        f"{error}. Failed while: {failed}. Done and kept: {'; '.join(done)}. "
        f"Backup: {_backup_path()}. {hints}{recovery}"
    )


def _raiser(error: Exception):
    def raise_it(*_args, **_kwargs):
        raise error

    return raise_it


# The old profile files into the database


def _legacy_run() -> migrate.Report:
    return migrate.run_migration(migrate.make_plan(), NOW)


@pytest.mark.parametrize(
    ("target", "error", "failed", "done"),
    [
        (
            "_move_legacy_stories",
            MigrationDataError("accomplishments.json is not valid JSON"),
            "moved legacy stories onto pages",
            [BACKUP],
        ),
        (
            "_apply_schema",
            StorageUnavailable("the ledger is locked"),
            "upgraded the schema",
            [BACKUP, "moved legacy stories onto pages"],
        ),
        (
            "_copy_profile",
            MigrationDataError("the copy did not verify"),
            "copied the profile into the database (rolled back: none of that step's data was kept)",
            [BACKUP, "moved legacy stories onto pages", "upgraded the schema"],
        ),
    ],
)
def test_a_failed_profile_migration_reports_each_stage_it_reached(
    target, error, failed, done, legacy_profile, monkeypatch
):
    monkeypatch.setattr(migrate, target, _raiser(error))

    with pytest.raises(migrate.MigrationIncomplete) as raised:
        _legacy_run()

    recovery = migrate.Progress().recovery
    assert str(raised.value) == _expected(str(error), failed, done, recovery)


def test_a_failed_rename_reports_that_the_copy_is_kept(legacy_profile, monkeypatch):
    error = OSError("disk full")
    monkeypatch.setattr(profile_copy, "retire_legacy_files", _raiser(error))

    with pytest.raises(migrate.MigrationIncomplete) as raised:
        _legacy_run()

    done = [
        BACKUP,
        "moved legacy stories onto pages",
        "upgraded the schema",
        "copied the profile into the database",
    ]
    assert str(raised.value) == _expected(
        "disk full", "renamed the legacy files", done, migrate.Progress().recovery
    )


def test_an_error_before_anything_changed_is_re_raised_as_it_was(legacy_profile, monkeypatch):
    error = migrate.MigrationBackupError("backup to x failed: no space")
    monkeypatch.setattr(migrate, "write_backup", _raiser(error))

    with pytest.raises(migrate.MigrationBackupError) as raised:
        _legacy_run()

    assert (raised.value, migrate.describe_failure(raised.value)) == (
        error,
        "backup to x failed: no space; nothing was changed",
    )


def test_the_cli_prints_the_stage_report_not_nothing_was_changed(legacy_profile, monkeypatch):
    monkeypatch.setattr(migrate, "_apply_schema", _raiser(StorageUnavailable("db locked")))

    result = CliRunner().invoke(app, ["migrate", "--yes"])

    assert result.exit_code == 1
    assert "nothing was changed" not in result.output
    assert "Failed while: upgraded the schema" in result.output
    assert "Backup: " in result.output
    assert "pre-migrate-" in result.output
    assert "Done and kept: wrote the backup tarball; moved legacy stories onto pages." in (
        result.output.replace("\n", " ")
    )


def test_the_tool_reports_the_stage_it_reached(legacy_profile, monkeypatch):
    plan = migrate.make_plan()
    token = migrate.tokens.issue(plan.plan_hash)
    monkeypatch.setattr(migrate, "_apply_schema", _raiser(StorageUnavailable("db locked")))

    reply = asyncio.run(migrate_storage(dry_run=False, confirm_token=token))

    message = reply["error"]["message"]
    assert (reply["error"]["code"], "nothing was changed" in message) == ("migration_failed", False)
    assert "Failed while: upgraded the schema" in message
    assert "Backup: " in message


# Moves between the local store and the remote


def _to_remote(remote):
    endpoints = to_remote_endpoints(remote)
    plan = move.make_plan(move.TO_REMOTE, endpoints)
    return move.run(plan, endpoints, NOW)


@pytest.mark.parametrize(
    ("patch", "failed", "done"),
    [
        (
            (migrate, "upgrade_engine"),
            "upgraded the target schema",
            [BACKUP],
        ),
        (
            (move, "_write_rows"),
            "wrote the rows (rolled back: none of that step's data was kept)",
            [BACKUP, "upgraded the target schema", "copied the files"],
        ),
        (
            (move, "_rebuild"),
            "rebuilt the derived profile pages",
            [BACKUP, "upgraded the target schema", "copied the files", "wrote the rows"],
        ),
        (
            (remote_config, "set_storage_mode"),
            "set CALLBACK_STORAGE=remote",
            [
                BACKUP,
                "upgraded the target schema",
                "copied the files",
                "wrote the rows",
                "rebuilt the derived profile pages",
            ],
        ),
    ],
)
def test_a_failed_move_reports_each_stage_it_reached(patch, failed, done, local_store, tmp_path):
    remote = fake_remote(tmp_path)
    error = StorageUnavailable("the remote went away")
    owner, name = patch
    original = getattr(owner, name)
    setattr(owner, name, _raiser(error))
    try:
        with pytest.raises(migrate.MigrationIncomplete) as raised:
            _to_remote(remote)
    finally:
        setattr(owner, name, original)

    assert str(raised.value) == _expected(str(error), failed, done, MOVE_RECOVERY)


def test_a_failed_to_local_names_the_ledger_that_was_moved_aside(
    local_store, tmp_path, monkeypatch
):
    remote = fake_remote(tmp_path)
    _to_remote(remote)
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")
    endpoints = to_local_endpoints(remote)
    plan = move.make_plan(move.TO_LOCAL, endpoints)
    monkeypatch.setattr(move.move_blobs, "execute_copies", _raiser(StorageError("download failed")))

    with pytest.raises(migrate.MigrationIncomplete) as raised:
        move.run(plan, endpoints, NOW)

    hints = (
        f"The previous ledger is kept as ledger.db.replaced-20261205T090000Z in "
        f"{paths.data_dir()}. To undo, delete the new ledger.db and rename that file "
        "back to ledger.db. "
    )
    done = [BACKUP, "moved ledger.db aside", "upgraded the target schema"]
    assert str(raised.value) == _expected(
        "download failed", "copied the files", done, MOVE_RECOVERY, hints
    )

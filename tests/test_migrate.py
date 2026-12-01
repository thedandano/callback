"""Explicit storage migration: detection, plan, backup, stamp, tokens, notices, CLI."""

import asyncio
import sqlite3
import tarfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastmcp.server.elicitation import (
    AcceptedElicitation,
    CancelledElicitation,
    DeclinedElicitation,
)
from typer.testing import CliRunner

from callback.cli import app
from callback.config import paths
from callback.repositories import ledger, migrate
from callback.repositories.migrate import ConfirmTokens, Detection
from callback.repositories.storage import get_storage
from callback.tools.find_job import find_job
from callback.tools.migrate_storage import migrate_storage
from callback.tools.storage_notices import with_storage_notices
from tests.fixtures_migrate import (
    LEGACY_FILES,
    MIGRATION_NOTICE,
    read_revision,
    read_tables,
    snapshot,
)

pytest_plugins = ["tests.fixtures_migrate"]

LEGACY_LISTING = tuple(sorted((name, len(text.encode())) for name, text in LEGACY_FILES.items()))


def _run(**kwargs) -> dict:
    return asyncio.run(migrate_storage(**kwargs))


def _confirmed_run(ctx=None) -> dict:
    token = _run()["data"]["confirm_token"]
    return _run(dry_run=False, confirm_token=token, ctx=ctx)


def _ctx(*, supported: bool, answer=None) -> SimpleNamespace:
    async def elicit(message, response_type):
        return answer

    session = SimpleNamespace(check_client_capability=lambda capability: supported)
    return SimpleNamespace(session=session, elicit=elicit)


def test_detect_fresh_machine(data_home):
    assert migrate.detect() == Detection(
        ledger_present=False,
        tables_present=False,
        schema_revision=None,
        head_revision="0001",
        profile_migrated_at=None,
        legacy_files=(),
    )


def test_detect_existing_ledger_without_version_means_stamp(
    baseline_ledger, legacy_profile, tmp_path
):
    plan = migrate.make_plan()

    expected = (
        Detection(
            ledger_present=True,
            tables_present=True,
            schema_revision=None,
            head_revision="0001",
            profile_migrated_at=None,
            legacy_files=LEGACY_LISTING,
        ),
        ("stamp schema revision 0001 on the existing ledger",),
    )
    assert (plan.detection, plan.actions) == expected


def test_dry_run_writes_nothing(baseline_ledger, legacy_profile, tmp_path):
    before = snapshot(tmp_path)

    migrate.make_plan()
    reply = _run()

    assert reply["status"] == "ok"
    assert snapshot(tmp_path) == before


def test_dry_run_on_fresh_machine_creates_no_files(data_home, tmp_path):
    before = snapshot(tmp_path)

    _run()

    assert snapshot(tmp_path) == before


def test_backup_contains_ledger_and_every_legacy_file(baseline_ledger, legacy_profile):
    report = migrate.run_migration(migrate.make_plan())

    with tarfile.open(report.backup_path, "r:gz") as tar:
        stored = sorted(tar.getnames())
    assert stored == sorted(["ledger.db", *LEGACY_FILES])
    assert report.backed_up_files == len(stored)


def test_run_stamps_baseline_and_leaves_tables_alone(baseline_ledger, legacy_profile):
    tables_before = read_tables(baseline_ledger)

    report = migrate.run_migration(migrate.make_plan())

    actual = (
        read_revision(baseline_ledger),
        read_tables(baseline_ledger),
        (report.changed, report.schema_revision),
        migrate.make_plan().actions,
    )
    expected = (
        "0001",
        {**tables_before, "alembic_version": [("version_num", "VARCHAR(32)", 1, 1)]},
        (True, "0001"),
        (),
    )
    assert actual == expected


def test_fresh_machine_gets_the_same_tables_as_today(data_home, tmp_path, monkeypatch):
    migrate.run_migration(migrate.make_plan())
    created = read_tables(paths.ledger_path())
    created.pop("alembic_version")

    other = tmp_path / "today" / "ledger.db"
    monkeypatch.setattr(paths, "ledger_path", lambda: other)
    ledger.connect().close()

    assert created == read_tables(other)


def test_second_run_is_a_noop_without_backup(baseline_ledger, legacy_profile):
    migrate.run_migration(migrate.make_plan())

    report = migrate.run_migration(migrate.make_plan())

    assert report.to_dict() == {
        "changed": False,
        "backup_path": None,
        "schema_revision": "0001",
        "actions": [],
        "backed_up_files": 0,
        "undo": None,
        "note": report.to_dict()["note"],
    }


def test_report_says_this_release_only_stamps(baseline_ledger):
    reply = _confirmed_run()

    report = reply["data"]["report"]
    actual = (
        "only stamps the database schema" in report["note"],
        report["schema_revision"],
        [n["code"] for n in reply["notices"]],
    )
    assert actual == (True, "0001", ["migration_report_relay"])


def test_notice_appears_then_disappears_while_server_stays_alive(baseline_ledger):
    tool = with_storage_notices(find_job)
    storage = get_storage()

    first = tool(company="Acme", title="SWE")
    migrate.run_migration(migrate.make_plan())
    second = tool(company="Acme", title="SWE")

    assert first["notices"] == [MIGRATION_NOTICE]
    assert "notices" not in second
    assert get_storage() is storage


def test_a_tool_call_never_migrates(baseline_ledger, legacy_profile, tmp_path):
    tool = with_storage_notices(find_job)

    tool(company="Acme", title="SWE")

    assert read_revision(baseline_ledger) is None
    assert not (paths.data_dir() / "backups").exists()


def test_schema_newer_refuses_storage_tools_but_not_check_update(baseline_ledger):
    conn = sqlite3.connect(str(baseline_ledger))
    conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
    conn.execute("INSERT INTO alembic_version VALUES ('9999')")
    conn.commit()
    conn.close()

    refused = with_storage_notices(find_job)(company="Acme", title="SWE")
    allowed = with_storage_notices(lambda: {"status": "ok"}, guard=False)()

    assert refused == {
        "status": "error",
        "error": {
            "stage": "storage",
            "code": "storage_schema_newer",
            "message": f"{baseline_ledger} was migrated to schema 9999 by a newer callback "
            "(this one knows up to 0001). Upgrade callback on this machine.",
            "retriable": False,
            "host_action": "Tell the user to upgrade callback on this machine, then retry.",
        },
    }
    assert allowed == {"status": "ok"}


def test_token_is_required(baseline_ledger):
    reply = _run(dry_run=False)

    assert reply["error"]["code"] == "migration_confirm_required"
    assert read_revision(baseline_ledger) is None


def test_expired_token_is_refused(baseline_ledger, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(migrate, "tokens", ConfirmTokens(lambda: now[0]))
    token = _run()["data"]["confirm_token"]

    now[0] = migrate.CONFIRM_TOKEN_TTL_S + 1
    reply = _run(dry_run=False, confirm_token=token)

    assert reply["error"]["code"] == "migration_confirm_required"
    assert "expired" in reply["error"]["message"]
    assert read_revision(baseline_ledger) is None


def test_changed_data_since_dry_run_is_refused(baseline_ledger, legacy_profile):
    token = _run()["data"]["confirm_token"]
    (paths.data_dir() / "preferences.json").write_text('{"changed": true}', encoding="utf-8")

    reply = _run(dry_run=False, confirm_token=token)

    assert reply["error"]["code"] == "migration_confirm_required"
    assert "plan_changed" in reply["error"]["message"]
    assert read_revision(baseline_ledger) is None


def test_token_works_once(baseline_ledger):
    token = _run()["data"]["confirm_token"]
    _run(dry_run=False, confirm_token=token)

    reply = _run(dry_run=False, confirm_token=token)

    assert reply["error"]["code"] == "migration_confirm_required"
    assert "unknown_token" in reply["error"]["message"]


@pytest.mark.parametrize("answer", [DeclinedElicitation(), CancelledElicitation()])
def test_user_saying_no_cancels(baseline_ledger, answer):
    reply = _confirmed_run(_ctx(supported=True, answer=answer))

    assert reply["error"]["code"] == "migration_declined"
    assert read_revision(baseline_ledger) is None
    assert not (paths.data_dir() / "backups").exists()


def test_broken_elicitation_hands_back_a_fresh_token_and_changes_nothing(baseline_ledger, caplog):
    async def broken_elicit(message, response_type):
        raise RuntimeError("host dropped the request")

    ctx = _ctx(supported=True)
    ctx.elicit = broken_elicit

    with caplog.at_level("WARNING"):
        first = _confirmed_run(ctx)
    revision_after_failure = read_revision(baseline_ledger)
    retry = _run(
        dry_run=False,
        confirm_token=first["data"]["confirm_token"],
        ctx=_ctx(supported=False),
    )

    actual = (
        first["status"],
        "confirm_token" in first["data"],
        revision_after_failure,
        "migrate_elicit_failed" in caplog.text,
        retry["data"]["report"]["schema_revision"],
    )
    assert actual == ("ok", True, None, True, "0001")


def test_backup_tarball_is_private(baseline_ledger, legacy_profile):
    report = migrate.run_migration(migrate.make_plan())

    assert Path(str(report.backup_path)).stat().st_mode & 0o777 == 0o600


def test_run_logs_plan_and_apply_events(baseline_ledger, caplog):
    with caplog.at_level("INFO"):
        migrate.run_migration(migrate.make_plan())

    events = ("migrate_plan", "migrate_backup", "migrate_apply", "migrate_done")
    positions = [caplog.text.index(f'"event": "{e}"') for e in events]
    assert positions == sorted(positions)


def test_user_saying_yes_runs_it(baseline_ledger):
    reply = _confirmed_run(_ctx(supported=True, answer=AcceptedElicitation(data="yes")))

    assert reply["data"]["report"]["schema_revision"] == "0001"
    assert read_revision(baseline_ledger) == "0001"


def test_host_without_elicitation_falls_back_to_the_instructed_confirm(baseline_ledger, caplog):
    with caplog.at_level("INFO"):
        reply = _confirmed_run(_ctx(supported=False))

    assert reply["data"]["report"]["schema_revision"] == "0001"
    assert '"path": "instructed_confirm"' in caplog.text


def test_dry_run_reply_tells_the_agent_to_get_a_yes(baseline_ledger):
    reply = _run()

    actual = (
        reply["next_action"].startswith("Show this plan to the user and get an explicit yes"),
        reply["data"]["plan"]["plan_hash"],
        reply["data"]["confirm_token_expires_in_s"],
    )
    assert actual == (True, migrate.make_plan().plan_hash, 600)


def test_unsupported_action_is_refused(baseline_ledger):
    reply = _run(action="to_remote")

    assert reply["error"]["code"] == "unsupported_action"


def test_cli_dry_run_prints_plan_and_writes_nothing(baseline_ledger, tmp_path):
    before = snapshot(tmp_path)

    result = CliRunner().invoke(app, ["migrate", "--dry-run"])

    assert result.exit_code == 0
    assert "stamp schema revision 0001" in result.output
    assert snapshot(tmp_path) == before


def test_cli_declined_prompt_changes_nothing(baseline_ledger):
    result = CliRunner().invoke(app, ["migrate"], input="n\n")

    assert result.exit_code == 1
    assert "cancelled" in result.output
    assert read_revision(baseline_ledger) is None


def test_cli_yes_backs_up_and_stamps(baseline_ledger, legacy_profile):
    result = CliRunner().invoke(app, ["migrate", "--yes"])

    assert result.exit_code == 0
    assert "backup_path:" in result.output
    assert read_revision(baseline_ledger) == "0001"
    assert len(migrate.list_backups()) == 1


def test_config_status_shows_storage_state(baseline_ledger):
    result = CliRunner().invoke(app, ["config", "status"])

    assert "storage mode: local" in result.output
    assert "schema revision: none (latest 0001)" in result.output
    assert "migration pending: yes" in result.output
    assert "backups: none" in result.output

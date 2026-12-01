# ruff: noqa: F811  (fixtures imported from tests/fixtures_*.py are redefined as arguments)
"""`migrate_storage` with `to_remote`, `to_local` and `merge_into_remote`.

The remote settings are asked for through the host's own form (never the agent), and no secret
may appear in a reply, a log line or a trace payload.
"""

import asyncio
import json
import logging
import os
from types import SimpleNamespace

import pytest
from fastmcp.server.elicitation import AcceptedElicitation, DeclinedElicitation

from callback.config import observability, paths, settings
from callback.repositories import move
from callback.services.profile_rebuild import rebuild_derived
from callback.tools.migrate_storage import RemoteStorageForm, migrate_storage
from tests.fixtures_migrate import data_home, legacy_profile  # noqa: F401
from tests.fixtures_move import (
    blank_remote_env,  # noqa: F401
    fake_remote,
    local_store,  # noqa: F401
    to_remote_endpoints,
)
from tests.fixtures_remote import (
    REMOTE_KEY_ID,
    REMOTE_PASSWORD,
    REMOTE_SECRET_KEY,
    clear_remote_caches,  # noqa: F401
    set_remote_env,
)

SECRETS = (REMOTE_PASSWORD, REMOTE_SECRET_KEY, REMOTE_KEY_ID)
FORM = RemoteStorageForm(
    database_url="postgresql://callback@db.example.com:5432/callback",
    database_password=REMOTE_PASSWORD,
    bucket="callback-test",
    access_key_id=REMOTE_KEY_ID,
    secret_access_key=REMOTE_SECRET_KEY,
)
REMOTE_URL = f"postgresql://callback:{REMOTE_PASSWORD}@db.example.com:5432/callback"


def _call(**kwargs) -> dict:
    return asyncio.run(migrate_storage(**kwargs))


def _ctx(*, supported: bool = True, answers=()) -> SimpleNamespace:
    queue = list(answers)

    async def elicit(message, response_type):
        return queue.pop(0)

    session = SimpleNamespace(check_client_capability=lambda capability: supported)
    return SimpleNamespace(session=session, elicit=elicit)


def _no_secret_anywhere(reply: dict, caplog) -> bool:
    haystack = (
        json.dumps(reply) + caplog.text + json.dumps(observability._sanitize_tool_output(reply))
    )  # pyright: ignore[reportPrivateUsage]
    return not any(secret in haystack for secret in SECRETS)


@pytest.fixture
def configured(local_store, tmp_path, monkeypatch):
    """Remote settings present (storage still local), and a SQLite file as the remote."""
    set_remote_env(monkeypatch, REMOTE_URL, CALLBACK_STORAGE="local")
    remote = fake_remote(tmp_path)
    monkeypatch.setattr(move, "default_endpoints", lambda direction: to_remote_endpoints(remote))
    return remote


def test_without_settings_and_without_elicitation_the_reply_names_the_cli(local_store, caplog):
    reply = _call(action="to_remote")

    assert reply == {
        "status": "error",
        "error": {
            "stage": "storage",
            "code": "storage_not_configured",
            "message": (
                "remote storage needs CALLBACK_DATABASE_URL, CALLBACK_BLOB_BUCKET, "
                "CALLBACK_S3_ACCESS_KEY_ID, CALLBACK_S3_SECRET_ACCESS_KEY; run "
                "`callback config storage remote`; the tool takes no secrets, so use the CLI"
            ),
            "retriable": False,
            "host_action": (
                "Tell the user to run `callback config storage remote` in a terminal, then retry."
            ),
        },
    }


def test_missing_settings_are_asked_of_the_user_and_saved_privately(
    local_store, tmp_path, monkeypatch, caplog
):
    fake = fake_remote(tmp_path)
    monkeypatch.setattr(move, "default_endpoints", lambda direction: to_remote_endpoints(fake))
    ctx = _ctx(answers=[AcceptedElicitation(data=FORM)])

    with caplog.at_level(logging.DEBUG):
        reply = _call(action="to_remote", ctx=ctx)

    saved = settings.read_env_file()
    actual = (
        reply["status"],
        sorted(saved),
        saved["CALLBACK_DATABASE_URL"] == REMOTE_URL,
        oct(paths.env_file().stat().st_mode & 0o777),
        os.environ["CALLBACK_S3_SECRET_ACCESS_KEY"] == REMOTE_SECRET_KEY,
        _no_secret_anywhere(reply, caplog),
    )
    assert actual == (
        "ok",
        [
            "CALLBACK_BLOB_BUCKET",
            "CALLBACK_BLOB_PREFIX",
            "CALLBACK_DATABASE_URL",
            "CALLBACK_S3_ACCESS_KEY_ID",
            "CALLBACK_S3_ENDPOINT",
            "CALLBACK_S3_SECRET_ACCESS_KEY",
        ],
        True,
        "0o600",
        True,
        True,
    )


def test_a_declined_settings_form_returns_storage_not_configured(local_store):
    reply = _call(action="merge_into_remote", ctx=_ctx(answers=[DeclinedElicitation()]))

    assert (reply["error"]["code"], reply["error"]["message"]) == (
        "storage_not_configured",
        "the remote settings were not provided",
    )


def test_a_form_with_a_password_in_the_url_is_refused_without_echoing_it(local_store, caplog):
    bad = RemoteStorageForm(**{**FORM.__dict__, "database_url": REMOTE_URL})

    reply = _call(action="to_remote", ctx=_ctx(answers=[AcceptedElicitation(data=bad)]))

    assert (
        reply["error"]["code"],
        _no_secret_anywhere(reply, caplog),
        settings.read_env_file(),
    ) == (
        "storage_not_configured",
        True,
        {},
    )


def test_a_broken_settings_form_falls_back_to_the_cli_message(local_store, caplog):
    async def broken(message, response_type):
        raise RuntimeError("the host dropped the form")

    ctx = _ctx()
    ctx.elicit = broken

    with caplog.at_level(logging.WARNING):
        reply = _call(action="to_remote", ctx=ctx)

    assert (reply["error"]["code"], "migrate_elicit_failed" in caplog.text) == (
        "storage_not_configured",
        True,
    )


def test_dry_run_returns_a_plan_and_a_token_and_no_secret(configured, caplog):
    with caplog.at_level(logging.DEBUG):
        reply = _call(action="to_remote")

    plan = reply["data"]["plan"]
    actual = (
        plan["direction"],
        plan["target"],
        len(reply["data"]["confirm_token"]) > 10,
        _no_secret_anywhere(reply, caplog),
    )
    assert actual == ("to_remote", "sqlite://remote", True, True)


def test_to_remote_runs_after_the_token_and_the_user_say_yes(configured, caplog):
    token = _call(action="to_remote")["data"]["confirm_token"]

    with caplog.at_level(logging.DEBUG):
        reply = _call(
            action="to_remote",
            dry_run=False,
            confirm_token=token,
            ctx=_ctx(answers=[AcceptedElicitation(data="yes")]),
        )

    report = reply["data"]["report"]
    actual = (
        report["storage_mode_set"],
        report["rows_written"]["runs"],
        [m["session_id"] for m in report["missing_pdfs"]],
        reply["notices"][0]["code"],
        settings.read_env_file()["CALLBACK_STORAGE"],
        _no_secret_anywhere(reply, caplog),
    )
    assert actual == ("remote", 5, ["s5"], "migration_report_relay", "remote", True)


def test_a_wrong_token_is_refused_and_nothing_moves(configured):
    _call(action="to_remote")

    reply = _call(action="to_remote", dry_run=False, confirm_token="not-a-token")

    assert (reply["error"]["code"], "CALLBACK_STORAGE" in settings.read_env_file()) == (
        "migration_confirm_required",
        False,
    )


def test_the_user_saying_no_cancels_the_move(configured):
    token = _call(action="to_remote")["data"]["confirm_token"]

    reply = _call(
        action="to_remote",
        dry_run=False,
        confirm_token=token,
        ctx=_ctx(answers=[AcceptedElicitation(data="no")]),
    )

    assert (reply["error"]["code"], settings.read_env_file()) == ("migration_declined", {})


def test_a_token_from_another_action_does_not_fit_the_plan(configured):
    token = _call(action="merge_into_remote")["data"]["confirm_token"]

    reply = _call(action="to_remote", dry_run=False, confirm_token=token)

    assert reply["error"]["code"] == "migration_confirm_required"


def test_merge_into_remote_runs_through_the_tool(configured):
    token = _call(action="merge_into_remote")["data"]["confirm_token"]

    reply = _call(
        action="merge_into_remote",
        dry_run=False,
        confirm_token=token,
        ctx=_ctx(answers=[AcceptedElicitation(data="yes")]),
    )

    report = reply["data"]["report"]
    assert (report["direction"], report["storage_mode_set"], report["rows_written"]["jobs"]) == (
        "merge_into_remote",
        None,
        5,
    )


def test_to_local_while_local_is_a_plan_with_nothing_to_do(configured):
    reply = _call(action="to_local")

    assert (reply["status"], reply["data"]["plan"]["actions"]) == ("ok", [])


def test_an_unreachable_remote_fails_at_plan_time_without_leaking_secrets(
    local_store, monkeypatch, caplog
):
    set_remote_env(
        monkeypatch,
        f"postgresql://callback:{REMOTE_PASSWORD}@127.0.0.1:1/callback",
        CALLBACK_STORAGE="local",
    )

    with caplog.at_level(logging.DEBUG):
        reply = _call(action="to_remote")

    assert (reply["error"]["code"], _no_secret_anywhere(reply, caplog)) == (
        "migration_failed",
        True,
    )


def test_the_rebuild_function_is_wired_for_merges(configured, monkeypatch):
    seen = []
    monkeypatch.setattr(
        "callback.tools.migrate_storage.rebuild_derived",
        lambda profile, label: seen.append(label) or rebuild_derived(profile, label),
    )
    token = _call(action="merge_into_remote")["data"]["confirm_token"]

    _call(
        action="merge_into_remote",
        dry_run=False,
        confirm_token=token,
        ctx=_ctx(answers=[AcceptedElicitation(data="yes")]),
    )

    assert seen == ["jane"]

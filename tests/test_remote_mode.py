"""M6b-1: remote mode (engine settings, factory, errors, notices cache, redaction, labels).

Nothing here needs a server. `unreachable_remote_env` points at a closed local port so a real
call fails fast with "connection refused"; the Postgres + MinIO flows are in
`tests/test_remote_flows.py` (integration).
"""

import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

import callback.graphs.apply.nodes.render as render_node
from callback.config import paths
from callback.models.envelope import Notice
from callback.models.state import ApplyState
from callback.models.tailored_resume import TailoredResume
from callback.repositories import migrate, pg_engine, storage
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.blob_s3 import S3Blobs
from callback.repositories.adapters.ledger_sql import SqlLedger
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.legacy_files import LegacyFileProfile
from callback.repositories.adapters.sql import SqlProfile
from callback.repositories.pg_engine import build_postgres_engine, redacted_target
from callback.repositories.ports import (
    StorageConfigUnsafe,
    StorageError,
    StorageMigratedRestart,
    StorageNotConfigured,
    StorageSchemaNewer,
    StorageUnavailable,
)
from callback.repositories.storage import RemoteSettings, get_storage, ledger_location
from callback.tools.errors import unexpected_error
from callback.tools.find_job import find_job
from callback.tools.get_search_preferences import get_search_preferences
from callback.tools.record_status import record_status
from callback.tools.storage_notices import with_storage_notices
from callback.tools.submit_tailor import _submit_tailor_artifacts
from tests.fixtures_remote import (  # noqa: F401  (pytest fixtures)
    REMOTE_KEY_ID,
    REMOTE_PASSWORD,
    REMOTE_SECRET_KEY,
    clear_remote_caches,
    remote_env,
    set_remote_env,
    unreachable_remote_env,
)

# Engine settings


def _captured_engine_args(monkeypatch) -> dict:
    captured: dict = {}

    def fake_create_engine(url, **kwargs):
        captured["url"] = url.render_as_string(hide_password=False)
        captured.update(kwargs)
        return "engine"

    monkeypatch.setattr(pg_engine, "create_engine", fake_create_engine)
    return captured


def test_a_remote_host_gets_tls_timeouts_and_pre_ping(monkeypatch):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine("postgresql://u:p@db.example.com/app")

    assert captured == {
        "url": "postgresql+psycopg://u:p@db.example.com/app",
        "connect_args": {
            "connect_timeout": 5,
            "sslmode": "require",
            "options": "-c statement_timeout=15000",
        },
        "pool_pre_ping": True,
    }


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1"])
def test_a_local_host_skips_tls(monkeypatch, host):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine(f"postgresql://u:p@{host}/app")

    assert captured["connect_args"] == {
        "connect_timeout": 5,
        "options": "-c statement_timeout=15000",
    }


def test_the_statement_timeout_can_be_switched_off_for_a_migration(monkeypatch):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine("postgresql://u:p@db.example.com/app", statement_timeout_s=None)

    assert captured["connect_args"] == {"connect_timeout": 5, "sslmode": "require"}


def test_a_stronger_sslmode_in_the_url_is_kept(monkeypatch):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine("postgresql://u:p@db.example.com/app?sslmode=verify-full")

    assert captured["connect_args"]["sslmode"] == "verify-full"


def test_a_weaker_sslmode_is_raised_to_require_and_says_so(monkeypatch, caplog):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine("postgresql://u:p@db.example.com/app?sslmode=disable")

    assert (captured["connect_args"]["sslmode"], caplog.messages) == (
        "require",
        ["database URL asks for sslmode=disable on a remote host; using sslmode=require"],
    )


@pytest.mark.parametrize(
    ("url", "message"),
    [
        (
            "not a url but has pw hunter2",
            "CALLBACK_DATABASE_URL is not a valid database URL; "
            "run `callback config storage remote`",
        ),
        (
            "mysql://u:hunter2@h/db",
            "CALLBACK_DATABASE_URL must be a postgresql:// URL; "
            "run `callback config storage remote`",
        ),
    ],
)
def test_a_bad_database_url_is_refused_without_echoing_it(url, message):
    with pytest.raises(StorageNotConfigured) as raised:
        build_postgres_engine(url)

    assert (str(raised.value), "hunter2" in str(raised.value)) == (message, False)


def test_the_engine_uses_the_installed_psycopg_driver():
    engine = build_postgres_engine("postgresql://u:p@db.example.com/app")

    assert engine.dialect.driver == "psycopg"


def test_the_redacted_target_has_no_user_password_port_or_query():
    url = "postgresql+psycopg://callback:hunter2@db.example.com:6543/app?sslmode=require"

    assert (redacted_target(url), redacted_target("not a url")) == (
        "postgresql://db.example.com/app",
        "remote database",
    )


# Factory


def test_remote_mode_builds_the_sql_and_s3_adapters(remote_env):  # noqa: F811
    built = get_storage()

    actual = (type(built.profile), type(built.ledger), type(built.blobs))

    assert actual == (SqlProfile, SqlLedger, S3Blobs)


def test_remote_settings_come_from_the_environment(remote_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CALLBACK_S3_ENDPOINT", "https://r2.example.com")
    monkeypatch.setenv("CALLBACK_BLOB_PREFIX", "/team/")

    assert storage.remote_settings() == RemoteSettings(
        database_url=remote_env,
        bucket="callback-test",
        prefix="team/",
        endpoint_url="https://r2.example.com",
        access_key_id=REMOTE_KEY_ID,
        secret_access_key=REMOTE_SECRET_KEY,
    )


def test_an_empty_endpoint_and_prefix_mean_aws_and_the_bucket_root(remote_env, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CALLBACK_BLOB_PREFIX", "")

    settings = storage.remote_settings()

    assert (settings.prefix, settings.endpoint_url) == ("", None)


def test_unset_or_local_storage_keeps_todays_adapters(monkeypatch):
    monkeypatch.delenv("CALLBACK_STORAGE", raising=False)
    unset = get_storage()
    get_storage.cache_clear()
    monkeypatch.setenv("CALLBACK_STORAGE", "local")
    local = get_storage()

    actual = [(type(s.profile), type(s.ledger), type(s.blobs)) for s in (unset, local)]

    assert actual == [(LegacyFileProfile, SqliteLedger, LocalBlobs)] * 2


def test_missing_remote_settings_name_the_variables_and_the_command(
    remote_env,  # noqa: F811
    monkeypatch,
):
    monkeypatch.delenv("CALLBACK_BLOB_BUCKET")
    monkeypatch.setenv("CALLBACK_S3_SECRET_ACCESS_KEY", "")

    with pytest.raises(StorageNotConfigured) as raised:
        get_storage()

    assert str(raised.value) == (
        "remote storage needs CALLBACK_BLOB_BUCKET, CALLBACK_S3_SECRET_ACCESS_KEY; "
        "run `callback config storage remote`"
    )


def test_an_unknown_storage_mode_is_refused_not_treated_as_local(monkeypatch):
    monkeypatch.setenv("CALLBACK_STORAGE", "remtoe")

    with pytest.raises(StorageNotConfigured) as raised:
        get_storage()

    assert str(raised.value) == (
        "CALLBACK_STORAGE must be 'local' or 'remote', got 'remtoe'; "
        "run `callback config storage local` or `callback config storage remote`"
    )


def _write_env_file(mode: int) -> None:
    path = paths.env_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    path.chmod(mode)


def test_remote_mode_refuses_a_settings_file_others_can_read(remote_env):  # noqa: F811
    _write_env_file(0o644)

    with pytest.raises(StorageConfigUnsafe) as raised:
        get_storage()

    assert str(raised.value) == (
        f"{paths.env_file()} can be read by other users and holds the remote storage "
        f"credentials. Run `chmod 600 {paths.env_file()}` (or `callback config storage remote` "
        "again), then restart callback. Remote mode stays off until then."
    )


def test_remote_mode_starts_with_a_private_settings_file(remote_env):  # noqa: F811
    _write_env_file(0o600)

    assert type(get_storage().ledger) is SqlLedger


def test_the_tools_report_a_remote_mode_that_is_not_set_up(monkeypatch):
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")
    wrapped = with_storage_notices(find_job)

    reply = wrapped(company="Acme", title="Engineer")

    error = reply["error"]
    actual = (
        error["code"],
        error["retriable"],
        "callback config storage remote" in error["message"],
    )
    assert actual == ("storage_not_configured", False, True)


def test_the_tools_refuse_remote_mode_with_a_readable_settings_file(remote_env):  # noqa: F811
    _write_env_file(0o664)

    reply = with_storage_notices(find_job)(company="Acme", title="Engineer")

    assert (reply["error"]["code"], reply["error"]["retriable"]) == ("storage_config_unsafe", False)


# No local fallback


def _local_files() -> list[str]:
    data = paths.data_dir()
    return sorted(p.name for p in data.rglob("*")) if data.exists() else []


def test_an_unreachable_database_is_storage_unavailable_and_never_local(
    unreachable_remote_env,  # noqa: F811
):
    wrapped_find = with_storage_notices(find_job)
    wrapped_record = with_storage_notices(record_status)

    found = wrapped_find(company="Acme", title="Engineer")
    recorded = wrapped_record(status="Applied", company="Acme", title="Engineer")

    actual = [
        (reply["error"]["stage"], reply["error"]["code"], reply["error"]["retriable"])
        for reply in (found, recorded)
    ]
    assert actual == [("storage", "storage_unavailable", True)] * 2
    assert (_local_files(), paths.ledger_path().exists()) == ([], False)


def test_an_unreachable_database_never_reads_the_local_profile(unreachable_remote_env):  # noqa: F811
    local_profile = paths.data_dir() / "preferences.json"
    local_profile.parent.mkdir(parents=True, exist_ok=True)
    local_profile.write_text(json.dumps({"titles": ["From The Local File"]}))

    reply = with_storage_notices(get_search_preferences)()

    assert (reply["error"]["code"], reply["error"]["retriable"]) == ("storage_unavailable", True)


def test_an_unreachable_store_that_escapes_a_graph_is_storage_unavailable():
    try:
        raise StorageUnavailable("bucket unreachable")
    except StorageUnavailable:
        reply = unexpected_error("submit_tailor", "sess-1")

    assert (reply["error"]["code"], reply["error"]["retriable"], reply["session_id"]) == (
        "storage_unavailable",
        True,
        "sess-1",
    )


def test_a_failed_remote_call_never_leaks_the_password(unreachable_remote_env):  # noqa: F811
    reply = with_storage_notices(find_job)(company="Acme", title="Engineer")

    text = json.dumps(reply)
    assert [secret in text for secret in (REMOTE_PASSWORD, REMOTE_SECRET_KEY, REMOTE_KEY_ID)] == [
        False,
        False,
        False,
    ]


# Remote notices: the stamp check is cached for 60 s


@pytest.fixture
def stamp_reads(monkeypatch):
    """Count remote stamp reads; `reads["revision"]` is what the database answers."""
    reads = {"count": 0, "revision": migrate.head_revision(), "clock": 1000.0}

    def fake_read(_engine):
        reads["count"] += 1
        return reads["revision"]

    monkeypatch.setattr(migrate, "read_remote_revision", fake_read)
    monkeypatch.setattr(storage, "_now", lambda: reads["clock"])
    return reads


def test_the_remote_stamp_is_read_once_per_minute(remote_env, stamp_reads):  # noqa: F811
    first = storage.notices()
    stamp_reads["clock"] += 59.0
    second = storage.notices()
    stamp_reads["clock"] += 2.0
    third = storage.notices()

    assert ([first, second, third], stamp_reads["count"]) == ([[], [], []], 2)


def test_a_remote_schema_behind_this_callback_carries_a_notice(remote_env, stamp_reads):  # noqa: F811
    stamp_reads["revision"] = "0001"

    actual = storage.notices()

    assert actual == [
        Notice(
            code="storage_migration_required",
            message=(
                "The remote database schema is older than this callback "
                f"(at 0001, latest {migrate.head_revision()}), so calls that need newer tables "
                "may fail until it is upgraded. Tell the user to upgrade it."
            ),
            user_action="callback migrate --to remote --dry-run",
            severity="action_required",
        )
    ]


def test_an_empty_remote_says_it_has_no_tables_and_does_not_claim_reads_work(
    remote_env,  # noqa: F811
    stamp_reads,
):
    stamp_reads["revision"] = None

    actual = storage.notices()

    assert actual == [
        Notice(
            code="storage_migration_required",
            message=(
                "The remote database has no tables yet, so profile and ledger calls fail until "
                "it is set up. Tell the user to run `callback migrate --to remote`, which "
                "creates the schema and copies the local data."
            ),
            user_action="callback migrate --to remote --dry-run",
            severity="action_required",
        )
    ]


def test_a_remote_schema_newer_than_this_callback_is_refused_on_every_call(
    remote_env,  # noqa: F811
    stamp_reads,
):
    stamp_reads["revision"] = "9999"
    messages = []

    for _ in range(2):
        with pytest.raises(StorageSchemaNewer) as raised:
            storage.notices()
        messages.append(str(raised.value))

    expected = (
        "the remote database was migrated to schema 9999 by a newer callback "
        f"(this one knows up to {migrate.head_revision()}). Upgrade callback on this machine."
    )
    assert (messages, stamp_reads["count"]) == ([expected] * 2, 1)


def test_a_failed_stamp_read_is_not_cached(remote_env, monkeypatch):  # noqa: F811
    calls = []

    def flaky(_engine):
        calls.append(1)
        if len(calls) == 1:
            raise StorageUnavailable("db down")
        return migrate.head_revision()

    monkeypatch.setattr(migrate, "read_remote_revision", flaky)

    with pytest.raises(StorageUnavailable):
        storage.notices()
    recovered = storage.notices()

    assert (recovered, len(calls)) == ([], 2)


# Redaction


def test_the_remote_ledger_is_described_without_url_or_credentials(remote_env):  # noqa: F811
    reply_artifacts = _submit_tailor_artifacts({"pdf_path": "/x.pdf", "pdf_key": "applications/k"})

    assert reply_artifacts == {
        "pdf_path": "/x.pdf",
        "pdf_key": "applications/k",
        "ledger_path": "postgresql://db.example.com/callback",
    }


def test_the_local_ledger_path_is_unchanged():
    assert ledger_location() == str(paths.ledger_path())


# Trace labels


class _RecordingBlobs:
    def __init__(self, folder: Path):
        self.folder = folder
        self.written: list[str] = []
        self.committed: list[tuple[str, Path]] = []

    def write_target(self, key: str) -> Path:
        self.written.append(key)
        target = self.folder / "cache" / key
        target.parent.mkdir(parents=True, exist_ok=True)
        return target

    def commit(self, key: str, path: Path) -> bool:
        self.committed.append((key, path))
        return True


@pytest.fixture
def remote_render(tmp_path, monkeypatch, remote_env):  # noqa: F811
    """A render-ready state in remote mode with a recording blob store and a fake renderer."""
    blobs = _RecordingBlobs(tmp_path)
    monkeypatch.setattr(render_node, "get_storage", lambda: SimpleNamespace(blobs=blobs))
    monkeypatch.setattr(render_node, "_today", lambda: date(2026, 10, 12))
    monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "apps"))

    def fake_render_resume(_tailored: dict, output_path: str) -> dict:
        Path(output_path).write_bytes(b"%PDF fake")
        return {"success": True, "pdf_path": output_path, "page_count": 1, "warnings": []}

    monkeypatch.setattr(render_node, "render_resume", fake_render_resume)
    state = ApplyState(
        session_id="remote-render",
        keywords={"company": "Acme", "title": "Engineer"},
        tailored=TailoredResume(name="Jane Doe", summary="Engineer"),
    )
    return state, blobs


def test_storage_trace_labels_hold_a_fixed_word_never_a_url_or_key(remote_render, decisions):
    state, _ = remote_render

    render_node.render(state)

    assert decisions == {"storage_mode": "remote"}
    assert [secret in json.dumps(decisions) for secret in (REMOTE_PASSWORD, REMOTE_SECRET_KEY)] == [
        False,
        False,
    ]


# Sandbox output_dir PDFs are published, not copied


def test_a_sandbox_pdf_is_committed_from_where_it_was_written(remote_render, tmp_path):
    state, blobs = remote_render
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    key = "applications/2026-10-12/acme-engineer/Jane_Doe_Acme_Resume.pdf"

    result = render_node.render(state.model_copy(update={"output_dir": str(sandbox)}))

    actual = (result["pdf_path"], result["pdf_key"], blobs.written, blobs.committed)
    pdf = sandbox / "Jane_Doe_Acme_Resume.pdf"
    assert actual == (str(pdf), key, [], [(key, pdf)])


def test_the_default_folder_pdf_is_written_to_the_store_target_then_committed(
    remote_render,
    tmp_path,
):
    state, blobs = remote_render
    key = "applications/2026-10-12/acme-engineer/Jane_Doe_Acme_Resume.pdf"
    cached = tmp_path / "cache" / key

    result = render_node.render(state)

    assert (result["pdf_path"], blobs.written, blobs.committed) == (
        str(cached),
        [key],
        [(key, cached)],
    )


def test_local_mode_still_writes_a_sandbox_pdf_once(tmp_path, monkeypatch):
    monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "apps"))
    monkeypatch.setattr(render_node, "_today", lambda: date(2026, 10, 12))
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()

    def fake_render_resume(_tailored: dict, output_path: str) -> dict:
        Path(output_path).write_bytes(b"%PDF fake")
        return {"success": True, "pdf_path": output_path, "page_count": 1, "warnings": []}

    monkeypatch.setattr(render_node, "render_resume", fake_render_resume)
    state = ApplyState(
        session_id="local-sandbox",
        keywords={"company": "Acme", "title": "Engineer"},
        tailored=TailoredResume(name="Jane Doe", summary="Engineer"),
        output_dir=str(sandbox),
    )

    render_node.render(state)

    pdfs = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.pdf"))
    assert pdfs == ["sandbox/Jane_Doe_Acme_Resume.pdf"]


@pytest.mark.parametrize("url", ["not a url but has pw hunter2", "mysql://u:hunter2@h/db"])
def test_a_bad_database_url_is_reported_by_the_tools_without_echoing_it(monkeypatch, url):
    set_remote_env(monkeypatch, url)

    reply = with_storage_notices(find_job)(company="Acme", title="Engineer")

    error = reply["error"]
    actual = (error["code"], error["retriable"], "hunter2" in json.dumps(reply))
    assert actual == ("storage_not_configured", False, False)
    assert "callback config storage remote" in error["message"]


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://u:p@/app?host=db.example.com",
        "postgresql://u:p@localhost/app?host=db.example.com",
        "postgresql://u:p@localhost/app?hostaddr=10.0.0.5",
        "postgresql://u:p@/app",
        "postgresql://u:p@localhost.example.com/app",
    ],
)
def test_only_an_exact_loopback_host_skips_tls(monkeypatch, url):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine(url)

    assert captured["connect_args"]["sslmode"] == "require"


def test_ipv6_loopback_skips_tls(monkeypatch):
    captured = _captured_engine_args(monkeypatch)

    build_postgres_engine("postgresql://u:p@[::1]/app")

    assert "sslmode" not in captured["connect_args"]


@pytest.mark.parametrize(
    "endpoint", ["http://minio.example.com:9000", "not a url", "ftp://x", "http://[bad"]
)
def test_a_bad_s3_endpoint_is_reported_by_the_tools(remote_env, monkeypatch, endpoint):  # noqa: F811
    monkeypatch.setenv("CALLBACK_S3_ENDPOINT", endpoint)

    reply = with_storage_notices(find_job)(company="Acme", title="Engineer")

    error = reply["error"]
    named = "callback config storage remote" in error["message"]
    assert (error["code"], error["retriable"], named) == ("storage_not_configured", False, True)


@pytest.mark.parametrize(
    "endpoint", ["http://localhost:9000", "http://[::1]:9000", "https://r2.example.com"]
)
def test_good_s3_endpoints_build(remote_env, monkeypatch, endpoint):  # noqa: F811
    monkeypatch.setenv("CALLBACK_S3_ENDPOINT", endpoint)

    assert type(get_storage().blobs) is S3Blobs


@pytest.mark.parametrize(
    ("error", "code", "retriable"),
    [
        (StorageNotConfigured("x"), "storage_not_configured", False),
        (StorageConfigUnsafe("x"), "storage_config_unsafe", False),
        (StorageUnavailable("x"), "storage_unavailable", True),
        (StorageSchemaNewer("x"), "storage_schema_newer", False),
        (StorageMigratedRestart("x"), "storage_migrated_restart", False),
        (StorageError("x"), "storage_error", False),
    ],
)
def test_any_storage_error_while_building_storage_becomes_an_envelope(
    monkeypatch, error, code, retriable
):
    def broken():
        raise error

    monkeypatch.setattr("callback.tools.storage_notices.get_storage", broken)

    reply = with_storage_notices(lambda: {"status": "ok"})()

    assert (reply["error"]["code"], reply["error"]["retriable"]) == (code, retriable)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (StorageNotConfigured("x"), "storage_not_configured"),
        (StorageError("x"), "storage_error"),
    ],
)
def test_any_storage_error_while_checking_storage_becomes_an_envelope(monkeypatch, error, code):
    def broken_notices():
        raise error

    monkeypatch.setattr(
        "callback.tools.storage_notices.get_storage",
        lambda: SimpleNamespace(notices=broken_notices),
    )

    assert with_storage_notices(lambda: {"status": "ok"})()["error"]["code"] == code


def test_a_stamp_read_that_cannot_reach_the_database_does_not_block_a_tool(monkeypatch):
    def unreachable():
        raise StorageUnavailable("db down")

    monkeypatch.setattr(
        "callback.tools.storage_notices.get_storage",
        lambda: SimpleNamespace(notices=unreachable),
    )

    assert with_storage_notices(lambda: {"status": "ok"})() == {"status": "ok"}

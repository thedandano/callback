# ruff: noqa: F811  (fixtures imported from tests/fixtures_*.py are redefined as arguments)
"""M6b-2 integration: moving data between the local store and real Postgres plus MinIO.

Needs both servers (`docker compose -f docker/storage.yml up -d --wait`) and the env vars named
in `tests/fixtures_ledger_sql.py` and `tests/fixtures_blobs_s3.py`; they skip locally without
them and fail under CI. Every test gets its own empty database (the schema comes from Alembic,
not from the metadata) and its own bucket prefix, both removed afterwards.
"""

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import Engine, create_engine, inspect, text
from sqlalchemy.engine import make_url

from callback.config import paths, settings
from callback.models.ledger import RunRecord, StatusUpdate
from callback.repositories import migrate, move, move_data
from callback.repositories import storage as storage_factory
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.blob_s3 import S3Blobs
from callback.repositories.adapters.ledger_sql import SqlLedger
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.sql import SqliteProfile, SqlProfile
from callback.repositories.move_blobs import machine_suffix, suffixed
from callback.repositories.ports import StorageError
from callback.services.profile_rebuild import rebuild_derived
from tests.fixtures_blobs_s3 import BUCKET, minio_settings
from tests.fixtures_ledger_sql import POSTGRES_URL_ENV
from tests.fixtures_migrate import data_home, legacy_profile  # noqa: F401
from tests.fixtures_move import (
    PDF_KEYS,
    blank_remote_env,  # noqa: F401
    local_store,  # noqa: F401
    story_page,
    write_pdf,
)
from tests.fixtures_remote import clear_remote_caches, set_remote_env  # noqa: F401

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 5, 9, 0, 0, tzinfo=UTC)


@pytest.fixture
def remote(monkeypatch) -> Iterator[Engine]:
    """Remote settings for an empty database made for this test, and a unique bucket prefix."""
    base = os.environ.get(POSTGRES_URL_ENV)
    if not base:
        message = f"{POSTGRES_URL_ENV} is not set; point it at a Postgres 17 database"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    admin = create_engine(base, isolation_level="AUTOCOMMIT")
    name = f"move_{uuid.uuid4().hex[:12]}"
    with admin.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    url = make_url(base).set(database=name).render_as_string(hide_password=False)
    s3 = minio_settings()
    prefix = f"move-{uuid.uuid4().hex}"
    probe = S3Blobs(
        BUCKET,
        prefix=f"{prefix}/",
        endpoint_url=s3["endpoint_url"],
        access_key_id=s3["access_key_id"],
        secret_access_key=s3["secret_access_key"],
    )
    try:
        probe.client.head_bucket(Bucket=BUCKET)
    except ClientError:
        probe.client.create_bucket(Bucket=BUCKET)
    set_remote_env(
        monkeypatch,
        url,
        CALLBACK_STORAGE="local",
        CALLBACK_BLOB_BUCKET=BUCKET,
        CALLBACK_BLOB_PREFIX=prefix,
        CALLBACK_S3_ENDPOINT=s3["endpoint_url"],
        CALLBACK_S3_ACCESS_KEY_ID=s3["access_key_id"],
        CALLBACK_S3_SECRET_ACCESS_KEY=s3["secret_access_key"],
    )
    engine = create_engine(url)
    yield engine
    engine.dispose()
    pages = probe.client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
    for page in pages:
        for item in page.get("Contents", []):
            probe.client.delete_object(Bucket=BUCKET, Key=item["Key"])
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
    admin.dispose()


def _blobs() -> S3Blobs:
    found = storage_factory.remote_settings()
    return S3Blobs(
        found.bucket,
        access_key_id=found.access_key_id,
        secret_access_key=found.secret_access_key,
        prefix=found.prefix,
        endpoint_url=found.endpoint_url,
    )


def _remote_bytes() -> dict[str, bytes]:
    blobs = _blobs()
    out = {}
    for key in [*blobs.list("applications/"), *blobs.list("resumes/")]:
        with blobs.local_path(key) as path:
            out[key] = path.read_bytes()
    return out


def _to_remote():
    plan = move.make_plan(move.TO_REMOTE)
    return move.run(plan, now=NOW)


def _merge():
    plan = move.make_plan(move.MERGE_INTO_REMOTE)
    return plan, move.run(plan, now=NOW, rebuild=rebuild_derived)


def _env_mode() -> str | None:
    return settings.read_env_file().get("CALLBACK_STORAGE")


def test_alembic_builds_the_postgres_schema_and_events_get_their_own_ids(remote):
    revision = migrate.upgrade_engine(remote)

    ledger = SqlLedger(remote)
    ledger.record_status(
        StatusUpdate(
            status="Applied",
            recorded_at="2026-12-01T00:00:00+00:00",
            source="manual",
            company="Acme",
            title="SWE",
        )
    )
    actual = (
        revision,
        sorted(inspect(remote).get_table_names()),
        migrate.read_remote_revision(remote),
        len(move_data.read_rows(remote)["status_events"]),
    )
    assert actual == (
        "0002",
        [
            "alembic_version",
            "jobs",
            "profile_doc",
            "profile_page",
            "resume",
            "runs",
            "status_events",
            "storage_meta",
        ],
        "0002",
        1,
    )


def test_local_to_remote_copies_rows_and_every_pdf_and_switches(local_store, remote):
    source = move_data.read_rows(local_store.engine)

    report = _to_remote()

    target = move_data.read_rows(remote)
    expected_runs = [
        {**r, "pdf_key": PDF_KEYS.get(r["session_id"], r["pdf_key"])} for r in source["runs"]
    ]
    actual = (
        target["runs"],
        {t: rows for t, rows in target.items() if t != "runs"},
        _remote_bytes(),
        [m["session_id"] for m in report.missing_pdfs],
        _env_mode(),
        migrate.read_remote_revision(remote),
    )
    assert actual == (
        expected_runs,
        {t: rows for t, rows in source.items() if t != "runs"},
        {
            PDF_KEYS["s1"]: b"pdf one",
            PDF_KEYS["s2"]: b"pdf two",
            PDF_KEYS["s3"]: b"pdf three",
            PDF_KEYS["s4"]: b"pdf four",
            "resumes/jane.txt": b"Jane Doe\n",
        },
        ["s5"],
        "remote",
        "0002",
    )


def test_a_new_event_after_the_copy_gets_a_fresh_id_on_postgres(local_store, remote):
    _to_remote()

    stored = SqlLedger(remote).record_status(
        StatusUpdate(
            status="Interview",
            recorded_at="2026-12-09T00:00:00+00:00",
            source="manual",
            url="https://jobs.example.com/acme/1/s1",
        )
    )

    assert (stored, len(move_data.read_rows(remote)["status_events"])) == (True, 3)


def test_a_run_that_failed_after_the_uploads_can_be_run_again_on_postgres(
    local_store, remote, monkeypatch
):
    plan = move.make_plan(move.TO_REMOTE)
    real = move._write_rows  # pyright: ignore[reportPrivateUsage]

    def fail(*_args, **_kwargs):
        raise StorageError("the database went away")

    monkeypatch.setattr(move, "_write_rows", fail)
    with pytest.raises(StorageError):
        move.run(plan, now=NOW)
    after_failure = (len(_remote_bytes()), move_data.has_data(move_data.read_rows(remote)))
    monkeypatch.setattr(move, "_write_rows", real)

    again = move.make_plan(move.TO_REMOTE)
    move.run(again, now=NOW)

    actual = (after_failure, again.to_dict()["files"], len(move_data.read_rows(remote)["runs"]))
    assert actual == (
        (5, False),
        {"to_upload": 0, "already_there": 5, "renamed": []},
        5,
    )


def test_remote_to_local_restores_rows_files_and_the_stamp(local_store, remote, monkeypatch):
    _to_remote()
    expected = move_data.read_rows(local_store.engine)
    for path in paths.apps_dir().rglob("*.pdf"):
        path.unlink()
    (paths.inputs_dir() / "jane.txt").unlink()
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")

    plan = move.make_plan(move.TO_LOCAL)
    move.run(plan, now=NOW)

    local = move_data.read_rows(move.local_endpoint().engine)
    restored = {
        r["session_id"]: (r["pdf_key"], bool(r["pdf_path"]) and os.path.isfile(r["pdf_path"]))
        for r in local["runs"]
    }
    actual = (
        {t: rows for t, rows in local.items() if t not in ("runs",)},
        restored,
        (paths.inputs_dir() / "jane.txt").read_bytes(),
        migrate.profile_migrated_at() is not None,
        _env_mode(),
    )
    assert actual == (
        {t: rows for t, rows in expected.items() if t != "runs"},
        {
            "s1": (PDF_KEYS["s1"], True),
            "s2": (PDF_KEYS["s2"], True),
            "s3": (PDF_KEYS["s3"], True),
            "s4": (PDF_KEYS["s4"], True),
            "s5": (None, False),
        },
        b"Jane Doe\n",
        True,
        "local",
    )


def test_merge_renumbers_suffixes_and_rebuilds_against_postgres(local_store, remote, tmp_path):
    _to_remote()
    profile = SqlProfile(remote, _blobs())
    profile.write_page("jane", "experience/story-001.md", story_page("Go", "remote one"))
    SqliteProfile(LocalBlobs()).write_page(
        "jane", "experience/story-001.md", story_page("Rust", "local one")
    )
    key6 = "applications/2026-12-10/acme-swe/Resume6.pdf"
    local_pdf = write_pdf(paths.apps_dir() / "2026-12-10/acme-swe/Resume6.pdf", b"six local")
    SqliteLedger().record_run(
        RunRecord(
            session_id="s6",
            timestamp="2026-12-10T10:00:00+00:00",
            jd_url="https://jobs.example.com/acme/1/s6",
            keywords={"company": "Acme", "title": "Engineer s6"},
            pdf_path=local_pdf,
            pdf_key=key6,
        )
    )
    other = write_pdf(tmp_path / "other.pdf", b"six remote")
    _blobs().put_file(key6, Path(other))
    SqliteLedger().record_status(
        StatusUpdate(
            status="Interview",
            recorded_at="2026-12-09T00:00:00+00:00",
            source="manual",
            url="https://jobs.example.com/acme/1/s1",
        )
    )

    _, report = _merge()

    renamed = suffixed(key6, machine_suffix())
    compiled = profile.load_compiled_profile()
    actual = (
        report.renumbered_stories,
        report.files["renamed"],
        profile.read_pages("jane", ["experience/story-001.md", "experience/story-003.md"]),
        compiled.skills_index,
        len(move_data.read_rows(remote)["status_events"]),
        _env_mode(),
        (_remote_bytes()[renamed], _remote_bytes()[key6]),
    )
    assert actual == (
        [{"label": "jane", "from": "experience/story-001.md", "to": "experience/story-003.md"}],
        [{"from": key6, "to": renamed}],
        {
            "experience/story-001.md": story_page("Go", "remote one"),
            "experience/story-003.md": story_page("Rust", "local one"),
        },
        ["Go", "Rust", "Sql"],
        3,
        "remote",
        (b"six local", b"six remote"),
    )


def test_remote_mode_with_an_old_schema_is_upgraded_by_the_notice_command(
    local_store, remote, monkeypatch
):
    _to_remote()
    with remote.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")

    plan = move.make_plan(move.TO_REMOTE)
    move.run(plan, now=NOW)

    assert (plan.actions, migrate.read_remote_revision(remote)) == (
        ("create or complete the schema up to revision 0002",),
        "0002",
    )

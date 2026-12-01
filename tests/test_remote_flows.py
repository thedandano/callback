"""M6b-1 integration: real tool flows in remote mode against Postgres and MinIO.

Needs both servers (`docker compose -f docker/storage.yml up -d --wait`) and the env vars named
in `tests/fixtures_ledger_sql.py` and `tests/fixtures_blobs_s3.py`; they skip locally without
them and fail under CI. Every test runs with `CALLBACK_STORAGE=remote`, so a local fallback
would show up as a file under the (throwaway) data folder.
"""

import json
import os
import uuid
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import Engine, text
from typer.testing import CliRunner

from callback.cli import app
from callback.config import paths
from callback.models.section_map import ContactInfo, ExperienceEntry, SectionMap, SkillsSection
from callback.repositories import migrate
from callback.repositories.adapters.blob_s3 import S3Blobs
from callback.repositories.ports import StorageUnavailable
from callback.repositories.storage import Storage, get_storage
from callback.services import extractor
from callback.tools.compile_profile import compile_profile
from callback.tools.create_story import create_story
from callback.tools.export_ledger import export_ledger
from callback.tools.find_job import find_job
from callback.tools.load_jd import load_jd
from callback.tools.onboard_user import onboard_user
from callback.tools.record_status import record_status
from callback.tools.storage_notices import with_storage_notices
from callback.tools.submit_keywords import submit_keywords
from callback.tools.submit_tailor import submit_tailor
from tests.fixtures_blobs_s3 import BUCKET, minio_settings
from tests.fixtures_ledger_sql import POSTGRES_URL_ENV, postgres_engine  # noqa: F401
from tests.fixtures_remote import (  # noqa: F401  (pytest fixtures)
    REMOTE_KEY_ID,
    REMOTE_SECRET_KEY,
    clear_remote_caches,
    set_remote_env,
)

pytestmark = pytest.mark.integration

JD_JSON = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
EDITS = [{"section": "summary", "op": "replace", "value": "Python engineer."}]
KEY = "applications/2026-11-30/co-swe/Jane_Dev_Co_Resume.pdf"


@pytest.fixture
def remote_stack(postgres_engine: Engine, monkeypatch) -> Iterator[Storage]:  # noqa: F811
    """Remote mode on an emptied database and a unique bucket prefix; torn down afterwards."""
    settings = minio_settings()
    prefix = f"flows-{uuid.uuid4().hex}"
    probe = S3Blobs(
        BUCKET,
        prefix=f"{prefix}/",
        endpoint_url=settings["endpoint_url"],
        access_key_id=settings["access_key_id"],
        secret_access_key=settings["secret_access_key"],
    )
    try:
        probe.client.head_bucket(Bucket=BUCKET)
    except ClientError:
        probe.client.create_bucket(Bucket=BUCKET)
    with postgres_engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE status_events, runs, jobs, "
                "profile_page, profile_doc, resume, storage_meta"
            )
        )
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
        conn.execute(
            text("INSERT INTO alembic_version VALUES (:head)"), {"head": migrate.head_revision()}
        )
    set_remote_env(
        monkeypatch,
        os.environ[POSTGRES_URL_ENV],
        CALLBACK_BLOB_BUCKET=BUCKET,
        CALLBACK_BLOB_PREFIX=prefix,
        CALLBACK_S3_ENDPOINT=settings["endpoint_url"],
        CALLBACK_S3_ACCESS_KEY_ID=settings["access_key_id"],
        CALLBACK_S3_SECRET_ACCESS_KEY=settings["secret_access_key"],
    )
    yield get_storage()
    pages = probe.client.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix)
    for page in pages:
        for item in page.get("Contents", []):
            probe.client.delete_object(Bucket=BUCKET, Key=item["Key"])
    with postgres_engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))


@pytest.fixture
def fake_renderer(monkeypatch):
    """Render a fake PDF whose extracted text is the tailored text."""
    texts: dict[str, str] = {}

    def fake_render_resume(tailored: dict, output_path: str) -> dict:
        texts[output_path] = str(tailored.get("summary") or "")
        Path(output_path).write_bytes(b"%PDF remote flow")
        return {"success": True, "pdf_path": output_path, "page_count": 1, "warnings": []}

    monkeypatch.setattr("callback.graphs.apply.nodes.render.render_resume", fake_render_resume)
    real_extract = extractor.extract
    monkeypatch.setattr(
        "callback.services.extractor.extract",
        lambda path: texts[str(path)] if str(path) in texts else real_extract(path),
    )
    monkeypatch.setattr(
        "callback.graphs.apply.nodes.render._today",
        lambda: date(2026, 11, 30),
    )


def _local_files() -> list[str]:
    data = paths.data_dir()
    return sorted(str(p.relative_to(data)) for p in data.rglob("*")) if data.exists() else []


def _count(engine: Engine, table: str) -> int:
    with engine.connect() as conn:
        return conn.execute(text(f"SELECT count(*) FROM {table}")).scalar_one()  # noqa: S608


def _register_resume(remote_stack: Storage, tmp_path: Path) -> None:
    resume = tmp_path / "jane.txt"
    resume.write_text("Jane Dev\njane@example.com\n\nSkills\nPython\n")
    remote_stack.profile.replace_resume("primary", str(resume))
    sections = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Experienced software engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(
                company="Acme", role="SWE", bullets=["Led backend services handling 500K RPS"]
            )
        ],
    )
    remote_stack.profile.write_page("primary", "sections.json", sections.model_dump_json())


def _tailor(session_id: str, **kwargs) -> dict:
    submit_keywords(session_id, JD_JSON)
    return submit_tailor(session_id, EDITS, **kwargs)


# Ledger


def test_ledger_tools_read_and_write_the_remote_database(remote_stack, postgres_engine, tmp_path):  # noqa: F811
    recorded = with_storage_notices(record_status)(
        status="Applied", company="ExampleCo", title="SWE", date="2026-11-21"
    )
    found = with_storage_notices(find_job)(company="ExampleCo", title="SWE")
    exported = export_ledger(output_path=str(tmp_path / "ledger.csv"))

    actual = (
        recorded["status"],
        found["data"]["status"],
        found["data"]["ever_applied"],
        exported["status"],
        _count(postgres_engine, "jobs"),
        _count(postgres_engine, "status_events"),
        _local_files(),
    )
    assert actual == ("ok", "Applied", True, "ok", 1, 1, [])


def test_the_remote_stamp_at_head_carries_no_notice(remote_stack):
    reply = with_storage_notices(find_job)(company="Nobody", title="Nothing")

    assert reply.get("notices") is None


def test_a_remote_database_without_a_stamp_carries_the_migration_notice(
    remote_stack,
    postgres_engine,  # noqa: F811
):
    with postgres_engine.begin() as conn:
        conn.execute(text("DELETE FROM alembic_version"))

    reply = with_storage_notices(find_job)(company="Nobody", title="Nothing")

    assert [n["code"] for n in reply["notices"]] == ["storage_migration_required"]


# Profile


def test_onboarding_and_compiling_use_the_database_and_the_bucket(
    remote_stack,
    postgres_engine,  # noqa: F811
    tmp_path,
):
    resume = tmp_path / "jane.txt"
    resume.write_text("Jane Doe\njane@example.com\n\nSkills\nPython\n")

    onboarded = onboard_user(resume_path=str(resume))
    compiled = compile_profile(session_id=onboarded["session_id"])
    story = create_story(
        primary_skill="Python",
        skills=["Python"],
        story_type="STAR",
        job_title="Backend Engineer",
        situation="Legacy system.",
        behavior="Rewrote it.",
        impact="40% faster.",
    )

    with remote_stack.blobs.local_path("resumes/primary.txt") as in_bucket:
        uploaded = in_bucket.read_bytes()
    actual = (
        onboarded["status"],
        compiled["status"],
        story["status"],
        uploaded == resume.read_bytes(),
        remote_stack.profile.list_resumes(),
        [s.id for s in remote_stack.profile.list_stories("primary")[0]],
        _count(postgres_engine, "profile_doc"),
        _local_files(),
    )
    assert actual == ("ok", "ok", "ok", True, ["primary"], ["story-001"], 1, [])


# Tailor, sandbox output and pdf pull


def test_a_tailor_run_uploads_the_pdf_and_records_its_key(
    remote_stack,
    postgres_engine,  # noqa: F811
    fake_renderer,
    tmp_path,
    decisions,
):
    _register_resume(remote_stack, tmp_path)
    session_id = load_jd(jd_raw_text="Python engineer needed")["session_id"]

    reply = _tailor(session_id)

    with postgres_engine.connect() as conn:
        recorded = conn.execute(text("SELECT pdf_key FROM runs")).scalars().all()
    actual = (
        reply["status"],
        reply["data"]["pdf_key"],
        reply["data"]["ledger_path"],
        remote_stack.blobs.exists(KEY),
        recorded,
        decisions["storage_mode"],
        [REMOTE_KEY_ID in json.dumps(decisions), REMOTE_SECRET_KEY in json.dumps(decisions)],
    )
    assert actual == (
        "ok",
        KEY,
        _redacted_test_db_url(),
        True,
        [KEY],
        "remote",
        [False, False],
    )


def _redacted_test_db_url() -> str:
    parts = urlsplit(os.environ[POSTGRES_URL_ENV])
    return f"postgresql://{parts.hostname}{parts.path}"


def test_a_sandbox_pdf_is_uploaded_and_stays_where_it_was_written(
    remote_stack,
    postgres_engine,  # noqa: F811
    fake_renderer,
    tmp_path,
):
    _register_resume(remote_stack, tmp_path)
    sandbox = tmp_path / "sandbox"
    session_id = load_jd(jd_raw_text="Python engineer needed")["session_id"]

    reply = _tailor(session_id, output_dir=str(sandbox))

    actual = (
        reply["data"]["pdf_path"],
        reply["data"]["pdf_key"],
        remote_stack.blobs.exists(KEY),
        sorted(p.name for p in sandbox.iterdir()),
    )
    assert actual == (
        str(sandbox / "Jane_Dev_Co_Resume.pdf"),
        KEY,
        True,
        ["Jane_Dev_Co_Resume.pdf"],
    )


def test_pdf_pull_fetches_a_past_pdf_from_the_bucket(remote_stack, fake_renderer, tmp_path):
    _register_resume(remote_stack, tmp_path)
    session_id = load_jd(jd_raw_text="Python engineer needed")["session_id"]
    reply = _tailor(session_id)
    Path(reply["data"]["pdf_path"]).unlink()  # another machine has no local copy
    target = tmp_path / "pulled"

    result = CliRunner().invoke(app, ["pdf", "pull", session_id, "--to", str(target)])

    pulled = target / "Jane_Dev_Co_Resume.pdf"
    assert (result.exit_code, pulled.read_bytes()) == (0, b"%PDF remote flow")


def test_a_failed_upload_goes_back_to_tailor_and_records_nothing(
    remote_stack,
    postgres_engine,  # noqa: F811
    fake_renderer,
    tmp_path,
    monkeypatch,
):
    _register_resume(remote_stack, tmp_path)
    session_id = load_jd(jd_raw_text="Python engineer needed")["session_id"]

    def unreachable(_key, _path):
        raise StorageUnavailable("bucket unreachable")

    monkeypatch.setattr(remote_stack.blobs, "commit", unreachable)

    reply = _tailor(session_id)

    actual = (
        reply["error"]["code"],
        reply["error"]["retriable"],
        _count(postgres_engine, "runs"),
    )
    assert actual == ("pipeline_error", True, 0)

"""Fixtures for the move tests (`callback migrate --to ... / --merge-into`).

`FolderBlobs` and a second SQLite file stand in for the remote, so the unit tests need no server;
`tests/test_move_remote.py` runs the same flows against real Postgres and MinIO.
"""

import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from callback.config import paths
from callback.models.ledger import RunRecord, StatusUpdate
from callback.models.profile import CreatedStory
from callback.repositories import migrate, move
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.sql import SqliteProfile
from callback.repositories.ledger_schema import sqlite_engine
from callback.repositories.move import Endpoint, Endpoints
from callback.repositories.story_pages import story_to_page
from tests.fixtures_migrate import data_home, legacy_profile  # noqa: F401

REMOTE_VARS = (
    "CALLBACK_STORAGE",
    "CALLBACK_DATABASE_URL",
    "CALLBACK_BLOB_BUCKET",
    "CALLBACK_BLOB_PREFIX",
    "CALLBACK_S3_ENDPOINT",
    "CALLBACK_S3_ACCESS_KEY_ID",
    "CALLBACK_S3_SECRET_ACCESS_KEY",
)
URL = "https://jobs.example.com/acme/1"
PDF_KEYS = {
    "s1": "applications/2026-11-30/acme-swe/Resume1.pdf",
    "s2": "applications/2026-12-01/sandbox/Resume2.pdf",
    "s3": "applications/2026-10-01/old-job/Resume3.pdf",
    "s4": "applications/legacy/s4/Resume4.pdf",
}


class FolderBlobs:
    """A BlobStore over a plain folder (the keys are the relative paths)."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        return self.root / key

    @contextmanager
    def local_path(self, key: str) -> Iterator[Path]:
        yield self._path(key)

    def write_target(self, key: str) -> Path:
        self._path(key).parent.mkdir(parents=True, exist_ok=True)
        return self._path(key)

    def commit(self, key: str, path: Path) -> bool:
        self.put_file(key, path)
        return True

    def put_file(self, key: str, path: Path) -> None:
        shutil.copy2(path, self.write_target(key))

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()

    def list(self, prefix: str) -> Iterator[str]:
        for file in sorted(self.root.rglob("*")):
            key = file.relative_to(self.root).as_posix()
            if file.is_file() and key.startswith(prefix):
                yield key

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


def fake_remote(tmp_path: Path, name: str = "remote") -> Endpoint:
    return Endpoint(
        "remote",
        sqlite_engine(tmp_path / f"{name}.db"),
        FolderBlobs(tmp_path / f"{name}-blobs"),
        f"sqlite://{name}",
    )


def to_remote_endpoints(remote: Endpoint) -> Endpoints:
    return Endpoints(move.local_endpoint(), remote)


def to_local_endpoints(remote: Endpoint) -> Endpoints:
    return Endpoints(remote, move.local_endpoint())


def write_pdf(path: Path, content: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return str(path)


def story_page(skill: str, impact: str) -> str:
    story = CreatedStory(
        id="story-000",
        primary_skill=skill,
        skills=[skill],
        story_type="STAR",
        job_title="Engineer",
        situation="s",
        behavior="b",
        impact=impact,
    )
    return story_to_page(story, "2026-12-01T00:00:00+00:00")


def _run(session_id: str, path: str | None, key: str | None, at: str) -> RunRecord:
    return RunRecord(
        session_id=session_id,
        timestamp=at,
        jd_url=f"{URL}/{session_id}",
        keywords={"company": "Acme", "title": f"Engineer {session_id}"},
        pdf_path=path,
        pdf_key=key,
    )


@pytest.fixture
def blank_remote_env(monkeypatch):
    """Empty every remote setting (an empty value counts as missing) and restore afterwards."""
    for name in REMOTE_VARS:
        monkeypatch.setenv(name, "")


@pytest.fixture
def local_store(data_home, legacy_profile, tmp_path, blank_remote_env):  # noqa: F811
    """A migrated local store: profile in the database, five runs, two events."""
    migrate.run_migration(migrate.make_plan())
    ledger = SqliteLedger()
    apps = paths.apps_dir()
    sandbox = tmp_path / "sandbox"
    runs = [
        _run(
            "s1",
            write_pdf(apps / "2026-11-30/acme-swe/Resume1.pdf", b"pdf one"),
            PDF_KEYS["s1"],
            "2026-11-30T10:00:00+00:00",
        ),
        _run(
            "s2",
            write_pdf(sandbox / "Resume2.pdf", b"pdf two"),
            PDF_KEYS["s2"],
            "2026-12-01T10:00:00+00:00",
        ),
        _run(
            "s3",
            write_pdf(apps / "2026-10-01/old-job/Resume3.pdf", b"pdf three"),
            None,
            "2026-10-01T10:00:00+00:00",
        ),
        _run(
            "s4", write_pdf(sandbox / "Resume4.pdf", b"pdf four"), None, "2026-09-01T10:00:00+00:00"
        ),
        _run("s5", str(apps / "gone/Resume5.pdf"), None, "2026-08-01T10:00:00+00:00"),
    ]
    for run in runs:
        ledger.record_run(run)
    ledger.record_status(
        StatusUpdate(
            status="Applied",
            recorded_at="2026-11-30T11:00:00+00:00",
            source="manual",
            url=f"{URL}/s1",
        )
    )
    ledger.record_status(
        StatusUpdate(
            status="Rejected",
            recorded_at="2026-12-02T11:00:00+00:00",
            source="email",
            url=f"{URL}/s1",
            note="no fit",
        )
    )
    SqliteProfile(LocalBlobs()).write_page(
        "jane", "experience/story-002.md", story_page("Sql", "two")
    )
    return move.local_endpoint()

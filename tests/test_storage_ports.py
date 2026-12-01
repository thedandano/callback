# ruff: noqa: F811  (fixtures imported from tests/fixtures_ledger_sql.py are redefined as arguments)
"""Contract suites for the storage ports.

Each suite runs against every adapter listed in its fixture's `params`; a later milestone adds its
adapter there and inherits the same expectations.
"""

import sqlite3

import pytest

from callback.config import paths
from callback.models.ledger import StatusUpdate
from callback.models.preferences import SearchPreferences, WorkType
from callback.models.profile import CompiledProfile, CreatedStory, OrphanedSkill
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.legacy_files import LegacyFileProfile
from callback.repositories.compiled_profile import ProfileMissingError
from callback.repositories.ports import BlobKeyError, StorageError
from callback.repositories.resumes import ResumeNotFoundError
from callback.repositories.storage import Storage, get_storage
from callback.repositories.wiki import WikiPageIdError
from tests.fixtures_blobs_s3 import BLOB_BACKENDS, s3_blobs  # noqa: F401
from tests.fixtures_ledger_sql import any_ledger, postgres_engine, postgres_ledger  # noqa: F401
from tests.fixtures_migrate import MIGRATION_NOTICE
from tests.fixtures_profile_sql import (  # noqa: F401
    any_profile,
    migrated_db,
    pdf_ledger,
    postgres_pdf_ledger,
    postgres_profile,
    sqlite_pdf_ledger,
    sqlite_profile,
)


@pytest.fixture(autouse=True)
def local_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(paths, "wiki_dir", lambda: tmp_path / "data" / "profile-wiki")
    monkeypatch.setattr(paths, "inputs_dir", lambda: tmp_path / "data" / "inputs")
    monkeypatch.setattr(paths, "apps_dir", lambda: tmp_path / "data" / "applications")


@pytest.fixture
def profile(any_profile):
    return any_profile


@pytest.fixture
def ledger(any_ledger):
    return any_ledger


@pytest.fixture
def sqlite_ledger():
    return SqliteLedger()


@pytest.fixture(params=BLOB_BACKENDS)
def blobs(request):
    if request.param == "s3":
        return request.getfixturevalue("s3_blobs")
    return LocalBlobs()


def _story(skill: str = "Python") -> CreatedStory:
    return CreatedStory(
        id="",
        primary_skill=skill,
        skills=[skill],
        story_type="STAR",
        job_title="Engineer",
        situation="Pages kept failing.",
        behavior="Rebuilt the retry path.",
        impact="Cut failures by half.",
    )


def _prefs(location: str) -> SearchPreferences:
    return SearchPreferences(
        home_location=location,
        work_types=[WorkType.remote],
        target_titles=["Software Engineer"],
        updated_at="2026-06-22T00:00:00+00:00",
    )


# Profile


def test_profile_pages_round_trip_and_missing_page_is_empty(profile):
    profile.write_page("primary", "sections.json", "{}")
    profile.write_index("primary", "# index")
    profile.write_experience_page("primary", "acme", "# acme")

    actual = profile.read_pages(
        "primary", ["sections.json", "index.md", "experience/acme.md", "x.md"]
    )

    expected = {
        "sections.json": "{}",
        "index.md": "# index",
        "experience/acme.md": "# acme",
        "x.md": "",
    }
    assert actual == expected


def test_profile_pages_keep_crlf_and_bom_exactly(profile):
    crlf = "# title\r\n\r\nbody\r\n"
    bom = "\ufeff---\ntype: note\n---\nbody"

    profile.write_page("primary", "a.md", crlf)
    profile.write_page("primary", "b.md", bom)

    assert profile.read_pages("primary", ["a.md", "b.md"]) == {"a.md": crlf, "b.md": bom}


def test_profile_rejects_page_ids_that_escape_the_wiki(profile):
    actual = (
        profile.is_valid_page_id("primary", "experience/a.md"),
        profile.is_valid_page_id("primary", "../outside.md"),
    )

    expected = (True, False)
    assert actual == expected
    with pytest.raises(WikiPageIdError):
        profile.read_pages("primary", ["../outside.md"])


def test_profile_saves_stories_with_next_free_id_and_dedupes(profile):
    first = profile.save_story("primary", _story("Python"))
    again = profile.save_story("primary", _story("Python"))
    second = profile.save_story("primary", _story("Java"))

    stories, warnings = profile.list_stories("primary")

    actual = ([first.id, again.id, second.id], [s.id for s in stories], warnings)
    expected = (["story-001", "story-001", "story-002"], ["story-001", "story-002"], [])
    assert actual == expected


def test_profile_documents_round_trip(profile):
    compiled = CompiledProfile(
        schema_version="1",
        skills_index=["Python"],
        stories=[],
        orphaned_skills=[OrphanedSkill(skill="Go")],
        compiled_at="2026-11-30T00:00:00+00:00",
    )
    with pytest.raises(ProfileMissingError):
        profile.load_compiled_profile()
    before = (profile.load_onboard_text(), profile.load_preferences())

    profile.save_onboard_text("hello")
    profile.save_compiled_profile(compiled)
    profile.save_preferences(_prefs("Anytown, USA"))
    profile.save_preferences(_prefs("Remote, US"))

    actual = (
        before,
        profile.load_onboard_text(),
        profile.load_compiled_profile(),
        profile.load_preferences(),
    )
    expected = (("", None), "hello", compiled, _prefs("Remote, US"))
    assert actual == expected


def test_profile_resume_registry_replaces_all_labels(profile, tmp_path):
    source = tmp_path / "cv.txt"
    source.write_text("resume text")
    before = profile.list_resumes()

    profile.replace_resume("primary", str(source))
    stored = profile.replace_resume("other", str(source))

    actual = (before, profile.list_resumes(), profile.get_resume("other"))
    expected = ([], ["other"], stored)
    assert actual == expected
    with pytest.raises(ResumeNotFoundError):
        profile.get_resume("primary")


# Ledger


def _applied(url: str) -> StatusUpdate:
    return StatusUpdate(
        status="Applied",
        recorded_at="2026-11-30",
        source="mcp",
        url=url,
        company="Acme",
        title="Engineer",
    )


def test_ledger_records_a_status_once_and_finds_the_job(ledger):
    url = "https://jobs.example.com/acme/1"

    first = ledger.record_status(_applied(url))
    repeat = ledger.record_status(_applied(url))
    found = ledger.find_job(url=url, company=None, title=None)

    actual = (first, repeat, found["found"], found["status"], found["ever_applied"])
    expected = (True, False, True, "Applied", True)
    assert actual == expected


def test_ledger_job_exists_and_export_modes(ledger):
    ledger.record_status(_applied("https://jobs.example.com/acme/1"))
    key = ledger.find_job(url="https://jobs.example.com/acme/1", company=None, title=None)[
        "job_key"
    ]

    actual = (
        ledger.job_exists(key),
        ledger.job_exists("missing"),
        [row["Status"] for row in ledger.export_jobs(status_prefix=None, since=None)],
        [row["Status"] for row in ledger.export_events(status_prefix=None, since=None)],
        [row["Status"] for row in ledger.export_contacts(status_prefix=None, since=None)],
    )
    expected = (True, False, ["Applied"], ["Applied"], ["Applied"])
    assert actual == expected


def test_ledger_connection_translates_driver_errors(sqlite_ledger, monkeypatch):
    def locked():
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("callback.repositories.ledger.connect", locked)

    with pytest.raises(StorageError, match="database is locked"):
        sqlite_ledger.job_exists("any")


# Blobs


def test_blobs_write_commit_list_and_delete(blobs, tmp_path):
    key = "applications/2026-11-30/acme/resume.pdf"
    target = blobs.write_target(key)
    target.write_bytes(b"%PDF")
    blobs.commit(key, target)
    elsewhere = tmp_path / "copy.pdf"
    elsewhere.write_bytes(b"other")
    blobs.put_file("resumes/primary.pdf", elsewhere)

    with blobs.local_path(key) as path:
        content = path.read_bytes()
    before_delete = (blobs.exists(key), list(blobs.list("applications/")))
    blobs.delete(key)

    actual = (content, before_delete, blobs.exists(key), list(blobs.list("resumes/")))
    expected = (b"%PDF", (True, [key]), False, ["resumes/primary.pdf"])
    assert actual == expected


def test_blobs_commit_publishes_a_file_made_inside_the_store(blobs):
    source = blobs.write_target("applications/d/s/made.pdf")
    source.write_bytes(b"made")

    blobs.commit("applications/d/s/out.pdf", source)

    with blobs.local_path("applications/d/s/out.pdf") as path:
        assert path.read_bytes() == b"made"


def test_local_commit_leaves_a_file_outside_its_folder_alone(tmp_path, caplog):
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    source = sandbox / "out.pdf"
    source.write_bytes(b"made")
    local = LocalBlobs()

    with caplog.at_level("DEBUG", logger="callback.repositories.adapters.blob_local"):
        local.commit("applications/d/s/out.pdf", source)

    actual = (local.exists("applications/d/s/out.pdf"), source.read_bytes(), caplog.messages)
    expected = (
        False,
        b"made",
        [f"not copying {source}: outside the applications folder, so it stays where it is"],
    )
    assert actual == expected


@pytest.mark.parametrize(
    "key",
    ["/etc/passwd", "../x.pdf", "resumes/../../x.pdf", "elsewhere/x.pdf", "resumes", "C:\\x.pdf"],
)
def test_blobs_reject_bad_keys(blobs, key):
    with pytest.raises(BlobKeyError):
        blobs.write_target(key)


# Composition root


def test_get_storage_is_cached_and_wires_the_local_adapters():
    storage = get_storage()

    actual = (
        get_storage() is storage,
        isinstance(storage, Storage),
        type(storage.profile),
        type(storage.ledger),
        type(storage.blobs),
        [notice.model_dump() for notice in storage.notices()],
    )
    expected = (
        True,
        True,
        LegacyFileProfile,
        SqliteLedger,
        LocalBlobs,
        [MIGRATION_NOTICE],
    )
    assert actual == expected

"""`callback migrate` moves the profile into the database: copy, verify, retire, restart.

Layouts covered: before the story migration, the current layout, an empty install, profile files
with no ledger (the owner's machine), pages with no frontmatter or a broken fence, and CRLF/BOM
pages.
"""

import hashlib
import json
import tarfile
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import select

from callback.config import paths
from callback.models.preferences import SearchPreferences, WorkType
from callback.models.profile import CompiledProfile
from callback.repositories import migrate, profile_copy
from callback.repositories.adapters.legacy_files import LegacyFileProfile
from callback.repositories.adapters.sql import SqliteProfile
from callback.repositories.ledger_schema import profile_doc, profile_page, sqlite_engine
from callback.repositories.ports import StorageMigratedRestart
from callback.repositories.storage import get_storage
from callback.tools.find_job import find_job
from callback.tools.storage_notices import with_storage_notices
from tests.fixtures_migrate import MIGRATION_NOTICE, read_revision, snapshot

pytest_plugins = ["tests.fixtures_migrate"]

STORY_PAGE = (
    "---\ntype: story\ntitle: Go\njob_title: Dev\ntags: [Go]\nstory_type: STAR\n"
    "timestamp: '2026-01-01T00:00:00+00:00'\n---\n"
    "# Go\n\n**Situation:** s\n\n**Behavior:** b\n\n**Impact:** i\n"
)
COMPILED = CompiledProfile(
    schema_version="1",
    skills_index=["Go"],
    stories=[],
    orphaned_skills=[],
    compiled_at="2026-11-30T00:00:00+00:00",
)
PREFS = SearchPreferences(
    home_location="Anytown, USA",
    work_types=[WorkType.remote],
    target_titles=["Software Engineer"],
    updated_at="2026-06-22T00:00:00+00:00",
)
LEGACY_STORY = {
    "id": "story-001",
    "primary_skill": "Python",
    "skills": ["Python"],
    "story_type": "STAR",
    "job_title": "Engineer",
    "situation": "Pages kept failing.",
    "behavior": "Rebuilt the retry path.",
    "impact": "Cut failures by half.",
}
LATER = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)


def _current_layout() -> dict[str, str]:
    return {
        "profile-wiki/primary/index.md": "# index\n",
        "profile-wiki/primary/sections.json": '{"skills": {}}',
        "profile-wiki/primary/experience/story-001.md": STORY_PAGE,
        "profile-wiki/primary/experience/acme.md": "---\ntype: company\n---\n# Acme\n",
        "compiled_profile.json": COMPILED.model_dump_json(),
        "accomplishments.json": '{"schema_version": "2", "onboard_text": "hello"}',
        "preferences.json": PREFS.model_dump_json(),
        "inputs/primary.txt": "Jane Doe\n",
    }


def _write(files: Mapping[str, str | bytes]) -> None:
    for name, content in files.items():
        target = paths.data_dir() / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8", newline="")


def _migrate(now: datetime = LATER) -> migrate.Report:
    return migrate.run_migration(migrate.make_plan(), now)


def _sql() -> SqliteProfile:
    get_storage.cache_clear()
    profile = get_storage().profile
    assert isinstance(profile, SqliteProfile)
    return profile


def _rows(table) -> list[tuple]:
    engine = sqlite_engine(paths.ledger_path())
    try:
        with engine.connect() as conn:
            return [tuple(row) for row in conn.execute(select(table))]
    finally:
        engine.dispose()


def _retired(root: Path) -> list[str]:
    return sorted(p.name for p in root.glob("*.migrated-*"))


def test_the_current_layout_reads_back_the_same_after_migrating(data_home):
    _write(_current_layout())
    old = LegacyFileProfile()
    page_ids = ["index.md", "sections.json", "experience/story-001.md", "experience/acme.md"]
    before = (
        old.read_pages("primary", page_ids),
        old.list_stories("primary"),
        old.load_onboard_text(),
        old.load_compiled_profile(),
        old.load_preferences(),
        old.list_resumes(),
        old.get_resume("primary"),
    )

    report = _migrate()

    new = _sql()
    after = (
        new.read_pages("primary", page_ids),
        new.list_stories("primary"),
        new.load_onboard_text(),
        new.load_compiled_profile(),
        new.load_preferences(),
        new.list_resumes(),
        new.get_resume("primary"),
    )
    assert after == before
    assert report.copied == {"profile_pages": 4, "profile_docs": 3, "resumes": 1}


def test_the_files_are_retired_and_the_resume_stays_where_it_is(data_home):
    _write(_current_layout())

    report = _migrate()

    actual = (
        sorted(report.retired),
        _retired(data_home),
        sorted(p.name for p in data_home.iterdir() if not p.name.startswith("backups")),
    )
    stamp = "20300102T030405Z"
    retired = [
        f"accomplishments.json.migrated-{stamp}",
        f"compiled_profile.json.migrated-{stamp}",
        f"preferences.json.migrated-{stamp}",
        f"profile-wiki.migrated-{stamp}",
    ]
    assert actual == (retired, retired, sorted(["inputs", *retired]))
    assert (data_home / "inputs" / "primary.txt").read_text() == "Jane Doe\n"


def test_stories_still_in_accomplishments_json_move_onto_pages_first(data_home):
    _write(
        {
            "inputs/primary.txt": "Jane Doe\n",
            "accomplishments.json": json.dumps(
                {"schema_version": "1", "onboard_text": "hi", "created_stories": [LEGACY_STORY]}
            ),
        }
    )

    report = _migrate()

    new = _sql()
    stories, warnings = new.list_stories("primary")
    assert (report.stories_moved, [s.model_dump() for s in stories], warnings) == (
        1,
        [LEGACY_STORY],
        [],
    )
    assert new.load_onboard_text() == "hi"


def test_the_backup_holds_the_original_json_before_stories_move(data_home):
    _write(
        {
            "inputs/primary.txt": "x",
            "accomplishments.json": json.dumps({"created_stories": [LEGACY_STORY]}),
        }
    )

    report = _migrate()

    with tarfile.open(report.backup_path, "r:gz") as tar:
        member = tar.extractfile("accomplishments.json")
        assert member is not None
        assert json.loads(member.read())["created_stories"] == [LEGACY_STORY]


def test_legacy_stories_that_cannot_move_stop_the_migration_with_their_ids(data_home):
    files = {"accomplishments.json": json.dumps({"created_stories": [LEGACY_STORY]})}
    _write(files)  # no resume is registered, so the stories have no label to land under
    before = snapshot(data_home)

    with pytest.raises(
        migrate.MigrationIncomplete, match=r"could not move onto pages \(story-001\)"
    ):
        _migrate()

    after = {k: v for k, v in snapshot(data_home).items() if not k.startswith("backups")}
    assert (after, _retired(data_home), read_revision(paths.ledger_path())) == (
        {k: v for k, v in before.items() if not k.startswith("backups")},
        [],
        None,
    )


def test_an_empty_install_migrates_to_an_empty_database_profile(data_home):
    report = _migrate()

    new = _sql()
    actual = (
        report.copied,
        report.retired,
        report.backup_path,
        new.list_resumes(),
        new.load_onboard_text(),
        new.load_preferences(),
        migrate.detect().pending,
    )
    assert actual == (
        {"profile_pages": 0, "profile_docs": 0, "resumes": 0},
        (),
        None,
        [],
        "",
        None,
        False,
    )


def test_profile_files_without_a_ledger_migrate_and_are_backed_up(data_home):
    """The owner's machine: profile files exist, ledger.db does not."""
    _write(_current_layout())
    assert not paths.ledger_path().exists()

    report = _migrate()

    with tarfile.open(report.backup_path, "r:gz") as tar:
        names = sorted(tar.getnames())
    assert "ledger.db" not in names
    assert "profile-wiki/primary/index.md" in names
    assert (_sql().load_onboard_text(), read_revision(paths.ledger_path())) == ("hello", "0002")


def test_pages_with_no_frontmatter_or_a_broken_fence_arrive_byte_for_byte(data_home):
    pages = {
        "profile-wiki/primary/index.md": "# plain index, no frontmatter\n",
        "profile-wiki/primary/experience/story-001.md": "# pre-OKF story\n",
        "profile-wiki/primary/experience/story-002.md": "---\ntype: story\nno closing fence\n",
        "profile-wiki/primary/experience/story-003.md": STORY_PAGE,
    }
    _write({**pages, "inputs/primary.txt": "x"})

    _migrate()

    new = _sql()
    stories, warnings = new.list_stories("primary")
    stored = new.read_pages("primary", [name.split("primary/")[1] for name in pages])
    assert stored == {name.split("primary/")[1]: text for name, text in pages.items()}
    assert [s.id for s in stories] == ["story-003"]
    assert len(warnings) == 2


def test_crlf_and_bom_pages_keep_their_exact_text_and_hash(data_home):
    raw = {
        "profile-wiki/primary/experience/story-001.md": STORY_PAGE.replace("\n", "\r\n").encode(),
        "profile-wiki/primary/index.md": b"\xef\xbb\xbf# index\r\n",
    }
    _write(raw)

    _migrate()

    stored = {(label, page): content for label, page, content, _ in _rows(profile_page)}
    expected = {
        ("primary", "experience/story-001.md"): STORY_PAGE.replace("\n", "\r\n"),
        ("primary", "index.md"): "﻿# index\r\n",
    }
    assert stored == expected
    digests = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in stored.items()}
    assert digests == {
        ("primary", "experience/story-001.md"): hashlib.sha256(
            raw["profile-wiki/primary/experience/story-001.md"]
        ).hexdigest(),
        ("primary", "index.md"): hashlib.sha256(raw["profile-wiki/primary/index.md"]).hexdigest(),
    }
    assert _sql().list_stories("primary")[0][0].primary_skill == "Go"


def test_a_page_that_is_not_utf8_fails_naming_the_file_and_changes_nothing(data_home):
    _write(_current_layout())
    bad = data_home / "profile-wiki" / "primary" / "bad.md"
    bad.write_bytes(b"caf\xe9")

    with pytest.raises(migrate.MigrationIncomplete, match=r"bad\.md is not valid UTF-8"):
        _migrate()

    assert (_retired(data_home), bad.read_bytes(), migrate.detect().profile_migrated_at) == (
        [],
        b"caf\xe9",
        None,
    )
    bad.write_bytes(b"cafe")
    _migrate()
    assert _sql().read_pages("primary", ["bad.md"]) == {"bad.md": "cafe"}


def test_a_stray_file_outside_a_resume_folder_is_named_and_stops_the_migration(data_home):
    _write({"profile-wiki/loose.md": "x"})

    with pytest.raises(
        migrate.MigrationIncomplete, match=r"loose\.md sits outside a resume folder"
    ):
        _migrate()


def test_a_mismatch_rolls_the_data_back_sets_no_stamp_and_a_rerun_works(data_home, monkeypatch):
    _write(_current_layout())
    before = {k: v for k, v in snapshot(data_home).items() if not k.startswith("backups")}
    real = profile_copy.upsert_page

    def corrupting(conn, label, page_id, content, updated_at):
        real(conn, label, page_id, content + " tampered", updated_at)

    monkeypatch.setattr(profile_copy, "upsert_page", corrupting)
    with pytest.raises(migrate.MigrationIncomplete, match="did not verify, so nothing was kept"):
        _migrate()

    actual = (
        _rows(profile_page),
        _rows(profile_doc),
        migrate.detect().profile_migrated_at,
        _retired(data_home),
        {k: v for k, v in snapshot(data_home).items() if not k.startswith("backups")},
    )
    assert actual == ([], [], None, [], before)

    monkeypatch.setattr(profile_copy, "upsert_page", real)
    report = _migrate()
    assert report.copied == {"profile_pages": 4, "profile_docs": 3, "resumes": 1}


def test_a_page_written_between_the_copy_and_the_rename_aborts_and_keeps_the_files(
    data_home, monkeypatch
):
    _write(_current_layout())
    real = profile_copy.upsert_page
    late = data_home / "profile-wiki" / "primary" / "experience" / "late.md"

    def writing_late(conn, label, page_id, content, updated_at):
        real(conn, label, page_id, content, updated_at)
        late.write_text("written after the snapshot", encoding="utf-8")

    monkeypatch.setattr(profile_copy, "upsert_page", writing_late)
    with pytest.raises(migrate.MigrationIncomplete, match="files changed while the migration ran"):
        _migrate()

    actual = (
        _rows(profile_page),
        _rows(profile_doc),
        migrate.detect().profile_migrated_at,
        _retired(data_home),
        late.read_text(encoding="utf-8"),
    )
    assert actual == ([], [], None, [], "written after the snapshot")

    monkeypatch.setattr(profile_copy, "upsert_page", real)
    report = _migrate()
    assert report.copied == {"profile_pages": 5, "profile_docs": 3, "resumes": 1}


def test_a_page_missing_from_the_database_fails_the_count_check(data_home, monkeypatch):
    _write(_current_layout())
    monkeypatch.setattr(profile_copy, "upsert_page", lambda *args: None)

    with pytest.raises(
        migrate.MigrationIncomplete, match=r"'index\.md'\) is missing from the database"
    ):
        _migrate()

    assert migrate.detect().profile_migrated_at is None


def test_once_stamped_a_rerun_never_copies_again_and_only_retires_leftovers(data_home):
    _write(_current_layout())
    _migrate()
    _sql().save_onboard_text("edited in the database")
    _write({"preferences.json": '{"stale": true}'})  # a stale process recreated an old file

    plan = migrate.make_plan()
    report = migrate.run_migration(plan, datetime(2031, 1, 1, tzinfo=UTC))

    actual = (
        plan.actions,
        report.copied,
        report.retired,
        _sql().load_onboard_text(),
        migrate.detect().pending,
    )
    assert actual == (
        ("rename preferences.json to <name>.migrated-<time>",),
        None,
        ("preferences.json.migrated-20310101T000000Z",),
        "edited in the database",
        False,
    )


def test_the_database_profile_never_runs_the_lazy_story_migration(data_home):
    _migrate()
    _write({"accomplishments.json": json.dumps({"created_stories": [LEGACY_STORY]})})
    before = (paths.data_dir() / "accomplishments.json").read_text()

    moved = _sql().migrate_legacy_stories("primary")

    assert (moved, (paths.data_dir() / "accomplishments.json").read_text()) == (0, before)


def test_the_factory_picks_the_legacy_files_until_the_stamp_is_set(data_home):
    _write(_current_layout())

    before = get_storage()
    notices_before = [n.model_dump() for n in before.notices()]
    _migrate()
    get_storage.cache_clear()
    after = get_storage()

    assert (
        type(before.profile),
        notices_before,
        type(after.profile),
        after.notices(),
    ) == (LegacyFileProfile, [MIGRATION_NOTICE], SqliteProfile, [])


def test_a_stale_file_adapter_refuses_reads_and_writes_and_recreates_nothing(data_home):
    _write(_current_layout())
    stale = LegacyFileProfile()
    _migrate()

    for call in (
        lambda: stale.write_page("primary", "new.md", "x"),
        lambda: stale.read_pages("primary", ["index.md"]),
        lambda: stale.save_onboard_text("x"),
        lambda: stale.list_resumes(),
    ):
        with pytest.raises(StorageMigratedRestart, match="Restart callback"):
            call()

    assert not (data_home / "profile-wiki").exists()


def test_a_stale_server_gets_the_restart_error_before_any_tool_runs(data_home):
    _write(_current_layout())
    tool = with_storage_notices(find_job)
    tool(company="Acme", title="SWE")
    _migrate()

    reply = tool(company="Acme", title="SWE")

    assert reply == {
        "status": "error",
        "error": {
            "stage": "storage",
            "code": "storage_migrated_restart",
            "message": (
                "The profile was moved into the database by `callback migrate` while this "
                "process was running. Restart callback (restart the MCP host), then retry."
            ),
            "retriable": False,
            "host_action": "Tell the user to restart callback (restart the MCP host), then retry.",
        },
    }


def test_pending_covers_an_unstamped_profile_even_at_the_head_revision():
    head = migrate.head_revision()
    base = {
        "ledger_present": True,
        "tables_present": True,
        "schema_revision": head,
        "head_revision": head,
        "legacy_files": (),
    }

    actual = [
        migrate.Detection(profile_migrated_at=None, **base).pending,
        migrate.Detection(profile_migrated_at="2030-01-01", **base).pending,
        migrate.Detection(profile_migrated_at="2030-01-01", retirable=("x",), **base).pending,
    ]

    assert actual == [True, False, True]


def test_the_report_and_plan_say_what_the_run_does(data_home):
    _write(_current_layout())

    plan = migrate.make_plan().to_dict()
    report = _migrate().to_dict()

    actual = ("SHA-256" in plan["note"], "migrated-<time>" in plan["note"], report["undo"])
    assert actual == (
        True,
        True,
        "Restore the backup tarball over the data folder and delete the *.migrated-* items "
        "(or rename them back) to undo.",
    )


def test_junk_files_are_skipped_logged_and_listed_in_the_plan(data_home, caplog):
    junk = [
        "profile-wiki/.DS_Store",
        "profile-wiki/primary/.DS_Store",
        "profile-wiki/primary/index.md~",
        "profile-wiki/primary/index.md.bak",
        "profile-wiki/primary/.index.md.swp",
        "profile-wiki/primary/index.md.k8sfix-bak-20260101",
    ]
    _write({**_current_layout(), **{name: b"\x80binary" for name in junk}})

    plan = migrate.make_plan()
    with caplog.at_level("INFO"):
        report = migrate.run_migration(plan, LATER)

    actual = (
        plan.to_dict()["skipped_files"],
        report.copied,
        caplog.text.count("legacy profile file skipped"),
    )
    expected_skipped = sorted(str(Path(name)) for name in junk)
    assert actual == (expected_skipped, {"profile_pages": 4, "profile_docs": 3, "resumes": 1}, 6)


def test_extra_rows_in_the_target_fail_the_exact_count_check(data_home):
    _write(_current_layout())
    migrate.run_migration(migrate.make_plan(), LATER)
    # Pretend the stamp never landed but a foreign row is in the table.
    engine = sqlite_engine(paths.ledger_path())
    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM storage_meta")
        conn.exec_driver_sql(
            "INSERT INTO profile_page VALUES ('primary', 'foreign.md', 'x', 'now')"
        )
    engine.dispose()
    _write(_current_layout())

    with pytest.raises(
        migrate.MigrationIncomplete, match=r"foreign\.md'\) is in the database but not"
    ):
        _migrate()


def test_a_tool_call_does_not_move_legacy_stories_and_the_notice_says_how_many(data_home):
    _write(
        {
            "inputs/primary.txt": "x",
            "accomplishments.json": json.dumps({"created_stories": [LEGACY_STORY]}),
        }
    )
    before = (data_home / "accomplishments.json").read_text()

    notices = [n.code for n in get_storage().notices()]
    get_storage().profile.migrate_legacy_stories("primary")

    actual = (notices, (data_home / "accomplishments.json").read_text(), _retired(data_home))
    assert actual == (["storage_migration_available", "legacy_stories_pending"], before, [])

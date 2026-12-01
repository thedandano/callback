# ruff: noqa: F811  (fixtures imported from tests/fixtures_*.py are redefined as arguments)
"""The SQL profile adapter beyond the shared contract: raw text, ids, story-id clashes."""

import pytest

from callback.config import paths
from callback.models.profile import CreatedStory
from callback.repositories.adapters.sql import STORY_ATTEMPTS
from callback.repositories.ports import StorageError
from callback.repositories.wiki import WikiPageIdError
from tests.fixtures_ledger_sql import postgres_engine, postgres_ledger  # noqa: F401
from tests.fixtures_profile_sql import (  # noqa: F401
    any_profile,
    migrated_db,
    postgres_profile,
    sql_profile,
    sqlite_profile,
)


@pytest.fixture(autouse=True)
def local_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    monkeypatch.setattr(paths, "wiki_dir", lambda: tmp_path / "data" / "profile-wiki")
    monkeypatch.setattr(paths, "inputs_dir", lambda: tmp_path / "data" / "inputs")


def _story(skill="Python") -> CreatedStory:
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


_STORY_PAGE = (
    "---\ntype: story\ntitle: Go\njob_title: Dev\ntags: [Go]\nstory_type: STAR\n---\n"
    "# Go\n\n**Situation:** s\n\n**Behavior:** b\n\n**Impact:** i\n"
)


def test_pages_come_back_as_the_exact_text_that_went_in(sql_profile):
    crlf = "# title\r\n\r\nbody\r\n"
    bom = "﻿---\ntype: note\n---\nbody"

    sql_profile.write_page("primary", "a.md", crlf)
    sql_profile.write_page("primary", "b.md", bom)

    assert sql_profile.read_pages("primary", ["a.md", "b.md"]) == {"a.md": crlf, "b.md": bom}


def test_stories_parse_from_pages_with_crlf_and_a_bom(sql_profile):
    sql_profile.write_page("primary", "experience/story-001.md", _STORY_PAGE.replace("\n", "\r\n"))
    sql_profile.write_page("primary", "experience/story-002.md", "﻿" + _STORY_PAGE)

    stories, warnings = sql_profile.list_stories("primary")

    assert ([s.id for s in stories], [s.primary_skill for s in stories], warnings) == (
        ["story-001", "story-002"],
        ["Go", "Go"],
        [],
    )


def test_a_page_with_no_frontmatter_or_a_broken_fence_is_skipped_with_a_warning(
    sql_profile, caplog
):
    sql_profile.write_page("primary", "experience/story-001.md", "# just text\n")
    sql_profile.write_page("primary", "experience/story-002.md", "---\ntype: story\nno end fence")
    sql_profile.write_page("primary", "experience/story-003.md", _STORY_PAGE)

    with caplog.at_level("WARNING"):
        stories, warnings = sql_profile.list_stories("primary")

    assert ([s.id for s in stories], warnings) == (
        ["story-003"],
        [
            "experience/story-001.md: skipped: frontmatter has no 'type'",
            "experience/story-002.md: skipped: frontmatter has no closing '---' fence",
        ],
    )
    assert "story-002.md: skipped" in caplog.text


def test_only_direct_children_of_experience_count_as_stories(sql_profile):
    sql_profile.write_page("primary", "experience/nested/story-009.md", _STORY_PAGE)
    sql_profile.write_page("primary", "story-008.md", _STORY_PAGE)
    sql_profile.write_page("other", "experience/story-007.md", _STORY_PAGE)

    saved = sql_profile.save_story("primary", _story())

    assert (saved.id, [s.id for s in sql_profile.list_stories("primary")[0]]) == (
        "story-001",
        ["story-001"],
    )


def test_page_ids_are_normalized_and_escapes_are_refused(sql_profile):
    sql_profile.write_page("primary", "experience/./a.md", "text")

    actual = (
        sql_profile.read_pages("primary", ["experience/a.md", "experience/x/../a.md"]),
        [
            sql_profile.is_valid_page_id("primary", page_id)
            for page_id in ("/abs.md", "a/../../b.md", "..", ".", "ok.md")
        ],
    )

    assert actual == (
        {"experience/a.md": "text", "experience/x/../a.md": "text"},
        [False, False, False, False, True],
    )
    with pytest.raises(WikiPageIdError):
        sql_profile.write_page("primary", "../escape.md", "x")


def test_a_story_id_taken_by_another_machine_moves_on_to_the_next_number(sql_profile, monkeypatch):
    sql_profile.write_page("primary", "experience/story-001.md", _STORY_PAGE)
    sql_profile.write_page("primary", "experience/story-002.md", _STORY_PAGE)
    offered = iter(["story-001", "story-002", "story-003"])
    monkeypatch.setattr(
        type(sql_profile), "_next_story_id", lambda self, conn, label: next(offered)
    )

    saved = sql_profile.save_story("primary", _story("Java"))

    assert saved.id == "story-003"


def test_a_story_id_that_keeps_clashing_ends_in_a_clear_error(sql_profile, monkeypatch, caplog):
    sql_profile.write_page("primary", "experience/story-001.md", _STORY_PAGE)
    monkeypatch.setattr(type(sql_profile), "_next_story_id", lambda self, conn, label: "story-001")

    with caplog.at_level("WARNING"), pytest.raises(StorageError, match="its id was taken on 4"):
        sql_profile.save_story("primary", _story("Java"))

    assert caplog.text.count("story id clash") == STORY_ATTEMPTS


def test_the_database_profile_keeps_the_story_id_unique_per_label(sql_profile):
    first = sql_profile.save_story("a", _story("Python"))
    other_label = sql_profile.save_story("b", _story("Python"))

    assert (first.id, other_label.id) == ("story-001", "story-001")


def test_replacing_the_resume_stores_the_file_and_drops_the_old_label(sql_profile, tmp_path):
    source = tmp_path / "cv.txt"
    source.write_text("resume text")
    sql_profile.replace_resume("primary", str(source))

    stored = sql_profile.replace_resume("other", str(source))

    actual = (
        sql_profile.list_resumes(),
        sql_profile.get_resume("other"),
        (paths.inputs_dir() / "primary.txt").exists(),
        (tmp_path / "data" / "inputs" / "other.txt").read_text(),
    )
    assert actual == (["other"], stored, False, "resume text")


def test_registering_the_resume_that_is_already_registered_keeps_it(sql_profile, tmp_path):
    source = tmp_path / "cv.txt"
    source.write_text("resume text")
    registered = sql_profile.replace_resume("primary", str(source))

    again = sql_profile.replace_resume("primary", registered)

    assert (again, sql_profile.list_resumes(), (paths.inputs_dir() / "primary.txt").exists()) == (
        registered,
        ["primary"],
        True,
    )


def test_an_integrity_error_that_is_not_an_id_clash_is_not_retried(sql_profile, monkeypatch):
    monkeypatch.setattr("callback.repositories.adapters.sql.story_to_page", lambda *a: None)

    with pytest.raises(StorageError, match="could not save story 'story-001'"):
        sql_profile.save_story("primary", _story("Java"))

# ruff: noqa: F811  (fixtures imported from tests/fixtures_*.py are redefined as arguments)
"""`callback migrate --to remote|local` and `--merge-into remote`, with a SQLite file and a
folder standing in for the remote (the real Postgres and MinIO runs are in test_move_remote.py).
"""

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import inspect, text
from typer.testing import CliRunner

from callback.cli import app
from callback.config import paths, settings
from callback.repositories import migrate, move, move_data
from callback.repositories import storage as storage_factory
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.sql import SqliteProfile, SqlProfile
from callback.repositories.move_blobs import BlobClashError, machine_suffix, suffixed
from callback.repositories.ports import StorageError
from callback.repositories.profile_copy import MigrationDataError
from callback.services.profile_rebuild import rebuild_derived
from tests.fixtures_migrate import data_home, legacy_profile  # noqa: F401
from tests.fixtures_move import (
    PDF_KEYS,
    blank_remote_env,  # noqa: F401
    fake_remote,
    local_store,  # noqa: F401
    story_page,
    to_local_endpoints,
    to_remote_endpoints,
    write_pdf,
)

NOW = datetime(2026, 12, 5, 9, 0, 0, tzinfo=UTC)


def _remote_files(remote) -> dict[str, bytes]:
    root = remote.blobs.root
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def _bytes_if_there(path: str | None) -> bytes | None:
    return Path(path).read_bytes() if path and Path(path).is_file() else None


def _env_mode() -> str | None:
    return settings.read_env_file().get("CALLBACK_STORAGE")


_story = story_page


def _move_to_remote(remote, **kwargs):
    endpoints = to_remote_endpoints(remote)
    plan = move.make_plan(move.TO_REMOTE, endpoints)
    return plan, move.run(plan, endpoints, NOW, **kwargs)


def test_dry_run_writes_nothing_and_lists_the_work(local_store, tmp_path):
    remote = fake_remote(tmp_path)

    plan = move.make_plan(move.TO_REMOTE, to_remote_endpoints(remote))

    actual = (
        plan.to_dict()["rows_to_write"],
        plan.to_dict()["files"],
        [m["session_id"] for m in plan.to_dict()["missing_pdfs"]],
        inspect(remote.engine).get_table_names(),
        (tmp_path / "remote-blobs").exists(),
        _env_mode(),
    )
    assert actual == (
        {
            "jobs": 5,
            "runs": 5,
            "status_events": 2,
            "profile_page": 3,
            "profile_doc": 3,
            "resume": 1,
        },
        {"to_upload": 5, "already_there": 0, "renamed": []},
        ["s5"],
        [],
        False,
        None,
    )


def test_to_remote_copies_rows_and_files_checks_them_and_switches_the_setting(
    local_store, tmp_path
):
    remote = fake_remote(tmp_path)
    source_rows = move_data.read_rows(local_store.engine)

    _, report = _move_to_remote(remote)

    target_rows = move_data.read_rows(remote.engine)
    expected_runs = [
        {**r, "pdf_key": PDF_KEYS.get(r["session_id"], r["pdf_key"])} for r in source_rows["runs"]
    ]
    actual = (
        {t: rows for t, rows in target_rows.items() if t not in ("runs",)},
        target_rows["runs"],
        _remote_files(remote),
        _env_mode(),
        report.to_dict()["files"],
        [m["session_id"] for m in report.missing_pdfs],
    )
    expected_tables = {t: rows for t, rows in source_rows.items() if t not in ("runs",)}
    assert actual == (
        expected_tables,
        expected_runs,
        {
            PDF_KEYS["s1"]: b"pdf one",
            PDF_KEYS["s2"]: b"pdf two",
            PDF_KEYS["s3"]: b"pdf three",
            PDF_KEYS["s4"]: b"pdf four",
            "resumes/jane.txt": b"Jane Doe\n",
        },
        "remote",
        {"to_upload": 5, "already_there": 0, "renamed": []},
        ["s5"],
    )


def test_to_remote_never_touches_the_source(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    before = move_data.read_rows(local_store.engine)
    files_before = sorted(str(p) for p in paths.apps_dir().rglob("*") if p.is_file())

    _move_to_remote(remote)

    actual = (
        move_data.read_rows(local_store.engine),
        sorted(str(p) for p in paths.apps_dir().rglob("*") if p.is_file()),
        (paths.inputs_dir() / "jane.txt").is_file(),
    )
    assert actual == (before, files_before, True)


def test_to_remote_writes_a_backup_first(local_store, tmp_path):
    _, report = _move_to_remote(fake_remote(tmp_path))

    assert report.backup_path == str(migrate.backups_dir() / "pre-migrate-20261205T090000Z.tar.gz")


def test_the_run_refuses_when_the_data_changed_since_the_plan(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    endpoints = to_remote_endpoints(remote)
    plan = move.make_plan(move.TO_REMOTE, endpoints)
    write_pdf(paths.apps_dir() / "2026-11-30/acme-swe/Resume1.pdf", b"edited after the plan")

    with pytest.raises(migrate.MigrationConfirmError) as raised:
        move.run(plan, endpoints, NOW)

    assert (raised.value.reason, _env_mode()) == ("plan_changed", None)


def test_to_remote_into_a_remote_with_other_data_is_refused_and_points_to_merge(
    local_store, tmp_path
):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    with remote.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE jobs SET company = 'Other Co' "
                "WHERE job_key IN (SELECT job_key FROM jobs LIMIT 1)"
            )
        )

    with pytest.raises(MigrationDataError) as raised:
        move.make_plan(move.TO_REMOTE, to_remote_endpoints(remote))

    assert str(raised.value) == (
        "the remote already holds data that differs from this machine's; "
        "use `callback migrate --merge-into remote` to add this machine's data to it"
    )


def test_to_remote_again_after_it_finished_changes_no_data(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    after_first = move_data.read_rows(remote.engine)

    plan = move.make_plan(move.TO_REMOTE, to_remote_endpoints(remote))
    move.run(plan, to_remote_endpoints(remote), NOW)

    assert (move_data.read_rows(remote.engine), plan.to_dict()["files"]["to_upload"]) == (
        after_first,
        0,
    )


def test_a_run_that_failed_after_the_uploads_can_be_run_again(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    endpoints = to_remote_endpoints(remote)
    plan = move.make_plan(move.TO_REMOTE, endpoints)
    real = move._write_rows  # pyright: ignore[reportPrivateUsage]

    def fail(*_args, **_kwargs):
        raise StorageError("the database went away")

    monkeypatch.setattr(move, "_write_rows", fail)
    with pytest.raises(StorageError):
        move.run(plan, endpoints, NOW)
    after_failure = (
        len(_remote_files(remote)),
        move_data.has_data(move_data.read_rows(remote.engine)),
        _env_mode(),
    )
    monkeypatch.setattr(move, "_write_rows", real)

    again = move.make_plan(move.TO_REMOTE, endpoints)
    move.run(again, endpoints, NOW)

    actual = (
        after_failure,
        again.to_dict()["files"],
        move_data.read_rows(remote.engine)["jobs"] != [],
        _env_mode(),
    )
    assert actual == (
        (5, False, None),
        {"to_upload": 0, "already_there": 5, "renamed": []},
        True,
        "remote",
    )


def test_a_failed_verify_rolls_the_rows_back_and_sets_nothing(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    endpoints = to_remote_endpoints(remote)
    plan = move.make_plan(move.TO_REMOTE, endpoints)

    def broken(*_args, **_kwargs):
        raise MigrationDataError("the copy did not verify")

    monkeypatch.setattr(move_data, "verify_target", broken)
    with pytest.raises(migrate.MigrationIncomplete):
        move.run(plan, endpoints, NOW)

    actual = (move_data.has_data(move_data.read_rows(remote.engine)), _env_mode())
    assert actual == (False, None)


def test_a_file_that_clashes_with_other_bytes_stops_to_remote(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    write_pdf(tmp_path / "remote-blobs" / PDF_KEYS["s1"], b"someone else's bytes")

    with pytest.raises(BlobClashError):
        move.make_plan(move.TO_REMOTE, to_remote_endpoints(remote))


def test_to_local_brings_everything_back_and_keeps_the_old_ledger(
    local_store, tmp_path, monkeypatch
):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    expected = move_data.read_rows(local_store.engine)
    for path in paths.apps_dir().rglob("*.pdf"):
        path.unlink()
    (paths.inputs_dir() / "jane.txt").unlink()
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")
    endpoints = to_local_endpoints(remote)

    plan = move.make_plan(move.TO_LOCAL, endpoints)
    move.run(plan, endpoints, NOW)

    runs = {r["session_id"]: r for r in move_data.read_rows(move.local_endpoint().engine)["runs"]}
    actual = (
        sorted(
            p.name
            for p in paths.ledger_path().parent.glob("ledger.db*")
            if "-wal" not in p.name and "-shm" not in p.name
        ),
        {sid: (r["pdf_key"], _bytes_if_there(r["pdf_path"])) for sid, r in runs.items()},
        (paths.inputs_dir() / "jane.txt").read_bytes(),
        migrate.profile_migrated_at() is not None,
        _env_mode(),
        move_data.read_rows(move.local_endpoint().engine)["jobs"] == expected["jobs"],
    )
    assert actual == (
        ["ledger.db", "ledger.db.replaced-20261205T090000Z"],
        {
            "s1": (PDF_KEYS["s1"], b"pdf one"),
            "s2": (PDF_KEYS["s2"], b"pdf two"),
            "s3": (PDF_KEYS["s3"], b"pdf three"),
            "s4": (PDF_KEYS["s4"], b"pdf four"),
            "s5": (None, None),
        },
        b"Jane Doe\n",
        True,
        "local",
        True,
    )


def test_after_to_local_the_database_profile_still_reads(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")
    endpoints = to_local_endpoints(remote)
    move.run(move.make_plan(move.TO_LOCAL, endpoints), endpoints, NOW)
    monkeypatch.setenv("CALLBACK_STORAGE", "local")
    storage_factory.get_storage.cache_clear()

    profile = storage_factory.get_storage().profile

    assert (type(profile).__name__, profile.list_resumes()) == ("SqliteProfile", ["jane"])


def test_to_local_while_already_local_does_nothing(local_store):
    plan = move.make_plan(move.TO_LOCAL)

    report = move.run(plan)

    assert (plan.actions, plan.facts["notes"], report.changed) == (
        (),
        ["Storage is already local, so there is nothing to move."],
        False,
    )


def test_to_local_needs_a_remote_at_the_current_schema(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")
    with remote.engine.begin() as conn:
        conn.execute(text("CREATE TABLE jobs (job_key TEXT PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE alembic_version (version_num TEXT)"))
        conn.execute(text("INSERT INTO alembic_version VALUES ('0001')"))

    with pytest.raises(MigrationDataError) as raised:
        move.make_plan(move.TO_LOCAL, to_local_endpoints(remote))

    assert str(raised.value) == (
        "the remote schema is at 0001, older than 0002; "
        "run `callback migrate --to remote` to upgrade it first"
    )


def test_unmigrated_local_data_must_be_migrated_first(
    data_home, legacy_profile, tmp_path, blank_remote_env
):
    with pytest.raises(MigrationDataError) as raised:
        move.make_plan(move.TO_REMOTE, to_remote_endpoints(fake_remote(tmp_path)))

    assert str(raised.value) == (
        "your local data is not migrated yet; run `callback migrate` first, then try again"
    )


def test_remote_mode_with_an_older_remote_schema_only_upgrades_the_schema(
    local_store, tmp_path, monkeypatch
):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")
    with remote.engine.begin() as conn:
        conn.execute(text("DROP TABLE alembic_version"))
        conn.execute(text("DELETE FROM storage_meta"))
        conn.execute(text("DROP TABLE storage_meta"))
    before = move_data.read_rows(remote.engine)
    endpoints = to_remote_endpoints(remote)

    plan = move.make_plan(move.TO_REMOTE, endpoints)
    move.run(plan, endpoints, NOW)

    actual = (
        plan.actions,
        migrate.read_remote_revision(remote.engine),
        move_data.read_rows(remote.engine),
    )
    assert actual == (
        ("create or complete the schema up to revision 0002",),
        "0002",
        before,
    )


def test_remote_mode_with_a_current_remote_has_nothing_to_do(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    monkeypatch.setenv("CALLBACK_STORAGE", "remote")

    plan = move.make_plan(move.TO_REMOTE, to_remote_endpoints(remote))

    assert plan.actions == ()


def _remote_with_stories(tmp_path, local_store):
    """A remote another machine filled: story-001 differs from ours, story-002 matches."""
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    profile = SqlProfile(remote.engine, remote.blobs)
    profile.write_page("jane", "experience/story-001.md", _story("Go", "remote one"))
    return remote, profile


def test_merge_renumbers_clashing_stories_and_reports_them(local_store, tmp_path):
    remote, profile = _remote_with_stories(tmp_path, local_store)
    local = SqliteProfile(LocalBlobs())
    local.write_page("jane", "experience/story-001.md", _story("Rust", "local one"))
    endpoints = to_remote_endpoints(remote)

    plan = move.make_plan(move.MERGE_INTO_REMOTE, endpoints)
    report = move.run(plan, endpoints, NOW, rebuild=lambda _profile, _label: None)

    pages = profile.read_pages(
        "jane", ["experience/story-001.md", "experience/story-002.md", "experience/story-003.md"]
    )
    actual = (
        report.renumbered_stories,
        pages["experience/story-001.md"],
        pages["experience/story-003.md"],
    )
    assert actual == (
        [{"label": "jane", "from": "experience/story-001.md", "to": "experience/story-003.md"}],
        _story("Go", "remote one"),
        _story("Rust", "local one"),
    )


def test_merging_twice_adds_nothing_the_second_time(local_store, tmp_path):
    remote, _ = _remote_with_stories(tmp_path, local_store)
    SqliteProfile(LocalBlobs()).write_page(
        "jane", "experience/story-001.md", _story("Rust", "local one")
    )
    endpoints = to_remote_endpoints(remote)
    move.run(
        move.make_plan(move.MERGE_INTO_REMOTE, endpoints), endpoints, NOW, rebuild=lambda *_: None
    )
    after_first = move_data.read_rows(remote.engine)

    again = move.make_plan(move.MERGE_INTO_REMOTE, endpoints)
    move.run(again, endpoints, NOW, rebuild=lambda *_: None)

    assert (move_data.read_rows(remote.engine), again.to_dict()["renumbered_stories"]) == (
        after_first,
        [],
    )


def test_merge_adds_the_missing_ledger_rows_and_fills_empty_fields(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    with remote.engine.begin() as conn:
        conn.execute(text("DELETE FROM status_events"))
        conn.execute(text("DELETE FROM runs WHERE session_id IN ('s4', 's5')"))
        conn.execute(text("DELETE FROM jobs WHERE job_key NOT IN (SELECT job_key FROM runs)"))
        conn.execute(text("UPDATE jobs SET url = NULL, first_seen = '2030-01-01T00:00:00+00:00'"))
    endpoints = to_remote_endpoints(remote)

    report = move.run(
        move.make_plan(move.MERGE_INTO_REMOTE, endpoints), endpoints, NOW, rebuild=lambda *_: None
    )

    rows = move_data.read_rows(remote.engine)
    local_rows = move_data.read_rows(local_store.engine)
    actual = (
        sorted(r["session_id"] for r in rows["runs"]),
        sorted(r["job_key"] for r in rows["jobs"])
        == sorted(r["job_key"] for r in local_rows["jobs"]),
        sorted((r["job_key"], r["url"], r["first_seen"]) for r in rows["jobs"])
        == sorted((r["job_key"], r["url"], r["first_seen"]) for r in local_rows["jobs"]),
        len(rows["status_events"]),
        report.copied["status_events"],
    )
    assert actual == (["s1", "s2", "s3", "s4", "s5"], True, True, 2, 2)


def test_merge_suffixes_a_file_whose_key_holds_other_bytes(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    write_pdf(tmp_path / "remote-blobs" / PDF_KEYS["s1"], b"the other machine's resume")
    endpoints = to_remote_endpoints(remote)

    report = move.run(
        move.make_plan(move.MERGE_INTO_REMOTE, endpoints), endpoints, NOW, rebuild=lambda *_: None
    )

    renamed = suffixed(PDF_KEYS["s1"], machine_suffix())
    s1 = next(r for r in move_data.read_rows(remote.engine)["runs"] if r["session_id"] == "s1")
    actual = (
        report.files["renamed"],
        s1["pdf_key"],
        _remote_files(remote)[PDF_KEYS["s1"]],
        _remote_files(remote)[renamed],
    )
    assert actual == (
        [{"from": PDF_KEYS["s1"], "to": renamed}],
        renamed,
        b"the other machine's resume",
        b"pdf one",
    )


def test_merge_keeps_the_remotes_resume_and_maps_stories_onto_its_label(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    _move_to_remote(remote)
    with remote.engine.begin() as conn:
        conn.execute(text("UPDATE resume SET label = 'main'"))
        conn.execute(text("UPDATE profile_page SET resume_label = 'main'"))
    SqliteProfile(LocalBlobs()).write_page("jane", "experience/story-009.md", _story("Rust", "new"))
    endpoints = to_remote_endpoints(remote)

    move.run(
        move.make_plan(move.MERGE_INTO_REMOTE, endpoints), endpoints, NOW, rebuild=lambda *_: None
    )

    rows = move_data.read_rows(remote.engine)
    assert (
        sorted({r["resume_label"] for r in rows["profile_page"]}),
        [r["label"] for r in rows["resume"]],
        "experience/story-009.md" in {r["page_id"] for r in rows["profile_page"]},
    ) == (["main"], ["main"], True)


def test_merge_rebuilds_the_index_and_the_compiled_profile_from_the_merged_stories(
    local_store, tmp_path
):
    remote, profile = _remote_with_stories(tmp_path, local_store)
    SqliteProfile(LocalBlobs()).write_page(
        "jane", "experience/story-001.md", _story("Rust", "local one")
    )
    endpoints = to_remote_endpoints(remote)

    move.run(
        move.make_plan(move.MERGE_INTO_REMOTE, endpoints), endpoints, NOW, rebuild=rebuild_derived
    )

    compiled = profile.load_compiled_profile()
    index = profile.read_pages("jane", ["index.md"])["index.md"]
    assert (compiled.skills_index, index) == (
        ["Go", "Rust", "Sql"],
        "# Profile Index\n\n## Skills\n\n- [Go](experience/story-001.md)\n"
        "- [Rust](experience/story-003.md)\n- [Sql](experience/story-002.md)\n",
    )


def test_a_merge_needs_a_rebuild_function(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    endpoints = to_remote_endpoints(remote)
    plan = move.make_plan(move.MERGE_INTO_REMOTE, endpoints)

    with pytest.raises(ValueError, match="rebuild"):
        move.run(plan, endpoints, NOW)


def test_the_merge_switches_to_remote_once_it_is_verified(local_store, tmp_path):
    remote = fake_remote(tmp_path)
    endpoints = to_remote_endpoints(remote)

    move.run(
        move.make_plan(move.MERGE_INTO_REMOTE, endpoints), endpoints, NOW, rebuild=lambda *_: None
    )

    assert _env_mode() == "remote"


def test_cli_rejects_two_directions_at_once(local_store):
    result = CliRunner().invoke(app, ["migrate", "--to", "remote", "--merge-into", "remote"])

    assert (result.exit_code, "either --to or --merge-into" in result.output) == (1, True)


def test_cli_to_remote_without_settings_names_the_command_to_run(local_store):
    result = CliRunner().invoke(app, ["migrate", "--to", "remote", "--dry-run"])

    assert (result.exit_code, "callback config storage remote" in result.output) == (1, True)


def test_cli_to_local_in_local_mode_says_there_is_nothing_to_move(local_store):
    result = CliRunner().invoke(app, ["migrate", "--to", "local", "--dry-run"])

    assert (result.exit_code, "already local" in result.output) == (0, True)


def test_cli_runs_a_move_with_yes(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    monkeypatch.setattr(move, "default_endpoints", lambda direction: to_remote_endpoints(remote))

    result = CliRunner().invoke(app, ["migrate", "--to", "remote", "--yes"])

    assert (result.exit_code, _env_mode(), bool(_remote_files(remote))) == (0, "remote", True)


def test_cli_cancelled_move_changes_nothing(local_store, tmp_path, monkeypatch):
    remote = fake_remote(tmp_path)
    monkeypatch.setattr(move, "default_endpoints", lambda direction: to_remote_endpoints(remote))

    result = CliRunner().invoke(app, ["migrate", "--to", "remote"], input="n\n")

    assert (result.exit_code, _env_mode(), _remote_files(remote)) == (1, None, {})

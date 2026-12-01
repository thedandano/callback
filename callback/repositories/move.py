"""Move data between the local store and the remote one (Postgres plus an S3 bucket).

Three directions, shared by `callback migrate --to ... / --merge-into remote` and the
`migrate_storage` tool. Nothing here runs unless the user (CLI) or the agent after the user
confirmed (tool) starts it, and the source is never deleted.

- `to_remote`: copy everything local into an empty remote, check it, then switch the setting.
  A remote that already holds different data is refused (use `merge_into_remote`). When
  `CALLBACK_STORAGE` is already `remote` and the remote has data, only its schema is upgraded:
  that is what the `storage_migration_required` notice asks for.
- `to_local`: the reverse. The current `ledger.db` is moved aside (kept), a fresh one is built
  from the remote's rows, and the files come back to the local folders.
- `merge_into_remote`: add this machine's local data to a remote another machine already uses
  (see `move_merge`). The setting is switched to remote once the merge is checked.

Order of a run: back up the local data, upgrade the target schema, upload the files and check
each one (SHA-256), write all rows and the `profile_migrated_at` stamp in one transaction that
also checks every row, then switch the setting. Every write is an upsert or a "do nothing" on
a clash, so a run that failed half way can simply be run again.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, update
from sqlalchemy.exc import SQLAlchemyError

from callback.config import paths
from callback.config.logging import log
from callback.repositories import migrate, move_blobs, move_data, profile_copy, remote_config
from callback.repositories import storage as storage_factory
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.blob_s3 import S3Blobs
from callback.repositories.adapters.ledger_sql import storage_error
from callback.repositories.adapters.sql import SqlProfile
from callback.repositories.ledger_schema import jobs, sqlite_engine
from callback.repositories.move_blobs import BlobCopy, FoundFile
from callback.repositories.move_data import Rows, WriteSet
from callback.repositories.move_merge import MergeSet, build_merge
from callback.repositories.pg_engine import build_postgres_engine, redacted_target
from callback.repositories.ports import BlobStore, ProfileRepo
from callback.repositories.profile_copy import MigrationDataError

logger = logging.getLogger(__name__)

TO_REMOTE = "to_remote"
TO_LOCAL = "to_local"
MERGE_INTO_REMOTE = "merge_into_remote"
DIRECTIONS = (TO_REMOTE, TO_LOCAL, MERGE_INTO_REMOTE)

Rebuild = Callable[[ProfileRepo, str], None]
_UNDO = (
    "Nothing was deleted. Restore the backup tarball over the local data folder to undo the "
    "local side; set CALLBACK_STORAGE back with `callback config storage local`. Remote data "
    "is only removed by you, with your provider (drop the database, empty the bucket)."
)
_RESTART = (
    "Restart your MCP host so it reloads the new storage settings (a host that pins "
    "CALLBACK_STORAGE in its own environment must change that too)."
)
_MERGE_BACKUP_NOTE = (
    "The backup covers this machine only; the remote index and compiled profile are rebuilt "
    "in place, so keep your provider's backup of the remote."
)
_MERGE_USE = "use `callback migrate --merge-into remote` to add this machine's data to it"


@dataclass(frozen=True)
class Endpoint:
    name: str  # "local" or "remote"
    engine: Engine
    blobs: BlobStore
    where: str  # safe to show: a file path, or postgresql://host/db


@dataclass(frozen=True)
class Endpoints:
    source: Endpoint
    target: Endpoint


@dataclass(frozen=True)
class MovePlan:
    direction: str
    actions: tuple[str, ...]
    facts: dict
    plan_hash: str

    def to_dict(self) -> dict:
        return {
            "direction": self.direction,
            "actions": list(self.actions),
            **self.facts,
            "backup_dir": str(migrate.backups_dir()),
            "plan_hash": self.plan_hash,
        }


@dataclass(frozen=True)
class MoveReport:
    changed: bool
    direction: str
    backup_path: str | None
    schema_revision: str | None
    copied: dict[str, int]
    files: dict
    missing_pdfs: list[dict]
    missing_resumes: list[str]
    renumbered_stories: list[dict]
    kept_remote: list[str]
    storage_mode_set: str | None

    def to_dict(self) -> dict:
        return {
            "changed": self.changed,
            "direction": self.direction,
            "backup_path": self.backup_path,
            "schema_revision": self.schema_revision,
            "rows_written": self.copied,
            "files": self.files,
            "missing_pdfs": self.missing_pdfs,
            "missing_resumes": self.missing_resumes,
            "renumbered_stories": self.renumbered_stories,
            "kept_remote": self.kept_remote,
            "storage_mode_set": self.storage_mode_set,
            "undo": _UNDO if self.changed else None,
            "note": _RESTART if self.changed else None,
        }


@dataclass(frozen=True)
class Draft:
    """Everything worked out by reading both sides, before the plan text is made."""

    endpoints: Endpoints
    revision: str | None  # the target's schema revision before the move
    write: WriteSet
    copies: list[BlobCopy]
    merge: MergeSet | None
    missing_pdfs: list[dict]
    missing_resumes: list[str]
    notes: list[str]


@dataclass(frozen=True)
class Prepared:
    direction: str
    draft: Draft
    copy: bool  # False: only the schema is upgraded
    set_mode: str | None
    replace_ledger: bool
    plan: MovePlan


def local_endpoint() -> Endpoint:
    return Endpoint(
        "local", sqlite_engine(paths.ledger_path()), LocalBlobs(), str(paths.ledger_path())
    )


def remote_endpoint() -> Endpoint:
    """The configured remote. No statement timeout: a move runs long statements."""
    found = storage_factory.remote_settings()
    blobs = S3Blobs(
        found.bucket,
        access_key_id=found.access_key_id,
        secret_access_key=found.secret_access_key,
        prefix=found.prefix,
        endpoint_url=found.endpoint_url,
    )
    engine = build_postgres_engine(found.database_url, statement_timeout_s=None)
    return Endpoint("remote", engine, blobs, redacted_target(found.database_url))


def default_endpoints(direction: str) -> Endpoints:
    remote = remote_endpoint()
    local = local_endpoint()
    return Endpoints(remote, local) if direction == TO_LOCAL else Endpoints(local, remote)


@contextmanager
def _open(direction: str, endpoints: Endpoints | None) -> Iterator[Endpoints]:
    eps = endpoints or default_endpoints(direction)
    try:
        yield eps
    finally:
        eps.source.engine.dispose()
        eps.target.engine.dispose()


def _head() -> str:
    return migrate.head_revision()


def _schema_action(revision: str | None) -> str | None:
    if revision == _head():
        return None
    if revision is None:
        return f"create or complete the schema up to revision {_head()}"
    return f"upgrade the schema from {revision} to {_head()}"


def _require_local_ready(direction: str) -> None:
    found = migrate.detect()
    if direction == TO_LOCAL and found.retirable:
        raise MigrationDataError(
            "profile files from the old layout are still in the local data folder; "
            "run `callback migrate` first, then try again"
        )
    if direction != TO_LOCAL and found.pending:
        raise MigrationDataError(
            "your local data is not migrated yet; run `callback migrate` first, then try again"
        )


def _require_remote_head(source: Endpoint) -> None:
    revision = migrate.read_remote_revision(source.engine)
    migrate.refuse_newer_schema(revision, "the remote database")
    if revision != _head():
        raise MigrationDataError(
            f"the remote schema is at {revision or 'no revision'}, older than {_head()}; "
            "run `callback migrate --to remote` to upgrade it first"
        )


def _read_target(direction: str, target: Endpoint) -> tuple[Rows, str | None]:
    """The target's rows and schema revision. A local target is rebuilt fresh, so it reads empty.

    Raises `StorageUnavailable` when the remote cannot be reached, before anything is written.
    """
    if direction == TO_LOCAL:
        return move_data.empty_rows(), None
    revision = migrate.read_remote_revision(target.engine)
    migrate.refuse_newer_schema(revision, "the remote database")
    return move_data.read_rows(target.engine), revision


def _resume_files(rows: list[dict], source: BlobStore) -> tuple[list[FoundFile], list[str]]:
    found, missing = [], []
    for row in rows:
        if source.exists(row["blob_key"]):
            found.append(FoundFile(row["blob_key"], None, None))
        else:
            missing.append(row["blob_key"])
    return found, missing


def _apply_keys(rows: Rows, copies: list[BlobCopy], *, to_local: bool, target: BlobStore) -> Rows:
    """Rows as written: each run points at its uploaded PDF, each resume at its blob."""
    by_session = {c.session_id: c.final_key for c in copies if c.session_id}
    by_key = {c.source_key: c.final_key for c in copies if not c.session_id}
    out = dict(rows)
    out["runs"] = [_with_pdf(r, by_session, to_local=to_local, target=target) for r in rows["runs"]]
    out["resume"] = [
        {**r, "blob_key": by_key.get(r["blob_key"], r["blob_key"])} for r in rows["resume"]
    ]
    return out


def _with_pdf(row: dict, by_session: dict, *, to_local: bool, target: BlobStore) -> dict:
    key = by_session.get(row["session_id"])
    if key is None:
        return row
    changes = {"pdf_key": key}
    if to_local:
        with target.local_path(key) as path:
            changes["pdf_path"] = str(path)
    return {**row, **changes}


def _plan_copies(
    direction: str, eps: Endpoints, run_rows: list[dict], resume_rows: list[dict]
) -> tuple[list[BlobCopy], list[dict], list[str]]:
    source_is_local = eps.source.name == "local"
    apps = paths.apps_dir() if source_is_local else None
    pdfs, missing_pdfs = move_blobs.scan_runs(run_rows, eps.source.blobs, apps)
    resumes, missing_resumes = _resume_files(resume_rows, eps.source.blobs)
    suffix = move_blobs.machine_suffix() if direction == MERGE_INTO_REMOTE else None
    copies = move_blobs.plan_copies(
        pdfs + resumes, eps.source.blobs, eps.target.blobs, suffix=suffix
    )
    return copies, missing_pdfs, missing_resumes


def _extras_in_target(expected: Rows, actual: Rows) -> int:
    wanted = move_data.digests(expected)
    return sum(
        1
        for table, found in move_data.digests(actual).items()
        for key in found
        if key not in wanted[table]
    )


def _refuse_foreign_remote(rows: Rows, target_rows: Rows) -> None:
    """`--to remote` copies into an empty remote, or one that already equals the source."""
    if not move_data.has_data(target_rows):
        return
    wanted = move_data.digests(rows)
    if move_data.not_in_target(wanted, move_data.digests(target_rows)) or _extras_in_target(
        rows, target_rows
    ):
        raise MigrationDataError(
            f"the remote already holds data that differs from this machine's; {_MERGE_USE}"
        )


def _counts(rows: Rows) -> dict[str, int]:
    return {table: len(items) for table, items in rows.items()}


def _fingerprint(parts: list) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _file_facts(copies: list[BlobCopy]) -> dict:
    return {
        "to_upload": sum(1 for c in copies if c.action == move_blobs.UPLOAD),
        "already_there": sum(1 for c in copies if c.action == move_blobs.PRESENT),
        "renamed": [
            {"from": c.source_key, "to": c.final_key} for c in copies if c.final_key != c.source_key
        ],
    }


def _actions(
    revision: str | None,
    *,
    copy: bool,
    set_mode: str | None,
    replace_ledger: bool,
    merge: MergeSet | None,
) -> tuple[str, ...]:
    actions = []
    if replace_ledger:
        actions.append("move the current ledger.db aside (kept as ledger.db.replaced-<time>)")
    if schema := _schema_action(revision):
        actions.append(schema)
    if copy:
        actions.append("upload the files that are not in the target yet, checking each SHA-256")
        actions.append("write the rows in one transaction and check each one (SHA-256)")
    if merge is not None:
        actions.append("rebuild the profile index and compiled profile from the merged stories")
    if set_mode:
        actions.append(f"set CALLBACK_STORAGE={set_mode} in env.json")
    return tuple(actions)


def _facts(draft: Draft) -> dict:
    merge = draft.merge
    moved = merge.renumbered if merge else ()
    return {
        "source": draft.endpoints.source.where,
        "target": draft.endpoints.target.where,
        "target_schema": {"current": draft.revision, "latest": _head()},
        "rows_to_write": _counts(draft.write.rows),
        "files": _file_facts(draft.copies),
        "missing_pdfs": draft.missing_pdfs,
        "missing_resumes": draft.missing_resumes,
        "renumbered_stories": [{"label": a, "from": b, "to": c} for a, b, c in moved],
        "kept_remote": list(merge.kept) if merge else [],
        "notes": draft.notes,
    }


def _plan(direction: str, draft: Draft, actions: tuple[str, ...]) -> MovePlan:
    parts = [
        direction,
        actions,
        move_data.fingerprint(draft.write.rows),
        [(c.source_key, c.final_key, c.sha256, c.action) for c in draft.copies],
        draft.missing_pdfs,
        draft.missing_resumes,
        draft.merge.job_updates if draft.merge else {},
    ]
    return MovePlan(direction, actions, _facts(draft), _fingerprint(parts))


def _schema_only(direction: str, eps: Endpoints, revision: str | None) -> Prepared:
    """The remote is already in use: upgrade its schema, move no data."""
    note = (
        "The remote already holds data and this machine already uses it, so only its schema "
        f"is upgraded; {_MERGE_USE}."
    )
    draft = Draft(
        eps, revision, WriteSet(move_data.empty_rows(), update=True), [], None, [], [], [note]
    )
    actions = _actions(revision, copy=False, set_mode=None, replace_ledger=False, merge=None)
    return Prepared(direction, draft, False, None, False, _plan(direction, draft, actions))


def _rows_for(
    direction: str, source_rows: Rows, target_rows: Rows
) -> tuple[Rows, MergeSet | None, bool]:
    """(rows to consider, the merge set, update). Merging adds only what the remote lacks."""
    if direction != MERGE_INTO_REMOTE:
        return source_rows, None, True
    merge = build_merge(source_rows, target_rows)
    return merge.rows, merge, False


def prepare(direction: str, eps: Endpoints) -> Prepared:
    """Read both sides and work out the whole move without writing anything."""
    target_rows, revision = _read_target(direction, eps.target)
    if direction == TO_REMOTE and storage_factory.remote_mode() and move_data.has_data(target_rows):
        return _schema_only(direction, eps, revision)
    _require_local_ready(direction)
    if direction == TO_LOCAL:
        _require_remote_head(eps.source)
    source_rows = move_data.read_rows(eps.source.engine)
    rows, merge, update = _rows_for(direction, source_rows, target_rows)
    copies, pdfs, resumes = _plan_copies(direction, eps, rows["runs"], rows["resume"])
    final = _apply_keys(rows, copies, to_local=direction == TO_LOCAL, target=eps.target.blobs)
    if direction == TO_REMOTE:
        _refuse_foreign_remote(final, target_rows)
    notes = [_MERGE_BACKUP_NOTE] if merge else []
    draft = Draft(eps, revision, WriteSet(final, update), copies, merge, pdfs, resumes, notes)
    set_mode = _mode_to_set(direction)
    replace = direction == TO_LOCAL and paths.ledger_path().is_file()
    actions = _actions(revision, copy=True, set_mode=set_mode, replace_ledger=replace, merge=merge)
    return Prepared(direction, draft, True, set_mode, replace, _plan(direction, draft, actions))


def _mode_to_set(direction: str) -> str | None:
    if direction in (TO_REMOTE, MERGE_INTO_REMOTE) and not storage_factory.remote_mode():
        return "remote"
    return "local" if direction == TO_LOCAL else None


def _noop_plan(direction: str, note: str) -> MovePlan:
    facts = {"notes": [note]}
    return MovePlan(direction, (), facts, _fingerprint([direction, note]))


def already_local(direction: str) -> bool:
    return direction == TO_LOCAL and not storage_factory.remote_mode()


def make_plan(direction: str, endpoints: Endpoints | None = None) -> MovePlan:
    """The plan for a move, written to nowhere. Raises before any write on a problem."""
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be one of {list(DIRECTIONS)}, got {direction!r}")
    if already_local(direction):
        return _noop_plan(direction, "Storage is already local, so there is nothing to move.")
    with _open(direction, endpoints) as eps:
        return prepare(direction, eps).plan


def _stamp(now: datetime) -> str:
    return now.strftime("%Y%m%dT%H%M%SZ")


def _move_ledger_aside(now: datetime) -> None:
    """Keep the old ledger.db (and its WAL files) next to the new one, never delete it."""
    for suffix in ("", "-wal", "-shm"):
        old = Path(f"{paths.ledger_path()}{suffix}")
        if old.exists():
            old.rename(old.with_name(f"{old.name}.replaced-{_stamp(now)}"))


def _write_rows(engine: Engine, prepared: Prepared, now: datetime) -> None:
    """All rows, the job fills, and the data stamp in one transaction that also verifies."""
    merge = prepared.draft.merge
    fills = merge.job_updates if merge else {}
    try:
        with engine.begin() as conn:
            move_data.write_all(conn, prepared.draft.write)
            for key, fill in fills.items():
                conn.execute(update(jobs).where(jobs.c.job_key == key).values(**fill))
            if prepared.direction != MERGE_INTO_REMOTE:
                profile_copy.write_stamp(conn, now.isoformat())
            move_data.verify_target(conn, prepared.draft.write.rows)
    except SQLAlchemyError as exc:
        raise storage_error(exc) from exc


def _rebuild(prepared: Prepared, rebuild: Rebuild | None) -> None:
    merge = prepared.draft.merge
    if merge is None:
        return
    if rebuild is None:
        raise ValueError("a merge needs a `rebuild` function for the derived profile pages")
    target = prepared.draft.endpoints.target
    profile = SqlProfile(target.engine, target.blobs)
    for label in merge.labels:
        rebuild(profile, label)


def _report(prepared: Prepared, backup: Path | None, revision: str | None) -> MoveReport:
    draft = prepared.draft
    merge = draft.merge
    return MoveReport(
        changed=True,
        direction=prepared.direction,
        backup_path=str(backup) if backup else None,
        schema_revision=revision,
        copied=_counts(draft.write.rows) if prepared.copy else {},
        files=_file_facts(draft.copies),
        missing_pdfs=prepared.plan.facts["missing_pdfs"],
        missing_resumes=prepared.plan.facts["missing_resumes"],
        renumbered_stories=prepared.plan.facts["renumbered_stories"],
        kept_remote=list(merge.kept) if merge else [],
        storage_mode_set=prepared.set_mode,
    )


_MOVE_RECOVERY = (
    "The run is safe to repeat: fix the cause, then run the same command again; the target "
    "keeps what was copied and nothing was deleted from the source."
)


def _move_aside(now: datetime, progress: migrate.Progress) -> None:
    progress.run("moved ledger.db aside", _move_ledger_aside, now)
    progress.hints.append(
        f"The previous ledger is kept as ledger.db.replaced-{_stamp(now)} in {paths.data_dir()}. "
        "To undo, delete the new ledger.db and rename that file back to ledger.db"
    )


def _apply_steps(
    prepared: Prepared, now: datetime, rebuild: Rebuild | None, progress: migrate.Progress
) -> MoveReport:
    eps = prepared.draft.endpoints
    log(
        "INFO",
        {
            "event": "migrate_plan",
            "plan_hash": prepared.plan.plan_hash,
            "direction": prepared.direction,
            "target": eps.target.where,
        },
    )
    backup = migrate.write_backup(migrate.Plan(migrate.detect(), ("move",)), now)
    progress.backup = backup
    log("INFO", {"event": "migrate_backup", "path": str(backup) if backup else None})
    if backup:
        progress.done.append("wrote the backup tarball")
    if prepared.replace_ledger:
        _move_aside(now, progress)
    revision = progress.run("upgraded the target schema", migrate.upgrade_engine, eps.target.engine)
    if prepared.copy:
        log("INFO", {"event": "migrate_apply", "actions": prepared.plan.actions})
        progress.run(
            "copied the files",
            move_blobs.execute_copies,
            prepared.draft.copies,
            eps.source.blobs,
            eps.target.blobs,
        )
        progress.run(
            "wrote the rows", _write_rows, eps.target.engine, prepared, now, rolls_back=True
        )
        progress.run("rebuilt the derived profile pages", _rebuild, prepared, rebuild)
    if prepared.set_mode:
        progress.run(
            f"set CALLBACK_STORAGE={prepared.set_mode}",
            remote_config.set_storage_mode,
            prepared.set_mode,
        )
    log(
        "INFO",
        {"event": "migrate_done", "direction": prepared.direction, "schema_revision": revision},
    )
    return _report(prepared, backup, revision)


def _apply(prepared: Prepared, now: datetime, rebuild: Rebuild | None) -> MoveReport:
    progress = migrate.Progress(recovery=_MOVE_RECOVERY)
    try:
        return _apply_steps(prepared, now, rebuild, progress)
    except migrate.MIGRATION_ERRORS as exc:
        if (incomplete := progress.failure(exc)) is None:
            raise
        raise incomplete from exc


def _unchanged(plan: MovePlan) -> MoveReport:
    return MoveReport(False, plan.direction, None, None, {}, {}, [], [], [], [], None)


def run(
    plan: MovePlan,
    endpoints: Endpoints | None = None,
    now: datetime | None = None,
    rebuild: Rebuild | None = None,
) -> MoveReport:
    """Carry out `plan`, after checking the data still matches it (else `plan_changed`)."""
    if not plan.actions:
        return _unchanged(plan)
    with _open(plan.direction, endpoints) as eps:
        prepared = prepare(plan.direction, eps)
        if prepared.plan.plan_hash != plan.plan_hash:
            raise migrate.MigrationConfirmError("plan_changed")
        return _apply(prepared, now or datetime.now(UTC), rebuild)

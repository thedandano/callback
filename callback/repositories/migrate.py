"""Explicit storage migration: detect, plan, back up, upgrade, copy, verify, retire, report.

Shared by `callback migrate` and the `migrate_storage` MCP tool. Nothing here runs on a tool
call: only the user (CLI) or the host agent after the user confirmed (tool) starts a migration.
Detection opens its own read-only connection, so a dry run writes nothing.

Order: back up, move legacy stories onto pages, upgrade the schema to head, copy the profile
files into the database (verified by count and SHA-256, then stamped, in one transaction), and
retire the files by renaming them. Once `profile_migrated_at` is set the files are never
copied again: only a leftover retire step is planned.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import tarfile
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from callback.config import paths
from callback.config.logging import log
from callback.repositories import profile_copy, resumes, story_migration
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.ledger_sql import storage_error
from callback.repositories.ledger_schema import sqlite_engine
from callback.repositories.ports import StorageError, StorageSchemaNewer, StorageUnavailable
from callback.repositories.profile_copy import MigrationDataError

BASELINE_REVISION = "0001"
CONFIRM_TOKEN_TTL_S = 600
_MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_LEGACY_PROFILE_NAMES = (
    "profile-wiki",
    "compiled_profile.json",
    "accomplishments.json",
    "preferences.json",
    "inputs",
)
_PLAN_NOTE = (
    "Your profile files are copied into the database and checked (count and SHA-256), then "
    "renamed to <name>.migrated-<time>. A backup is written first; resumes stay in inputs/."
)
_UNDO = (
    "Restore the backup tarball over the data folder and delete the *.migrated-* items "
    "(or rename them back) to undo."
)


class MigrationConfirmError(Exception):
    """The confirm token is missing, unknown, expired, or no longer matches the plan."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class MigrationBackupError(Exception):
    """The backup tarball could not be written or did not verify; nothing was changed."""


class MigrationIncomplete(StorageError):  # noqa: N818 - says what state the run was left in
    """A step failed after earlier steps had changed something; the message says what and how
    to recover, so nobody is told "nothing was changed" when something was."""


MIGRATION_ERRORS = (StorageError, MigrationBackupError, OSError)
_RECOVERY = (
    "The run is safe to repeat: fix the cause, then run the same command again. To undo "
    "everything, restore the backup tarball over the data folder."
)


@dataclass
class Progress:
    """What a run has done so far, so a failure can report it accurately."""

    recovery: str = _RECOVERY
    backup: Path | None = None
    done: list[str] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    _current: tuple[str, bool] = ("", False)

    def run[T](self, what: str, fn: Callable[..., T], *args: object, rolls_back: bool = False) -> T:
        """Run one step; it counts as done only once it returns. `rolls_back` marks a step that
        runs in one transaction, so a failure inside it keeps none of its data."""
        self._current = (what, rolls_back)
        result = fn(*args)
        self.done.append(what)
        return result

    def failure(self, exc: Exception) -> MigrationIncomplete | None:
        """The error to raise instead of `exc`, or None when nothing had been changed yet."""
        if not self.done:
            return None
        what, rolls_back = self._current
        failed = f"Failed while: {what}"
        if rolls_back:
            failed += " (rolled back: none of that step's data was kept)"
        parts = [
            f"{exc}.",
            f"{failed}.",
            f"Done and kept: {'; '.join(self.done)}.",
            f"Backup: {self.backup or 'none was written (there was nothing to back up)'}.",
            *(f"{hint}." for hint in self.hints),
            self.recovery,
        ]
        return MigrationIncomplete(" ".join(parts))


def describe_failure(exc: Exception) -> str:
    """The text for a failed run: an incomplete run explains itself, any other error happened
    before the run changed anything."""
    return str(exc) if isinstance(exc, MigrationIncomplete) else f"{exc}; nothing was changed"


@dataclass(frozen=True)
class Detection:
    ledger_present: bool
    tables_present: bool
    schema_revision: str | None
    head_revision: str
    profile_migrated_at: str | None
    legacy_files: tuple[tuple[str, int], ...]  # (path relative to data_dir, size in bytes)
    retirable: tuple[str, ...] = ()  # legacy profile items still waiting to be renamed
    skipped: tuple[str, ...] = ()  # wiki files that are not pages and are not copied

    @property
    def pending(self) -> bool:
        """True while the schema is behind, the profile is not copied, or a retire is left."""
        return (
            self.schema_revision != self.head_revision
            or self.profile_migrated_at is None
            or bool(self.retirable)
        )


@dataclass(frozen=True)
class Plan:
    detection: Detection
    actions: tuple[str, ...]

    @property
    def plan_hash(self) -> str:
        """Changes when the layout, the schema revision or any legacy file changes."""
        d = self.detection
        payload = json.dumps(
            [
                d.ledger_present,
                d.tables_present,
                d.schema_revision,
                d.head_revision,
                d.profile_migrated_at,
                d.legacy_files,
                d.retirable,
                d.skipped,
                self.actions,
            ]
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    def to_dict(self) -> dict:
        d = self.detection
        return {
            "ledger_present": d.ledger_present,
            "schema_revision": d.schema_revision,
            "head_revision": d.head_revision,
            "profile_migrated_at": d.profile_migrated_at,
            "legacy_file_count": len(d.legacy_files),
            "actions": list(self.actions),
            "skipped_files": list(d.skipped),
            "backup_dir": str(backups_dir()),
            "plan_hash": self.plan_hash,
            "note": _PLAN_NOTE,
        }


@dataclass(frozen=True)
class Report:
    changed: bool
    backup_path: str | None
    schema_revision: str | None
    actions: tuple[str, ...]
    backed_up_files: int
    copied: dict[str, int] | None = None
    stories_moved: int = 0
    retired: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {
            "changed": self.changed,
            "backup_path": self.backup_path,
            "schema_revision": self.schema_revision,
            "actions": list(self.actions),
            "backed_up_files": self.backed_up_files,
            "copied": self.copied or {},
            "stories_moved": self.stories_moved,
            "retired": list(self.retired),
            "undo": _UNDO if self.changed else None,
            "note": _PLAN_NOTE,
        }


class ConfirmTokens:
    """One-time tokens bound to a plan hash. In memory: a restart invalidates them."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._issued: dict[str, tuple[str, float]] = {}

    def issue(self, plan_hash: str) -> str:
        token = secrets.token_urlsafe(16)
        self._issued[token] = (plan_hash, self._clock() + CONFIRM_TOKEN_TTL_S)
        return token

    def consume(self, token: str | None, plan_hash: str) -> None:
        """Burn the token, then raise `MigrationConfirmError` unless it was valid for this plan."""
        if not token:
            raise MigrationConfirmError("no_token")
        if (entry := self._issued.pop(token, None)) is None:
            raise MigrationConfirmError("unknown_token")
        issued_hash, expires_at = entry
        if self._clock() > expires_at:
            raise MigrationConfirmError("expired")
        if issued_hash != plan_hash:
            raise MigrationConfirmError("plan_changed")


tokens = ConfirmTokens()


def backups_dir() -> Path:
    return paths.data_dir() / "backups"


def _script_directory() -> ScriptDirectory:
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS_DIR))
    return ScriptDirectory.from_config(config)


def head_revision() -> str:
    return _script_directory().get_current_head() or BASELINE_REVISION


def _known_revisions() -> set[str]:
    return {script.revision for script in _script_directory().walk_revisions()}


def _tables(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def _read_stamps(path: Path) -> tuple[bool, str | None, str | None]:
    """Return (tables present, schema revision, profile_migrated_at) from a read-only open."""
    try:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        raise StorageUnavailable(f"cannot read {path} to detect the schema: {exc}") from exc
    try:
        tables = _tables(conn)
        revision = None
        if "alembic_version" in tables:
            row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
            revision = row[0] if row else None
        migrated_at = None
        if "storage_meta" in tables:
            row = conn.execute(
                "SELECT value FROM storage_meta WHERE key = 'profile_migrated_at'"
            ).fetchone()
            migrated_at = row[0] if row else None
    except sqlite3.Error as exc:
        raise StorageUnavailable(f"cannot read {path} to detect the schema: {exc}") from exc
    finally:
        conn.close()
    return "jobs" in tables, revision, migrated_at


def _legacy_files() -> tuple[tuple[str, int], ...]:
    root = paths.data_dir()
    found = []
    for name in _LEGACY_PROFILE_NAMES:
        target = root / name
        candidates = [target] if target.is_file() else sorted(target.rglob("*"))
        found += [(str(p.relative_to(root)), p.stat().st_size) for p in candidates if p.is_file()]
    return tuple(sorted(found))


def refuse_newer_schema(revision: str | None, where: str) -> None:
    """Raise `StorageSchemaNewer` when `revision` is one this callback does not know."""
    if revision is not None and revision not in _known_revisions():
        raise StorageSchemaNewer(
            f"{where} was migrated to schema {revision} by a newer callback "
            f"(this one knows up to {head_revision()}). Upgrade callback on this machine."
        )


def read_remote_revision(engine: Engine) -> str | None:
    """The Alembic revision stamped in a remote database, or None when it has none.

    Raises `StorageUnavailable` when the server cannot be reached.
    """
    try:
        with engine.connect() as conn:
            if not inspect(conn).has_table("alembic_version"):
                return None
            return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()
    except SQLAlchemyError as exc:
        raise storage_error(exc) from exc


def upgrade_engine(engine: Engine) -> str:
    """Create or upgrade the schema on any engine (Postgres or SQLite) to head; return head.

    A database that has the baseline tables but no revision is stamped 0001 first, as locally.
    Raises `StorageSchemaNewer` for a revision this callback does not know.
    """
    revision = read_remote_revision(engine)
    refuse_newer_schema(revision, "the target database")
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS_DIR))
    config.attributes["engine"] = engine
    try:
        if revision is None and inspect(engine).has_table("jobs"):
            command.stamp(config, BASELINE_REVISION)
        command.upgrade(config, "head")
    except SQLAlchemyError as exc:
        raise storage_error(exc) from exc
    return head_revision()


def detect() -> Detection:
    """Read the layout and schema stamp. Writes nothing; raises `StorageSchemaNewer` if too new."""
    ledger = paths.ledger_path()
    present = ledger.is_file()
    tables_present, revision, migrated_at = _read_stamps(ledger) if present else (False, None, None)
    refuse_newer_schema(revision, str(ledger))
    return Detection(
        ledger_present=present,
        tables_present=tables_present,
        schema_revision=revision,
        head_revision=head_revision(),
        profile_migrated_at=migrated_at,
        legacy_files=_legacy_files(),
        retirable=tuple(p.name for p in profile_copy.retirable_paths()),
        skipped=profile_copy.skipped_wiki_files(),
    )


def profile_migrated_at() -> str | None:
    """The `profile_migrated_at` stamp, or None. Reads read-only; raises `StorageUnavailable`."""
    ledger = paths.ledger_path()
    return _read_stamps(ledger)[2] if ledger.is_file() else None


def profile_is_migrated() -> bool:
    """True once the profile lives in the database or its legacy files were retired."""
    return profile_copy.migrated_marker_present() or profile_migrated_at() is not None


def _schema_action(detection: Detection) -> str:
    if detection.schema_revision is not None:
        return f"upgrade schema {detection.schema_revision} to {detection.head_revision}"
    if detection.tables_present:
        return (
            f"stamp schema revision {BASELINE_REVISION} on the existing ledger, "
            f"then upgrade it to {detection.head_revision}"
        )
    return f"create the schema up to revision {detection.head_revision}"


def _plan_actions(detection: Detection) -> tuple[str, ...]:
    actions = []
    if detection.schema_revision != detection.head_revision:
        actions.append(_schema_action(detection))
    if detection.profile_migrated_at is None:
        count = len([name for name, _ in detection.legacy_files if not name.startswith("inputs/")])
        actions.append("move any stories still in accomplishments.json onto wiki pages")
        actions.append(f"copy {count} profile file(s) and the resume list into the database")
        actions.append("check the copy (count and SHA-256), then record profile_migrated_at")
    if detection.retirable:
        actions.append(f"rename {', '.join(detection.retirable)} to <name>.migrated-<time>")
    return tuple(actions)


def make_plan() -> Plan:
    detection = detect()
    return Plan(detection, _plan_actions(detection) if detection.pending else ())


def _backup_names(plan: Plan) -> list[str]:
    names = [name for name, _ in plan.detection.legacy_files]
    return (["ledger.db"] if plan.detection.ledger_present else []) + names


def write_backup(plan: Plan, now: datetime | None = None) -> Path | None:
    """Tar `ledger.db` (a consistent snapshot) and every legacy file; verify every name landed."""
    names = _backup_names(plan)
    if not names:
        return None
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    target = backups_dir() / f"pre-migrate-{stamp}.tar.gz"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _write_tarball(plan, target)
        target.chmod(0o600)  # the tarball holds resume text and the whole ledger
        with tarfile.open(target, "r:gz") as tar:
            stored = set(tar.getnames())
    except (OSError, sqlite3.Error, tarfile.TarError) as exc:
        raise MigrationBackupError(f"backup to {target} failed: {exc}") from exc
    if missing := set(names) - stored:
        raise MigrationBackupError(f"backup {target} is missing {sorted(missing)}")
    return target


def _write_tarball(plan: Plan, target: Path) -> None:
    with tempfile.TemporaryDirectory() as scratch, tarfile.open(target, "w:gz") as tar:
        if plan.detection.ledger_present:
            snapshot = Path(scratch) / "ledger.db"
            source = sqlite3.connect(f"file:{paths.ledger_path()}?mode=ro", uri=True)
            copy = sqlite3.connect(snapshot)
            try:
                source.backup(copy)
            finally:
                copy.close()
                source.close()
            tar.add(snapshot, arcname="ledger.db")
        for name, _ in plan.detection.legacy_files:
            tar.add(paths.data_dir() / name, arcname=name)


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(_MIGRATIONS_DIR))
    url = f"sqlite:///{paths.ledger_path()}".replace("%", "%%")
    config.set_main_option("sqlalchemy.url", url)
    return config


def _apply_schema(detection: Detection) -> None:
    paths.ledger_path().parent.mkdir(parents=True, exist_ok=True)
    config = _alembic_config()
    try:
        if detection.schema_revision is None and detection.tables_present:
            command.stamp(config, BASELINE_REVISION)
        command.upgrade(config, "head")
    except SQLAlchemyError as exc:
        raise StorageUnavailable(f"schema change on {paths.ledger_path()} failed: {exc}") from exc


def _move_legacy_stories() -> int:
    """Step of D3: move stories still in accomplishments.json onto pages (needs a resume)."""
    labels = resumes.list_resumes()
    try:
        return story_migration.migrate_legacy_stories(labels[0]) if labels else 0
    except json.JSONDecodeError as exc:
        raise MigrationDataError(f"accomplishments.json is not valid JSON: {exc}") from exc


def _upgrade_schema(detection: Detection, backup: Path | None) -> Detection:
    log("INFO", {"event": "migrate_apply", "actions": _plan_actions(detection)})
    _apply_schema(detection)
    after = detect()
    if after.schema_revision != after.head_revision:
        raise StorageUnavailable(
            f"migration did not reach {after.head_revision}; the schema is at "
            f"{after.schema_revision}. Restore {backup} if anything looks wrong."
        )
    return after


def _copy_profile(source: profile_copy.LegacyProfile, stamped_at: str) -> dict[str, int]:
    engine = sqlite_engine(paths.ledger_path())
    try:
        profile_copy.copy_and_verify(engine, source, LocalBlobs(), stamped_at)
    finally:
        engine.dispose()
    return source.counts()


def _run_steps(plan: Plan, moment: datetime, progress: Progress) -> Report:
    log("INFO", {"event": "migrate_plan", "plan_hash": plan.plan_hash, "actions": plan.actions})
    backup = write_backup(plan, moment)
    progress.backup = backup
    log("INFO", {"event": "migrate_backup", "path": str(backup) if backup else None})
    if backup:
        progress.done.append("wrote the backup tarball")
    copying = plan.detection.profile_migrated_at is None
    stories = 0
    if copying:
        stories = progress.run("moved legacy stories onto pages", _move_legacy_stories)
    source = profile_copy.read_legacy_profile() if copying else None
    after = progress.run("upgraded the schema", _upgrade_schema, plan.detection, backup)
    copied = None
    if source:
        copied = progress.run(
            "copied the profile into the database",
            _copy_profile,
            source,
            moment.isoformat(),
            rolls_back=True,
        )
    stamp = moment.strftime("%Y%m%dT%H%M%SZ")
    retired = progress.run("renamed the legacy files", profile_copy.retire_legacy_files, stamp)
    log("INFO", {"event": "migrate_done", "schema_revision": after.schema_revision})
    return Report(
        True,
        str(backup) if backup else None,
        after.schema_revision,
        plan.actions,
        len(_backup_names(plan)),
        copied,
        stories,
        retired,
    )


def run_migration(plan: Plan, now: datetime | None = None) -> Report:
    """Back up, move stories, upgrade, copy and verify, retire the files, and report.

    Aborts before any change when the backup fails or a legacy file cannot be read faithfully.
    A mismatch in the copy rolls the data back and sets no stamp, so the run can be repeated.
    A failure after something changed raises `MigrationIncomplete` naming what was done, what
    was rolled back, the backup path and the recovery step.
    """
    if not plan.actions:
        return Report(False, None, plan.detection.schema_revision, (), 0)
    progress = Progress()
    try:
        return _run_steps(plan, now or datetime.now(UTC), progress)
    except MIGRATION_ERRORS as exc:
        if (incomplete := progress.failure(exc)) is None:
            raise
        raise incomplete from exc


def list_backups() -> list[str]:
    folder = backups_dir()
    return sorted(str(p) for p in folder.glob("pre-migrate-*.tar.gz")) if folder.is_dir() else []

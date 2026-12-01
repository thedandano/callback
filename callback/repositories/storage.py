"""Composition root: the one place that picks a store for each port.

`get_storage()` is cached like `get_apply_graph()`; tests clear it in `tests/conftest.py`.
Each port has its own builder so a later milestone changes only the builder it owns.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

from sqlalchemy import Engine

from callback.config import paths, settings
from callback.models.envelope import Notice
from callback.repositories import migrate
from callback.repositories.accomplishments import AccomplishmentsStore
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.blob_s3 import S3Blobs
from callback.repositories.adapters.ledger_sql import SqlLedger
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.legacy_files import LegacyFileProfile, refuse_if_migrated
from callback.repositories.adapters.sql import SqliteProfile, SqlProfile
from callback.repositories.pg_engine import build_postgres_engine, redacted_target
from callback.repositories.ports import (
    BlobStore,
    LedgerRepo,
    ProfileRepo,
    StorageConfigUnsafe,
    StorageMigratedRestart,
    StorageNotConfigured,
)

logger = logging.getLogger(__name__)
_warned_legacy_stories = False

STORAGE_ENV = "CALLBACK_STORAGE"
DATABASE_URL_ENV = "CALLBACK_DATABASE_URL"
_REMOTE_COMMAND = "callback config storage remote"
REMOTE_STAMP_TTL_S = 60.0
_REQUIRED_REMOTE_ENV = (
    DATABASE_URL_ENV,
    "CALLBACK_BLOB_BUCKET",
    "CALLBACK_S3_ACCESS_KEY_ID",
    "CALLBACK_S3_SECRET_ACCESS_KEY",
)


@dataclass(frozen=True)
class Storage:
    profile: ProfileRepo
    ledger: LedgerRepo
    blobs: BlobStore
    mode: str = "local"  # the mode this process started with

    def notices(self) -> list[Notice]:
        """Notices for the host to relay to the user.

        Raises `StorageMigratedRestart` when this process still holds the file adapter after
        `callback migrate` moved the profile into the database (review B4), or when
        `callback migrate --to ...` switched `CALLBACK_STORAGE` after this process started.
        """
        refuse_if_mode_switched(self.mode)
        if isinstance(self.profile, LegacyFileProfile):
            refuse_if_migrated()
        return notices()


@dataclass(frozen=True)
class RemoteSettings:
    database_url: str
    bucket: str
    prefix: str
    endpoint_url: str | None
    access_key_id: str
    secret_access_key: str


def remote_mode() -> bool:
    """True when `CALLBACK_STORAGE=remote`. Read on every call, never at import."""
    mode = os.environ.get(STORAGE_ENV, "local").strip().lower() or "local"
    if mode not in ("local", "remote"):
        raise StorageNotConfigured(
            f"{STORAGE_ENV} must be 'local' or 'remote', got {mode!r}; "
            f"run `callback config storage local` or `{_REMOTE_COMMAND}`"
        )
    return mode == "remote"


def remote_settings() -> RemoteSettings:
    """The remote settings from the environment (env.json is loaded into it at startup).

    Raises `StorageConfigUnsafe` when env.json can be read by other users, and
    `StorageNotConfigured` (naming the missing variables, never a value) when one is absent.
    """
    if not settings.env_file_is_private():
        raise StorageConfigUnsafe(
            f"{paths.env_file()} can be read by other users and holds the remote storage "
            f"credentials. Run `chmod 600 {paths.env_file()}` (or `{_REMOTE_COMMAND}` again), "
            "then restart callback. Remote mode stays off until then."
        )
    env = os.environ
    if missing := [name for name in _REQUIRED_REMOTE_ENV if not env.get(name, "").strip()]:
        raise StorageNotConfigured(
            f"remote storage needs {', '.join(missing)}; run `{_REMOTE_COMMAND}`"
        )
    prefix = env.get("CALLBACK_BLOB_PREFIX", "").strip().strip("/")
    return RemoteSettings(
        database_url=env[DATABASE_URL_ENV].strip(),
        bucket=env["CALLBACK_BLOB_BUCKET"].strip(),
        prefix=f"{prefix}/" if prefix else "",
        endpoint_url=env.get("CALLBACK_S3_ENDPOINT", "").strip() or None,
        access_key_id=env["CALLBACK_S3_ACCESS_KEY_ID"].strip(),
        secret_access_key=env["CALLBACK_S3_SECRET_ACCESS_KEY"].strip(),
    )


@lru_cache(maxsize=2)
def remote_engine(database_url: str) -> Engine:
    """One engine (and connection pool) per database URL for the life of the process."""
    return build_postgres_engine(database_url)


def build_profile(blobs: BlobStore | None = None) -> ProfileRepo:
    """Remote: SQL on Postgres. Local: the database profile once `profile_migrated_at` is set,
    else the legacy files."""
    if remote_mode():
        return SqlProfile(remote_engine(remote_settings().database_url), blobs or build_blobs())
    if migrate.profile_migrated_at() is not None:
        return SqliteProfile(blobs or build_blobs())
    return LegacyFileProfile()


def build_ledger() -> LedgerRepo:
    if remote_mode():
        return SqlLedger(remote_engine(remote_settings().database_url))
    return SqliteLedger()


def build_blobs() -> BlobStore:
    if not remote_mode():
        return LocalBlobs()
    found = remote_settings()
    return S3Blobs(
        found.bucket,
        access_key_id=found.access_key_id,
        secret_access_key=found.secret_access_key,
        prefix=found.prefix,
        endpoint_url=found.endpoint_url,
    )


def storage_mode_label() -> str:
    """`remote` or `local`: a fixed word, safe as a trace decision label (never a URL or key)."""
    return "remote" if remote_mode() else "local"


def ledger_location() -> str:
    """Where the ledger lives, safe to put in a reply or a log: a file path locally, and in
    remote mode `postgresql://host/db` with no user, password, port or query."""
    if remote_mode():
        return redacted_target(remote_settings().database_url)
    return str(paths.ledger_path())


def _legacy_story_notice() -> list[Notice]:
    """A notice when stories still sit in accomplishments.json (tools never move them: D3)."""
    global _warned_legacy_stories
    try:
        count = len(AccomplishmentsStore().legacy_stories())
    except json.JSONDecodeError as exc:
        logger.warning(
            "accomplishments.json is not valid JSON, so legacy stories were not counted: %s", exc
        )
        return []
    if not count:
        return []
    if not _warned_legacy_stories:
        _warned_legacy_stories = True
        logger.warning(
            "%d story(ies) wait in accomplishments.json; run `callback migrate` to move them", count
        )
    return [
        Notice(
            code="legacy_stories_pending",
            message=(
                f"{count} story(ies) still sit in accomplishments.json and are not visible to "
                "tailoring until `callback migrate` moves them. Tell the user."
            ),
            user_action="callback migrate --dry-run",
        )
    ]


_remote_revisions: dict[str, tuple[float, str | None]] = {}
_now: Callable[[], float] = time.monotonic  # tests swap the clock


def _remote_revision(database_url: str) -> str | None:
    """The remote schema revision, looked up at most once per `REMOTE_STAMP_TTL_S`.

    A failed lookup raises and is not cached, so the next call tries again.
    """
    cached = _remote_revisions.get(database_url)
    if cached is not None and _now() - cached[0] < REMOTE_STAMP_TTL_S:
        return cached[1]
    revision = migrate.read_remote_revision(remote_engine(database_url))
    _remote_revisions[database_url] = (_now(), revision)
    return revision


def _remote_notices() -> list[Notice]:
    """Raises `StorageSchemaNewer` when the remote database is ahead of this callback."""
    revision = _remote_revision(remote_settings().database_url)
    migrate.refuse_newer_schema(revision, "the remote database")
    if revision == migrate.head_revision():
        return []
    return [
        Notice(
            code="storage_migration_required",
            message=(
                "The remote database schema is older than this callback "
                f"(at {revision or 'no revision'}, latest {migrate.head_revision()}). Reads "
                "still work. Tell the user to upgrade it."
            ),
            user_action="callback migrate --to remote --dry-run",
            severity="action_required",
        )
    ]


def notices() -> list[Notice]:
    """Re-read the migration stamp on every call: `callback migrate` can run while a server lives.

    Local: one read-only row read. Remote: the same check, cached for 60 s so a tool call never
    waits on a remote round trip every time. Raises `StorageSchemaNewer` when the database was
    migrated by a newer callback.
    """
    if remote_mode():
        return _remote_notices()
    if not migrate.detect().pending:
        return []
    found = [
        Notice(
            code="storage_migration_available",
            message=(
                "A storage migration is available. Tell the user, and offer to run "
                "the migrate_storage tool (dry run first) or `callback migrate`."
            ),
            user_action="callback migrate --dry-run",
        )
    ]
    return found + _legacy_story_notice()


_mode_checks: dict[str, tuple[float, str | None]] = {}


def _settings_file_mode() -> str | None:
    """CALLBACK_STORAGE as env.json holds it now, or None when the file does not say."""
    try:
        return settings.read_env_file().get(STORAGE_ENV, "").strip().lower() or None
    except ValueError as exc:
        logger.warning("settings file unreadable, so a storage switch cannot be detected: %s", exc)
        return None


def forget_mode_checks() -> None:
    """Drop the cached mode reads (this process just wrote CALLBACK_STORAGE itself)."""
    _mode_checks.clear()


def refuse_if_mode_switched(started: str) -> None:
    """Refuse when env.json now names another storage mode than this process started with.

    `callback migrate --to remote|local` rewrites env.json; a server that keeps its cached
    store would go on writing to the old one and the two would diverge. Per machine only.
    Remote mode reads the file at most once per `REMOTE_STAMP_TTL_S`, like the schema stamp.
    """
    cached = _mode_checks.get(started)
    if started == "remote" and cached is not None and _now() - cached[0] < REMOTE_STAMP_TTL_S:
        now_mode = cached[1]
    else:
        now_mode = _settings_file_mode()
        _mode_checks[started] = (_now(), now_mode)
    if now_mode is not None and now_mode != started:
        raise StorageMigratedRestart(
            f"storage was switched from {started} to {now_mode} while this server ran; "
            "restart your MCP host so it uses the new store"
        )


@lru_cache(maxsize=1)
def get_storage() -> Storage:
    blobs = build_blobs()
    return Storage(
        profile=build_profile(blobs),
        ledger=build_ledger(),
        blobs=blobs,
        mode=storage_mode_label(),
    )

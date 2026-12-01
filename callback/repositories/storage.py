"""Composition root: the one place that picks a store for each port.

`get_storage()` is cached like `get_apply_graph()`; tests clear it in `tests/conftest.py`.
Each port has its own builder so a later milestone changes only the builder it owns.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

from callback.models.envelope import Notice
from callback.repositories import migrate
from callback.repositories.adapters.blob_local import LocalBlobs
from callback.repositories.adapters.ledger_sqlite import SqliteLedger
from callback.repositories.adapters.legacy_files import LegacyFileProfile, refuse_if_migrated
from callback.repositories.adapters.sql import SqliteProfile
from callback.repositories.ports import BlobStore, LedgerRepo, ProfileRepo


@dataclass(frozen=True)
class Storage:
    profile: ProfileRepo
    ledger: LedgerRepo
    blobs: BlobStore

    def notices(self) -> list[Notice]:
        """Notices for the host to relay to the user.

        Raises `StorageMigratedRestart` when this process still holds the file adapter after
        `callback migrate` moved the profile into the database (review B4).
        """
        if isinstance(self.profile, LegacyFileProfile):
            refuse_if_migrated()
        return notices()


def build_profile() -> ProfileRepo:
    """The database profile once `profile_migrated_at` is set, else the legacy files."""
    if migrate.profile_migrated_at() is not None:
        return SqliteProfile(build_blobs())
    return LegacyFileProfile()


def build_ledger() -> LedgerRepo:
    return SqliteLedger()


def build_blobs() -> BlobStore:
    return LocalBlobs()


def notices() -> list[Notice]:
    """Re-read the migration stamp on every call: `callback migrate` can run while a server lives.

    Raises `StorageSchemaNewer` when the database was migrated by a newer callback.
    shortcut: local mode only; the remote stamp (cached 60 s) lands with the remote adapter.
    """
    if not migrate.detect().pending:
        return []
    return [
        Notice(
            code="storage_migration_available",
            message=(
                "A storage migration is available. Tell the user, and offer to run "
                "the migrate_storage tool (dry run first) or `callback migrate`."
            ),
            user_action="callback migrate --dry-run",
        )
    ]


@lru_cache(maxsize=1)
def get_storage() -> Storage:
    return Storage(profile=build_profile(), ledger=build_ledger(), blobs=build_blobs())

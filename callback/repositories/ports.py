"""Storage ports: what callers may ask of the profile, ledger and blob stores.

Callers in `tools/`, `graphs/` and `services/` depend on these Protocols (reached through
`repositories.storage.get_storage()`), never on an adapter. No I/O lives here.

Adapters translate driver errors (sqlite3, SQLAlchemy, psycopg, boto3) into the domain errors
below, so a caller catches `StorageError` without knowing which store is behind it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Protocol

from callback.models.ledger import JobFields, JobNameMatch, RecordedPdf, RunRecord, StatusUpdate
from callback.models.preferences import SearchPreferences
from callback.models.profile import CompiledProfile, CreatedStory


class StorageError(Exception):
    """A store could not be read or written."""


class StorageUnavailable(StorageError):  # noqa: N818 - name fixed by the design doc
    """The store cannot be reached right now (a retry may help)."""


class StorageSchemaNewer(StorageError):  # noqa: N818 - name fixed by the design doc
    """The store was migrated by a newer callback; this machine must upgrade."""


class StorageMigratedRestart(StorageError):  # noqa: N818 - name fixed by the design doc
    """The profile moved into the database while this process ran; restart it (review B4)."""


class StorageNotConfigured(StorageError):  # noqa: N818 - name fixed by the design doc
    """Remote storage is on but its settings are missing or invalid."""


class StorageConfigUnsafe(StorageError):  # noqa: N818 - name fixed by the design doc
    """Remote storage is on but the settings file can be read by other users."""


class BlobKeyError(ValueError):
    """A blob key is absolute, escapes its namespace, or names an unknown namespace."""


class ProfileRepo(Protocol):
    """Wiki pages, stories, singleton documents and registered resumes."""

    # Wiki pages, keyed by (resume label, page id such as "experience/story-007.md").
    def write_index(self, resume_label: str, content: str) -> None: ...

    def write_experience_page(self, resume_label: str, slug: str, content: str) -> None: ...

    def write_page(self, resume_label: str, page_id: str, content: str) -> None: ...

    def read_pages(self, resume_label: str, page_ids: list[str]) -> dict[str, str]:
        """{page_id: text}; a missing page is "". Raises WikiPageIdError for an escaping id."""
        ...

    def is_valid_page_id(self, resume_label: str, page_id: str) -> bool: ...

    def migrate_legacy_stories(self, resume_label: str) -> int:
        """Move stories still held in accomplishments.json onto pages (the file store only).

        Returns the number of pages written; a store with no such stories returns 0.
        """
        ...

    # Stories.
    def list_stories(self, resume_label: str) -> tuple[list[CreatedStory], list[str]]:
        """Every readable story in id order, plus one warning per page skipped."""
        ...

    def save_story(self, resume_label: str, story: CreatedStory) -> CreatedStory: ...

    # Singleton documents.
    def save_onboard_text(self, text: str) -> None: ...

    def load_onboard_text(self) -> str: ...

    def save_compiled_profile(self, profile: CompiledProfile) -> None: ...

    def load_compiled_profile(self) -> CompiledProfile:
        """Raises ProfileMissingError when none is stored."""
        ...

    def load_preferences(self) -> SearchPreferences | None: ...

    def save_preferences(self, prefs: SearchPreferences) -> None: ...

    # Registered resumes.
    def replace_resume(self, label: str, path: str) -> str:
        """Register a resume, replacing every other label. Returns where it is stored."""
        ...

    def get_resume(self, label: str) -> str:
        """Raises ResumeNotFoundError when the label is not registered."""
        ...

    def list_resumes(self) -> list[str]: ...


class LedgerRepo(Protocol):
    """Jobs, tailoring runs and status events."""

    def record_run(self, run: RunRecord) -> None: ...

    def record_status(self, update: StatusUpdate) -> bool:
        """True when a new event was stored, False for an exact repeat."""
        ...

    def job_exists(self, job_key: str) -> bool: ...

    def recorded_pdf_path(self, ref: str) -> str | None:
        """The PDF path of a run (`ref` a session_id) or of a job's latest run that has one
        (`ref` a job_key); None when there is none."""
        ...

    def recorded_pdf(self, ref: str) -> RecordedPdf | None:
        """The blob key and path of a run's PDF (`ref` a session_id) or of a job's latest run
        that has either (`ref` a job_key); None when there is none."""
        ...

    def find_job(self, *, url: str | None, company: str | None, title: str | None) -> dict: ...

    def export_jobs(self, *, status_prefix: str | None, since: str | None) -> list[dict]: ...

    def export_events(self, *, status_prefix: str | None, since: str | None) -> list[dict]: ...

    def export_contacts(self, *, status_prefix: str | None, since: str | None) -> list[dict]: ...

    # The one-time importers (`services/ledger_import.py`) work through these.

    def count_jobs(self) -> int: ...

    def record_imported_run_if_absent(self, run: RunRecord) -> bool:
        """Insert an imported run once; False when the session already has a run."""
        ...

    def add_status(
        self, *, job_key: str, status: str, recorded_at: str, note: str | None, source: str
    ) -> bool:
        """True when a new event was stored, False for an exact repeat."""
        ...

    def upsert_job(
        self,
        *,
        url: str | None,
        company: str | None,
        title: str | None,
        seen_at: str,
        salary_range: str | None = None,
    ) -> str:
        """Create or merge a job and return its key."""
        ...

    def fill_job(
        self, job_key: str, *, url: str | None, salary_range: str | None, seen_at: str
    ) -> None:
        """Fill the job's empty url and salary range; pull first_seen earlier if `seen_at` is."""
        ...

    def job_key_by_name(self, company: str, title: str) -> JobNameMatch: ...

    def job_key_for_stored_url(self, url: str) -> str | None: ...

    def job_fields(self, job_key: str) -> JobFields | None: ...

    def has_status_event(
        self, *, job_key: str, status: str, recorded_at: str, source: str, note: str | None
    ) -> bool: ...


class BlobStore(Protocol):
    """Binary files under namespaced keys such as "resumes/primary.pdf"."""

    def local_path(self, key: str) -> AbstractContextManager[Path]:
        """A real local file for `key`, valid inside the block."""
        ...

    def write_target(self, key: str) -> Path:
        """Where to write `key`'s bytes locally (the final path for the local store)."""
        ...

    def commit(self, key: str, path: Path) -> bool:
        """Publish the file at `path` as `key`; True when the store now holds it under `key`
        (already the target, or copied or uploaded), False when it left the file alone."""
        ...

    def put_file(self, key: str, path: Path) -> None: ...

    def exists(self, key: str) -> bool: ...

    def list(self, prefix: str) -> Iterator[str]: ...

    def delete(self, key: str) -> None: ...

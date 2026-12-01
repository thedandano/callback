"""ProfileRepo over SQLAlchemy Core (SQLite or Postgres).

Pages and documents hold the raw text exactly as the old files did, so the bytes round-trip and
the migration's SHA-256 check is honest (review B3). Frontmatter is still parsed on read by the
existing `split_frontmatter`. Resume files live in the `BlobStore`; the `resume` table maps a
label to a blob key.

Each call opens a connection and closes it, like `SqlLedger`. `SqliteProfile` resolves the
ledger path on every call so a test (or env) redirect is honored.
"""

from __future__ import annotations

import json
import logging
import posixpath
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Connection, Engine, Table, delete, select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from callback.config import paths
from callback.models.preferences import SearchPreferences
from callback.models.profile import CompiledProfile, CreatedStory
from callback.repositories.adapters.ledger_sql import storage_error
from callback.repositories.compiled_profile import ProfileMissingError
from callback.repositories.ledger_schema import (
    profile_doc,
    profile_page,
    resume,
    sqlite_engine,
)
from callback.repositories.ports import BlobStore, StorageError
from callback.repositories.resumes import ResumeNotFoundError
from callback.repositories.story_pages import (
    STORY_FILE_RE,
    canonical_story,
    story_from_page,
    story_page_id,
    story_to_page,
)
from callback.repositories.wiki import WikiPageError, WikiPageIdError

logger = logging.getLogger(__name__)

COMPILED_PROFILE = "compiled_profile"
ONBOARD_TEXT = "onboard_text"
PREFERENCES = "preferences"
STORY_ATTEMPTS = 4  # the first try plus up to 3 retries on an id clash
_EXPERIENCE = "experience/"


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def dialect_insert(conn: Connection, table: Table) -> Any:
    """The dialect's INSERT, which alone offers `ON CONFLICT` and `excluded`."""
    return (postgresql.insert if conn.dialect.name == "postgresql" else sqlite.insert)(table)


def normalize_page_id(page_id: str) -> str:
    """The canonical page id, or `WikiPageIdError` for an absolute or escaping one."""
    key = posixpath.normpath(page_id)
    escapes = key in ("", ".", "..") or key.startswith("../") or posixpath.isabs(page_id)
    if escapes or "\x00" in page_id:
        raise WikiPageIdError(f"invalid page_id: {page_id!r}")
    return key


def upsert_page(conn: Connection, label: str, page_id: str, content: str, updated_at: str) -> None:
    statement = dialect_insert(conn, profile_page).values(
        resume_label=label, page_id=page_id, content=content, updated_at=updated_at
    )
    conn.execute(
        statement.on_conflict_do_update(
            index_elements=[profile_page.c.resume_label, profile_page.c.page_id],
            set_={
                "content": statement.excluded.content,
                "updated_at": statement.excluded.updated_at,
            },
        )
    )


def upsert_doc(conn: Connection, kind: str, content: str, updated_at: str) -> None:
    statement = dialect_insert(conn, profile_doc).values(
        kind=kind, content=content, updated_at=updated_at
    )
    conn.execute(
        statement.on_conflict_do_update(
            index_elements=[profile_doc.c.kind],
            set_={
                "content": statement.excluded.content,
                "updated_at": statement.excluded.updated_at,
            },
        )
    )


def upsert_resume(conn: Connection, label: str, blob_key: str, filename: str) -> None:
    statement = dialect_insert(conn, resume).values(
        label=label, blob_key=blob_key, filename=filename
    )
    conn.execute(
        statement.on_conflict_do_update(
            index_elements=[resume.c.label],
            set_={"blob_key": statement.excluded.blob_key, "filename": statement.excluded.filename},
        )
    )


def _is_direct_experience_page(page_id: str) -> bool:
    name = page_id.removeprefix(_EXPERIENCE)
    return page_id.startswith(_EXPERIENCE) and "/" not in name and name.endswith(".md")


class SqlProfile:
    def __init__(self, engine: Engine, blobs: BlobStore) -> None:
        self._engine = engine
        self._blobs = blobs

    def _open(self) -> Connection:
        return self._engine.connect()

    @contextmanager
    def _session(self) -> Iterator[Connection]:
        try:
            with closing(self._open()) as conn:
                yield conn
        except (sqlite3.Error, SQLAlchemyError) as exc:
            raise storage_error(exc) from exc

    # Wiki pages.

    def write_page(self, resume_label: str, page_id: str, content: str) -> None:
        key = normalize_page_id(page_id)
        with self._session() as conn, conn.begin():
            upsert_page(conn, resume_label, key, content, now_iso())

    def write_index(self, resume_label: str, content: str) -> None:
        self.write_page(resume_label, "index.md", content)

    def write_experience_page(self, resume_label: str, slug: str, content: str) -> None:
        self.write_page(resume_label, f"{_EXPERIENCE}{slug}.md", content)

    def read_pages(self, resume_label: str, page_ids: list[str]) -> dict[str, str]:
        keys = {page_id: normalize_page_id(page_id) for page_id in page_ids}
        with self._session() as conn:
            rows = conn.execute(
                select(profile_page.c.page_id, profile_page.c.content).where(
                    profile_page.c.resume_label == resume_label,
                    profile_page.c.page_id.in_(set(keys.values())),
                )
            ).all()
        stored = {row.page_id: row.content for row in rows}
        return {page_id: stored.get(key, "") for page_id, key in keys.items()}

    def is_valid_page_id(self, resume_label: str, page_id: str) -> bool:
        try:
            normalize_page_id(page_id)
        except WikiPageIdError:
            return False
        return True

    def migrate_legacy_stories(self, resume_label: str) -> int:
        """Nothing to move: `callback migrate` already moved legacy stories onto pages."""
        return 0

    # Stories.

    def list_stories(self, resume_label: str) -> tuple[list[CreatedStory], list[str]]:
        with self._session() as conn:
            rows = conn.execute(
                select(profile_page.c.page_id, profile_page.c.content).where(
                    profile_page.c.resume_label == resume_label
                )
            ).all()
        stories: list[CreatedStory] = []
        warnings: list[str] = []
        for row in sorted(rows, key=lambda r: r.page_id):
            if not _is_direct_experience_page(row.page_id):
                continue
            try:
                stories.append(story_from_page(row.page_id, row.content))
            except WikiPageError as exc:
                message = f"{row.page_id}: skipped: {exc}"
                logger.warning(message)
                warnings.append(message)
        return stories, warnings

    def _next_story_id(self, conn: Connection, resume_label: str) -> str:
        page_ids = conn.execute(
            select(profile_page.c.page_id).where(profile_page.c.resume_label == resume_label)
        ).scalars()
        highest = 0
        for page_id in page_ids:
            match = STORY_FILE_RE.match(page_id.removeprefix(_EXPERIENCE))
            if match and _is_direct_experience_page(page_id):
                highest = max(highest, int(match.group(1)))
        return f"story-{highest + 1:03d}"

    def save_story(self, resume_label: str, story: CreatedStory) -> CreatedStory:
        """Store one story page. An identical story (all fields but id) returns the stored one.

        The id is the next free `story-NNN`. Another machine may take it first; the plain insert
        then fails on the (label, page id) key and the next number is tried, up to 3 retries.
        """
        story = canonical_story(story)
        content = story.model_dump(exclude={"id"})
        existing, _ = self.list_stories(resume_label)
        for stored in existing:
            if stored.model_dump(exclude={"id"}) == content:
                return stored
        for attempt in range(1, STORY_ATTEMPTS + 1):
            saved = self._insert_story(resume_label, story)
            if saved is not None:
                return saved
            logger.warning(
                "story id clash under %s (attempt %d of %d); trying the next number",
                resume_label,
                attempt,
                STORY_ATTEMPTS,
            )
        raise StorageError(
            f"could not save the story under {resume_label!r}: its id was taken on "
            f"{STORY_ATTEMPTS} tries in a row; retry the call"
        )

    @staticmethod
    def _page_exists(conn: Connection, resume_label: str, page_id: str) -> bool:
        query = select(profile_page.c.page_id).where(
            profile_page.c.resume_label == resume_label, profile_page.c.page_id == page_id
        )
        return conn.execute(query).first() is not None

    def _insert_story(self, resume_label: str, story: CreatedStory) -> CreatedStory | None:
        """Insert under the next free id; None when another writer took that id first."""
        with self._session() as conn:
            saved = story.model_copy(update={"id": self._next_story_id(conn, resume_label)})
            page = story_to_page(saved, now_iso())
            try:
                conn.execute(
                    profile_page.insert().values(
                        resume_label=resume_label,
                        page_id=story_page_id(saved.id),
                        content=page,
                        updated_at=now_iso(),
                    )
                )
                conn.commit()
            except IntegrityError as exc:
                conn.rollback()
                if self._page_exists(conn, resume_label, story_page_id(saved.id)):
                    return None
                raise StorageError(
                    f"could not save story {saved.id!r} under {resume_label!r}: {exc.orig}"
                ) from exc
        logger.info("story written: %s (%s)", story_page_id(saved.id), saved.primary_skill)
        return saved

    # Singleton documents.

    def _load_doc(self, kind: str) -> str | None:
        with self._session() as conn:
            return conn.execute(
                select(profile_doc.c.content).where(profile_doc.c.kind == kind)
            ).scalar()

    def _save_doc(self, kind: str, content: str) -> None:
        with self._session() as conn, conn.begin():
            upsert_doc(conn, kind, content, now_iso())

    def save_onboard_text(self, text: str) -> None:
        self._save_doc(ONBOARD_TEXT, text)

    def load_onboard_text(self) -> str:
        return self._load_doc(ONBOARD_TEXT) or ""

    def save_compiled_profile(self, profile: CompiledProfile) -> None:
        self._save_doc(COMPILED_PROFILE, json.dumps(profile.model_dump()))

    def load_compiled_profile(self) -> CompiledProfile:
        text = self._load_doc(COMPILED_PROFILE)
        if text is None:
            raise ProfileMissingError("No compiled profile stored in the database")
        return CompiledProfile.model_validate_json(text)

    def load_preferences(self) -> SearchPreferences | None:
        text = self._load_doc(PREFERENCES)
        return None if text is None else SearchPreferences.model_validate_json(text)

    def save_preferences(self, prefs: SearchPreferences) -> None:
        self._save_doc(PREFERENCES, json.dumps(prefs.model_dump()))

    # Registered resumes.

    def replace_resume(self, label: str, path: str) -> str:
        """Register a resume, replacing every other label. Returns where it is stored."""
        source = Path(path)
        key = f"resumes/{label}{source.suffix}"
        self._blobs.put_file(key, source)  # stage the new file before anything is replaced
        with self._session() as conn, conn.begin():
            old_keys = [k for k in conn.execute(select(resume.c.blob_key)).scalars() if k != key]
            conn.execute(delete(resume))
            upsert_resume(conn, label, key, f"{label}{source.suffix}")
        for old in old_keys:
            self._blobs.delete(old)
        return self._local_path(key)

    def _registered_key(self, label: str) -> str:
        with self._session() as conn:
            key = conn.execute(select(resume.c.blob_key).where(resume.c.label == label)).scalar()
        if key is None or not self._blobs.exists(key):
            raise ResumeNotFoundError(f"Resume '{label}' not found")
        return key

    def _local_path(self, key: str) -> str:
        # shortcut: a local store hands back its real file; a remote store deletes its temp copy
        # on exit, so the remote milestone must hand callers the file inside the block instead.
        with self._blobs.local_path(key) as path:
            return str(path)

    def get_resume(self, label: str) -> str:
        return self._local_path(self._registered_key(label))

    def list_resumes(self) -> list[str]:
        with self._session() as conn:
            return sorted(conn.execute(select(resume.c.label)).scalars())


class SqliteProfile(SqlProfile):
    """`SqlProfile` on the local ledger file, resolved on every call."""

    def __init__(self, blobs: BlobStore) -> None:  # no engine: each call opens the file
        self._blobs = blobs

    def _open(self) -> Connection:
        return sqlite_engine(paths.ledger_path()).connect()

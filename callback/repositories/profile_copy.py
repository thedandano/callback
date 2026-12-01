"""Copy the legacy profile files into the database, verify the copy, and retire the files.

Used only by `repositories/migrate.py`. Files are read as raw bytes and stored as the same UTF-8
text, so a page's CRLF line ends and byte-order mark survive and the SHA-256 check compares the
bytes that were on disk (review B3). The copy, the verify and the `profile_migrated_at` stamp
share one transaction: a mismatch rolls the data back and leaves no stamp (review S2).
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy import Connection, Engine, select

from callback.config import paths
from callback.repositories.adapters.sql import (
    COMPILED_PROFILE,
    ONBOARD_TEXT,
    PREFERENCES,
    dialect_insert,
    upsert_doc,
    upsert_page,
    upsert_resume,
)
from callback.repositories.ledger_schema import profile_doc, profile_page, resume, storage_meta
from callback.repositories.ports import BlobStore, StorageError
from callback.repositories.resumes import SUPPORTED_EXTENSIONS

logger = logging.getLogger(__name__)

PROFILE_MIGRATED_AT = "profile_migrated_at"
_DOC_FILES = ((COMPILED_PROFILE, "compiled_profile.json"), (PREFERENCES, "preferences.json"))
_ACCOMPLISHMENTS = "accomplishments.json"
_RETIRED_FILES = ("compiled_profile.json", _ACCOMPLISHMENTS, "preferences.json")
_LISTED_PROBLEMS = 20


class MigrationDataError(StorageError):
    """A legacy file cannot be copied faithfully, or the copy did not verify."""


@dataclass(frozen=True)
class Item:
    text: str
    sha256: str


@dataclass(frozen=True)
class ResumeItem:
    blob_key: str
    filename: str
    sha256: str


@dataclass(frozen=True)
class LegacyProfile:
    pages: dict[tuple[str, str], Item]
    docs: dict[str, Item]
    resumes: dict[str, ResumeItem]

    def counts(self) -> dict[str, int]:
        return {
            "profile_pages": len(self.pages),
            "profile_docs": len(self.docs),
            "resumes": len(self.resumes),
        }


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _decode(path: Path) -> Item:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MigrationDataError(
            f"{path} is not valid UTF-8 ({exc.reason} at byte {exc.start}); "
            "fix or remove the file, then run `callback migrate` again"
        ) from exc
    return Item(text, _sha(raw))


_JUNK_SUFFIXES = ("~", ".bak", ".swp", ".tmp")
_JUNK_MARKERS = (".bak-", "-bak-")


def is_junk(path: Path) -> bool:
    """A file that is not a page: dotfiles (`.DS_Store`, `.x.tmp` temp files, vim swap), editor
    and manual backups (`*~`, `*.bak`, `*.swp`, `*.bak-*`, `*-bak-*`)."""
    name = path.name
    return (
        name.startswith(".")
        or name.endswith(_JUNK_SUFFIXES)
        or any(marker in name for marker in _JUNK_MARKERS)
    )


def skipped_wiki_files() -> tuple[str, ...]:
    """Wiki files the copy ignores, relative to the data folder (for the plan)."""
    wiki = paths.wiki_dir()
    if not wiki.is_dir():
        return ()
    root = paths.data_dir()
    found = (p for p in wiki.rglob("*") if p.is_file() and is_junk(p))
    return tuple(sorted(str(p.relative_to(root)) for p in found))


def _read_pages(*, log_skipped: bool = True) -> dict[tuple[str, str], Item]:
    wiki = paths.wiki_dir()
    pages: dict[tuple[str, str], Item] = {}
    files = sorted(p for p in wiki.rglob("*") if p.is_file()) if wiki.is_dir() else []
    for file in files:
        if is_junk(file):
            if log_skipped:
                logger.info("legacy profile file skipped (not a page): %s", file)
            continue
        relative = file.relative_to(wiki)
        if len(relative.parts) < 2:
            raise MigrationDataError(
                f"{file} sits outside a resume folder, so it has no label; move or remove it"
            )
        page_id = PurePosixPath(*relative.parts[1:]).as_posix()
        pages[(relative.parts[0], page_id)] = _decode(file)
    return pages


def _onboard_item(path: Path) -> Item:
    """The `onboard_text` of accomplishments.json. Stories left in it stop the migration."""
    try:
        data = json.loads(_decode(path).text)
    except json.JSONDecodeError as exc:
        raise MigrationDataError(f"{path} is not valid JSON: {exc}") from exc
    if left := [
        str(s.get("id", "?")) if isinstance(s, dict) else "?"
        for s in data.get("created_stories") or []
    ]:
        raise MigrationDataError(
            f"{path} still holds stories that could not move onto pages ({', '.join(left)}). "
            "Register a resume or fix those records, then run `callback migrate` again"
        )
    text = data.get(ONBOARD_TEXT, "")
    if not isinstance(text, str):
        raise MigrationDataError(f"{path}: onboard_text must be text, got {type(text).__name__}")
    return Item(text, _sha(text.encode("utf-8")))


def _read_docs() -> dict[str, Item]:
    root = paths.data_dir()
    docs = {kind: _decode(root / name) for kind, name in _DOC_FILES if (root / name).is_file()}
    if (root / _ACCOMPLISHMENTS).is_file():
        docs[ONBOARD_TEXT] = _onboard_item(root / _ACCOMPLISHMENTS)
    return docs


def _read_resumes() -> dict[str, ResumeItem]:
    inputs = paths.inputs_dir()
    found: dict[str, ResumeItem] = {}
    files = sorted(inputs.iterdir()) if inputs.is_dir() else []
    for file in (f for f in files if f.is_file() and f.suffix in SUPPORTED_EXTENSIONS):
        if file.stem in found:
            raise MigrationDataError(
                f"two resume files share the label {file.stem!r} ({found[file.stem].filename}, "
                f"{file.name}); remove one, then run `callback migrate` again"
            )
        found[file.stem] = ResumeItem(f"resumes/{file.name}", file.name, _sha(file.read_bytes()))
    return found


def read_legacy_profile(*, log_skipped: bool = True) -> LegacyProfile:
    """Every legacy page, document and resume file, as raw text with its SHA-256."""
    return LegacyProfile(_read_pages(log_skipped=log_skipped), _read_docs(), _read_resumes())


def _differences(kind: str, expected: dict, actual: dict) -> list[str]:
    """Missing or changed items, and extra ones: after the copy the target holds exactly the
    source. A rolled-back earlier attempt leaves nothing, so any extra row is foreign."""
    problems = [
        f"{kind} {key} is in the database but not in the files"
        for key in actual
        if key not in expected
    ]
    for key, sha in expected.items():
        if key not in actual:
            problems.append(f"{kind} {key} is missing from the database")
        elif actual[key] != sha:
            problems.append(f"{kind} {key} differs from the file (SHA-256 mismatch)")
    return problems


def _stored_resume_shas(conn: Connection, blobs: BlobStore) -> dict[tuple[str, str], str]:
    stored = {}
    for row in conn.execute(select(resume.c.label, resume.c.blob_key)):
        if blobs.exists(row.blob_key):
            with blobs.local_path(row.blob_key) as path:
                stored[(row.label, row.blob_key)] = _sha(path.read_bytes())
    return stored


def _verify(conn: Connection, source: LegacyProfile, blobs: BlobStore) -> None:
    """Compare every source item with what the transaction now holds; raise on any difference."""
    stored_pages = {
        (r.resume_label, r.page_id): _sha(r.content.encode("utf-8"))
        for r in conn.execute(select(profile_page))
    }
    stored_docs = {
        r.kind: _sha(r.content.encode("utf-8")) for r in conn.execute(select(profile_doc))
    }
    problems = _differences("page", {k: v.sha256 for k, v in source.pages.items()}, stored_pages)
    problems += _differences("document", {k: v.sha256 for k, v in source.docs.items()}, stored_docs)
    expected_resumes = {(label, r.blob_key): r.sha256 for label, r in source.resumes.items()}
    problems += _differences("resume", expected_resumes, _stored_resume_shas(conn, blobs))
    if problems:
        shown = "; ".join(problems[:_LISTED_PROBLEMS])
        extra = len(problems) - _LISTED_PROBLEMS
        raise MigrationDataError(
            f"the copy did not verify, so nothing was kept ({shown}"
            f"{f'; and {extra} more' if extra > 0 else ''}). Your files are untouched"
        )


def write_stamp(conn: Connection, stamped_at: str) -> None:
    statement = dialect_insert(conn, storage_meta).values(key=PROFILE_MIGRATED_AT, value=stamped_at)
    conn.execute(
        statement.on_conflict_do_update(
            index_elements=[storage_meta.c.key], set_={"value": statement.excluded.value}
        )
    )


def _refuse_if_files_changed(source: LegacyProfile) -> None:
    """A page written after the snapshot would be renamed away uncopied: stop and keep files."""
    if read_legacy_profile(log_skipped=False) != source:
        raise MigrationDataError(
            "the profile files changed while the migration ran (a page or document was written "
            "after the copy started), so nothing was kept. Your files are untouched; stop any "
            "running callback server, then run `callback migrate` again"
        )


def copy_and_verify(
    engine: Engine, source: LegacyProfile, blobs: BlobStore, stamped_at: str
) -> None:
    """Upsert the source, verify it, and stamp `profile_migrated_at`, all in one transaction.

    Any mismatch raises `MigrationDataError` before the commit, so the data rolls back and the
    stamp is never set; running it again is safe because every write is an upsert.
    """
    with engine.begin() as conn:
        for (label, page_id), item in source.pages.items():
            upsert_page(conn, label, page_id, item.text, stamped_at)
        for kind, item in source.docs.items():
            upsert_doc(conn, kind, item.text, stamped_at)
        for label, entry in source.resumes.items():
            upsert_resume(conn, label, entry.blob_key, entry.filename)
        _verify(conn, source, blobs)
        _refuse_if_files_changed(source)
        write_stamp(conn, stamped_at)


def retirable_paths() -> list[Path]:
    """The legacy profile files and folder that still exist. `inputs/` stays: resumes live there."""
    root = paths.data_dir()
    candidates = [paths.wiki_dir(), *(root / name for name in _RETIRED_FILES)]
    return [p for p in candidates if p.exists()]


def retire_legacy_files(stamp: str) -> tuple[str, ...]:
    """Rename each legacy item to `<name>.migrated-<stamp>`; return the new names."""
    moved = []
    for path in retirable_paths():
        target = path.with_name(f"{path.name}.migrated-{stamp}")
        if target.exists():
            raise MigrationDataError(f"{target} already exists; move it away and run it again")
        path.rename(target)
        logger.info("legacy profile retired: %s -> %s", path, target.name)
        moved.append(target.name)
    return tuple(moved)


def migrated_marker_present() -> bool:
    """True when a retired legacy item (`*.migrated-*`) sits in the data folder."""
    root = paths.data_dir()
    return root.is_dir() and any(root.glob("*.migrated-*"))

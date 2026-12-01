"""Find the files a move carries (resumes and tailored PDFs), plan their keys, copy and verify them.

PDF key rules (design, "Existing PDFs"): a run that already has a `pdf_key` keeps it; otherwise a
file under the applications folder gets `applications/<path relative to it>`, and a file anywhere
else gets `applications/legacy/<session_id>/<file name>`. A run whose file cannot be found is
listed as missing, never skipped silently.
"""

from __future__ import annotations

import hashlib
import logging
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from callback.repositories.ports import BlobStore, StorageError

logger = logging.getLogger(__name__)

PRESENT = "present"
UPLOAD = "upload"


class BlobClashError(StorageError):
    """A key already holds different bytes in the target and may not be overwritten."""


@dataclass(frozen=True)
class BlobCopy:
    source_key: str
    final_key: str
    sha256: str
    action: str  # UPLOAD or PRESENT (the target already holds these exact bytes)
    path: Path | None = None  # a file outside the source store; None reads through the store
    session_id: str | None = None  # the run this PDF belongs to; None for a resume


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def stored_sha(blobs: BlobStore, key: str) -> str:
    with blobs.local_path(key) as path:
        return sha256_file(path)


@contextmanager
def open_source(copy: BlobCopy, blobs: BlobStore) -> Iterator[Path]:
    if copy.path is not None:
        yield copy.path
    else:
        with blobs.local_path(copy.source_key) as path:
            yield path


def pdf_key_for(path: Path, session_id: str, apps_dir: Path) -> str:
    try:
        relative = path.resolve().relative_to(apps_dir.resolve())
    except ValueError:
        return f"applications/legacy/{session_id}/{path.name}"
    return f"applications/{relative.as_posix()}"


def machine_suffix() -> str:
    return hashlib.sha256(socket.gethostname().encode()).hexdigest()[:6]


def suffixed(key: str, suffix: str) -> str:
    path = PurePosixPath(key)
    return str(path.with_name(f"{path.stem}-machine-{suffix}{path.suffix}"))


def resolve_target_key(
    target: BlobStore, key: str, sha: str, *, suffix: str | None
) -> tuple[str, str]:
    """(final key, action). A clash with other bytes raises, or takes a machine suffix."""
    if not target.exists(key):
        return key, UPLOAD
    if stored_sha(target, key) == sha:
        return key, PRESENT
    if suffix is None:
        raise BlobClashError(
            f"{key} already exists in the target with different content, so it was not "
            "overwritten; rename or remove one of the two files and run it again"
        )
    renamed = suffixed(key, suffix)
    if not target.exists(renamed):
        return renamed, UPLOAD
    if stored_sha(target, renamed) == sha:
        return renamed, PRESENT
    raise BlobClashError(f"{key} and {renamed} both exist in the target with other content")


@dataclass(frozen=True)
class FoundFile:
    key: str
    path: Path | None
    session_id: str | None


def _local_file(row: dict, source: BlobStore) -> tuple[str, Path | None] | None:
    """(key, file outside the store) for a run on this machine, or None when the file is gone."""
    key = row.get("pdf_key")
    if key and source.exists(key):
        return key, None
    path = Path(row["pdf_path"]) if row.get("pdf_path") else None
    if path is None or not path.is_file():
        return None
    return key or "", path


def scan_runs(
    run_rows: list[dict], source: BlobStore, apps_dir: Path | None
) -> tuple[list[FoundFile], list[dict]]:
    """The PDFs of these runs that exist, and the runs whose recorded PDF cannot be found.

    `apps_dir` is the source's applications folder for a local source, None for a remote one
    (a remote run's file is its blob).
    """
    found, missing = [], []
    for row in run_rows:
        if not (row.get("pdf_key") or row.get("pdf_path")):
            continue
        hit = _local_file(row, source) if apps_dir is not None else _remote_file(row, source)
        if hit is None:
            missing.append(
                {
                    "session_id": row["session_id"],
                    "pdf_key": row.get("pdf_key"),
                    "pdf_path": row.get("pdf_path"),
                }
            )
            continue
        key, path = hit
        if not key and path is not None and apps_dir is not None:
            key = pdf_key_for(path, row["session_id"], apps_dir)
        found.append(FoundFile(key, path, row["session_id"]))
    return found, missing


def _remote_file(row: dict, source: BlobStore) -> tuple[str, Path | None] | None:
    key = row.get("pdf_key")
    return (key, None) if key and source.exists(key) else None


def plan_copies(
    files: list[FoundFile], source: BlobStore, target: BlobStore, *, suffix: str | None
) -> list[BlobCopy]:
    copies = []
    for item in files:
        with open_source(BlobCopy(item.key, item.key, "", UPLOAD, item.path), source) as path:
            sha = sha256_file(path)
        final_key, action = resolve_target_key(target, item.key, sha, suffix=suffix)
        copies.append(BlobCopy(item.key, final_key, sha, action, item.path, item.session_id))
    return copies


def execute_copies(copies: list[BlobCopy], source: BlobStore, target: BlobStore) -> None:
    """Upload what the target lacks, then check every file's SHA-256 in the target."""
    for copy in copies:
        if copy.action == UPLOAD:
            with open_source(copy, source) as path:
                target.put_file(copy.final_key, path)
        if stored_sha(target, copy.final_key) != copy.sha256:
            raise StorageError(
                f"{copy.final_key} did not verify after the copy (SHA-256 differs); "
                "your source files are untouched"
            )

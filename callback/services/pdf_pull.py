"""Find and fetch a run's PDF for `callback pdf pull`."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path

from callback.repositories.ports import BlobKeyError, BlobStore, LedgerRepo

logger = logging.getLogger(__name__)


class PdfNotFoundError(Exception):
    """No run, no recorded PDF, or the recorded file is gone."""


def _blob_path(blobs: BlobStore, ref: str, key: str) -> Path | None:
    """The local file for a run's `pdf_key`, or None (logged) when the store lacks it."""
    try:
        if blobs.exists(key):
            # shortcut: a local store hands back its real file; a remote store deletes its temp
            # copy on exit, so the remote milestone must copy inside the block instead.
            with blobs.local_path(key) as path:
                return path
    except BlobKeyError as exc:
        logger.warning("pdf pull %s: the recorded pdf_key %r is not usable: %s", ref, key, exc)
        return None
    logger.warning("pdf pull %s: pdf_key %r is not in the blob store", ref, key)
    return None


def recorded_pdf_path(store: LedgerRepo, blobs: BlobStore, ref: str) -> Path:
    """The local PDF for a session_id, or for a job_key's latest run.

    Resolves by the run's `pdf_key` when it has one; otherwise (or when the store lacks that
    key) falls back to the recorded `pdf_path`, and says which one it used.
    """
    recorded = store.recorded_pdf(ref)
    if recorded is None:
        raise PdfNotFoundError(f"no PDF recorded for {ref!r}")
    if recorded.pdf_key and (path := _blob_path(blobs, ref, recorded.pdf_key)) is not None:
        logger.info("pdf pull %s: resolved by pdf_key %s", ref, recorded.pdf_key)
        return path
    if not recorded.pdf_path:
        raise PdfNotFoundError(f"PDF recorded for {ref!r} (key {recorded.pdf_key}) is missing")
    logger.info(
        "pdf pull %s: run has no usable pdf_key; falling back to the recorded pdf_path %s",
        ref,
        recorded.pdf_path,
    )
    path = Path(recorded.pdf_path)
    if not path.is_file():
        raise PdfNotFoundError(f"PDF recorded for {ref!r} is missing from disk: {path}")
    return path


def deliver_pdf(path: Path, to_dir: Path | None) -> Path:
    """The path itself, or a copy in `to_dir` when asked."""
    if to_dir is None:
        return path
    to_dir.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(path, to_dir / path.name))

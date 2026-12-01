"""Find and fetch a run's PDF for `callback pdf pull`."""

from __future__ import annotations

import shutil
from pathlib import Path

from callback.repositories.ports import LedgerRepo


class PdfNotFoundError(Exception):
    """No run, no recorded PDF, or the recorded file is gone."""


def recorded_pdf_path(store: LedgerRepo, ref: str) -> Path:
    """The local PDF recorded for a session_id, or for a job_key's latest run."""
    recorded = store.recorded_pdf_path(ref)
    if not recorded:
        raise PdfNotFoundError(f"no PDF recorded for {ref!r}")
    path = Path(recorded)
    if not path.is_file():
        raise PdfNotFoundError(f"PDF recorded for {ref!r} is missing from disk: {path}")
    return path


def deliver_pdf(path: Path, to_dir: Path | None) -> Path:
    """The path itself, or a copy in `to_dir` when asked."""
    if to_dir is None:
        return path
    to_dir.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(path, to_dir / path.name))

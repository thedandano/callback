"""Find and fetch a run's PDF for `callback pdf pull`."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

_LATEST_PDF_SQL = """
SELECT pdf_path FROM runs
WHERE session_id = ? OR job_key = ?
ORDER BY finalized_at DESC, rowid DESC
LIMIT 1
"""


class PdfNotFoundError(Exception):
    """No run, no recorded PDF, or the recorded file is gone."""


def recorded_pdf_path(conn: sqlite3.Connection, ref: str) -> Path:
    """The local PDF recorded for a session_id, or for a job_key's latest run."""
    row = conn.execute(_LATEST_PDF_SQL, (ref, ref)).fetchone()
    if row is None or not row[0]:
        raise PdfNotFoundError(f"no PDF recorded for {ref!r}")
    path = Path(row[0])
    if not path.is_file():
        raise PdfNotFoundError(f"PDF recorded for {ref!r} is missing from disk: {path}")
    return path


def deliver_pdf(path: Path, to_dir: Path | None) -> Path:
    """The path itself, or a copy in `to_dir` when asked."""
    if to_dir is None:
        return path
    to_dir.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(path, to_dir / path.name))

"""M4: PDFs go through the blob store; local mode writes once; failed commits retry."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from callback.cli import app
from callback.graphs.apply.nodes.render import render
from callback.models.ledger import RunRecord
from callback.repositories import ledger
from callback.repositories.ports import StorageError
from callback.repositories.storage import get_storage
from tests.fixtures_blobs import render_state  # noqa: F401  (pytest fixture)

KEY = "applications/2026-10-12/acme-engineer/Jane_Doe_Acme_Resume.pdf"


def test_local_mode_writes_the_pdf_once_at_its_final_path(render_state, tmp_path):  # noqa: F811
    state, writes = render_state
    final = tmp_path / "apps" / "2026-10-12" / "acme-engineer" / "Jane_Doe_Acme_Resume.pdf"

    result = render(state)

    assert {
        "writes": writes,
        "result_path": result["pdf_path"],
        "pdf_key": result["pdf_key"],
        "files": sorted(p.name for p in (tmp_path / "apps").rglob("*") if p.is_file()),
    } == {
        "writes": [str(final)],
        "result_path": str(final),
        "pdf_key": KEY,
        "files": ["Jane_Doe_Acme_Resume.pdf"],
    }


def test_output_dir_redirects_without_a_second_copy(render_state, tmp_path):  # noqa: F811
    state, writes = render_state
    out = tmp_path / "sandbox"
    out.mkdir()

    result = render(state.model_copy(update={"output_dir": str(out)}))

    assert {
        "writes": writes,
        "pdf_key": result["pdf_key"],
        "apps_exists": (tmp_path / "apps").exists(),
    } == {
        "writes": [str(out / "Jane_Doe_Acme_Resume.pdf")],
        "pdf_key": None,
        "apps_exists": False,
    }


def test_failed_commit_returns_error_then_retry_succeeds(render_state, monkeypatch):  # noqa: F811
    state, _ = render_state
    blobs = get_storage().blobs
    real_commit = blobs.commit
    calls = {"n": 0}

    def flaky_commit(key: str, path: Path) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            raise StorageError("bucket unreachable")
        real_commit(key, path)

    monkeypatch.setattr(blobs, "commit", flaky_commit)

    first = render(state)
    retry = render(state.model_copy(update={"artifact_dir": first["artifact_dir"]}))

    assert {
        "first_error": first.get("error"),
        "first_has_path": "pdf_path" in first,
        "retry_key": retry.get("pdf_key"),
        "retry_error": retry.get("error"),
    } == {
        "first_error": f"render: could not store {KEY}: bucket unreachable",
        "first_has_path": False,
        "retry_key": KEY,
        "retry_error": None,
    }


def _record_run(pdf: Path) -> None:
    with get_storage().ledger.connection() as conn:
        ledger.record_run(
            conn,
            RunRecord(
                session_id="sess-1",
                timestamp="2026-10-12T00:00:00+00:00",
                jd_url="https://example.com/job/1",
                keywords={"company": "Acme", "title": "Engineer"},
                pdf_path=str(pdf),
            ),
        )


def test_pdf_pull_prints_the_path_and_copies_with_to(tmp_path):
    pdf = tmp_path / "Jane.pdf"
    pdf.write_bytes(b"%PDF")
    _record_run(pdf)
    runner = CliRunner()

    printed = runner.invoke(app, ["pdf", "pull", "sess-1"])
    copied = runner.invoke(app, ["pdf", "pull", "sess-1", "--to", str(tmp_path / "out")])

    assert {
        "printed": (printed.exit_code, printed.stdout.strip()),
        "copied": (copied.exit_code, copied.stdout.strip()),
        "copy_bytes": (tmp_path / "out" / "Jane.pdf").read_bytes(),
    } == {
        "printed": (0, str(pdf)),
        "copied": (0, str(tmp_path / "out" / "Jane.pdf")),
        "copy_bytes": b"%PDF",
    }


def test_pdf_pull_unknown_ref_exits_nonzero():
    result = CliRunner().invoke(app, ["pdf", "pull", "nope"])

    assert result.exit_code == 1

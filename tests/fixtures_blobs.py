"""Fixtures for blob and PDF-path tests."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

import callback.graphs.apply.nodes.render as render_node
from callback.models.state import ApplyState
from callback.models.tailored_resume import TailoredResume


@pytest.fixture
def render_state(tmp_path, monkeypatch):
    """A render-ready state with applications redirected to tmp_path and a fake renderer.

    Returns (state, writes): `writes` collects every path the renderer wrote.
    """
    monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "apps"))
    monkeypatch.setattr(render_node, "_today", lambda: date(2026, 10, 12))
    writes: list[str] = []

    def fake_render_resume(_tailored: dict, output_path: str) -> dict:
        Path(output_path).write_bytes(b"%PDF fake")
        writes.append(output_path)
        return {"success": True, "pdf_path": output_path, "page_count": 1, "warnings": []}

    monkeypatch.setattr(render_node, "render_resume", fake_render_resume)
    state = ApplyState(
        session_id="blob-session",
        keywords={"company": "Acme", "title": "Engineer"},
        tailored=TailoredResume(name="Jane Doe", summary="Engineer"),
    )
    return state, writes

"""Tests for the submit_tailor MCP tool."""

import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from callback.config import paths
from callback.models.section_map import (
    ContactInfo,
    ExperienceEntry,
    ProjectEntry,
    SectionMap,
    SkillsSection,
)
from callback.repositories import ledger
from callback.repositories.wiki import WikiStore


def _find_ledger_run(result: dict) -> dict | None:
    """The run recorded for this submit_tailor result, shaped like the pre-ledger JSON record
    (minus its timestamp). None when the session has no row."""
    session_id = result["session_id"]
    with closing(ledger.connect(Path(result["data"]["ledger_path"]))) as conn:
        row = conn.exec_driver_sql(
            "SELECT j.url, r.jd_text, r.keywords, r.tailored_resume_text, r.pdf_path, "
            "r.render_page_count, r.render_warnings, r.scores, r.uncovered_skills, r.outcome "
            "FROM runs r JOIN jobs j ON j.job_key = r.job_key WHERE r.session_id = ?",
            (session_id,),
        ).fetchone()
    if row is None:
        return None
    url, jd_text, keywords, text, pdf, pages, warnings, scores, uncovered, outcome = row
    return {
        "session_id": session_id,
        "jd_url": url,
        "jd_text": jd_text,
        "keywords": json.loads(keywords),
        "tailored_resume_text": text,
        "pdf_path": pdf,
        "render_page_count": pages,
        "render_warnings": json.loads(warnings),
        "scores": json.loads(scores),
        "uncovered_skills": json.loads(uncovered),
        "outcome": json.loads(outcome),
    }


def _ledger_run(result: dict) -> dict:
    run = _find_ledger_run(result)
    assert run is not None, f"no ledger row for session {result['session_id']}"
    return run


@pytest.fixture(autouse=True)
def fake_pdf_renderer(monkeypatch):
    rendered_text: dict[str, str] = {}

    def fake_render_resume(tailored, output_path):
        text = "\n\n".join(
            str(tailored.get(key) or "")
            for key in ("summary", "skills_raw", "experience_raw", "projects_raw", "education_raw")
        )
        rendered_text[output_path] = text
        Path(output_path).write_bytes(b"fake pdf")
        return {"success": True, "pdf_path": output_path, "page_count": 1, "warnings": []}

    def fake_extract(path):
        return rendered_text.get(str(path), "")

    monkeypatch.setattr("callback.graphs.apply.nodes.render.render_resume", fake_render_resume)
    monkeypatch.setattr("callback.services.extractor.extract", fake_extract)


def test_submit_tailor_rejects_unknown_session():
    from callback.tools.submit_tailor import submit_tailor

    result = submit_tailor(session_id="no-such-session", edits=[])
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_tailor",
            "code": "session_not_found",
            "message": "session_id not found",
            "retriable": False,
        },
        "session_id": "no-such-session",
    }
    assert result == expected


def test_submit_tailor_rejects_session_not_at_tailor(tmp_path, monkeypatch):
    """Session that has only completed load_jd (at keywords_accept, not tailor) is rejected."""
    from unittest.mock import patch

    from callback.tools.load_jd import load_jd
    from callback.tools.submit_tailor import submit_tailor

    monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "applications"))
    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer")
    session_id = loaded["session_id"]

    # Session is at keywords_accept (not tailor) — submit_tailor should reject
    result = submit_tailor(session_id=session_id, edits=[])
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_tailor",
            "code": "invalid_state",
            "message": "session is not waiting for tailor edits",
            "retriable": False,
        },
        "session_id": session_id,
    }
    assert result == expected


def _make_section_map_and_write(
    resume_label: str, extra_bullets: list[str] | None = None
) -> SectionMap:
    """Create a minimal SectionMap, write sections.json to WikiStore, and return the model."""
    bullets = extra_bullets or ["Led backend services handling 500K RPS"]
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Experienced software engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(
                company="Acme",
                role="SWE",
                bullets=bullets + ["Improved deployment pipeline reducing release time by 40%"],
            ),
            ExperienceEntry(
                company="Beta Corp",
                role="Senior SWE",
                bullets=["Designed data platform serving 2M users", "Mentored 3 junior engineers"],
            ),
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())
    return section_map


def _run_to_tailor(
    tmp_path, jd_json_str: str, resume_label: str = "test_resume", monkeypatch=None
) -> str:
    """Run load_jd + submit_keywords and return the session_id at TAILOR_NODE."""
    from unittest.mock import patch

    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    apps_dir = str(tmp_path / "applications")
    if monkeypatch is not None:
        monkeypatch.setenv("CALLBACK_APPS_DIR", apps_dir)
    else:
        os.environ["CALLBACK_APPS_DIR"] = apps_dir
    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="Sample JD")
    session_id = loaded["session_id"]
    submit_keywords(session_id=session_id, jd_json=jd_json_str)
    return session_id


def test_submit_tailor_applies_valid_edits_and_rescores(tmp_path, monkeypatch):
    """Happy path: valid edits are applied, score_final and report returned from final state."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "test_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Kubernetes"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "summary", "op": "replace", "value": "Python + Kubernetes engineer."},
        {"section": "skills", "op": "add", "value": "Kubernetes"},
        {
            "section": "experience",
            "op": "replace",
            "target": "exp-0-b0",
            "value": "Deployed Kubernetes clusters serving 1M RPS",
        },
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    actual = {
        "status": result["status"],
        "has_session_id": bool(result.get("session_id")),
        "no_next_action": "next_action" not in result,
        "edits_applied": result["data"]["edits_applied"],
        "edits_rejected": result["data"]["edits_rejected"],
        "pdf_exists": Path(result["data"]["pdf_path"]).exists(),
        "ledger_has_run": _find_ledger_run(result) is not None,
        "workflow_phase": result["workflow"]["phase"],
        "workflow_next_tool": result["workflow"]["next_tool"],
        "score_final_has_total": "total" in (result["data"]["score_final"] or {}),
        "report_has_delta": "delta" in (result["data"]["report"] or {}),
        "outcome_no_coverage": result["data"]["outcome"]["no_coverage"],
    }
    assert actual == {
        "status": "ok",
        "has_session_id": True,
        "no_next_action": True,
        "edits_applied": [0, 1, 2],
        "edits_rejected": [],
        "pdf_exists": True,
        "ledger_has_run": True,
        "workflow_phase": "complete",
        "workflow_next_tool": None,
        "score_final_has_total": True,
        "report_has_delta": True,
        "outcome_no_coverage": False,
    }
    assert result["workflow"]["required_input"] == {}


def test_submit_tailor_pipeline_error_marks_artifacts_null(tmp_path, monkeypatch):
    """A pipeline_error must state explicitly that score_final/pdf_path/ledger_path
    do not exist and direct the host not to synthesize them
    (host_action=report_and_wait)."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "null_artifacts_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    def broken_render(tailored, output_path):
        return {"success": False, "error": "chromium crashed"}

    monkeypatch.setattr("callback.graphs.apply.nodes.render.render_resume", broken_render)

    result = submit_tailor(
        session_id=session_id,
        edits=[{"section": "summary", "op": "replace", "value": "Python engineer."}],
    )
    assert result["status"] == "error"
    assert result["error"]["code"] == "pipeline_error"
    assert result["error"]["host_action"] == "report_and_wait"
    # Explicit nulls: the artifacts do not exist; the host must not invent them.
    assert "data" in result
    assert result["data"]["score_final"] is None
    assert result["data"]["pdf_path"] is None
    assert result["data"]["ledger_path"] is None


def test_submit_tailor_can_be_retried_after_render_failure(tmp_path, monkeypatch):
    """A render failure leaves the session at the tailor interrupt for a retry."""
    import callback.graphs.apply.nodes.render as render_node
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "test_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Kubernetes"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "summary", "op": "replace", "value": "Python + Kubernetes engineer."},
        {"section": "skills", "op": "add", "value": "Kubernetes"},
        {
            "section": "experience",
            "op": "replace",
            "target": "exp-0-b0",
            "value": "Deployed Kubernetes clusters serving 1M RPS",
        },
    ]

    calls = {"n": 0}
    real_render = render_node.render_resume

    def flaky_render(tailored, output_path):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"success": False, "error": "chromium crashed"}
        return real_render(tailored, output_path)

    monkeypatch.setattr("callback.graphs.apply.nodes.render.render_resume", flaky_render)

    first = submit_tailor(session_id=session_id, edits=edits)
    assert first == {
        "status": "error",
        "error": {
            "stage": "submit_tailor",
            "code": "pipeline_error",
            "message": "render: chromium crashed",
            "retriable": True,
            "host_action": "report_and_wait",
        },
        "data": {"score_final": None, "pdf_path": None, "ledger_path": None},
        "session_id": session_id,
    }

    second = submit_tailor(session_id=session_id, edits=edits)
    actual = {
        "status": second["status"],
        "pdf_exists": Path(second["data"]["pdf_path"]).exists(),
    }
    assert actual == {"status": "ok", "pdf_exists": True}


def test_submit_tailor_no_coverage_retry_clears_stale_render_outputs(tmp_path, monkeypatch):
    """A no_coverage retry after a rendered-then-failed edits attempt must not leak
    the abandoned attempt's pdf_path into the no_coverage envelope."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "stale_leak_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Kubernetes"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "summary", "op": "replace", "value": "Python + Kubernetes engineer."},
    ]

    # render succeeds and sets pdf_path, but parse_final fails (empty extracted text)
    monkeypatch.setattr("callback.services.extractor.extract", lambda path: "")

    first = submit_tailor(session_id=session_id, edits=edits)
    assert first == {
        "status": "error",
        "error": {
            "stage": "submit_tailor",
            "code": "pipeline_error",
            "message": "parse_final: PDF extracted to empty text",
            "retriable": True,
            "host_action": "report_and_wait",
        },
        "data": {"score_final": None, "pdf_path": None, "ledger_path": None},
        "session_id": session_id,
    }

    second = submit_tailor(session_id=session_id, edits=[], no_coverage=True)
    actual_report = second["data"]["report"]
    expected_report = {
        "before": {
            "total": 59.01960784313725,
            "keyword_match": 27.5,
            "required_coverage": 50.0,
            "preferred_coverage": None,
            "experience_fit": None,
            "impact_evidence": 6.0,
            "ats_format": 6.666666666666666,
            "readability": 10.0,
        },
        "after": {
            "total": 59.01960784313725,
            "keyword_match": 27.5,
            "required_coverage": 50.0,
            "preferred_coverage": None,
            "experience_fit": None,
            "impact_evidence": 6.0,
            "ats_format": 6.666666666666666,
            "readability": 10.0,
        },
        "delta": {
            "total": 0.0,
            "keyword_match": 0.0,
            "required_coverage": 0.0,
            "preferred_coverage": None,
            "experience_fit": None,
            "impact_evidence": 0.0,
            "ats_format": 0.0,
            "readability": 0.0,
        },
        "format_gap_chars": -258,
        "no_coverage": True,
        "uncovered_skills": [],
        "experience_evaluated": False,
        "notes": [
            "Experience fit not evaluated (JD states no years requirement or resume dates "
            "are unavailable); total is renormalized over the remaining dimensions.",
            "ATS format: 'Education' header not found in rendered PDF "
            "(closeable_by=source_pdf). Tailoring cannot fix this.",
        ],
        "warnings": [],
    }
    assert actual_report == expected_report

    actual = {
        "status": second["status"],
        "pdf_path": second["data"]["pdf_path"],
        "uncovered_skills": second["data"]["uncovered_skills"],
        "tailor_diagnostics": second["data"]["tailor_diagnostics"],
        "outcome": second["data"]["outcome"],
    }
    assert actual == {
        "status": "ok",
        "pdf_path": None,
        "uncovered_skills": [],
        "tailor_diagnostics": [],
        "outcome": {"no_coverage": True, "reason": "no wiki stories cover required keywords"},
    }

    run = _ledger_run(second)
    expected_scores = {
        "input_identity": run["scores"]["initial"]["input_identity"],
        "total": 59.01960784313725,
        "keyword_match": 27.5,
        "required_coverage": 50.0,
        "preferred_coverage": None,
        "experience_fit": None,
        "experience_evaluated": False,
        "impact_evidence": 6.0,
        "ats_format": 6.666666666666666,
        "readability": 10.0,
        "ats_input_suspect": False,
        "req_matched": ["Python"],
        "req_unmatched": ["Kubernetes"],
        "req_group_unmatched": [],
        "pref_matched": [],
        "pref_unmatched": [],
        "pref_group_unmatched": [],
        "ats_diagnostics": [
            {
                "expected": "Experience",
                "observed": "Experience",
                "matched": True,
                "closeable_by": "source_pdf",
            },
            {
                "expected": "Education",
                "observed": None,
                "matched": False,
                "closeable_by": "source_pdf",
            },
            {
                "expected": "Skills",
                "observed": "Skills",
                "matched": True,
                "closeable_by": "source_pdf",
            },
        ],
        "scoring_engine_version": "v2",
    }
    expected_run = {
        "session_id": session_id,
        "jd_url": None,
        "jd_text": "Sample JD",
        "keywords": {
            "title": "SWE",
            "company": "Co",
            "required": ["Python", "Kubernetes"],
            "preferred": [],
            "required_any": [],
            "preferred_any": [],
            "location": None,
            "seniority": "unspecified",
            "required_years": 0.0,
            "team": None,
            "key_responsibilities": [],
            "pay_range_min": None,
            "pay_range_max": None,
        },
        "tailored_resume_text": "",
        "pdf_path": None,
        "render_page_count": None,
        "render_warnings": [],
        "scores": {
            "initial": expected_scores,
            "final": expected_scores,
            "delta": {
                "total": 0.0,
                "keyword_match": 0.0,
                "required_coverage": 0.0,
                "preferred_coverage": None,
                "experience_fit": None,
                "impact_evidence": 0.0,
                "ats_format": 0.0,
                "readability": 0.0,
            },
            "scoring_engine_version": "v2",
            "replay": run["scores"]["replay"],
        },
        "uncovered_skills": [],
        "outcome": {"no_coverage": True, "reason": "no wiki stories cover required keywords"},
    }
    assert run == expected_run


def test_submit_tailor_replaces_project_entry(tmp_path, monkeypatch):
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "project_replace_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Python engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(
                company="Acme",
                role="SWE",
                bullets=["Built Python services serving 500K users"],
            )
        ],
        projects=[
            ProjectEntry(
                name="Howe-2",
                description="Nonprofit website",
                bullets=["Built adoption site"],
            )
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "ChatML"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {
            "section": "projects",
            "op": "replace",
            "target": "proj-0",
            "value": {
                "name": "Personal Voice LLM",
                "description": "Gemma fine-tuning pipeline",
                "bullets": ["Built ChatML dataset with 17,027 records using Python"],
            },
        }
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    run = _ledger_run(result)
    actual = {
        "status": result["status"],
        "edits_applied": result["data"]["edits_applied"],
        "edits_rejected": result["data"]["edits_rejected"],
        "rendered_has_new_project": "Personal Voice LLM" in run["tailored_resume_text"],
        "rendered_lost_old_project": "Howe-2" not in run["tailored_resume_text"],
        "chatml_matched": "ChatML" in result["data"]["score_final"]["req_matched"],
    }
    expected = {
        "status": "ok",
        "edits_applied": [0],
        "edits_rejected": [],
        "rendered_has_new_project": True,
        "rendered_lost_old_project": True,
        "chatml_matched": True,
    }
    assert actual == expected


def test_submit_tailor_removes_weak_bullet_and_adds_second_project(tmp_path, monkeypatch):
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "project_add_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Python engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(
                company="Acme",
                role="SWE",
                bullets=[
                    "Built Python services serving 500K users",
                    "Mentored teammates",
                ],
            )
        ],
        projects=[
            ProjectEntry(
                name="Howe-2",
                description="Nonprofit website",
                bullets=["Built AWS adoption site"],
            )
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())

    jd_json = json.dumps(
        {"title": "SWE", "company": "Co", "required": ["Python", "ChatML"], "preferred": ["AWS"]}
    )
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "experience", "op": "remove", "target": "exp-0-b1"},
        {
            "section": "projects",
            "op": "add",
            "target": "proj-end",
            "value": {
                "name": "Personal Voice LLM",
                "description": "Gemma fine-tuning pipeline",
                "bullets": ["Built ChatML dataset with 17,027 records using Python"],
            },
        },
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    run = _ledger_run(result)
    rendered_text = run["tailored_resume_text"]
    actual = {
        "status": result["status"],
        "edits_applied": result["data"]["edits_applied"],
        "edits_rejected": result["data"]["edits_rejected"],
        "rendered_keeps_old_project": "Howe-2" in rendered_text,
        "rendered_has_new_project": "Personal Voice LLM" in rendered_text,
        "removed_weak_bullet": "Mentored teammates" not in rendered_text,
        "chatml_matched": "ChatML" in result["data"]["score_final"]["req_matched"],
    }
    expected = {
        "status": "ok",
        "edits_applied": [0, 1],
        "edits_rejected": [],
        "rendered_keeps_old_project": True,
        "rendered_has_new_project": True,
        "removed_weak_bullet": True,
        "chatml_matched": True,
    }
    assert actual == expected


def test_submit_tailor_rejects_out_of_bounds_target(tmp_path, monkeypatch):
    """Out-of-bounds experience target is rejected; in-bounds edits still applied."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "oob_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(company="Co", role="SWE", bullets=["Built APIs"]),
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "summary", "op": "replace", "value": "Good summary"},
        {"section": "experience", "op": "replace", "target": "exp-5-b0", "value": "New bullet"},
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    # Verify the rejection record contains expected index and a reason mentioning out of bounds
    rejection = result["data"]["edits_rejected"][0]
    expected_rejection = {"index": 1, "reason": rejection["reason"]}
    assert rejection == expected_rejection
    assert "out of bounds" in rejection["reason"]

    actual = {
        "status": result["status"],
        "has_session_id": bool(result.get("session_id")),
        "no_next_action": "next_action" not in result,
        "edits_applied": result["data"]["edits_applied"],
        "edits_rejected": result["data"]["edits_rejected"],
        "score_final_has_total": "total" in (result["data"]["score_final"] or {}),
        "report_has_delta": "delta" in (result["data"]["report"] or {}),
        "outcome_no_coverage": result["data"]["outcome"]["no_coverage"],
    }
    assert actual == {
        "status": "ok",
        "has_session_id": True,
        "no_next_action": True,
        "edits_applied": [0],
        "edits_rejected": [expected_rejection],
        "score_final_has_total": True,
        "report_has_delta": True,
        "outcome_no_coverage": False,
    }


def test_submit_tailor_flags_uncovered_skill(tmp_path, monkeypatch):
    """Skill added to skills section but absent from all bullets appears in uncovered_skills."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "uncovered_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(company="Co", role="SWE", bullets=["Built REST APIs with Python"]),
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Apache Kafka"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "skills", "op": "add", "value": "Apache Kafka"},
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    actual = {
        "status": result["status"],
        "apache_kafka_in_uncovered": "Apache Kafka" in result["data"]["uncovered_skills"],
        "edit_0_applied": 0 in result["data"]["edits_applied"],
    }
    assert actual == {
        "status": "ok",
        "apache_kafka_in_uncovered": True,
        "edit_0_applied": True,
    }


def test_submit_tailor_does_not_flag_covered_skill(tmp_path, monkeypatch):
    """Skill present in experience bullets is NOT flagged as uncovered."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "covered_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(company="Co", role="SWE", bullets=["Managed Python services"]),
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Kubernetes"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "skills", "op": "add", "value": "Kubernetes"},
        {
            "section": "experience",
            "op": "replace",
            "target": "exp-0-b0",
            "value": "Managed Kubernetes clusters handling 1M RPS",
        },
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    actual = {
        "status": result["status"],
        "kubernetes_not_uncovered": "Kubernetes" not in result["data"]["uncovered_skills"],
    }
    assert actual == {
        "status": "ok",
        "kubernetes_not_uncovered": True,
    }


def test_submit_tailor_project_bullet_replacement_can_match_required_keyword(tmp_path, monkeypatch):
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "project_keyword_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    rendered = {}

    def fake_render_resume(tailored, output_path):
        rendered["text"] = "\n\n".join(
            str(tailored.get(key) or "")
            for key in ("summary", "skills_raw", "experience_raw", "projects_raw", "education_raw")
        )
        with open(output_path, "wb") as handle:
            handle.write(b"fake pdf")
        return {"success": True, "pdf_path": output_path, "page_count": 1, "warnings": []}

    def fake_extract(_path):
        return rendered["text"]

    monkeypatch.setattr("callback.graphs.apply.nodes.render.render_resume", fake_render_resume)
    monkeypatch.setattr("callback.services.extractor.extract", fake_extract)

    section_map = SectionMap(
        contact=ContactInfo(name="Jane Dev"),
        summary="Python engineer",
        skills=SkillsSection(flat=["Python"]),
        experience=[
            ExperienceEntry(company="Co", role="SWE", bullets=["Built REST APIs with Python"]),
        ],
        projects=[
            ProjectEntry(
                name="Search Lab",
                description="Explored ranking systems",
                bullets=["Built prototype search APIs"],
            )
        ],
    )
    WikiStore().write_page(resume_label, "sections.json", section_map.model_dump_json())

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Vector Search"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {
            "section": "projects",
            "op": "replace",
            "target": "proj-0-b0",
            "value": "Built vector search ranking prototype for 250K documents",
        }
    ]
    result = submit_tailor(session_id=session_id, edits=edits)

    actual = {
        "status": result["status"],
        "edits_applied": result["data"]["edits_applied"],
        "edits_rejected": result["data"]["edits_rejected"],
        "keyword_matched": "Vector Search" in result["data"]["score_final"]["req_matched"],
        "keyword_unmatched": "Vector Search" in result["data"]["score_final"]["req_unmatched"],
        "rendered_project_edit": "Built vector search ranking prototype" in rendered["text"],
    }
    expected = {
        "status": "ok",
        "edits_applied": [0],
        "edits_rejected": [],
        "keyword_matched": True,
        "keyword_unmatched": False,
        "rendered_project_edit": True,
    }
    assert actual == expected


def test_submit_tailor_redirects_pdf_to_output_dir(tmp_path, monkeypatch):
    """output_dir redirects the PDF there; the run goes to the ledger, not into output_dir."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "redirect_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    output_dir = tmp_path / "sandbox_out"
    apps_dir = tmp_path / "applications"
    edits = [{"section": "summary", "op": "replace", "value": "Python engineer."}]
    result = submit_tailor(session_id=session_id, edits=edits, output_dir=str(output_dir))

    pdf_path = Path(result["data"]["pdf_path"])
    actual = {
        "status": result["status"],
        "pdf_in_output_dir": pdf_path.parent == output_dir,
        "pdf_exists": pdf_path.exists(),
        "no_pdf_in_apps_dir": list(apps_dir.glob("*.pdf")) == [],
        "no_json_in_output_dir": list(output_dir.glob("*.json")) == [],
        "ledger_has_run": _find_ledger_run(result) is not None,
    }
    assert actual == {
        "status": "ok",
        "pdf_in_output_dir": True,
        "pdf_exists": True,
        "no_pdf_in_apps_dir": True,
        "no_json_in_output_dir": True,
        "ledger_has_run": True,
    }


def test_submit_tailor_no_coverage_accepts_output_dir_without_error(tmp_path, monkeypatch):
    """no_coverage skips render (no PDF to produce), so output_dir is accepted but unused."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "no_cov_redirect_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    output_dir = tmp_path / "no_cov_out"
    result = submit_tailor(
        session_id=session_id, edits=[], no_coverage=True, output_dir=str(output_dir)
    )

    pdfs_anywhere = list((tmp_path / "applications").glob("*.pdf")) + list(output_dir.glob("*.pdf"))
    actual = {
        "status": result["status"],
        "no_coverage": result["data"]["outcome"]["no_coverage"],
        "pdf_path": result["data"]["pdf_path"],
        "no_pdf_written": pdfs_anywhere == [],
    }
    assert actual == {
        "status": "ok",
        "no_coverage": True,
        "pdf_path": None,
        "no_pdf_written": True,
    }


def test_submit_tailor_rejects_relative_output_dir(tmp_path, monkeypatch):
    """A relative output_dir is rejected up front (contract is an absolute path)."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "rel_dir_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [{"section": "summary", "op": "replace", "value": "Python engineer."}]
    result = submit_tailor(session_id=session_id, edits=edits, output_dir="relative/out")

    actual = {
        "status": result["status"],
        "stage": result["error"]["stage"],
        "code": result["error"]["code"],
        "retriable": result["error"]["retriable"],
        "session_id": result["session_id"],
    }
    assert actual == {
        "status": "error",
        "stage": "submit_tailor",
        "code": "invalid_output_dir",
        "retriable": True,
        "session_id": session_id,
    }


def test_submit_tailor_without_output_dir_writes_to_apps_dir(tmp_path, monkeypatch):
    """Default (no output_dir): PDF lands in apps_dir/<date>/<slug>/."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "default_dir_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    apps_dir = tmp_path / "applications"
    edits = [{"section": "summary", "op": "replace", "value": "Python engineer."}]
    result = submit_tailor(session_id=session_id, edits=edits)

    pdf_path = Path(result["data"]["pdf_path"])
    actual = {
        "status": result["status"],
        "pdf_in_dated_folder": pdf_path.parent.parent.parent == apps_dir,
        "pdf_exists": pdf_path.exists(),
    }
    assert actual == {"status": "ok", "pdf_in_dated_folder": True, "pdf_exists": True}


def test_submit_tailor_rejects_unwritable_output_dir(tmp_path, monkeypatch):
    """An output_dir that cannot be created returns invalid_output_dir, not a silent fallback."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "bad_dir_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    # mkdir fails because a regular file already occupies the parent path.
    blocker = tmp_path / "blocker"
    blocker.write_text("not a dir")
    bad_output_dir = blocker / "nested"

    edits = [{"section": "summary", "op": "replace", "value": "Python engineer."}]
    result = submit_tailor(session_id=session_id, edits=edits, output_dir=str(bad_output_dir))

    actual = {
        "status": result["status"],
        "stage": result["error"]["stage"],
        "code": result["error"]["code"],
        "retriable": result["error"]["retriable"],
        "session_id": result["session_id"],
        "no_pdf_written": list((tmp_path / "applications").glob("*.pdf")) == [],
    }
    assert actual == {
        "status": "error",
        "stage": "submit_tailor",
        "code": "invalid_output_dir",
        "retriable": True,
        "session_id": session_id,
        "no_pdf_written": True,
    }


def test_submit_tailor_returns_envelope_when_extractor_raises(tmp_path, monkeypatch):
    """parse_final catches a raising extractor and lands the session back at
    the tailor interrupt with a retriable pipeline_error, instead of stranding
    the thread at parse_final behind an unexpected_error."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "test_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)
    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    def broken_extract(path):
        raise RuntimeError("extractor: PDF yielded no text")

    monkeypatch.setattr("callback.services.extractor.extract", broken_extract)

    result = submit_tailor(session_id=session_id, edits=[])

    expected = {
        "status": "error",
        "error": {
            "stage": "submit_tailor",
            "code": "pipeline_error",
            "message": "parse_final: extract failed: extractor: PDF yielded no text",
            "retriable": True,
            "host_action": "report_and_wait",
        },
        "data": {"score_final": None, "pdf_path": None, "ledger_path": None},
        "session_id": session_id,
    }
    assert result == expected


def test_submit_tailor_can_be_retried_after_finalize_ledger_write_failure(tmp_path, monkeypatch):
    """A finalize OSError leaves the session at the tailor interrupt for a retry."""
    from callback.tools.submit_tailor import submit_tailor

    resume_label = "test_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    _make_section_map_and_write(resume_label)

    jd_json = json.dumps({"title": "SWE", "company": "Co", "required": ["Python", "Kubernetes"]})
    session_id = _run_to_tailor(tmp_path, jd_json, resume_label, monkeypatch)

    edits = [
        {"section": "summary", "op": "replace", "value": "Python + Kubernetes engineer."},
    ]

    real_connect = ledger.connect
    calls = {"n": 0}

    def flaky_connect(path=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise sqlite3.OperationalError("disk full")
        return real_connect(path)

    monkeypatch.setattr(ledger, "connect", flaky_connect)

    first = submit_tailor(session_id=session_id, edits=edits)
    assert first == {
        "status": "error",
        "error": {
            "stage": "submit_tailor",
            "code": "pipeline_error",
            "message": "finalize: cannot write ledger: disk full",
            "retriable": True,
            "host_action": "report_and_wait",
        },
        "data": {"score_final": None, "pdf_path": None, "ledger_path": None},
        "session_id": session_id,
    }

    second = submit_tailor(session_id=session_id, edits=edits)
    actual = {
        "status": second["status"],
        "pdf_exists": Path(second["data"]["pdf_path"]).exists(),
        "ledger_has_run": _find_ledger_run(second) is not None,
    }
    assert actual == {"status": "ok", "pdf_exists": True, "ledger_has_run": True}


def test_submit_tailor_artifacts_report_the_ledger_path(tmp_path):
    from callback.tools.submit_tailor import _submit_tailor_artifacts

    final = {"artifact_dir": str(tmp_path / "old"), "output_dir": str(tmp_path / "new")}

    assert _submit_tailor_artifacts(final) == {
        "pdf_path": None,
        "pdf_key": None,
        "ledger_path": str(paths.ledger_path()),
    }

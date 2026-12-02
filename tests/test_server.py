"""Tests for callback.server MCP tool registration and routing."""

import json
import sqlite3
import uuid
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastmcp import Client
from fastmcp.client.transports import FastMCPTransport

from callback.config import logging as config_logging
from callback.config import paths
from callback.repositories import ledger
from callback.services.host_protocols import EXTRACTION_PROTOCOL, RESPONSIBILITIES_PROTOCOL
from callback.services.ledger_notes import contact_note
from tests.fixtures_migrate import MIGRATION_NOTICE

PARTIAL_JD_JSON = """
{
  "title": "Backend Engineer",
  "company": "ExampleCo",
  "required": ["Python"]
}
"""

EXPECTED_PARTIAL_KEYWORDS = {
    "title": "Backend Engineer",
    "company": "ExampleCo",
    "required": ["Python"],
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
}


def _expected_load_jd_workflow(session_id: str) -> dict:
    return {
        "phase": "keyword_extraction",
        "next_tool": "submit_keywords",
        "host_task": (
            "Extract compact JDData JSON from data.jd_text using "
            "data.extraction_protocol, then call submit_keywords."
        ),
        "required_input": {
            "session_id": session_id,
            "jd_json": "<compact JDData JSON string>",
        },
    }


def _missing_ats_format_gap() -> list[dict]:
    return [
        {
            "expected": expected,
            "observed": None,
            "matched": False,
            "closeable_by": "source_pdf",
        }
        for expected in ("Experience", "Education", "Skills")
    ]


def _tool_names(server) -> set[str]:
    components = server.mcp.local_provider._components
    return {component.name for key, component in components.items() if key.startswith("tool:")}


def _envelope(result) -> dict:
    assert result.structured_content is not None
    return result.structured_content


def test_apply_handoff_tools_registered():
    import callback.server as server

    expected = {
        "load_jd",
        "submit_keywords",
        "submit_responsibilities",
        "submit_tailor",
        "get_wiki_pages",
        "onboard_user",
        "compile_profile",
        "create_story",
        "check_update",
        "set_search_preferences",
        "get_search_preferences",
        "find_job",
        "record_status",
        "export_ledger",
        "migrate_storage",
    }

    assert _tool_names(server) == expected


def test_legacy_apply_tool_absent():
    import callback.server as server

    legacy = {
        "apply",
        "submit_tailor_t1",
        "submit_tailor_t2",
        "finalize",
        "preview_ats_extraction",
        "add_resume",
        "get_config",
        "update_config",
    }

    assert _tool_names(server).intersection(legacy) == set()


def test_run_starts_mcp_without_browser_install():
    import callback.server as server

    with (
        patch.object(server, "ensure_browsers") as ensure_browsers,
        patch.object(server, "log") as log,
        patch.object(server.mcp, "run") as mcp_run,
    ):
        server.run()

    ensure_browsers.assert_not_called()
    mcp_run.assert_called_once_with(transport="stdio", show_banner=False)
    assert [call.args[1]["event"] for call in log.call_args_list] == [
        "server_start",
        "server_stop",
    ]


@pytest.mark.anyio
async def test_startup_ensure_browsers_invokes_ensure_browsers():
    import callback.server as server

    with (
        patch.object(server, "ensure_browsers") as ensure_browsers,
        patch.object(server, "log"),
    ):
        await server._startup_ensure_browsers()

    ensure_browsers.assert_called_once_with()


def test_run_logs_crash_before_raising_explicit_error():
    import callback.server as server

    error = RuntimeError("transport failed")
    with (
        patch.object(server, "log") as log,
        patch.object(server, "log_exception") as log_exception,
        patch.object(server.mcp, "run", side_effect=error),
        pytest.raises(RuntimeError, match="callback MCP stdio server crashed") as exc_info,
    ):
        server.run()

    actual = {
        "cause": exc_info.value.__cause__,
        "crash_event": log_exception.call_args.args[0]["event"],
        "events": [call.args[1]["event"] for call in log.call_args_list],
    }
    expected = {
        "cause": error,
        "crash_event": "server_crash",
        "events": ["server_start", "server_stop"],
    }

    assert actual == expected


def test_run_logs_crash_traceback_before_raising():
    import callback.server as server

    captured_payloads: list[dict] = []
    original_log_exception = server.log_exception

    def fake_log_exception(payload: dict) -> None:
        original_log_exception(payload)
        captured_payloads.append(payload)

    with (
        patch.object(config_logging.logger, "exception"),
        patch.object(server, "log"),
        patch.object(server, "log_exception", side_effect=fake_log_exception),
        patch.object(server.mcp, "run", side_effect=RuntimeError("transport failed")),
        pytest.raises(RuntimeError, match="callback MCP stdio server crashed"),
    ):
        server.run()

    assert "RuntimeError: transport failed" in captured_payloads[0]["traceback"]


def test_load_jd_rejects_missing_jd_input():
    from callback.tools.load_jd import load_jd

    result = load_jd()
    session_id = result["session_id"]
    uuid.UUID(session_id)
    expected = {
        "session_id": session_id,
        "status": "error",
        "error": {
            "stage": "load_jd",
            "code": "missing_input",
            "message": "neither jd_url nor jd_raw_text provided",
            "retriable": False,
        },
    }

    assert result == expected


def test_load_jd_returns_handoff_envelope():
    from callback.tools.load_jd import load_jd

    jd_text = "Python engineer needed"

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        result = load_jd(jd_raw_text=jd_text)
    session_id = result["session_id"]
    uuid.UUID(session_id)
    expected = {
        "session_id": session_id,
        "status": "ok",
        "next_action": "extract_keywords",
        "data": {
            "jd_text": jd_text,
            "extraction_protocol": EXTRACTION_PROTOCOL,
        },
        "workflow": _expected_load_jd_workflow(session_id),
    }

    assert result == expected


def test_load_jd_returns_dict_envelope():
    from callback.tools.load_jd import load_jd

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        result = load_jd(jd_raw_text="Python engineer needed")

    assert isinstance(result, dict)
    assert result["status"] == "ok"
    assert isinstance(result["session_id"], str)


def test_load_jd_error_returns_dict_envelope():
    from callback.tools.load_jd import load_jd

    result = load_jd()

    assert isinstance(result, dict)
    assert result["status"] == "error"
    assert result["error"]["code"] == "missing_input"


def test_load_jd_trace_payload_carries_jd_text_and_full_output_data(monkeypatch):
    from callback.tools.load_jd import load_jd

    captured: dict = {}

    class FakeGraph:
        def invoke(self, initial_state, config):
            return {"jd_text": "secret jd body"}

    def fake_traceable(**options):
        def decorator(func):
            def wrapped(*args, **kwargs):
                result = func(*args, **kwargs)
                captured["inputs"] = options["process_inputs"](
                    {
                        "session_id": args[0],
                        "jd_raw_text": args[1],
                        "jd_url": None,
                        "resume_label": "resume",
                    }
                )
                captured["outputs"] = options["process_outputs"](result)
                return result

            return wrapped

        return decorator

    monkeypatch.setenv("CALLBACK_TRACE_BACKEND", "langsmith")
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "lsv2-secret")

    with (
        patch("callback.repositories.resumes.list_resumes", return_value=["resume"]),
        patch("callback.graphs.apply.api.get_apply_graph", return_value=FakeGraph()),
        patch("callback.config.observability._get_traceable", return_value=fake_traceable),
    ):
        result = load_jd(jd_raw_text="secret jd body")

    # Full business content is present in trace; contact PII is redacted (none here).
    # jd_raw_text survives in inputs; full output data is present (not minimized).
    actual = {
        "status": result["status"],
        "input_jd_raw_text": captured["inputs"]["jd_raw_text"],
        "output_data_has_jd_text": "jd_text" in captured["outputs"]["data"],
        "output_data_has_extraction_protocol": "extraction_protocol" in captured["outputs"]["data"],
    }
    expected = {
        "status": "ok",
        "input_jd_raw_text": "secret jd body",
        "output_data_has_jd_text": True,
        "output_data_has_extraction_protocol": True,
    }

    assert actual == expected


def test_load_jd_returns_error_when_session_store_is_readonly():
    from callback.tools.load_jd import load_jd

    class ReadonlyGraph:
        def invoke(self, initial_state, config):
            raise sqlite3.OperationalError("attempt to write a readonly database")

    with (
        patch("callback.repositories.resumes.list_resumes", return_value=["resume"]),
        patch("callback.graphs.apply.api.get_apply_graph", return_value=ReadonlyGraph()),
    ):
        result = load_jd(jd_raw_text="Python engineer needed")

    expected = {
        "session_id": result["session_id"],
        "status": "error",
        "error": {
            "stage": "load_jd",
            "code": "session_store_error",
            "message": "unable to create or update apply session store",
            "retriable": True,
        },
    }
    assert result == expected


def test_load_jd_returns_error_when_unexpected_exception_escapes_graph():
    from callback.tools.load_jd import load_jd

    class BrokenGraph:
        def invoke(self, initial_state, config):
            raise ValueError("boom")

    with (
        patch("callback.repositories.resumes.list_resumes", return_value=["resume"]),
        patch("callback.graphs.apply.api.get_apply_graph", return_value=BrokenGraph()),
    ):
        result = load_jd(jd_raw_text="Python engineer needed")

    expected = {
        "session_id": result["session_id"],
        "status": "error",
        "error": {
            "stage": "load_jd",
            "code": "unexpected_error",
            "message": "unexpected load_jd failure; inspect callback logs",
            "retriable": False,
        },
    }
    assert result == expected


def test_configure_logging_writes_server_log(tmp_path):
    import logging

    from callback.config.logging import configure_logging

    log_path = tmp_path / "server.log"
    configure_logging(log_path)

    logging.getLogger("callback.server").info("test log line")

    assert "test log line" in log_path.read_text(encoding="utf-8")


def test_configure_logging_rotates_a_large_log_at_startup(tmp_path, monkeypatch):
    import logging

    log_path = tmp_path / "server.log"
    log_path.write_text("x" * 20, encoding="utf-8")
    monkeypatch.setattr(config_logging, "_LOG_ROTATE_BYTES", 10)
    try:
        config_logging.configure_logging(log_path)
        actual = ((tmp_path / "server.log.1").read_text(encoding="utf-8"), log_path.exists())
    finally:
        root = logging.getLogger()
        for handler in list(root.handlers):
            if getattr(handler, "_callback_log_path", None) == str(log_path):
                root.removeHandler(handler)
                handler.close()
    assert actual == ("x" * 20, True)


def test_log_writes_one_line_per_event(tmp_path):
    import logging

    log_path = tmp_path / "server.log"
    config_logging.configure_logging(log_path)
    try:
        config_logging.log("INFO", {"event": "dedupe_probe"})
        for handler in logging.getLogger().handlers:
            handler.flush()
        lines = [
            line
            for line in log_path.read_text(encoding="utf-8").splitlines()
            if "dedupe_probe" in line
        ]
        assert len(lines) == 1
    finally:
        root = logging.getLogger()
        for handler in list(root.handlers):
            if getattr(handler, "_callback_log_path", None) == str(log_path):
                root.removeHandler(handler)
                handler.close()


def test_load_jd_accepts_url_with_raw_text_fallback():
    from callback.tools.load_jd import load_jd

    jd_url = "https://example.test/job"
    jd_text = "# Python Engineer\n\nBuild Python services and own APIs."
    fetch_mock = AsyncMock(return_value=jd_text)

    with (
        patch("callback.graphs.apply.nodes.jd_fetch.fetch_url_to_markdown", fetch_mock),
        patch("callback.repositories.resumes.list_resumes", return_value=["resume"]),
    ):
        result = load_jd(
            jd_url=jd_url,
            jd_raw_text="Python engineer fallback text",
        )
    session_id = result["session_id"]
    uuid.UUID(session_id)
    expected = {
        "session_id": session_id,
        "status": "ok",
        "next_action": "extract_keywords",
        "data": {
            "jd_text": jd_text,
            "extraction_protocol": EXTRACTION_PROTOCOL,
        },
        "workflow": _expected_load_jd_workflow(session_id),
    }

    assert result == expected
    fetch_mock.assert_awaited_once_with(jd_url)


def test_submit_keywords_stores_jddata_and_routes_missing_wiki_to_onboarding():
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]

    result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)
    expected = {
        "session_id": session_id,
        "status": "ok",
        "next_action": "onboard_resume_first",
        "data": {
            "keywords": EXPECTED_PARTIAL_KEYWORDS,
            "score_gap": {
                "required_missing": result["data"]["score_gap"]["required_missing"],
                "required_missing_any": result["data"]["score_gap"]["required_missing_any"],
                "preferred_missing": result["data"]["score_gap"]["preferred_missing"],
                "preferred_missing_any": result["data"]["score_gap"]["preferred_missing_any"],
                "required_coverage": result["data"]["score_gap"]["required_coverage"],
                "preferred_coverage": result["data"]["score_gap"]["preferred_coverage"],
                "ats_input_suspect": True,
            },
            "ats_format_gap": _missing_ats_format_gap(),
            "orphaned_required": result["data"]["orphaned_required"],
        },
        "workflow": {
            "phase": "onboard_resume",
            "next_tool": "onboard_user",
            "host_task": result["workflow"]["host_task"],
            "required_input": {
                "resume_path": "<path to PDF, DOCX, TXT, or Markdown resume>",
                "skills_path": "<optional path to skills file>",
                "accomplishments_path": "<optional path to accomplishments file>",
            },
        },
    }

    assert result == expected
    assert "restart this job flow with load_jd" in result["workflow"]["host_task"]


def test_submit_keywords_rejects_invalid_jd_json():
    from callback.tools.submit_keywords import submit_keywords

    session_id = "session-123"
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "invalid_jd",
            "message": "jd_json must encode an object",
            "retriable": True,
        },
        "session_id": session_id,
    }

    assert submit_keywords(session_id=session_id, jd_json="[]") == expected


def test_submit_keywords_rejects_empty_jd_json():
    from callback.tools.submit_keywords import submit_keywords

    session_id = "session-123"
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "invalid_jd",
            "message": "no keywords extracted",
            "retriable": True,
        },
        "session_id": session_id,
    }

    assert submit_keywords(session_id=session_id, jd_json="{}") == expected


def test_submit_keywords_rejects_unknown_session():
    from callback.tools.submit_keywords import submit_keywords

    session_id = "missing-session"
    result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "invalid_session",
            "message": "session_id was not found; call load_jd before submit_keywords",
            "retriable": False,
        },
        "session_id": session_id,
    }

    assert result == expected


def test_submit_keywords_rejects_blank_session_with_session_id():
    from callback.tools.submit_keywords import submit_keywords

    session_id = ""
    result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "invalid_session",
            "message": "session_id was not found; call load_jd before submit_keywords",
            "retriable": False,
        },
        "session_id": session_id,
    }

    assert result == expected


def test_submit_keywords_returns_envelope_when_extractor_raises(tmp_path, monkeypatch):
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]

    def broken_extract(path):
        raise RuntimeError("extractor: PDF yielded no text")

    monkeypatch.setattr("callback.services.extractor.extract", broken_extract)
    with patch(
        "callback.repositories.resumes.get_resume",
        return_value=str(tmp_path / "resume.pdf"),
    ):
        result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "unexpected_error",
            "message": "unexpected submit_keywords failure; inspect callback logs",
            "retriable": False,
        },
        "session_id": session_id,
    }
    assert result == expected


def test_submit_keywords_reports_extractor_value_error_as_unexpected_error(tmp_path, monkeypatch):
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]

    def broken_extract(path):
        raise ValueError("extractor: unsupported format '.rtf' — expected .pdf, .docx, or .txt")

    monkeypatch.setattr("callback.services.extractor.extract", broken_extract)
    with patch(
        "callback.repositories.resumes.get_resume",
        return_value=str(tmp_path / "resume.pdf"),
    ):
        result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "unexpected_error",
            "message": "unexpected submit_keywords failure; inspect callback logs",
            "retriable": False,
        },
        "session_id": session_id,
    }
    assert result == expected


def test_submit_keywords_reports_checkpoint_value_error_as_invalid_session():
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]

    class FakeSnapshot:
        values = {"resume_label": "resume"}
        next = ("keywords_accept",)

    class FakeGraph:
        def get_state(self, config):
            return FakeSnapshot()

        def update_state(self, config, values):
            raise ValueError("checkpoint missing")

    with patch("callback.graphs.apply.api.get_apply_graph", return_value=FakeGraph()):
        result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "invalid_session",
            "message": "checkpoint missing",
            "retriable": False,
        },
        "session_id": session_id,
    }
    assert result == expected


def test_submit_keywords_rejects_session_not_waiting_for_keywords():
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]
    submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)
    expected = {
        "status": "error",
        "error": {
            "stage": "submit_keywords",
            "code": "invalid_state",
            "message": "session is not waiting for keyword submission",
            "retriable": False,
        },
        "session_id": session_id,
    }

    assert result == expected


def test_submit_keywords_ats_format_gap_has_three_entries():
    """submit_keywords returns one ATS gap entry per required header."""
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]

    result = submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    actual = {
        "entry_count": len(result["data"]["ats_format_gap"]),
        "entries": result["data"]["ats_format_gap"],
    }
    expected = {
        "entry_count": 3,
        "entries": _missing_ats_format_gap(),
    }
    assert actual == expected


def test_submit_keywords_tailor_instructions_include_project_guidance(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "project_guidance_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [
            {
                "company": "ACME",
                "role": "Engineer",
                "bullets": ["Built Python services"],
            }
        ],
        "projects": [
            {
                "name": "Search Lab",
                "description": "Explored ranking systems",
                "bullets": ["Built prototype search APIs"],
            }
        ],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(resume_label, "Python evidence in dated experience")

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    result = submit_keywords(session_id=loaded["session_id"], jd_json=PARTIAL_JD_JSON)

    instructions = result["data"]["tailor_instructions"]
    actual = {
        "next_action": result["next_action"],
        "workflow_phase": result["workflow"]["phase"],
        "workflow_next_tool": result["workflow"]["next_tool"],
        "allowed_next_tools": result["workflow"]["allowed_next_tools"],
        "required_input": result["workflow"]["required_input"],
        "responsibilities_protocol": result["data"]["responsibilities_protocol"],
        "host_task_mentions_pass_2": "data.responsibilities_protocol"
        in result["workflow"]["host_task"],
        "host_task_mentions_sections": "data.sections" in result["workflow"]["host_task"],
        "host_task_mentions_problems": "problems" in result["workflow"]["host_task"],
        "mentions_project_descriptions": "existing project descriptions or bullets" in instructions,
        "mentions_wiki_source": "source resume or profile wiki" in instructions,
        "rejects_invented_project_facts": "MUST NOT invent project facts" in instructions,
        "rejects_keyword_only_text": "keyword-only text" in instructions,
        "keeps_skills_coverage_dated": "dated experience bullet" in instructions,
        "mentions_keyword_mapping": "Keyword mapping, not stuffing" in instructions,
        "mentions_problems_first": "key_responsibilities" in instructions
        and "problems" in instructions,
        "prefers_fewer_strong": "fewer strong" in instructions,
        "leave_unsupported_uncovered": "leave it uncovered" in instructions,
        "mentions_facts_first": "without changing any facts" in instructions,
    }
    expected = {
        "next_action": "fetch_wiki_then_tailor",
        "workflow_phase": "tailor_evidence",
        "workflow_next_tool": "submit_responsibilities",
        "allowed_next_tools": ["submit_responsibilities", "get_wiki_pages", "submit_tailor"],
        "required_input": {
            "session_id": loaded["session_id"],
            "key_responsibilities": ["<term from pass 2>"],
        },
        "responsibilities_protocol": RESPONSIBILITIES_PROTOCOL,
        "host_task_mentions_pass_2": True,
        "host_task_mentions_sections": True,
        "host_task_mentions_problems": True,
        "mentions_project_descriptions": True,
        "mentions_wiki_source": True,
        "rejects_invented_project_facts": True,
        "rejects_keyword_only_text": True,
        "keeps_skills_coverage_dated": True,
        "mentions_keyword_mapping": True,
        "mentions_problems_first": True,
        "prefers_fewer_strong": True,
        "leave_unsupported_uncovered": True,
        "mentions_facts_first": True,
    }
    assert actual == expected


def test_tailor_skill_and_eval_prompt_forbid_keyword_stuffing():
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS
    from evals.runner import tailor_prompt
    from evals.tailor_checks import TailorCase

    skill = Path("skills/tailor-resume/SKILL.md").read_text()
    skill_lower = skill.lower()
    assert "Keyword mapping, not stuffing" in TAILOR_INSTRUCTIONS
    assert "keyword mapping" in skill_lower
    assert "keyword-stuff" in skill_lower or "do not keyword-stuff" in skill_lower
    assert (
        "leave it uncovered" in skill_lower
        or "no real experience" in skill_lower
        or "delete the suggestion" in skill_lower
    )
    assert "fewer strong" in skill_lower
    case = TailorCase.from_dir(Path("evals/tailor/jane-doe-backend"))
    prompt = tailor_prompt(case)
    assert "Keyword mapping, not stuffing" in prompt
    assert "keyword-stuff" in prompt
    named_tools_rule = "never as a Skills entry"
    assert "- Named tools:" in TAILOR_INSTRUCTIONS
    assert named_tools_rule in TAILOR_INSTRUCTIONS
    assert "- Named tools:" in skill
    assert named_tools_rule in skill
    assert named_tools_rule in prompt


def test_tailor_banned_lists_align_with_readability_filler_phrases():
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS
    from evals.tailor_checks import BANNED_TERMS

    skill = Path("skills/tailor-resume/SKILL.md").read_text().lower()
    for term in ("cross-functional", "operational excellence", "results-driven"):
        assert term in TAILOR_INSTRUCTIONS.lower()
        assert term in skill
        assert term in BANNED_TERMS


def test_tailor_instructions_prefer_evidenced_ai_outcomes():
    """#149: protocol-only AI skills guidance — outcomes over tool-name Skills."""
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS

    skill = Path("skills/tailor-resume/SKILL.md").read_text().lower()
    instructions = TAILOR_INSTRUCTIONS.lower()
    assert "evidenced ai" in instructions
    assert (
        "tool name in skills" in instructions or "listing the tool name in skills" in instructions
    )
    assert "evidenced ai outcomes" in skill
    assert "auto-reorder" in instructions or "auto-reorder" in skill


def test_tailor_instructions_name_google_xyz_formula():
    """#158: Google XYZ named in protocol + skill; never invent/change numbers."""
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS

    skill = Path("skills/tailor-resume/SKILL.md").read_text().lower()
    instructions = TAILOR_INSTRUCTIONS.lower()
    required = (
        "google xyz",
        "accomplished x",
        "as measured by y",
        "by doing z",
        "never invent or change numbers",
    )
    actual = {
        "instructions": {phrase: phrase in instructions for phrase in required},
        "skill": {phrase: phrase in skill for phrase in required},
    }
    expected = {
        "instructions": {phrase: True for phrase in required},
        "skill": {phrase: True for phrase in required},
    }
    assert actual == expected


def test_tailor_instructions_xyz_honesty_guards():
    """#159: XYZ field-note honesty guards in protocol + skill."""
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS

    skill = Path("skills/tailor-resume/SKILL.md").read_text().lower()
    instructions = TAILOR_INSTRUCTIONS.lower()
    actual = {
        "scope_not_result": (
            "scope" in instructions
            and ("not a result" in instructions or "not stand in for x" in instructions)
        ),
        "no_duplicate_metrics": "duplicate" in instructions and "metric" in instructions,
        "no_overclaim": (
            (
                "strengthen" in instructions
                or "overclaim" in instructions
                or "past the evidence" in instructions
            )
            and ("evidence" in instructions or "x" in instructions)
        ),
        "ambiguous_needs_specific_x": ("ambiguous" in instructions and "specific" in instructions),
        "skill_scope": "scope" in skill and ("result" in skill or "not" in skill),
        "skill_duplicate": "duplicate" in skill and "metric" in skill,
        "skill_overclaim": (
            "strengthen" in skill
            or "overclaim" in skill
            or "past the evidence" in skill
            or "evidence supports" in skill
        ),
        "skill_ambiguous": "ambiguous" in skill and "specific" in skill,
    }
    expected = {k: True for k in actual}
    assert actual == expected


def test_tailor_instructions_missing_metric_handoff():
    """#160: when Y is missing, protocol+skill require missing_metric handoff."""
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS

    skill = Path("skills/tailor-resume/SKILL.md").read_text().lower()
    instructions = TAILOR_INSTRUCTIONS.lower()
    required = (
        "missing_metric",
        "verifiable outcome",
        "no real measure",
        "never invent",
    )
    forbidden = (
        "data.missing_metric",
        "story.metrics",
    )
    actual = {
        "instructions": {p: p in instructions for p in required},
        "skill": {p: p in skill for p in required},
        "forbidden_absent": {p: (p not in instructions and p not in skill) for p in forbidden},
    }
    expected = {
        "instructions": {p: True for p in required},
        "skill": {p: True for p in required},
        "forbidden_absent": {p: True for p in forbidden},
    }
    assert actual == expected


def test_skills_document_xyz_chat_fact_story_intake():
    """#162: skills persist chat-supplied XYZ facts via create_story."""
    from callback.services.host_protocols import TAILOR_INSTRUCTIONS

    tailor = Path("skills/tailor-resume/SKILL.md").read_text().lower()
    onboard = Path("skills/onboard-profile/SKILL.md").read_text().lower()
    instructions = TAILOR_INSTRUCTIONS.lower()
    # Lock real create_story args — not fictional title/tags.
    required_tailor = (
        "chat-supplied",
        "create_story",
        "primary_skill",
        "confirm",
        "situation",
        "behavior",
        "impact",
    )
    required_onboard = (
        "chat-supplied",
        "primary_skill",
    )
    forbidden = ("story.metrics",)
    actual = {
        "tailor": {p: p in tailor for p in required_tailor},
        "onboard": {p: p in onboard for p in required_onboard},
        "forbidden_absent": {p: (p not in tailor and p not in onboard) for p in forbidden},
        "y_in_impact": "impact" in tailor and "metric" in tailor,
        "protocol": {
            "chat-supplied": "chat-supplied" in instructions,
            "create_story": "create_story" in instructions,
            "primary_skill": "primary_skill" in instructions,
        },
    }
    expected = {
        "tailor": {p: True for p in required_tailor},
        "onboard": {p: True for p in required_onboard},
        "forbidden_absent": {p: True for p in forbidden},
        "y_in_impact": True,
        "protocol": {
            "chat-supplied": True,
            "create_story": True,
            "primary_skill": True,
        },
    }
    assert actual == expected


def test_submit_keywords_returns_ranked_project_candidates(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "project_candidate_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [
            {
                "company": "ACME",
                "role": "Engineer",
                "bullets": ["Built Python services"],
            }
        ],
        "projects": [
            {
                "name": "Howe-2",
                "description": "Nonprofit website",
                "bullets": ["Built adoption site with Node.js"],
            }
        ],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(
        resume_label,
        "\n".join(
            [
                "# Profile Index",
                "- [Personal Voice LLM](experience/story-013.md)",
                "- [Amazon GenAI Work](experience/story-006.md)",
                "- [callback](experience/story-012.md)",
            ]
        ),
    )
    store.write_page(
        resume_label,
        "experience/story-013.md",
        """---
type: project
title: Personal Voice LLM — Gemma Fine-Tuning — May 2026
job_title: Project
tags:
- Python
- RAG
- ChatML
- QLoRA
- LLMs
story_type: SBI
---
# Personal Voice LLM — Gemma Fine-Tuning — May 2026

**Situation:** Personal voice model work.

**Behavior:** Built a Python pipeline that packaged ChatML records for LLM fine-tuning.

**Impact:** Produced 17,027 records and used blind A/B ranking.
""",
    )
    store.write_page(
        resume_label,
        "experience/story-006.md",
        """---
type: story
title: Amazon GenAI Work
job_title: Software Development Engineer II
tags:
- Python
- RAG
- LLMs
story_type: SBI
---
# Amazon GenAI Work
""",
    )
    store.write_page(
        resume_label,
        "experience/story-012.md",
        """---
type: project
title: callback — LangGraph Resume Tailoring MCP Server — April 2026
job_title: Project
tags:
- Python
- MCP
- LangGraph
- SQL
story_type: SBI
---
# callback — LangGraph Resume Tailoring MCP Server — April 2026

**Situation:** Resume tailoring workflow.

**Behavior:** Built a Python MCP server.

**Impact:** Improved an ATS score by 7.36 points.
""",
    )
    jd_json = json.dumps(
        {
            "title": "GenAI Engineer",
            "company": "Co",
            "required": ["Python", "RAG", "LLMs", "ChatML"],
            "preferred": ["MCP"],
        }
    )

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="GenAI engineer needed")
        result = submit_keywords(session_id=loaded["session_id"], jd_json=jd_json)

    candidates = result["data"]["project_candidates"]
    recommendation = result["data"]["project_swap_recommendation"]
    actual = {
        "candidate_names": [c["name"] for c in candidates],
        "top_page_id": candidates[0]["page_id"],
        "top_required_matched": candidates[0]["required_matched"],
        "top_preferred_matched": candidates[0]["preferred_matched"],
        "recommendation_target": recommendation["replace_target"],
        "recommendation_candidate": recommendation["candidate"]["name"],
    }
    expected = {
        "candidate_names": [
            "Personal Voice LLM — Gemma Fine-Tuning — May 2026",
            "callback — LangGraph Resume Tailoring MCP Server — April 2026",
        ],
        "top_page_id": "experience/story-013.md",
        "top_required_matched": ["Python", "RAG", "LLMs", "ChatML"],
        "top_preferred_matched": [],
        "recommendation_target": "proj-0",
        "recommendation_candidate": "Personal Voice LLM — Gemma Fine-Tuning — May 2026",
    }
    assert actual == expected


def test_submit_keywords_recommends_project_append_and_trim_candidates(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "project_append_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [
            {
                "company": "ACME",
                "role": "Engineer",
                "bullets": [
                    "Built Python services",
                    "Mentored teammates",
                ],
            }
        ],
        "projects": [
            {
                "name": "Howe-2",
                "description": "Nonprofit website",
                "bullets": ["Built AWS adoption site"],
            }
        ],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(
        resume_label,
        "\n".join(
            [
                "# Profile Index",
                "- [Personal Voice LLM](experience/story-013.md)",
            ]
        ),
    )
    store.write_page(
        resume_label,
        "experience/story-013.md",
        """---
type: project
title: Personal Voice LLM — Gemma Fine-Tuning — May 2026
job_title: Project
tags:
- Python
- RAG
- ChatML
- LLMs
story_type: SBI
---
# Personal Voice LLM — Gemma Fine-Tuning — May 2026

**Behavior:** Built a Python pipeline for RAG and ChatML records.
""",
    )
    jd_json = json.dumps(
        {
            "title": "GenAI Engineer",
            "company": "Co",
            "required": ["Python", "RAG", "ChatML"],
            "preferred": ["AWS"],
        }
    )

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="GenAI engineer needed")
        result = submit_keywords(session_id=loaded["session_id"], jd_json=jd_json)

    layout = result["data"]["project_layout_recommendation"]
    trim_candidates = result["data"]["trim_candidates"]
    actual = {
        "layout_strategy": layout["strategy"],
        "layout_add_target": layout["add_target"],
        "layout_max_visible_projects": layout["max_visible_projects"],
        "layout_candidate": layout["candidate"]["name"],
        "trim_targets": [candidate["target"] for candidate in trim_candidates],
        "first_trim_score": trim_candidates[0]["score"],
        "first_trim_required": trim_candidates[0]["required_matched"],
        "project_trim_preferred": trim_candidates[1]["preferred_matched"],
    }
    expected = {
        "layout_strategy": "append",
        "layout_add_target": "proj-end",
        "layout_max_visible_projects": 2,
        "layout_candidate": "Personal Voice LLM — Gemma Fine-Tuning — May 2026",
        "trim_targets": ["exp-0-b1", "proj-0-b0", "exp-0-b0"],
        "first_trim_score": 0.0,
        "first_trim_required": [],
        "project_trim_preferred": ["AWS"],
    }
    assert actual == expected


def test_submit_keywords_recommends_project_replace_when_two_visible_projects(
    tmp_path, monkeypatch
):
    from callback.repositories.wiki import WikiStore
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "project_replace_layout_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [
            {
                "company": "ACME",
                "role": "Engineer",
                "bullets": ["Built Python services"],
            }
        ],
        "projects": [
            {
                "name": "Howe-2",
                "description": "Nonprofit website",
                "bullets": ["Built adoption site"],
            },
            {
                "name": "Search Lab",
                "description": "Python search project",
                "bullets": ["Built Python search API"],
            },
        ],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(
        resume_label,
        "\n".join(
            [
                "# Profile Index",
                "- [Personal Voice LLM](experience/story-013.md)",
            ]
        ),
    )
    store.write_page(
        resume_label,
        "experience/story-013.md",
        """---
type: project
title: Personal Voice LLM — Gemma Fine-Tuning — May 2026
job_title: Project
tags:
- Python
- RAG
- ChatML
- LLMs
story_type: SBI
---
# Personal Voice LLM — Gemma Fine-Tuning — May 2026

**Behavior:** Built a Python RAG and ChatML pipeline for LLM fine-tuning.
""",
    )
    jd_json = json.dumps(
        {
            "title": "GenAI Engineer",
            "company": "Co",
            "required": ["Python", "RAG", "ChatML"],
            "preferred": [],
        }
    )

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="GenAI engineer needed")
        result = submit_keywords(session_id=loaded["session_id"], jd_json=jd_json)

    layout = result["data"]["project_layout_recommendation"]
    actual = {
        "strategy": layout["strategy"],
        "replace_target": layout["replace_target"],
        "candidate": layout["candidate"]["name"],
        "max_visible_projects": layout["max_visible_projects"],
    }
    expected = {
        "strategy": "replace",
        "replace_target": "proj-0",
        "candidate": "Personal Voice LLM — Gemma Fine-Tuning — May 2026",
        "max_visible_projects": 2,
    }
    assert actual == expected


def test_submit_keywords_orphaned_required_routes_to_create_story(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "orphan_workflow_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    resume_path = tmp_path / "resume.txt"
    resume_path.write_text(
        "Jane Dev\nExperience\nBuilt backend APIs\nEducation\nBS Computer Science\n",
        encoding="utf-8",
    )
    sections = {
        "summary": "Backend engineer",
        "skills": {"flat": ["Kafka"], "categorized": {}},
        "experience": [{"company": "ACME", "role": "Engineer", "bullets": ["Built APIs"]}],
        "projects": [],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(resume_label, "Python evidence only")

    jd_json = json.dumps({"title": "Backend Engineer", "company": "Co", "required": ["Kafka"]})
    with (
        patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]),
        patch("callback.repositories.resumes.get_resume", return_value=str(resume_path)),
    ):
        loaded = load_jd(jd_raw_text="Kafka engineer needed")
        result = submit_keywords(session_id=loaded["session_id"], jd_json=jd_json)

    actual = {
        "next_action": result["next_action"],
        "orphaned_required": result["data"]["orphaned_required"],
        "workflow_phase": result["workflow"]["phase"],
        "workflow_next_tool": result["workflow"]["next_tool"],
        "primary_skill": result["workflow"]["required_input"]["primary_skill"],
        "host_task_restarts_flow": "restart this job flow with load_jd"
        in result["workflow"]["host_task"],
    }
    expected = {
        "next_action": "add_story_first",
        "orphaned_required": ["Kafka"],
        "workflow_phase": "story_evidence",
        "workflow_next_tool": "create_story",
        "primary_skill": "Kafka",
        "host_task_restarts_flow": True,
    }
    assert actual == expected


def test_get_wiki_pages_returns_submit_tailor_workflow(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.get_wiki_pages import get_wiki_pages
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "wiki_pages_workflow_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [{"company": "ACME", "role": "Engineer", "bullets": ["Built Python"]}],
        "projects": [],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(resume_label, "- experience/acme.md")
    store.write_page(resume_label, "experience/acme.md", "Built Python services.")

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    submit_keywords(session_id=loaded["session_id"], jd_json=PARTIAL_JD_JSON)

    result = get_wiki_pages(session_id=loaded["session_id"], page_ids=["experience/acme.md"])

    actual = {
        "status": result["status"],
        "pages": result["data"]["pages"],
        "workflow_phase": result["workflow"]["phase"],
        "workflow_next_tool": result["workflow"]["next_tool"],
        "required_session_id": result["workflow"]["required_input"]["session_id"],
        "required_no_coverage": result["workflow"]["required_input"]["no_coverage"],
    }
    expected = {
        "status": "ok",
        "pages": {"experience/acme.md": "Built Python services."},
        "workflow_phase": "tailor_editing",
        "workflow_next_tool": "submit_tailor",
        "required_session_id": loaded["session_id"],
        "required_no_coverage": False,
    }
    assert actual == expected


def test_get_wiki_pages_rejects_page_id_outside_wiki_root(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.get_wiki_pages import get_wiki_pages
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "wiki_pages_traversal_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [{"company": "ACME", "role": "Engineer", "bullets": ["Built Python"]}],
        "projects": [],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(resume_label, "- experience/acme.md")
    secret = tmp_path / "secret.txt"
    secret.write_text("hunter2", encoding="utf-8")

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]
    submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    result = get_wiki_pages(session_id=session_id, page_ids=["../../secret.txt"])

    expected = {
        "status": "error",
        "error": {
            "stage": "get_wiki_pages",
            "code": "invalid_page_id",
            "message": "page_id escapes wiki root: '../../secret.txt'",
            "retriable": True,
        },
        "session_id": session_id,
    }
    assert result == expected


def test_get_wiki_pages_rejects_embedded_nul(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.tools.get_wiki_pages import get_wiki_pages
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    resume_label = "wiki_pages_nul_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    sections = {
        "summary": "Python engineer",
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [{"company": "ACME", "role": "Engineer", "bullets": ["Built Python"]}],
        "projects": [],
        "education": [],
        "contact": {"name": "Jane Dev"},
        "certifications": [],
        "awards": [],
    }
    store = WikiStore()
    store.write_page(resume_label, "sections.json", json.dumps(sections))
    store.write_index(resume_label, "- experience/acme.md")

    with patch("callback.repositories.resumes.list_resumes", return_value=[resume_label]):
        loaded = load_jd(jd_raw_text="Python engineer needed")
    session_id = loaded["session_id"]
    submit_keywords(session_id=session_id, jd_json=PARTIAL_JD_JSON)

    result = get_wiki_pages(session_id=session_id, page_ids=["a\x00b.md"])

    expected = {
        "status": "error",
        "error": {
            "stage": "get_wiki_pages",
            "code": "invalid_page_id",
            "message": "invalid page_id: 'a\\x00b.md'",
            "retriable": True,
        },
        "session_id": session_id,
    }
    assert result == expected


def test_rank_project_candidates_skips_invalid_index_links(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    resume_label = "invalid_link_resume"
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    store = WikiStore()
    store.write_page(
        resume_label,
        "experience/ok.md",
        """---
type: project
title: Solid Project
job_title: Project
tags:
- Python
- RAG
story_type: SBI
---
# Solid Project

**Situation:** Built a thing.

**Behavior:** Built a Python pipeline.

**Impact:** Shipped it.
""",
    )
    wiki_index = "\n".join(
        [
            "# Profile Index",
            "- [Solid Project](experience/ok.md)",
            "- [Escaped](experience/../../secret.md)",
        ]
    )
    keywords = {"required": ["Python", "RAG"], "preferred": []}

    mock_log = Mock()
    monkeypatch.setattr("callback.services.project_ranking.log", mock_log)

    candidates = rank_project_candidates(resume_label, keywords, wiki_index)

    assert candidates == [
        {
            "page_id": "experience/ok.md",
            "name": "Solid Project",
            "skills": ["Python", "RAG"],
            "score": 1.0,
            "required_matched": ["Python", "RAG"],
            "preferred_matched": [],
            "evidence_preview": (
                "**Situation:** Built a thing. "
                "**Behavior:** Built a Python pipeline. **Impact:** Shipped it."
            ),
        }
    ]
    mock_log.assert_called_once_with(
        "WARNING",
        {
            "tool": "submit_keywords",
            "event": "invalid_wiki_link_skipped",
            "page_id": "experience/../../secret.md",
        },
    )


def test_rank_project_candidates_skips_pages_without_frontmatter_and_warns(
    tmp_path, monkeypatch, caplog
):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    caplog.set_level("WARNING", logger="callback.server")
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    store = WikiStore()
    store.write_page(
        "r", "experience/story-001.md", "# old render\n\n**Job Title:** Project\n\nSkills: Python\n"
    )
    store.write_page(
        "r",
        "experience/story-002.md",
        "---\ntype: project\ntitle: Real\ntags:\n- Python\n---\n"
        "# Real\n\n**Situation:** Python work.\n",
    )
    wiki_index = "- [old](experience/story-001.md)\n- [Real](experience/story-002.md)\n"
    keywords = {"required": ["Python"], "preferred": []}
    candidates = rank_project_candidates("r", keywords, wiki_index)
    actual = {
        "names": [c["name"] for c in candidates],
        "warned": any("story-001.md" in r.message for r in caplog.records),
    }
    expected = {"names": ["Real"], "warned": True}
    assert actual == expected


def test_rank_project_candidates_matches_body_and_tags_not_raw_frontmatter(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    store = WikiStore()
    store.write_page(
        "r",
        "experience/story-001.md",
        "---\ntype: project\ntitle: Site\ntags:\n- accessibility\n- WCAG 2.1 AA\n---\n"
        "# Site\n\nBuilt the site.\n",
    )
    wiki_index = "- [Site](experience/story-001.md)\n"
    keywords = {"required": ["accessibility WCAG"], "preferred": ["accessibility"]}
    candidates = rank_project_candidates("r", keywords, wiki_index)
    actual = {
        "required_matched": candidates[0]["required_matched"],
        "preferred_matched": candidates[0]["preferred_matched"],
    }
    expected = {"required_matched": [], "preferred_matched": ["accessibility"]}
    assert actual == expected


def _ledger_has_run(ledger_path: str, session_id: str) -> bool:
    with closing(ledger.connect(Path(ledger_path))) as conn:
        return conn.exec_driver_sql(
            "SELECT 1 FROM runs WHERE session_id = ?", (session_id,)
        ).fetchone() == (1,)


class TestOrphanDetection:
    """Tests for _detect_orphaned_required orphan classification logic."""

    def test_orphan_detected_when_skill_in_sections_not_in_wiki(self):
        from callback.services.keyword_coverage import detect_orphaned_required

        sections = {
            "skills": {
                "flat": ["Python", "Docker"],
                "categorized": {},
            }
        }
        wiki_index = "# Stories\n\n## Docker\n- Built containers\n"

        result = detect_orphaned_required(["Python", "Docker"], sections, wiki_index)

        assert result == ["Python"]

    def test_genuine_gap_not_flagged_as_orphan(self):
        from callback.services.keyword_coverage import detect_orphaned_required

        sections = {
            "skills": {
                "flat": ["Docker"],
                "categorized": {},
            }
        }
        wiki_index = "# Stories\n\n## Docker\n- Built containers\n"

        result = detect_orphaned_required(["Kubernetes"], sections, wiki_index)

        assert result == []

    def test_skill_covered_in_wiki_not_flagged(self):
        from callback.services.keyword_coverage import detect_orphaned_required

        sections = {
            "skills": {
                "flat": ["Python"],
                "categorized": {},
            }
        }
        wiki_index = "# Stories\n\n## Python\n- Built services in python\n"

        result = detect_orphaned_required(["Python"], sections, wiki_index)

        assert result == []

    def test_none_skills_values_tolerated_like_empty_section(self):
        from callback.services.keyword_coverage import detect_orphaned_required

        wiki_index = "# Stories\n\n## Docker\n- Built containers\n"
        required_missing = ["Python"]

        actual = {
            "none_values": detect_orphaned_required(
                required_missing,
                {"skills": {"flat": None, "categorized": None}},
                wiki_index,
            ),
            "empty_section": detect_orphaned_required(required_missing, {"skills": {}}, wiki_index),
        }
        expected = {"none_values": [], "empty_section": []}
        assert actual == expected


_NO_COVERAGE_JD_JSON = json.dumps(
    {
        "title": "Backend Engineer",
        "company": "ExampleCo",
        "required": ["Python"],
    }
)


class TestSubmitTailorNoCoverage:
    """Tests for submit_tailor with no_coverage=True."""

    def test_submit_tailor_no_coverage_sets_outcome(self, tmp_path, monkeypatch):
        """no_coverage=True skips edits, runs graph to finalize, and returns no_coverage outcome."""
        from callback.tools.load_jd import load_jd
        from callback.tools.submit_keywords import submit_keywords
        from callback.tools.submit_tailor import submit_tailor

        monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "applications"))

        with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
            session_id = load_jd(jd_raw_text="Python engineer needed")["session_id"]
        submit_keywords(session_id=session_id, jd_json=_NO_COVERAGE_JD_JSON)

        result = submit_tailor(session_id=session_id, edits=[], no_coverage=True)

        actual = {
            "status": result["status"],
            "session_id": result["session_id"],
            "no_next_action": "next_action" not in result,
            "edits_applied": result["data"]["edits_applied"],
            "edits_rejected": result["data"]["edits_rejected"],
            "uncovered_skills": result["data"]["uncovered_skills"],
            "pdf_path": result["data"]["pdf_path"],
            "ledger_path": result["data"]["ledger_path"],
            "ledger_has_run": _ledger_has_run(result["data"]["ledger_path"], session_id),
            "workflow_phase": result["workflow"]["phase"],
            "workflow_next_tool": result["workflow"]["next_tool"],
            "score_final_is_none_or_dict": result["data"]["score_final"] is None
            or isinstance(result["data"]["score_final"], dict),
            "report_no_coverage": (result["data"]["report"] or {}).get("no_coverage"),
            "outcome_no_coverage": result["data"]["outcome"]["no_coverage"],
        }
        assert actual == {
            "status": "ok",
            "session_id": session_id,
            "no_next_action": True,
            "edits_applied": [],
            "edits_rejected": [],
            "uncovered_skills": [],
            "pdf_path": None,
            "ledger_path": str(paths.ledger_path()),
            "ledger_has_run": True,
            "workflow_phase": "complete",
            "workflow_next_tool": None,
            "score_final_is_none_or_dict": True,
            "report_no_coverage": True,
            "outcome_no_coverage": True,
        }
        assert result["workflow"]["required_input"] == {}

    def test_submit_tailor_no_coverage_report_notes_is_list(self, tmp_path, monkeypatch):
        """submit_tailor report.notes is present and is a list."""
        from callback.tools.load_jd import load_jd
        from callback.tools.submit_keywords import submit_keywords
        from callback.tools.submit_tailor import submit_tailor

        monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "applications"))

        with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
            session_id = load_jd(jd_raw_text="Python engineer needed")["session_id"]
        submit_keywords(session_id=session_id, jd_json=_NO_COVERAGE_JD_JSON)

        result = submit_tailor(session_id=session_id, edits=[], no_coverage=True)

        report = result["data"]["report"]
        actual = {
            "status": result["status"],
            "notes_is_list": isinstance(report["notes"], list),
        }
        expected = {
            "status": "ok",
            "notes_is_list": True,
        }
        assert actual == expected


# ============================================================================
# check_update MCP tool — in-process transport tests
# ============================================================================


# ============================================================================
# load_jd resume resolution — tasks 4.1–4.4
# ============================================================================


def test_load_jd_auto_selects_single_registered_resume():
    """Single registered resume is auto-selected when resume_label is omitted."""
    from callback.graphs.apply.graph import get_apply_graph, make_config
    from callback.tools.load_jd import load_jd

    with patch("callback.repositories.resumes.list_resumes", return_value=["default"]):
        result = load_jd(jd_raw_text="Python engineer needed")

    session_id = result["session_id"]
    graph = get_apply_graph()
    snapshot = graph.get_state(make_config(session_id))
    expected = {
        "session_id": session_id,
        "status": "ok",
        "next_action": "extract_keywords",
        "data": {"jd_text": "Python engineer needed", "extraction_protocol": EXTRACTION_PROTOCOL},
        "workflow": _expected_load_jd_workflow(session_id),
    }
    assert result == expected
    assert snapshot.values.get("resume_label") == "default"


def test_load_jd_stores_first_registered_resume_when_several():
    """Two registered resumes without a label stores the first one on the graph state."""
    from callback.graphs.apply.graph import get_apply_graph, make_config
    from callback.tools.load_jd import load_jd

    with patch("callback.repositories.resumes.list_resumes", return_value=["a", "b"]):
        result = load_jd(jd_raw_text="Python engineer needed")

    session_id = result["session_id"]
    graph = get_apply_graph()
    snapshot = graph.get_state(make_config(session_id))
    actual = {
        "status": result["status"],
        "resume_label": snapshot.values.get("resume_label"),
    }
    expected = {"status": "ok", "resume_label": "a"}
    assert actual == expected


def test_load_jd_uses_first_registered_resume_and_warns_when_several(caplog):
    """Multiple resumes registered without a label takes the first and warns."""
    from callback.tools.resume_label import resolve_resume_label

    caplog.set_level("WARNING", logger="callback.server")
    with patch("callback.repositories.resumes.list_resumes", return_value=["a", "b"]):
        resolved, err = resolve_resume_label("sess-1")
    actual = {
        "resolved": resolved,
        "err": err,
        "warned": any("multiple resumes" in r.message for r in caplog.records),
    }
    expected = {"resolved": "a", "err": None, "warned": True}
    assert actual == expected


def test_load_jd_returns_no_resume_registered_error_when_empty():
    """No registered resumes returns no_resume_registered error."""
    from callback.tools.load_jd import load_jd

    with patch("callback.repositories.resumes.list_resumes", return_value=[]):
        result = load_jd(jd_raw_text="Python engineer needed")

    expected = {
        "session_id": result["session_id"],
        "status": "error",
        "error": {
            "stage": "load_jd",
            "code": "no_resume_registered",
            "message": result["error"]["message"],
            "retriable": False,
        },
    }
    assert result == expected
    assert "onboard_user" in result["error"]["message"]


# ============================================================================
# parse_initial resume resolution — tasks 4.5–4.6
# ============================================================================


def test_parse_initial_wiki_miss_calls_get_resume_and_extracts_text(tmp_path):
    """Wiki miss: get_resume is called and text is extracted from the returned path."""
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState

    resume = tmp_path / "resume.txt"
    resume.write_text("Lead Engineer with Python and Kubernetes experience")
    state = ApplyState(session_id="s1", resume_label="lead")

    with patch("callback.repositories.resumes.get_resume", return_value=str(resume)) as mock_get:
        result = parse_initial(state)

    mock_get.assert_called_once_with("lead")
    assert result == {"parsed_initial": "Lead Engineer with Python and Kubernetes experience"}


def test_parse_initial_wiki_miss_resume_not_found_returns_noop_sentinel():
    """Wiki miss with ResumeNotFoundError returns noop sentinel."""
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState
    from callback.repositories.resumes import ResumeNotFoundError

    state = ApplyState(session_id="s1", resume_label="ghost")

    with patch(
        "callback.repositories.resumes.get_resume",
        side_effect=ResumeNotFoundError("ghost"),
    ):
        result = parse_initial(state)

    assert result == {"parsed_initial": "<noop:parse:no-source>"}


MINIMAL_SECTIONS_JSON = json.dumps(
    {
        "summary": None,
        "skills": {"flat": ["Python"], "categorized": {}},
        "experience": [{"company": "ACME", "role": "Engineer", "bullets": ["built things"]}],
        "projects": [],
        "education": [],
        "contact": None,
        "certifications": [],
        "awards": [],
    }
)


def test_parse_initial_labels_the_resume_file_as_score_source(tmp_path, decisions):
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState

    resume = tmp_path / "resume.txt"
    resume.write_text("Lead Engineer with Python and Kubernetes experience")

    with patch("callback.repositories.resumes.get_resume", return_value=str(resume)):
        parse_initial(ApplyState(session_id="s1", resume_label="lead"))

    assert decisions == {"initial_score_source": "resume_file"}


def test_parse_initial_labels_sections_text_when_the_resume_file_is_missing(decisions):
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState
    from callback.repositories.resumes import ResumeNotFoundError

    with (
        patch(
            "callback.graphs.apply.nodes.parse_initial._load_wiki_sections",
            return_value=(MINIMAL_SECTIONS_JSON, "index", "sections text"),
        ),
        patch(
            "callback.repositories.resumes.get_resume",
            side_effect=ResumeNotFoundError("ghost"),
        ),
    ):
        result = parse_initial(ApplyState(session_id="s1", resume_label="ghost"))

    actual = {"parsed_initial": result["parsed_initial"], "decisions": decisions}
    expected = {
        "parsed_initial": "sections text",
        "decisions": {"experience_years": "unavailable", "initial_score_source": "sections_text"},
    }
    assert actual == expected


def test_parse_initial_labels_no_source_when_nothing_is_available(decisions):
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState
    from callback.repositories.resumes import ResumeNotFoundError

    parse_initial(ApplyState(session_id="s1"))
    no_label = dict(decisions)
    decisions.clear()
    with patch(
        "callback.repositories.resumes.get_resume",
        side_effect=ResumeNotFoundError("ghost"),
    ):
        parse_initial(ApplyState(session_id="s1", resume_label="ghost"))

    actual = {"no_label": no_label, "resume_not_found": decisions}
    expected = {
        "no_label": {"initial_score_source": "none"},
        "resume_not_found": {"initial_score_source": "none"},
    }
    assert actual == expected


def test_resolve_resume_label_labels_the_pick(decisions):
    from callback.tools.resume_label import resolve_resume_label

    with patch("callback.repositories.resumes.list_resumes", return_value=["a"]):
        resolve_resume_label("sess-1")
    one = dict(decisions)
    with patch("callback.repositories.resumes.list_resumes", return_value=["a", "b"]):
        resolve_resume_label("sess-1")

    actual = {"one": one, "several": decisions}
    expected = {"one": {"resume_pick": "only_one"}, "several": {"resume_pick": "first_of_many"}}
    assert actual == expected


class _FakeApplyGraph:
    def __init__(self, values: dict) -> None:
        self._values = values
        self.updates: list[dict] = []

    def get_state(self, config):
        return SimpleNamespace(values=self._values)

    def update_state(self, config, update, as_node):
        self.updates.append(update)


def test_tailor_retry_update_labels_the_attempt(decisions):
    from callback.graphs.apply.api import queue_tailor

    with patch("callback.graphs.apply.api.get_apply_graph", return_value=_FakeApplyGraph({})):
        queue_tailor("sess-1", {"no_coverage": True})
    first = dict(decisions)
    graph = _FakeApplyGraph({"error": "render: boom"})
    with patch("callback.graphs.apply.api.get_apply_graph", return_value=graph):
        queue_tailor("sess-1", {"no_coverage": True})

    actual = {"first": first, "retry": decisions}
    expected = {
        "first": {"tailor_attempt": "first"},
        "retry": {"tailor_attempt": "retry_after_error"},
    }
    assert actual == expected


def test_parse_initial_wiki_hit_uses_pdf_for_parsed_initial(tmp_path):
    """Wiki hit: parsed_initial comes from PDF, sections/wiki_index from wiki."""
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState

    resume = tmp_path / "resume.txt"
    resume.write_text("Experience\nBuilt Python services.\n\nSkills\nPython")
    state = ApplyState(session_id="s1", resume_label="eng")

    with (
        patch("callback.graphs.apply.nodes.parse_initial._load_wiki_sections") as mock_wiki,
        patch("callback.repositories.resumes.get_resume", return_value=str(resume)),
    ):
        mock_wiki.return_value = (
            MINIMAL_SECTIONS_JSON,
            "index content",
            "Python ACME Engineer built things",
        )
        result = parse_initial(state)

    actual = {
        "parsed_initial": result["parsed_initial"],
        "has_sections": result["sections"] is not None,
        "wiki_index": result["wiki_index"],
    }
    expected = {
        "parsed_initial": "Experience\nBuilt Python services.\n\nSkills\nPython",
        "has_sections": True,
        "wiki_index": "index content",
    }
    assert actual == expected


def test_parse_initial_wiki_hit_pdf_missing_falls_back_to_sections_text():
    """Wiki hit + ResumeNotFoundError: falls back to _sections_to_text, emits warning."""
    from callback.graphs.apply.nodes.parse_initial import parse_initial
    from callback.models.state import ApplyState
    from callback.repositories.resumes import ResumeNotFoundError

    state = ApplyState(session_id="s1", resume_label="eng")
    sections_text = "Python ACME Engineer built things"

    with (
        patch("callback.graphs.apply.nodes.parse_initial._load_wiki_sections") as mock_wiki,
        patch(
            "callback.repositories.resumes.get_resume",
            side_effect=ResumeNotFoundError("eng"),
        ),
    ):
        mock_wiki.return_value = (MINIMAL_SECTIONS_JSON, "index", sections_text)
        result = parse_initial(state)

    actual = {
        "parsed_initial": result["parsed_initial"],
        "has_sections": result["sections"] is not None,
    }
    expected = {
        "parsed_initial": sections_text,
        "has_sections": True,
    }
    assert actual == expected


# ============================================================================
# check_update MCP tool — in-process transport tests
# ============================================================================
# tailor_diagnostics — _compute_tailor_diagnostics unit tests
# ============================================================================


class TestTailorDiagnostics:
    def test_matched_skill_present_in_rendered_text(self):
        from callback.graphs.apply.nodes.report import _compute_tailor_diagnostics

        result = _compute_tailor_diagnostics(
            ["machine learning"],
            "Experience with machine learning and Python.",
        )
        assert result == [
            {
                "value": "machine learning",
                "applied_to_map": True,
                "present_in_rendered_text": True,
                "suggested_alternatives": [],
            }
        ]

    def test_hyphen_dropped_by_pdf_extraction_not_present(self):
        from callback.graphs.apply.nodes.report import _compute_tailor_diagnostics

        result = _compute_tailor_diagnostics(
            ["agent-based workflows"],
            "Experience with agent based workflows.",  # hyphen dropped
        )
        assert result == [
            {
                "value": "agent-based workflows",
                "applied_to_map": True,
                "present_in_rendered_text": False,
                "suggested_alternatives": ["agent based workflows"],
            }
        ]

    def test_suggested_alternatives_uses_normalization(self):
        from callback.graphs.apply.nodes.report import _compute_tailor_diagnostics

        result = _compute_tailor_diagnostics(
            ["retrieval-augmented generation (RAG)"],
            "retrieval augmented generation (RAG)",
        )
        assert result == [
            {
                "value": "retrieval-augmented generation (RAG)",
                "applied_to_map": True,
                "present_in_rendered_text": False,
                "suggested_alternatives": ["retrieval augmented generation (RAG)"],
            }
        ]

    def test_no_applied_skill_values_returns_empty(self):
        from callback.graphs.apply.nodes.report import _compute_tailor_diagnostics

        assert _compute_tailor_diagnostics(None, "some text") == []
        assert _compute_tailor_diagnostics([], "some text") == []

    def test_case_insensitive_match(self):
        from callback.graphs.apply.nodes.report import _compute_tailor_diagnostics

        result = _compute_tailor_diagnostics(["Python"], "built with PYTHON and Django")
        actual = {
            "present_in_rendered_text": result[0]["present_in_rendered_text"],
            "suggested_alternatives": result[0]["suggested_alternatives"],
        }
        expected = {
            "present_in_rendered_text": True,
            "suggested_alternatives": [],
        }
        assert actual == expected

    def test_all_matched_returns_empty_alternatives(self):
        from callback.graphs.apply.nodes.report import _compute_tailor_diagnostics

        result = _compute_tailor_diagnostics(["Python", "Go"], "Python and Go are used.")
        actual = {
            "all_present": all(r["present_in_rendered_text"] for r in result),
            "all_alternatives_empty": all(r["suggested_alternatives"] == [] for r in result),
        }
        expected = {
            "all_present": True,
            "all_alternatives_empty": True,
        }
        assert actual == expected


def test_onboard_user_returns_envelope_when_extractor_raises(tmp_path, monkeypatch):
    import callback.tools.onboard_user as onboard_tool
    from callback.graphs.profile import api as profile_api
    from callback.graphs.profile.graph import build_profile_graph

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "profile-wiki")
    db_path = tmp_path / "profile-sessions.db"
    monkeypatch.setattr(
        profile_api, "get_profile_graph", lambda: build_profile_graph(db_path=db_path)
    )

    def broken_extract(path):
        raise ValueError("boom")

    monkeypatch.setattr("callback.services.extractor.extract", broken_extract)

    resume = tmp_path / "jane.txt"
    resume.write_text("Jane Doe\n", encoding="utf-8")

    session_id = "onboard-extractor-raises"
    result = onboard_tool._onboard_user_impl(session_id, str(resume))

    expected = {
        "status": "error",
        "error": {
            "stage": "onboard_user",
            "code": "unexpected_error",
            "message": "unexpected onboard_user failure; inspect callback logs",
            "retriable": False,
        },
        "session_id": session_id,
    }
    assert result == expected


# ============================================================================


@pytest.mark.anyio
async def test_check_update_tool_returns_update_available():
    import callback.server as server
    import callback.services.version_check as vc

    vc._cached = None
    check_result = {
        "checked": True,
        "current": "0.2.0",
        "latest": "v9.9.9",
        "update_available": True,
    }

    with patch.object(vc, "check_update", return_value=check_result):
        async with Client(FastMCPTransport(server.mcp)) as client:
            result = await client.call_tool("check_update", {})

    envelope = result.structured_content
    assert envelope == {
        "session_id": "",
        "status": "ok",
        "data": check_result,
        "notices": [MIGRATION_NOTICE],
    }


@pytest.mark.anyio
async def test_check_update_tool_returns_already_current():
    import callback.server as server
    import callback.services.version_check as vc

    vc._cached = None
    check_result = {
        "checked": True,
        "current": "0.2.0",
        "latest": "v0.2.0",
        "update_available": False,
    }

    with patch.object(vc, "check_update", return_value=check_result):
        async with Client(FastMCPTransport(server.mcp)) as client:
            result = await client.call_tool("check_update", {})

    envelope = result.structured_content
    assert envelope == {
        "session_id": "",
        "status": "ok",
        "data": check_result,
        "notices": [MIGRATION_NOTICE],
    }


# ============================================================================


class TestSearchPreferencesTools:
    @pytest.fixture(autouse=True)
    def _isolate(self, tmp_path, monkeypatch):
        monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))

    def _valid_payload(self) -> dict:
        return {
            "home_location": "Anytown, USA",
            "work_types": ["hybrid_local", "remote"],
            "target_titles": ["Software Engineer", "AI Engineer"],
            "scan_sources": [
                {
                    "name": "gmail",
                    "kind": "email",
                    "instructions": "Search is:unread job alerts.",
                }
            ],
            "needs_sponsorship": True,
            "work_authorization": "US Citizen",
            "yoe_actual": 4.3,
        }

    def test_set_then_get_round_trip(self):
        from callback.tools.get_search_preferences import get_search_preferences
        from callback.tools.set_search_preferences import set_search_preferences

        set_env = set_search_preferences(self._valid_payload())
        assert set_env["status"] == "ok"
        stored = set_env["data"]["preferences"]

        get_env = get_search_preferences()
        assert get_env["status"] == "ok"
        assert get_env["data"]["preferences"] == stored

    def test_set_persists_scan_source_and_pii(self):
        from callback.tools.set_search_preferences import set_search_preferences

        prefs = set_search_preferences(self._valid_payload())["data"]["preferences"]

        sent_keys = ("scan_sources", "needs_sponsorship", "work_authorization", "yoe_actual")
        assert {k: prefs[k] for k in sent_keys} == {
            "scan_sources": [
                {
                    "name": "gmail",
                    "kind": "email",
                    "instructions": "Search is:unread job alerts.",
                    "enabled": True,
                    "recency_days": None,
                }
            ],
            "needs_sponsorship": True,
            "work_authorization": "US Citizen",
            "yoe_actual": 4.3,
        }

    def test_set_stamps_updated_at(self):
        from callback.tools.set_search_preferences import set_search_preferences

        set_env = set_search_preferences(self._valid_payload())
        assert set_env["data"]["preferences"]["updated_at"]  # non-empty ISO string

    def test_get_when_missing_returns_next_action(self):
        from callback.tools.get_search_preferences import get_search_preferences

        get_env = get_search_preferences()
        assert get_env["status"] == "ok"
        assert get_env["next_action"] == "set_search_preferences"
        assert "data" not in get_env

    def test_set_invalid_payload_returns_error(self):
        from callback.tools.set_search_preferences import set_search_preferences

        env = set_search_preferences({"work_types": ["remote"]})  # no home_location
        assert env["status"] == "error"
        assert env["error"]["code"] == "invalid_preferences"
        assert env["error"]["stage"] == "set_search_preferences"


def test_rank_project_candidates_skips_project_pages_with_non_list_tags(
    tmp_path, monkeypatch, caplog
):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    caplog.set_level("WARNING", logger="callback.server")
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    store = WikiStore()
    store.write_page(
        "r",
        "experience/story-001.md",
        "---\ntype: project\ntitle: Bad\ntags: 123\n---\n# Bad\n\n**Situation:** Python.\n",
    )
    store.write_page(
        "r",
        "experience/story-002.md",
        "---\ntype: project\ntitle: Scalar\ntags: Python\n---\n# Scalar\n\n**Situation:** Py.\n",
    )
    store.write_page(
        "r",
        "experience/story-003.md",
        "---\ntype: project\ntitle: Good\ntags:\n- Python\n---\n# Good\n\n**Situation:** Python.\n",
    )
    wiki_index = (
        "- [a](experience/story-001.md)\n"
        "- [b](experience/story-002.md)\n"
        "- [c](experience/story-003.md)\n"
    )
    candidates = rank_project_candidates("r", {"required": ["Python"], "preferred": []}, wiki_index)
    warned = sorted(
        pid
        for pid in ("story-001.md", "story-002.md")
        if any(pid in r.message for r in caplog.records)
    )
    actual = {
        "names": [c["name"] for c in candidates],
        "skills": [c["skills"] for c in candidates],
        "warned": warned,
    }
    expected = {
        "names": ["Good"],
        "skills": [["Python"]],
        "warned": ["story-001.md", "story-002.md"],
    }
    assert actual == expected


def test_rank_project_candidates_matches_the_frontmatter_title(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    page = (
        "---\ntype: project\ntitle: Kubernetes\ntags:\n- Docker\n---\n"
        "# old heading\n\n**Situation:** Ran containers.\n"
    )
    WikiStore().write_page("r", "experience/story-001.md", page)
    candidates = rank_project_candidates(
        "r", {"required": ["Kubernetes"], "preferred": []}, "- [k](experience/story-001.md)\n"
    )
    actual = {
        "names": [c["name"] for c in candidates],
        "matched": [c["required_matched"] for c in candidates],
    }
    expected = {"names": ["Kubernetes"], "matched": [["Kubernetes"]]}
    assert actual == expected


def test_rank_project_candidates_ignores_a_stale_body_heading(tmp_path, monkeypatch):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    page = (
        "---\ntype: project\ntitle: Azure\ntags:\n- Terraform\n---\n"
        "# AWS\n\n**Situation:** Moved the platform to Azure.\n"
    )
    WikiStore().write_page("r", "experience/story-001.md", page)
    keywords = {"required": ["AWS"], "preferred": ["Azure"]}
    candidates = rank_project_candidates("r", keywords, "- [a](experience/story-001.md)\n")
    actual = [(c["name"], c["required_matched"], c["preferred_matched"]) for c in candidates]
    expected = [("Azure", [], ["Azure"])]
    assert actual == expected


def test_rank_project_candidates_skips_an_undecodable_page(tmp_path, monkeypatch, caplog):
    from callback.repositories.wiki import WikiStore
    from callback.services.project_ranking import rank_project_candidates

    caplog.set_level("WARNING", logger="callback.server")
    monkeypatch.setattr("callback.config.paths.wiki_dir", lambda: tmp_path / "wiki")
    store = WikiStore()
    store.write_page(
        "r", "experience/story-002.md", "---\ntype: project\ntitle: Good\ntags:\n- Python\n---\n"
    )
    bad = tmp_path / "wiki" / "r" / "experience" / "story-001.md"
    bad.write_bytes("---\ntype: project\ntitle: caf\xe9\n---\n".encode("latin-1"))
    wiki_index = "- [a](experience/story-001.md)\n- [b](experience/story-002.md)\n"
    candidates = rank_project_candidates("r", {"required": ["Python"], "preferred": []}, wiki_index)
    actual = {
        "names": [c["name"] for c in candidates],
        "warned": any("story-001.md" in r.message for r in caplog.records),
    }
    expected = {"names": ["Good"], "warned": True}
    assert actual == expected


@pytest.mark.parametrize(
    ("score", "expected_suspect"),
    [
        ({"total": 42.0, "ats_input_suspect": True}, True),
        ({"total": 42.0, "ats_input_suspect": False}, False),
        ({"total": 42.0}, False),
    ],
    ids=["suspect", "normal", "legacy-score"],
)
def test_submit_keywords_propagates_ats_input_suspect(score, expected_suspect):
    from callback.graphs.apply.api import ApplySession
    from callback.tools.submit_keywords import submit_keywords

    state = {"keywords": EXPECTED_PARTIAL_KEYWORDS, "score_initial": score}
    original_score = score.copy()
    with (
        patch("callback.graphs.apply.api.ensure_ready"),
        patch(
            "callback.graphs.apply.api.read",
            return_value=ApplySession({"resume_label": "r"}, "keywords", None),
        ),
        patch("callback.graphs.apply.api.accept_keywords"),
        patch("callback.graphs.apply.api.resume", return_value=state),
    ):
        result = submit_keywords(session_id="session-123", jd_json=PARTIAL_JD_JSON)

    actual = {
        "status": result["status"],
        "ats_input_suspect": result["data"]["score_gap"]["ats_input_suspect"],
        "score_unchanged": score == original_score,
    }
    expected = {"status": "ok", "ats_input_suspect": expected_suspect, "score_unchanged": True}
    assert actual == expected


_RESP_JD_JSON = json.dumps(
    {
        "title": "Backend Engineer",
        "required": ["Swift"],
        "key_responsibilities": ["Build the executor that dispatches tool calls into apps"],
    }
)


def _session_at_tailor() -> str:
    from callback.tools.load_jd import load_jd
    from callback.tools.submit_keywords import submit_keywords

    with patch("callback.repositories.resumes.list_resumes", return_value=["resume"]):
        session_id = load_jd(jd_raw_text="Swift engineer needed")["session_id"]
    submit_keywords(session_id=session_id, jd_json=_RESP_JD_JSON)
    return session_id


def _logged(caplog, event: str) -> list[dict]:
    payloads = [json.loads(r.message) for r in caplog.records if r.message.startswith("{")]
    return [p for p in payloads if p.get("event") == event]


def test_submit_responsibilities_replaces_trims_and_keeps_tailor_pending(
    tmp_path, monkeypatch, caplog
):
    from callback.graphs.apply.graph import TAILOR_NODE, get_apply_graph, make_config
    from callback.tools.submit_responsibilities import submit_responsibilities
    from callback.tools.submit_tailor import submit_tailor

    monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "applications"))
    caplog.set_level("INFO", logger="callback.server")
    session_id = _session_at_tailor()

    result = submit_responsibilities(
        session_id=session_id, key_responsibilities=["swift", "agent loop", "Agent  Loop"]
    )
    snapshot = get_apply_graph().get_state(make_config(session_id))
    tailored = submit_tailor(session_id=session_id, edits=[], no_coverage=True)

    actual = {
        "status": result["status"],
        "returned": result["data"]["keywords"]["key_responsibilities"],
        "stored": snapshot.values["keywords"]["key_responsibilities"],
        "required_untouched": snapshot.values["keywords"]["required"],
        "still_before_tailor": snapshot.next == (TAILOR_NODE,),
        "next_tool": result["workflow"]["next_tool"],
        "host_task_mentions_submit_keywords_reply": "submit_keywords reply"
        in result["workflow"]["host_task"],
        "host_task_mentions_problems_first": (
            "key_responsibilities" in result["workflow"]["host_task"]
            and "problems" in result["workflow"]["host_task"]
        ),
        "host_task_leave_unsupported": "unsupported" in result["workflow"]["host_task"],
        "dropped_log": [e["dropped"] for e in _logged(caplog, "responsibilities_deduped")],
        "tailor_status": tailored["status"],
    }
    assert actual == {
        "status": "ok",
        "returned": ["agent loop"],
        "stored": ["agent loop"],
        "required_untouched": ["Swift"],
        "still_before_tailor": True,
        "next_tool": "get_wiki_pages",
        "host_task_mentions_submit_keywords_reply": True,
        "host_task_mentions_problems_first": True,
        "host_task_leave_unsupported": True,
        "dropped_log": [["swift", "Agent  Loop"]],
        "tailor_status": "ok",
    }


def test_submit_responsibilities_twice_replaces_list():
    from callback.tools.submit_responsibilities import submit_responsibilities

    session_id = _session_at_tailor()
    submit_responsibilities(session_id=session_id, key_responsibilities=["agent loop"])
    result = submit_responsibilities(session_id=session_id, key_responsibilities=["executor"])

    assert result["data"]["keywords"]["key_responsibilities"] == ["executor"]


def test_submit_responsibilities_warns_on_sentences(caplog):
    from callback.tools.submit_responsibilities import submit_responsibilities

    caplog.set_level("WARNING", logger="callback.server")
    session_id = _session_at_tailor()
    sentence = "Build the executor that dispatches tool calls into apps"

    result = submit_responsibilities(session_id=session_id, key_responsibilities=[sentence])

    actual = {
        "status": result["status"],
        "kept": result["data"]["keywords"]["key_responsibilities"],
        "warned": [e["terms"] for e in _logged(caplog, "non_atomic_responsibilities")],
    }
    assert actual == {"status": "ok", "kept": [sentence], "warned": [[sentence]]}


def test_submit_responsibilities_rejects_non_string_terms():
    from callback.tools.submit_responsibilities import submit_responsibilities

    session_id = _session_at_tailor()
    result = submit_responsibilities(session_id=session_id, key_responsibilities=["ok", 5])  # type: ignore[list-item]  # bad host input

    actual = {"status": result["status"], **{k: result["error"][k] for k in ("code", "retriable")}}
    assert actual == {"status": "error", "code": "invalid_jd", "retriable": True}


def test_submit_responsibilities_rejects_finished_session(tmp_path, monkeypatch):
    from callback.tools.submit_responsibilities import submit_responsibilities
    from callback.tools.submit_tailor import submit_tailor

    monkeypatch.setenv("CALLBACK_APPS_DIR", str(tmp_path / "applications"))
    session_id = _session_at_tailor()
    submit_tailor(session_id=session_id, edits=[], no_coverage=True)

    result = submit_responsibilities(session_id=session_id, key_responsibilities=["executor"])

    actual = {"status": result["status"], **{k: result["error"][k] for k in ("code", "retriable")}}
    assert actual == {"status": "error", "code": "invalid_state", "retriable": False}


def test_submit_responsibilities_rejects_unknown_session():
    from callback.tools.submit_responsibilities import submit_responsibilities

    result = submit_responsibilities(session_id=str(uuid.uuid4()), key_responsibilities=["x"])

    actual = {"status": result["status"], "code": result["error"]["code"]}
    assert actual == {"status": "error", "code": "invalid_session"}


@pytest.mark.anyio
async def test_ledger_tools_record_find_and_export(tmp_path):
    import callback.server as server

    out = tmp_path / "sub" / "export.csv"

    async with Client(FastMCPTransport(server.mcp)) as client:
        recorded = await client.call_tool(
            "record_status",
            {
                "status": "Applied",
                "url": "https://a.com/1/",
                "company": "A",
                "title": "Dev",
                "salary_range": "$1-$2",
                "date": "2026-10-01",
            },
        )
        repeat = await client.call_tool(
            "record_status",
            {"status": "Applied", "url": "https://a.com/1", "date": "2026-10-01"},
        )
        found = await client.call_tool("find_job", {"url": "https://a.com/1"})
        by_name = await client.call_tool(
            "find_job", {"url": "https://z.com/9", "company": "a", "title": "dev"}
        )
        similar = await client.call_tool(
            "find_job", {"url": "https://z.com/8", "company": "a", "title": "developer"}
        )
        exported = await client.call_tool("export_ledger", {"output_path": str(out)})

    assert _envelope(similar)["data"]["company_jobs"] == [
        {
            "job_key": "https://a.com/1",
            "url": "https://a.com/1",
            "title": "Dev",
            "status": "Applied",
            "status_date": "2026-10-01",
            "ever_applied": True,
        }
    ]
    assert (
        _envelope(recorded)["data"],
        _envelope(repeat)["data"],
        _envelope(found)["data"],
        _envelope(by_name)["data"]["matched_by"],
        _envelope(exported)["data"],
        out.read_text().splitlines(),
    ) == (
        {"recorded": True},
        {"recorded": False},
        {
            "found": True,
            "company": "A",
            "title": "Dev",
            "url": "https://a.com/1",
            "status": "Applied",
            "ever_applied": True,
            "status_date": "2026-10-01",
            "job_key": "https://a.com/1",
            "score_before": None,
            "score_after": None,
            "pdf_key": None,
            "matched_by": "key",
            "company_jobs": [],
        },
        "company_title",
        {"path": str(out), "rows": 1},
        [
            ",".join(ledger.EXPORT_COLUMNS),
            "A,Dev,https://a.com/1,$1-$2,Applied,2026-10-01,,,,",
        ],
    )


@pytest.mark.anyio
async def test_export_ledger_defuses_formulas_and_replaces_existing_file(tmp_path):
    import callback.server as server

    out = tmp_path / "export.csv"
    out.write_text("old")

    async with Client(FastMCPTransport(server.mcp)) as client:
        await client.call_tool(
            "record_status",
            {"status": "Applied", "company": "=SUM(1)", "title": "Dev", "date": "2026-10-01"},
        )
        await client.call_tool("export_ledger", {"output_path": str(out)})

    assert out.read_text().splitlines()[1] == "'=SUM(1),Dev,,,Applied,2026-10-01,,,,"


def test_export_ledger_returns_invalid_path_when_path_expansion_fails(tmp_path, caplog):
    import callback.tools.export_ledger as export_tool

    with (
        patch.object(export_tool, "_output_path_error", side_effect=RuntimeError("bad path check")),
        caplog.at_level("WARNING", logger="callback.server"),
    ):
        result = export_tool.export_ledger(str(tmp_path / "x.csv"))

    error = result["error"]
    logged = any("invalid_output_path" in record.getMessage() for record in caplog.records)
    assert (error["code"], logged) == (
        "invalid_output_path",
        True,
    )


@pytest.mark.anyio
async def test_ledger_tools_reject_bad_input(tmp_path):
    import callback.server as server

    calls = [
        ("record_status", {"status": "Applied"}),
        ("record_status", {"status": "Applied", "url": "  ", "company": "A"}),
        ("record_status", {"status": "  ", "url": "https://a.com/1"}),
        ("record_status", {"status": "Applied", "url": "https://a.com/1", "date": "10/1/2026"}),
        ("record_status", {"status": "Applied", "url": "https://a.com/1", "date": "20261001"}),
        ("record_status", {"status": "Applied", "url": "https://a.com/1", "date": "2026-W40-1"}),
        ("export_ledger", {"output_path": str(tmp_path / "x.csv"), "since": "2026-W40-1"}),
        ("export_ledger", {"output_path": str(tmp_path / "x.txt")}),
        ("export_ledger", {"output_path": str(tmp_path / "x.CSVX")}),
        ("export_ledger", {"output_path": str(tmp_path / "dir.csv")}),
        ("record_status", {"status": "Applied", "job_key": "https://nope.com/1"}),
        ("find_job", {}),
        ("find_job", {"company": "A"}),
        ("export_ledger", {"output_path": "x.csv"}),
        ("export_ledger", {"output_path": str(tmp_path / "x.csv"), "since": "10/1/2026"}),
        ("export_ledger", {"output_path": str(tmp_path)}),
        ("export_ledger", {"output_path": "/tmp/export\0.csv"}),
    ]
    (tmp_path / "dir.csv").mkdir()
    async with Client(FastMCPTransport(server.mcp)) as client:
        results = [await client.call_tool(name, args) for name, args in calls]

    assert [_envelope(r)["error"]["code"] for r in results] == [
        "missing_job_identity",
        "missing_job_identity",
        "invalid_status",
        "invalid_date",
        "invalid_date",
        "invalid_date",
        "invalid_date",
        "invalid_output_path",
        "invalid_output_path",
        "invalid_output_path",
        "unknown_job",
        "missing_job_identity",
        "missing_job_identity",
        "invalid_output_path",
        "invalid_date",
        "invalid_output_path",
        "invalid_output_path",
    ]


@pytest.mark.anyio
async def test_ledger_tools_report_unwritable_ledger_as_retriable_error(tmp_path):
    import callback.server as server

    blocker = tmp_path / "file"
    blocker.write_text("x")
    with patch.object(paths, "ledger_path", return_value=blocker / "ledger.db"):
        async with Client(FastMCPTransport(server.mcp)) as client:
            result = await client.call_tool("find_job", {"url": "https://a.com/1"})

    error = _envelope(result)["error"]
    assert (error["code"], error["retriable"]) == ("ledger_error", True)


@pytest.mark.anyio
async def test_find_job_returns_ledger_error_when_ledger_path_has_no_home():
    import callback.server as server

    with (
        patch.object(paths, "ledger_path", side_effect=RuntimeError("no home directory")),
        patch.object(server, "ensure_browsers"),
    ):
        async with Client(FastMCPTransport(server.mcp)) as client:
            result = await client.call_tool("find_job", {"url": "https://a.com/1"})

    assert _envelope(result) == {
        "status": "error",
        "error": {
            "stage": "ledger",
            "code": "ledger_error",
            "message": "could not read or write the ledger: no home directory",
            "retriable": True,
        },
    }


def test_export_ledger_rejects_an_output_path_with_a_lone_surrogate():
    from callback.tools.export_ledger import export_ledger

    result = export_ledger(output_path="/tmp/\ud800.csv")

    assert result == {
        "status": "error",
        "error": {
            "stage": "ledger",
            "code": "invalid_output_path",
            "message": "output_path must be valid UTF-8 text",
            "retriable": False,
        },
    }


def test_record_status_returns_ledger_error_for_a_lone_surrogate():
    from callback.tools.record_status import record_status

    result = record_status(status="\ud800", url="https://a.com/1")

    assert result == {
        "status": "error",
        "error": {
            "stage": "ledger",
            "code": "ledger_error",
            "message": (
                "could not read or write the ledger: 'utf-8' codec can't encode character "
                "'\\ud800' in position 0: surrogates not allowed"
            ),
            "retriable": True,
        },
    }


@pytest.mark.anyio
async def test_record_status_on_job_found_by_company_title_uses_job_key(tmp_path):
    import callback.server as server

    out = tmp_path / "export.csv"
    async with Client(FastMCPTransport(server.mcp)) as client:
        await client.call_tool(
            "record_status",
            {
                "status": "Applied",
                "url": "https://a.com/1",
                "company": "A",
                "title": "Dev",
                "date": "2026-10-01",
            },
        )
        found = await client.call_tool(
            "find_job", {"url": "https://z.com/9", "company": "A", "title": "Dev"}
        )
        key = _envelope(found)["data"]["job_key"]
        recorded = await client.call_tool(
            "record_status", {"status": "Rejected", "job_key": key, "date": "2026-10-05"}
        )
        exported = await client.call_tool("export_ledger", {"output_path": str(out)})

    assert (key, _envelope(recorded)["data"], _envelope(exported)["data"]["rows"]) == (
        "https://a.com/1",
        {"recorded": True},
        1,
    )
    assert out.read_text().splitlines()[1] == "A,Dev,https://a.com/1,,Rejected,2026-10-05,,,,"


@pytest.mark.anyio
async def test_non_url_lead_keys_by_company_and_title_and_keeps_the_descriptor_in_the_note(
    tmp_path,
):
    import callback.server as server

    thread = "Gmail thread: Jane re Senior Engineer?"
    out = tmp_path / "events.csv"
    async with Client(FastMCPTransport(server.mcp)) as client:
        recorded = await client.call_tool(
            "record_status",
            {
                "status": "Contacted",
                "url": thread,
                "company": "Acme",
                "title": "Senior Engineer",
                "note": "replied",
                "date": "2026-10-01",
            },
        )
        found = await client.call_tool(
            "find_job", {"url": thread, "company": "Acme", "title": "Senior Engineer"}
        )
        no_identity = [
            await client.call_tool(name, args)
            for name, args in (
                ("record_status", {"status": "Applied", "url": thread}),
                ("find_job", {"url": thread}),
            )
        ]
        await client.call_tool("export_ledger", {"output_path": str(out), "mode": "events"})

    assert (
        _envelope(recorded)["data"],
        _envelope(found)["data"]["job_key"],
        [_envelope(r)["error"]["code"] for r in no_identity],
        out.read_text().splitlines(),
    ) == (
        {"recorded": True},
        "pasted:acme-senior-engineer-208d27d4",
        ["missing_job_identity", "missing_job_identity"],
        [
            ",".join(ledger.EVENT_COLUMNS),
            f"2026-10-01,Acme,Senior Engineer,,Contacted,Contact: {thread} | replied,mcp",
        ],
    )


@pytest.mark.anyio
async def test_export_ledger_events_mode_keeps_each_event_and_its_own_date(tmp_path):
    import callback.server as server

    jobs_out, events_out = tmp_path / "jobs.csv", tmp_path / "events.csv"
    job = {"url": "https://a.com/1", "company": "A", "title": "Dev"}
    async with Client(FastMCPTransport(server.mcp)) as client:
        for status, date in (("Applied", "2026-10-01"), ("Rejected", "2026-10-10")):
            await client.call_tool("record_status", {**job, "status": status, "date": date})
        await client.call_tool(
            "export_ledger", {"output_path": str(jobs_out), "since": "2026-10-01"}
        )
        events = await client.call_tool(
            "export_ledger",
            {"output_path": str(events_out), "since": "2026-10-01", "mode": "events"},
        )
        bad_mode = await client.call_tool(
            "export_ledger", {"output_path": str(events_out), "mode": "rows"}
        )

    assert (
        jobs_out.read_text().splitlines()[1:],
        _envelope(events)["data"],
        events_out.read_text().splitlines(),
        _envelope(bad_mode)["error"]["code"],
    ) == (
        ["A,Dev,https://a.com/1,,Rejected,2026-10-10,,,,"],
        {"path": str(events_out), "rows": 2},
        [
            ",".join(ledger.EVENT_COLUMNS),
            "2026-10-10,A,Dev,https://a.com/1,Rejected,,mcp",
            "2026-10-01,A,Dev,https://a.com/1,Applied,,mcp",
        ],
        "invalid_mode",
    )


@pytest.mark.anyio
async def test_record_status_with_job_key_fills_an_empty_salary_only(tmp_path):
    import callback.server as server

    out = tmp_path / "jobs.csv"
    async with Client(FastMCPTransport(server.mcp)) as client:
        for url in ("https://a.com/1", "https://b.com/2"):
            await client.call_tool(
                "record_status",
                {
                    "status": "Seen",
                    "url": url,
                    "company": url[8],
                    "title": "Dev",
                    "date": "2026-10-01",
                    "salary_range": "$5" if url.startswith("https://b") else None,
                },
            )
        for key in ("https://a.com/1", "https://b.com/2"):
            await client.call_tool(
                "record_status",
                {"status": "Applied", "job_key": key, "salary_range": "$9", "date": "2026-10-02"},
            )
        await client.call_tool("export_ledger", {"output_path": str(out)})

    assert sorted(out.read_text().splitlines()[1:]) == [
        "a,Dev,https://a.com/1,$9,Applied,2026-10-02,,,,",
        "b,Dev,https://b.com/2,$5,Applied,2026-10-02,,,,",
    ]


@pytest.mark.anyio
async def test_export_ledger_contacts_mode_keeps_only_reportable_events(tmp_path):
    import callback.server as server

    out = tmp_path / "contacts.csv"
    async with Client(FastMCPTransport(server.mcp)) as client:
        for i, (status, note) in enumerate(
            [("Applied", None), ("Seen", None), ("Seen", "Contact method: email")]
        ):
            await client.call_tool(
                "record_status",
                {
                    "status": status,
                    "note": note,
                    "url": f"https://a.com/{i}",
                    "company": "A",
                    "title": "Dev",
                    "date": f"2026-10-0{i + 1}",
                },
            )
        exported = await client.call_tool(
            "export_ledger", {"output_path": str(out), "mode": "contacts"}
        )

    assert (_envelope(exported)["data"], out.read_text().splitlines()) == (
        {"path": str(out), "rows": 2},
        [
            ",".join(ledger.EVENT_COLUMNS),
            "2026-10-03,A,Dev,https://a.com/2,Seen,Contact method: email,mcp",
            "2026-10-01,A,Dev,https://a.com/0,Applied,,mcp",
        ],
    )


@pytest.mark.parametrize(
    ("url", "note", "expected"),
    [
        (
            "Gmail thread: Jane",
            "Contact method: Email | replied",
            "Contact method: Email | Contact: Gmail thread: Jane | replied",
        ),
        (
            "Gmail thread: Jane",
            "Contact method: Phone",
            "Contact method: Phone | Contact: Gmail thread: Jane",
        ),
        ("Gmail thread: Jane", "replied", "Contact: Gmail thread: Jane | replied"),
        ("https://a.com/1", "Contact method: Online", "Contact method: Online"),
        (
            "Gmail thread: Jane",
            "Not reportable",
            "Not reportable | Contact: Gmail thread: Jane",
        ),
        (
            "Gmail thread: Jane",
            "Contact method: Email | Not reportable",
            "Not reportable | Contact method: Email | Contact: Gmail thread: Jane",
        ),
    ],
)
def test_contact_note_keeps_the_contact_method_first(url, note, expected):

    assert contact_note(url, note) == expected


@pytest.mark.anyio
async def test_record_status_gmail_not_reportable_stays_out_of_contacts_export(tmp_path):
    import callback.server as server

    out = tmp_path / "contacts.csv"
    async with Client(FastMCPTransport(server.mcp)) as client:
        await client.call_tool(
            "record_status",
            {
                "status": "Applied",
                "url": "Gmail thread: Jane",
                "company": "Acme",
                "title": "Engineer",
                "note": "Not reportable",
                "date": "2026-10-01",
            },
        )
        await client.call_tool("export_ledger", {"output_path": str(out), "mode": "contacts"})

    assert out.read_text().splitlines() == [",".join(ledger.EVENT_COLUMNS)]


@pytest.mark.anyio
async def test_record_status_errors_when_company_title_is_ambiguous(tmp_path):
    import callback.server as server

    async with Client(FastMCPTransport(server.mcp)) as client:
        await client.call_tool(
            "record_status",
            {
                "status": "Applied",
                "url": "https://a.com/1",
                "company": "Acme",
                "title": "Engineer",
                "date": "2026-10-01",
            },
        )
        await client.call_tool(
            "record_status",
            {
                "status": "Rejected",
                "url": "https://b.com/2",
                "company": "Acme",
                "title": "Engineer",
                "date": "2026-10-02",
            },
        )
        result = await client.call_tool(
            "record_status",
            {
                "status": "Seen",
                "company": "Acme",
                "title": "Engineer",
                "date": "2026-10-03",
            },
        )

    env = _envelope(result)
    assert (env["status"], env["error"]["code"], sorted(env["data"]["candidate_job_keys"])) == (
        "error",
        "ambiguous_job",
        ["https://a.com/1", "https://b.com/2"],
    )

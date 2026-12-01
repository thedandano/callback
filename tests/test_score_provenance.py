"""Scores retain replay inputs and expose changed comparison conditions."""

import json
import sqlite3

from callback.graphs.apply.nodes.finalize import finalize
from callback.graphs.apply.nodes.report import report
from callback.graphs.apply.nodes.score_final import score_final
from callback.graphs.apply.nodes.score_initial import score_initial
from callback.models.section_map import SectionMap
from callback.models.state import ApplyState
from callback.services import scorer


def test_report_warns_when_both_legacy_scores_lack_input_identity():
    state = ApplyState(
        session_id="legacy",
        score_initial={"total": 50.0, "scoring_engine_version": "v2"},
        score_final={"total": 60.0, "scoring_engine_version": "v2"},
    )
    assert any("identity unavailable" in note for note in report(state)["report"]["notes"])


def test_score_identity_separates_resume_changes_from_requirement_changes():
    state = ApplyState(
        session_id="identity",
        parsed_initial="Python",
        parsed_final="Python AWS",
        keywords={"required": ["Python"], "preferred": [], "required_years": 2.0},
        candidate_years=3.0,
    )
    before = score_initial(state)["score_initial"]["input_identity"]
    after = score_final(state)["score_final"]["input_identity"]
    changed = state.model_copy(
        update={"keywords": {**(state.keywords or {}), "required": ["Redis"]}}
    )
    different = score_final(changed)["score_final"]["input_identity"]
    same_after = {f: before[f] == after[f] for f in before}
    same_different = {f: before[f] == different[f] for f in before}
    assert (same_after, same_different, before["candidate_years"]) == (
        {
            "text_sha256": False,
            "keywords_sha256": True,
            "config_sha256": True,
            "protocol_sha256": True,
            "scorer_sha256": True,
            "candidate_years": True,
        },
        {
            "text_sha256": False,
            "keywords_sha256": False,
            "config_sha256": True,
            "protocol_sha256": True,
            "scorer_sha256": True,
            "candidate_years": True,
        },
        3.0,
    )


def test_report_warns_when_comparison_requirements_changed():
    state = ApplyState(
        session_id="changed",
        parsed_initial="Python",
        parsed_final="Python AWS",
        keywords={"required": ["Python"], "preferred": [], "required_years": 2.0},
        candidate_years=3.0,
    )
    before = score_initial(state)["score_initial"]
    changed = state.model_copy(
        update={"keywords": {**(state.keywords or {}), "required": ["Redis"]}}
    )
    after = score_final(changed)["score_final"]
    result = report(state.model_copy(update={"score_initial": before, "score_final": after}))
    assert any("keywords_sha256" in note for note in result["report"]["notes"])


def test_finalize_preserves_exact_score_text_and_sections_for_replay(tmp_path):
    sections = SectionMap(summary="Different profile summary").model_dump()
    state = ApplyState(
        session_id="replay",
        jd_text="Required Python",
        parsed_initial="Original Python resume",
        parsed_final="Revised Python resume",
        sections=sections,
        tailored_sections={**sections, "summary": "Revised summary"},
        keywords={"required": ["Python"], "preferred": [], "required_years": 2.0},
        candidate_years=3.0,
    )
    state = state.model_copy(update={**score_initial(state), **score_final(state)})
    state = state.model_copy(update=report(state))
    finalize(state)
    with sqlite3.connect(tmp_path / "ledger.db") as conn:
        (scores_text,) = conn.execute(
            "SELECT scores FROM runs WHERE session_id = 'replay'"
        ).fetchone()
    stored = json.loads(scores_text)
    archive = stored["replay"]
    actual = {
        "parsed_initial": archive["parsed_initial"],
        "parsed_final": archive["parsed_final"],
        "sections": archive["sections"],
        "tailored_sections": archive["tailored_sections"],
        "candidate_years": archive["candidate_years"],
        "keyword_weight": archive["scoring_config"]["weights"]["keyword_match"],
        "engine_version": stored["initial"]["scoring_engine_version"],
        "report": archive["report"],
    }
    expected = {
        "parsed_initial": "Original Python resume",
        "parsed_final": "Revised Python resume",
        "sections": sections,
        "tailored_sections": {**sections, "summary": "Revised summary"},
        "candidate_years": 3.0,
        "keyword_weight": 55.0,
        "engine_version": scorer.SCORING_ENGINE_VERSION,
        "report": {"notes": (state.report or {})["notes"]},
    }
    assert actual == expected


def test_pass_two_responsibilities_do_not_trigger_a_differ_note():
    state = ApplyState(
        session_id="pass2",
        parsed_initial="Python",
        parsed_final="Python AWS",
        keywords={"required": ["Python"], "preferred": [], "required_years": 2.0},
        candidate_years=3.0,
    )
    before = score_initial(state)["score_initial"]
    with_pass_two = state.model_copy(
        update={"keywords": {**(state.keywords or {}), "key_responsibilities": ["APIs"]}}
    )
    after = score_final(with_pass_two)["score_final"]
    result = report(
        with_pass_two.model_copy(update={"score_initial": before, "score_final": after})
    )
    differ_notes = [n for n in result["report"]["notes"] if "differ" in n]
    assert differ_notes == []

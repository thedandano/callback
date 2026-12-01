"""Apply node: record the finished run in the ledger."""

import dataclasses
import json
import logging
from datetime import UTC, datetime

from callback.config.observability import record_decision, trace_node
from callback.graphs.node_log import log_enter
from callback.models.ledger import RunRecord
from callback.models.section_map import SectionMap
from callback.models.state import ApplyState
from callback.repositories.ports import StorageError
from callback.repositories.storage import get_storage, ledger_location, storage_mode_label
from callback.services import scorer
from callback.services.section_text import sections_to_text

logger = logging.getLogger("callback.apply_nodes")


def _resolve_tailored_text(state: ApplyState) -> str:
    """Return tailored resume text from tailored_sections; state.tailored is now TailoredResume."""
    if state.tailored_sections:
        section_map = SectionMap.model_validate(state.tailored_sections)
        return sections_to_text(section_map)
    return ""


def _replay_inputs(state: ApplyState) -> dict:
    """Everything needed to re-run the scorer and explain the before/after comparison."""
    return {
        "parsed_initial": state.parsed_initial,
        "parsed_final": state.parsed_final,
        "sections": state.sections,
        "tailored_sections": state.tailored_sections,
        "candidate_years": state.candidate_years,
        "scoring_config": dataclasses.asdict(scorer.DEFAULT_SCORING_CONFIG),
        "report": {"notes": (state.report or {}).get("notes", [])},
    }


@trace_node("apply", "finalize")
def finalize(state: ApplyState) -> dict:
    """Record the finished run in the ledger (one row per session; a retry overwrites it)."""
    log_enter(logger, "finalize", state)
    record_decision("storage_mode", storage_mode_label())

    finalized_at = datetime.now(UTC).isoformat()
    try:
        run = RunRecord(
            session_id=state.session_id,
            timestamp=finalized_at,
            jd_url=state.jd_url,
            jd_text=state.jd_text,
            keywords=state.keywords,
            tailored_resume_text=_resolve_tailored_text(state),
            pdf_path=state.pdf_path,
            pdf_key=state.pdf_key,
            render_page_count=state.render_page_count,
            render_warnings=state.render_warnings or [],
            scores={
                "initial": state.score_initial,
                "final": state.score_initial if state.no_coverage else state.score_final,
                "delta": (state.report or {}).get("delta"),
                "scoring_engine_version": scorer.SCORING_ENGINE_VERSION,
                "replay": _replay_inputs(state),
            },
            uncovered_skills=state.uncovered_skills or [],
            outcome={
                "no_coverage": bool(state.no_coverage),
                "reason": "no wiki stories cover required keywords" if state.no_coverage else None,
            },
        )
        get_storage().ledger.record_run(run)
    except (StorageError, OSError, TypeError, ValueError) as exc:
        logger.error(
            json.dumps(
                {
                    "node": "finalize",
                    "session_id": state.session_id,
                    "ledger_path": ledger_location(),
                    "error": str(exc),
                }
            )
        )
        return {"error": f"finalize: cannot write ledger: {exc}"}

    return {"finalized_at": finalized_at}

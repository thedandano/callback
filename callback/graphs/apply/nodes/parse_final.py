"""Apply node: extract text from the rendered PDF."""

import json
import logging
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from callback.config.observability import trace_node
from callback.graphs.node_log import log_enter
from callback.models.state import ApplyState
from callback.repositories.storage import get_storage
from callback.services import extractor as resume_extractor

logger = logging.getLogger("callback.apply_nodes")


def _readable_pdf(state: ApplyState) -> AbstractContextManager[Path]:
    """The file render wrote (it is already local, so nothing is fetched); only when it is gone,
    for example after a retry on another machine, the blob store's copy."""
    written = Path(state.pdf_path or "")
    if state.pdf_key and not written.is_file():
        return get_storage().blobs.local_path(state.pdf_key)
    return nullcontext(written)


@trace_node("apply", "parse_final")
def parse_final(state: ApplyState) -> dict:
    """Extract text from the rendered PDF for final ATS scoring."""
    log_enter(logger, "parse_final", state)
    if not state.pdf_path:
        return {"error": "parse_final: no pdf_path in state"}
    try:
        with _readable_pdf(state) as p:
            if not p.exists():
                return {"error": f"parse_final: pdf file not found: {state.pdf_path}"}
            if p.stat().st_size == 0:
                return {"error": f"parse_final: pdf file is empty: {state.pdf_path}"}
            text = resume_extractor.extract(str(p))
    except Exception as exc:
        logger.error(
            json.dumps({"node": "parse_final", "session_id": state.session_id, "error": str(exc)})
        )
        return {"error": f"parse_final: extract failed: {exc}"}
    if not text.strip():
        return {"error": "parse_final: PDF extracted to empty text"}
    logger.info(
        json.dumps({"node": "parse_final", "session_id": state.session_id, "chars": len(text)})
    )
    return {"parsed_final": text}

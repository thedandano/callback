#!/usr/bin/env python3
"""Smoke test for the apply MCP handoff tools.

Pass --scratch (and scratch XDG_* folders; see _smoke_guard.py), and optionally a job URL
to exercise the fetcher.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

# Add current directory to path for running via uv
sys.path.insert(0, os.getcwd())

from _smoke_guard import require_scratch

from callback.config import settings
from callback.config.logging import configure_logging
from callback.models.section_map import ContactInfo, ExperienceEntry, SectionMap, SkillsSection
from callback.repositories.storage import get_storage
from callback.services.host_protocols import EXTRACTION_PROTOCOL
from callback.services.jd_fetcher import MIN_MARKDOWN_CHARS
from callback.tools.load_jd import load_jd
from callback.tools.submit_keywords import submit_keywords
from callback.tools.submit_tailor import submit_tailor

JD_JSON = json.dumps(
    {
        "title": "Python Engineer",
        "company": "ExampleCo",
        "required": ["Python", "Kubernetes", "Go"],
    },
    separators=(",", ":"),
)


def _load_phase(jd_url: str | None, jd_text: str) -> dict:
    """Run the load_jd phase against a live URL or pasted raw text.

    The resume is resolved internally from the registry (a single resume is
    registered before this phase runs), so no resume_label is passed here.
    """
    load_result = load_jd(jd_url=jd_url) if jd_url else load_jd(jd_raw_text=jd_text)
    loaded = load_result
    assert loaded["status"] == "ok", f"load_jd failed: {loaded}"
    assert loaded["next_action"] == "extract_keywords", f"unexpected: {loaded}"
    assert loaded["data"]["extraction_protocol"] == EXTRACTION_PROTOCOL
    loaded_text = loaded["data"]["jd_text"]
    if jd_url:
        assert len(loaded_text) > MIN_MARKDOWN_CHARS, f"fetched JD too short: {loaded_text!r}"
        print(f"fetched {len(loaded_text)} chars from {jd_url}")
    else:
        assert loaded_text == jd_text, f"jd_text mismatch: {loaded_text!r}"
    return loaded


def main():
    # Same bootstrap callback.server runs on import: env.json first, then logging.
    settings.apply_env_file()
    require_scratch()
    configure_logging(os.environ.get("CALLBACK_LOG_PATH"))
    urls = [arg for arg in sys.argv[1:] if not arg.startswith("--")]
    jd_url = urls[0] if urls else None

    # Run under isolated data and state roots so the temp resume is the only one
    # registered and nothing here touches the real wiki, ledger, or session
    # checkpoint DBs (callback.config.paths). The guard above
    # has already required scratch settings, so a remote run never reaches real data.
    data_root = tempfile.mkdtemp(prefix="callback-smoke-")
    state_root = tempfile.mkdtemp(prefix="callback-smoke-state-")
    os.environ["XDG_DATA_HOME"] = data_root
    os.environ["XDG_STATE_HOME"] = state_root
    os.environ.pop("CALLBACK_APPS_DIR", None)

    # Create a temp resume file
    with tempfile.NamedTemporaryFile(suffix=".txt", delete=False, mode="w") as f:
        f.write("Sample resume text: Python engineer with 5 years experience.")
        resume_path = f.name
    jd_text = "Sample JD: Looking for a Python engineer with Kubernetes and Go experience."
    resume_label = Path(resume_path).stem

    # Write minimal sections.json to WikiStore so parse_initial can load structured data
    section_map = SectionMap(
        contact=ContactInfo(name="Jane Doe", email="jane@example.com"),
        summary="Python engineer with 5 years experience in backend systems.",
        skills=SkillsSection(flat=["Python", "Go"]),
        experience=[
            ExperienceEntry(
                company="ExampleCo",
                role="Software Engineer",
                bullets=[
                    "Built Go microservices handling 200K RPS",
                    "Deployed Python data pipelines",
                ],
            ),
        ],
    )
    # Seed through the storage ports so the same script runs in local and in remote mode.
    storage = get_storage()
    storage.profile.write_page(resume_label, "sections.json", section_map.model_dump_json())
    storage.profile.write_index(resume_label, "# Profile\n\n## Skills\n- Python\n- Go\n")
    storage.profile.replace_resume(resume_label, resume_path)

    try:
        # Phase 1: load_jd
        loaded = _load_phase(jd_url, jd_text)
        session_id = loaded["session_id"]

        # Phase 2: submit_keywords
        submit_result = submit_keywords(session_id=session_id, jd_json=JD_JSON)
        submitted = submit_result
        assert submitted["status"] == "ok", f"submit_keywords failed: {submitted}"
        assert submitted["next_action"] == "fetch_wiki_then_tailor", (
            f"unexpected next_action: {submitted['next_action']}"
        )
        assert submitted["data"]["keywords"]["required"] == ["Python", "Kubernetes", "Go"]
        assert "score_gap" in submitted["data"], "score_gap missing from submit_keywords response"

        # Phase 3: submit_tailor
        edits = [
            {
                "section": "summary",
                "op": "replace",
                "value": "Python and Kubernetes engineer, 5 years experience building Go services.",
            },
        ]
        tailor_result = submit_tailor(session_id=session_id, edits=edits)
        tailored = tailor_result
        assert tailored["status"] == "ok", f"submit_tailor failed: {tailored}"
        assert "next_action" not in tailored, (
            f"unexpected next_action: {tailored.get('next_action')}"
        )
        assert len(tailored["data"]["edits_applied"]) > 0, "no edits applied"
        assert tailored["data"]["score_final"] is not None, "score_final missing"
        assert "total" in tailored["data"]["score_final"], "score_final missing total"

        # Phase 4: the run must be in the ledger, and tailoring must have raised the score
        job = storage.ledger.find_job(url=None, company="ExampleCo", title="Python Engineer")
        assert job["found"], f"run not recorded in the ledger: {job}"
        before, after = job["score_before"], job["score_after"]
        assert before is not None and after is not None and after > before, (
            f"score did not improve: before={before} after={after}"
        )
        delta = {"score_before": before, "score_after": after}

        phases = {"load_jd": loaded, "submit_keywords": submitted, "submit_tailor": tailored}
        print(json.dumps(phases, indent=2))
        print(f"\nScore delta: {json.dumps(delta, indent=2)}")
        print(
            "\nSMOKE OK: apply handoff tools executed (load_jd + submit_keywords + submit_tailor)"
        )  # noqa: E501
        return 0
    except Exception as e:
        print(f"SMOKE FAILED: {e}", file=sys.stderr)
        return 1
    finally:
        Path(resume_path).unlink(missing_ok=True)
        shutil.rmtree(data_root, ignore_errors=True)  # the whole isolated data root
        shutil.rmtree(state_root, ignore_errors=True)  # the whole isolated state root


if __name__ == "__main__":
    sys.exit(main())

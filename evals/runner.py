"""Feed each E1/E2 fixture to a host model, save its output, run the checks, print one table.

The runner calls Claude, Codex, or Hermes from a scratch directory, or sends
chat requests directly to a local Ollama or llama.cpp server. CLI calls exclude
personal instructions and integrations; saved model choices are read separately.
Hermes may retain its built-in tools, so it measures the harness as well as the model.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import yaml
from langsmith.utils import LangSmithError

from callback.config import settings
from callback.config.logging import configure_logging
from callback.models.jd_data import JDDataError
from callback.services.host_protocols import (
    EXTRACTION_PROTOCOL,
    RESPONSIBILITIES_PROTOCOL,
    TAILOR_INSTRUCTIONS,
)
from callback.services.jd_parsing import (
    clean_responsibilities,
    drop_scored_duplicates,
    parse_jd_json,
)
from callback.services.project_ranking import trim_candidates
from evals import experiments
from evals.cases import case_dirs, case_id
from evals.checks import Check, first_failure
from evals.extract_checks import run_checks as extract_run_checks
from evals.tailor_checks import TailorCase, missing_keywords
from evals.tailor_checks import run_checks as tailor_run_checks

logger = logging.getLogger("callback.evals")

EXTRACT_DIR = Path(__file__).resolve().parent / "extract"
HOSTS = ("claude", "codex", "ollama", "llamacpp", "hermes")
LOCAL_PORTS = {"ollama": 11434, "llamacpp": 8080}
EVALS = ("extract", "tailor")
HOST_TIMEOUT_S = 900
MAX_OUTPUT_ATTEMPTS = 3
RunFn = Callable[..., subprocess.CompletedProcess]

EDIT_SCHEMA = (
    "Each edit is an object with:\n"
    "  section: str (summary | skills | experience | projects)\n"
    "  op: str (add | replace | remove)\n"
    "  target: str (required for experience/projects; exp-N-bM replaces or removes bullet M\n"
    "    of experience entry N, exp-N-context sets the context line, proj-N replaces a whole\n"
    "    project, proj-end appends one project, proj-N-desc / proj-N-bM edit a project's\n"
    "    description or bullet; N and M count from 0, as in the target ids in\n"
    "    <trim_candidates>. An experience bullet can be replaced or removed, never added:\n"
    "    to bring in stronger evidence, replace a weaker bullet)\n"
    "  value: str | dict (required for add/replace; a project add/replacement is a\n"
    "    {name, description, bullets} object)\n"
    "  category: str (optional, the skills category to add into)\n"
)


class HostError(RuntimeError):
    """The host CLI failed; the message carries the exit code and stderr tail."""


@dataclass(frozen=True)
class EvalRow:
    eval_name: str
    fixture: str
    checks: list[Check]
    stop_extract_run: bool = False

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def status(self) -> str:
        """FAIL if any check failed, else SKIP if any check was skipped (thin-expected guard,
        drifted content, etc.), else PASS."""
        if not self.passed:
            return "FAIL"
        if any(c.skipped for c in self.checks):
            return "SKIP"
        return "PASS"

    @property
    def score(self) -> str:
        """Passed checks over checks that ran, excluding skipped checks."""
        applicable = [check for check in self.checks if not check.skipped]
        if not applicable:
            return "—"
        return f"{sum(check.passed for check in applicable)}/{len(applicable)}"

    @property
    def first_failure(self) -> str | None:
        return first_failure(self.checks)

    @property
    def note(self) -> str | None:
        """The detail of the first passed check that has one, e.g. a thin-expected skip notice."""
        for check in self.checks:
            if check.passed and check.detail:
                return check.detail
        return None


def _commit() -> str:
    return subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def extract_json_object(text: str) -> dict | None:
    """The first `{` to the last `}` of a host reply, parsed; None when that is not an object."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        parsed = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        logger.warning("host reply is not JSON: %s", exc)
        return None
    return parsed if isinstance(parsed, dict) else None


def extract_prompt(jd_text: str) -> str:
    """Pass 1: today's extraction prompt, unchanged."""
    return (
        f"{EXTRACTION_PROTOCOL}\n\n"
        "Respond with only the JSON object: no prose, no code fence.\n\n"
        f"<jd_text>\n{jd_text}\n</jd_text>"
    )


def responsibilities_prompt(jd_text: str) -> str:
    """Pass 2: exactly what the host hands its subagent."""
    return (
        f"{RESPONSIBILITIES_PROTOCOL}\n\n"
        "Respond with only the JSON object: no prose, no code fence.\n\n"
        f"<jd_text>\n{jd_text}\n</jd_text>"
    )


def merge_passes(pass1: dict, pass2: dict) -> dict:
    """Swap in pass 2's key_responsibilities, then trim them like submit_responsibilities does."""
    merged = {**pass1, "key_responsibilities": pass2.get("key_responsibilities") or []}
    return drop_scored_duplicates(merged)[0]


def _pages_block(pages: dict[str, str]) -> str:
    return "\n\n".join(f"## {page_id}\n{content.rstrip()}" for page_id, content in pages.items())


def _dump(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)


def tailor_prompt(case: TailorCase) -> str:
    return (
        "You are the host model in callback's resume tailoring step. Produce the arguments for "
        'submit_tailor as one JSON object: {"edits": [...], "no_coverage": false}. Respond with '
        "only that JSON object: no prose, no code fence.\n\n"
        f"{EDIT_SCHEMA}\n"
        'Set "no_coverage": true with "edits": [] when <score_gaps> lists missing keywords and '
        "none of them can be truthfully covered from the resume or the wiki pages. Do not send "
        "polish-only edits in that case; no PDF is produced.\n\n"
        f"{TAILOR_INSTRUCTIONS}\n"
        "- Keyword mapping, not stuffing: use key_responsibilities as the employer's "
        "problems first. Map only evidenced keywords into real bullets.\n"
        "- Add a keyword only when it is supported by dated experience or clear project evidence.\n"
        "- Rewrite bullets only when the mechanism and impact are supported by the resume or the "
        "wiki pages below.\n"
        "- If no real experience backs a keyword, leave it uncovered. Do not keyword-stuff "
        "skills. Prefer fewer strong edits over many weak edits.\n\n"
        f"<sections>\n{_dump(case.sections)}\n</sections>\n\n"
        f"<keywords>\n{_dump(case.keywords)}\n</keywords>\n\n"
        # The real submit_keywords reply labels every bullet with its target id; so does the eval.
        f"<trim_candidates>\n{_dump(trim_candidates(case.keywords, case.sections))}\n"
        "</trim_candidates>\n\n"
        f"<score_gaps>\n{_dump(missing_keywords(case.sections, case.keywords))}\n</score_gaps>\n\n"
        f"<wiki_pages>\n{_pages_block(case.wiki_pages)}\n</wiki_pages>"
    )


def _claude_cmd(model: str | None) -> list[str]:
    # --bare disables keychain auth on this machine, so isolation instead comes from an
    # empty MCP config, no tools, no settings sources, and the scratch cwd below.
    cmd = [
        "claude",
        "-p",
        "--output-format",
        "json",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--tools",
        "",
        "--setting-sources",
        "",
        # Pinned: --setting-sources "" drops the user's effortLevel, and the
        # recorded baseline (2026-12-01) ran at xhigh.
        "--effort",
        "xhigh",
    ]
    return cmd + (["--model", model] if model else [])


def _codex_cmd(model: str | None, out_file: Path) -> list[str]:
    # --ignore-user-config skips $CODEX_HOME/config.toml, matching the isolation the claude
    # command above gets from --strict-mcp-config/--mcp-config '{}'/--tools ''/--setting-sources
    # '' — otherwise a configured callback MCP server or other user-level instructions would
    # leak into the supposedly isolated eval run.
    cmd = [
        "codex",
        "exec",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--sandbox",
        "read-only",
        "-o",
        str(out_file),
    ]
    return cmd[:2] + (["-m", model] if model else []) + cmd[2:]


def _hermes_cmd(model: str | None, provider: str | None) -> list[str]:
    cmd = [
        "hermes",
        "chat",
        "--query-file",
        "-",
        "--oneshot",
        "--quiet",
        "--format",
        "stream-json",
        "--safe-mode",
    ]
    if model:
        cmd.extend(["--model", model])
    if provider:
        cmd.extend(["--provider", provider])
    return cmd


def _hermes_home(home: Path) -> Path:
    if home.parent.name == "profiles":
        return home
    native_root = Path.home() / ".hermes"
    root = native_root if home.is_relative_to(native_root) else home
    try:
        name = (root / "active_profile").read_text(encoding="utf-8-sig").strip().lower()
    except FileNotFoundError:
        return home
    except (OSError, UnicodeDecodeError) as exc:
        raise HostError(f"hermes: could not read active profile: {exc}") from exc
    if not name or name == "default":
        return home
    profile = root / "profiles" / name
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", name) or not profile.is_dir():
        raise HostError(f"hermes: active profile is invalid or missing: {name!r}")
    return profile


def _read_harness_config(host: str) -> dict:
    locations = {
        "claude": ("CLAUDE_CONFIG_DIR", "~/.claude", "settings.json", json.loads),
        "codex": ("CODEX_HOME", "~/.codex", "config.toml", tomllib.loads),
        "hermes": ("HERMES_HOME", "~/.hermes", "config.yaml", yaml.safe_load),
    }
    env, default_dir, filename, load = locations[host]
    home = Path(os.path.expandvars(os.environ.get(env) or default_dir)).expanduser()
    path = (_hermes_home(home) if host == "hermes" else home) / filename
    if not path.exists():
        return {}
    try:
        config = load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, yaml.YAMLError) as exc:
        raise HostError(f"{host}: could not read model defaults from config: {exc}") from exc
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise HostError(f"{host}: config must be an object")
    return config


def _harness_defaults(host: str) -> tuple[str | None, str | None]:
    config = _read_harness_config(host)
    model = config.get("model")
    provider = None
    if host == "hermes" and isinstance(model, dict):
        provider = model.get("provider")
        model = model.get("default") or model.get("model")
        if isinstance(model, dict):
            provider = model.get("provider") or provider
            model = model.get("model")
    model_env = {"claude": "ANTHROPIC_MODEL", "hermes": "HERMES_INFERENCE_MODEL"}.get(host)
    if model_env:
        model = os.environ.get(model_env, model)
    for name, value in (("model", model), ("provider", provider)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise HostError(f"{host}: configured {name} must be a nonblank string")
    return model, provider


def _resolve_harness_defaults(args: argparse.Namespace) -> None:
    if args.checks_only or args.host in LOCAL_PORTS:
        return
    if args.model is not None and (args.host != "hermes" or args.provider is not None):
        return
    model, provider = _harness_defaults(args.host)
    args.model = args.model or model
    args.provider = args.provider or provider


def _hermes_result(stdout: str) -> str:
    try:
        events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    except json.JSONDecodeError as exc:
        raise HostError("hermes returned invalid stream-json output") from exc
    if any(not isinstance(event, dict) for event in events):
        raise HostError("hermes returned an invalid event")
    results = [event for event in events if event.get("type") == "result"]
    if len(results) != 1:
        raise HostError("hermes must return exactly one result event")
    result = results[0]
    if result.get("exit_code") != 0 or result.get("error"):
        raise HostError(f"hermes result failed: {result.get('error') or result.get('exit_code')}")
    text = result.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HostError("hermes result has no answer text")
    return text


def _claude_result(stdout: str) -> str:
    """Parse claude -p's JSON stdout and return the `result` field, or raise HostError."""
    try:
        parsed = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise HostError(f"claude returned non-JSON stdout: {stdout[:200]!r}") from exc
    result = parsed.get("result") if isinstance(parsed, dict) else None
    if isinstance(result, str):
        return result
    extra = ""
    if isinstance(parsed, dict):
        flags = {k: parsed[k] for k in ("is_error", "error") if k in parsed}
        if flags:
            extra = f" ({flags})"
    raise HostError(f"claude reply has no result: {stdout[:200]!r}{extra}")


def _local_port(host: str, port: int | None) -> int:
    return LOCAL_PORTS[host] if port is None else port


def _call_local_host(host: str, model: str, prompt: str, port: int) -> str:
    url = f"http://127.0.0.1:{port}/v1/chat/completions"
    payload = {"model": model, "messages": [{"role": "user", "content": prompt}], "stream": False}
    request = Request(
        url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=HOST_TIMEOUT_S) as response:
            content = json.load(response)["choices"][0]["message"]["content"]
    except (OSError, HTTPException) as exc:
        raise HostError(f"{host} port {port}: request failed: {exc}") from exc
    except (json.JSONDecodeError, UnicodeDecodeError, KeyError, IndexError, TypeError) as exc:
        raise HostError(f"{host} port {port}: invalid chat response: {exc}") from exc
    if not isinstance(content, str) or not content.strip():
        raise HostError(f"{host} port {port}: chat response has no answer text")
    return content


def call_host(
    host: str,
    model: str | None,
    prompt: str,
    run: RunFn = subprocess.run,
    *,
    port: int | None = None,
    provider: str | None = None,
) -> str:
    """Send one prompt to a local server or host CLI and return its reply text."""
    if host in LOCAL_PORTS:
        if model is None or not model.strip():
            raise HostError(f"--model is required for --host {host}")
        return _call_local_host(host, model, prompt, _local_port(host, port))
    return _call_cli_host(host, model, prompt, run, provider)


def _call_cli_host(
    host: str, model: str | None, prompt: str, run: RunFn, provider: str | None
) -> str:
    with tempfile.TemporaryDirectory(prefix="callback-eval-") as scratch:
        out_file = Path(scratch) / "reply.txt"
        commands = {
            "claude": _claude_cmd(model),
            "codex": _codex_cmd(model, out_file),
            "hermes": _hermes_cmd(model, provider),
        }
        cmd = commands[host]
        try:
            proc = run(
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                cwd=scratch,
                timeout=HOST_TIMEOUT_S,
            )
        except FileNotFoundError as exc:
            raise HostError(f"{host} CLI is not installed or not on PATH") from exc
        if proc.returncode != 0:
            raise HostError(f"{host} exited {proc.returncode}: {proc.stderr.strip()[-500:]}")
        if host == "claude":
            return _claude_result(proc.stdout)
        if host == "hermes":
            return _hermes_result(proc.stdout)
        try:
            return out_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise HostError("codex did not write a readable final reply") from exc


def _write_host_file(
    path: Path,
    host: str,
    model: str | None,
    raw: str,
    output: dict | None,
    commit: str,
    *,
    routing: dict | None = None,
) -> None:
    path.write_text(
        json.dumps(
            {
                "host": host,
                "model": model or "default",
                "commit": commit,
                "ran_at": _now(),
                "raw": raw,
                "output": output,
                **(routing or {}),
            },
            indent=2,
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )


def _record_host_reply(
    path: Path,
    host: str,
    model: str | None,
    raw: str,
    commit: str,
    *,
    routing: dict | None = None,
) -> dict | None:
    output = extract_json_object(raw)
    if output is None:
        logger.warning("%s: no JSON object in host reply; recorded raw text only", path.name)
    _write_host_file(path, host, model, raw, output, commit, routing=routing)
    return output


def _routing(host: str, port: int | None, provider: str | None) -> dict:
    if host in LOCAL_PORTS:
        return {"port": _local_port(host, port), "transport": "http"}
    if host == "hermes":
        return {
            "provider": provider or "auto",
            "transport": "cli",
            "isolation": "customizations_disabled",
            "builtin_tools": True,
        }
    return {}


def _host_output(
    path: Path,
    host: str,
    model: str | None,
    prompt: str,
    fixture: str,
    *,
    checks_only: bool,
    run: RunFn | None,
    commit: str,
    port: int | None = None,
    provider: str | None = None,
) -> tuple[dict | None, Check | None]:
    """The host output for one fixture: freshly produced, or read back with --checks-only.

    A host call that times out or errors fails only this fixture's row; the batch continues.
    """
    if checks_only:
        logger.info("checking saved output fixture=%s", fixture)
        if not path.exists():
            return None, Check(
                "host_output_present", False, f"{path.name} missing; run without --checks-only"
            )
        return json.loads(path.read_text(encoding="utf-8")).get("output"), None
    if run is None and host not in LOCAL_PORTS:
        raise ValueError("run is required unless checks_only")
    routing = _routing(host, port, provider)
    logger.info(
        "calling host=%s model=%s fixture=%s routing=%s",
        host,
        model or "default",
        fixture,
        routing,
    )
    try:
        raw = call_host(
            host, model, prompt, run=run or subprocess.run, port=port, provider=provider
        )
    except (HostError, subprocess.TimeoutExpired) as exc:
        message = f"{type(exc).__name__}: {exc}"
        logger.warning("%s: host call failed: %s", fixture, message)
        # A stale host file from a prior successful run must not survive this failure:
        # LangSmith and --checks-only would otherwise silently replay the old output.
        _write_host_file(path, host, model, message, None, commit, routing=routing)
        return None, Check("host_call", False, message)
    return _record_host_reply(path, host, model, raw, commit, routing=routing), None


def _validate_pass1(output: dict) -> dict:
    """Raise JDDataError on bad pass 1; return the raw reply, which is what the checks grade."""
    parse_jd_json(json.dumps(output))
    return output


def _validate_pass2(output: dict) -> dict:
    try:
        responsibilities = clean_responsibilities(output.get("key_responsibilities"))
    except JDDataError as exc:
        raise JDDataError("invalid_jd", f"invalid pass 2 key_responsibilities: {exc}") from exc
    return {"key_responsibilities": responsibilities}


def _retry_bad_output(
    path: Path,
    host: str,
    model: str | None,
    prompt: str,
    fixture: str,
    pass_name: str,
    validate: Callable[[dict], dict],
    host_kwargs: dict,
) -> tuple[dict | None, Check | None, Check | None]:
    """Call a host up to the named limit, retrying only syntactically bad replies."""
    reason = "reply did not contain a JSON object"
    for attempt in range(1, MAX_OUTPUT_ATTEMPTS + 1):
        output, gate = _host_output(path, host, model, prompt, fixture, **host_kwargs)
        if gate is not None:
            return None, gate, None
        if output is not None:
            try:
                validated = validate(output)
            except JDDataError as exc:
                reason = str(exc)
            else:
                detail = f"valid after {attempt} attempt{'s' if attempt != 1 else ''}"
                return validated, None, Check(f"{pass_name}_output", True, detail)
        if attempt < MAX_OUTPUT_ATTEMPTS:
            logger.warning(
                "%s: retrying %s attempt %d/%d: %s",
                fixture,
                pass_name,
                attempt + 1,
                MAX_OUTPUT_ATTEMPTS,
                reason,
            )
    return (
        None,
        None,
        Check(
            f"{pass_name}_output", False, f"invalid after {MAX_OUTPUT_ATTEMPTS} attempts: {reason}"
        ),
    )


def _clear_pass2_output(
    board: str, host: str, model: str | None, commit: str, port: int | None, provider: str | None
) -> None:
    _write_host_file(
        EXTRACT_DIR / f"{board}.resp.host.json",
        host,
        model,
        "skipped: pass 1 failed",
        None,
        commit,
        routing=_routing(host, port, provider),
    )


def _fresh_pass2(
    path: Path,
    board: str,
    jd_text: str,
    pass1: dict,
    host: str,
    model: str | None,
    host_kwargs: dict,
) -> tuple[dict | None, Check | None]:
    pass2, gate, pass2_check = _retry_bad_output(
        path,
        host,
        model,
        responsibilities_prompt(jd_text),
        f"{board} pass 2",
        "pass2",
        _validate_pass2,
        host_kwargs,
    )
    if gate is not None:
        return None, gate
    if pass2_check is not None and not pass2_check.passed:
        return None, pass2_check
    if pass2 is None:
        raise RuntimeError(f"{board}: pass 2 succeeded without an output")
    return merge_passes(pass1, pass2), None


def _with_pass2(
    board: str, jd_text: str, pass1: dict, host: str, model: str | None, host_kwargs: dict
) -> tuple[dict | None, Check | None, bool]:
    """Run (or replay) pass 2 and merge it into pass 1."""
    path = EXTRACT_DIR / f"{board}.resp.host.json"
    if not host_kwargs["checks_only"]:
        output, gate = _fresh_pass2(path, board, jd_text, pass1, host, model, host_kwargs)
        return output, gate, True
    if not path.exists():
        logger.warning("%s missing; checking pass 1 only (saved before pass 2 existed)", path.name)
        return pass1, None, False
    pass2, gate = _host_output(
        path, host, model, responsibilities_prompt(jd_text), f"{board} pass 2", **host_kwargs
    )
    if gate is not None:
        return None, gate, True
    if pass2 is None:
        detail = "pass 2 reply did not contain a JSON object"
        logger.warning("%s: %s", board, detail)
        return None, Check("pass2_output", False, detail), True
    try:
        responsibilities = clean_responsibilities(pass2.get("key_responsibilities"))
    except JDDataError as exc:
        detail = f"invalid pass 2 key_responsibilities: {exc}"
        logger.warning("%s: %s", board, detail)
        return None, Check("pass2_output", False, detail), True
    return merge_passes(pass1, {"key_responsibilities": responsibilities}), None, True


def _saved_pass1(
    board: str, jd_text: str, host: str, model: str | None, host_kwargs: dict
) -> tuple[dict | None, Check | None, Check | None, bool]:
    output, gate = _host_output(
        EXTRACT_DIR / f"{board}.host.json",
        host,
        model,
        extract_prompt(jd_text),
        board,
        **host_kwargs,
    )
    if gate is not None or output is None:
        return output, gate, None, False
    try:
        return _validate_pass1(output), None, None, True
    except JDDataError as exc:
        logger.warning("%s: saved pass 1 output is invalid; skipping pass 2: %s", board, exc)
        return output, None, None, False


def _fresh_pass1(
    board: str,
    jd_text: str,
    host: str,
    model: str | None,
    host_kwargs: dict,
) -> tuple[dict | None, Check | None, Check | None]:
    output, gate, pass1_check = _retry_bad_output(
        EXTRACT_DIR / f"{board}.host.json",
        host,
        model,
        extract_prompt(jd_text),
        board,
        "pass1",
        _validate_pass1,
        host_kwargs,
    )
    if gate is not None:
        pass1_check = Check("pass1_output", False, f"host error after 1 attempt: {gate.detail}")
    if gate is not None or (pass1_check is not None and not pass1_check.passed):
        _clear_pass2_output(
            board,
            host,
            model,
            host_kwargs["commit"],
            host_kwargs["port"],
            host_kwargs["provider"],
        )
    return output, gate, pass1_check


def _extract_row_checks(
    output: dict | None,
    gate: Check | None,
    pass1_check: Check | None,
    expected: dict,
    jd_text: str,
    grade_responsibilities: bool,
) -> list[Check]:
    if pass1_check is not None and not pass1_check.passed:
        return [pass1_check]
    base_checks = (
        [gate]
        if gate
        else extract_run_checks(
            json.dumps(output), expected, jd_text, grade_responsibilities=grade_responsibilities
        )
    )
    return [pass1_check, *base_checks] if pass1_check is not None else base_checks


def run_extract(
    host: str,
    model: str | None,
    boards: list[str],
    *,
    checks_only: bool,
    run: RunFn | None,
    commit: str,
    port: int | None = None,
    provider: str | None = None,
) -> list[EvalRow]:
    rows = []
    for board in boards:
        jd_text = (EXTRACT_DIR / f"{board}.md").read_text(encoding="utf-8")
        expected = json.loads((EXTRACT_DIR / f"{board}.expected.json").read_text(encoding="utf-8"))
        host_kwargs = {
            "checks_only": checks_only,
            "run": run,
            "commit": commit,
            "port": port,
            "provider": provider,
        }
        if checks_only:
            output, gate, pass1_check, run_pass2 = _saved_pass1(
                board, jd_text, host, model, host_kwargs
            )
        else:
            output, gate, pass1_check = _fresh_pass1(board, jd_text, host, model, host_kwargs)
            run_pass2 = pass1_check is None or pass1_check.passed
        grade_responsibilities = False  # only _with_pass2 knows whether pass 2 output exists
        if gate is None and output is not None and run_pass2:
            output, gate, grade_responsibilities = _with_pass2(
                board, jd_text, output, host, model, host_kwargs
            )
        checks = _extract_row_checks(
            output, gate, pass1_check, expected, jd_text, grade_responsibilities
        )
        stop_extract_run = (
            not checks_only and gate is None and pass1_check is not None and not pass1_check.passed
        )
        rows.append(EvalRow("extract", board, checks, stop_extract_run))
        logger.info("extract %s: %s", board, "PASS" if rows[-1].passed else rows[-1].first_failure)
        if stop_extract_run:
            break
    return rows


def run_tailor(
    host: str,
    model: str | None,
    dirs: list[Path],
    *,
    checks_only: bool,
    run: RunFn | None,
    commit: str,
    port: int | None = None,
    provider: str | None = None,
) -> list[EvalRow]:
    rows = []
    for case_dir in dirs:
        case = TailorCase.from_dir(case_dir)
        fixture = case_id(case_dir)
        path = case_dir / "host.json"
        output, gate = _host_output(
            path,
            host,
            model,
            tailor_prompt(case),
            fixture,
            checks_only=checks_only,
            run=run,
            commit=commit,
            port=port,
            provider=provider,
        )
        checks = [gate] if gate else tailor_run_checks(case, output)
        rows.append(EvalRow("tailor", fixture, checks))
        logger.info("tailor %s: %s", fixture, "PASS" if rows[-1].passed else rows[-1].first_failure)
    return rows


def format_table(rows: list[EvalRow]) -> str:
    width = max([len("fixture"), *(len(r.fixture) for r in rows)])
    lines = [f"{'eval':8} {'fixture':{width}}  score  result  first failing check / note"]
    for row in rows:
        last_column = row.first_failure if not row.passed else (row.note or "")
        lines.append(
            f"{row.eval_name:8} {row.fixture:{width}}  {row.score:5}  {row.status:6}  {last_column}"
        )
    return "\n".join(lines)


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", choices=HOSTS, default="claude")
    parser.add_argument(
        "--model",
        default=None,
        help="required for Ollama/llama.cpp; otherwise overrides the harness default",
    )
    parser.add_argument("--port", type=int, help="local server port (Ollama 11434, llama.cpp 8080)")
    parser.add_argument("--provider", help="Hermes inference provider override")
    parser.add_argument(
        "--eval", choices=EVALS, action="append", help="run only this eval (repeatable)"
    )
    parser.add_argument(
        "--case", action="append", help="run only this board or case name (repeatable)"
    )
    parser.add_argument(
        "--checks-only", action="store_true", help="re-run checks on saved host outputs"
    )
    parser.add_argument(
        "--no-langsmith", action="store_true", help="do not record a LangSmith experiment"
    )
    return parser.parse_args(argv)


def _validate_args(args: argparse.Namespace) -> None:
    if args.model is not None and not args.model.strip():
        raise ValueError("--model must not be blank")
    if args.host in LOCAL_PORTS and args.model is None and not args.checks_only:
        raise ValueError(f"--model is required for --host {args.host}")
    if args.port is not None:
        if args.host not in LOCAL_PORTS:
            raise ValueError("--port is only supported for Ollama and llama.cpp")
        if not 1 <= args.port <= 65535:
            raise ValueError("--port must be between 1 and 65535")
    if args.provider is not None and (args.host != "hermes" or not args.provider.strip()):
        raise ValueError("--provider must be nonblank and is only supported for Hermes")


def _selected_boards(only: list[str] | None) -> list[str]:
    boards = sorted(json.loads((EXTRACT_DIR / "sources.json").read_text(encoding="utf-8")))
    selected = [b for b in boards if not only or b in only]
    if only and not selected:
        raise ValueError(f"no extract fixtures match --case {only}")
    return selected


def _selected_cases(only: list[str] | None) -> list[Path]:
    selected = [d for d in case_dirs("tailor") if not only or d.name in only]
    if only and not selected:
        raise ValueError(f"no tailor fixtures match --case {only}")
    return selected


CHECKS_ONLY_SKIP_MESSAGE = (
    "checks-only run: LangSmith recording skipped because saved outputs may come from "
    "another host, model, or commit"
)


def _record_experiment(
    record_fn: Callable[..., str | None],
    rows: list[EvalRow],
    args: argparse.Namespace,
    run_meta: dict,
    name: str,
) -> None:
    """Record a LangSmith experiment for this eval, unless disabled or ineligible.

    --checks-only never records: the saved host outputs it replays may come from a
    different host, model, or commit than `run_meta` claims. A LangSmith failure (auth,
    network, dataset) is logged and swallowed so the local results are still printed.
    """
    if args.checks_only:
        logger.warning(CHECKS_ONLY_SKIP_MESSAGE)
        return
    if args.no_langsmith:
        return
    try:
        record_fn(rows, run_meta)
    except LangSmithError as exc:
        logger.warning(
            "%s: LangSmith recording failed (%s); local results kept; experiment not recorded",
            name,
            exc,
        )


def _run_one_eval(name: str, args: argparse.Namespace, run_meta: dict) -> list[EvalRow]:
    """Run one eval kind (extract or tailor), recording a LangSmith experiment unless disabled."""
    if name == "extract":
        rows = run_extract(
            args.host,
            args.model,
            _selected_boards(args.case),
            checks_only=args.checks_only,
            run=subprocess.run,
            commit=run_meta["commit"],
            port=args.port,
            provider=args.provider,
        )
        _record_experiment(experiments.record_extract, rows, args, run_meta, name)
        return rows
    rows = run_tailor(
        args.host,
        args.model,
        _selected_cases(args.case),
        checks_only=args.checks_only,
        run=subprocess.run,
        commit=run_meta["commit"],
        port=args.port,
        provider=args.provider,
    )
    _record_experiment(experiments.record_tailor, rows, args, run_meta, name)
    return rows


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    # Same bootstrap callback.server runs on import: env.json first, then logging.
    settings.apply_env_file()
    configure_logging(os.environ.get("CALLBACK_LOG_PATH"))
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    wanted = args.eval or list(EVALS)
    rows: list[EvalRow] = []
    try:
        _validate_args(args)
        _resolve_harness_defaults(args)
        run_meta = {"host": args.host, "model": args.model or "default", "commit": _commit()}
        run_meta.update(_routing(args.host, args.port, args.provider))
        for name in wanted:
            eval_rows = _run_one_eval(name, args, run_meta)
            rows.extend(eval_rows)
            if any(row.stop_extract_run for row in eval_rows):
                break
    except (ValueError, HostError) as exc:
        print(exc, file=sys.stderr)
        return 1
    print(format_table(rows))
    return 0 if all(r.passed for r in rows) else 1

# AGENTS.md

This file provides guidance to Codex when working in this repository.

## Northstar

**Land an interview.**

Clear AI screening and survive the human skim — with honest, interviewable
evidence. Hiring increasingly uses software to read, rank, and sort; most final
pass/reject is still human. Callback serves both stages of that path. The
deterministic score is a lower bound on AI-screening retrievability and skim
survival; host tailoring owns fuller human-gate craft (for example quantified
XYZ bullets) without inventing facts.

Every scoring, tailoring, and feedback decision must serve this goal:
- Surface real keyword and format gaps - don't paper over them.
- Never fabricate experience, skills, or metrics.
- Never keyword-stuff. Honest signal only.
- A resume that gets interviews by misrepresenting the candidate is a failure.

## Constitution

Non-negotiable principles. These do not change without an explicit design proposal.

1. **Scoring is pure and deterministic.** The scorer (`services/scorer.py`) performs literal keyword
   matching only — no synonyms, no semantic expansion, no abbreviation unfolding, no LLM
   calls. The score measures what the resume literally contains: a conservative,
   defensible lower bound, not an estimate of what a human reader would infer.
2. **Scoring measures; tailoring acts.** The scorer's job is to determine the score and
   report gaps. How to close those gaps — which edits raise the score — belongs entirely
   to the tailoring side (host judgment at graph interrupts). The scorer must never
   silently cover a gap the tailoring loop should see and act on.

## Code Review Rules

The goal of a review here is full coverage, not a highlight reel. We would
rather read ten real findings than have the two most obvious ones posted and
the rest dropped. Read every changed file and every hunk before writing
anything, and keep going after the first findings.

For each change, read enough of the surrounding code to judge it in context:
the callers of any function whose behavior or signature changed, the tests
that cover it, and any code that relies on the old behavior. Many of the bugs
we care about are not visible in the diff alone.

What to look for, in priority order:

1. Correctness: code that does not do what it claims. Wrong conditions,
   off-by-one errors, unhandled null or empty cases, incorrect async or
   concurrency handling, wrong types or units, errors swallowed or handled
   incorrectly, edge cases that crash or return wrong results.
2. Bad logic: code that runs but whose reasoning is flawed. Unreachable or
   redundant branches, conditions that are always true or false, state that
   can become inconsistent, an approach that cannot work for inputs the code
   is clearly meant to handle.
3. Regressions: existing behavior this change breaks. Changed defaults,
   removed or renamed things that are still used elsewhere, altered return
   shapes, changed ordering or timing, tests deleted or weakened to make the
   change pass.
4. Security: injection, missing authentication or authorization checks,
   secrets in code or logs, unsafe deserialization, path traversal, unvalidated
   input reaching a sensitive operation, overly broad permissions.
5. Bad practices that will cause real problems: duplicated logic that will
   drift, new behavior with no test coverage, dead code, misleading names,
   functions doing several unrelated things, resource leaks, hardcoded values
   that should be configuration.

Severity: treat everything in categories 1 to 4 as P1 at minimum, and P0 if
it could cause data loss, a security breach, or an outage. Treat category 5
as P1 when it affects maintainability or testability of the changed code.
Pure style preferences that a formatter or linter would catch are not worth
a comment.

For each finding, give the file and line, what is wrong, a concrete scenario
where it fails (the input or state, and the wrong result), and a suggested
fix. If you are unsure whether something is a bug, say so and post it
anyway with what you would need to check; an uncertain finding is more
useful to us than a missing one.

## Project Context

callback is a standalone LangGraph MCP server (stdio only). It originated as a replacement for go-apply's Go FSM; go-apply is now deprecated — callback's own behavior is the source of truth.
Differentiator: defensible LangGraph stateful-agent design for an AI-engineering portfolio.
Finite maintenance horizon - build only what the walking skeleton needs.
`BRIEF.md` is the project charter/history; this file is the active working guide.

Session state persists via LangGraph SQLite checkpointers in the per-user temp folder.
Logs default to `~/.local/state/callback/server.log`.

### Cross-harness plugin packaging

- Keep one shared plugin body at the repository root: `skills/` contains the
  host-neutral workflows, `.mcp.json` serves Claude, Codex, and generic MCP
  clients, and root `plugin.json` plus `mcp.json` serves Hermes and other Agent
  Plugins v1 hosts.
- Keep host-specific manifests as thin adapters. Do not copy or fork skills per
  harness, and do not add a native Hermes wrapper while the portable package
  covers the requirement.
- Add future harnesses by reusing the shared skills and server, with only the
  smallest discovery or launch adapter that the host requires.

## Commands

```bash
# Install deps
uv sync

# Install Playwright Chromium for URL fetching and PDF rendering
callback install-browsers

# Run the MCP server (stdio)
uv run python -m callback.server

# Or run the packaged CLI
uv run callback serve

# Configure LangSmith tracing env vars in callback's own settings file (~/.config/callback/env.json)
uv run callback config langsmith
uv run callback config status
uv run callback config env list
uv run callback config env set CALLBACK_TRACE_BACKEND langsmith
uv run callback config env unset CALLBACK_TRACE_BACKEND

# Storage mode and remote settings (moves no data)
uv run callback config storage local|remote [--database-url URL] [--bucket B] [--prefix P] [--endpoint E]

# Explicit storage migration: preview, then back up and copy (never runs on its own)
uv run callback migrate --dry-run
uv run callback migrate [--yes]
uv run callback migrate --to remote|local [--dry-run] [--yes]
uv run callback migrate --merge-into remote [--dry-run] [--yes]

# Print where a run's PDF is, or copy it (downloads it first in remote mode)
uv run callback pdf pull <job_key|session_id> [--to <dir>]

# Local Postgres 17 + MinIO for the integration tests
make test-remote
uv run callback trace-check
uv run callback trace-check --emit-test-trace

# One-time import of old run archives, the record CSV, and the old contact ledger (safe to re-run)
uv run callback ledger import --archives <folder> --csv <record.csv> --contacts-db <old.sqlite3>

# All tests
uv run pytest

# Single file / single test
uv run pytest tests/test_scorer.py
uv run pytest tests/test_scorer.py::test_keyword_match -v

# Type-check
uv run pyright

# Enforce layer boundaries (import-linter contracts in pyproject.toml)
uv run lint-imports

# Smoke scripts (end-to-end exercises against the graphs)
# Smokes refuse to run on real data: set scratch XDG_* folders and pass --scratch (see scripts/_smoke_guard.py)
uv run python scripts/smoke_apply.py --scratch
uv run python scripts/smoke_profile.py --scratch

# Evals (E3 runs in CI; E1/E2 need a host model and are marked `local`)
uv run pytest -m "not local" evals/                    # E3 + check unit tests (CI)
uv run python scripts/run_evals.py                     # E1 + E2 against `claude -p`, writes host outputs
uv run python scripts/run_evals.py --host codex --model gpt-5.6-terra --eval tailor
uv run python scripts/run_evals.py --host hermes        # saved/default model
uv run python scripts/run_evals.py --host ollama --model MODEL_NAME --port 11434
uv run python scripts/run_evals.py --host llamacpp --model MODEL_ALIAS --port 8080
uv run python scripts/run_evals.py --checks-only       # re-check saved outputs, no model call, no LangSmith upload
uv run pytest -m local evals/                          # E1 + E2 checks over the saved host outputs
# baseline 2026-09-07, claude default model: E1 2/6 (PASS cedar/reddit), E2 1/8 (see INTENT §M6)
```

## Environment

- `LOG_LEVEL`: Server log level.
- `CALLBACK_LOG_PATH`: Override the server log file path.
- `CALLBACK_APPS_DIR`: Override the root where application PDFs are written; each run gets `<root>/<YYYY-MM-DD>/<company-role-slug>/`. It moves only the PDFs, not the other data roots or the ledger. `submit_tailor`'s `output_dir` argument overrides it per call.
- `CALLBACK_STORAGE`: `local` (default) or `remote`. Remote needs the six settings below and never falls back to local data (see Storage modes).
- `CALLBACK_DATABASE_URL`, `CALLBACK_BLOB_BUCKET`, `CALLBACK_BLOB_PREFIX`, `CALLBACK_S3_ENDPOINT`, `CALLBACK_S3_ACCESS_KEY_ID`, `CALLBACK_S3_SECRET_ACCESS_KEY`: the remote settings. `callback config storage remote` writes them to `env.json` (mode 0600, hidden prompts for the three secrets). Remote mode refuses to start if `env.json` has group or other permissions (`storage_config_unsafe`).
- `CALLBACK_FETCH_PAGE_TIMEOUT_MS`: Override the Playwright page-load timeout in milliseconds. Default: `30000`.
- `CALLBACK_FETCH_OUTER_TIMEOUT_S`: Override the outer fetch timeout in seconds. Default: `35`.
- `CALLBACK_TRACE_BACKEND`: Optional tracing backend. Set to `langsmith` to enable the LangSmith adapter.
- `LANGSMITH_TRACING`: Must be `true` when `CALLBACK_TRACE_BACKEND=langsmith`.
- `LANGSMITH_ENDPOINT`: LangSmith API endpoint. Defaults to `https://api.smith.langchain.com`.
- `LANGSMITH_API_KEY`: Required for LangSmith tracing; also gates eval experiment recording. The runner logs a WARNING and skips recording when unset.
- `LANGSMITH_PROJECT`: LangSmith project name. Defaults to `Callback` when tracing is enabled.
- `XDG_DATA_HOME`: Moves the whole data root (resumes, wiki, compiled profile, ledger, default PDF folder) from `~/.local/share/callback` to `$XDG_DATA_HOME/callback`.
- `XDG_STATE_HOME`: Moves the state root (server log) from `~/.local/state/callback` to `$XDG_STATE_HOME/callback`.
- `XDG_CONFIG_HOME`: Moves the settings file from `~/.config/callback/env.json` to `$XDG_CONFIG_HOME/callback/env.json`.

Env var overrides live in `~/.config/callback/env.json`, a settings file
callback owns and reads itself at process startup, independent of any MCP
host's config file. Use `callback config langsmith` or `callback config env
...` to write it, and `callback config status` to inspect it (read-only; also
warns about a legacy `callback` entry left in `~/.claude.json` or
`~/.codex/config.toml` by an old `setup-mcp` install — run `callback
uninstall` to remove it). Restart the MCP host after config changes.

Tracing is opt-in. What a trace contains depends on the span type:

- **Tool spans** (`trace_tool`) send these arguments when present: `session_id`,
  `jd_url`, `jd_raw_text`, `jd_json`, `edits`, `page_ids`, `no_coverage`,
  `resume_label`, `output_dir`. Other arguments (resume and file paths passed to
  the profile tools, story intake, host tags) are not sent. The tool's reply is
  sent as text except for two cuts:
  - `email` and `phone` fields become placeholders anywhere, and email- and
    phone-shaped text is masked inside any string. Name, location, address and
    links become placeholders only inside a structured contact block; a name
    written inside free text or a wiki page is not caught.
  - A fixed set of profile fields is cut when it appears at the top level of a
    reply's `data`: `compiled_profile`, `sections` and `intake` become counts
    and key names, the skill lists (`skills_index`, `orphaned_skills`,
    `skill_coverage_warnings`) become counts, and `primary_skill` and
    `story_id` become `<redacted>`.

  Resume and profile content outside those fields still goes out. That includes
  resume bullet text (`trim_candidates` in the `submit_keywords` reply), the
  wiki index, project page previews (`project_candidates`), score gaps and
  keyword names, pages returned by `get_wiki_pages`, and the `submit_tailor`
  report, which names skills and states the candidate's years of experience.
- **Node spans** (`trace_node`) send lengths, key names, booleans, the two
  page-count numbers, and identifiers (`session_id`, graph and node names,
  status, error stage and code, exception class name). Never content.
- **Decision labels** (`record_decision`) say which path the code took, as span
  metadata, for example `jd_source=pasted`. Labels are booleans or lowercase
  `[a-z0-9_]` tokens, never content. A label set inside a node appears on that
  node's span. A label set in a tool body appears on the tool span and on every
  node span created after it.

API keys never go into a trace. Do not widen what node spans send.

| Label | Values | Meaning |
|---|---|---|
| `jd_source` | `fetched`, `pasted`, `pasted_after_fetch_failed` | Where the job text came from |
| `jd_extraction` | `clean`, `body_text` | Clean extraction, or whole-page text because the extraction was too short |
| `jd_capped` | true/false | Job text was cut at the 16,000-character cap |
| `jd_truncated` | true/false | Headings with no text under them: the page looks cut off |
| `initial_score_source` | `resume_file`, `sections_text`, `none` | Which text the first score was computed from |
| `experience_years` | `computed`, `partial`, `unavailable` | Whether every job entry gave a usable date range |
| `experience_evaluated` | true/false | False means the total was renormalized without ExperienceFit |
| `no_section_headers` | true/false | The resume scored first has no recognized section header: the input may not be a resume |
| `storage_mode` | `local`, `remote` | Which store the render and finalize nodes used. Never a URL, bucket or key |
| `resume_pick` | `only_one`, `first_of_many` | Several resumes registered: the first was used |
| `tailor_attempt` | `first`, `retry_after_error` | `retry_after_error` means the session's last attempt ended in a pipeline error |

`jd_extraction`, `jd_capped` and `jd_truncated` describe the fetched page only.
Ignore them unless `jd_source=fetched`.

Use `callback trace-check` to verify import/auth/project reachability before a demo.
MCP graph invokes suppress native LangChain/LangGraph auto-tracing because
callback pauses graphs at host handoff points; rely on sanitized `callback.*`
tool/node spans for LangSmith demos.

## Architecture

### Architecture pattern

Use a workflow-first ports-and-adapters shape around LangGraph. This is not an
MVC or MVVM app; those patterns fit UI applications. For callback, think:

```text
MCP adapter / controller
        |
LangGraph workflow
        |
Workflow nodes / use cases
        |
Domain services
        |
Infrastructure adapters
```

Layer rules:
- `server.py` registers the MCP tools; each tool lives in `tools/` (envelope shaping, session handoff, host-facing workflow guidance).
- `graphs/apply/graph.py` and `graphs/profile/graph.py` own graph wiring, routing, checkpointers, and interrupt boundaries. Tools reach them only through `graphs/*/api.py`.
- `graphs/apply/nodes/` and `graphs/profile/nodes/` own workflow step handlers. Keep them focused on graph state transitions and use existing services/adapters for specialized work.
- Domain services stay deterministic and easy to test: `services/scorer.py`, `services/section_edits.py`, `models/jd_data.py`, and `services/profilecompiler.py`.
- Infrastructure adapters own I/O boundaries: `services/jd_fetcher.py`, `services/extractor.py`, `render/`, `repositories/`, and `services/version_check.py`.
- Observability adapters live behind `config/observability.py`; graph code may ask for trace config, but workflow nodes should not know vendor details.

The key boundary: the host owns LLM reasoning and judgment. callback owns state,
validation, deterministic scoring, rendering, ledger recording, and explicit workflow
handoff metadata.

### Two graphs, one server

`server.py` (FastMCP) exposes fifteen tools: eight wired to two distinct LangGraph state graphs, one update check, two for search preferences, three that read and write the application ledger (`repositories/ledger.py`), and one explicit storage migration:

| Tool | Graph | Behavior |
|---|---|---|
| `load_jd` | apply | Loads JD markdown, resolves a resume label, and returns host extraction instructions. |
| `submit_keywords` | apply | Accepts host-extracted JDData, runs parse/initial score, and returns score gaps plus tailor handoff guidance. |
| `submit_responsibilities` | apply | Optional pass 2: stores the host's `key_responsibilities` list, drops terms already scored, returns the tailor handoff. |
| `submit_tailor` | apply | Applies host edits, resumes the graph, and finalizes the PDF/report artifacts. |
| `get_wiki_pages` | apply | Reads wiki pages for the active resume label. |
| `onboard_user` | profile | Starts profile intake and registers the resume plus optional source files. |
| `compile_profile` | profile | Resumes the profile graph thread (or starts a new one) and returns the recompiled profile with orphaned skills. |
| `create_story` | profile | Persists a behavioral story and returns orphaned skills; recompiles the profile in the same call. |
| `check_update` | utility | Returns current version, latest release tag, and update status. |
| `set_search_preferences` / `get_search_preferences` | utility | Save / read the user's job-search preferences. |
| `find_job` | ledger | Returns whether a posting is already in the ledger, its stored `url`, latest status, `ever_applied`, and latest `score_before` / `score_after` totals and `pdf_key` (null when unknown) (dedupe); returns its `job_key`; falls back to company + title when the URL misses; when not found, the match is weak, or a key match has no status event (a run-only job), lists that company's other jobs (`company_jobs`, up to 20) for similar-title dedupe (weaker match, see `matched_by`; a URL match with a different or missing stored title reports `key_title_mismatch`). A `url` without http(s):// is ignored. |
| `record_status` | ledger | Adds a status event to a job (by URL, company + title, or the `job_key` from `find_job`); creates the job if new; never overwrites history. A `url` without http(s):// (e.g. a recruiter thread) goes into the note and the job is keyed by company + title. |
| `export_ledger` | ledger | Writes the ledger as CSV to an absolute `.csv` path: `mode="jobs"` (default) is one row per job (latest status and scores); `mode="events"` is one row per status event with its own date; `mode="contacts"` is those events kept to EDD-reportable ones (notes starting `Contact method:`, statuses starting `Applied` or `Already applied`) - use for EDD. |
| `migrate_storage` | utility | Explicit storage migration (`action="legacy_to_db"`). `dry_run=true` (default) writes nothing and returns the plan plus a one-time `confirm_token` (10 min, tied to the plan hash). `dry_run=false` needs that token, else `migration_confirm_required`; when the host supports elicitation it also asks the user (a no cancels), otherwise the instructed confirm applies. Backs up to `<data>/backups/pre-migrate-<UTC>.tar.gz`, moves legacy stories onto pages, upgrades Alembic to head (`0002`: `profile_page`, `profile_doc`, `resume`, `storage_meta`, `runs.pdf_key`), copies the profile files into the database in one transaction (verified by count and SHA-256, then `profile_migrated_at` is stamped), and renames the old files to `<name>.migrated-<time>` (`inputs/` stays). A mismatch rolls the data back. Restart callback afterwards. Shares `repositories/migrate.py` with `callback migrate [--dry-run] [--yes]`. Moving between stores (`repositories/move.py`): `action="to_remote"` copies everything local into an empty remote (rows, resumes and every PDF, verified by SHA-256) and switches `CALLBACK_STORAGE`; `to_local` does the reverse (the old `ledger.db` is moved aside, kept); `merge_into_remote` adds this machine's data to a remote another machine uses (jobs by `job_key`, runs by `session_id`, events by identity, clashing stories renumbered and listed, index and compiled profile rebuilt, clashing blob keys get a `-machine-<hash>` suffix). With `CALLBACK_STORAGE` already `remote`, `to_remote` only upgrades the remote schema (what the `storage_migration_required` notice asks for). Nothing is deleted from the source. Missing remote settings always give `storage_not_configured` naming `callback config storage remote` (hidden prompts); the tool never collects secrets. Elicitation is only the yes/no consent. After a switch, a running server refuses with `storage_migrated_restart` until the host restarts. Shares the code with `callback migrate --to remote|local` and `callback migrate --merge-into remote` (both take `--dry-run` and `--yes`). |

All tools return JSON envelopes via `ok` / `err` (`models/envelope.py`):
- Success: `{"session_id", "status": "ok", "next_action"?, "data"?, "workflow"?, "notices"?}`. `notices` (`code`, `message`, `user_action`, `severity`) is added by `tools/storage_notices.py` around every tool and left out when empty. `storage_migration_available` means `callback migrate` has not run yet; the stamp is re-read on every call, so the notice goes away as soon as a migration finishes, even in a running server.
- A database stamped by a newer callback refuses every storage tool with `storage_schema_newer` (not retriable); `check_update` is exempt.
- A server that started before `callback migrate` moved the profile refuses every storage tool with `storage_migrated_restart` (not retriable): restart the MCP host. The file adapter also refuses reads and writes, so it never recreates `profile-wiki/`.
- Error: `{"status": "error", "error": {"stage", "code", "message", "retriable"}, "session_id"?}`

### Agent MCP Playbook

When the user asks to use callback for a job, the host should follow the workflow metadata:

1. Call `load_jd` with `jd_url` or `jd_raw_text`.
2. Extract compact JDData from `data.jd_text` using `data.extraction_protocol`.
3. Call `submit_keywords` with the same `session_id` and the compact `jd_json` string.
   If `workflow.next_tool` is `submit_responsibilities`, start a fresh subagent with exactly `data.responsibilities_protocol` and load_jd's `data.jd_text`, then send its list to `submit_responsibilities`. Skip this if you cannot start a subagent.
4. If `workflow.next_tool` is `get_wiki_pages`, use `data.wiki_index` to fetch relevant evidence pages, then call `submit_tailor`.
5. If `workflow.next_tool` is `submit_tailor`, create honest edits from `data.sections`, `data.score_gap`, wiki evidence, and `data.tailor_instructions`.
6. If `workflow.next_tool` is `onboard_user` or `create_story`, collect the missing profile evidence, compile the profile, then restart the job flow with `load_jd`.
7. After `submit_tailor`, return `data.pdf_path`, `data.ledger_path`, `data.report`, and `data.outcome` to the user.

The host owns keyword extraction and tailoring judgment. callback owns state, validation, rendering, scoring, and ledger recording.

### Storage modes

callback keeps one person's data in one of two places. Pick one per machine.

- **Local (default).** Everything lives on this machine under `~/.local/share/callback`. Until
  `callback migrate` runs, the profile is plain files (`profile-wiki/`, `compiled_profile.json`,
  `accomplishments.json`, `preferences.json`) and the ledger is `ledger.db`. After it, the
  profile lives in `ledger.db` too (tables `profile_page`, `profile_doc`, `resume`).
- **Remote.** The profile and the ledger live in a Postgres database. Resumes and PDFs live in an
  S3-compatible bucket (AWS S3, Cloudflare R2, MinIO). You host both yourself. callback never
  runs a server and never calls a hosted service of its own. `docker/storage.yml` starts
  Postgres 17 and MinIO for trying it out (throwaway passwords, bound to 127.0.0.1; `make
  test-remote` uses it). For real use, point it at your own database and bucket. Create the
  bucket first; callback does not.

Remote mode never falls back to local data. If the database or bucket is down, tools reply
`storage_unavailable` and nothing is written to the local copy. LangGraph session databases
(the paused apply and profile runs) always stay in this machine's temp folder.

#### Settings

`callback config storage local|remote` saves them to `~/.config/callback/env.json`
(`XDG_CONFIG_HOME` moves it). It moves no data. `config storage remote` saves the remote settings
only and leaves the mode alone; only `callback migrate --to remote` switches `CALLBACK_STORAGE`,
after a verified copy. `config storage local` sets the mode back to local only while local is active; it refuses while remote is active (use `callback migrate --to local`). `remote` takes
`--database-url` (no password in it), `--bucket`, `--prefix` (default `callback`) and `--endpoint`
(empty means AWS). It asks for the database password, the S3 access key id and the S3 secret key
with hidden prompts. The file is written with mode 0600. In remote mode callback refuses to start
if the file has any group or other permission (`storage_config_unsafe`). Restart the MCP host
after any change.

| Variable | Meaning |
|---|---|
| `CALLBACK_STORAGE` | `local` (default) or `remote`. Any other value is an error, not local. |
| `CALLBACK_DATABASE_URL` | `postgresql://user:password@host/db`. Required in remote mode. TLS is required unless the host is localhost. |
| `CALLBACK_BLOB_BUCKET` | Bucket name. Required in remote mode. |
| `CALLBACK_BLOB_PREFIX` | Key prefix inside the bucket, for example `callback`. Optional. |
| `CALLBACK_S3_ENDPOINT` | Endpoint URL for R2 or MinIO. Empty means AWS. Plain `http://` is refused except for localhost. |
| `CALLBACK_S3_ACCESS_KEY_ID` | Required in remote mode. |
| `CALLBACK_S3_SECRET_ACCESS_KEY` | Required in remote mode. |

`callback config status` shows the mode, the redacted target, the schema revision, whether a
migration is pending, and the backups. Secrets are masked.

#### Moving data

Nothing moves on its own. Every step below is explicit, previews first, and writes a backup.

1. **Old files into the database (one machine, local).** `callback migrate --dry-run`, then
   `callback migrate` (add `--yes` to skip the prompt). It backs up, moves any stories still in
   `accomplishments.json` onto pages, upgrades the schema, copies the profile into `ledger.db`,
   checks every page by SHA-256, and renames the old files to `<name>.migrated-<time>`.
   `inputs/` stays.
2. **First machine to remote.** Create the bucket. Run `callback config storage remote` (saves
   the settings; the mode stays local). Run `callback migrate --to remote --dry-run`, then
   `callback migrate --to remote`. It copies rows, resumes and every PDF it can find into the
   remote, verifies each by SHA-256, and only then switches `CALLBACK_STORAGE` to `remote`.
   Nothing is deleted from the local side. Needs step 1 first. Restart the MCP host afterwards.
3. **Second and later machines.** Upgrade callback, run `callback config storage remote` with the
   same settings, then `callback migrate` (it must run before a merge, even on a machine with
   no data), then `callback migrate --merge-into remote --dry-run` and
   `callback migrate --merge-into remote`. Jobs merge by `job_key`, runs by `session_id`, status
   events by identity. A story with a clashing id is renumbered (the report lists old and new
   ids). The index and compiled profile are rebuilt. Blobs with a clashing key and different
   bytes get a `-machine-<hash>` suffix. After a verified merge it switches
   `CALLBACK_STORAGE` to `remote` itself. Restart the host.
4. **Back to local.** `callback migrate --to local`. It needs the remote at the current schema.
   An existing `ledger.db` is renamed `ledger.db.replaced-<time>`, not deleted.

If the remote schema is older than this callback, replies carry `storage_migration_required`.
Running `callback migrate --to remote` against a remote you already use upgrades only its schema.

Upgrade every machine before switching any of them to remote. A callback from before this
change does not know about remote mode.

The `migrate_storage` tool does the same moves for a host agent (`action` is `legacy_to_db`,
`to_remote`, `to_local` or `merge_into_remote`). It always dry-runs first and returns a plan plus a
one-time `confirm_token` (10 minutes, tied to the plan). The real run needs that token, else
`migration_confirm_required`. When the host supports elicitation it also asks the user yes or no.
The tool never asks for secrets and never takes them as arguments: if the remote is not
configured it replies `storage_not_configured` and the user runs `callback config storage
remote` in a terminal. After any move the host must restart callback.

`callback pdf pull <job_key|session_id> [--to <dir>]` prints where a run's PDF is, and copies it
into `--to` when given. In remote mode it downloads the PDF from the bucket first. `find_job`
returns the `pdf_key` for a job's latest run.

#### Backup and restore

Every migration writes `<data>/backups/pre-migrate-<UTC>.tar.gz` (mode 0600) before it changes
anything. It holds a snapshot of `ledger.db` (jobs, runs, status events and, once migrated, the
profile tables), `profile-wiki/`, the profile JSON files and `inputs/`. It does not hold
application PDFs. If the backup fails the migration stops. A failed migration or move reports what it did, what it rolled back, the backup path and the next step to take.

**Restoring the whole tarball rolls `ledger.db` back to the moment of the backup.** Every job, run,
status event and story recorded since is lost. Before any restore, export what you have
(`export_ledger` in `jobs` and `events` modes, or copy `ledger.db` somewhere safe).

- **Go back to an older callback and keep the ledger.** Rename each `*.migrated-*` item back to
  its old name. The ledger needs no change. Stories created after the migration live only in the
  database and will not show up in the old version.
- **Stay migrated.** This is the normal path. Nothing else is needed.
- **Full restore from the tarball.** Stop callback, then export first (`export_ledger` in `jobs` and
  `events` modes) so you keep a record of what was added since the migration. Extract the whole
  tarball over the data folder and delete the `*.migrated-*` items (do not rename them back after a
  restore; the originals are already back). This rolls `ledger.db` back to the migration time. Do
  not extract with `--exclude ledger.db`: the kept `ledger.db` still holds the migration stamp and
  the profile tables, so callback keeps serving the profile from the database and ignores the
  restored files.
- Until the `*.migrated-*` items are renamed or deleted, the file adapter refuses every call.
- **Undo a move to remote.** New jobs and stories go to the remote after the move, so switching
  the mode back would hide them. Run `callback migrate --to local --dry-run`, then
  `callback migrate --to local`, then restart the MCP host. It copies the remote data back and keeps
  the old `ledger.db` as `ledger.db.replaced-<time>`. `callback config storage local` refuses while
  remote is active. Do not restore the `pre-migrate-*` tarball for this.

`callback uninstall --purge` deletes local data including `backups/`. It never touches remote
data; drop the database and empty the bucket with your provider.

#### What the host sees

Notices ride on successful replies as `notices: [{code, message, user_action, severity}]`.
Errors use stage `storage` unless noted.

| Code | Kind | Meaning and what the host does |
|---|---|---|
| `storage_migration_available` | notice | Local data has not been through `callback migrate`. Tell the user. Offer `migrate_storage` (dry run first) or `callback migrate --dry-run`. |
| `legacy_stories_pending` | notice | The count of stories still in `accomplishments.json`. Tailoring cannot see them until `callback migrate` moves them. Tools never move them. Tell the user. |
| `storage_migration_required` | notice (action required) | Remote only. The remote has no tables yet (profile and ledger calls fail until it is set up), or its schema is older than this callback (calls that need newer tables may fail). Tell the user to run `callback migrate --to remote`. |
| `storage_migrated_restart` | error | `callback migrate` or a move ran while this server was alive. Not retriable. Tell the user to restart the MCP host. |
| `storage_unavailable` | error | The database or bucket could not be reached after retries. Retriable. Nothing fell back to local. |
| `storage_not_configured` | error | Remote mode is on but settings are missing, or the mode value is unknown. Tell the user to run `callback config storage remote`, then restart. |
| `storage_config_unsafe` | error | `env.json` has group or other permissions. Tell the user to `chmod 600` it. |
| `storage_schema_newer` | error | The database was migrated by a newer callback. Not retriable. Tell the user to upgrade callback on this machine. `check_update` still works. |
| `migration_confirm_required` | error (stage `migrate`) | `migrate_storage` was called to apply without a valid token, or the token expired, was used, or the plan changed. Run a dry run, show it to the user, and use the new token. |
| `storage_error` | error | Any other storage failure. Not retriable. Show the user the message. |

`migrate_storage` can also reply `unsupported_action`, `migration_declined` (the user said no) and
`migration_failed`, all in stage `migrate`.

### Apply graph (`graphs/apply/graph.py`, `graphs/apply/nodes/`)

Linear graph with host handoff interrupts after `jd_fetch` and before `tailor`:

```text
jd_fetch -> keywords_accept -> parse_initial -> score_initial -> tailor -> render
        -> parse_final -> score_final -> report -> finalize -> END
```

`submit_tailor` resumes at `tailor`.

Errors in `tailor`, `render`, `parse_final`, or `finalize` route back to the `tailor` interrupt; `submit_tailor` returns `pipeline_error` with `retriable: true` and may be called again with the same session to retry.

Checkpointer DB: `<temp folder>/callback-<uid>/apply-sessions.db` (`paths.apply_db_path()`; the temp folder is `tempfile.gettempdir()`). Sessions idle more than 24 h are deleted when the DB is opened.
State schema: `ApplyState` in `models/state.py` (single Pydantic model - entire graph state).
Keyword extraction is host-owned: `load_jd` returns the JD markdown and extraction protocol, then `submit_keywords` stores only validated JDData submitted by the host.

### Profile graph (`graphs/profile/graph.py`, `graphs/profile/nodes/`)

Cyclic, with interrupts after `onboard` and before `create_story`:

```text
check_profile ──(resume_path or no profile)──▶ onboard ─▶ compile_profile ─▶ check_orphans
              ├─(story pending in intake)────▶ create_story ─▶ compile_profile ─┘   │
              └─(otherwise)──────────────────▶ compile_profile ─────────────────┘   │
                                                                                     ▼
                              create_story ◀──(orphans)── check_orphans ──(none)──▶ END
```

Interrupts: after `onboard`; before `create_story`. `compile_profile` and `create_story` accept an optional `session_id` to resume the thread; without one they start a new thread that `check_profile` routes to the right node.

`create_story` writes one page, `experience/story-NNN.md`, with YAML frontmatter
(`type`, `title`, `job_title`, `tags`, `story_type`, `timestamp`) and a body of
`# title` then `**Situation:**` / `**Behavior:**` / `**Impact:**` paragraphs.
`compile_profile` reads every story page and rewrites only `index.md` and
`compiled_profile.json`; it never rewrites a story page. Where the pages live depends on the
storage mode. Before `callback migrate` they are markdown files, so a hand edit to a story's body
survives `compile_profile`. After it, and always in remote mode, they are rows in the database
(`profile_page`); there is no supported way to edit one by hand, and the agent's tools only add
stories. `accomplishments.json` (files only) holds `onboard_text` and any legacy stories.
Tools never move legacy stories out of `accomplishments.json`; the nodes still call
`ProfileRepo.migrate_legacy_stories`, which does nothing. Only `callback migrate` moves them
(after a backup), and until then replies carry the `legacy_stories_pending` notice.

Checkpointer DB: `<temp folder>/callback-<uid>/profile-sessions.db` (`paths.profile_db_path()`; the temp folder is `tempfile.gettempdir()`). Sessions idle more than 24 h are deleted when the DB is opened.
State schema: `ProfileState` in `models/state.py`.

### Silent migrations

One migration runs without being asked and only logs. It predates the explicit `callback migrate`
and is unchanged by it:

- `session_store._migrate_legacy` moves session databases from old folders into the current one on
  the same machine. Those databases can hold resume text, but nothing leaves the machine.

The old lazy story migration is gone from the tools. `callback migrate` is the only thing that moves
stories out of `accomplishments.json`.

### JD Fetching (`services/jd_fetcher.py`)

URL fetching uses Playwright plus trafilatura. The fetch surface is controlled by:
- `CALLBACK_FETCH_PAGE_TIMEOUT_MS`
- `CALLBACK_FETCH_OUTER_TIMEOUT_S`
- `CALLBACK_FETCH_SETTLE_BUDGET_S`

`jd_fetch` loads the page with Playwright (Chrome user agent, `domcontentloaded` plus a content-aware settle — body text polled until stable after a ~2.5 s minimum window, or the settle budget elapses), extracts markdown with trafilatura, falls back to body text when the extraction is thin (and rejects a page that is still under 1,200 characters as `fetch_thin`), and caps `jd_text` at 16,000 characters (about 4,000 tokens), logging `fetch_oversized`. A non-2xx status raises and is logged as `fetch_status`.

Do not add a silent fallback path if URL fetch fails.

### Scoring (`services/scorer.py`)

Pure deterministic Python - no I/O, no LLM calls.

| Dimension | Max | Signal |
|---|---|---|
| KeywordMatch | 55 | Required (0.7) + preferred (0.3) keywords |
| ExperienceFit | 15 | Years met (years-only; `None` + renormalization when not evaluable) |
| ImpactEvidence | 10 | Quantified metric bullets |
| ATSFormat | 10 | Standard section headers present |
| Readability | 10 | Absence of filler phrases |

### Rendering (`render/`)

PDF rendering uses HTML + Playwright in `callback/render/html_builder.py`.

### Evals (`evals/`)

Three evals, no framework. `extract_checks.py` (E1) and `tailor_checks.py` (E2)
are pure functions over a host output and a fixture; `test_compile.py` (E3)
runs the real `compile_profile` node on a staged copy of a case. Every fixture
is committed under `evals/{extract,tailor,compile}/`: public job postings for
extract, and two invented profiles — Jane Doe and the larger Morgan Reyes —
covering tailor and compile. Nothing here is personal data.
`scripts/run_evals.py` is the only code that calls a model: it shells out to
`claude -p`, `codex exec`, or `hermes chat`, isolated with `--strict-mcp-config` and an empty
`--mcp-config`, `--tools ""`, `--setting-sources ""`, and a scratch working
directory for Claude (`--bare` is avoided because it disables keychain auth). Claude
also runs at a pinned `--effort xhigh`, since `--setting-sources ""` drops the user's
effort setting and the recorded baseline ran at xhigh,
and `--ignore-user-config` for Codex (so `$CODEX_HOME/config.toml` — and any
MCP servers or instructions it configures — can't leak into the run). Hermes uses
`--safe-mode` to disable personal customizations but may retain built-in tools.
The runner reads only saved model choices (and Hermes's model provider) before
launching isolated commands, so `--model` is optional for these three harnesses.
Ollama and llama.cpp use direct loopback HTTP chat requests and require `--model`;
`--port` overrides defaults 11434 and 8080 respectively. `--provider` is a Hermes
override. Fresh calls and saved-output checks are logged explicitly. The runner saves
the reply next to the fixture (`<board>.host.json`, `<case>/host.json`), runs
the checks, prints one table, and records the run as a LangSmith experiment
named `<commit>-<host>-<model>` when `LANGSMITH_API_KEY` is set. CI never
calls a model; tests that read host outputs are marked `local`.

With `LANGSMITH_API_KEY` set, the runner uploads every fixture's inputs (JD
text, sections, keywords, wiki pages) and outputs to LangSmith — all of it is
committed and public, so there is nothing to withhold.

### Module map

| Module | Role |
|---|---|
| `server.py` | FastMCP server: registers one function per tool from `tools/`; stdio entry point |
| `cli.py` | `callback` CLI entry point (config, ledger import, install/update, `serve`) |
| `tools/` | One module per MCP tool, plus shared helpers (`errors.py`, `workflow.py`, `profile_thread.py`, `resume_label.py`). Reach graphs only through `graphs/*/api.py` |
| `graphs/apply/` | Apply graph: `graph.py` (wiring, checkpointer), `nodes/` (10 nodes: `jd_fetch`, `keywords_accept`, `parse_initial`, `score_initial`, `tailor`, `render`, `parse_final`, `score_final`, `report`, `finalize`), `scoring.py`, and `api.py` (front door) |
| `graphs/profile/` | Profile graph: `graph.py` (wiring, router edges, interrupts), `nodes/` (`check_profile`, `onboard`, `compile_profile`, `check_orphans`, `create_story`), and `api.py` (front door) |
| `services/` | Deterministic logic and I/O adapters: `scorer.py` (ATS scorer, no I/O, no LLM), `jd_fetcher.py`, `extractor.py`, `profilecompiler.py`, `wikirenderer.py`, ledger CSV/import, `version_check.py` |
| `repositories/` | Persistence: resumes, stories, wiki, compiled profile, ledger (SQLite), session checkpointer, atomic writers |
| `models/` | Pydantic schemas: `state.py` (`ApplyState`, `ProfileState`), `envelope.py` (`ok`/`err`), JD data, profile, ledger |
| `config/` | Settings, `paths.py` (every data directory), logging, `observability.py` (trace config port and LangSmith adapter) |
| `render/` | HTML + Playwright resume rendering (`html_builder.py`, template, fonts) |
| `evals/` | Eval checks, fixtures, runner; see Evals |

## Change Discipline

- Touch only what the current task requires.
- New scoring heuristics must map to a real hiring-gate mechanism and stay deterministic.
- Scoring weights live in config - don't hardcode them.
- All fallbacks must be explicit, logged, and approved.
- Don't add complexity beyond the walking skeleton. When tempted toward pgvector, LLM-as-judge, provider clients, RAG, or an eval harness, stop unless there is an explicit OpenSpec proposal for it.
- Do not move keyword extraction, evidence selection, or resume-tailoring judgment into callback server-side LLM calls unless explicitly requested through a proposal.
- Do not organize new work as MVC/MVVM. Use the workflow-first ports-and-adapters pattern above.
- Active design proposals live in `openspec/changes/`. Check there before redesigning a graph.

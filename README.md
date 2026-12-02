# callback

[![CI](https://github.com/thedandano/callback/actions/workflows/ci.yml/badge.svg)](https://github.com/thedandano/callback/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/thedandano/callback)](https://github.com/thedandano/callback/releases)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE.md)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue)](https://www.python.org/downloads/)
[![MCP compatible](https://img.shields.io/badge/MCP-compatible-brightgreen)](https://modelcontextprotocol.io/)

### Your resume has to clear software *and* a human skim to land an interview.

You send out forty applications and hear nothing. Often that silence starts with a filter that scanned your resume for the words the posting asked for, didn't find enough of them, and sorted you below the line where a recruiter stops reading. Even after that, a person still has to want to talk to you.

callback closes both gaps without lying on your behalf.

Give it a job posting. It scores your resume against that specific posting, tells you which keywords you're missing and what they're worth, rewrites your bullets using work you actually did, and hands back a finished PDF. It runs inside the AI assistant you already have open, so there's no new app to learn.

Roughly how a session goes:

```
You:      Tailor my resume for https://boards.example.com/senior-backend

callback: Score 58/100. Missing required: Kubernetes, Terraform, gRPC.
          Found matching evidence in 3 of your stories.
          Tailored 6 bullets. Rewrote 2 filler openers.
          Score 81/100. PDF ready.
```

**It will not make things up.** Every rewritten bullet is built from evidence you gave it during setup. It won't invent a skill you don't have, and it won't pad your resume with keywords you can't back up in an interview. A resume that clears the filter and then falls apart on the phone hasn't helped you.

**The score is real arithmetic, not a vibe.** Plain Python, no model in the loop. The same resume and the same posting always produce the same number, so when you change something you can tell whether it actually helped.

**It admits what it can't see.** The score predicts whether AI screening and a recruiter's keyword search surface you and whether your resume survives a ten-second skim — a lower bound on the path to an interview. It doesn't know about work authorization, location, or job-title match, and it will never promise you an interview.

---

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) on your `PATH`, Python 3.12 or newer, and your resume as a PDF, DOCX, or TXT file. That's it. The server downloads itself.

### Claude Code

```
/plugin marketplace add thedandano/callback
/plugin install callback@callback
```

Restart your session, or run `/reload-plugins`.

### Codex

```
codex plugin marketplace add thedandano/callback
codex plugin add callback@callback
```

Restart your session afterward.

### Hermes Agent

```
hermes plugins install thedandano/callback
hermes plugins enable callback
hermes plugins list --plain --no-bundled
```

Portable plugins are installed disabled by default, so the `enable` step is required.
Start a fresh chat afterward so Hermes connects the plugin's MCP server. `hermes
mcp list` shows user-configured servers, not MCP servers bundled in portable
plugins.

Plugin skills are not shown by the `hermes skills list` command or added to the
system prompt. In a chat, ask Hermes to call `skills_list`; it returns the full
generated names, such as `agent-plugin-callback-<hash>:tailor-resume`. Load one
with `skill_view("<qualified-name>")`. Do not assume the namespace is
`callback:`.

Claude, Codex, Hermes, and future plugin-capable hosts share the same `skills/`
directory. Only their discovery names and MCP launch adapters differ.

### Cursor, Claude Desktop, or any other MCP client

Paste this into the client's MCP config. `uvx` fetches, builds, and runs the server straight from GitHub, so there's nothing to install first.

```json
{
  "mcpServers": {
    "callback": {
      "command": "uvx",
      "args": [
        "--from",
        "git+https://github.com/thedandano/callback",
        "callback",
        "serve"
      ]
    }
  }
}
```

Restart the client.

Give the first launch a minute. `uvx` downloads the server and its dependencies, then the server quietly installs a headless Chromium browser that it uses to read job postings and render PDFs. Every launch after that is quick.

<details>
<summary>Prefer the standalone CLI?</summary>

You don't need this for any of the installs above. Use it if you want the `callback` command in your own shell, for scripting or for a client without plugin support.

```bash
uv tool install git+https://github.com/thedandano/callback.git
callback install-browsers      # headless Chromium, for reading postings and rendering PDFs
```

Register `callback` with your MCP client the normal way for that client (e.g. add it to `~/.claude.json` or `~/.codex/config.toml`), then restart the client.

Run `callback config status` to confirm your settings. It's read-only and shows the contents of `~/.config/callback/env.json`, the file callback itself owns for tracing and other overrides — no MCP host config file needed.

</details>

> Not on PyPI yet. Installing from the GitHub URL is the supported path for now.

---

## First run

### Set up your profile

callback can't tailor anything until it knows about you. In your assistant, ask for it in plain English:

```
Set up callback for my job search
```

That runs the `setup-callback` skill, which registers your resume, builds your profile, and captures what you're looking for. You do this once.

Your profile is a set of behavioral stories: short write-ups of things you actually did, in Situation / Behavior / Impact form. That's the evidence callback pulls from when it rewrites a bullet, and it's the reason the tool can tailor without inventing anything. Setup will walk you through your first few, and you can add more whenever you think of them.

### Tailor your first resume

```
Tailor my resume for https://example.com/careers/some-job
```

You get a scored gap report and a tailored PDF; each run is also recorded in callback's ledger (`~/.local/share/callback/ledger.db`). By default PDFs land in `~/.local/share/callback/applications/`.

If your assistant runs in a sandbox that can't reach your home directory, tell it where to put the PDF instead and it will pass that path through.

---

## Everyday use

Ask for these in plain English or use the slash command.

| Skill | Use it to |
|---|---|
| `setup-callback` | Set up everything in one pass: paths, resume, preferences. Start here. |
| `onboard-profile` | Register a resume, add accomplishments, or write a new story. |
| `tailor-resume` | Score and tailor for one job posting. |
| `export-ledger` | Export the ledger to CSV, optionally by status or date. |
| `scan-job-leads` | Find and dedupe job leads. Doesn't apply to anything. |
| `apply-to-job` | Score, tailor, stage, and record an application. |

Actually submitting an application always needs your approval in the moment. callback won't send anything on your behalf.

---

## How the score works

Five dimensions, 100 points. Each one stands in for a real gate your application has to clear.

| Dimension | Max | What it measures |
|---|---|---|
| KeywordMatch | 55 | Required keywords (weighted 0.7) and preferred ones (0.3). Whether a recruiter's search finds you at all. |
| ExperienceFit | 15 | Whether you meet the stated years of experience. Skipped and renormalized when the posting doesn't say. |
| ImpactEvidence | 10 | How many bullets carry a real, quantified result. |
| ATSFormat | 10 | Standard section headings, so the parser doesn't mangle your resume. |
| Readability | 10 | Absence of filler like "responsible for" and "worked on". |

Passing mark is 70. Weights live in `ScoringConfig` in `callback/services/scorer.py` if you want to argue with them.

The number is worth what it's worth. It can't see your work authorization, your location, whether your job title matches the req, how recent your skills are, or degree and clearance filters. Those account for a lot of automatic rejections and callback has no visibility into any of them. Read the score as "will I survive the search and the skim", not "will I get called".

---

## What happens to your resume

callback makes three kinds of outbound network calls. It fetches the job posting from the URL you give it. It checks the GitHub releases API for updates. And if you turn on LangSmith tracing, which is off by default, it sends traces to your own LangSmith project. Those traces include the job URL, the posting text, the extracted keywords, your submitted edits, and output paths. They also include the resume content callback hands to your client for tailoring: resume bullets, the wiki index, project previews, and any wiki pages your client asks for (including story text). Email addresses and phone numbers are masked, the contact block of your resume is replaced with placeholders, and the compiled profile and the full resume sections block are reduced to counts.

Scoring, parsing, and PDF rendering all happen on your machine. callback never calls an AI model itself.

If you turn on remote storage (below), callback also talks to the Postgres database and the S3-compatible bucket that you configured, and nowhere else. Your resume, stories, ledger and PDFs are stored there.

The part worth understanding: callback hands your resume sections to your MCP client so that client's model can write the tailored bullets. If you're using a cloud assistant, your resume content goes to that provider under their terms, the same as if you'd pasted it into the chat window. That's how the tool works, and you should know it before you point it at your resume.

Each tailoring run is saved in your application history with the posting text, your original and tailored resume text, and the scores, so a past score can be checked later. That history stays in your own storage. Only score totals come back out through `find_job` and `export_ledger`.

By default your profile, applications, and history live in `~/.local/share/callback/`. To use the same data from more than one machine, see [Storage and several machines](#storage-and-several-machines).

---

## Storage and several machines

By default everything stays on one machine. If you work from more than one, you can keep your
profile, ledger and PDFs in storage you host yourself:

- **Local** (default): files and a SQLite ledger under `~/.local/share/callback/`.
- **Remote**: a Postgres database (profile and ledger) plus an S3-compatible bucket (resumes and
  PDFs). Use your own server, Neon or Supabase for Postgres, and R2, S3 or MinIO for the bucket.
  `docker/storage.yml` starts Postgres 17 and MinIO on your machine for a trial. Its passwords
  are throwaway; do not use it for real data.

If the remote is down, callback says so and stops. It never quietly writes to a local copy.

### Upgrade, then switch

1. **Upgrade callback on every machine first** (`callback update`). A callback from before this
   change does not know about remote mode.
2. **Move your old files into the database** (once per machine). Nothing runs on its own.
   ```bash
   callback migrate --dry-run     # show the plan, change nothing
   callback migrate               # back up, copy, check, then rename the old files
   ```
   This writes a backup tarball to `~/.local/share/callback/backups/`, copies your profile into
   the ledger database, checks every page, and renames the old files to `<name>.migrated-<time>`.
3. **First machine, to remote.** Create the bucket in your provider first. callback does not.
   ```bash
   callback config storage remote          # saves the settings; asks for the password and keys (hidden)
   callback migrate --to remote --dry-run
   callback migrate --to remote
   ```
   It copies rows, resumes and every PDF it can find, checks each copy, and only then switches
   the mode to remote. Nothing is deleted locally. Restart your MCP client afterwards.
4. **Other machines.** Run `callback config storage remote` with the same settings, then
   `callback migrate` (it must run before a merge, even on a machine with no data). Add the
   machine's own jobs and stories with `callback migrate --merge-into remote --dry-run`, then
   without `--dry-run`. Clashing story ids are renumbered and listed in the report. After a
   verified merge it switches the mode to remote itself. Restart your client.
5. **Back to local:** `callback migrate --to local`.

`callback config storage` writes `~/.config/callback/env.json` with mode 0600. In remote mode
callback refuses to start if that file has any group or other permission. The settings are
`CALLBACK_STORAGE`, `CALLBACK_DATABASE_URL`, `CALLBACK_BLOB_BUCKET`, `CALLBACK_BLOB_PREFIX`,
`CALLBACK_S3_ENDPOINT`, `CALLBACK_S3_ACCESS_KEY_ID` and `CALLBACK_S3_SECRET_ACCESS_KEY`.
`callback config status` shows the mode and schema (secrets masked).

Your assistant can run the same moves through the `migrate_storage` tool. It always shows a plan
first and needs a one-time token from that plan, and it asks you to confirm. It never asks for
passwords or keys. You enter those in the terminal.

### Get an older PDF on another machine

```bash
callback pdf pull <job_key|session_id>              # prints the path
callback pdf pull <job_key|session_id> --to ~/Desktop
```

In remote mode it downloads the PDF from the bucket first.

### Backups and undo

Every migration writes `~/.local/share/callback/backups/pre-migrate-<time>.tar.gz` (owner-only)
before it changes anything. It holds a snapshot of the ledger, the profile files and your original
resumes. It does not hold application PDFs. If a migration or move fails, it tells you what it did, what
it rolled back, the backup path and the next step.

**Restoring the whole tarball rolls your ledger back to the moment of the backup.** Every job,
run, status event and story recorded since is lost. Before restoring, export your ledger
(`export_ledger`, in `jobs` and `events` modes) or copy `ledger.db` somewhere safe.

- To go back to an older callback and keep your ledger, rename each `*.migrated-*` file back to
  its old name. Stories you added after the migration live only in the database, so the old
  version will not see them.
- To stay migrated, do nothing. This is the normal path.
- To restore fully from the tarball, stop callback and export first (`export_ledger`, in `jobs`
  and `events` modes) so you keep a record of what was added since. Restore the whole tarball over
  `~/.local/share/callback/` and delete the `*.migrated-*` files. This rolls your ledger back to the
  migration time. Do not restore it without `ledger.db`: callback would keep using the profile in
  the database and ignore the restored files.
- To undo a move to remote, run `callback migrate --to local --dry-run`, then
  `callback migrate --to local`, then restart your client. New jobs and stories went to the remote,
  so this copies them back. The old local ledger is kept as `ledger.db.replaced-<time>`.
  `callback config storage local` refuses while remote is active. Do not restore the tarball for
  this.

### What your assistant may tell you

- *A storage migration is available* (`storage_migration_available`): you have not run
  `callback migrate` yet. Nothing breaks. Run it when you are ready.
- *Stories are waiting in accomplishments.json* (`legacy_stories_pending`): tailoring cannot see
  them until `callback migrate` moves them.
- *Restart callback* (`storage_migrated_restart`): a migration ran while your client was open.
  Restart the client.
- *Storage unavailable* (`storage_unavailable`): the database or bucket did not answer. Try again.
- *Storage not configured* or *unsafe* (`storage_not_configured`, `storage_config_unsafe`): run
  `callback config storage remote`, or `chmod 600 ~/.config/callback/env.json`.
- *Schema newer* (`storage_schema_newer`): another machine already upgraded the database. Run
  `callback update` here.
- *Remote schema older* (`storage_migration_required`): run `callback migrate --to remote`.
- `migration_confirm_required`: the assistant must run a dry run and show you the plan again.
- `storage_error`: something else failed. The message says what.

---

## Optional: tracing with LangSmith

callback runs fine without this. Turn it on if you want to watch the graph execute.

```bash
callback config langsmith                                  # guided setup
callback config langsmith --api-key lsv2-... --project Callback   # noninteractive

callback config status            # inspect; secrets redacted by default
callback config env list --show-secrets

callback config env set CALLBACK_TRACE_BACKEND langsmith
callback config env unset LANGSMITH_API_KEY

callback trace-check --emit-test-trace      # verify it works
```

These commands write to `~/.config/callback/env.json` (override the location with `XDG_CONFIG_HOME`), a settings file callback owns and reads itself at startup — independent of how you installed it (plugin, standalone CLI, or a hand-edited MCP config). Restart your MCP client after any change so it picks up the new environment.

<details>
<summary>Tracing details</summary>

Set `CALLBACK_TRACE_BACKEND=langsmith`, `LANGSMITH_TRACING=true`,
`LANGSMITH_ENDPOINT=https://api.smith.langchain.com`, `LANGSMITH_API_KEY=<key>`, and
optionally `LANGSMITH_PROJECT`, which defaults to `Callback`.

Two layers are in play: LangGraph `RunnableConfig` metadata for graph runs, and sanitized
decorator spans for MCP tool calls and graph nodes.

The server suppresses native LangChain and LangGraph auto-tracing around graph invocation,
because callback deliberately pauses its graphs to hand control back to the MCP client.
Without that suppression, LangSmith shows a graph run stuck as pending while it waits for
the next tool call. The sanitized `callback.*` spans are the supported surface.

Tool spans carry the tool's main arguments and its reply. Emails, phone numbers and the
resume contact block are masked, and the `sections` and `compiled_profile` blocks are
reduced to counts. Resume bullets offered for trimming, the wiki index, project previews
and any wiki pages your client requests are sent as text. Node spans carry only lengths,
key names, booleans and identifiers. Where the code chose a path, the span also carries a
short label saying which, such as `jd_source=pasted` or `jd_truncated=true`. API keys are
never sent.

</details>

---

## Maintenance

```bash
callback logs --follow          # default: ~/.local/state/callback/server.log
callback update                 # upgrade via uv tool upgrade
```

`callback logs` also takes `--project-logs`, which reads `./.callback/server.log`, or
`--log-path <path>`.

To bring older job-hunt records into the ledger once (safe to run again; your source files are
only read):

```bash
callback ledger import --archives <folder> --csv <record.csv> --contacts-db <old.sqlite3>
```

Each flag is optional, and `--archives` can be repeated.
The command reports imported jobs and status events separately for each source.

To uninstall:

```bash
callback uninstall              # remove MCP server entries from Claude and Codex
uv tool uninstall callback      # remove the tool
```

Adding `--purge` to the first step also deletes `~/.local/share/callback/`, which holds your
PDFs, the ledger and `backups/`, along with `~/.local/state/callback/` for logs. Session databases live in the temp folder, not there.
You can't undo that. Remote data (your database and bucket) is never touched; drop it with your provider.

---

## Scheduling a recurring scan

Point a scheduler at the `scan-job-leads` skill.

Claude `/schedule`, weekday mornings:

```
/schedule "0 8 * * 1-5" Use the scan-job-leads skill. Read search preferences via get_search_preferences, scan configured sources within lead_recency_days, dedupe every lead with find_job against callback's ledger, and return the standard scan-job-leads summary with recommended leads for apply-to-job.
```

Or plain cron:

```cron
0 8 * * 1-5  claude --print "Use the scan-job-leads skill." >> ~/job-scan.log 2>&1
```

Afterward, run `apply-to-job` on the leads you want. Submitting still needs your approval.

---

## MCP tools

The skills above cover normal use. These are the tools underneath, if you want to build your
own flow.

| Tool | Description |
|---|---|
| `load_jd` | Fetch a job posting from a URL, or accept raw text. Returns the posting as markdown plus extraction instructions. |
| `submit_keywords` | Accept the client-extracted job data: title, required and preferred keywords, seniority, years. Scores the resume and returns keyword gaps. |
| `submit_responsibilities` | Optional second pass: send the job's responsibilities as short keywords, for tailoring. Not scored. |
| `submit_tailor` | Apply bullet edits, render the PDF, score the result, produce the report. |
| `get_wiki_pages` | Fetch pages from your behavioral-story profile by path. |
| `onboard_user` | Register a resume, skills file, and accomplishments doc. |
| `compile_profile` | Recompile your profile from all stored stories. |
| `create_story` | Save a new behavioral story for a skill. |
| `set_search_preferences` | Save your job-search preferences. |
| `get_search_preferences` | Read your job-search preferences. |
| `check_update` | Report the current version, the latest release tag, and whether an update is available. |
| `find_job` | Check whether a job is already in the ledger, its stored URL, latest status, `ever_applied`, and score totals (dedupe). |
| `record_status` | Add a status (Applied, Rejected, ...) to a job in the ledger; never overwrites history. A non-http(s) `url`, like a recruiter thread, goes into the note. |
| `export_ledger` | Write the ledger as CSV to an absolute path: one row per job (latest status and scores), with `mode="events"` one row per status event with its own date, or with `mode="contacts"` only the EDD-reportable events (notes starting `Contact method:`, statuses starting `Applied` or `Already applied`). |
| `migrate_storage` | Move your data: old profile files into the database, to or from remote storage, or merge a second machine into a shared remote. Dry run first, then a one-time confirm token. Never takes secrets. |

The client owns keyword extraction and tailoring judgment. callback owns state, validation,
scoring, rendering, and archival. The full handoff protocol is in
[CLAUDE.md](CLAUDE.md#agent-mcp-playbook).

---

## Development

```bash
git clone https://github.com/thedandano/callback.git
cd callback
uv sync
uv run playwright install chromium     # one-time

uv run pytest                          # tests
uv run pyright                         # type check
uv run ruff check                      # lint
uv run python -m callback.server       # run the server locally
```

For a development install that puts the CLI on your `PATH`:

```bash
make install
```

Then register `callback` with your MCP client the normal way for that client (e.g.
add it to `~/.claude.json` or `~/.codex/config.toml`), same as the standalone CLI
install above.

`make install` embeds a build version derived from git. A clean checkout of `origin/main`
prints the package version. Commits ahead of it get a suffix like `1.1.0-03-a1b2c3d`, and
uncommitted changes add `-dirty`.

Architecture, graph design, and change discipline are documented in
[CLAUDE.md](CLAUDE.md) and [BRIEF.md](BRIEF.md).

### Model evals

The runner sends each saved job or resume example to a model, saves its reply,
then runs the extraction or tailoring checks. It tests those answers directly;
it does not run the full MCP workflow or fetch live job postings.

```bash
uv run python scripts/run_evals.py --host claude       # saved/default model
uv run python scripts/run_evals.py --host codex        # saved/default model
uv run python scripts/run_evals.py --host hermes       # saved/default model
uv run python scripts/run_evals.py --host hermes --provider openrouter --model MODEL_ID
uv run python scripts/run_evals.py --host ollama --model MODEL_NAME
uv run python scripts/run_evals.py --host llamacpp --model MODEL_ALIAS
```

Replace the capitalized names with your model or server alias. `--model` is
required for Ollama and llama.cpp. Start the local server and load the model
first; installing the CLI alone is not enough. Ollama defaults to port `11434`,
and llama.cpp defaults to `8080`. Override either port with `--port`:

```bash
uv run python scripts/run_evals.py --host ollama --model MODEL_NAME --port 12345
uv run python scripts/run_evals.py --host llamacpp --model MODEL_ALIAS --port 8081
```

Both local targets use their OpenAI-compatible chat endpoint on `127.0.0.1`.
For llama.cpp, use the model alias set when starting `llama-server`.

For Claude, Codex, and Hermes, `--model` overrides the harness default. Without
it, the runner reads the saved model name from the harness's user settings, then
passes that name to the isolated CLI. It respects `CLAUDE_CONFIG_DIR`,
`CODEX_HOME`, and `HERMES_HOME`; Claude's `ANTHROPIC_MODEL` and Hermes's
`HERMES_INFERENCE_MODEL` environment overrides also apply. With no saved choice,
the runner leaves model selection to the CLI. Claude always runs at `--effort xhigh`,
the level the recorded baseline used. The runner does not copy other user
settings, Codex profile overrides, or custom provider definitions. Hermes follows
its active profile, including an explicit profile directory in `HERMES_HOME`.

Hermes also reads the provider from its saved `model` settings; `--provider`
overrides that choice. Authentication stays with the harness. Hermes uses
`--safe-mode` to exclude personal rules, memory, plugins, and MCP connections,
but may retain built-in tools. Its results measure the harness as well as the
model; direct Ollama and llama.cpp calls have no tools. Use a Hermes version
supporting `--query-file`, `--safe-mode`, and `--format stream-json`.

Run one example or check saved replies without calling a model:

```bash
uv run python scripts/run_evals.py --host ollama --model MODEL_NAME --eval extract --case reddit
uv run python scripts/run_evals.py --checks-only
```

The runner logs before each host call. Each fresh run overwrites that example's
`host.json`; failed calls replace stale replies with a recorded error. Runs are
sequential, and simultaneous runs would overwrite each other's files. Local
port and Hermes provider settings are saved with the results and sent to
LangSmith experiment metadata. `--no-langsmith` skips experiment uploads;
`--checks-only` always stays offline and needs no model.

---

## License

[MIT](LICENSE.md).

---

If callback got you past a filter, star the repo. That's the easiest way to help the next
person find it. Bugs and ideas go in [issues](https://github.com/thedandano/callback/issues).
Forks and pull requests welcome.

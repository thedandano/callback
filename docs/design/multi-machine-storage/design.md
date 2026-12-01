# Design: multi-machine storage (ports and adapters)

Status: **draft, under review.** Diagrams are in `design.html`, which has the same basename.

## 1. Context

### Objective

Let one person use callback from several machines with the same profile, ledger and PDFs. The same build must still run fully local, or against storage the user hosts themselves.

### Background

Today callback keeps its data in about six places on one machine. The [storage inventory](#appendix-a-storage-inventory-today) lists them: markdown and JSON files under `~/.local/share/callback`, a SQLite `ledger.db`, PDFs under `applications/`, and temporary LangGraph session databases. A second machine starts empty. Copying the folder by hand, or syncing it with Dropbox or iCloud, risks corrupting SQLite.

Earlier in this conversation we settled two things:

- **Relational, not NoSQL.** The ledger is relational (jobs → runs → status events, plus dedupe lookups). The profile documents are small and fit JSON columns. SQLite and Postgres give the same model locally and on a server. The user already agreed to this, so it is not re-argued here.
- **The wiki moves into the database.** The user never edits the markdown by hand, because the agent edits it through MCP tools. Being able to open the files in an editor is worth nothing to this user.

This reverses the DECISIONS.md entry "State owner: client … a shared service was considered and rejected". M1 adds a new decision entry.

**North Star check (land an interview):** the user applies from more than one machine. A split profile or ledger means duplicate applications, missed status updates, and tailoring from stale evidence. All three hurt the odds of getting an interview. BRIEF.md says to add complexity only when an explicit proposal makes it serve the North Star, and this document is that proposal.

**Observed fact about the user's machine:** no `ledger.db` exists anywhere under `~` (checked 2026-11-30). `env.json` does not exist either, so `XDG_DATA_HOME` is not overridden. The profile files are present. Migration must therefore handle "profile files present, no ledger yet" as a normal case.

## 2. Design

### Overview

Every read and write goes through three **ports**, which are Python `Protocol` classes, the Python version of Java interfaces. A small **factory** reads the settings and hands back the right **adapters**, the concrete classes behind those interfaces:

| Port | Local adapter (default) | Remote adapter |
|---|---|---|
| `ProfileRepo`: wiki pages, stories, onboard text, compiled profile, sections, preferences, resume registry | SQL adapter on SQLite (`ledger.db`) | Same SQL adapter on Postgres |
| `LedgerRepo`: jobs, runs, status events | SQL adapter on SQLite (`ledger.db`) | Same SQL adapter on Postgres |
| `BlobStore`: original resumes, tailored PDFs | Local folder adapter (`inputs/`, `applications/`) | S3 adapter. One API covers AWS S3, Cloudflare R2 and self-hosted MinIO. |

A fourth adapter, the **legacy file adapter**, implements `ProfileRepo` over today's markdown and JSON files. It is the active adapter until the user runs `callback migrate`. After that, only `callback migrate` reads it.

One SQL adapter serves both SQLite and Postgres through SQLAlchemy Core. SQLAlchemy Core is a query builder, not an ORM, roughly like JDBC plus a type-safe SQL DSL. "Local" versus "remote" for the database is therefore only a different connection URL. Blob storage really does differ between local and remote, so it gets two adapters.

LangGraph session checkpoints **stay local**, in today's temp-folder SQLite. Sessions last minutes, and resuming a half-finished job on a different machine is not a goal.

### Functional requirements

1. A fresh install with no settings works exactly as today: fully local, with no network.
2. A user can point callback at Postgres plus an S3-compatible bucket and get the same profile, ledger and PDFs on every machine.
3. A user on an older layout upgrades without anything breaking. Tools keep working on the old data until the user chooses to migrate.
4. No migration ever runs silently. Every migration is either started by the user through the CLI, or run by the host agent through the `migrate_storage` tool after the user has confirmed it. Either way it is previewed first, backed up, verified afterwards, and reported.
5. The host agent is told when a migration is available, through a `notices` field in the tool reply, so it can tell the user.
6. The user can move data local → remote and back with the same command.

### Capacity estimates

The system has one user. The horizon is the project's finite maintenance window, about a year.

- Jobs: roughly 500 a year. Runs: about 1 to 2 per job. Status events: about 3 per job. All of it stays well under 10 MB of rows.
- Wiki pages: under 100 per resume label, each a few KB.
- PDFs: about 100 KB each, under 100 MB a year. Original resumes amount to a few files.
- Load: single-digit queries per tool call, one stdio process per machine, and at most 2 or 3 machines active at once.

Any free-tier Postgres (Neon, Supabase) or a small self-hosted container is plenty. Nothing here needs a pool larger than 1, a cache or sharding.

### Interfaces

**New MCP tool: `migrate_storage`** (decided 2026-11-30). The host agent can run a migration, but only through a gate the user controls. It works like a bank's "are you sure?" step before a transfer.

- **Inputs:** `action` (`legacy_to_db`, `to_remote`, `to_local`, `merge_into_remote`), `dry_run` (default `true`), and `confirm_token`.
- **Step 1, dry run.** It returns the same plan the CLI `--dry-run` prints (counts, target, backup path, PDFs that can't be found) plus a **one-time `confirm_token`**. The token expires after 10 minutes and is bound to a hash of that plan. It writes nothing.
- **Step 2, run.** `dry_run=false` requires the token. If no token is passed, the token has expired, or the data changed since the dry run so the plan hash no longer matches, the call is refused with `migration_confirm_required`, and the agent has to run a fresh dry run. A dry run therefore always comes first.
- **User consent:**
  - If the host supports MCP elicitation, where the server asks the user directly in the host's UI (FastMCP `ctx.elicit`), step 2 asks *the user* "Run this migration? (summary)". The agent cannot answer for them, and a "no" cancels.
  - If the host has no elicitation, the tool description and the step 1 reply both tell the agent it must show the plan to the user and get an explicit yes first. **Known limit:** without elicitation, callback cannot prove a human said yes, and a careless agent could confirm on its own. That is acceptable because the backup, the verify and the rollback still protect the data, and the reply reports what ran.
- **Credentials never pass through the agent.** `to_remote` and `merge_into_remote` read the database URL and storage keys from `env.json`. If they are missing, the tool either asks for them through elicitation, which goes to the server and not into the agent's transcript, or returns `storage_not_configured` with the CLI command `callback config storage remote` for the user to run. The tool has no secret inputs.
- **Reply:** the same report the CLI prints (counts moved, backup path, schema revision, missing PDFs, renumbered stories, undo steps) in `data.report`. It also carries a notice telling the agent to relay the report to the user.
- **Shared code:** the CLI and the tool both call `repositories/migrate.py`. The CLI is the fallback path when no agent is involved.

**MCP tools.** The fourteen existing tools keep their names and inputs. Reply changes are additive only:

- `OkEnvelope` gains an optional top-level `notices: list[Notice]`. A `Notice` has a `code`, a `message`, a `user_action` (the exact command), and a `severity` of `info` or `action_required`. `to_reply` already drops empty fields, so replies with no notice keep today's exact shape. `tests/test_envelope.py` and `tests/test_tool_contract.py` change to cover it.
- `submit_tailor` keeps `data.pdf_path`, which is always a local file the host can hand to the user, and adds `data.pdf_key`, the blob key. `data.ledger_path` stays: a file path in local mode, and in remote mode a description of the database with the password removed (`postgresql://host/db`).
- A new error code `storage_unavailable` (stage `storage`, `retriable: true`) covers an unreachable remote database or bucket. A new error code `storage_schema_newer` (not retriable) means the database was migrated by a newer callback and this machine must upgrade.

**CLI** (new or changed):

| Command | What it does |
|---|---|
| `callback migrate --dry-run` | Detects the current layout and schema version and prints exactly what would change: counts per entity, target, and backup location. Writes nothing. |
| `callback migrate` | Makes a backup, applies pending schema revisions, copies legacy files into the database, verifies, and prints a report. It asks for confirmation unless `--yes` is passed. |
| `callback migrate --to remote` / `--to local` | Copies all data and blobs between the current store and the other one, verifies, then switches `CALLBACK_STORAGE` in `env.json`. The source is never deleted. |
| `callback config storage local` / `callback config storage remote --database-url … --bucket … [--endpoint …]` | Writes the storage settings to `env.json` with file mode 0600. It does not migrate anything; it only prints the next step. |
| `callback config status` | Also prints the storage mode, a redacted database target, the schema version (current versus latest), and whether a migration is pending. |

**Settings** (in `env.json`, read at startup as today): `CALLBACK_STORAGE` (`local` or `remote`, default `local`), `CALLBACK_DATABASE_URL`, `CALLBACK_BLOB_BUCKET`, `CALLBACK_BLOB_PREFIX`, `CALLBACK_S3_ENDPOINT` (for R2 or MinIO), `CALLBACK_S3_ACCESS_KEY_ID`, `CALLBACK_S3_SECRET_ACCESS_KEY`.

### Data model

Entities only. Column types belong to low-level design.

- **job**, **run**, **status_event**: unchanged in meaning. `run` gains a nullable `pdf_key`. No normalized columns are added. Fuzzy dedupe (`norm_text`) moves into Python, because about 500 jobs is cheap to scan. That keeps old versions, which insert rows without any new columns, fully visible to `find_job` (review B1).
- **profile_page**: one row per wiki page. It holds the resume label, page id (for example `experience/story-007.md`), the **raw page text exactly as written today**, and `updated_at`. Frontmatter is still parsed on read by the existing `split_frontmatter`, so the bytes round-trip, the SHA-256 verify is honest, and pages with no frontmatter or a malformed fence (`index.md`, `sections.json`, legacy stories) migrate unchanged (review B3). The pair (label, page id) is unique.
- **profile_doc**: one row per singleton JSON document, keyed by `kind` only: `compiled_profile`, `onboard_text`, `preferences`. These are global today, stored at `data_dir` with no label. `sections.json` is a page under its label, as it is today (review S4).
- **resume**: one row per registered resume label, with the blob key and original filename. The file itself lives in `BlobStore`. `replace_resume` keeps today's rule that registering a resume replaces all labels.
- **storage_meta**: two separate stamps (review S2). One is the **schema revision**, managed by Alembic (the migration tool that goes with SQLAlchemy, like Flyway or Liquibase in Java). The other is **`profile_migrated_at`**, the data copy. A failed copy leaves the schema at 0002 with no data stamp, so the copy can safely run again.

## 3. Detailed design

### Components

```
callback/repositories/
  ports.py            ProfileRepo, LedgerRepo, BlobStore Protocols + domain errors
  storage.py          get_storage() factory (lru_cache, cache_clear in tests) -> Storage bundle
  adapters/
    legacy_files.py   ProfileRepo over today's files (wraps current wiki/stories/... code)
    sql.py            ProfileRepo + LedgerRepo over SQLAlchemy Core (SQLite or Postgres)
    blob_local.py     BlobStore over namespaced local roots (resumes -> inputs_dir, applications -> apps_dir)
    blob_s3.py        BlobStore over boto3 (endpoint_url for R2 / MinIO)
  migrations/         Alembic env + revisions (0001 baseline = today's ledger schema)
  migrate.py          plan / backup / apply / verify / report (no I/O outside ports + backup)
```

**Layering.** Import-linter puts `config` below `repositories`, so the factory, ports and adapters all live in `repositories/`. Callers in `tools/`, `graphs/` and `services/` use only `get_storage()` and `ports`. A new forbidden contract stops anything outside `repositories` from importing `repositories.adapters`.

**Composition root.** Today about 12 call sites construct stores inline (`WikiStore()`, `AccomplishmentsStore()`, `PreferencesStore()`), and module-level functions call `paths` directly. M1 replaces all of them with `get_storage().profile`, `.ledger` and `.blobs`. `get_storage()` is cached the same way as `get_apply_graph()`.

**Adapter selection.** `get_storage()` caches the connections, but it **re-reads the migration stamp on every tool call**. MCP servers run for hours, and a user can run `callback migrate` in a terminal while one is running (review B4). The stamp check is a single local row read in local mode. In remote mode it is cached for 60 s, so `load_jd` and the notice never need a live remote round trip.

1. `CALLBACK_STORAGE=remote`: SQL adapter on `CALLBACK_DATABASE_URL`, plus remote blobs. If the database schema is older than the code, calls carry a `storage_migration_required` notice and reads still work. Remote never falls back to local.
2. Otherwise local: open `ledger.db`. If `profile_migrated_at` is set, use the SQL adapter. If not, use the legacy file adapter for the profile and the SQL adapter for the ledger. Each tool reply then carries a `storage_migration_available` notice.
3. A schema newer than the code returns the `storage_schema_newer` error on every storage call. It never runs a guessed or partial read.
4. **The legacy file adapter refuses writes once it sees the migrated marker** (the `*.migrated-*` rename or the stamp), with the error `storage_migrated_restart`. This stops a stale process from quietly recreating `profile-wiki/` through `write_text_atomic`'s `mkdir`.

**Fresh and baseline databases (review S1).** `ledger.connect()` today runs `CREATE TABLE IF NOT EXISTS` on every open, so every existing `ledger.db` has the tables but no Alembic version.

- `callback migrate` **stamps** 0001 on any such database. It never re-runs 0001's DDL.
- A brand-new install keeps creating the database through the same `_SCHEMA`, at baseline shape. Nothing reaches head until the user migrates.
- The user's own machine has profile files but no `ledger.db`. It gets a baseline `ledger.db` on first use, as today, plus the notice.

**Errors (review S3).** Adapters translate driver errors (`sqlite3.Error`, SQLAlchemy and psycopg errors) into domain errors from `ports.py`: `StorageError`, `StorageUnavailable`, `StorageSchemaNewer`. The call sites that catch `sqlite3.Error` today switch to `StorageError`, so a failure in `finalize` still routes back to the tailor interrupt:

- `finalize.py:61`
- `find_job.py:35`
- `record_status.py:82`
- `export_ledger.py:75`
- `cli.py:842`
- `tools/errors.py:24`

**Notices plumbing (review S7).** `ok()` lives in `models`, the lowest layer, and cannot call storage. One decorator in `tools/` (`with_storage_notices`) wraps all 14 tools, asks `get_storage().notices()` (cached as above), and attaches them to the envelope.

**Path decoupling.** The extractor, renderer and pdfplumber need real local files. `BlobStore` therefore has:

- `local_path(key) -> ContextManager[Path]`. The local adapter yields the real file. The S3 adapter downloads into a private temp file and deletes it on exit.
- `write_target(key) -> Path`. This is where the renderer should write. The local adapter returns the final path under `apps_dir`, so the PDF is **written once and never copied**, matching "redirect, don't copy". The S3 adapter returns a local cache path.
- `commit(key, path)`. The local adapter does nothing when the path is already the target. The S3 adapter uploads.
- `put_file`, `exists`, `list(prefix)`, `delete`.

The sandbox `output_dir` still redirects the local write. In remote mode the same file is then uploaded. That upload is storage, not a second local copy.

### Data flow: tailor run (`submit_tailor`), remote mode

1. The `render` node asks `blobs.write_target("applications/<date>/<slug>/<name>.pdf")`, or uses `output_dir` when the host passed one.
2. Playwright writes the PDF there. Page count and size checks run on the local file, as today.
3. `blobs.commit(key, path)` uploads it. If that fails, the node returns an error and the graph routes back to the `tailor` interrupt as today. `submit_tailor` returns `pipeline_error` with `retriable: true`. The local file is kept and the run is not recorded.
4. `parse_final` reads the same local file.
5. `finalize` calls `ledger.record_run(...)` with `pdf_key` and `pdf_path` in one transaction.
6. The reply carries `pdf_path` (local), `pdf_key`, and a redacted `ledger_path`.

### Data flow: profile write (`create_story`)

1. The `create_story` node calls `profile.save_story(label, story)`.
2. The SQL adapter inserts `profile_page` with the next free `story-NNN`. On a unique-constraint clash, because another machine took the same number, it retries with the next number up to 3 times, then raises a clear error. Today's `next_story_id` directory scan cannot see another machine's pages, which is why this check moves into the database.
3. `compile_profile` reads the pages and upserts the `compiled_profile` doc.

### Migration (explicit only)

**Today's silent migrations, stated plainly:**

- `story_migration.migrate_legacy_stories` runs automatically inside `parse_initial`, `onboard`, `compile_profile` and `create_story`, and only logs. It moves legacy `created_stories` out of `accomplishments.json` and onto pages.
- `session_store._migrate_legacy` moves session databases from old folders and only logs.

This change folds the story migration into `callback migrate`. Tools no longer call the lazy story migration (D3: no silent migrations). Until the user migrates, stories still held in `accomplishments.json` stay there, and each reply carries a `legacy_stories_pending` notice with their count; only `callback migrate` moves them. The session-database migration is not about user data (it moves temporary pause points) and stays as it is.

**`callback migrate` steps** (see `design.html`, figure 2):

1. **Detect.** Find the layout (legacy files, `ledger.db` with or without the profile tables, remote), the schema revision, and the counts.
2. **Plan.** Print the counts per entity and the target. With `--dry-run` (or `migrate_storage` with `dry_run=true`), stop here and issue the confirm token.
3. **Confirm.** The CLI shows a y/N prompt unless `--yes` is passed. The tool checks the confirm token, then asks the user through elicitation when the host supports it.
4. **Backup.** Write `data_dir/backups/pre-migrate-<UTC timestamp>.tar.gz` containing `ledger.db` and every legacy file. Abort if the backup fails.
5. **Apply schema.** Stamp 0001 if needed, then run the Alembic revisions up to head. Every revision is additive: new tables, new nullable columns, no renames, no drops. Schema changes are **not** assumed to be transactional. The Python SQLite driver plus Alembic treat SQLite DDL as non-transactional, so a half-applied revision is possible. That is why the schema stamp and the data stamp are kept separate (review S2).
6. **Copy and verify.** In one data transaction:
   - Copy the raw legacy files into `profile_page` and `profile_doc`, and register resumes.
   - For every page and doc, compare the count and the SHA-256 of the raw bytes between the source and the database.
   - On any mismatch, roll back the data, leave the files untouched, print the diff, and exit 1.
   - The copy is an upsert keyed by (label, page id), so running it again is safe.
   - Set `profile_migrated_at` only after the verify passes.
7. **Retire legacy files.** *(Pending decision D2.)* Recommended: rename `profile-wiki/`, `compiled_profile.json`, `accomplishments.json` and `preferences.json` to `*.migrated-<timestamp>`. An older callback on another machine then sees "no profile" and asks to onboard, instead of quietly working from stale files.
8. **Report.** Print the counts moved, the backup path, the new schema revision, and how to undo it (restore the tarball and remove the `migrated` stamp).

**`--to remote` and `--to local`** reuse steps 1 to 6 and step 8, with the source being the current store and the target being the other one. Blobs are copied by key and verified by size plus checksum. The source is never deleted. The last step switches `CALLBACK_STORAGE` in `env.json`. If the target is unreachable, it fails before writing anything. The copy runs without the 15 s statement timeout.

**`--merge-into remote` (machine 2 and later, review B5).** Without this, machine B's local ledger and stories would be left behind, which is exactly the fragmentation this change exists to remove.

- **Ledger:** jobs merge by `job_key` using the existing import-style upserts. Runs merge by `session_id`. Status events merge through the existing identity index (job, status, time, source, note).
- **Stories:** each incoming story whose page id already exists with different content is **renumbered** to the next free `story-NNN`. The report lists each `old id → new id`. `compile_profile` then runs once.
- **Index, sections and the compiled profile:** these are derived from the stories, so they are rebuilt rather than merged.
- **Blobs:** copied by key. A key clash with different bytes gets a `-machine-<short host hash>` suffix.
- **Safety:** it has `--dry-run`, makes a backup, and verifies, as above.

**Existing PDFs (review S5, plus the user's request that every device can get older PDFs).** Old runs store an absolute `pdf_path`. `migrate --to remote` and `--merge-into remote` upload **every** existing PDF they can find, so any machine can fetch any past PDF:

- PDFs under `apps_dir` get the key `applications/<path relative to apps_dir>`.
- PDFs elsewhere (a sandbox `output_dir`, an import-relinked folder) get the key `applications/legacy/<session_id>/<file name>`.
- `runs.pdf_key` is set for each upload.
- Runs whose file no longer exists are **listed in the report**, never skipped silently. Their PDFs can be re-rendered from `runs.tailored_resume_text`.

In remote mode the export's "Resume PDF" column shows the key.

**Getting an older PDF on another device:**

- `find_job` adds `pdf_key` for the job's latest run. This is an additive field.
- A new CLI command, `callback pdf pull <job_key|session_id> [--to <dir>]`, downloads the file and prints the local path. In local mode it prints the existing path.
- The host agent can run this command, or tell the user to.

**`uninstall --purge`** gets updated text: it deletes local data, including `backups/`, and **never touches remote data**. It prints that remote data stays and explains how to drop it.

**Already-silent migrations (review S8).** The lazy story migration and `session_store._migrate_legacy` exist today and log only. The second one moves session databases, which can hold resume text. Both are **pre-existing behavior, documented here**. Neither is extended by this change. D3 covers the story migration. The session one stays, because it only relocates temporary pause points between folders on the same machine.

**Older callback versions on the same `ledger.db`:** old versions run `CREATE TABLE IF NOT EXISTS` for `jobs`, `runs` and `status_events`. Because every change is additive, an old version can still read and write the ledger after migration. Old versions ignore the new tables.

### Dependencies

| Dependency | Used for | Failure answer (see Reliability) |
|---|---|---|
| SQLAlchemy Core + Alembic | SQL adapter, schema revisions | Library; no runtime failure mode beyond the database |
| psycopg (v3) | Postgres driver | Connection errors → `storage_unavailable` |
| boto3 | S3 adapter | Errors after retries → `storage_unavailable` |
| Postgres (managed or self-hosted) | Remote database | See Reliability |
| S3-compatible bucket (R2, AWS S3, MinIO) | Remote blobs | See Reliability |
| langgraph-checkpoint-sqlite | Sessions (unchanged, local) | Unchanged |

Startup order: settings → `get_storage()` (lazy, opened on first tool call, so the MCP handshake never waits on the network) → graphs. There are no circular dependencies.

*(Pending decision D1: should psycopg and boto3 be required dependencies, or an optional `callback[remote]` extra? An optional extra needs a deferred import inside the factory, which breaks the "imports at the top" rule. Recommended: make them required.)*

### Migrations (from today to the new design)

- **Coexistence period:** from M2 until the user runs `callback migrate`, both layouts work. Every release in the stack runs correctly for a user who has not migrated.
- **Cutover:** per machine, by the user, with `callback migrate`. In remote mode, only the first machine migrates. The others run `callback config storage remote …` to save the settings, then `callback migrate --merge-into remote`, which switches the mode after the merge is verified.
- **Rollback:** the backup tarball plus `callback migrate --to local`.

### Technical debt taken on

- The legacy file adapter stays until a later release removes it, at least two minor versions after M3. Removing it is a breaking change and needs its own changelog entry.
- Concurrent edits to the same page from two machines are resolved by last-write-wins on `updated_at`. That is acceptable for one person and is documented.
- Session checkpoints stay per machine.

## 4. Alternatives considered

| Option | Cross-machine | Local / self-host | Engineering cost | Verdict |
|---|---|---|---|---|
| **A. Ports + SQL (SQLite/Postgres) + blob store** | Yes | Yes, same code | Medium (~7 PRs) | **Chosen** |
| B. Keep files; sync the folder through R2 with rclone, plus Litestream for SQLite | Partial: last sync wins on files; Litestream allows one writer | Yes | Low | Rejected. Two machines writing at once silently clobber each other, which is exactly the fragmentation we want to remove. |
| C. NoSQL (Mongo or Firestore) | Yes | Mongo only; no zero-setup local mode | Medium-high | Rejected earlier: the ledger is relational and there is no free local option |
| D. Move only the ledger and PDFs; keep the wiki as files | Ledger only | Yes | Low | Rejected. The profile is what tailoring reads, so a stale profile on machine B still hurts tailoring. The user never edits the files by hand. |
| E. Separate SQLite and Postgres adapters (raw SQL each) | Yes | Yes | Higher: two SQL codebases | Rejected. SQLAlchemy Core gives one adapter, and Alembic gives one revision history. |

## 5. Quality attributes

**Security**

- Remote access is authenticated by the database's own users and passwords and by S3 access keys. callback serves no network endpoint. It stays a stdio process.
- Secrets live only in `env.json` (review S6):
  - The writer does an explicit `chmod 0600` after every write. Today 0600 only happens by accident, through `mkstemp`, and existing files can be 0644.
  - Remote mode refuses to start, with a clear warning, if the file can be read by group or others.
  - `CALLBACK_DATABASE_URL` and the S3 keys are added to `SECRET_ENV_MARKERS` (`cli.py:76`), so `config status` and `config env list` mask them.
  - `callback config storage remote` **prompts** for the password and keys instead of taking them as arguments, so they never land in shell history.
  - The S3 client gets credentials passed explicitly and never reads boto3's default chain (`~/.aws`).
  - Secrets never go into traces, under the existing rule, or into logs. The database URL is always logged redacted.
- Postgres connections default to `sslmode=require` unless the host is `localhost`. The S3 adapter uses HTTPS unless the endpoint is explicitly `http://localhost`.
- Threats:
  - A leaked `env.json` gives full read and write access to the profile, ledger and PDFs. Mitigation: file mode 0600, and the docs tell the user to scope the bucket key to one bucket and the database user to one database.
  - A malicious page id (path traversal) disappears with the database. The key check moves into `BlobStore`, which rejects `..` and absolute keys.
- Worst case: someone else reads the user's resume, job history and contact notes. That is personal data, and the next section covers it.

**Privacy**

- Sensitive data: resume text, contact details, job history, recruiter notes, PDFs.
- In transit: TLS to Postgres and to S3.
- At rest: provider encryption (R2, S3 and Neon encrypt by default). Self-hosted MinIO and Postgres are the user's responsibility, and the docs say so.
- Local mode is unchanged.
- The tracing redaction rules are unchanged. Storage spans send only labels such as `storage_mode=remote`, never URLs or keys.

**Reliability**

| Dependency | Timeout | Retries | After the last retry |
|---|---|---|---|
| Postgres | connect 5 s, statement 15 s | `pool_pre_ping`; 1 reconnect | `storage_unavailable` error, retriable. No local fallback, because a fallback would split the data. |
| S3 / R2 / MinIO | connect 5 s, read 30 s | boto3 "standard" mode, 3 attempts | `storage_unavailable`. A failed PDF upload goes back to the tailor interrupt; the local file is kept and the run is not recorded. |
| Local SQLite | busy timeout 5 s (as today) | none | The error surfaces as today |
| Legacy files | — | — | As today |

Degraded service in remote mode means that tools needing storage fail loudly, while `load_jd` (fetch only) still works.

**Data integrity**

- Every multi-row write (`record_run`, a migrate copy, a compile) runs in one transaction.
- Migrate takes a backup tarball first and verifies by checksum afterwards.
- Schema revisions are additive and stamped. The code refuses a schema newer than itself.
- Retention: backups in `data_dir/backups/` are kept until the user deletes them, and `callback config status` lists them. Postgres backups are the provider's point-in-time restore or the user's `pg_dump`, which the docs cover. Local mode keeps the existing rclone backup to R2.
- Story id clashes across machines are caught by the unique constraint plus retry.

**Scalability:** not a concern at this load (see Capacity). The next bottleneck would be page-level write conflicts, not throughput.

**Latency:** local mode stays the same as today. Remote mode adds roughly 50 to 150 ms per round trip to a managed Postgres, a handful per tool call, and about 1 s for a PDF upload. That is acceptable next to Playwright rendering, which takes seconds.

**Testability**

- One **contract test suite** per port, written once and run against every adapter through a parametrized fixture: legacy files, SQL on SQLite, SQL on Postgres, local blobs, and S3 on MinIO.
- Remote-adapter tests use the existing `integration` marker. CI starts Postgres (and MinIO, if D4 keeps S3) as service containers and **requires** that job on every PR. Locally, `uv run pytest` behaves as today, and `make test-remote` runs them against `docker compose -f docker/storage.yml up` (review S9).
- **Ledger portability checklist (review B2).** M5 must give a portable form, plus a test, for every SQLite-only construct in `ledger.py`:
  - `norm_text()` on company, title, status and note → Python (`:597, :627-631, :649-651`)
  - `rowid` tie-breaks on `runs` → tie-break on `session_id`, which needs no schema change, so M5 can run in parallel with M2 (`:606, :660-662`)
  - `UPDATE OR IGNORE` → `ON CONFLICT DO NOTHING` (`:541`)
  - `IS NOT ?` → `IS DISTINCT FROM` (`:694`)
  - `BEGIN IMMEDIATE` → a dialect-aware transaction (`:264`)
  - `instr` and `ifnull` → `strpos` / `coalesce` through SQLAlchemy functions (`:627`)
  - The expression unique index `ifnull(note,'')` → `coalesce(note,'')` on both dialects (`:62-65`), so the bare `ON CONFLICT DO NOTHING` (`:434`) keeps working
  - `ORDER BY … DESC` with NULLs → explicit `NULLS LAST` (`:623`)
  - `julianday` and `json_extract`
  - `services/ledger_import.py`, which uses a raw connection in 8 places, moves behind `LedgerRepo` too.
- Existing tests keep using `tmp_path` and the local adapters.
- Migration tests run against fixture copies of every historical layout: pre-story-migration `accomplishments.json`, the current files, and an empty install.

## 6. Operations

**Deployment**

- Local: unchanged, one stdio process per machine.
- Remote: the user provides Postgres and a bucket.
- Documented paths:
  - **Managed:** Neon or Supabase Postgres plus Cloudflare R2. TLS is terminated by the provider.
  - **Self-hosted:** a `docker/storage.yml` compose file with Postgres 17 and MinIO. The user puts it on their own server or NAS. TLS comes from their reverse proxy, or from Tailscale for private networks. The docs give one example and do not cover every proxy.

**SLAs:** N/A. callback is a single-user tool with no service operator. Availability is whatever the user's provider offers.

**Monitoring & alerting:** N/A as paging, because there is no on-call for a personal tool. Instead:

- `callback config status` reports storage health: a test connection plus a schema check.
- Startup logs one `storage_ready` line with the mode, the redacted target and the schema revision.

**Logging**

- New structured events, all through the existing `log()`:
  - `storage_ready`
  - `storage_unavailable` (WARNING, with dependency, operation, and attempts)
  - `migrate_plan`, `migrate_backup`, `migrate_apply`, `migrate_verify_failed` (ERROR), `migrate_done`
  - `blob_upload_failed` (WARNING)
- Logs go to the existing `server.log` and are kept as today. The CLI also prints migrate events to stdout so the user sees them.

**Rollback**

- A bad release is rolled back by installing the previous version. That works on unmigrated data. On migrated data, older versions still read and write the ledger (additive schema) but find no profile files if D2 = rename. The fix is to restore the backup tarball, or to fix forward.
- Schema revisions are additive and never downgraded automatically. Removing the legacy file adapter (a future release) is the only change that cannot be rolled back, which is why it is deferred and announced.

## 7. Document history

| Date | Change |
|---|---|
| 2026-11-30 | First draft (Claude Opus) |
| 2026-11-30 | Added the `migrate_storage` MCP tool: a dry run issues a plan-bound confirm token, the run requires it, consent goes through elicitation where available, and credentials never pass through the agent. The CLI stays as the fallback. |
| 2026-11-30 | Folded in the Fable adversarial review: B1–B5 and S1–S9 accepted. Raw page text, no normalized columns, per-call stamp check, the legacy write guard, `--merge-into`, separate schema and data stamps, domain errors, a notices decorator, secrets hardening, a portable-SQL checklist, and PDF key derivation. S10 (scope) raised as D4. |

## Pending decisions (user)

All decided by the user on 2026-11-30:

- **D1 — decided:** SQLAlchemy, Alembic, psycopg and boto3 are required runtime dependencies. No optional extra, so every import stays at the top of its file.
- **D2 — decided:** after a verified migrate, the legacy files are renamed to `*.migrated-<timestamp>`. The legacy write guard (adapter rule 4) applies as well.
- **D3 — decided:** the lazy story migration moves into `callback migrate`. Tools stop calling it.
- ~~D4 (review S10, scope): store remote files in Postgres `bytea` instead of S3.~~ **Decided 2026-11-30: keep object storage (S3/R2/MinIO).** The user wants every device to be able to pull older PDFs. Existing PDFs get uploaded at migrate time, and `callback pdf pull` fetches them.

## Appendix A: storage inventory today

| Data | Where | Kind |
|---|---|---|
| Original resumes | `~/.local/share/callback/inputs/<label>.<ext>` | file |
| Wiki: index, sections, experience pages, stories | `~/.local/share/callback/profile-wiki/<label>/…` | markdown / JSON files |
| Compiled profile, onboard text, preferences | `~/.local/share/callback/{compiled_profile,accomplishments,preferences}.json` | JSON files |
| Tailored PDFs | `~/.local/share/callback/applications/<date>/<slug>/` (or `CALLBACK_APPS_DIR`) | files |
| Ledger: jobs, runs, status events | `~/.local/share/callback/ledger.db` | SQLite |
| Sessions (paused graphs) | `$TMPDIR/callback-<uid>/{apply,profile}-sessions.db` | SQLite, temporary |
| Settings | `~/.config/callback/env.json` | JSON file (stays local) |
| Log | `~/.local/state/callback/server.log` | file (stays local) |

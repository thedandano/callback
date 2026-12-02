---
name: auto-job-apply
version: 1.5
description: Run the user's configured job-lead sources (e.g. Gmail, Google Jobs, FAANG careers) for the auto-job-apply automation. Use when checking configured sources for software or AI engineering job postings, recruiter threads, or application status emails; curating and deduping leads; scoring roles with the callback MCP/profile; staging review-ready or referral-first applications; updating automation memory; or recording application/rejection/status outcomes without duplicate submissions.
---

# Auto Job Apply

## North Star

Get the user a job by maximizing qualified interview chances: find and score roles that match the candidate's profile criteria (location, work types, and core domains from `get_search_preferences`), avoid duplicate or spammy applications, and never submit an application until the user has reviewed and explicitly approved it in the current turn.

## Candidate Preferences

All curation and gating criteria live in the candidate's callback profile, not in this skill. At run start the parent calls `get_search_preferences` and applies the stored `SearchPreferences`. If none are stored (`next_action=set_search_preferences`), stop and tell the user to run onboard-profile — never fall back to hard-coded criteria.

How to apply each field (the values come from the profile; the interpretation rules below stay fixed):

- **Location gate (hard):** keep only roles matching `home_location` + `work_types` — onsite/hybrid local to the home location, or remote roles explicitly workable from it. Skip roles tied to another metro/state/country or ambiguous about remote-from-home eligibility. Do not reject a strong local in-person/hybrid role.
- **Domain gate:** keep roles primarily inside `core_domains`; skip roles primarily inside `skip_domains` before scoring, even at AI-forward employers. Use `target_titles`/`seniority_bands` to prioritize the queue and `seniority_blockers` to skip. Do not use title/keyword bias to violate the domain gate — still score every plausible in-domain role unless there is a hard blocker.
- **Experience gate (hard blocker):** if a posting states a numeric years-of-experience floor as a *required* (not preferred) qualification and that floor is ≥ `yoe_actual × yoe_gap_multiplier`, skip before scoring with reason "Experience gap: JD requires Nyrs vs ~`yoe_actual`yrs actual" and status `Skipped - hard blocker`. These are typically binary screener knockouts. Do not apply this to soft framing ("5+ years preferred") or ranges that comfortably include the candidate's tenure.
- **Missing-required-skill gate:** if a posting hard-requires ("must have X", "X required") a specific tool/language/domain the candidate has no experience in (judge against the compiled profile), and the role centers on it, skip before scoring — no truthful tailoring can add experience that doesn't exist.
- **Sponsorship gate:** if `needs_sponsorship` is true, skip roles that explicitly deny visa sponsorship. Never ask the user about work authorization — it is stored in `work_authorization`.
- **Compensation (priority, not a gate by default):** prefer roles at/above `comp_annual_target` (in `comp_currency`). Skip below-target roles only when `comp_hard_gate` is true; otherwise still resolve and score them, omit unknown `salary_range`, and add a compensation-risk / verify-before-applying note. Render `Not listed` only in summaries. Equity-only or unclear hourly comp continues through curation.
- **Referral companies:** for a `referral_companies` employer, score and tailor plausible in-domain roles even when the score would be below the normal 70 gate, and surface them as referral leads (see Workflow) so the user can ask for a referral. Use each company's `target_companies` `level_mapping` for level sanity-checks.

## Required Files

Read `.callback/config.json` (see `setup-callback`) for `applications_dir` and `archive_dir`. If the file is missing, or if either key is absent, stop and tell the user to run `setup-callback` — never fall back to a hard-coded path. callback's ledger is the only record of jobs and statuses; never write a record CSV or any other tracker file. If `.callback/config.json` still has a `record_csv` or `ledger_db` key and that file exists, stop before any dedupe. Tell the user to run `callback ledger import --archives <applications_dir> --csv <record_csv> --contacts-db <ledger_db>` (`applications_dir` from `.callback/config.json`) once from a normal terminal (leave out the flag for a file they do not have). Remove those keys only when the import prints `skipped 0` (or the user explicitly discards every listed `skipped:` line); keep them if any unexpected skip remains. Until then the ledger does not know the jobs they already applied to, and every one of them would look new.

- Automation memory: `.callback/auto-job-apply/memory.md`. Create this file and its parent directories if they don't exist yet; a missing diary is not an error.
- Per-role run artifacts: `applications_dir/<YYYY-MM-DD>/<company-role-slug>/`
- Exports only under `archive_dir`: `archive_dir/ledger_exports/`, `archive_dir/screenshots/`
- User inputs: `callback-inputs/` (project-relative, one-time source material — see `onboard-profile`)

Read automation memory first. Use the ledger tools (`find_job`, `record_status`, `export_ledger`) for dedupe, recording, and exports — do not hardcode a database path. Keep explanations simple and ADHD-friendly.

## File Output Discipline

These are HARD rules. They override any older path conventions elsewhere in this skill or in automation memory.

- Never write scattered files to the project root. Never create a record CSV or tracker; callback's ledger is the only record. Exports from `export_ledger` go ONLY under `archive_dir`.
- Do not create timestamped or run-suffixed copies of exports (no `..._2026-06-16.csv`); write one export per request into `archive_dir/ledger_exports/`.
- Per-role run artifacts (resumes, cover letters, JSON, scoring output) go ONLY under `applications_dir/<YYYY-MM-DD>/<company-role-slug>/`. The slug is lowercase, hyphenated, `<company>-<role-keywords>`, e.g. `applications_dir/2026-06-16/netflix-llm-eval/`. One folder per role per day. Reuse the day's existing folder for that role; do not create near-duplicate run folders like `...-run`, `...-rerun`, `...-subtask`, or `...-04pt` for the same role.
- Backups and exports: write them under `archive_dir` (`archive_dir/ledger_exports/`, `archive_dir/screenshots/`) — NEVER to the project root. Prefer NOT creating per-run exports at all; the ledger plus the archive are sufficient.
- Screenshots, if any are saved, go under `archive_dir/screenshots/`, not root.

## Run Title

For scheduled automation runs, compute the local date and 24-hour run-start hour using the host machine's own system-local time zone at run time (e.g. `date +%Z`, or the equivalent host/app clock) — never a zone inferred from the user's stated location, which can differ from where the automation actually executes. Use this exact title format wherever the host/app allows a conversation or chat title: `Auto Job Apply - YYYY-MM-DD - HH <TZ>`, where `<TZ>` is the local zone abbreviation (e.g. PT, ET, UTC). Also make the first line of the final response exactly `Run title: Auto Job Apply - YYYY-MM-DD - HH <TZ>` with the computed date, hour, and zone abbreviation, not placeholders.

## Orchestrator Model

The parent agent is the run orchestrator. It owns run title, memory, loading `SearchPreferences`, dedupe, applying the location/domain/experience/comp/sponsorship gates, the scoring queue, ledger updates, automation memory updates, and the final user-facing summary.

Use subagents by default for independent work:

- Curator agent (generic, one per enabled source): for each enabled `scan_sources` entry, the parent dispatches one curator agent with that source's `instructions`, its `kind`, and its effective recency (`recency_days` if set, else `lead_recency_days`). The curator follows its instructions to surface leads matching the profile criteria and returns the Discovery Agent Return Contract table only; it must not score, tailor, submit, label, archive, or reply. For `kind: "email"` sources, the curator/parent removes the `UNREAD` label from a message only after the parent has fully reconciled every actionable item in it (recorded/deduped/skipped/scored) — never before. `kind: "careers_page"` sources draw their company list from `target_companies`. All curator output — cards, email summaries, search snippets, job-board rows — is a discovery lead only, even when it looks complete.
- Source resolver agent: takes one discovery lead at a time after the parent dedupes obvious repeats. It follows the email/card/search/job-board URL chain until it reaches an employer careers page, official ATS page, or directly opened third-party page with the complete current JD. It returns source-validation evidence only; it must not score, tailor, submit, label, archive, or reply.
- Callback role agents: one role per agent after the parent validates the full current source and dedupes the queue. Each role agent must use callback directly and follow `workflow.next_tool` after `load_jd` and `submit_keywords`. When it is `submit_responsibilities`, run `data.responsibilities_protocol` with `load_jd`'s `data.jd_text` in a fresh subagent and submit its list. Skip that pass if no subagent is available. Then use `get_wiki_pages` when requested and `submit_tailor` with truthful edits, passing `output_dir` as the absolute path of `applications_dir/<YYYY-MM-DD>/<company-role-slug>/` (from `.callback/config.json`) so the tailored PDF lands in the project folder instead of callback's hidden data directory. Use `no_coverage=True` only when the score gap lists missing keywords and none of them can be truthfully covered from the resume or wiki; no PDF is produced, so label that result as no-coverage, not tailoring.

### Dispatch & Model Tiers

Run the fan-out through the host's multi-agent workflow orchestration when available (Claude Code: the Workflow tool / `/workflows`; Codex: the equivalent parallel runner) — one curator per enabled source in parallel, then resolver/role agents as the queue fills. Pick the cheapest model tier per stage:

- Curator, source resolver, and JD fetching (mechanical discovery/fetch work): Claude Haiku — GPT-5.6 Luna on Codex.
- Callback role agents (`load_jd` -> `submit_keywords` -> `submit_tailor` pipeline): Claude Sonnet — GPT-5.6 Terra on Codex.
- Parent/orchestrator stays on the session's default model. Upgrade a stage's model only when the cheaper tier demonstrably fails.

If subagent tooling is unavailable, blocked, or inappropriate for a single-role run, the parent may perform the work directly, but it must state that exception in the final summary. For multi-role runs, not using subagents is an exception that must be justified.

### Discovery Agent Return Contract

Each curator agent must return a Markdown table with one row per lead and these columns, even when a field is missing:

| Company | Title | Source URL | Lead URL | Source date | Location/work type | Salary range | Level/seniority | Source status | Relevant info | Blockers/notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |

Column rules:

- `Source URL`: employer careers URL, official ATS URL, or directly opened third-party full-JD URL when known. Use `Needs source - manual lookup` if only a snippet/email/card URL is available.
- `Lead URL`: the email alert, board card, digest, recruiter email, or search/discovery URL that led to the posting.
- `Source status`: one of `Full source visible`, `Source candidate - needs validation`, `Snippet only`, `Login/blocked`, `Closed`, `Duplicate candidate`, `Compensation risk`, or `Hard blocker`.
- `Relevant info`: short evidence for why the role might fit: stack, domain, level, location, AI/backend/platform/data overlap, requisition ID, posting date, or recruiter context.
- `Blockers/notes`: location risk, source limitation, seniority risk, duplicate clue, clearance issue, domain mismatch, or why the parent should skip before scoring.

The parent must reconcile these tables into one scored queue. Discovery output is never enough to score by itself unless `Source status` is `Full source visible` and the parent verifies the full current source.

### Source Resolver Contract

Run a source-resolution pass before recording `Needs source - manual lookup` for any plausible lead from an email alert, LinkedIn, Indeed, ZipRecruiter, Glassdoor, Wellfound, Built In, Dice, The Muse, recruiter email, or another summary/card source.

For each lead, the source resolver must try these steps in order and report which ones succeeded or failed:

1. Open the lead URL or candidate URL from the email/card/search result.
2. Follow any visible `Apply`, `Apply on company site`, `Apply on employer site`, `View job`, or external ATS link.
3. If the page is LinkedIn, Google Jobs, Indeed, ZipRecruiter, Glassdoor, or another aggregator, prefer the employer/ATS outbound link when visible. If the aggregator itself exposes the complete current JD and no employer source is reachable, it may be used as a direct third-party full-JD source.
4. Search the employer career site and web for exact `Company + Title`, `Company + job ID`, and `Company + Title + careers` when the card does not expose a source URL.
5. Check likely official ATS hosts when appropriate: Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Jobvite, iCIMS, Freshteam, Oracle, ADP, BambooHR, Rippling, and company careers pages.
6. Confirm the final source exposes the complete current JD, not only a teaser, search result, preview card, or login-only shell.

Resolver output must include `Source URL`, `Source status`, and `Resolution evidence`. Use `Full source visible` when a complete source is found. Use `Closed`, `Login/blocked`, `Hard blocker`, or `Duplicate candidate` when those are proven. Use `Compensation risk` when the role is otherwise plausible but compensation is below `comp_annual_target` or unclear. Use `Needs source - manual lookup` only after the resolver tried the URL chain plus official-source search and records the failed steps in notes.

## Source Coverage

Sources are data, not hard-coded. Each entry in `scan_sources` is an instruction spec `{name, kind, instructions, enabled, recency_days}`; the parent runs one curator per enabled entry (see Orchestrator Model). **Adding a new job board is a `scan_sources` edit in onboard-profile — never a change to this skill.**

- All discovery output (cards, email summaries, search snippets, job-board rows) is a lead only, never a scoring source — see Source-Only Scoring Rule. Resolve the full current source before scoring.
- `kind: "email"` sources must use an unread constraint (e.g. `is:unread`) and honor the unread→read reconciliation rule; do not scan already-read mail for new discovery unless the user explicitly asks for a backfill/audit.
- `kind: "careers_page"` sources search the official employer source for each `target_companies` entry; prefer the official source over mirrors and capture canonical URL, requisition/job ID, work type, location, salary range, posting date, and visible level.
- Effective recency for a source is its `recency_days` if set, else `lead_recency_days`. Recency is soft: apply the window only when a posting date is visible; if no posting date is visible, keep the lead, mark its posted date as `unknown`, and dedupe with `find_job` instead of dropping it. Curators must make that soft constraint explicit in their queries/filters.
- **Level sanity-check:** use Levels.fyi and each company's `target_companies` `level_mapping` when level mapping matters; treat bands above the candidate's mapped range as seniority blockers unless the user explicitly asks for a stretch. Do not let missing Levels.fyi data block a clearly good role.
- **Referral leads:** for a `referral_companies` employer, score and tailor plausible in-domain roles regardless of the normal 70-point gate after full-source validation, and surface them as referral leads so the user can ask for a referral before applying.

## Source-Only Scoring Rule

- Score only from the full current job source: the employer careers page, the official ATS page, or a directly opened third-party job page that exposes the complete job description.
- Do not run callback on email snippets, forwarded summaries, job-alert cards, search-result snippets, or partial teaser text. Those are leads, not job descriptions.
- If the source URL opens and exposes the full JD, use `jd_url` when callback can fetch it. If the URL fetch fails but the browser/source page clearly exposes the complete JD, use the full source-page text as `jd_raw_text` and record the source URL in the artifact/notes.
- If no full source URL or full source-page text is available, do not score. Record the row as `Needs source - manual lookup`, include the lead source and any candidate URL, and note that the user needs to find/open the full JD manually.
- A score based on a snippet is not review-ready. If an older snippet-based score exists, label it as historical only and rerun against the full source before staging or applying.

## Workflow

1. Parent reads automation memory, calls `get_search_preferences` and loads the stored criteria (if none are stored, halt and tell the user to run onboard-profile — no hard-coded fallback), computes run title, and confirms the run scope/time window.
2. Parent dispatches one curator agent per enabled `scan_sources` entry in parallel when tooling allows, passing each source's `instructions`, `kind`, and effective recency. `kind: "email"` curators use an unread constraint (default `is:unread newer_than:{recency}d`); `kind: "careers_page"` curators search official sources for the `target_companies`. Every source's soft recency constraint must be explicit (dated leads within the window; undated leads kept as `unknown` and deduped).
3. Curator agents expand only promising or status-changing sources and return the Discovery Agent Return Contract table. No curator may score, archive, delete, send, or reply unless the user explicitly asks. Cards and snippets are never scoring sources. For `kind: "email"` sources, once the parent has reconciled the message outcome into the ledger/memory as applicable, mark the processed message read by removing `UNREAD`; do not mark unread items read while they are still unresolved.
4. Parent merges the discovery tables into a shallow lead list with company, title, source URL, lead URL, source date, salary range, salary source, source type, quick fit reason, and source status. Keep missing salary as null; render `Not listed` only in the summary. Do not invent salary.
5. Parent deduplicates every lead with `find_job(url=<URL>, company=<company>, title=<title>)`. It matches the URL first, then falls back to an exact company plus title (see `matched_by`). For a `company_title`, `key_title_mismatch`, or `company_title_ambiguous` hit, confirm identity before any prior-application gate: compare the returned stored `url` / requisition IDs (and `candidate_job_keys` or `company_jobs` when present). Reuse a confirmed row's `job_key` only when they confirm the same posting. If they prove a different posting: after a `company_title` match, record the new URL with no `job_key`; after a `key_title_mismatch` (the new URL normalizes to the old job's key), call `record_status` with no `url` (company + title only, so it gets its own job) and put the URL in `note`. Only after a confirmed same-posting match (or a strong URL/`key` hit) treat `ever_applied` true as a prior application. When the discovery source is a status-changing email (rejection, confirmation, interview, offer, or recruiter update) for a confirmed posting, call `record_status` with that lifecycle status before any duplicate skip — do not treat the email as an already-seen alert. For a confirmed URL/key hit from a repeated job alert (not a status email), treat the lead as already seen, except when its latest status starts with `Needs source` (re-resolve the source, and if it now exposes a full JD, stage and score it as a new lead under the same URL) or `Needs callback score` (score and tailor it now). A duplicate alert for a confirmed job with `ever_applied` true is not recorded again: mention it in the run summary only, so the job's latest status stays its lifecycle status. If not found, the match is weak/ambiguous, or it is a key match with no status, compare the lead against `company_jobs` (that company's other jobs): confirm a similar title or requisition ID is the same posting before using that job's key. Each entry has `ever_applied`; true on an entry you confirm is the same posting counts as a prior application.
6. Parent curates before scoring, applying the gates from `SearchPreferences` in order: **location** (`home_location` + `work_types`), then **domain** (keep `core_domains`, skip `skip_domains` before scoring), then the **experience** gate (skip if a required years floor ≥ `yoe_actual × yoe_gap_multiplier`) and the **missing-required-skill** gate (skip if the role centers on a hard-required tool/domain absent from the compiled profile), then the **sponsorship** gate (if `needs_sponsorship`, skip roles that explicitly deny sponsorship). Treat **compensation** as a priority signal unless `comp_hard_gate` is true: prefer roles at/above `comp_annual_target` but still resolve and score below-target roles, omitting unknown `salary_range` and adding a compensation-risk note when below target. Render `Not listed` only in summaries. Rank the surviving queue by `target_titles`/`core_domains` fit. Also skip hard blockers such as active clearance requirements, closed postings, `seniority_blockers` matches, already-rejected same role/company, or location-gate failures. See Candidate Preferences for how each gate is interpreted.
7. Parent resolves and validates the full current source before scoring or recording a source-limited row. For every plausible non-duplicate discovery lead, either run a source resolver agent or perform the Source Resolver Contract directly. Open the source URL and confirm it exposes the complete JD, not just a card/snippet. If a complete source is found and the role passes the location/domain/seniority gates, score it with callback even when compensation is below `comp_annual_target`. If the role is closed, blocked, duplicate, off-domain, or outside location, record that specific blocker instead of `Needs source`. If compensation is low or unclear, record `Compensation risk` in notes/status but do not skip solely for that reason unless `comp_hard_gate` is true. If the source is unavailable, blocked, login-only, or only an email/search/card snippet remains after the resolver steps, record `Needs source - manual lookup`, include the lead URL/candidate URL, and include the attempted resolver steps in notes.
8. For new plausible in-domain roles at a `referral_companies` employer, parent surfaces them immediately in the final summary as referral leads so the user can ask for a referral before applying. Use status `Referral lead - ask friend` when the role should pause for referral outreach before direct application, but still require a full validated source before scoring. For all other employers, use normal review-gate rules unless the user explicitly names a referral path.
9. Parent dispatches one callback role agent per validated queued role when more than one role is queued. Each role agent gets exactly one role, the validated source URL or captured source text, salary/location/level metadata, and a disjoint artifact target folder.
10. Each callback role agent scores every plausible location-passing, in-domain software/AI role with callback against the actual compiled profile/resume unless there is a hard blocker such as active clearance, internship/new-grad mismatch, closed posting, duplicate, location-gate failure, off-domain mismatch, `seniority_blockers` match, or missing full source. Score and tailor plausible `referral_companies` leads regardless of the normal 70-point gate after full-source validation. Low, ambiguous, or missing compensation is acceptable for scoring, but must be called out as a compensation risk / verify-before-applying item. Do not use quick impressions as the final fit filter, but do use compensation as a prioritization signal after source, location, and core-domain gates.
11. Each callback role agent uses callback directly as the scoring and tailoring authority. Do not create ad hoc wrapper scripts or alternate scoring scripts for callback runs unless the user explicitly approves that implementation detail in the current turn. Do not invent experience. If the profile looks stale, verify the compiled profile and mention the issue before trusting scores.
12. Each callback role agent returns a standardized Markdown result row/table with source URL, company, title, salary, location/work type, requisition ID and level mapping when known, artifact paths, status recommendation, strongest overlaps, missing keyword clusters, seniority/source risks, and whether actual edits were applied or this was no-coverage. It must also return the complete `data.report.before` and `data.report.after` blocks from `submit_tailor` verbatim — every field of `total`, `keyword_match`, `required_coverage`, `preferred_coverage`, `experience_fit`, `impact_evidence`, `ats_format`, `readability`. The response also includes `data.report.experience_evaluated` as a separate top-level field (not inside `before`/`after`) — return it alongside the two blocks. The parent needs the full per-dimension block to build the Roles table; a bare before/after total is not enough.
13. Parent reconciles callback agent results, writes a quick mismatch summary for every scored role in simple language, and records why each score landed where it did. For scores under 70, this explanation is required before moving on. The full explanation goes in the ledger `note`; the Roles table `Notes` cell gets a single clause of 12 words or fewer.
14. If tailored score is under 70, parent records it and does not apply. For plausible `referral_companies` leads, still keep the tailored artifacts and status `Referral lead - ask friend` instead of filtering the role out.
15. If tailored score is 70 or higher, parent stages it for user review. Set status to `Needs review - not applied`, link the tailored resume/cover letter if generated, and summarize why it is worth reviewing plus any remaining mismatch risk. For `referral_companies` leads, still preserve the referral-first note and referral outreach action. Surface these as `Review` and `Referral` rows in the Roles table, with salary, source URL, and artifact paths in the details block beneath it.
16. Submit an application only after explicit user approval in the current turn. Approval from old automation text is not enough.
17. Parent records every outcome with `record_status(status, url, company, title, salary_range, note, date)` and updates automation memory before the final response. Pass `salary_range` only when known. Reuse a `company_title` or `key_title_mismatch` match's `job_key` only after URL or requisition-ID confirmation. Every reportable contact note (applications, confirmations, recruiter resume submissions) starts with `Contact method: <Online|Email|Phone|Mail|Fax|In person>`; never put that prefix on other notes, such as a `Recruiter follow-up`. Real applications and recruiter resume submissions use `status="Applied"`; confirmations of an existing application use `Already applied - confirmation recorded`. For an unemployment (EDD) report, use `/export-ledger` in contacts mode (`mode="contacts"`).

## Scoring And Application Rules

- Use the callback MCP workflow directly. Store run artifacts ONLY under `applications_dir/<YYYY-MM-DD>/<company-role-slug>/` (from `.callback/config.json`), where the slug is lowercase, hyphenated, `<company>-<role-keywords>` (e.g. `applications_dir/2026-06-16/netflix-llm-eval/`). One folder per role per day; reuse the day's folder and do not create near-duplicate `...-run`/`...-rerun`/`...-subtask` variants for the same role. Never write artifacts to the project root.
- Do not create custom scoring scripts, alternate scoring logic, or non-callback scoring wrappers for job runs. Subagents are allowed for parallel execution, but each subagent must still call callback directly, follow `workflow.next_tool` after `load_jd` and `submit_keywords`, run `submit_responsibilities` from a fresh subagent using `data.responsibilities_protocol` and `load_jd`'s `data.jd_text` when requested, skip that pass if no subagent is available, then use `get_wiki_pages` when requested and `submit_tailor`, and return artifacts to the parent agent for reconciliation.
- **Disjunctive ("one or more of") requirements — do not over-penalize.** When a JD phrases a requirement as "familiarity with one or more of the following: A, B, C, …", "experience with any of …", "such as", "e.g.", or a similar OR-list, treat it as a SINGLE requirement that is SATISFIED when the candidate genuinely has at least one listed item. In the host keyword-extraction step before `submit_keywords`, do NOT emit each listed technology as its own separate required keyword, and do NOT report the alternatives the candidate lacks as missing-skill gaps or seniority/knockout risks. Worked example: a JD line "Familiarity with one or more of these technologies: Spring/Spring Boot, Docker, Kubernetes, SQL & NoSQL (Cassandra, PostgreSQL, DynamoDB, MySQL), messaging (Kafka/RabbitMQ), Solr/Elasticsearch, Redis, etc." is FULLY MET by a candidate who has Docker + SQL + DynamoDB + MySQL — Spring, Cassandra, Kafka, Elasticsearch, and Redis are NOT gaps and must not be listed as missing clusters. Reserve true missing-skill gaps only for requirements phrased as hard, individually-required items ("must have X", "X required", "strong Y experience required"). Read the requirement's connective (one-or-more / any-of / such-as / and vs. or) before deciding whether an un-held tool is actually a gap.
- If callback rendering needs unsandboxed Playwright/Chromium, request permission rather than falling back to guessed scores.
- Never use callback on email-only or snippet-only JD text. The scoring input must come from a full current source URL or complete source-page text captured from that URL.
- Use current web/source checks for postings that may have changed, especially open/closed status, salary/compensation, and level information.
- Capture salary range for each curated/scored/skipped lead from the posting, recruiter email, or current source. If multiple sources disagree, use the current employer/recruiter source for decisions and mention the conflict in `note`; the ledger keeps the first stored range and never overwrites it. If no salary is listed, pass no `salary_range` and allow the role to continue if it passes the other gates; render `Not listed` only in summaries and note that compensation must be verified before applying. Annualize hourly/contract rates only when the source gives enough information to compute a clear yearly estimate. If the range or annualized estimate is below `comp_annual_target`, mark it as a compensation risk and lower priority; skip solely for compensation only when `comp_hard_gate` is true.
- Use levels.fyi as a sanity check when level mapping matters, but do not let missing levels.fyi data block a clearly good role.
- Treat recruiter threads as follow-up opportunities, not direct applications, unless the user asks to reply.

## Recording

Use the status vocabulary and note rules in [record-schema.md](references/record-schema.md). Write each record with `record_status`. For an email-sourced contact or status event (application, confirmation, rejection, recruiter message), pass the source email's own date as `date` (`YYYY-MM-DD` from its Date header) so exports use the contact's date; scoring, staging, skip and curation outcomes omit `date` (processing date). Put the full timestamp in `note`, recorded as-is with its offset — never converted to a different zone, since there's no reliable source for "the user's" zone here. Omit `salary_range` when it is unavailable; render `Not listed` only in summaries.

Always include enough notes to explain future dedupe decisions, salary source, mismatch summary, and next action. The ledger is the anti-spam record.

Record every outcome in callback's ledger with `record_status`; there is no separate contact log.

- Real applications, application confirmations, and recruiter resume submissions are the reportable contacts. Start each of their notes with `Contact method: <Online|Email|Phone|Mail|Fax|In person>`. Record confirmations with `status="Already applied - confirmation recorded"`; use `Applied` for actual submissions and recruiter resume submissions. Do not mark scored/skipped/needs-review leads as applied.
- Put callback details (before/after scores, resume path, cover letter path) in `note`.
- For an unemployment (EDD) report, run `/export-ledger` in contacts mode (`mode="contacts"`) with a `since` date and no status filter: one row per reportable contact event with its own date (skipped, staged and rejection events are left out), so each `Applied` and `Already applied - confirmation recorded` keeps its application date even after a later rejection. It writes `archive_dir/ledger_exports/ledger-export.csv`, never the project root.

## Final Summary

Use Markdown as the standardized output format. One table carries every role. Use short prose only where a table cannot say it. If the local dashboard has been generated, include its path as a secondary artifact, but the Markdown summary remains the required automation output.

Emit exactly these blocks, in this order:

1. `Run title: ...`
2. `## Stats`
3. `## Discovery Sources`
4. `## Roles` — every lead reconciled this run, one row each, sorted by final score highest-first. That includes leads dropped before the queue existed: deduped at Workflow step 5 (`Duplicate`) or cut by the curation gates and hard blockers at step 6 (`Blocked`). A lead that was looked at and rejected still gets a row; only leads never surfaced by a curator are absent. Rows with no final score this run — whatever their `Rec` label — sort last, alphabetically by company, then by title. Break ties on equal final score by higher KW /55, then alphabetically by Company, then Title.
5. `### Details - action needed` — only for rows whose `Rec` is `Review`, `Referral`, `Applied`, `No source`, `Not scored`, or `Recruiter`. Rows whose `Rec` is terminal for the run (`Skip`, `Rejected`, `Blocked`, `Duplicate`, `Rescored`) get no details entry. Skip the heading entirely when no row qualifies.
6. One closing line. If nothing was applied, say that plainly.

Do not emit separate `Scored Roles`, `Review Queue`, `Referral Leads`, or `Skipped` tables. Those are rows in `## Roles`, distinguished by the `Rec` column.

### Stats table column rules

- Referral leads counts every row at a referral_companies employer surfaced for referral outreach this run, whether its `Rec` is `Review` or `Referral`, not only rows labeled `Referral`.

### Roles table column rules

Every number comes from `submit_tailor`'s `data.report`. Do not compute or estimate any of them. Round every whole-number field with standard round-half-up (0.5 rounds up); never truncate and never rely on language-default rounding (e.g. Python's round-half-to-even).

- If `submit_tailor` returns `"status": "error"` (e.g. `pipeline_error`), the score and artifacts for that row **do not exist** — write `—` in every score cell and record the error in `Notes`. Never synthesize a substitute: no hand-scoring, no "text-based" fallbacks, no estimating. On `"host_action": "report_and_wait"` with `"retriable": true` you may retry the same call with the same `session_id`; you may not invent the missing output while you wait.

- `KW /55`: `after.keyword_match`, rounded to a whole number.
- `Req%` / `Pref%`: `after.required_coverage` / `after.preferred_coverage`, whole percent. Write `—` when `preferred_coverage` is null (the JD listed no preferred keywords).
- `Rest`: `Exp {n} · Imp {n} · ATS {n} · Rd {n}` from `after.experience_fit`, `after.impact_evidence`, `after.ats_format`, `after.readability`, whole numbers. Write `Exp n/a` when `report.experience_evaluated` (a top-level field, sibling to `before`/`after`, not `after.experience_evaluated`) is false.
- `Score`: `{before} → {after}` from `before.total` and `after.total`, whole numbers. For rows scored this run, equal values (e.g. `62 → 62`) mean no-coverage or no lift — say which in `Notes`. For carried-over totals, do not guess which.
- Rows that never reached callback get `—` in every score cell.
- `Rec`: the short label from the table below.
- `Notes`: ONE clause, 12 words maximum — the mismatch summary, blocker, or risk in plain words. The full rationale goes in the ledger `note`, not here.
- When no leads were reconciled this run, keep the `## Roles` header row and write a single line below it: "No leads reconciled this run." Do not render an empty table body.
- A role touched only by a status-update email (e.g. a rejection notice) still gets a Roles row this run, with `Rec` updated to the new status (e.g. `Rejected`). Read `score_before` and `score_after` from that role's `find_job` result (if you confirmed a different `company_jobs` entry as the role, call `find_job` again with that entry's `url` first, so the totals belong to the right job) and carry over only those two totals as `{before} → {after}` in `Score`; if either stored total is blank, render `Score` as `—`. Render `KW /55`, `Req%`, `Pref%`, and `Rest` as `—`. The ledger keeps no per-dimension history, so those numbers are genuinely unknown — do not reconstruct them, and do not rerun callback against a posting that may have changed since. `Status emails` in Stats counts these status-update emails whether or not the role was newly discovered today.

### Recommendation labels

`Rec` is a display label for the summary table only. The ledger status keeps the full vocabulary from [record-schema.md](references/record-schema.md) — never abbreviate there.

| Rec | Ledger status |
| --- | --- |
| `Review` | `Needs review - not applied` |
| `Referral` | `Referral lead - ask friend` |
| `Skip` | `Scored - below threshold` |
| `Applied` | `Applied` or `Already applied - confirmation recorded` |
| `Rejected` | `Rejected` |
| `No source` | `Needs source - manual lookup` |
| `Not scored` | `Needs callback score - not applied` |
| `Blocked` | `Skipped - hard blocker`, `Skipped - not fit`, or `Closed - not scored` |
| `Rescored` | `Rescored - not applied` |
| `Duplicate` | `Duplicate alert - already scored` |
| `Recruiter` | `Recruiter follow-up` |

### Details block

One entry per action-needed role, in the same order as the table. Three lines each:

1. `**{Company} · {Title} · {final score} · {Rec}**` — write `not scored` in place of the score for any row that has no final score, whatever its `Rec` label.
2. `{salary} · {location/work type} · {source URL}` — plus ` · req {id}` and ` · {level mapping}` when known. Write `Not listed` for a missing salary and `Unknown` for a missing location; never omit a field silently.
3. Artifact paths, then the next action if there is one.

A `No source` row has no source URL and no artifacts — that is the whole reason it is here. Give it the lead/candidate URL on line 2 instead, and on line 3 the resolver steps already tried, so the user can pick up the manual lookup where the automation stopped rather than starting over.

A `Not scored` row already has a validated full source — line 2 carries that source URL. On line 3, say to rerun callback against it and state why scoring was unavailable this run.

A `Recruiter` row has a thread, not a posting — line 2 carries the thread descriptor in place of the source URL. On line 3, state the pending decision or reply the user owes.

An `Applied` row recorded from a confirmation rather than submitted this run may have no source URL and no artifacts. Line 2 carries the ledger URL or, failing that, the confirmation email descriptor; line 3 says `no artifacts recorded` and names any follow-up owed.

### Final Markdown Template

The Stats row below and the Roles rows below it are independent illustrative snippets, not one matched run — do not expect the Stats counts to sum to the example Roles rows.

```markdown
Run title: Auto Job Apply - YYYY-MM-DD - HH <TZ>

## Stats
| Jobs found | Curated | Scored | Applied | Max score | Mean score | Min score | Status emails | Source-manual leads | Referral leads |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 0 | 0 | 0 | 0 | N/A | N/A | N/A | 0 | 0 | 0 |

## Discovery Sources
| Source | Kind | Leads returned | Full sources | Needs manual source | Notes |
| --- | --- | ---: | ---: | ---: | --- |
| (one row per enabled scan_source) |  | 0 | 0 | 0 |  |

## Roles
| Company | Title | KW /55 | Req% | Pref% | Rest | Score | Rec | Notes |
| --- | --- | ---: | ---: | ---: | --- | ---: | --- | --- |
| Netflix | Sr SWE, LLM Eval | 41 | 78% | 60% | Exp 15 · Imp 8 · ATS 10 · Rd 10 | 71 → 84 | Review | Comp not listed |
| Ramp | Sr Backend Eng | — | — | — | — | 74 → 74 | Rejected | Rejection email, no rescore |
| Stripe | Backend Eng L3 | 33 | 61% | 40% | Exp 15 · Imp 6 · ATS 10 · Rd 8 | 66 → 72 | Review | Kafka gap |
| Meta | E5 AI Infra | 30 | 55% | 33% | Exp 15 · Imp 6 · ATS 10 · Rd 8 | 61 → 68 | Referral | Below gate, ask friend first |
| Datadog | AI Platform Eng | 26 | 47% | — | Exp n/a · Imp 8 · ATS 10 · Rd 10 | 62 → 62 | Skip | No wiki story covered gaps |
| Anduril | Sr SWE, Autonomy | — | — | — | — | — | Blocked | Active clearance required |
| Figma | Product Eng, AI Tools | — | — | — | — | — | Not scored | Source validated, callback unavailable this session |
| Sourcegraph | Staff Backend Eng | — | — | — | — | — | Recruiter | Recruiter thread, reply owed |
| Vercel | AI Infra Eng | — | — | — | — | — | No source | Login wall, needs manual lookup |

### Details - action needed
**Netflix · Sr SWE, LLM Eval · 84 · Review**
Not listed · Remote · https://jobs.netflix.com/jobs/1234567
`.../applications/2026-08-22/netflix-llm-eval/resume.pdf`

**Stripe · Backend Eng L3 · 72 · Review**
$190-240k · Remote · https://stripe.com/jobs/listing/2345678
`.../applications/2026-08-22/stripe-backend-l3/resume.pdf`

**Meta · E5 AI Infra · 68 · Referral**
$240-330k · Menlo Park hybrid · https://metacareers.com/jobs/7654321 · req 7654321 · E5 maps to target band
`.../applications/2026-08-22/meta-ai-infra/resume.pdf` · ask friend for referral before applying

**Figma · Product Eng, AI Tools · not scored · Not scored**
$180-250k · Remote · https://boards.greenhouse.io/figma/jobs/5555555
Rerun callback against the validated source — MCP scoring was unavailable this session.

**Sourcegraph · Staff Backend Eng · not scored · Recruiter**
Not listed · Unknown · thread: "Staff Backend Eng at Sourcegraph" from recruiter, 2026-08-20
Reply owed: confirm interest and availability for an intro call.

**Vercel · AI Infra Eng · not scored · No source**
Not listed · Unknown · lead: https://mail.google.com/mail/u/0/#inbox/abc123
Tried lead URL, Apply-on-employer link, and site search for "Vercel AI Infra Eng" — all hit a login wall. Open the posting manually and rerun.

Nothing applied this run.
```

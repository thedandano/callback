# Changelog

## Unreleased

- Tailor protocol: a named tool, language, framework, product or vendor may be added only
  when the resume or wiki names it (GitHub Actions does not show Git); a descriptive term
  may label work the evidence already shows, in a bullet or the summary, never in Skills.
- E2: `descriptive_terms` in a case's `constraints.json` lists the JD terms a reviewer
  accepts as honest labels for evidenced work; `introduced_keywords_in_source` lets those
  through in prose. Skills entries get no pass, and named tools are never listed.
- `submit_tailor` description: lists every target form (`exp-N-bM`, `exp-N-context`,
  `proj-N`, `proj-end`, `proj-N-desc`, `proj-N-bM`), says N and M count from 0, and says an
  experience bullet can be replaced or removed but not added.
- `no_coverage` means the score gap lists missing keywords and none can be truthfully
  covered; a host in that state sends no edits, not polish-only edits, and no PDF is
  produced (tool description, both skills, E2 prompt).
- Tailor protocol: when XYZ has no real Y, use a verifiable outcome and surface a
  `missing_metric` list for the host to ask the user — never invent numbers (#160).
- Skills: persist chat-supplied XYZ facts via `create_story` (confirm first; metric in
  impact) so later tailor runs can ground rewrites (#162).
- E2: metric-introducing bullet edits must also include a HOW marker (`by`/`via`/`using`/`through`);
  opt out per case with `skip_metric_how_check` (#161).
- Tailor protocol: XYZ honesty guards — scope ≠ result, no duplicate metrics, no
  overclaim past evidence, ambiguous bullets need a specific X (#159).
- Tailor protocol: name Google XYZ bullet craft (result X, measure Y, how Z) in
  `_TAILOR_INSTRUCTIONS` and `skills/tailor-resume`; never invent or change
  numbers (#158).
- Fix: tailored resume headline no longer falls back to the JD title when a
  summary edit drops the ALL-CAPS headline line — use the base resume headline,
  or leave empty with a warning (#142).
- ImpactEvidence: credit literal time/duration metrics and before→after patterns
  (`2 hours to 30 minutes`, `50 → 10`) without scoring bare small integers.
  Score-changing (#154).
- Tailor protocol: when the JD asks for AI skills, prefer evidenced AI outcomes
  in bullets over tool-name-only Skills listings; still grounded, no AI-proof
  score dimension (#149).
- Skills: soft lead-recency wording in scan-job-leads / auto-job-apply /
  onboard-profile; remove bogus `Needs source - not scored` status (#134, #74).
- North Star: **Land an interview** — clear AI screening and survive the human
  skim with honest, interviewable evidence. Same destination as before (a human
  conversation), wider path (both gates). Deterministic score stays a lower
  bound; fuller human-gate craft stays in host tailor protocol / evals.
- Readability: treat AI buzzphrases (spearheaded, cross-functional, operational
  excellence, results-driven, proven track record, results-oriented) as filler
  (−2 each, existing rule). Score-changing for resumes that use those phrases (#147).
- Tailor handoff: explicit keyword-mapping (not stuffing) guidance — problems first via
  `key_responsibilities`, map only evidenced keywords, leave unsupported gaps uncovered.
  KeywordMatch scoring unchanged (#146).

### Features

- Storage you can move: callback can keep your profile, ledger and PDFs in a Postgres database and an S3-compatible bucket that you host, so several machines share one set of data. Local files stay the default. Nothing moves on its own: `callback migrate` (old profile files into the database), `callback migrate --to remote|local`, `callback migrate --merge-into remote` (add a second machine), the `migrate_storage` tool, `callback config storage local|remote`, and `callback pdf pull <job_key|session_id>` for older PDFs. Every move previews first, writes a backup to `<data>/backups/`, and checks the copy by SHA-256. See the README section "Storage and several machines".
- Replies can carry storage notices (`storage_migration_available`, `legacy_stories_pending`, `storage_migration_required`) and storage errors (`storage_unavailable`, `storage_not_configured`, `storage_config_unsafe`, `storage_schema_newer`, `storage_migrated_restart`, `storage_error`). `find_job` returns `pdf_key`.
- The old silent story migration is gone. Tools no longer move stories out of `accomplishments.json`; only `callback migrate` does. Until then, replies carry `legacy_stories_pending`.
- Two-pass keyword extraction: `load_jd` and pass 1 are unchanged. On the tailor route, `submit_keywords` returns `responsibilities_protocol` and asks the host to run it in a fresh subagent, then send the list to the new `submit_responsibilities` tool. Hosts without subagents skip it. `key_responsibilities` come back as short keywords instead of sentences. Scoring is unchanged. kw-eval v3 responsibilities recall: 15% before, about 88–95% after, depending on the model.
- `required_any` OR-groups + atomic keyword extraction — disjunctive requirements ("one or more of A, B, C") now score as a single required unit matched if any member matches; unmatched groups surface as `score_gap.required_missing_any`.
- `preferred_any` OR-groups — the same primitive on the preferred side: disjunctions in a nice-to-have section score as a single preferred unit at preferred weight; unmatched groups surface as `score_gap.preferred_missing_any`.

### Miscellaneous

- E1 extract eval now grades `key_responsibilities` (new `responsibilities_recall` check, pass at 0.7, with aliases). Every E1 answer key was re-audited by a blind reviewer council. `groups_match` now also fails an OR-group that mixes members of different requirements, such as `[Kubernetes, AWS]`.
- chore: remove deprecated go-apply bridge (`bridge.py`) and its tests — the module was wired into nothing at runtime.

### Upgrade steps for storage

1. Upgrade callback (`callback update`) on **every** machine before you switch any machine to remote. A version from before this change does not know about remote mode.
2. Nothing changes until you ask. To use the new storage, run `callback migrate --dry-run`, then `callback migrate`. It backs up first, copies your profile into the database, then renames the old files (`profile-wiki/`, `compiled_profile.json`, `accomplishments.json`, `preferences.json`) to `<name>.migrated-<time>`. Restart your MCP client afterwards.
3. For remote: create the bucket, run `callback config storage remote`, then `callback migrate --to remote --dry-run` and `callback migrate --to remote`. `config storage remote` only saves the settings; the migrate step switches the mode after a verified copy. On another machine, run `callback config storage remote`, `callback migrate`, then `callback migrate --merge-into remote` (it switches the mode itself after a verified merge). A failed migration or move reports what was done, what was rolled back, the backup path and the recovery step.
4. An old callback run on the same data folder after step 2 finds no profile files (they were renamed), so it starts with a fresh, empty profile and asks you to onboard. To go back to an older version with your profile, rename each `*.migrated-*` item back to its old name. Do not restore the backup tarball for this: it holds `ledger.db` as it was before the migration, so restoring it would drop every job, run and status event recorded since. If you do restore it, run `export_ledger` (jobs and events) or copy `ledger.db` aside first, or extract with `--exclude ledger.db`. (The ledger schema only grew, so an unreleased build that already had a ledger keeps working on the migrated file.)
5. Remote mode refuses to start if `~/.config/callback/env.json` has group or other permissions. `callback config storage` writes it with mode 0600.

### Important Upgrade Note

- Existing users must re-run `onboard_user` after upgrading to the HTML renderer + extractor fixes. Older `sections.json` files may contain corrupted contact fields (for example duplicated email or incorrect location).
- A host that emits `required_any` or `preferred_any` against an OLD callback server is silently degraded: `dataclass_wizard` drops the unknown key, so the group is ignored (not matched, not reported). Upgrade the server before relying on either.

## [2.0.0](https://github.com/thedandano/callback/compare/v1.8.0...v2.0.0) (2026-12-02)


### ⚠ BREAKING CHANGES

* record every run in a global ledger ([#135](https://github.com/thedandano/callback/issues/135))
* tools return structured envelopes instead of JSON strings ([#124](https://github.com/thedandano/callback/issues/124))

### Features

* add find_job, record_status and export_ledger tools ([#137](https://github.com/thedandano/callback/issues/137)) ([e814bbe](https://github.com/thedandano/callback/commit/e814bbe5cc3e109789b8ad6f3e19df6d9ce6a0ed))
* add XYZ honesty guards to _TAILOR_INSTRUCTIONS ([#159](https://github.com/thedandano/callback/issues/159)) ([fc38536](https://github.com/thedandano/callback/commit/fc385367287897fe6e36ca86caf1ea7a3f53acab))
* callback pdf pull command ([1a13d02](https://github.com/thedandano/callback/commit/1a13d02b46f3e39350373a23d43b71c5b5645e16))
* config storage command and env.json secrets hardening ([be669ca](https://github.com/thedandano/callback/commit/be669ca6ed88b5ec2c99d49660e18dc87e48a8b1))
* E2 check metric edits include HOW ([#161](https://github.com/thedandano/callback/issues/161)) ([45cb2b4](https://github.com/thedandano/callback/commit/45cb2b4ff6db5816f7ea4007408818c735ee5d3d))
* E2 metric edits must include HOW ([#161](https://github.com/thedandano/callback/issues/161)) ([afb7518](https://github.com/thedandano/callback/commit/afb75186c822d2b46c35e25737e0b7ebec941371))
* explicit storage migration (callback migrate, migrate_storage) and storage notices ([02e78a3](https://github.com/thedandano/callback/commit/02e78a39f4cc5070bdd425c464a3a16ffa287bf5))
* Google XYZ in tailor protocol ([#158](https://github.com/thedandano/callback/issues/158)) ([8c7e209](https://github.com/thedandano/callback/commit/8c7e209d47e7c33f2e0faa9f09089b8d8e56a306))
* import old archives, record CSV and contacts into the ledger ([#136](https://github.com/thedandano/callback/issues/136)) ([edcaad6](https://github.com/thedandano/callback/commit/edcaad6f05ea3b1214ce35f6841f14c5ceaf1a4e))
* integration tests for moves on Postgres and MinIO, and docs ([af09efc](https://github.com/thedandano/callback/commit/af09efcdc8cb57f8154b3afc2ca9dba00fa51042))
* job-hunt skills use the ledger; add /export-ledger ([#138](https://github.com/thedandano/callback/issues/138)) ([87b4b55](https://github.com/thedandano/callback/commit/87b4b55f34d6f22ba0fe51dccfeb8ae2372f6cff))
* keyword mapping (not stuffing) tailor handoff ([#146](https://github.com/thedandano/callback/issues/146)) ([#151](https://github.com/thedandano/callback/issues/151)) ([af2edf6](https://github.com/thedandano/callback/commit/af2edf67a110a086ceb03aa56f506474d74a8cf3))
* label traces when the resume has no section headers ([#131](https://github.com/thedandano/callback/issues/131)) ([73d9de0](https://github.com/thedandano/callback/commit/73d9de00fe5caf2625a4d5ec72b293127ec3a941))
* migrate --to remote|local and --merge-into remote, with the tool actions ([346f7a6](https://github.com/thedandano/callback/commit/346f7a67d33cb9dd3926c7f06cab9af1e3d7bfcb))
* missing_metric handoff when XYZ has no Y ([#160](https://github.com/thedandano/callback/issues/160)) ([1416a6a](https://github.com/thedandano/callback/commit/1416a6a06452558235d05151e5e2ca2ccfaaac26))
* missing_metric handoff when XYZ has no Y ([#160](https://github.com/thedandano/callback/issues/160)) ([8f22787](https://github.com/thedandano/callback/commit/8f227875a0c928eaf133ebde2e4d4975400c0aea))
* name Google XYZ in _TAILOR_INSTRUCTIONS ([#158](https://github.com/thedandano/callback/issues/158)) ([850853e](https://github.com/thedandano/callback/commit/850853edb492049c63795ff0eea25b9cb119a8d1))
* Notice model and optional notices on the success envelope ([16d875b](https://github.com/thedandano/callback/commit/16d875b1ef9dd84107619e608d87df6d81b84423))
* penalize AI buzzphrases in Readability fillers ([#147](https://github.com/thedandano/callback/issues/147)) ([#152](https://github.com/thedandano/callback/issues/152)) ([8d3bc3c](https://github.com/thedandano/callback/commit/8d3bc3c7298c9c382152e908975d656765247326))
* Postgres engine builder and storage_unavailable mapping ([a944cf2](https://github.com/thedandano/callback/commit/a944cf23d3b5c89305990b6d7ed87a059b31a966))
* profile into the database, explicit copy, verify and retire ([445c33c](https://github.com/thedandano/callback/commit/445c33c45f8b57c799ab69a3632978e81d70e514))
* publish sandbox PDFs, redact ledger_path, storage_mode label ([b113fff](https://github.com/thedandano/callback/commit/b113fffbe7e66222642fdc7e3a1fbfc1b832101d))
* record every run in a global ledger ([#135](https://github.com/thedandano/callback/issues/135)) ([3af5829](https://github.com/thedandano/callback/commit/3af58293cbf0d013a25870da1d39c8fdda56d539))
* remote mode in the factory, cached stamp check, purge text ([c2af4dd](https://github.com/thedandano/callback/commit/c2af4dd50af9714777cb1d4c1ef7e7e945d98418))
* render and parse PDFs through the blob store, add pdf_key to replies ([b516cdf](https://github.com/thedandano/callback/commit/b516cdfe238e8e62e5a623966be0886b28c29045))
* revision 0002 and runs.pdf_key, find_job and pdf pull by key ([2e49943](https://github.com/thedandano/callback/commit/2e4994355d11cc2964680360465522f4f68d7d87))
* S3 blob adapter with local cache and storage error mapping ([8cdbc22](https://github.com/thedandano/callback/commit/8cdbc22639eb2844b04bb7c28a756a4a3226e587))
* **score:** record score input identity and warn on unfair before/after comparisons ([fc3c83b](https://github.com/thedandano/callback/commit/fc3c83bc3d6abdf5f75f00a941036701085022dd))
* **score:** record score inputs and warn on unfair before/after comparisons ([9de1147](https://github.com/thedandano/callback/commit/9de1147d465568c9d12ba80b10513561c7942f1d))
* second extraction pass for key_responsibilities ([#141](https://github.com/thedandano/callback/issues/141)) ([c86d6f2](https://github.com/thedandano/callback/commit/c86d6f2e8a00fe5e102a9cbf479b6add407f2bbd))
* storage ports, local adapters, factory and storage dependencies ([a885a3c](https://github.com/thedandano/callback/commit/a885a3c8f9a0189611eca687cb372fda34689724))
* **storage:** callback config storage, secret hardening, dev storage stack (W1) ([73933bf](https://github.com/thedandano/callback/commit/73933bf49a9d1efa01766bdc7e51fca6f3e396b8))
* **storage:** explicit migration command and tool, storage notices (M2) ([46c5ca6](https://github.com/thedandano/callback/commit/46c5ca6b9c141206294a8175e1603040bda457d0))
* **storage:** move data between local and remote stores (M6b-2) ([b07b1f3](https://github.com/thedandano/callback/commit/b07b1f32b5ca32d6cd22e2156c138cc4d9fb3e10))
* **storage:** move the profile into the database via explicit migration (M3) ([7bff6a8](https://github.com/thedandano/callback/commit/7bff6a8916656a8f5677e9051eabe9bbf3beb842))
* **storage:** route PDFs through the blob store, add pdf pull (M4) ([754941d](https://github.com/thedandano/callback/commit/754941da01c2ae76e10e86f843ead271381dd5e3))
* **storage:** S3 blob adapter (M6a) ([727012e](https://github.com/thedandano/callback/commit/727012e33af94add077daab15e9248c2c152ba30))
* **storage:** turn on remote mode — Postgres + S3 (M6b-1) ([b5b9f6b](https://github.com/thedandano/callback/commit/b5b9f6b6f4105bfd9747cfcbfde184c78614266d))
* surface ats_input_suspect in submit_keywords score_gap ([#129](https://github.com/thedandano/callback/issues/129)) ([5ab50d0](https://github.com/thedandano/callback/commit/5ab50d06a27b720bf5d705ff90ba72757ce138a5))
* tools return structured envelopes instead of JSON strings ([#124](https://github.com/thedandano/callback/issues/124)) ([0a7a713](https://github.com/thedandano/callback/commit/0a7a713b5038fd36866de27395e8f49d4f49ad7b))
* XYZ honesty guards in tailor protocol ([#159](https://github.com/thedandano/callback/issues/159)) ([e9ae1a0](https://github.com/thedandano/callback/commit/e9ae1a07f5579f1b5fcb77895c5cababfec768bb))


### Bug Fixes

* address Codex P1s on metric_how check ([#161](https://github.com/thedandano/callback/issues/161)) ([158bc56](https://github.com/thedandano/callback/commit/158bc562fdaed74a997f9598a7a93d7daca7c248))
* bad database URL maps to storage_not_configured; tighten the TLS exemption ([49a2aee](https://github.com/thedandano/callback/commit/49a2aeeb10a211470f1877dabadfff4d43b60585))
* baseline revision runs on Postgres; upgrade_engine takes a ready engine ([7778ea0](https://github.com/thedandano/callback/commit/7778ea08f991781977e0487db4a46bad0a1fd281))
* blast-S slices for [#142](https://github.com/thedandano/callback/issues/142) [#74](https://github.com/thedandano/callback/issues/74) [#134](https://github.com/thedandano/callback/issues/134) [#154](https://github.com/thedandano/callback/issues/154) [#149](https://github.com/thedandano/callback/issues/149) ([4b8c694](https://github.com/thedandano/callback/commit/4b8c694f98218055672a0048bea0ca8bff9c6621))
* cap fastmcp below 4 so lockfile-free installs don't pull mcp 2.x ([4f63f0e](https://github.com/thedandano/callback/commit/4f63f0e4046ce3082cea77d69c17fdf67363cfb5))
* check the storage mode on every call, no cache ([6128d6f](https://github.com/thedandano/callback/commit/6128d6f5fc42a85156459f06d28d4f0e4d3d8c94))
* config storage remote saves settings only; migrate switches the mode ([3b2ea27](https://github.com/thedandano/callback/commit/3b2ea270a6fd214a216c2579e62d400d91866cd9))
* database URL masking fails closed ([57aaa58](https://github.com/thedandano/callback/commit/57aaa58ed9ce49dde2ba2714a968ca3166d5407f))
* **evals:** give the tailor eval the real handoff's bullet labels ([2a6ba71](https://github.com/thedandano/callback/commit/2a6ba71abc2454b9d5f06c5a17f6c2ace7b84e10))
* **extract:** honor PDF /ActualText spans ([052217a](https://github.com/thedandano/callback/commit/052217a3bfb38e919f01f237322bba8c6840ad0f))
* **extract:** honor PDF /ActualText spans when reading resumes ([f9770e9](https://github.com/thedandano/callback/commit/f9770e9b4149316b5a1d7001b3ca6169c8c386e0))
* failed migrations report what changed, the backup and the way out ([4dc0581](https://github.com/thedandano/callback/commit/4dc0581f77f76c82ce64be04c8f9def59a925d94))
* forget the cached mode after an in-process switch; notes ([1f81e14](https://github.com/thedandano/callback/commit/1f81e145f9ce4efd6db4275604ed376797e75319))
* guard elicitation failure, private backup tarball, migrate_plan/apply logs, CLAUDE.md ([58f8813](https://github.com/thedandano/callback/commit/58f8813c265fcaf6d39c648692b5e5026e471fad))
* **jd:** a keyword goes on one side, required or preferred ([9fc0800](https://github.com/thedandano/callback/commit/9fc0800189f27e30a09b31e99edbc2b2cceccc04))
* **jd:** a keyword goes on one side, required or preferred ([95fa693](https://github.com/thedandano/callback/commit/95fa693a1c30fc4ee594e13bd76404fcc4c88019))
* **jd:** align protocol rule 6, scorer-grade duplicate keys, stricter priority_match ([f595d94](https://github.com/thedandano/callback/commit/f595d9435d11c475b0ceef41b422a2f2bfb309f3))
* **jd:** keep the 'as required' hint for cross-side duplicates only ([8a6a5c4](https://github.com/thedandano/callback/commit/8a6a5c498f81a53bb3509a69d5702a6fbe252967))
* **jd:** reject duplicate scoring units; E1 catches required/preferred swaps ([de3dbd9](https://github.com/thedandano/callback/commit/de3dbd9afcf31d608ef724ccca063e415754a457))
* **jd:** reject duplicate scoring units; E1 fails required/preferred swaps ([f301a85](https://github.com/thedandano/callback/commit/f301a85b388d52d8eaef41337294e0aaeb385090))
* no secrets through elicitation, guard against a switched storage mode ([29916d6](https://github.com/thedandano/callback/commit/29916d6f42351a4469e78d5bbf16381c07617de0))
* no silent story migration, skip junk files, exact verify, narrow retries, raw reads ([03e72a3](https://github.com/thedandano/callback/commit/03e72a3ed0f3cbd8a19f9faa76b9a4f82ec87b7c))
* no storage error escapes the tool wrapper; validate the S3 endpoint ([e182521](https://github.com/thedandano/callback/commit/e182521910aacf3868024211d2908282e2d79db7))
* record pdf_key only when commit stored the blob ([7db7314](https://github.com/thedandano/callback/commit/7db7314d309dd8dfb5216a21c20a830000508ac5))
* record_status in one transaction; use RETURNING to detect inserts ([9d070b8](https://github.com/thedandano/callback/commit/9d070b8dda1646a1bff989426d8252c379b4ba0e))
* **render:** even out resume glyph spacing and link contact URLs ([#143](https://github.com/thedandano/callback/issues/143)) ([22c8e99](https://github.com/thedandano/callback/commit/22c8e99047c9bb54f7eecab7a40a12ca6d230e8e))
* **render:** turn off Inter contextual alternates so PDF text extracts cleanly ([b809652](https://github.com/thedandano/callback/commit/b8096523cdb683b1f287f6750612df1fa361c704))
* **render:** turn off Inter contextual alternates so PDF text extracts cleanly ([21c7230](https://github.com/thedandano/callback/commit/21c7230a0c46bb907ea44dc046c8772a7871445d))
* **render:** use plain ATS section headers in Jeff order ([#150](https://github.com/thedandano/callback/issues/150)) ([9c75a83](https://github.com/thedandano/callback/commit/9c75a83e13b8b4da0107e848b2eb102d307dd21d))
* S3 local_path rejects gone blobs and explains 403 on head ([dba320c](https://github.com/thedandano/callback/commit/dba320ca35051be711a3ec2c0926f68aebc298e6))
* **score:** hash only scored keywords, drop sections note, log scorer-source fallback ([4f6ca34](https://github.com/thedandano/callback/commit/4f6ca34a918e338201ecaef4d7e9a1eddc42b5e5))
* **scorer:** count wrapped bullets once, ignore 501(c)(3) in impact ([b64a953](https://github.com/thedandano/callback/commit/b64a9533c6272775f70904cc5b356a1180d46c2a))
* **scorer:** join only lowercase wrap lines; end bullets at known headers ([ba8fdd9](https://github.com/thedandano/callback/commit/ba8fdd9a306d31bcc34a1896662c7b83124640b9))
* **scorer:** join wrapped bullets and ignore tax-code identifiers in impact ([5f1cbed](https://github.com/thedandano/callback/commit/5f1cbed21acf3761c66bc812cc2c32bab93a28a6))
* ship blast-S honesty, impact, and skill-docs slices ([d5b4b18](https://github.com/thedandano/callback/commit/d5b4b184db625467241f908c7e1e56a648fab013))
* smoke scripts run in remote mode and match the current create_story reply ([8956900](https://github.com/thedandano/callback/commit/895690066bed293507b6f4d9df969aa262924161))
* sort ledger rows by job_key in Python so collation cannot change results ([0088f7e](https://github.com/thedandano/callback/commit/0088f7e77b866b80170df2aa38575e4855315fae))
* stop the migration when profile files change during the copy ([d6c8ddd](https://github.com/thedandano/callback/commit/d6c8dddae3bcdbc0a931baa46fa02a0b139e01bb))
* **storage:** final-review fixes — honest failure reports, no raw errors, no early mode switch, no lost pages ([b992a28](https://github.com/thedandano/callback/commit/b992a2817261d4dc659e66bfd2efd35a37e3745a))
* **tailor:** keep descriptive terms out of Skills; address review ([68b1a24](https://github.com/thedandano/callback/commit/68b1a24c0bc0f28bb26a1880a3f8cb44e8b90f65))
* **tailor:** named tools need to be named; descriptive terms may relabel ([fad55d2](https://github.com/thedandano/callback/commit/fad55d2a21f9f49b34fa3a96d1363d5424da7b55))
* **tailor:** no_coverage wording says no PDF and needs a non-empty gap ([4e390e3](https://github.com/thedandano/callback/commit/4e390e3cf69dfad45b0da05609889d7957cd3158))
* **tailor:** say bullets cannot be added and what no_coverage means ([e63da96](https://github.com/thedandano/callback/commit/e63da963f0d3a159556beeb442bcc66a7ce5d20e))
* **tailor:** state the rules the tailor eval grades on ([ff17437](https://github.com/thedandano/callback/commit/ff1743712292042eed7c68112ba93513a65b14e1))
* turn every StorageError in a wrapped tool into an error envelope ([1998aa2](https://github.com/thedandano/callback/commit/1998aa2e4198fe456e3c33573fdd7910641e49b9))
* validate database URL before prompting; pin MinIO image ([1d6c779](https://github.com/thedandano/callback/commit/1d6c779b5fb3342f5229133738ac59934b66ac5a))


### Documentation

* add OWL ontology of callback's domain ([37c6e8d](https://github.com/thedandano/callback/commit/37c6e8d37b74dfed0594a1122007d06dd7666447))
* add OWL ontology of callback's domain ([0ca44fe](https://github.com/thedandano/callback/commit/0ca44fe6cdeca5fceb6236910cfd677c5005492c))
* apply graph pauses after jd_fetch and before tailor ([7eeacc5](https://github.com/thedandano/callback/commit/7eeacc50b197517af60c5b6ebfb6299801570c2f))
* changelog entry for storage, upgrade steps and old-version profile note ([e26d7a9](https://github.com/thedandano/callback/commit/e26d7a979d98b3be7e174b13018d6fa4ba0ad58d))
* document migrate_storage, notices and the two existing silent migrations ([0b2280b](https://github.com/thedandano/callback/commit/0b2280b8f6ec6221ca008b9c72d7715bc6d3302b))
* eval effort pin, fetch settle wait, missing env vars, run history contents ([61bccf7](https://github.com/thedandano/callback/commit/61bccf7f297466549fa698151b54a9b2f20f2bd1))
* lock North Star to land an interview ([#153](https://github.com/thedandano/callback/issues/153)) ([0f047d9](https://github.com/thedandano/callback/commit/0f047d9748c4f9999e234da2f61f06252080c5c0))
* merge-into switches the mode itself; failed moves report recovery ([3ecac46](https://github.com/thedandano/callback/commit/3ecac4673d5e6350b37e6ec2b335c5ab53377ef8))
* mirror Google XYZ in tailor-resume skill ([#158](https://github.com/thedandano/callback/issues/158)) ([597d89a](https://github.com/thedandano/callback/commit/597d89a91d499b5f53571be9b3d513c63be6e07c))
* mirror XYZ honesty guards in tailor-resume skill ([#159](https://github.com/thedandano/callback/issues/159)) ([e9ea4d0](https://github.com/thedandano/callback/commit/e9ea4d0f5ef698ff60880a09a0c74304a7f9af94))
* README section on remote storage, several machines and pdf pull ([d98fe98](https://github.com/thedandano/callback/commit/d98fe98f85f841ce570091da6c7266baff523cb4))
* smoke scripts need scratch storage; undo steps warn about ledger rollback; config storage saves only ([b6a9943](https://github.com/thedandano/callback/commit/b6a9943685c0054a23b8e4ebf1f9fa166950cd20))
* storage modes, settings, migrate flow, notices and backup in AGENTS.md and CLAUDE.md ([83dfece](https://github.com/thedandano/callback/commit/83dfece04df42da2ba3fd54f4140db3878db32df))
* **storage:** storage modes, migration, backup, changelog, smoke results (M7) ([5e6f7e7](https://github.com/thedandano/callback/commit/5e6f7e782d09a4afc9325dfbabe2410ba42d5bab))
* story intake for chat-supplied XYZ facts ([#162](https://github.com/thedandano/callback/issues/162)) ([d36ff0b](https://github.com/thedandano/callback/commit/d36ff0be11458b6124dda092af8b61d3e17943cb))
* story intake for chat-supplied XYZ facts ([#162](https://github.com/thedandano/callback/issues/162)) ([3bb4f89](https://github.com/thedandano/callback/commit/3bb4f897d496b9ad6579294a76e470bfa9eee945))
* undo steps match migrate --to local; smoke guard needs a test database name ([50a66fc](https://github.com/thedandano/callback/commit/50a66fc4a7113009556f7b5e981017af5ca525e0))

## [1.8.0](https://github.com/thedandano/callback/compare/v1.7.0...v1.8.0) (2026-10-03)


### Features

* flag ats_input_suspect when zero section headers match ([#120](https://github.com/thedandano/callback/issues/120)) ([760aa5f](https://github.com/thedandano/callback/commit/760aa5f52151b7611b0eb19c2afc2aa5e86aa20d))

## [1.7.0](https://github.com/thedandano/callback/compare/v1.6.1...v1.7.0) (2026-10-02)


### Features

* show per-eval check scores ([#115](https://github.com/thedandano/callback/issues/115)) ([98e383e](https://github.com/thedandano/callback/commit/98e383ef9c647d775ca7b10f8e680af453cb88b3))


### Documentation

* define cross-harness plugin packaging ([#113](https://github.com/thedandano/callback/issues/113)) ([0cb2af3](https://github.com/thedandano/callback/commit/0cb2af35c94efbc4ef4b375a22165c7cc622e9ee))

## [1.6.1](https://github.com/thedandano/callback/compare/v1.6.0...v1.6.1) (2026-09-27)


### Bug Fixes

* activate callback MCP in Hermes ([#111](https://github.com/thedandano/callback/issues/111)) ([8b9ab59](https://github.com/thedandano/callback/commit/8b9ab59652641974a12993e8112be21b3fd6bb97))

## [1.6.0](https://github.com/thedandano/callback/compare/v1.5.0...v1.6.0) (2026-09-27)


### Features

* callback owns its settings file, stop writing host MCP configs ([#105](https://github.com/thedandano/callback/issues/105)) ([0751554](https://github.com/thedandano/callback/commit/0751554ae9872bf203402f430440860c0d97d46f))
* honor XDG_STATE_HOME; move session DBs and log to state dir ([#107](https://github.com/thedandano/callback/issues/107)) ([29804f5](https://github.com/thedandano/callback/commit/29804f5e5d270feffa21eb32cbc52142aa93cad0))
* support installation as a Hermes Agent portable plugin ([#103](https://github.com/thedandano/callback/issues/103)) ([1ff47c0](https://github.com/thedandano/callback/commit/1ff47c0892301a4979bdc22b664dfbd6e807fb28))


### Bug Fixes

* JSON archive follows output_dir the same as the PDF ([#106](https://github.com/thedandano/callback/issues/106)) ([55c6e5a](https://github.com/thedandano/callback/commit/55c6e5a423dfb984efe62f1b8918b7bf16d4648a))
* make skills host-neutral (paths, ledger, time zone) ([#104](https://github.com/thedandano/callback/issues/104)) ([6b4ea4d](https://github.com/thedandano/callback/commit/6b4ea4d5313e4958b465e316455353b138f9a5b5))

## [1.5.0](https://github.com/thedandano/callback/compare/v1.4.1...v1.5.0) (2026-09-25)


### Features

* eval tooling, curly-quote scoring fix, and CI cleanup (M6) ([#101](https://github.com/thedandano/callback/issues/101)) ([839eefa](https://github.com/thedandano/callback/commit/839eefa6c8ef8e256e2c0afa2afcfeb9ab52d6bf))
* **evals:** add extract, tailor, and compile evals ([#91](https://github.com/thedandano/callback/issues/91)) ([316f5b0](https://github.com/thedandano/callback/commit/316f5b0b9da005df0ff6dc7f301580714e6007c6))
* harden the profile-onboarding trust boundary (M1) ([#95](https://github.com/thedandano/callback/issues/95)) ([33bb284](https://github.com/thedandano/callback/commit/33bb2843f2e40596fb5586f6a08ae0f9a37c17f6))
* make the apply and profile graphs honest (M2) ([#96](https://github.com/thedandano/callback/issues/96)) ([551ff78](https://github.com/thedandano/callback/commit/551ff7838151c1d358fb6d1a9f4211e8572f69c3))
* profile wiki story pages are the source of truth (OKF frontmatter, M2.5) ([#99](https://github.com/thedandano/callback/issues/99)) ([81b4417](https://github.com/thedandano/callback/commit/81b44171c26ccf451c649cbe8986941c38d994ca))
* replace the fetcher with Playwright + trafilatura (M3) ([#97](https://github.com/thedandano/callback/issues/97)) ([716c966](https://github.com/thedandano/callback/commit/716c9664d35c552881127eaaf6b4971f51aae053))
* shed weight — 11 runtime deps, paths.py owns data directory (M4) ([#98](https://github.com/thedandano/callback/issues/98)) ([e5454d3](https://github.com/thedandano/callback/commit/e5454d3634e39022200c30dcb77c529af625496b))


### Bug Fixes

* JD extraction protocol edge cases and section-map edit validation (M5) ([#100](https://github.com/thedandano/callback/issues/100)) ([25b8294](https://github.com/thedandano/callback/commit/25b8294edc29b4f9fcda23fe571cc84ed1e3b07a))

## [1.4.1](https://github.com/thedandano/callback/compare/v1.4.0...v1.4.1) (2026-08-25)


### Bug Fixes

* **plugin:** drop command wrappers that duplicate skill registrations ([80e2c92](https://github.com/thedandano/callback/commit/80e2c920400596fb6cb19188991426ae0b2ab0ff))

## [1.4.0](https://github.com/thedandano/callback/compare/v1.3.1...v1.4.0) (2026-08-23)


### Features

* **skill:** merge auto-job-apply role tables into one scored summary table ([d49c7e1](https://github.com/thedandano/callback/commit/d49c7e1f0c74fd3d01fd4fc3e2e5d1f59bd8b5a8))


### Bug Fixes

* **skill:** address PR review on the auto-job-apply summary table ([b60fe09](https://github.com/thedandano/callback/commit/b60fe092cc61e664191c76e87a4c1f80dbde3386))
* **skill:** key remaining summary rules on condition, not label ([945642b](https://github.com/thedandano/callback/commit/945642b4ae61ac7868aa89f189886d45a9545662))
* **skill:** widen Roles scope and details eligibility ([d99cfb5](https://github.com/thedandano/callback/commit/d99cfb556424a9d44648a750d40c4b6ace603fe0))

## [1.3.1](https://github.com/thedandano/callback/compare/v1.3.0...v1.3.1) (2026-08-22)


### Bug Fixes

* **release:** bump plugin manifests with release-please ([091fa85](https://github.com/thedandano/callback/commit/091fa8531ded96fcd9c2e39ba436f998a9e5980a))

## [1.3.0](https://github.com/thedandano/callback/compare/v1.2.1...v1.3.0) (2026-08-22)


### Features

* **scorer:** surface required and preferred keyword coverage ([3546039](https://github.com/thedandano/callback/commit/35460398e479f44d9844a9de812a0b4456644029))

## [1.2.1](https://github.com/thedandano/callback/compare/v1.2.0...v1.2.1) (2026-07-29)


### Documentation

* rewrite README for new users and relicense under MIT ([21f786c](https://github.com/thedandano/callback/commit/21f786cb8ca0fa4460549298017c554f27edca37))
* strengthen README opening and lead with the plugin install ([5397aa6](https://github.com/thedandano/callback/commit/5397aa6bbc11e6e6f0bd13da32db2f6cd1b829fd))

## [1.2.0](https://github.com/thedandano/callback/compare/v1.1.0...v1.2.0) (2026-07-13)


### Features

* **plugin:** Codex marketplace install support ([#63](https://github.com/thedandano/callback/issues/63)) ([e90ba7c](https://github.com/thedandano/callback/commit/e90ba7c398fd7a03e6c16e29a0faace63e65f25f))
* **plugin:** Codex marketplace install support ([#63](https://github.com/thedandano/callback/issues/63)) ([ef00e74](https://github.com/thedandano/callback/commit/ef00e747d613e00d2e466cbc873134eac031edc3))

## [1.1.0](https://github.com/thedandano/callback/compare/v1.0.0...v1.1.0) (2026-07-12)


### Features

* **apply:** wire required_any OR-groups into scoring and score_gap ([9d5f170](https://github.com/thedandano/callback/commit/9d5f170279cbed0c1c60fbeae0b6148b90f4145d))
* **jd_data:** add required_any OR-group schema + atomic extraction guidance ([e893706](https://github.com/thedandano/callback/commit/e8937069cf735f3c1ff2e54fd0d7f7cb9fbb9747))
* onboarded profile as single source of truth for job-search criteria ([#59](https://github.com/thedandano/callback/issues/59)) ([2771fa8](https://github.com/thedandano/callback/commit/2771fa8099bf0ad5db89026c25abe5e5bcb204ec))
* **scorer:** add preferred_any OR-groups mirroring required_any ([a8795e7](https://github.com/thedandano/callback/commit/a8795e74b86e2bc481fa7ef55c095114bb8987a2))
* **scorer:** add required_any OR-group primitive to keyword scoring ([9496a71](https://github.com/thedandano/callback/commit/9496a71926901298aacb66180815660dc5f5f022))
* **skills:** add hard-blocker gates and align OR-groups guidance ([a646a61](https://github.com/thedandano/callback/commit/a646a618e094732f99bc36948b2455646c9c407b))


### Bug Fixes

* **apply:** honor absent required key in _run_score to match guard ([b494ce3](https://github.com/thedandano/callback/commit/b494ce37888aa769f8d111e2a54cdc4ec9a52a50))


### Documentation

* remove deleted go-apply bridge from architecture diagram ([e85fbd9](https://github.com/thedandano/callback/commit/e85fbd96b415834f06854051e1881ef0b6df89ed))

## [1.0.0](https://github.com/thedandano/callback/compare/v1.0.1...v1.0.0) (2026-06-26)


### ⚠ BREAKING CHANGES

* composite weights and ExperienceFit semantics changed.
* CLI is now `callback`, env vars use the CALLBACK_ prefix, the import package is `callback`, and state lives under ~/.local/share/callback/.

### Features

* add before/after scores to report, surface finalized_at in state ([150dd28](https://github.com/thedandano/callback/commit/150dd28ee2cdb0ead1a7039f4c11e7b8182a7296))
* add LangSmith observability with thread grouping and redacted I/O ([297588d](https://github.com/thedandano/callback/commit/297588d486eb16c709572ef5057f511e486eb6f3))
* add project-local pi-apply logs ([5ca2301](https://github.com/thedandano/callback/commit/5ca23011451256dc95ed0dd30a9553d3bfe72704))
* **cli:** add install-browsers, uninstall (--purge), and update commands ([ceccae0](https://github.com/thedandano/callback/commit/ceccae0473282dbcb918a46514d98936743ae400))
* cross-harness plugin (manifests, setup-plugin, uvx self-bootstrap) ([aba59f6](https://github.com/thedandano/callback/commit/aba59f6da74d3cc6bac414d34e32c5ae6128a059))
* **epic3-m1:** deps + models (CreatedStory, CompiledProfile, OrphanedSkill) ([f4eb5d8](https://github.com/thedandano/callback/commit/f4eb5d834f4d56021376a9fb57ea3eae00628bdf))
* **epic3-m2:** resume repository (save, get, list — XDG-aware) ([622898f](https://github.com/thedandano/callback/commit/622898f428353a7deef003d15644bdd08b85082c))
* **epic3-m3:** accomplishments repository (AccomplishmentsStore, atomic JSON) ([0477e75](https://github.com/thedandano/callback/commit/0477e75529a9e81dd4b89b26efac972d61a5b00a))
* extract_sections — SectionMap output from resume text (M3) ([2a72bcb](https://github.com/thedandano/callback/commit/2a72bcb47522f3f64078deefcd16242740da1872))
* **extractor,profile:** improve PDF extraction and feed resume skills into compiler ([56b1151](https://github.com/thedandano/callback/commit/56b1151defd376dd31f6d7cc3f8be44000976c22))
* implement epic 1 packaging and ci ([1e389d1](https://github.com/thedandano/callback/commit/1e389d17de4e4f0bbbfcb048c8a85b0b749a4b53))
* keyword-match refinements, report decomposition, golden determinism test ([d6ba67a](https://github.com/thedandano/callback/commit/d6ba67aae0db6ecd322ced311534deb43edd5f45))
* PreferencesStore persistence for search preferences ([3a2d583](https://github.com/thedandano/callback/commit/3a2d58313073a20792cef6be0fb5e346d6215c9b))
* profile preferences wiring + init skill; de-PII job-search skills ([7cb7918](https://github.com/thedandano/callback/commit/7cb7918caaab6754f432e01aa546d8e5b34ca89f))
* **profile:** add ProfileCompiler with three-tier skill union and coverage lint ([42b830c](https://github.com/thedandano/callback/commit/42b830ca9ee3f1c1c1cee86af7d526247e46cbe0))
* **profile:** M5 WikiRenderer — experience pages and index ([9644480](https://github.com/thedandano/callback/commit/9644480d25ab4622d76a2a7edb90a32d59f07696))
* **profile:** M6 wire profile nodes to real stores ([0c956d1](https://github.com/thedandano/callback/commit/0c956d1141f4e34a59ed1b07e91e906d61bf65b3))
* **profile:** M6 wire profile nodes to real stores + update graph tests ([7162b7e](https://github.com/thedandano/callback/commit/7162b7e00424c5048a4bd5a382502669a78de8ab))
* **profile:** M7 rewrite profile MCP tools to use real graph + nodes ([93b3a94](https://github.com/thedandano/callback/commit/93b3a941db3fa4b403e0259e4396fb6bad61ed40))
* **profile:** M8 add compile_profile to graph interrupt_after ([642104b](https://github.com/thedandano/callback/commit/642104b511b49050723efc498b1391f368eb52d6))
* **profile:** M9 integration tests + smoke script update ([752598c](https://github.com/thedandano/callback/commit/752598cc3675fca9d8f400baea7dfbee8c4e00cd))
* rank project candidates for tailoring ([da74ecb](https://github.com/thedandano/callback/commit/da74ecbb34671abd6e5e086a802c66f399901f9b))
* rename pi-apply to callback for v1.0.0 ([db850ea](https://github.com/thedandano/callback/commit/db850ea9e8bfb9fa7eefbbb7766a43087ec2b67f))
* **render:** switch resume PDFs to HTML ([1952670](https://github.com/thedandano/callback/commit/19526702489ecb9690bdf0331c983c0f5b04f152))
* scoring redesign v2 — reweight to 55/15/10/10/10, years-only ExperienceFit ([2804146](https://github.com/thedandano/callback/commit/2804146f676907a480c07ff47e8b084c52902bf8))
* SearchPreferences domain model ([e8b8b1b](https://github.com/thedandano/callback/commit/e8b8b1bca9f0410f60dcc741c010b29b3169553f))
* SectionMap data model + WikiStore + get_wiki_pages tool (M1+M2) ([4b73663](https://github.com/thedandano/callback/commit/4b736637ed16ee8c5c272f1acf92e0e302af1032))
* **server:** browser check at startup + check_update MCP tool + update notification ([f7ad5ac](https://github.com/thedandano/callback/commit/f7ad5acbea92cc0790d0bb5943f2baffc69230ee))
* **server:** expose workflow diagnostics ([e55d61b](https://github.com/thedandano/callback/commit/e55d61bfb0123a729dd1f0505a2d2d186a9f5c78))
* **server:** remove resume_path from load_jd; add auto-discovery via registry ([89510d3](https://github.com/thedandano/callback/commit/89510d301b3ea4d62a26205922212c6b321b5afb))
* set/get_search_preferences MCP tools ([2b754ac](https://github.com/thedandano/callback/commit/2b754ac3bef3d04c98cc9b3bab56123475ffc9a0))
* use candidate-company naming for rendered resumes ([6256d40](https://github.com/thedandano/callback/commit/6256d406e7756e53cb949dd5f334d5d51e218ac7))
* wire holistic tailor end-to-end ([e8c7ac4](https://github.com/thedandano/callback/commit/e8c7ac4921a0670b4fdf4a99faf02918cbda8f09))


### Bug Fixes

* **cli:** setup-mcp writes absolute binary path so Claude can find the server ([1e77129](https://github.com/thedandano/callback/commit/1e77129f8e85f16f6bfc23356b51d7cfbcca7566))
* move inline imports to module-level; guard empty primary_skill ([2f0cc91](https://github.com/thedandano/callback/commit/2f0cc91134df1e3cd066adccf9775564bb8bb2c5))
* **profile:** stabilize resume parsing and onboarding ([bcfefcf](https://github.com/thedandano/callback/commit/bcfefcf5a00b03de4c42c4e87558c8f6cbcd5c05))
* **render:** bundle Inter font; eliminate system font scan on first call ([d717526](https://github.com/thedandano/callback/commit/d71752683f31c8da98bbfbc4e6b7375322c9fa71))
* **render:** tolerate browser test doubles ([0976633](https://github.com/thedandano/callback/commit/0976633eda32c0a997096d4057bde7f6ce7668b1))
* stop codex project log registration ([763d9ca](https://github.com/thedandano/callback/commit/763d9cafb50d6bf3bcc23d1550c0688c686f1c2b))
* **type:** fix Pyright errors in test_server_profile.py ([b1279cd](https://github.com/thedandano/callback/commit/b1279cdba6a6ff387f0217e5baf8965c0fce4867))


### Documentation

* add README with install, update, uninstall, and how-to-use ([22eafed](https://github.com/thedandano/callback/commit/22eafed30e106a59e13b687e77252f9c7576d696))
* clarify pi-apply architecture guidance ([7d6c698](https://github.com/thedandano/callback/commit/7d6c6982be7724db59d60062bc7c6650065ab786))
* cross-harness plugin packaging design + plan ([38aefba](https://github.com/thedandano/callback/commit/38aefba931e32dd4f2309f95d54ae9080937c0c6))
* mark Epic 2 complete, update dependency graph and next action ([129e569](https://github.com/thedandano/callback/commit/129e569bb16dfde124bcf23222b1bb7f3df2bb92))
* **onboard-profile:** clarify section grouping is job_title-driven ([c68bc88](https://github.com/thedandano/callback/commit/c68bc88c4342b4ee98bb18ffc5ec8530eefcb97b))
* post-rename coherence sweep ([365728d](https://github.com/thedandano/callback/commit/365728d1a03ea50bec94cce93a894a46c779c01f))
* reframe callback as standalone post go-apply deprecation ([6d94f78](https://github.com/thedandano/callback/commit/6d94f78985730ebb5d1f149ec62225eee297d84f))
* repoint CHANGELOG commit links to rewritten history ([3bd4ec9](https://github.com/thedandano/callback/commit/3bd4ec9ab695ef84c54b6602623acde8f5ae0b0e))
* retro for v1.0.0 rename and migration ([31e41fa](https://github.com/thedandano/callback/commit/31e41fad786dac72a8799e8e006860f36bf96cd9))
* search-preferences implementation plan ([fb506db](https://github.com/thedandano/callback/commit/fb506dbf1693b536600d6a03785aacb4056fd6d7))
* search-preferences subsystem design spec ([9d7c2b5](https://github.com/thedandano/callback/commit/9d7c2b5d71737b5e920337a626d3b2d8a15964c6))

## [1.0.1](https://github.com/thedandano/callback/compare/v1.0.0...v1.0.1) (2026-06-11)


### Documentation

* post-rename coherence sweep ([430424f](https://github.com/thedandano/callback/commit/365728d1a03ea50bec94cce93a894a46c779c01f))
* retro for v1.0.0 rename and migration ([fa7b1a3](https://github.com/thedandano/callback/commit/31e41fad786dac72a8799e8e006860f36bf96cd9))

## [1.0.0](https://github.com/thedandano/callback/compare/v0.5.0...v1.0.0) (2026-06-11)


### ⚠ BREAKING CHANGES

* CLI is now `callback`, env vars use the CALLBACK_ prefix, the import package is `callback`, and state lives under ~/.local/share/callback/.

### Features

* rename pi-apply to callback for v1.0.0 ([5807c84](https://github.com/thedandano/callback/commit/db850ea9e8bfb9fa7eefbbb7766a43087ec2b67f))

## [0.5.0](https://github.com/thedandano/callback/compare/v0.4.1...v0.5.0) (2026-06-11)


### Features

* add LangSmith observability with thread grouping and redacted I/O ([21e90b4](https://github.com/thedandano/callback/commit/297588d486eb16c709572ef5057f511e486eb6f3))

## [0.4.1](https://github.com/thedandano/callback/compare/v0.4.0...v0.4.1) (2026-05-21)


### Bug Fixes

* stop codex project log registration ([55f31d2](https://github.com/thedandano/callback/commit/763d9cafb50d6bf3bcc23d1550c0688c686f1c2b))

## [0.4.0](https://github.com/thedandano/callback/compare/v0.3.1...v0.4.0) (2026-05-21)


### Features

* add project-local callback logs ([1870e0d](https://github.com/thedandano/callback/commit/5ca23011451256dc95ed0dd30a9553d3bfe72704))
* rank project candidates for tailoring ([a1d1985](https://github.com/thedandano/callback/commit/da74ecbb34671abd6e5e086a802c66f399901f9b))

## [0.3.1](https://github.com/thedandano/callback/compare/v0.3.0...v0.3.1) (2026-05-21)


### Documentation

* clarify callback architecture guidance ([d4c0af7](https://github.com/thedandano/callback/commit/7d6c6982be7724db59d60062bc7c6650065ab786))

## [0.3.0](https://github.com/thedandano/callback/compare/v0.2.0...v0.3.0) (2026-05-18)


### Features

* **cli:** add install-browsers, uninstall (--purge), and update commands ([881a45e](https://github.com/thedandano/callback/commit/ceccae0473282dbcb918a46514d98936743ae400))
* **extractor,profile:** improve PDF extraction and feed resume skills into compiler ([88f7712](https://github.com/thedandano/callback/commit/56b1151defd376dd31f6d7cc3f8be44000976c22))
* **render:** switch resume PDFs to HTML ([326b714](https://github.com/thedandano/callback/commit/19526702489ecb9690bdf0331c983c0f5b04f152))
* **server:** browser check at startup + check_update MCP tool + update notification ([fb4e3cf](https://github.com/thedandano/callback/commit/f7ad5acbea92cc0790d0bb5943f2baffc69230ee))
* **server:** expose workflow diagnostics ([1e30785](https://github.com/thedandano/callback/commit/e55d61bfb0123a729dd1f0505a2d2d186a9f5c78))
* **server:** remove resume_path from load_jd; add auto-discovery via registry ([34e1698](https://github.com/thedandano/callback/commit/89510d301b3ea4d62a26205922212c6b321b5afb))
* use candidate-company naming for rendered resumes ([b1cf280](https://github.com/thedandano/callback/commit/6256d406e7756e53cb949dd5f334d5d51e218ac7))


### Bug Fixes

* **cli:** setup-mcp writes absolute binary path so Claude can find the server ([bfa0f76](https://github.com/thedandano/callback/commit/1e77129f8e85f16f6bfc23356b51d7cfbcca7566))
* **profile:** stabilize resume parsing and onboarding ([d6895da](https://github.com/thedandano/callback/commit/bcfefcf5a00b03de4c42c4e87558c8f6cbcd5c05))
* **render:** bundle Inter font; eliminate system font scan on first call ([a8a8ff9](https://github.com/thedandano/callback/commit/d71752683f31c8da98bbfbc4e6b7375322c9fa71))
* **render:** tolerate browser test doubles ([70f2d3c](https://github.com/thedandano/callback/commit/0976633eda32c0a997096d4057bde7f6ce7668b1))


### Documentation

* add README with install, update, uninstall, and how-to-use ([db1f8a2](https://github.com/thedandano/callback/commit/22eafed30e106a59e13b687e77252f9c7576d696))

## [0.2.0](https://github.com/thedandano/callback/compare/v0.1.0...v0.2.0) (2026-05-06)


### Features

* add before/after scores to report, surface finalized_at in state ([1a67776](https://github.com/thedandano/callback/commit/150dd28ee2cdb0ead1a7039f4c11e7b8182a7296))
* **epic3-m1:** deps + models (CreatedStory, CompiledProfile, OrphanedSkill) ([75c7f9e](https://github.com/thedandano/callback/commit/f4eb5d834f4d56021376a9fb57ea3eae00628bdf))
* **epic3-m2:** resume repository (save, get, list — XDG-aware) ([ad3d81e](https://github.com/thedandano/callback/commit/622898f428353a7deef003d15644bdd08b85082c))
* **epic3-m3:** accomplishments repository (AccomplishmentsStore, atomic JSON) ([f0f989d](https://github.com/thedandano/callback/commit/0477e75529a9e81dd4b89b26efac972d61a5b00a))
* extract_sections — SectionMap output from resume text (M3) ([40b5e32](https://github.com/thedandano/callback/commit/2a72bcb47522f3f64078deefcd16242740da1872))
* implement epic 1 packaging and ci ([18b7c22](https://github.com/thedandano/callback/commit/1e389d17de4e4f0bbbfcb048c8a85b0b749a4b53))
* **profile:** add ProfileCompiler with three-tier skill union and coverage lint ([fab873c](https://github.com/thedandano/callback/commit/42b830ca9ee3f1c1c1cee86af7d526247e46cbe0))
* **profile:** M5 WikiRenderer — experience pages and index ([8005547](https://github.com/thedandano/callback/commit/9644480d25ab4622d76a2a7edb90a32d59f07696))
* **profile:** M6 wire profile nodes to real stores ([05b015d](https://github.com/thedandano/callback/commit/0c956d1141f4e34a59ed1b07e91e906d61bf65b3))
* **profile:** M6 wire profile nodes to real stores + update graph tests ([045c680](https://github.com/thedandano/callback/commit/7162b7e00424c5048a4bd5a382502669a78de8ab))
* **profile:** M7 rewrite profile MCP tools to use real graph + nodes ([d255bf0](https://github.com/thedandano/callback/commit/93b3a941db3fa4b403e0259e4396fb6bad61ed40))
* **profile:** M8 add compile_profile to graph interrupt_after ([ef8c414](https://github.com/thedandano/callback/commit/642104b511b49050723efc498b1391f368eb52d6))
* **profile:** M9 integration tests + smoke script update ([99a8c29](https://github.com/thedandano/callback/commit/752598cc3675fca9d8f400baea7dfbee8c4e00cd))
* SectionMap data model + WikiStore + get_wiki_pages tool (M1+M2) ([2cf739c](https://github.com/thedandano/callback/commit/4b736637ed16ee8c5c272f1acf92e0e302af1032))
* wire holistic tailor end-to-end ([303f464](https://github.com/thedandano/callback/commit/e8c7ac4921a0670b4fdf4a99faf02918cbda8f09))


### Bug Fixes

* move inline imports to module-level; guard empty primary_skill ([95761b5](https://github.com/thedandano/callback/commit/2f0cc91134df1e3cd066adccf9775564bb8bb2c5))
* **type:** fix Pyright errors in test_server_profile.py ([be4b53a](https://github.com/thedandano/callback/commit/b1279cdba6a6ff387f0217e5baf8965c0fce4867))


### Documentation

* mark Epic 2 complete, update dependency graph and next action ([1bf5832](https://github.com/thedandano/callback/commit/129e569bb16dfde124bcf23222b1bb7f3df2bb92))

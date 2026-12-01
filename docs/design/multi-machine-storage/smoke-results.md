# Smoke results: multi-machine storage (M7, task 7.4)

Run on 2026-11-30 from branch `docs/storage-m7` (main at b07b1f3). Every run used scratch folders
for `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME`. Nothing touched the real
`~/.config/callback` or `~/.local/share/callback`.

## Script changes needed to run in remote mode

Both scripts had gaps. Both are fixed in the same branch (scripts only, no product code).

- `scripts/smoke_apply.py` seeded the profile through `WikiStore` and `save_resume`, and read the
  score delta with a raw `ledger.connect()` query. Those only reach the local files and the local
  `ledger.db`, so in remote mode the tools could not find the resume. The script now seeds through
  `get_storage().profile` and checks the score with `get_storage().ledger.find_job`. The check is
  now "score_after is higher than score_before" (it used `scores.delta.keyword_match > 0`).
- `scripts/smoke_profile.py` asserted the old `create_story` reply (`next_action ==
  "compile_profile"`, `needs_compile` true). `create_story` has recompiled in the same call for
  a while, so the script already failed on `main` in local mode. It now asserts `needs_compile` is
  false and that `compiled_profile` is in the reply.
- `smoke_profile.py` does not make its own data folder (unlike `smoke_apply.py`), so the
  `XDG_*` variables must be set when you run it; the guard now enforces this.
- The first remote run used database `callback`, which the guard now rejects. It was rerun with
  database `callback_smoke` (`CREATE DATABASE callback_smoke`), bucket `callback-smoke` and the
  guard flags: both pass.

## Guard: scratch storage only

Both scripts replace the registered resume and write test rows (in remote mode, into the
database and bucket). They now refuse to run unless all of this holds (`scripts/_smoke_guard.py`):

- `--scratch` is passed (or `CALLBACK_SMOKE_SCRATCH=1` is set).
- `XDG_CONFIG_HOME`, `XDG_DATA_HOME` and `XDG_STATE_HOME` are set and are not the defaults.
- In remote mode, the database name contains `smoke` or `test` (a test blob prefix alone is not enough).

Otherwise they print what is wrong and exit 2. The run below uses `--scratch` on both scripts.
Checked: without the flag and XDG variables both refuse; remote mode with database `prod` refuses, even with prefix `test`.

## Local mode

```bash
export XDG_CONFIG_HOME=<scratch>/local/cfg XDG_DATA_HOME=<scratch>/local/data XDG_STATE_HOME=<scratch>/local/state
uv run python scripts/smoke_apply.py --scratch     # exit 0, "SMOKE OK: apply handoff tools executed ..."
uv run python scripts/smoke_profile.py --scratch   # exit 0, "SMOKE OK: profile tools executed end-to-end"
```

## Remote mode (Postgres 17 + MinIO)

```bash
docker compose -p m7 -f docker/storage.yml up -d --wait
```

Settings came from environment variables, not from the user's settings file:

```bash
export XDG_CONFIG_HOME=<scratch>/remote/cfg XDG_DATA_HOME=<scratch>/remote/data XDG_STATE_HOME=<scratch>/remote/state
export CALLBACK_DATABASE_URL=postgresql://callback:callback-dev-only@127.0.0.1:5432/callback
export CALLBACK_BLOB_BUCKET=callback-smoke CALLBACK_BLOB_PREFIX=callback
export CALLBACK_S3_ENDPOINT=http://127.0.0.1:9000
export CALLBACK_S3_ACCESS_KEY_ID=callback-dev-only CALLBACK_S3_SECRET_ACCESS_KEY=callback-dev-only
```

1. The bucket must exist first. callback never creates it. Created with boto3:
   `boto3.client("s3", endpoint_url=...).create_bucket(Bucket="callback-smoke")`.
2. `callback migrate --to remote --yes` on a fresh machine fails with "your local data is not
   migrated yet; run `callback migrate` first". That is the designed order. So:
   `callback migrate --yes` (local schema, nothing to copy), then
   `callback migrate --to remote --yes` (creates the schema in Postgres, writes a backup, sets
   `CALLBACK_STORAGE=remote` in `env.json`, mode 0600). Reported `schema_revision: 0002`.
3. With `CALLBACK_STORAGE=remote`:

```bash
uv run python scripts/smoke_apply.py --scratch     # exit 0, SMOKE OK
uv run python scripts/smoke_profile.py --scratch   # exit 0, SMOKE OK
```

4. Checked the data really went remote: Postgres held 1 job, 1 run, 5 `profile_page` rows,
   1 `profile_doc` and 1 `resume`; the bucket held
   `callback/applications/2026-11-30/exampleco-python-engineer/Jane_Doe_Exampleco_Resume.pdf` and
   `callback/resumes/primary.txt`.

Teardown: `docker compose -p m7 -f docker/storage.yml down -v` (volumes and network removed).

## Summary

| Script | Local | Remote |
|---|---|---|
| `smoke_apply.py` | pass | pass |
| `smoke_profile.py` | pass | pass |

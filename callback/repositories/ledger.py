"""Global application ledger: jobs, tailoring runs, and status events, in SQL.

Every function takes a SQLAlchemy `Connection` and is written in SQLAlchemy Core, so the same
code runs on SQLite (`ledger_schema.connect`) and Postgres. Text matching that SQLite did with a
custom `norm_text` function, JSON totals and timestamp ordering happen in Python, so no query
depends on a dialect's string, JSON or date functions. Status events are append-only: a repeat of
the same event is ignored, never rewritten.

ponytail: lookups by company, title or status prefix, and the exports, read the whole table and
filter in Python. Fine for one person's ledger; push the filter into SQL if it ever holds
hundreds of thousands of rows.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import (
    Column,
    Connection,
    Row,
    Table,
    delete,
    exists,
    func,
    inspect,
    null,
    or_,
    select,
    update,
)
from sqlalchemy.dialects import postgresql, sqlite

from callback.models.ledger import JobFields, JobNameMatch, RecordedPdf, RunRecord, StatusUpdate
from callback.repositories.ledger_keys import (
    canonical_timestamp,
    clean_salary,
    clean_url,
    earlier_timestamp,
    job_key,
    norm_text,
    normalize_url,
    optional_text,
)
from callback.repositories.ledger_schema import connect, jobs, runs, status_events

__all__ = ["connect"]  # `ledger.connect` stays the way to open the local SQLite ledger.

_log = logging.getLogger(__name__)

_JOB_FILL_COLUMNS = ("url", "company", "title", "salary_range")
_RUN_COLUMNS = (
    "job_key",
    "finalized_at",
    "jd_text",
    "keywords",
    "tailored_resume_text",
    "pdf_path",
    "pdf_key",
    "render_page_count",
    "render_warnings",
    "scores",
    "uncovered_skills",
    "outcome",
)


class AmbiguousJobMatchError(Exception):
    """More than one job shares the company and title; the caller must pass a job_key."""

    def __init__(self, candidates: tuple[str, ...]):
        self.candidates = candidates
        super().__init__(f"ambiguous company+title match: {candidates}")


class UnknownJobError(Exception):
    """A status named a job_key that is not in the ledger."""

    def __init__(self, job_key: str):
        self.job_key = job_key
        super().__init__(f"no job with job_key: {job_key!r}")


def _has_pdf_key(conn: Connection) -> bool:
    """True once revision 0002 added `runs.pdf_key`; a ledger that never migrated lacks it."""
    return any(column["name"] == "pdf_key" for column in inspect(conn).get_columns("runs"))


def _pdf_key_column(conn: Connection) -> Column | Any:
    """`runs.pdf_key`, or a NULL of that name when the ledger has not migrated."""
    return runs.c.pdf_key if _has_pdf_key(conn) else null().label("pdf_key")


def _storable(conn: Connection, values: dict[str, object]) -> dict[str, object]:
    """The run values this ledger can hold: `pdf_key` goes only where the column exists."""
    if _has_pdf_key(conn):
        return values
    rest = {name: value for name, value in values.items() if name != "pdf_key"}
    if values.get("pdf_key") is not None:
        _log.info(
            json.dumps(
                {
                    "event": "ledger_pdf_key_not_stored",
                    "session_id": values["session_id"],
                    "reason": "runs.pdf_key does not exist until `callback migrate` runs",
                    "pdf_key": values["pdf_key"],
                }
            )
        )
    return rest


def _insert(conn: Connection, table: Table) -> Any:
    """The dialect's INSERT, which alone offers `ON CONFLICT` and `excluded`."""
    return (postgresql.insert if conn.dialect.name == "postgresql" else sqlite.insert)(table)


@contextmanager
def _write(conn: Connection) -> Iterator[None]:
    """One write transaction. SQLite takes its write lock up front (`BEGIN IMMEDIATE`), so two
    callback processes queue instead of failing on a lock upgrade; Postgres uses its default.

    Anything the caller left pending, including a read's implicit transaction, is committed first.
    """
    if conn.in_transaction():
        conn.commit()
    with conn.begin():
        if conn.dialect.name == "sqlite":
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        yield


def _lock_session(conn: Connection, session_id: str) -> None:
    """Serialize writers of one session id on Postgres; SQLite's `_write` lock already does."""
    if conn.dialect.name == "postgresql":
        conn.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(session_id, 0))))


def _first(current: str | None, fallback: str | None) -> str | None:
    """`COALESCE(NULLIF(current, ''), fallback)`: a blank value is filled."""
    return current if current else fallback


def _upsert_job(
    conn: Connection,
    *,
    url: str | None,
    company: str | None,
    title: str | None,
    seen_at: str,
    salary_range: str | None,
    jd_text: str | None = None,
    key: str | None = None,
) -> str:
    """Insert or merge a job row without committing; callers own the transaction.

    `key` overrides the computed job key; the run recorders use it to attach to an existing job.
    Blank text and salary placeholders are stored as NULL so a later call can fill them. An
    existing job keeps its non-blank fields and the earlier first_seen.
    """
    company = optional_text(company)
    title = optional_text(title)
    salary_range = clean_salary(salary_range) or None
    key = key or job_key(url, company, title, jd_text)
    seen = canonical_timestamp(seen_at)
    stored = conn.execute(select(jobs.c.first_seen).where(jobs.c.job_key == key)).scalar()
    statement = _insert(conn, jobs).values(
        job_key=key,
        url=clean_url(url),
        company=company,
        title=title,
        salary_range=salary_range,
        first_seen=seen,
    )
    fills = {
        name: func.coalesce(func.nullif(jobs.c[name], ""), statement.excluded[name])
        for name in _JOB_FILL_COLUMNS
    }
    first_seen = seen if stored is None else earlier_timestamp(stored, seen)
    conn.execute(
        statement.on_conflict_do_update(
            index_elements=[jobs.c.job_key], set_={**fills, "first_seen": first_seen}
        )
    )
    return key


def upsert_job(
    conn: Connection,
    *,
    url: str | None,
    company: str | None,
    title: str | None,
    seen_at: str,
    salary_range: str | None = None,
    jd_text: str | None = None,
) -> str:
    with _write(conn):
        return _upsert_job(
            conn,
            url=url,
            company=company,
            title=title,
            seen_at=seen_at,
            salary_range=salary_range,
            jd_text=jd_text,
        )


def fill_job(
    conn: Connection, key: str, *, url: str | None, salary_range: str | None, seen_at: str
) -> None:
    """Fill a job's empty url and salary range, and pull first_seen earlier when `seen_at` is."""
    seen = canonical_timestamp(seen_at)
    with _write(conn):
        stored = conn.execute(select(jobs.c.first_seen).where(jobs.c.job_key == key)).scalar()
        conn.execute(
            update(jobs)
            .where(jobs.c.job_key == key)
            .values(
                salary_range=func.coalesce(
                    func.nullif(jobs.c.salary_range, ""), clean_salary(salary_range)
                ),
                url=func.coalesce(func.nullif(jobs.c.url, ""), normalize_url(url) if url else None),
                first_seen=seen if stored is None else earlier_timestamp(stored, seen),
            )
        )


def _json_or_null(value: object) -> str | None:
    return None if value is None else json.dumps(value)


def _run_values(run: RunRecord, key: str) -> dict[str, object]:
    """The `runs` row for a run. Serializing here makes bad data fail before any write."""
    return {
        "session_id": run.session_id,
        "job_key": key,
        "finalized_at": canonical_timestamp(run.timestamp),
        "jd_text": run.jd_text,
        "keywords": _json_or_null(run.keywords),
        "tailored_resume_text": run.tailored_resume_text,
        "pdf_path": run.pdf_path,
        "pdf_key": run.pdf_key,
        "render_page_count": run.render_page_count,
        "render_warnings": json.dumps(run.render_warnings),
        "scores": json.dumps(run.scores),
        "uncovered_skills": json.dumps(run.uncovered_skills),
        "outcome": json.dumps(run.outcome),
    }


def record_run(conn: Connection, run: RunRecord) -> None:
    """Save a run and its job in one transaction.

    A session already recorded keeps its job on a retry; the retry's metadata only fills that
    job's empty fields.
    """
    _run_values(run, "")  # Serialize first so bad data fails before anything is written.
    with _write(conn):
        key = _upsert_run_job(conn, run)
        values = _storable(conn, _run_values(run, key))
        statement = _insert(conn, runs).values(**values)
        conn.execute(
            statement.on_conflict_do_update(
                index_elements=[runs.c.session_id],
                set_={name: statement.excluded[name] for name in _RUN_COLUMNS if name in values},
            )
        )


def record_imported_run_if_absent(conn: Connection, run: RunRecord) -> bool:
    """Insert an imported run once without changing a live run with the same session id.

    The check and the insert share one transaction, and a run that exists leaves its job alone.
    """
    _run_values(run, "")
    with _write(conn):
        _lock_session(conn, run.session_id)
        if _run_exists(conn, run.session_id):
            return False
        key = _upsert_run_job(conn, run)
        statement = _insert(conn, runs).values(**_storable(conn, _run_values(run, key)))
        inserted = statement.on_conflict_do_nothing(index_elements=[runs.c.session_id])
        return conn.execute(inserted.returning(runs.c.session_id)).first() is not None


def _upsert_run_job(conn: Connection, run: RunRecord) -> str:
    """Upsert the run's job.

    A session already in `runs` stays on its job (a retry). An existing URL-keyed job wins over
    a same-name pasted job so scores stay with that URL's history. Otherwise a new run with no
    URL may join the one same-name job that has no runs; a new run with a URL joins a pasted job
    carrying it (or a URL-less same-name job).
    """
    existing = conn.execute(
        select(runs.c.job_key).where(runs.c.session_id == run.session_id)
    ).scalar()
    if existing:
        key = existing
    else:
        cleaned = clean_url(run.jd_url)
        key = cleaned if cleaned and job_exists(conn, cleaned) else None
        if key is None:
            key = _same_name_job_key(conn, run)
        if key is None and cleaned:
            key = _pasted_job_with_url(conn, cleaned)
    return _upsert_job(
        conn,
        url=run.jd_url,
        company=run.company,
        title=run.title,
        seen_at=run.timestamp,
        salary_range=_salary_range(run.keywords),
        jd_text=run.jd_text,
        key=key,
    )


def _same_name_job_key(conn: Connection, run: RunRecord) -> str | None:
    """Key of the one same-name job a run belongs to (scan-then-tailor), else None.

    Joins when company and title match exactly one job that has no other runs. A run with a
    URL still joins when that job's stored URL is empty or already the same URL, so Applied on
    a pasted row and the later finalize score stay on one job. A same-name job with a different
    URL is left alone. A job that already has runs may be a different posting, so the run keeps
    its own key and the possible twin is logged.
    """
    if not (run.company and run.title):
        return None
    cleaned = clean_url(run.jd_url)
    match = job_key_by_name(conn, run.company, run.title)
    own = job_key(cleaned, run.company, run.title, run.jd_text)
    if len(match.candidates) > 1:
        _log.warning(
            json.dumps(
                {
                    "event": "ledger_ambiguous_name_match",
                    "session_id": run.session_id,
                    "candidate_job_keys": list(match.candidates),
                    "action": "created_new_pasted_job",
                }
            )
        )
        return None
    if match.job_key is None or match.job_key == own:
        return None
    if cleaned and not _url_compatible(conn, match.job_key, cleaned):
        return None
    other_runs = conn.execute(
        select(1).where(runs.c.job_key == match.job_key, runs.c.session_id != run.session_id)
    ).first()
    if other_runs is None:
        _log.warning(
            json.dumps(
                {
                    "event": "ledger_run_name_match",
                    "session_id": run.session_id,
                    "job_key": match.job_key,
                }
            )
        )
        return match.job_key
    _log.warning(
        json.dumps(
            {"event": "ledger_possible_twin_job", "matched_key": match.job_key, "own_key": own}
        )
    )
    return None


def _url_compatible(conn: Connection, job_key: str, cleaned_url: str) -> bool:
    """True when the job has no URL yet, or already stores this cleaned URL."""
    row = conn.execute(select(jobs.c.url).where(jobs.c.job_key == job_key)).first()
    stored = clean_url(row[0]) if row else None
    return stored is None or stored == cleaned_url


def _run_exists(conn: Connection, session_id: str) -> bool:
    return conn.execute(select(1).where(runs.c.session_id == session_id)).first() is not None


def job_key_by_name(conn: Connection, company: str, title: str) -> JobNameMatch:
    """The same-name job key, plus all candidates when several jobs match.

    Names match ignoring case and spacing (`norm_text`), compared in Python.
    """
    wanted = (norm_text(company), norm_text(title))
    rows = conn.execute(select(jobs.c.job_key, jobs.c.company, jobs.c.title)).all()
    # Sorted in Python (code-point order): a SQL ORDER BY follows the database collation.
    matches = sorted(
        key
        for key, name, role in rows
        if name is not None and role is not None and (norm_text(name), norm_text(role)) == wanted
    )
    return JobNameMatch(matches[0] if len(matches) == 1 else None, tuple(matches))


def _salary_range(keywords: dict | None) -> str | None:
    minimum = _text_or_number_field(keywords, "pay_range_min")
    maximum = _text_or_number_field(keywords, "pay_range_max")
    if minimum and maximum:
        return f"{minimum}-{maximum}"
    return minimum or maximum


def _text_or_number_field(keywords: dict | None, name: str) -> str | None:
    value = (keywords or {}).get(name)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, int | float) and not isinstance(value, bool):
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return str(value)
    return None


def _insert_status(
    conn: Connection,
    *,
    job_key: str,
    status: str,
    recorded_at: str,
    note: str | None,
    source: str,
) -> bool:
    """Append a status event without committing; callers own the transaction."""
    statement = (
        _insert(conn, status_events)
        .values(
            job_key=job_key,
            status=status,
            recorded_at=canonical_timestamp(recorded_at),
            note=note,
            source=source,
        )
        .on_conflict_do_nothing()
        .returning(status_events.c.id)
    )
    # RETURNING, not rowcount: Postgres reports no rowcount for an INSERT that returns the new id.
    return conn.execute(statement).first() is not None


def add_status(
    conn: Connection,
    *,
    job_key: str,
    status: str,
    recorded_at: str,
    note: str | None,
    source: str,
) -> bool:
    """Append a status event. Returns True if a new row was added, False for an exact repeat."""
    with _write(conn):
        return _insert_status(
            conn,
            job_key=job_key,
            status=status,
            recorded_at=recorded_at,
            note=note,
            source=source,
        )


def _existing_job_key(conn: Connection, update: StatusUpdate) -> str | None:
    """The job a status names: its job_key, a pasted job given this URL, or a name match.

    An existing URL-keyed job wins over a same-name pasted job so Applied does not attach the
    URL to the pasted row and hide the URL job's history. Otherwise a URL plus company/title
    reuses the unique same-name job when that job has no URL or already stores this URL.
    Raises AmbiguousJobMatchError when several same-name jobs exist on a name-only write.
    """
    if update.job_key:
        return update.job_key
    cleaned = clean_url(update.url)
    company, title = optional_text(update.company), optional_text(update.title)
    if cleaned:
        if job_exists(conn, cleaned):
            return cleaned
        if key := _pasted_job_with_url(conn, cleaned):
            return key
        if company and title:
            return _unique_name_job(conn, company, title, cleaned)
        return None
    if not (company and title):
        return None
    return _unique_name_job(conn, company, title, cleaned_url=None)


def _unique_name_job(
    conn: Connection, company: str, title: str, cleaned_url: str | None
) -> str | None:
    """The one same-name job, optionally requiring its URL to be empty or cleaned_url.

    Name-only writes raise AmbiguousJobMatchError when several jobs share the name. A URL write
    with several same-name jobs returns None so a new URL-keyed row is created instead.
    """
    match = job_key_by_name(conn, company, title)
    if len(match.candidates) > 1:
        if cleaned_url is not None:
            return None
        raise AmbiguousJobMatchError(match.candidates)
    if match.job_key is None:
        return None
    if cleaned_url is not None and not _url_compatible(conn, match.job_key, cleaned_url):
        return None
    return match.job_key


def job_key_for_stored_url(conn: Connection, url: str) -> str | None:
    """The newest job whose stored URL is `url` (a pasted: job later given a URL), if any."""
    rows = conn.execute(select(jobs.c.job_key, jobs.c.first_seen).where(jobs.c.url == url)).all()
    return max(rows, key=lambda row: row.first_seen).job_key if rows else None


def _pasted_job_with_url(conn: Connection, url: str) -> str | None:
    """A company + title job that was later given this URL (its key stays pasted:), if any."""
    if job_exists(conn, url):
        return None
    return job_key_for_stored_url(conn, url)


def _absorb_url_job(conn: Connection, key: str, url_key: str) -> None:
    """Fold the URL-keyed job `url_key` into `key`: fill gaps, move events and runs, delete it."""
    both = {
        row.job_key: row
        for row in conn.execute(select(jobs).where(jobs.c.job_key.in_([key, url_key])))
    }
    target, source = both[key], both[url_key]
    first_seen = (
        source.first_seen
        if target.first_seen == ""
        else min(target.first_seen, source.first_seen or target.first_seen)
    )
    conn.execute(
        update(jobs)
        .where(jobs.c.job_key == key)
        .values(
            company=_first(target.company, source.company),
            title=_first(target.title, source.title),
            salary_range=_first(target.salary_range, source.salary_range),
            first_seen=first_seen,
        )
    )
    twin = status_events.alias("twin")
    already_there = exists().where(
        twin.c.job_key == key,
        twin.c.status == status_events.c.status,
        twin.c.recorded_at == status_events.c.recorded_at,
        twin.c.source == status_events.c.source,
        func.coalesce(twin.c.note, "") == func.coalesce(status_events.c.note, ""),
    )
    conn.execute(
        update(status_events)
        .where(status_events.c.job_key == url_key, ~already_there)
        .values(job_key=key)
    )
    # Leftovers are exact duplicates under the identity index.
    conn.execute(delete(status_events).where(status_events.c.job_key == url_key))
    conn.execute(update(runs).where(runs.c.job_key == url_key).values(job_key=key))
    conn.execute(delete(jobs).where(jobs.c.job_key == url_key))


def _merge_url_job(conn: Connection, update: StatusUpdate, key: str) -> None:
    """With a job_key and a URL, absorb the URL-keyed job when it is the same posting."""
    cleaned_url = clean_url(update.url)
    if not (update.job_key and cleaned_url):
        return
    url_key = job_key(cleaned_url, None, None)
    if url_key == key or not job_exists(conn, url_key):
        return
    target = conn.execute(select(jobs.c.url).where(jobs.c.job_key == key)).first()
    if target is None:
        return
    stored_url = clean_url(target[0])
    if stored_url is None or stored_url == cleaned_url:
        _absorb_url_job(conn, key, url_key)


def _fill_job_from_update(conn: Connection, update_: StatusUpdate, key: str) -> None:
    values = {
        "url": clean_url(update_.url),
        "company": optional_text(update_.company),
        "title": optional_text(update_.title),
        "salary_range": clean_salary(update_.salary_range) or None,
    }
    conn.execute(
        update(jobs)
        .where(jobs.c.job_key == key)
        .values(
            {
                name: func.coalesce(func.nullif(jobs.c[name], ""), value)
                for name, value in values.items()
            }
        )
    )


def record_status(conn: Connection, update: StatusUpdate) -> bool:
    """Write the job and its status event in one transaction; True if the event is new.

    With a job_key, the job must exist; URL, company, title, and salary_range only fill empty
    fields. With no URL, an existing job with the same company and title (ignoring case and
    spacing) is reused.
    Otherwise the job is created or merged from url / company + title. A job_key that is not in
    the ledger raises UnknownJobError before anything is written.
    """
    with _write(conn):
        if update.job_key and not job_exists(conn, update.job_key):
            raise UnknownJobError(update.job_key)
        if key := _existing_job_key(conn, update):
            _merge_url_job(conn, update, key)
            _fill_job_from_update(conn, update, key)
        else:
            key = _upsert_job(
                conn,
                url=update.url,
                company=update.company,
                title=update.title,
                seen_at=update.recorded_at,
                salary_range=update.salary_range,
            )
        return _insert_status(
            conn,
            job_key=key,
            status=update.status,
            recorded_at=update.recorded_at,
            note=update.note,
            source=update.source,
        )


EXPORT_COLUMNS = [
    "Company",
    "Title",
    "URL",
    "Salary range",
    "Status",
    "Status date",
    "Notes",
    "Score before",
    "Score after",
    "Resume PDF",
]
EVENT_COLUMNS = ["Date", "Company", "Title", "URL", "Status", "Notes", "Source"]
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r", "\n")
# Statuses that prove a submission, compared on `norm_text` (casefolded, spacing collapsed).
_SUBMISSION_PREFIXES = ("applied", "already applied", "interview", "rejected", "offer")
_EDD_STATUS_PREFIXES = ("applied", "already applied")
_NOT_REPORTABLE_SEGMENT = "|not reportable|"
# Legacy EDD work-search contacts are applications whatever the outcome (ledger_import's
# CONTACTS_SOURCE and NOT_REPORTABLE_PREFIX; importing them here would be a cycle).
_LEGACY_CONTACTS_SOURCE = "contacts-import"
_LEGACY_NOT_REPORTABLE = "not reportable"
_FIND_KEYS = [
    "company",
    "title",
    "url",
    "status",
    "ever_applied",
    "status_date",
    "job_key",
    "score_before",
    "score_after",
    "pdf_key",
]
_COMPANY_JOB_KEYS = ("job_key", "url", "title", "status", "status_date", "ever_applied")
_COMPANY_JOBS_LIMIT = 20


def spreadsheet_safe(row: dict) -> dict:
    """Prefix text that a spreadsheet would run as a formula with ', so postings can't inject.

    Leading spaces and non-breaking spaces are stripped before the check, so ` =1+1` is
    defused; tab/CR/LF prefixes stay as formula starts on the original value.
    """
    out = {}
    for name, value in row.items():
        if not isinstance(value, str):
            out[name] = value
            continue
        stripped = value.lstrip(" \xa0")
        out[name] = f"'{stripped}" if stripped.startswith(_FORMULA_STARTS) else value
    return out


def _status_prefix(status_prefix: str | None) -> str | None:
    """A status prefix with outer spaces trimmed, or None for no filter."""
    return (status_prefix or "").strip() or None


def _event_matches(status: str, recorded_at: str, prefix: str | None, since: str | None) -> bool:
    """Unicode case-insensitive status prefix (wildcards literal) and `recorded_at >= since`."""
    if prefix is not None and not norm_text(status).startswith(norm_text(prefix)):
        return False
    return since is None or recorded_at >= since


def _newest_first(events: list[Row]) -> list[Row]:
    return sorted(events, key=lambda event: (event.recorded_at, event.id), reverse=True)


def _score_total(scores_text: str | None, stage: str) -> object:
    """`scores.<stage>.total` from a run's stored JSON, or None when it is missing."""
    if scores_text is None:
        return None
    try:
        scores = json.loads(scores_text)
    except ValueError as exc:
        _log.warning(json.dumps({"event": "ledger_scores_unreadable", "error": str(exc)}))
        return None
    section = scores.get(stage) if isinstance(scores, dict) else None
    return section.get("total") if isinstance(section, dict) else None


def _latest_runs(conn: Connection, keys: list[str] | None = None) -> dict[str, Row]:
    """The newest run of each job (finalized_at, then session_id)."""
    query = select(
        runs.c.job_key,
        runs.c.session_id,
        runs.c.finalized_at,
        runs.c.scores,
        runs.c.pdf_path,
        _pdf_key_column(conn),
    )
    if keys is not None:
        query = query.where(runs.c.job_key.in_(keys))
    latest: dict[str, Row] = {}
    for run in conn.execute(query):
        best = latest.get(run.job_key)
        if best is None or (run.finalized_at, run.session_id) > (
            best.finalized_at,
            best.session_id,
        ):
            latest[run.job_key] = run
    return latest


def _events_by_job(conn: Connection, keys: list[str] | None = None) -> dict[str, list[Row]]:
    query = select(status_events)
    if keys is not None:
        query = query.where(status_events.c.job_key.in_(keys))
    grouped: dict[str, list[Row]] = {}
    for event in conn.execute(query):
        grouped.setdefault(event.job_key, []).append(event)
    return grouped


def _proves_submission(event: Row) -> bool:
    if norm_text(event.status).startswith(_SUBMISSION_PREFIXES):
        return True
    return event.source == _LEGACY_CONTACTS_SOURCE and not (event.note or "").casefold().startswith(
        _LEGACY_NOT_REPORTABLE
    )


def export_rows(
    conn: Connection, *, status_prefix: str | None = None, since: str | None = None
) -> list[dict]:
    """One row per job: its latest status and its latest run's scores.

    status_prefix and since match ANY status event of the job (so a job once 'Applied' still
    shows after it is 'Rejected'); the row shows the latest status. status_prefix matches the
    start of the status text (Unicode case-insensitive, wildcards taken literally; empty means no
    filter), so 'Applied' also matches 'Applied - confirmed'. since compares
    as text, so pass YYYY-MM-DD.
    """
    prefix = _status_prefix(status_prefix)
    events = _events_by_job(conn)
    latest_runs = _latest_runs(conn)
    rows = []
    for job in sorted(conn.execute(select(jobs)), key=lambda job: job.job_key):
        job_events = events.get(job.job_key, [])
        filtered = prefix or since
        if filtered and not any(
            _event_matches(e.status, e.recorded_at, prefix, since) for e in job_events
        ):
            continue
        rows.append(
            _job_export_row(job, _newest_first(job_events)[:1], latest_runs.get(job.job_key))
        )
    # Newest status first, jobs with no status last; the job_key order above breaks ties.
    rows.sort(
        key=lambda row: (row["Status date"] is not None, row["Status date"] or ""), reverse=True
    )
    return rows


def _job_export_row(job: Row, latest: list[Row], run: Row | None) -> dict:
    status = latest[0] if latest else None
    return {
        "Company": job.company,
        "Title": job.title,
        "URL": job.url,
        "Salary range": job.salary_range,
        "Status": status.status if status else None,
        "Status date": status.recorded_at if status else None,
        "Notes": status.note if status else None,
        "Score before": _score_total(run.scores, "initial") if run else None,
        "Score after": _score_total(run.scores, "final") if run else None,
        "Resume PDF": run.pdf_path if run else None,
    }


def _is_edd_event(status: str, note: str | None) -> bool:
    """A contact note, or an application or its confirmation, unless marked `Not reportable`.

    The marker is an exact `|`-separated segment of the note, leading or in the middle.
    """
    folded_note, folded_status = norm_text(note), norm_text(status)
    if _NOT_REPORTABLE_SEGMENT in f"|{folded_note.replace(' | ', '|')}|":
        return False
    return folded_note.startswith("contact method:") or folded_status.startswith(
        _EDD_STATUS_PREFIXES
    )


def _event_rows(
    conn: Connection, status_prefix: str | None, since: str | None, *, edd_only: bool
) -> list[dict]:
    prefix = _status_prefix(status_prefix)
    query = select(status_events, jobs.c.company, jobs.c.title, jobs.c.url).join(
        jobs, jobs.c.job_key == status_events.c.job_key
    )
    events = [
        event
        for event in conn.execute(query)
        if _event_matches(event.status, event.recorded_at, prefix, since)
        and (not edd_only or _is_edd_event(event.status, event.note))
    ]
    return [
        {
            "Date": event.recorded_at,
            "Company": event.company,
            "Title": event.title,
            "URL": event.url,
            "Status": event.status,
            "Notes": event.note,
            "Source": event.source,
        }
        for event in _newest_first(events)
    ]


def export_events(
    conn: Connection, *, status_prefix: str | None = None, since: str | None = None
) -> list[dict]:
    """One row per status event (EVENT_COLUMNS), newest first. For an EDD contact log.

    Unlike export_rows, status_prefix and since filter the event itself, so an 'Applied' event
    keeps its own date even after the job is 'Rejected'. Same matching rules as export_rows.
    """
    return _event_rows(conn, status_prefix, since, edd_only=False)


def export_contacts(
    conn: Connection, *, status_prefix: str | None = None, since: str | None = None
) -> list[dict]:
    """export_events limited to EDD-reportable events.

    Keeps events whose note starts with 'Contact method:' and events whose status starts with
    'Applied' or 'Already applied' (Unicode case-insensitive), except notes starting
    'Not reportable' or 'Not reportable |' (legacy contacts the user marked non-reportable). Same
    columns and filters.
    """
    return _event_rows(conn, status_prefix, since, edd_only=True)


def recorded_pdf_path(conn: Connection, ref: str) -> str | None:
    """The PDF path of the run named by `ref` (a session_id), or of the latest run of the job
    named by `ref` (a job_key) that has one. Latest means (finalized_at, session_id)."""
    candidates = conn.execute(
        select(runs.c.session_id, runs.c.finalized_at, runs.c.pdf_path).where(
            or_(runs.c.session_id == ref, runs.c.job_key == ref), runs.c.pdf_path.isnot(None)
        )
    ).all()
    with_path = [run for run in candidates if run.pdf_path]
    if not with_path:
        return None
    return max(with_path, key=lambda run: (run.finalized_at, run.session_id)).pdf_path


def recorded_pdf(conn: Connection, ref: str) -> RecordedPdf | None:
    """The key and path of the PDF of the run named by `ref` (a session_id), or of the latest run
    of the job named by `ref` (a job_key) that has either. Latest means (finalized_at, session_id).
    """
    candidates = conn.execute(
        select(
            runs.c.session_id, runs.c.finalized_at, runs.c.pdf_path, _pdf_key_column(conn)
        ).where(or_(runs.c.session_id == ref, runs.c.job_key == ref))
    ).all()
    with_pdf = [run for run in candidates if run.pdf_path or run.pdf_key]
    if not with_pdf:
        return None
    best = max(with_pdf, key=lambda run: (run.finalized_at, run.session_id))
    return RecordedPdf(best.pdf_key or None, best.pdf_path or None)


def job_exists(conn: Connection, key: str) -> bool:
    return conn.execute(select(1).where(jobs.c.job_key == key)).first() is not None


def count_jobs(conn: Connection) -> int:
    return conn.execute(select(func.count()).select_from(jobs)).scalar_one()


def job_fields(conn: Connection, key: str) -> JobFields | None:
    row = conn.execute(select(jobs.c.url, jobs.c.salary_range).where(jobs.c.job_key == key)).first()
    return JobFields(row.url, row.salary_range) if row else None


def has_status_event(
    conn: Connection,
    *,
    job_key: str,
    status: str,
    recorded_at: str,
    source: str,
    note: str | None,
) -> bool:
    """True when the job already holds this exact event (a NULL note equals an empty one)."""
    query = select(1).where(
        status_events.c.job_key == job_key,
        status_events.c.status == status,
        status_events.c.recorded_at == recorded_at,
        status_events.c.source == source,
        func.coalesce(status_events.c.note, "") == (note or ""),
    )
    return conn.execute(query).first() is not None


def _find_row(conn: Connection, condition: Any, *, newest_job: bool) -> tuple | None:
    """The `_FIND_KEYS` values for the first job matching `condition`, or None.

    Among several jobs the newest first_seen wins (`newest_job`), then the latest status event.
    """
    candidates = conn.execute(
        select(jobs.c.job_key, jobs.c.company, jobs.c.title, jobs.c.url, jobs.c.first_seen).where(
            condition
        )
    ).all()
    if not candidates:
        return None
    events = _events_by_job(conn, [job.job_key for job in candidates])

    def rank(job: Row) -> tuple:
        latest = _newest_first(events.get(job.job_key, []))[:1]
        event_rank = (1, latest[0].recorded_at, latest[0].id) if latest else (0, "", 0)
        return (job.first_seen if newest_job else "", *event_rank)

    job = max(candidates, key=rank)
    job_events = events.get(job.job_key, [])
    latest = _newest_first(job_events)[:1]
    run = _latest_runs(conn, [job.job_key]).get(job.job_key)
    return (
        job.company,
        job.title,
        job.url,
        latest[0].status if latest else None,
        any(_proves_submission(event) for event in job_events),
        latest[0].recorded_at if latest else None,
        job.job_key,
        _score_total(run.scores, "initial") if run else None,
        _score_total(run.scores, "final") if run else None,
        run.pdf_key if run else None,
    )


def _key_match_kind(row: tuple | None, title: str | None) -> str:
    """'key', or 'key_title_mismatch' when a given title differs from or fills a missing one.

    One careers page can hold several postings behind #anchors that the key drops, so a key
    match with another title may be a different job: callers confirm it like a name match.
    """
    stored = optional_text(row[_FIND_KEYS.index("title")]) if row else None
    given = optional_text(title)
    if given and (not stored or norm_text(stored) != norm_text(given)):
        return "key_title_mismatch"
    return "key"


def _company_job_entries(conn: Connection, jobs_: list[Row]) -> list[dict]:
    events = _events_by_job(conn, [job.job_key for job in jobs_])
    entries = []
    for job in jobs_:
        job_events = events.get(job.job_key, [])
        latest = _newest_first(job_events)[:1]
        values = (
            job.job_key,
            job.url,
            job.title,
            latest[0].status if latest else None,
            latest[0].recorded_at if latest else None,
            any(_proves_submission(event) for event in job_events),
        )
        entries.append(dict(zip(_COMPANY_JOB_KEYS, values, strict=True)))
    return entries


def _company_job_entry(conn: Connection, job_key: str) -> dict | None:
    row = conn.execute(
        select(jobs.c.job_key, jobs.c.url, jobs.c.title).where(jobs.c.job_key == job_key)
    ).first()
    return _company_job_entries(conn, [row])[0] if row else None


def _ambiguous_company_jobs(
    conn: Connection, company: str | None, candidates: tuple[str, ...]
) -> list[dict]:
    """Candidate details first, then other company jobs up to the shared limit."""
    prioritized: list[dict] = []
    seen: set[str] = set()
    for key in candidates:
        entry = _company_job_entry(conn, key)
        if entry is None or key in seen:
            continue
        prioritized.append(entry)
        seen.add(key)
    others = [
        job for job in _other_company_jobs(conn, company, None, None) if job["job_key"] not in seen
    ]
    return (prioritized + others)[:_COMPANY_JOBS_LIMIT]


def _ambiguous_name_result(
    conn: Connection, company: str | None, candidates: tuple[str, ...]
) -> dict:
    result: dict[str, object | None] = dict(zip(_FIND_KEYS, (None,) * len(_FIND_KEYS), strict=True))
    result["ever_applied"] = False
    return {
        "found": False,
        **result,
        "matched_by": "company_title_ambiguous",
        "candidate_job_keys": list(candidates),
        # Candidates first so pasted: keys and older same-title rows stay visible under the limit.
        "company_jobs": _ambiguous_company_jobs(conn, company, candidates),
    }


def find_job(conn: Connection, *, url: str | None, company: str | None, title: str | None) -> dict:
    """Is this posting already in the ledger, and what is its latest status? For dedupe.

    Looks up by URL (or company + title when there is no URL) first. A posting seen under a
    different URL is still found when company and title match, ignoring case, Unicode case, and
    spacing. Returns the stored URL, whether any status event proves submission, and the latest
    run's score totals when a run exists. A key match whose stored title differs from `title` or
    is missing reports matched_by='key_title_mismatch'. When more than one job shares the company
    and title, returns found=False with matched_by='company_title_ambiguous',
    candidate_job_keys, and company_jobs (candidates first, then other company jobs up to 20)
    for the caller to disambiguate — including when a URL-less lookup would otherwise hit a
    pasted key while a URL-keyed twin exists. When nothing is found, or the match
    is weak (not 'key') or a key match whose job has no status event (a run-only job), and a
    company is given,
    company_jobs lists that company's other jobs (up to 20, newest first, the matched job left
    out) so the caller can spot a similar title or requisition id.
    """
    cleaned = clean_url(url)
    derived = job_key(url, company, title)
    row = _find_row(conn, jobs.c.job_key == derived, newest_job=False)
    # A pasted-key hit on a URL-less lookup can hide a same-name URL job; treat that as ambiguous.
    if row is not None and cleaned is None and company and title:
        match = job_key_by_name(conn, company, title)
        if len(match.candidates) > 1:
            return _ambiguous_name_result(conn, company, match.candidates)
    matched_by = _key_match_kind(row, title) if row else None
    if row is None and cleaned:
        row = _find_row(conn, jobs.c.url == cleaned, newest_job=True)
        matched_by = _key_match_kind(row, title) if row else None
    if row is None and company and title:
        match = job_key_by_name(conn, company, title)
        if len(match.candidates) > 1:
            return _ambiguous_name_result(conn, company, match.candidates)
        if match.job_key is not None:
            row = _find_row(conn, jobs.c.job_key == match.job_key, newest_job=False)
            matched_by = "company_title"
    values = row or (None,) * len(_FIND_KEYS)
    result: dict[str, object | None] = dict(zip(_FIND_KEYS, values, strict=True))
    result["ever_applied"] = bool(result["ever_applied"])
    return {
        "found": row is not None,
        **result,
        "matched_by": matched_by if row else None,
        "company_jobs": _other_company_jobs(conn, company, row, matched_by),
    }


def _other_company_jobs(
    conn: Connection, company: str | None, row: tuple | None, matched_by: str | None
) -> list[dict]:
    """The company's other jobs when the match is missing, weak, or a key match with no status."""
    if not company or (row and matched_by == "key" and row[_FIND_KEYS.index("status")]):
        return []
    found_key = row[_FIND_KEYS.index("job_key")] if row else None
    wanted = norm_text(company)
    same_company = [
        job
        for job in conn.execute(
            select(
                jobs.c.job_key, jobs.c.url, jobs.c.title, jobs.c.company, jobs.c.first_seen
            ).where(jobs.c.job_key.is_distinct_from(found_key))
        )
        if job.company is not None and norm_text(job.company) == wanted
    ]
    # Code-point job_key order first, then newest first_seen first; the second sort is stable.
    same_company.sort(key=lambda job: job.job_key)
    same_company.sort(key=lambda job: job.first_seen, reverse=True)
    return _company_job_entries(conn, same_company[:_COMPANY_JOBS_LIMIT])

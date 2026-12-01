"""Merge one machine's local data into a remote that already holds another machine's (review B5).

Pure functions over rows: nothing here touches a database. The remote's data always wins on a
clash, except that a clashing *story* is kept under a new number, never dropped.

- Jobs merge by `job_key`: a new job is added; an existing one only fills an empty url or salary
  range and pulls `first_seen` earlier.
- Runs merge by `session_id`, events by their identity (job, status, time, source, note).
- Stories: an incoming story whose page id is taken by different text gets the next free
  `story-NNN`. A story whose text already sits in the remote under any id is skipped, so running
  the merge twice adds nothing.
- `index.md`, the compiled profile and any `sections.json` the remote has are derived data: the
  caller rebuilds them after the merge instead of merging them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from callback.repositories import move_data
from callback.repositories.move_data import Rows

_STORY_PAGE = re.compile(r"^experience/story-(\d{3,})\.md$")
_DERIVED_PAGE = "index.md"
_COMPILED = "compiled_profile"


@dataclass(frozen=True)
class MergeSet:
    rows: Rows  # what to insert (never overwrites)
    job_updates: dict[str, dict]  # job_key -> columns to fill on an existing job
    renumbered: tuple[tuple[str, str, str], ...]  # (label, old page id, new page id)
    kept: tuple[str, ...]  # the remote's differing page or document that was kept
    labels: tuple[str, ...]  # remote labels whose derived pages must be rebuilt


def _job_updates(source_jobs: list[dict], target_jobs: dict[str, dict]) -> dict[str, dict]:
    updates: dict[str, dict] = {}
    for job in source_jobs:
        found = target_jobs.get(job["job_key"])
        if found is None:
            continue
        fill = {col: job[col] for col in ("url", "salary_range") if not found[col] and job[col]}
        if job["first_seen"] < found["first_seen"]:
            fill["first_seen"] = job["first_seen"]
        if fill:
            updates[job["job_key"]] = fill
    return updates


def _label_map(source: Rows, target: Rows) -> dict[str, str]:
    """Source label -> remote label. A remote with one registered resume owns every story."""
    remote_labels = {row["label"] for row in target["resume"]}
    only = next(iter(remote_labels)) if len(remote_labels) == 1 else None
    labels = {row["resume_label"] for row in source["profile_page"]}
    return {label: only or label for label in labels}


def _number(page_id: str) -> int:
    match = _STORY_PAGE.match(page_id)
    return int(match.group(1)) if match else 0


def _merge_stories(
    incoming: list[dict], present: dict[str, str]
) -> tuple[list[dict], list[tuple[str, str]]]:
    """(pages to insert, [(old id, new id)]) for one label. `present` is the remote's pages."""
    taken_ids = {pid for pid in present if _STORY_PAGE.match(pid)}
    known = {present[pid] for pid in taken_ids}
    top = max((_number(pid) for pid in taken_ids), default=0)
    inserts, moved = [], []
    for page in sorted(incoming, key=lambda p: p["page_id"]):
        old, text = page["page_id"], page["content"]
        if text in known:
            continue
        new = old
        if old in taken_ids:
            top += 1
            new = f"experience/story-{top:03d}.md"
            moved.append((old, new))
        taken_ids.add(new)
        top = max(top, _number(new))
        known.add(text)
        inserts.append({**page, "page_id": new})
    return inserts, moved


def _other_pages(pages: list[dict], have: dict[str, str], label: str) -> tuple[list, list[str]]:
    """Pages that are neither stories nor derived: added when absent, the remote's kept else."""
    inserts, kept = [], []
    for page in pages:
        pid = page["page_id"]
        if _STORY_PAGE.match(pid) or pid == _DERIVED_PAGE:
            continue
        if pid not in have:
            inserts.append(page)
        elif have[pid] != page["content"]:
            kept.append(f"{label}/{pid}")
    return inserts, kept


def _merge_pages(source: Rows, target: Rows) -> tuple[list[dict], list, list[str], list[str]]:
    mapping = _label_map(source, target)
    present: dict[str, dict[str, str]] = {}
    for row in target["profile_page"]:
        present.setdefault(row["resume_label"], {})[row["page_id"]] = row["content"]
    grouped: dict[str, list[dict]] = {}
    for row in source["profile_page"]:
        label = mapping[row["resume_label"]]
        grouped.setdefault(label, []).append({**row, "resume_label": label})
    inserts, moved, kept = [], [], []
    for label, pages in sorted(grouped.items()):
        have = present.get(label, {})
        stories = [p for p in pages if _STORY_PAGE.match(p["page_id"])]
        new_stories, renamed = _merge_stories(stories, have)
        others, left = _other_pages(pages, have, label)
        inserts += new_stories + others
        moved += [(label, old, new) for old, new in renamed]
        kept += left
    return inserts, moved, kept, sorted(grouped)


def _merge_docs(source: Rows, target: Rows) -> tuple[list[dict], list[str]]:
    have = {row["kind"]: row["content"] for row in target["profile_doc"]}
    inserts, kept = [], []
    for row in source["profile_doc"]:
        if row["kind"] == _COMPILED:
            continue
        if row["kind"] not in have:
            inserts.append(row)
        elif have[row["kind"]] != row["content"]:
            kept.append(f"document {row['kind']}")
    return inserts, kept


def build_merge(source: Rows, target: Rows) -> MergeSet:
    """What to add to `target` from `source`. See the module docstring for the rules."""
    target_jobs = {row["job_key"]: row for row in target["jobs"]}
    have_runs = {row["session_id"] for row in target["runs"]}
    have_events = {move_data.key_of("status_events", row) for row in target["status_events"]}
    pages, moved, kept_pages, labels = _merge_pages(source, target)
    docs, kept_docs = _merge_docs(source, target)
    rows = move_data.empty_rows()
    rows["jobs"] = [row for row in source["jobs"] if row["job_key"] not in target_jobs]
    rows["runs"] = [row for row in source["runs"] if row["session_id"] not in have_runs]
    rows["status_events"] = [
        row
        for row in source["status_events"]
        if move_data.key_of("status_events", row) not in have_events
    ]
    rows["profile_page"] = pages
    rows["profile_doc"] = docs
    rows["resume"] = [] if target["resume"] else list(source["resume"])
    return MergeSet(
        rows=rows,
        job_updates=_job_updates(source["jobs"], target_jobs),
        renumbered=tuple(moved),
        kept=tuple(kept_pages + kept_docs),
        labels=tuple(labels),
    )

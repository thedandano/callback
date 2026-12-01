"""Rebuild the pages derived from stories (index and compiled profile) for any ProfileRepo.

Used after `callback migrate --merge-into remote`, which merges stories but never merges the
derived pages. It runs the same steps as the `compile_profile` node, against the store it is
handed instead of the configured one. Host tags from the last compile are not kept separately;
the existing compiled profile's skill list stands in for them, so no skill is lost.
"""

from __future__ import annotations

import logging

from callback.models.section_map import SectionMap
from callback.repositories.compiled_profile import ProfileMissingError
from callback.repositories.ports import ProfileRepo
from callback.services.profilecompiler import compile_profile
from callback.services.wikirenderer import index_content

logger = logging.getLogger(__name__)


def _resume_skills(profile: ProfileRepo, label: str) -> list[str]:
    text = profile.read_pages(label, ["sections.json"]).get("sections.json", "")
    if not text:
        return []
    try:
        return SectionMap.model_validate_json(text).skills.all_skills()
    except ValueError as exc:  # ValidationError (bad JSON or schema) is a ValueError
        logger.warning("resume skills unavailable for %s: %s: %s", label, type(exc).__name__, exc)
        return []


def _existing_skills(profile: ProfileRepo) -> list[str]:
    try:
        return profile.load_compiled_profile().skills_index
    except ProfileMissingError:
        logger.info("no compiled profile yet; building the first one from the stories")
        return []
    except ValueError as exc:  # a stored profile that no longer validates is rebuilt anyway
        logger.warning("the stored compiled profile is unreadable and will be replaced: %s", exc)
        return []


def rebuild_derived(profile: ProfileRepo, label: str) -> None:
    """Recompile the profile from `label`'s stories, then write its index and the profile."""
    stories, page_warnings = profile.list_stories(label)
    tags = list(dict.fromkeys(_existing_skills(profile) + _resume_skills(profile, label)))
    compiled, lint_warnings = compile_profile(stories, tags)
    for warning in [*page_warnings, *lint_warnings]:
        logger.warning("merge rebuild of %s: %s", label, warning)
    profile.write_index(label, index_content(compiled))
    profile.save_compiled_profile(compiled)

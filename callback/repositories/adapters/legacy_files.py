"""ProfileRepo over today's files: wiki folder, JSON documents and the resume registry.

A thin wrapper: every method calls the existing module, which resolves its folders from
`config.paths` on each call, so behavior and file layout are unchanged.

Once `callback migrate` has moved the profile into the database, a process that still holds this
adapter refuses every call with `StorageMigratedRestart` (review B4). Otherwise a stale server
would read the retired folder as an empty profile, or quietly recreate it on the next write.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any

from callback.models.preferences import SearchPreferences
from callback.models.profile import CompiledProfile, CreatedStory
from callback.repositories import compiled_profile, migrate, resumes, stories
from callback.repositories.accomplishments import AccomplishmentsStore
from callback.repositories.ports import StorageMigratedRestart
from callback.repositories.preferences import PreferencesStore
from callback.repositories.wiki import WikiStore


def refuse_if_migrated() -> None:
    """Raise `StorageMigratedRestart` when the profile has moved into the database."""
    if migrate.profile_is_migrated():
        raise StorageMigratedRestart(
            "The profile was moved into the database by `callback migrate` while this process "
            "was running. Restart callback (restart the MCP host), then retry."
        )


def _guarded(method: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(method)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        refuse_if_migrated()
        return method(*args, **kwargs)

    return wrapper


class LegacyFileProfile:
    @_guarded
    def write_index(self, resume_label: str, content: str) -> None:
        WikiStore().write_index(resume_label, content)

    @_guarded
    def write_experience_page(self, resume_label: str, slug: str, content: str) -> None:
        WikiStore().write_experience_page(resume_label, slug, content)

    @_guarded
    def write_page(self, resume_label: str, page_id: str, content: str) -> None:
        WikiStore().write_page(resume_label, page_id, content)

    @_guarded
    def read_pages(self, resume_label: str, page_ids: list[str]) -> dict[str, str]:
        return WikiStore().read_pages(resume_label, page_ids)

    @_guarded
    def migrate_legacy_stories(self, resume_label: str) -> int:
        """Never moves files from a tool call (D3); `callback migrate` does it."""
        return 0

    @_guarded
    def is_valid_page_id(self, resume_label: str, page_id: str) -> bool:
        return WikiStore().is_valid_page_id(resume_label, page_id)

    @_guarded
    def list_stories(self, resume_label: str) -> tuple[list[CreatedStory], list[str]]:
        return stories.list_stories(resume_label)

    @_guarded
    def save_story(self, resume_label: str, story: CreatedStory) -> CreatedStory:
        return stories.save_story(resume_label, story)

    @_guarded
    def save_onboard_text(self, text: str) -> None:
        AccomplishmentsStore().save_onboard_text(text)

    @_guarded
    def load_onboard_text(self) -> str:
        return AccomplishmentsStore().load_onboard_text()

    @_guarded
    def save_compiled_profile(self, profile: CompiledProfile) -> None:
        compiled_profile.save_compiled_profile(profile)

    @_guarded
    def load_compiled_profile(self) -> CompiledProfile:
        return compiled_profile.load_compiled_profile()

    @_guarded
    def load_preferences(self) -> SearchPreferences | None:
        return PreferencesStore().load()

    @_guarded
    def save_preferences(self, prefs: SearchPreferences) -> None:
        PreferencesStore().save(prefs)

    @_guarded
    def replace_resume(self, label: str, path: str) -> str:
        return resumes.replace_resume(label, path)

    @_guarded
    def get_resume(self, label: str) -> str:
        return resumes.get_resume(label)

    @_guarded
    def list_resumes(self) -> list[str]:
        return resumes.list_resumes()

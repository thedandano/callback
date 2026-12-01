"""ProfileRepo over today's files: wiki folder, JSON documents and the resume registry.

A thin wrapper: every method calls the existing module, which resolves its folders from
`config.paths` on each call, so behavior and file layout are unchanged.
"""

from __future__ import annotations

from callback.models.preferences import SearchPreferences
from callback.models.profile import CompiledProfile, CreatedStory
from callback.repositories import compiled_profile, resumes, stories
from callback.repositories.accomplishments import AccomplishmentsStore
from callback.repositories.preferences import PreferencesStore
from callback.repositories.wiki import WikiStore


class LegacyFileProfile:
    def write_index(self, resume_label: str, content: str) -> None:
        WikiStore().write_index(resume_label, content)

    def write_experience_page(self, resume_label: str, slug: str, content: str) -> None:
        WikiStore().write_experience_page(resume_label, slug, content)

    def write_page(self, resume_label: str, page_id: str, content: str) -> None:
        WikiStore().write_page(resume_label, page_id, content)

    def read_pages(self, resume_label: str, page_ids: list[str]) -> dict[str, str]:
        return WikiStore().read_pages(resume_label, page_ids)

    def is_valid_page_id(self, resume_label: str, page_id: str) -> bool:
        return WikiStore().is_valid_page_id(resume_label, page_id)

    def list_stories(self, resume_label: str) -> tuple[list[CreatedStory], list[str]]:
        return stories.list_stories(resume_label)

    def save_story(self, resume_label: str, story: CreatedStory) -> CreatedStory:
        return stories.save_story(resume_label, story)

    def save_onboard_text(self, text: str) -> None:
        AccomplishmentsStore().save_onboard_text(text)

    def load_onboard_text(self) -> str:
        return AccomplishmentsStore().load_onboard_text()

    def save_compiled_profile(self, profile: CompiledProfile) -> None:
        compiled_profile.save_compiled_profile(profile)

    def load_compiled_profile(self) -> CompiledProfile:
        return compiled_profile.load_compiled_profile()

    def load_preferences(self) -> SearchPreferences | None:
        return PreferencesStore().load()

    def save_preferences(self, prefs: SearchPreferences) -> None:
        PreferencesStore().save(prefs)

    def replace_resume(self, label: str, path: str) -> str:
        return resumes.replace_resume(label, path)

    def get_resume(self, label: str) -> str:
        return resumes.get_resume(label)

    def list_resumes(self) -> list[str]:
        return resumes.list_resumes()

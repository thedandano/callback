from callback.models.profile import CompiledProfile, CreatedStory
from callback.repositories import story_pages
from callback.repositories.storage import get_storage


def _skill_story_map(stories_: list[CreatedStory]) -> dict[str, CreatedStory]:
    mapping: dict[str, CreatedStory] = {}
    for story in stories_:
        for s in [story.primary_skill, *story.skills]:
            if s.lower() not in mapping:
                mapping[s.lower()] = story
    return mapping


def _skill_lines(skills_index: list[str], skill_map: dict[str, CreatedStory]) -> list[str]:
    lines = []
    for skill in skills_index:
        story = skill_map.get(skill.lower())
        line = f"- [{skill}]({story_pages.story_page_id(story.id)})" if story else f"- {skill}"
        lines.append(line)
    return lines


def _index_content(profile: CompiledProfile) -> str:
    skill_map = _skill_story_map(profile.stories)
    lines: list[str] = ["# Profile Index\n", "## Skills\n"]
    lines.extend(_skill_lines(profile.skills_index, skill_map))
    if profile.orphaned_skills:
        lines.append("\n## Orphaned Skills\n")
        lines.extend(f"- {o.skill}" for o in profile.orphaned_skills)
    return "\n".join(lines) + "\n"


def render_index(resume_label: str, profile: CompiledProfile) -> None:
    get_storage().profile.write_index(resume_label, _index_content(profile))

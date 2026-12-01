"""JDData duplicate-unit rejection and E1 required/preferred swap detection."""

import json

import pytest

from callback.models.jd_data import JDData, JDDataError
from evals.checks import Check
from evals.extract_checks import run_checks


@pytest.mark.parametrize(
    "keywords",
    [
        {"required": ["Python", "python"]},
        {"required": ["Python"], "required_any": [["Python", "Java"]]},
        {"preferred": ["Redis"], "preferred_any": [["redis", "Memcached"]]},
        {"required_any": [["Python", "Python"]]},
    ],
)
def test_duplicate_scoring_units_are_rejected(keywords):
    with pytest.raises(JDDataError, match="duplicate"):
        JDData(**keywords)


def test_same_term_can_be_in_both_requirement_priorities():
    data = JDData(required=["Python"], preferred=["Python"])
    assert (data.required, data.preferred) == (["Python"], ["Python"])


@pytest.mark.parametrize(
    "keywords",
    [
        {"required": ["front-end", "front end"]},
        {"required": ["CI/CD"], "required_any": [["CI / CD", "Jenkins"]]},
    ],
)
def test_duplicates_use_scorer_normalization(keywords):
    with pytest.raises(JDDataError, match="duplicate"):
        JDData(**keywords)


def test_duplicate_message_names_term_and_fields():
    with pytest.raises(JDDataError) as exc:
        JDData(required=["Python"], required_any=[["python", "Java"]])
    assert str(exc.value) == (
        "duplicate scoring unit 'python': listed in required and required_any[0]; "
        "list each term once per priority (required or preferred) and resubmit"
    )


JD = "Required: Python or Java. Preferred: Redis or SQL."
FLAT = {"required": ["Python"], "preferred": ["Redis"]}
GROUPED = {"required_any": [["Python", "Java"]], "preferred_any": [["Redis", "SQL"]]}
SWAPPED_FLAT = {"required": ["Redis"], "preferred": ["Python"]}
SWAPPED_GROUPED = {"required_any": [["Redis", "SQL"]], "preferred_any": [["Python", "Java"]]}
TEMPLATE = "required/preferred sides differ from expected: {terms}"


@pytest.mark.parametrize(
    ("expected", "host", "terms"),
    [
        (FLAT, SWAPPED_FLAT, ["python", "redis"]),
        (GROUPED, SWAPPED_GROUPED, ["java", "python", "redis", "sql"]),
        (FLAT, {**FLAT, "preferred": ["Redis", "Python"]}, ["python"]),
    ],
)
def test_e1_rejects_wrong_priority_sides(expected, host, terms):
    checks = run_checks(json.dumps(host), expected, JD)

    actual = [c for c in checks if c.name == "priority_match"]

    assert actual == [Check("priority_match", False, TEMPLATE.format(terms=terms))]


def test_e1_accepts_term_on_both_sides_when_answer_key_has_both():
    expected = {"required": ["Python"], "preferred": ["Python"]}

    checks = run_checks(json.dumps(expected), expected, JD)

    assert [c for c in checks if c.name == "priority_match"] == [Check("priority_match", True)]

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
        {"required": ["Python"], "preferred": ["python"]},
        {"required_any": [["Python", "Java"]], "preferred": ["Java"]},
        {"required": ["Redis"], "preferred_any": [["redis", "SQL"]]},
    ],
)
def test_duplicate_scoring_units_are_rejected(keywords):
    with pytest.raises(JDDataError, match="duplicate"):
        JDData(**keywords)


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
        "list each term once, as required if the posting names it under both, and resubmit"
    )


def test_cross_side_duplicate_message_names_both_sides():
    with pytest.raises(JDDataError) as exc:
        JDData(required=["Python"], preferred=["python"])
    assert str(exc.value) == (
        "duplicate scoring unit 'python': listed in required and preferred; "
        "list each term once, as required if the posting names it under both, and resubmit"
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
    ],
)
def test_e1_rejects_wrong_priority_sides(expected, host, terms):
    checks = run_checks(json.dumps(host), expected, JD)

    actual = [c for c in checks if c.name == "priority_match"]

    assert actual == [Check("priority_match", False, TEMPLATE.format(terms=terms))]

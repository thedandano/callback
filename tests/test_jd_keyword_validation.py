"""JDData duplicate-unit rejection and E1 required/preferred swap detection."""

import json

import pytest

from callback.models.jd_data import JDData, JDDataError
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


@pytest.mark.parametrize("grouped", [False, True])
def test_e1_rejects_required_preferred_swaps(grouped):
    if grouped:
        expected = {"required_any": [["Python", "Java"]], "preferred_any": [["Redis", "SQL"]]}
        host = {"required_any": [["Redis", "SQL"]], "preferred_any": [["Python", "Java"]]}
    else:
        expected = {"required": ["Python"], "preferred": ["Redis"]}
        host = {"required": ["Redis"], "preferred": ["Python"]}
    jd = "Required: Python or Java. Preferred: Redis or SQL."
    assert any(not check.passed for check in run_checks(json.dumps(host), expected, jd))

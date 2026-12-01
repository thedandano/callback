"""ImpactEvidence: wrapped bullets count once; legal identifiers are not metrics."""

from callback.services.scorer import score


def test_wrapping_one_accomplishment_does_not_double_impact():
    before = score("Experience\n• Raised accuracy from 60% to 80%.", [], [])
    after = score("Experience\n• Raised accuracy from 60%\nto 80%.", [], [])
    actual = [(r.metric_bullets, r.breakdown.impact_evidence) for r in (before, after)]
    expected = [(["• Raised accuracy from 60% to 80%."], 2.0)] * 2
    assert actual == expected


def test_nonprofit_identifier_is_not_an_impact_metric():
    result = score("501(c)(3) Cat Rescue\n• Built an accessible website.", [], [])
    assert result.metric_bullets == []


def test_continuations_and_new_bullets_preserve_distinct_metrics():
    result = score("Experience\n• Saved $500\nper month.\n• Reduced latency 40%.", [], [])
    assert result.metric_bullets == ["• Saved $500 per month.", "• Reduced latency 40%."]

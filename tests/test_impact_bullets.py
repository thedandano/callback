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


# Shaped like extract() output for a PDF: no blank lines, company/title lines right
# after bullets, extra sections, mixed glyphs.
_PDF_SHAPED = """Experience
Acme Corp, Senior Engineer 2020 - 2023
• Led migration saving $1M
o Cut latency 30%
o Reduced errors 50%
Globex, Engineer 2017 - 2020
● Grew revenue 20%
○ Cut churn 10%
■ Built API
Projects
Wrote tests CLI tool 2,000 stars
• Shipped plugin system
Certifications
Top 1% Kaggle Expert
AWS cert, 2,000 hours
"""


def test_pdf_shaped_text_does_not_swallow_headers_and_entries():
    wrapped = _PDF_SHAPED.replace("Led migration saving", "Led migration\nsaving")
    flat = score(_PDF_SHAPED, [], [])
    result = score(wrapped, [], [])
    expected_bullets = [
        "• Led migration saving $1M",
        "o Cut latency 30%",
        "o Reduced errors 50%",
        "● Grew revenue 20%",
        "○ Cut churn 10%",
        "Wrote tests CLI tool 2,000 stars",
        "Top 1% Kaggle Expert",
        "AWS cert, 2,000 hours",
    ]
    actual = [
        (flat.metric_bullets, flat.breakdown.impact_evidence),
        (result.metric_bullets, result.breakdown.impact_evidence),
    ]
    assert actual == [(expected_bullets, 10.0)] * 2


def test_uppercase_tax_code_is_not_a_metric():
    assert score("501(C)(3) Cat Rescue", [], []).metric_bullets == []

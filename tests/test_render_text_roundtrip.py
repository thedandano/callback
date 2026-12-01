"""A rendered resume must extract back to the exact text it was given."""

from callback.render import render_resume
from callback.services.extractor import extract


def test_rendered_symbols_survive_extraction(tmp_path):
    bullet = "• Built Model Context Protocol (MCP) tools for 20+ teams using C++."
    path = tmp_path / "symbols.pdf"
    result = render_resume(
        {"name": "Jane Doe", "experience_raw": f"Example Corp\nEngineer 2021 - 2024\n{bullet}"},
        str(path),
    )
    assert result["success"], result
    text = extract(path)
    assert "Engineer 2021 - 2024" in text
    assert bullet in text

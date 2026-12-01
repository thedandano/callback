"""PDF extraction honors /ActualText marked-content spans."""

from pathlib import Path

import pytest

from callback.services.extractor import extract


def _write_plain_pdf(path: Path, content: bytes) -> None:
    """Small valid, unembedded-font PDF to exercise an independent producer."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(content)} >>\nstream\n".encode() + content + b"\nendstream",
    ]
    data = b"%PDF-1.4\n"
    offsets = [0]
    for number, body in enumerate(objects, start=1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_offset = len(data)
    data += b"xref\n0 6\n0000000000 65535 f \n"
    data += b"".join(f"{offset:010} 00000 n \n".encode() for offset in offsets[1:])
    data += f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF".encode()
    path.write_bytes(data)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"(Plain C++ resume) Tj", "Plain C++ resume"),
        (
            b"/Span << /ActualText (Model Context Protocol) >> BDC "
            b"(x) Tj /Span << /ActualText (INNER) >> BDC (y) Tj EMC (z) Tj EMC",
            "Model Context Protocol",
        ),
        (b"/Span << /ActualText <FEFF2022> >> BDC (x) Tj EMC ( Built tools) Tj", "• Built tools"),
    ],
)
def test_pdf_actual_text_and_ordinary_text(tmp_path, content, expected):
    path = tmp_path / "plain.pdf"
    _write_plain_pdf(path, b"BT /F1 12 Tf 20 700 Td " + content + b" ET")
    assert extract(path) == expected

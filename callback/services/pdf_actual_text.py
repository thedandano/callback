"""Make pdfplumber honor /ActualText marked-content spans.

Some PDF producers draw glyphs that differ from the real text (ligatures, bullets,
symbol fonts) and store the real text in an ``/ActualText`` property. pdfplumber
ignores it, so keyword search would see the drawn glyphs instead of what the
candidate wrote. The outermost span wins; nested spans are left alone.
"""

from __future__ import annotations

import logging
from typing import Any

from pdfminer.layout import LTChar, LTPage
from pdfminer.pdfinterp import PDFPageInterpreter
from pdfminer.pdftypes import resolve1
from pdfminer.psparser import PSLiteral
from pdfminer.utils import decode_text
from pdfplumber.page import Page, PDFPageAggregatorWithMarkedContent

logger = logging.getLogger(__name__)

_ACTUAL_TEXT_KEY = "ActualText"


def _actual_text(props: object) -> str | None:
    if not isinstance(props, dict):
        return None
    raw = resolve1(props.get(_ACTUAL_TEXT_KEY))
    return decode_text(raw) if isinstance(raw, bytes) else None


class _ActualTextAggregator(PDFPageAggregatorWithMarkedContent):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._opened_outer: list[bool] = []
        self._outer: tuple[str, int] | None = None

    def begin_tag(self, tag: PSLiteral, props: Any = None) -> None:
        super().begin_tag(tag, props)
        text = _actual_text(props)
        opens_outer = text is not None and self._outer is None
        if opens_outer and text is not None:
            self._outer = (text, len(self.cur_item._objs))
        self._opened_outer.append(opens_outer)

    def end_tag(self) -> None:
        super().end_tag()
        if not self._opened_outer:
            logger.warning("pdf_actual_text: unbalanced EMC ignored")
            return
        if self._opened_outer.pop() and self._outer is not None:
            text, start = self._outer
            self._outer = None
            self._replace_chars(text, start)

    def _replace_chars(self, text: str, start: int) -> None:
        objs = self.cur_item._objs
        chars = [o for o in objs[start:] if isinstance(o, LTChar)]
        if not chars:
            return
        first, last = chars[0], chars[-1]
        first._text = text
        first.set_bbox((first.x0, first.y0, max(first.x1, last.x1), first.y1))
        dropped = {id(c) for c in chars[1:]}
        objs[start:] = [o for o in objs[start:] if id(o) not in dropped]

    def get_result(self) -> LTPage:
        if self._outer is not None:
            logger.warning("pdf_actual_text: ActualText span never closed; drawn glyphs kept")
        return super().get_result()


def apply_actual_text(page: Page) -> None:
    """Build *page*'s layout with ActualText honored, before any text is read."""
    device = _ActualTextAggregator(
        page.pdf.rsrcmgr, pageno=page.page_number, laparams=page.pdf.laparams
    )
    PDFPageInterpreter(page.pdf.rsrcmgr, device).process_page(page.page_obj)
    page._layout = device.get_result()  # pyright: ignore[reportPrivateUsage]

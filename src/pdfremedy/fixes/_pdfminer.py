"""Text extraction with pdfminer.six, shared by the ``lang`` and ``title`` passes.

pdfminer only parses; it never runs anything from the file. Callers treat any exception as
"could not read the text".
"""

from __future__ import annotations

import io
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from pdfminer.converter import PDFPageAggregator, TextConverter
from pdfminer.layout import LAParams, LTChar, LTTextContainer, LTTextLine
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage

MAX_SAMPLE_PAGES = 30
MAX_SAMPLE_CHARS = 60_000
_LAPARAMS = LAParams(boxes_flow=None)


def sample_page_indexes(page_count: int, limit: int = MAX_SAMPLE_PAGES) -> list[int]:
    """Up to ``limit`` page indexes spread evenly over the document."""
    if page_count <= 0:
        return []
    k = min(page_count, limit)
    return sorted({i * page_count // k for i in range(k)})


def sample_text(path: Path, page_count: int) -> str:
    """Text of up to 30 pages spread over the document, at most ``MAX_SAMPLE_CHARS`` chars."""
    wanted = set(sample_page_indexes(page_count))
    out = io.StringIO()
    total = 0
    rsrc = PDFResourceManager()
    device = TextConverter(rsrc, out, laparams=_LAPARAMS)
    interp = PDFPageInterpreter(rsrc, device)
    parts: list[str] = []
    with path.open("rb") as fh:
        for page in PDFPage.get_pages(fh, pagenos=wanted, check_extractable=False):
            interp.process_page(page)
            text = out.getvalue()
            out.seek(0)
            out.truncate()
            parts.append(text)
            total += len(text)
            if total >= MAX_SAMPLE_CHARS:
                break
    return "".join(parts)[:MAX_SAMPLE_CHARS]


@dataclass(frozen=True)
class Line:
    """One text line of a page: text, dominant font size, bounding box."""

    text: str
    size: float
    x0: float
    y0: float
    x1: float
    y1: float
    chars: int


def first_page_lines(path: Path) -> tuple[list[Line], float]:
    """Text lines of page 1 in top-to-bottom order, and the page height."""
    rsrc = PDFResourceManager()
    device = PDFPageAggregator(rsrc, laparams=_LAPARAMS)
    interp = PDFPageInterpreter(rsrc, device)
    with path.open("rb") as fh:
        for page in PDFPage.get_pages(fh, pagenos={0}, maxpages=1, check_extractable=False):
            interp.process_page(page)
            layout = device.get_result()
            lines = list(_lines(layout))
            lines.sort(key=lambda ln: (-ln.y1, ln.x0))
            return lines, float(layout.height)
    return [], 0.0


def _lines(container: object) -> Iterator[Line]:
    stack: list[object] = [container]
    visited = 0
    while stack:
        node = stack.pop()
        visited += 1
        if visited > 200_000:
            return
        if isinstance(node, LTTextLine):
            sizes: dict[float, int] = {}
            for ch in node:
                if isinstance(ch, LTChar) and not ch.get_text().isspace():
                    s = round(float(ch.size), 1)
                    sizes[s] = sizes.get(s, 0) + 1
            text = node.get_text().replace("\n", " ").strip()
            if sizes and text:
                size = max(sizes, key=lambda k: (sizes[k], k))
                yield Line(text, size, node.x0, node.y0, node.x1, node.y1, sum(sizes.values()))
        elif isinstance(node, LTTextContainer) or hasattr(node, "__iter__"):
            stack.extend(reversed(list(node)))  # type: ignore[call-overload]

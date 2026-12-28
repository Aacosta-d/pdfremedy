"""The words a figure draws, read from the marked content of its pages, in content order.

pdfminer only parses. The words are a suggestion for a person, so a text with any character
that cannot be read is left out as a whole.
"""

from __future__ import annotations

import io
import math
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from pdfminer.pdffont import PDFUnicodeNotDefined
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage

from pdfremedy.fixes._fastdevice import FastAggregator
from pdfremedy.fixes._mcidtext import (
    _Aggregator,  # pyright: ignore[reportPrivateUsage]
    _Interpreter,  # pyright: ignore[reportPrivateUsage]
)

MAX_TEXT = 300  # characters of one figure
MAX_GLYPHS = 20_000  # kept per page
GAP = 0.15  # of the font size: a wider space between two glyphs separates words


@dataclass(frozen=True)
class _Glyph:
    mcids: frozenset[int]
    text: str | None
    """None: the character cannot be read."""
    start: tuple[float, float]
    end: tuple[float, float]
    size: float


class _Reader(_Aggregator):
    """The characters drawn inside marked content that opens on the page itself, forms it
    draws included."""

    def __init__(self, rsrcmgr: PDFResourceManager) -> None:
        super().__init__(rsrcmgr)
        self.found: list[_Glyph] = []
        self.depths: list[int] = []

    def begin_tag(self, tag: Any, props: Any = None) -> None:
        super().begin_tag(tag, props)
        if self.figures:  # an MCID of a form belongs to the form's own stream
            self.tags[-1] = (self.tags[-1][0], None)

    def begin_figure(self, name: str, bbox: Any, matrix: Any) -> None:
        self.depths.append(len(self.tags))
        super().begin_figure(name, bbox, matrix)

    def end_figure(self, _: str) -> None:
        super().end_figure(_)
        del self.tags[self.depths.pop() :]  # a form cannot close the page's sequences

    def render_char(
        self,
        matrix: Any,
        font: Any,
        fontsize: float,
        scaling: float,
        rise: float,
        cid: int,
        ncs: Any,
        graphicstate: Any,
    ) -> float:
        advance = FastAggregator.render_char(
            self, matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate
        )
        mcids = frozenset(mcid for _, mcid in self.tags if mcid is not None)
        if mcids and len(self.found) < MAX_GLYPHS:
            a, b, c, d, e, f = matrix
            try:
                text = font.to_unichr(cid)
            except PDFUnicodeNotDefined:
                text = None
            self.found.append(
                _Glyph(
                    mcids,
                    text,
                    (e, f),
                    (a * advance + e, b * advance + f),
                    abs(fontsize) * math.hypot(c, d),
                )
            )
        return advance


def _readable(text: str) -> bool:
    return "(cid:" not in text and not any(
        ch == "\ufffd"
        or unicodedata.category(ch) in {"Co", "Cs", "Cn"}
        or (unicodedata.category(ch) == "Cc" and not ch.isspace())
        for ch in text
    )


def _join(glyphs: Sequence[_Glyph]) -> str | None:
    parts: list[str] = []
    end: tuple[float, float] | None = None
    for glyph in glyphs:
        if glyph.text is None or not _readable(glyph.text):
            return None
        if end is not None and math.dist(end, glyph.start) > GAP * glyph.size:
            parts.append(" ")
        parts.append(glyph.text)
        end = glyph.end
    text = " ".join("".join(parts).split())
    if not any(ch.isalnum() for ch in text):
        return None
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT].rsplit(" ", 1)[0] + "..."
    return text


def figure_texts(data: bytes, figures: Sequence[Sequence[tuple[int, int]]]) -> list[str | None]:
    """For each figure, given as its (page index, MCID) pairs, the words it draws, or None.
    ``data`` is the whole document. The caller has checked that its pages are safe to read."""
    wanted = {page for content in figures for page, _ in content}
    if not wanted:
        return [None for _ in figures]
    rsrc = PDFResourceManager()
    device = _Reader(rsrc)
    interp = _Interpreter(rsrc, device)
    pages: dict[int, list[_Glyph]] = {}
    numbers = sorted(wanted)
    found = PDFPage.get_pages(io.BytesIO(data), pagenos=wanted, check_extractable=False)
    for index, page in zip(numbers, found, strict=False):
        device.tags, device.depths, device.figures, device.found = [], [], 0, []
        try:
            interp.process_page(page)
        except Exception:  # noqa: S112  (a page pdfminer cannot read)
            continue
        pages[index] = device.found
    out: list[str | None] = []
    for content in figures:
        mine: list[_Glyph] = []
        for page in dict.fromkeys(p for p, _ in content):
            mcids = {m for p, m in content if p == page}
            mine += [g for g in pages.get(page, []) if g.mcids & mcids]
        readable = all(page in pages for page, _ in content)
        out.append(_join(mine) if readable else None)
    return out

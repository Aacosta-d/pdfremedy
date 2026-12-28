"""pdfminer's page device, for reading text only and sooner.

pdfminer computes again for every character what only changes with the font, the size or the
string: the font's descent, the text of a code, its width. A long catalog has ten million
characters and several passes read them all. The characters made here have the same values, to
the last bit (``tests/test_fastdevice.py`` compares them). Lines and shapes are not kept, since
no pass that reads text looks at them. Like ``_fasttokens``, this does not patch pdfminer.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from pdfminer.converter import PDFLayoutAnalyzer, PDFPageAggregator, TextConverter
from pdfminer.layout import LTChar
from pdfminer.pdffont import PDFUnicodeNotDefined

Matrix = tuple[float, float, float, float, float, float]


_new: Any = object.__new__


class _Font:
    """What a font says about its codes, asked once for each."""

    def __init__(self, font: Any) -> None:
        self.font = font  # keeps it alive, so its id stays its own
        self.vertical = bool(font.is_vertical())
        self.descent: float = 0.0 if self.vertical else font.get_descent()
        self.name = font.fontname
        self.codes: dict[int, tuple[str, float]] = {}


class FastText(PDFLayoutAnalyzer):
    """Mix-in for a pdfminer device that only cares about characters."""

    _fonts: dict[int, _Font]

    def _font(self, font: Any) -> _Font:
        try:
            fonts = self._fonts
        except AttributeError:
            fonts = self._fonts = {}
        known = fonts.get(id(font))
        if known is None:
            known = fonts[id(font)] = _Font(font)
        return known

    def paint_path(self, *args: Any, **kwargs: Any) -> None:
        pass

    def render_string_horizontal(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        seq: Iterable[Any],
        matrix: Matrix,
        pos: tuple[float, float],
        font: Any,
        fontsize: float,
        scaling: float,
        charspace: float,
        wordspace: float,
        rise: float,
        dxscale: float,
        ncs: Any,
        graphicstate: Any,
    ) -> tuple[float, float]:
        # as in pdfminer, with translate_matrix written out
        x, y = pos
        a, b, c, d, e, f = matrix
        render = self.render_char
        decode = font.decode
        spaced = False
        for obj in seq:
            if isinstance(obj, bytes):
                for cid in decode(obj):
                    if spaced:
                        x += charspace
                    x += render(
                        (a, b, c, d, x * a + y * c + e, x * b + y * d + f),
                        font,
                        fontsize,
                        scaling,
                        rise,
                        cid,
                        ncs,
                        graphicstate,
                    )
                    if cid == 32 and wordspace:
                        x += wordspace
                    spaced = True
            elif isinstance(obj, int | float):
                x -= obj * dxscale
                spaced = True
            # pdfminer logs and skips anything else
        return x, y

    def render_char(  # pyright: ignore[reportIncompatibleMethodOverride]
        self,
        matrix: Matrix,
        font: Any,
        fontsize: float,
        scaling: float,
        rise: float,
        cid: int,
        ncs: Any,
        graphicstate: Any,
    ) -> float:
        known = self._font(font)
        if known.vertical:
            return super().render_char(
                matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate
            )
        code = known.codes.get(cid)
        if code is None:
            try:
                text = font.to_unichr(cid)
                if not isinstance(text, str):
                    raise AssertionError(str(type(text)))
            except PDFUnicodeNotDefined:
                text = self.handle_undefined_char(font, cid)
            code = known.codes[cid] = (text, font.char_width(cid))
        text, width = code
        a, b, c, d, e, f = matrix
        adv = width * fontsize * scaling
        low = known.descent * fontsize + rise
        high = low + fontsize
        # the box of LTChar.__init__: the corners (0, low) and (adv, high), moved by the matrix
        if b == 0 and c == 0:
            x0, x1 = e, a * adv + e
            y0, y1 = d * low + f, d * high + f
        else:
            xs = (
                a * 0 + c * low + e,
                a * adv + c * low + e,
                a * adv + c * high + e,
                a * 0 + c * high + e,
            )
            ys = (
                b * 0 + d * low + f,
                b * adv + d * low + f,
                b * adv + d * high + f,
                b * 0 + d * high + f,
            )
            x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
        if x1 < x0:
            x0, x1 = x1, x0
        if y1 < y0:
            y0, y1 = y1, y0
        wide, tall = x1 - x0, y1 - y0
        if (wide - wide) + (tall - tall) != 0:  # not finite: whatever pdfminer makes of it
            return super().render_char(
                matrix, font, fontsize, scaling, rise, cid, ncs, graphicstate
            )
        item: Any = _new(LTChar)  # pyright: ignore[reportUnknownArgumentType]
        item._text = text
        item.matrix = matrix
        item.fontname = known.name
        item.ncs = ncs
        item.graphicstate = graphicstate
        item.adv = adv
        item.upright = a * d * scaling > 0 and b * c <= 0
        item.x0 = x0
        item.y0 = y0
        item.x1 = x1
        item.y1 = y1
        item.width = wide
        item.height = item.size = tall
        item.bbox = (x0, y0, x1, y1)
        self.cur_item.add(item)
        return adv


class FastAggregator(FastText, PDFPageAggregator):
    """``PDFPageAggregator`` with only the characters."""


class FastConverter(FastText, TextConverter):
    """``TextConverter``, which only writes text anyway."""

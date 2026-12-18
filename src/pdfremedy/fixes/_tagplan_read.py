"""Read the text of a page the way ``tag-basic`` needs it.

pdfminer interprets the page and a subclass of its interpreter records, for every character,
the index of the operator that drew it (its position in the page's operator sequence), its box,
its baseline, its font size and whether it is drawn upright and visibly. The sequence of
operators pdfminer executed is returned too: the caller compares it with the one pikepdf
parses, and refuses the page if they differ, because only then do the indexes point at the
same instructions.

Text drawn by a form XObject is recorded too, with the index of the page-level ``Do`` that
draws the form (also when forms nest), because the whole ``Do`` can be wrapped as one unit.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pdfminer import settings
from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LTChar
from pdfminer.pdfinterp import (
    PDFContentParser,
    PDFInterpreterError,
    PDFPageInterpreter,
    PDFResourceManager,
)
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import resolve1, stream_value
from pdfminer.psexceptions import PSEOF
from pdfminer.psparser import PSKeyword, keyword_name

from pdfremedy.fixes._artifact_chars import MAX_CHARS_PER_PAGE

MAX_CHARS_PER_DOCUMENT = 3_000_000  # pdfminer needs about 50 us a character
_SHOW = frozenset({"Tj", "TJ", "'", '"'})
_INVISIBLE_MODES = frozenset({3, 7})  # neither fills nor strokes
UPRIGHT_SKEW = 0.1  # largest b / a of the text matrix for text to count as horizontal
ITALIC_SKEW = 0.5  # largest c / d: italics shear the glyphs but do not turn the line


BOLD_NAMES = ("bold", "black", "heavy", "semibold", "demi")
FORCE_BOLD = 1 << 18  # bit 19 of the font descriptor flags
BOLD_WEIGHT = 600


def is_bold(font: Any) -> bool:
    """Whether a pdfminer font is bold, from its name or its descriptor."""
    name = str(getattr(font, "fontname", "") or "").lower()
    if any(k in name for k in BOLD_NAMES):
        return True
    desc: Any = resolve1(getattr(font, "descriptor", None))
    if not isinstance(desc, dict):
        return False
    table: dict[Any, Any] = desc  # pyright: ignore[reportUnknownVariableType]
    flags: Any = resolve1(table.get("Flags"))
    weight: Any = resolve1(table.get("FontWeight"))
    if isinstance(flags, int) and not isinstance(flags, bool) and flags & FORCE_BOLD:
        return True
    return (
        isinstance(weight, (int, float)) and not isinstance(weight, bool) and weight >= BOLD_WEIGHT
    )


class TooMuchText(Exception):
    """The page has more characters than the pass will look at."""


@dataclass(frozen=True, slots=True)
class Ch:
    """One character of the page's own content, in pdfminer's page space (y grows upwards)."""

    op: int
    """Index of the operator that drew it in the page's operator sequence."""
    x0: float
    y0: float
    x1: float
    y1: float
    base: float
    """Y of the baseline."""
    size: float
    """Font size in points, as the reader sees it."""
    text: str
    rotated: bool = False
    """Not drawn horizontally (the page-level ``rotated`` flag says some character is)."""
    form: bool = False
    """Drawn by a form XObject: ``op`` is then the page-level ``Do`` that draws the form."""
    bold: bool = False
    """The font is bold: its name says so, or its descriptor has the ForceBold flag or a
    weight of at least 600."""

    @property
    def blank(self) -> bool:
        return not self.text.strip()


@dataclass
class PageRead:
    ops: list[str]
    chars: list[Ch] = field(default_factory=lambda: [])
    mediabox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    rotate: int = 0
    form_text: bool = False
    invisible: bool = False
    rotated: bool = False
    vertical: bool = False


class _Recorder(PDFPageAggregator):
    def __init__(self, rsrcmgr: PDFResourceManager) -> None:
        super().__init__(rsrcmgr, laparams=None)
        self.op = -1
        self.render = 0
        self.figures = 0
        self.read = PageRead([])
        self.bold: dict[int, tuple[Any, bool]] = {}

    def _is_bold(self, font: Any) -> bool:
        got = self.bold.get(id(font))
        if got is None:
            got = self.bold[id(font)] = (font, is_bold(font))  # keeps the font alive
        return got[1]

    def begin_figure(self, name: str, bbox: Any, matrix: Any) -> None:
        self.figures += 1
        super().begin_figure(name, bbox, matrix)

    def end_figure(self, _: str) -> None:
        self.figures -= 1
        super().end_figure(_)

    def render_char(self, *args: Any, **kwargs: Any) -> float:
        read = self.read
        if len(read.chars) >= MAX_CHARS_PER_PAGE:
            raise TooMuchText
        adv = super().render_char(*args, **kwargs)
        objs: Any = getattr(self.cur_item, "_objs", [])
        item = objs[-1] if objs else None
        if not isinstance(item, LTChar):
            return adv
        matrix = args[0]
        font = args[1]
        fontsize = float(args[2])
        a, b, c, d = (float(v) for v in matrix[:4])
        text = item.get_text()
        turned = not (a > 0 and d > 0 and abs(b) <= UPRIGHT_SKEW * a and abs(c) <= ITALIC_SKEW * d)
        if text.strip():
            if self.render in _INVISIBLE_MODES:
                read.invisible = True
            if turned:
                read.rotated = True
            if font.is_vertical():
                read.vertical = True
        x0, y0, x1, y1 = item.bbox
        if self.figures:
            read.form_text = True
        read.chars.append(
            Ch(
                self.op,
                float(x0),
                float(y0),
                float(x1),
                float(y1),
                float(matrix[5]),
                abs(fontsize) * math.hypot(c, d),
                text,
                turned and bool(text.strip()),
                self.figures > 0,
                self._is_bold(font),
            )
        )
        return adv


class _Interpreter(PDFPageInterpreter):
    """Counts the operators of the page's own content (not of forms) and tells the device
    which one is running."""

    def __init__(self, rsrcmgr: PDFResourceManager, device: _Recorder) -> None:
        super().__init__(rsrcmgr, device)
        self.nested = False
        self.names: list[str] = []
        self.active: set[int] = set()

    def dup(self) -> PDFPageInterpreter:
        inner = _Interpreter(self.rsrcmgr, self.device)  # pyright: ignore[reportArgumentType]
        inner.nested = True
        inner.active = self.active
        return inner

    def subinterp(self) -> PDFPageInterpreter:
        return self.dup()

    def process_page(self, page: PDFPage) -> None:
        self.names = []
        self.active = set()
        super().process_page(page)

    def execute(self, streams: Any) -> None:
        # The loop of PDFPageInterpreter.execute, with the operator count added.
        valid: list[Any] = []
        mine: list[int] = []
        for obj in streams:
            stream = stream_value(obj)
            if stream.objid is None or stream.objid in self.active:
                continue  # inline, or a form that draws itself
            valid.append(stream)
            mine.append(stream.objid)
        self.active.update(mine)
        try:
            self._run(valid)
        finally:
            self.active.difference_update(mine)

    def _run(self, valid: list[Any]) -> None:
        try:
            parser = PDFContentParser(valid)
        except PSEOF:
            return
        device: Any = self.device
        while True:
            try:
                (_, obj) = parser.nextobject()
            except PSEOF:
                break
            if not isinstance(obj, PSKeyword):
                self.push(obj)
                continue
            name = keyword_name(obj)
            if not self.nested:
                self.names.append(name)
                device.op = len(self.names) - 1
            if name in _SHOW:
                device.render = int(self.textstate.render)
            method = "do_" + name.replace("*", "_a").replace('"', "_w").replace("'", "_q")
            if hasattr(self, method):
                func = getattr(self, method)
                nargs = func.__code__.co_argcount - 1
                if nargs:
                    args = self.pop(nargs)
                    if len(args) == nargs:
                        func(*args)
                else:
                    func()
            elif settings.STRICT:
                raise PDFInterpreterError(f"Unknown operator: {name!r}")


def read_pages(path: Path, wanted: dict[int, int]) -> Iterator[tuple[int, PageRead | str]]:
    """Read the pages in ``wanted`` (0-based index -> page object number) in page order. Yields
    the page, or the reason it could not be read. A file pdfminer cannot open at all ends the
    iteration early: the caller treats the pages not yielded as unreadable."""
    if not wanted:
        return
    rsrc = PDFResourceManager()
    device = _Recorder(rsrc)
    interp = _Interpreter(rsrc, device)
    last = max(wanted)
    spent = 0
    try:
        with path.open("rb") as fh:
            for index, page in enumerate(PDFPage.get_pages(fh, check_extractable=False)):
                if index > last:
                    break
                if index not in wanted:
                    continue
                if wanted[index] != page.pageid:
                    yield index, "the page does not match what the text reader found"
                    continue
                if spent >= MAX_CHARS_PER_DOCUMENT:
                    yield index, "too much content"
                    continue
                device.read = PageRead([])
                device.op = -1
                device.render = 0
                device.figures = 0
                try:
                    interp.process_page(page)
                    mb = [float(v) for v in page.mediabox]
                    if len(mb) != 4:
                        raise ValueError("mediabox")
                except TooMuchText:
                    yield index, "too much content"
                    continue
                except Exception:
                    yield index, "the page text could not be read"
                    continue
                read = device.read
                read.ops = interp.names
                read.mediabox = (mb[0], mb[1], mb[2], mb[3])
                read.rotate = page.rotate if page.rotate in (90, 180, 270) else 0
                spent += len(read.chars)
                yield index, read
    except Exception:  # a file pdfminer cannot read: the rest stays unread
        return

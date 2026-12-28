"""Where the characters of a page are, and whether each one is inside marked content.

pdfminer tracks the text matrix, fonts and widths, which the pass does not want to redo. A
subclass of its page aggregator records, for every character it renders, the centre of the
character (in pdfminer's page space) and whether a tagged or artifact sequence encloses it.
"""

from __future__ import annotations

import bisect
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from pdfminer.layout import LTChar
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.psparser import PSLiteral

from pdfremedy.fixes import _pages
from pdfremedy.fixes._artifact_shapes import over
from pdfremedy.fixes._fastdevice import FastAggregator
from pdfremedy.fixes._fasttokens import FastInterpreter
from pdfremedy.fixes._linktext import Rect, number, to_layout_space

MAX_CHARS_PER_PAGE = 50_000
MAX_CHARS_PER_DOCUMENT = 12_000_000  # pdfminer needs 50 to 150 us a character: 10 to 30 min
MAX_CHECKS = 20_000_000  # (rectangle, character) pairs looked at for one page


def _resolve(obj: Any) -> Any:
    resolve = getattr(obj, "resolve", None)
    return resolve() if callable(resolve) else obj


def _lookup(mapping: Any, key: str) -> Any:
    return _resolve(mapping.get(key)) if isinstance(mapping, dict) else None  # pyright: ignore[reportUnknownMemberType]


def _tagged(tag: Any, props: Any, properties: Any) -> bool:
    """True if the sequence is an artifact or carries an MCID."""
    if isinstance(tag, PSLiteral) and tag.name == "Artifact":
        return True
    if isinstance(props, PSLiteral):  # a name in the page's /Properties
        props = _lookup(properties, str(props.name))
    if isinstance(props, dict):
        n = number(_lookup(props, "MCID"))
        return n is not None and n >= 0
    return False


class TooMuchText(Exception):
    """The page, or the document, has more characters than the pass will look at."""


class _Recorder(FastAggregator):
    def __init__(self, rsrcmgr: PDFResourceManager) -> None:
        super().__init__(rsrcmgr, laparams=None)
        self.spent = 0  # characters of the pages already read
        self.stack: list[bool] = []
        self.centres: list[tuple[float, float, bool]] = []
        self.boxes: list[Rect] = []  # the box of each entry of ``centres``
        self.blank: list[bool] = []  # whether each entry of ``centres`` shows nothing
        self.properties: Any = None

    def begin_page(self, page: Any, ctm: Any) -> None:
        super().begin_page(page, ctm)
        # every page read counts against the document, also one that stopped at a cap
        self.spent += len(self.centres)
        self.stack = []
        self.centres = []
        self.boxes = []
        self.blank = []
        res: Any = getattr(page, "resources", None)
        self.properties = _lookup(res, "Properties")

    def begin_tag(self, tag: Any, props: Any = None) -> None:
        self.stack.append(_tagged(tag, props, self.properties))

    def end_tag(self) -> None:
        if self.stack:
            self.stack.pop()

    def render_char(self, *args: Any, **kwargs: Any) -> float:
        if len(self.centres) >= MAX_CHARS_PER_PAGE or self.spent + len(self.centres) >= (
            MAX_CHARS_PER_DOCUMENT
        ):
            raise TooMuchText
        adv = super().render_char(*args, **kwargs)
        objs: Any = getattr(self.cur_item, "_objs", [])
        item = objs[-1] if objs else None
        if isinstance(item, LTChar):
            x0, y0, x1, y1 = item.bbox
            self.centres.append(((x0 + x1) / 2, (y0 + y1) / 2, any(self.stack)))
            self.boxes.append((x0, y0, x1, y1))
            self.blank.append(not item.get_text().strip())
        return adv


@dataclass(frozen=True)
class PageChars:
    """Characters of one page in pdfminer's page space, sorted by x, with the page's boxes."""

    mediabox: tuple[float, float, float, float]
    rotate: int
    xs: list[float]
    centres: list[tuple[float, float, bool]]
    boxes: list[Rect]
    """The box of each character, in the same order as ``centres``."""
    blank: list[bool] = field(default_factory=lambda: [])
    """Whether each character is white space, in the same order as ``centres``."""

    @cached_property
    def _rows(self) -> tuple[list[float], list[int], float]:
        """The characters by height: the ``y`` of each centre, its place in ``centres``, and
        the height of the tallest character."""
        order = sorted(range(len(self.centres)), key=lambda k: self.centres[k][1])
        tallest = max((b[3] - b[1] for b in self.boxes), default=0.0)
        return [self.centres[k][1] for k in order], order, tallest

    def _between(self, lo: int, hi: int, y0: float, y1: float) -> Iterable[int]:
        """The characters from ``lo`` to ``hi`` whose centre is between ``y0`` and ``y1``, and
        maybe others: a long line passes over many characters, few of them at its height."""
        if hi - lo < 64:
            return range(lo, hi)
        ys, order, _ = self._rows
        first, last = bisect.bisect_left(ys, y0), bisect.bisect_right(ys, y1)
        if last - first >= hi - lo:
            return range(lo, hi)
        return [k for k in order[first:last] if lo <= k < hi]

    def through_text(self, user_rect: Rect, budget: list[int]) -> bool | None:
        """True if a horizontal line (``user_rect``, default user space) runs through the
        middle of text: a character whose box the line crosses between 30% and 70% of its
        height, and which lies inside the line's length. None when ``budget`` runs out."""
        x0, y0, x1, y1 = to_layout_space(user_rect, self.mediabox, self.rotate)
        if x1 - x0 < y1 - y0:
            return False  # not horizontal on the page as pdfminer sees it
        y = (y0 + y1) / 2
        lo = bisect.bisect_left(self.xs, x0)
        hi = bisect.bisect_right(self.xs, x1)
        budget[0] -= hi - lo
        if budget[0] < 0:
            return None
        near = self._rows[2] if hi - lo >= 64 else 0.0  # nothing it crosses is further
        for i in self._between(lo, hi, y - near, y + near):
            bx0, by0, bx1, by1 = self.boxes[i]
            width, height = bx1 - bx0, by1 - by0
            if width <= 0 or height <= 0:
                continue
            if min(bx1, x1) - max(bx0, x0) < width - 1e-3:
                continue
            if by0 <= y <= by1 and 0.3 <= (y - by0) / height <= 0.7:
                return True
        return False

    def over(self, user_rect: Rect, reach: float, budget: list[int]) -> bool | None:
        """True if the box of any character is over ``user_rect`` (default user space).
        ``reach`` is half the width of the widest box. None when ``budget`` runs out."""
        x0, y0, x1, y1 = to_layout_space(user_rect, self.mediabox, self.rotate)
        lo = bisect.bisect_left(self.xs, x0 - reach)
        hi = bisect.bisect_right(self.xs, x1 + reach)
        budget[0] -= hi - lo
        if budget[0] < 0:
            return None
        near = self._rows[2] if hi - lo >= 64 else 0.0
        found = self._between(lo, hi, y0 - near, y1 + near)
        return any(over((x0, y0, x1, y1), self.boxes[i]) for i in found)

    def words(self, user_rect: Rect, budget: list[int]) -> tuple[int, int] | None:
        """``(characters that show something, untagged characters)`` with their centre inside
        ``user_rect``. None when ``budget`` runs out."""
        x0, y0, x1, y1 = to_layout_space(user_rect, self.mediabox, self.rotate)
        lo = bisect.bisect_left(self.xs, x0)
        hi = bisect.bisect_right(self.xs, x1)
        budget[0] -= hi - lo
        if budget[0] < 0:
            return None
        shown = untagged = 0
        for i in self._between(lo, hi, y0, y1):
            _, cy, covered = self.centres[i]
            if y0 <= cy <= y1:
                shown += bool(self.blank) and not self.blank[i]
                untagged += not covered
        return shown, untagged

    def inside(self, user_rect: Rect, budget: list[int]) -> tuple[int, int] | None:
        """``(characters, untagged characters)`` whose centre is inside ``user_rect`` (default
        user space). None when ``budget`` (one element, shared by the page) runs out."""
        x0, y0, x1, y1 = to_layout_space(user_rect, self.mediabox, self.rotate)
        lo = bisect.bisect_left(self.xs, x0)
        hi = bisect.bisect_right(self.xs, x1)
        budget[0] -= hi - lo
        if budget[0] < 0:
            return None
        total = untagged = 0
        for i in self._between(lo, hi, y0, y1):
            _, cy, covered = self.centres[i]
            if y0 <= cy <= y1:
                total += 1
                untagged += not covered
        return total, untagged


def read_chars(path: Path, pages: dict[int, int]) -> dict[int, PageChars]:
    """Characters for the requested pages. ``pages`` maps a 0-based index to the object number
    of the page, which must match what pdfminer finds there. Missing keys could not be read."""
    return dict(iter_chars(path, pages))


def iter_chars(path: Path, pages: dict[int, int]) -> Iterator[tuple[int, PageChars]]:
    """Like :func:`read_chars`, one page at a time in page order, so a caller that is done with
    a page can let it go: a few thousand pages of characters take gigabytes."""
    spent = 0
    for index, got in _pages.read(_read, path, pages):
        if spent >= MAX_CHARS_PER_DOCUMENT:
            break  # the document's share is spent: the remaining pages stay unread
        spent += got if isinstance(got, int) else len(got.centres)
        if isinstance(got, PageChars) and spent <= MAX_CHARS_PER_DOCUMENT:
            yield index, got


def _read(path: Path, pages: dict[int, int]) -> Iterator[tuple[int, PageChars | int]]:
    """The characters of each page or, if it could not be read, how many were seen."""
    if not pages:
        return
    rsrc = PDFResourceManager()
    device = _Recorder(rsrc)
    interp = FastInterpreter(rsrc, device)
    last = max(pages)
    try:
        for index, page in enumerate(_pages.miner_pages(path)):
            if index > last:
                break
            if pages.get(index) != page.pageid:
                continue
            if device.spent + len(device.centres) >= MAX_CHARS_PER_DOCUMENT:
                break
            try:
                interp.process_page(page)
                mb = tuple(float(v) for v in page.mediabox)
                if len(mb) != 4:
                    raise ValueError("mediabox")
                rotate = page.rotate if page.rotate in (90, 180, 270) else 0
                order_ix = sorted(range(len(device.centres)), key=lambda k: device.centres[k][0])
                order = [device.centres[k] for k in order_ix]
                boxes = [device.boxes[k] for k in order_ix]
                blank = [device.blank[k] for k in order_ix]
                chars = PageChars(
                    (mb[0], mb[1], mb[2], mb[3]),
                    rotate,
                    [c[0] for c in order],
                    order,
                    boxes,
                    blank,
                )
            except Exception:  # a page pdfminer cannot read stays unread
                yield index, len(device.centres)
                continue
            yield index, chars
    except Exception:  # noqa: S110  (a file pdfminer cannot read: keep what we have)
        pass


def same_box(a: Sequence[float], b: Sequence[float]) -> bool:
    return len(a) == 4 and len(b) == 4 and all(abs(x - y) < 1e-3 for x, y in zip(a, b, strict=True))

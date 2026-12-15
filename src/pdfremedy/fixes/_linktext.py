"""Find the text under a link annotation, and decide whether a string is fit to be a description.

Annotation rectangles are in default user space. pdfminer reports characters after applying
the page's MediaBox origin and /Rotate, using the matrices in ``PDFPageInterpreter.process_page``.
``to_layout_space`` repeats those four cases, so a link rectangle and a character box end up in
the same space.

Known limit: pdfminer returns characters in the order the content stream draws them, so
right-to-left text comes out in visual order. Text with any strong right-to-left character is
rejected rather than guessed at (see ``clean_text``).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pikepdf
from pdfminer.layout import LAParams, LTAnno, LTChar, LTTextLine
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage

from pdfremedy.fixes._util import get

# A screen reader reads /Contents aloud in full. 300 characters is already about 20 seconds.
# Text over the cap is not truncated, since a cut sentence can say something else.
MAX_TEXT = 300
MAX_URL = 2048
MAX_QUADS = 32
MAX_NODES_PER_PAGE = 500_000
_LAPARAMS = LAParams(boxes_flow=None, all_texts=True)
_SPACES = re.compile(r"\s+")
_BIDI_CONTROLS = frozenset("‪‫‬‭‮⁦⁧⁨⁩")
_RTL = frozenset({"R", "AL", "RLE", "RLO", "RLI"})
_BAD_CATEGORIES = frozenset({"Cc", "Co", "Cn", "Cs"})

Rect = tuple[float, float, float, float]


def number(value: Any) -> float | None:
    """A finite float from a PDF number (int or real), else None. Booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        return None
    try:
        f = float(value)
    except (OverflowError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _numbers(value: Any, count_ok: Callable[[int], bool]) -> list[float] | None:
    if not isinstance(value, pikepdf.Array) or not count_ok(len(value)):
        return None
    out: list[float] = []
    for item in value:
        f = number(item)
        if f is None:
            return None
        out.append(f)
    return out


def annotation_rect(annot: Any) -> Rect | None:
    """The annotation's /Rect with corners put in order, or None if absent or malformed."""
    try:
        nums = _numbers(annot.get("/Rect"), lambda n: n == 4)
    except Exception:
        return None
    if nums is None:
        return None
    x0, y0, x1, y1 = nums
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def link_regions(annot: Any) -> list[Rect] | None:
    """Areas where a link's text can be, in default user space.

    ``/QuadPoints`` when valid: a sane count, each quad has area and lies inside ``/Rect``
    grown by a margin. Otherwise ``/Rect``. None when there is no usable ``/Rect`` or it has no
    area. Each quad is replaced by its bounding box.
    """
    rect = annotation_rect(annot)
    if rect is None or rect[2] <= rect[0] or rect[3] <= rect[1]:
        return None
    try:
        quads = _numbers(
            annot.get("/QuadPoints"), lambda n: n > 0 and n % 8 == 0 and n <= 8 * MAX_QUADS
        )
    except Exception:
        quads = None
    if quads is None:
        return [rect]
    pad = max(2.0, 0.25 * min(rect[2] - rect[0], rect[3] - rect[1]))
    boxes: list[Rect] = []
    for i in range(0, len(quads), 8):
        xs = quads[i : i + 8 : 2]
        ys = quads[i + 1 : i + 8 : 2]
        box = (min(xs), min(ys), max(xs), max(ys))
        inside = (
            box[0] >= rect[0] - pad
            and box[1] >= rect[1] - pad
            and box[2] <= rect[2] + pad
            and box[3] <= rect[3] + pad
        )
        if box[2] <= box[0] or box[3] <= box[1] or not inside:
            return [rect]
        boxes.append(box)
    return boxes


def to_layout_space(rect: Rect, mediabox: Sequence[float], rotate: int) -> Rect:
    """Move a rectangle from default user space to pdfminer's page space."""
    x0, y0, x1, y1 = mediabox
    corners = [(rect[0], rect[1]), (rect[2], rect[1]), (rect[0], rect[3]), (rect[2], rect[3])]
    moved: list[tuple[float, float]] = []
    for x, y in corners:
        if rotate == 90:
            moved.append((y - y0, x1 - x))
        elif rotate == 180:
            moved.append((x1 - x, y1 - y))
        elif rotate == 270:
            moved.append((y1 - y, x - x0))
        else:
            moved.append((x - x0, y - y0))
    xs = [p[0] for p in moved]
    ys = [p[1] for p in moved]
    return (min(xs), min(ys), max(xs), max(ys))


def clean_text(raw: str) -> str | None:
    """Tidy text taken from the page and return it, or None if it is not fit to describe a link.

    Rejected: ``(cid:`` markers (unmapped glyphs), control, private-use, unassigned or
    surrogate characters, U+FFFD, bidi overrides, any strong right-to-left character (pdfminer
    gives visual order, so the text would be reversed), no letter or digit, over ``MAX_TEXT``.
    """
    if "(cid:" in raw:
        return None
    text = _SPACES.sub(" ", raw.replace("­", "")).strip()
    if not text or len(text) > MAX_TEXT:
        return None
    for ch in text:
        if ch in _BIDI_CONTROLS or ch == "�":
            return None
        if unicodedata.category(ch) in _BAD_CATEGORIES or unicodedata.bidirectional(ch) in _RTL:
            return None
    if not any(ch.isalnum() for ch in text):
        return None
    return text


def clean_uri(raw: str) -> str | None:
    """A link target as a description: ``mailto:`` and ``tel:`` lose their scheme, ``mailto:``
    loses its query. None for empty text, control characters or bidi overrides."""
    text = raw.strip()
    lower = text.lower()
    if lower.startswith("mailto:"):
        text = text[7:].split("?", 1)[0].strip()
    elif lower.startswith("tel:"):
        text = text[4:].strip()
    if not text or len(text) > MAX_URL:
        return None
    for ch in text:
        if ch in _BIDI_CONTROLS or unicodedata.category(ch) in _BAD_CATEGORIES:
            return None
    return text


@dataclass(frozen=True)
class _Piece:
    y: float
    height: float
    x: float
    text: str


def _inside(ch: LTChar, regions: Sequence[Rect]) -> bool:
    cx = (ch.x0 + ch.x1) / 2
    cy = (ch.y0 + ch.y1) / 2
    return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in regions)


def _line_piece(line: LTTextLine, regions: Sequence[Rect]) -> _Piece | None:
    out: list[str] = []
    ys: list[float] = []
    heights: list[float] = []
    xs: list[float] = []
    gap = False  # a space or skipped character since the last included character
    for node in line:
        if isinstance(node, LTAnno):
            gap = gap or node.get_text() == " "
        else:  # LTChar (LTAnno is the only other kind a text line holds)
            if _inside(node, regions):
                if gap and out and not out[-1].isspace():
                    out.append(" ")
                gap = False
                out.append(node.get_text())
                ys.append((node.y0 + node.y1) / 2)
                heights.append(float(node.y1 - node.y0))
                xs.append(float(node.x0))
            else:
                gap = True
    if not out:
        return None
    return _Piece(sum(ys) / len(ys), max(heights), min(xs), "".join(out))


def _join(pieces: list[_Piece]) -> str:
    """Join pieces top to bottom, left to right. Pieces whose vertical centres are within half a
    line height belong to the same visual line."""
    pieces.sort(key=lambda p: -p.y)
    rows: list[list[_Piece]] = []
    for p in pieces:
        if rows and abs(rows[-1][0].y - p.y) <= 0.5 * max(rows[-1][0].height, p.height):
            rows[-1].append(p)
        else:
            rows.append([p])
    return " ".join(p.text for row in rows for p in sorted(row, key=lambda q: q.x))


def _text_lines(layout: Any) -> Iterator[LTTextLine]:
    stack: list[Any] = [layout]
    seen = 0
    while stack:
        node = stack.pop()
        seen += 1
        if seen > MAX_NODES_PER_PAGE:
            raise RuntimeError("page layout too large")
        if isinstance(node, LTTextLine):
            yield node
        elif hasattr(node, "__iter__"):
            stack.extend(reversed(list(node)))


def text_in_regions(lines: Iterable[LTTextLine], regions: Sequence[Rect]) -> str:
    pieces = [p for line in lines if (p := _line_piece(line, regions)) is not None]
    return _join(pieces)


@dataclass(frozen=True)
class Request:
    """Links on one page that need text. ``regions[i]`` is in default user space."""

    page_index: int
    page_objid: int
    regions: list[list[Rect]]


def extract(path: Path, requests: Sequence[Request]) -> dict[tuple[int, int], str | None]:
    """Text for each requested link, keyed by ``(page_index, i)``.

    A missing key means the page could not be read (pdfminer failed or the page did not match).
    A None value means the link has no usable text. Only the requested pages are interpreted,
    in one pass over the file.
    """
    from pdfminer.converter import PDFPageAggregator

    wanted = {r.page_index: r for r in requests}
    out: dict[tuple[int, int], str | None] = {}
    if not wanted:
        return out
    rsrc = PDFResourceManager()
    device = PDFPageAggregator(rsrc, laparams=_LAPARAMS)
    interp = PDFPageInterpreter(rsrc, device)
    with path.open("rb") as fh:
        try:
            for index, page in enumerate(PDFPage.get_pages(fh, check_extractable=False)):
                req = wanted.get(index)
                if req is None:
                    if index >= max(wanted):
                        break
                    continue
                if page.pageid != req.page_objid:
                    continue
                try:
                    interp.process_page(page)
                    lines = list(_text_lines(device.get_result()))
                    rotate = page.rotate if page.rotate in (90, 180, 270) else 0
                    mediabox = page.mediabox
                    for i, regions in enumerate(req.regions):
                        moved = [to_layout_space(r, mediabox, rotate) for r in regions]
                        out[(index, i)] = clean_text(text_in_regions(lines, moved))
                except Exception:  # noqa: S112  (a page pdfminer cannot read: no text for it)
                    continue
        except Exception:  # noqa: S110  (a file pdfminer cannot read: keep what we have)
            pass
    return out


def uri_of(annot: Any) -> str | None:
    """The ``/A /URI`` string of a link, if the action is a URI action. Never followed."""
    action = get(annot, "/A")
    if get(action, "/S") != pikepdf.Name.URI:
        return None
    value = get(action, "/URI")
    if not isinstance(value, pikepdf.String):
        return None
    try:
        return clean_uri(str(value))
    except Exception:
        return None

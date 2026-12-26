"""The columns of a table as its vertical ruling lines draw them, for ``table-span``.

Paths are read with the classification of ``artifacts-graphics``, whether they are tagged or
not. Everything here is in pdfminer's layout space, so a turned page reads as it looks.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._artifact_scan import (
    MAX_DOCUMENT_OPERATORS,
    MAX_OPERATORS,
    MIN_LINE,
    THIN,
    Budget,
    PageScan,
    scan_page,
)
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._util import inherited

MAX_PIECES = 100_000  # vertical pieces of one page
_DROPPED = frozenset(("BMC", "BDC", "EMC", "Do"))  # nothing a path's shape depends on
# Points. Borders are drawn as pieces that meet or overlap, within half a point of each other.
JOIN = 1.0
# Points a line may stop short of the text box of its row: the box holds the whole font size,
# so it reaches past the letters and, in a tight row, past the cell.
REACH = 2.0

Rule = tuple[float, float, float]  # x, bottom, top


class Unproven(Exception):
    """The lines do not prove the columns, for this reason."""


def scan_paths(
    instructions: Sequence[Any], resources: Any, budget: Budget
) -> tuple[PageScan, list[int]]:
    """:func:`scan_page` over every painted path of the page, marked or not. The second value
    maps the instruction indexes of the result back to those of ``instructions``."""
    kept = [
        i
        for i, instr in enumerate(instructions)
        if not isinstance(instr, pikepdf.ContentStreamInstruction)
        or str(instr.operator) not in _DROPPED
    ]
    return scan_page([instructions[i] for i in kept], resources, budget, {}), kept


def _pieces(scan: PageScan) -> list[Rect]:
    """The boxes of what can be part of a vertical line: thin lines and rectangles, short
    ones and corner squares included, and the sides of stroked rectangles."""
    boxes = [s.bbox for s in [*scan.thin, *scan.tiny]]
    boxes += [s.bbox for s, label in scan.left_spans if label in ("short", "sliver")]
    for span in scan.frames:
        x0, y0, x1, y1 = span.bbox
        boxes += [(x0, y0, x0, y1), (x1, y0, x1, y1)]
    return boxes


def vertical_rules(boxes: list[Rect]) -> list[Rule]:
    """Join the pieces that are one above the other into lines."""
    upright = sorted(
        ((b[0] + b[2]) / 2, b[1], b[3])
        for b in boxes
        if b[2] - b[0] <= THIN and (b[3] - b[1] >= b[2] - b[0])
    )
    columns: list[list[Rule]] = []
    for piece in upright:
        if columns and piece[0] - columns[-1][0][0] <= JOIN:
            columns[-1].append(piece)
        else:
            columns.append([piece])
    out: list[Rule] = []
    for column in columns:
        x = sum(p[0] for p in column) / len(column)
        column.sort(key=lambda p: p[1])
        low, high = column[0][1], column[0][2]
        for _, y0, y1 in column[1:]:
            if y0 > high + JOIN:
                out.append((x, low, high))
                low = y0
            high = max(high, y1)
        out.append((x, low, high))
    return [r for r in out if r[2] - r[1] >= MIN_LINE]


def read_pages(
    pdf: pikepdf.Pdf, ctx: Context, wanted: set[int]
) -> dict[int, tuple[list[Rule], dict[int, list[Rect]]]]:
    """For each page that can be read: its vertical lines and the boxes of the visible text of
    each MCID."""
    bounds = bounds_of(pdf, ctx)
    ask = {i: pdf.pages[i].obj.objgen[0] for i in sorted(wanted) if bounds.problem([i]) is None}
    try:
        text = _mcidtext.extract(ctx.source, ask)
    except Exception:
        return {}
    out: dict[int, tuple[list[Rule], dict[int, list[Rect]]]] = {}
    left = MAX_DOCUMENT_OPERATORS
    for index, glyphs in text.items():
        if left <= 0:
            break
        allowed = min(MAX_OPERATORS, left)
        budget = Budget(allowed)
        try:
            page = pdf.pages[index]
            instructions = list(pikepdf.parse_content_stream(page))
            scan, _ = scan_paths(instructions, inherited(page.obj, "/Resources"), budget)
            boxes = _pieces(scan)
            if scan.problem is None and len(boxes) <= MAX_PIECES:
                per_mcid: dict[int, list[Rect]] = {}
                for glyph in glyphs.glyphs:
                    if glyph.mcid is not None and glyph.box is not None and not glyph.blank:
                        per_mcid.setdefault(glyph.mcid, []).append(glyph.box)
                out[index] = vertical_rules(glyphs.regions(boxes)), per_mcid
        except Exception:  # noqa: S110  (a page left out is a table left alone)
            pass
        left -= allowed - max(budget.left, 0)
    return out


def _boundaries(rules: list[Rule], cells: list[Rect | None]) -> list[float]:
    """The lines that cross a row whose cells have these text boxes; the row must have one
    interval per cell, with the text of each cell inside its own."""
    boxes = [b for b in cells if b is not None]
    low, high = min(b[1] for b in boxes), max(b[3] for b in boxes)
    found: list[float] = []
    for x, y0, y1 in rules:
        if min(y1, high) - max(y0, low) <= REACH:
            continue
        if y0 > low + REACH or y1 < high - REACH:
            raise Unproven("a line stops inside a row")
        found.append(x)
    if len(found) != len(cells) + 1:
        raise Unproven("the lines around a row do not make one space for each cell")
    for box, left, right in zip(cells, found, found[1:], strict=False):
        if box is not None and (box[0] < left - JOIN or box[2] > right + JOIN):
            raise Unproven("the text of a cell is not between its lines")
    return found


def column_spans(
    rows: list[list[tuple[int, Rect] | None]], rules: dict[int, list[Rule]]
) -> list[list[int]]:
    """The number of columns each cell covers. ``rows`` holds, for each cell, its page and the
    box of its visible text, or None if it shows none. Raises :class:`Unproven`."""
    found: list[list[float] | None] = []
    for row in rows:
        shown = [c for c in row if c is not None]
        if not shown:
            found.append(None)
            continue
        if len({page for page, _ in shown}) != 1:
            raise Unproven("a row is on two pages")
        boxes = [None if c is None else c[1] for c in row]
        found.append(_boundaries(rules.get(shown[0][0], []), boxes))
    grid: list[float] = []
    for x in sorted(x for bounds in found if bounds is not None for x in bounds):
        if not grid or x - grid[-1] > JOIN:
            grid.append(x)
    if len(grid) < 3:
        raise Unproven("the lines do not draw two or more columns")
    width = len(grid) - 1

    def column(x: float) -> int:
        return min(range(len(grid)), key=lambda i: abs(grid[i] - x))

    spans: list[list[int] | None] = []
    for bounds in found:
        if bounds is None:
            spans.append(None)
            continue
        at = [column(x) for x in bounds]
        if at[0] != 0 or at[-1] != width or len(set(at)) != len(at):
            raise Unproven("a row does not cover the whole width of the table")
        spans.append([b - a for a, b in itertools.pairwise(at)])
    out: list[list[int]] = []
    for r, row in enumerate(rows):
        own = spans[r]
        if own is None and len(row) == width:
            own = [1] * width
        if own is None:  # as the nearest rows with as many cells have it, on both sides
            alike = [(i, s) for i, s in enumerate(spans) if s is not None and len(s) == len(row)]
            above = next((s for i, s in reversed(alike) if i < r), None)
            below = next((s for i, s in alike if i > r), None)
            if above is None or above != below:
                raise Unproven("the columns of a row with no text are not known")
            own = above
        out.append(own)
    return out

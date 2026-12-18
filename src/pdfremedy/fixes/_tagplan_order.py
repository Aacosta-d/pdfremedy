"""Does the content-stream order of the blocks of a page agree with the page layout?

The blocks, in the order the file draws them, must go down the page. Two moves are allowed
besides "down":

- to the right on the same row, between short blocks (cells of a table, a label and its value);
- up and to the right, into a new column, when the columns are clean: at most
  ``MAX_COLUMNS`` of similar width, separated by a gutter of at least ``MIN_GUTTER`` points,
  each read fully before the next and starting level with the one before.

Blocks that span most of the text width (a title, a footnote) split the page into bands that
are checked one after the other. Anything else refuses the page, with the reason.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field

from pdfremedy.fixes._tagplan_blocks import Block

MAX_COLUMNS = 3
MIN_GUTTER = 12.0  # points between two columns
COLUMN_WIDTH_RATIO = 0.6  # the narrowest column over the widest
COLUMN_TOP_TOL = 3.0  # of the font size: how far apart the tops of two columns may be
WIDE_FRACTION = 0.75  # of the text width: a block this wide is a band of its own
DOWN_TOL = 0.5  # of the font size: how far a block "below" may rise into the one before
ROW_MAX_LINES = 2  # most lines of a block that sits on a row with another
ROW_OVERLAP = 0.5  # of the shorter block: vertical overlap that makes two blocks one row
OVERLAP_AREA = 0.25  # of the smaller block: overlap that means text is on top of text
MAX_OVERLAP_CHECKS = 2_000_000


@dataclass
class _Column:
    x0: float
    x1: float
    top: float
    count: int = 0

    def grow(self, b: Block) -> None:
        self.x0 = min(self.x0, b.bbox[0])
        self.x1 = max(self.x1, b.bbox[2])
        self.count += 1


@dataclass
class Order:
    reason: str | None = None
    columns: int = 1
    bands: list[list[Block]] = field(default_factory=lambda: [])
    ranges: list[tuple[float, float]] = field(default_factory=lambda: [])
    """x range of each column, merged over the bands, when the page has more than one."""


def _overlap_problem(blocks: Sequence[Block]) -> str | None:
    """Text on top of other text: boxes that share a quarter of the smaller one."""
    by_top = sorted(blocks, key=lambda b: (-b.bbox[3], b.bbox[0], b.order))
    checks = 0
    for i, a in enumerate(by_top):
        for b in by_top[i + 1 :]:
            if b.bbox[3] < a.bbox[1]:
                break  # every later one is lower than all of a
            checks += 1
            if checks > MAX_OVERLAP_CHECKS:
                return "too many blocks to compare"
            w = min(a.bbox[2], b.bbox[2]) - max(a.bbox[0], b.bbox[0])
            h = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
            if w <= 0 or h <= 0:
                continue
            area_a = (a.bbox[2] - a.bbox[0]) * (a.bbox[3] - a.bbox[1])
            area_b = (b.bbox[2] - b.bbox[0]) * (b.bbox[3] - b.bbox[1])
            if w * h > OVERLAP_AREA * min(area_a, area_b):
                return "text overlaps other text"
    return None


def _same_row(a: Block, b: Block) -> bool:
    h = min(a.bbox[3] - a.bbox[1], b.bbox[3] - b.bbox[1])
    v = min(a.bbox[3], b.bbox[3]) - max(a.bbox[1], b.bbox[1])
    return h > 0 and v >= ROW_OVERLAP * h


def _band(blocks: Sequence[Block]) -> tuple[str | None, int, list[tuple[float, float]]]:
    """Check one band of narrow blocks. Returns (reason, columns, column x ranges)."""
    cols: list[_Column] = []
    prev: Block | None = None
    for b in blocks:
        x0, x1, y1 = b.bbox[0], b.bbox[2], b.bbox[3]
        if prev is None:
            cols.append(_Column(x0, x1, y1, 0))
        else:
            cur = cols[-1]
            if y1 <= prev.bbox[1] + DOWN_TOL * prev.size:
                pass  # below the block before
            elif (
                _same_row(prev, b)
                and x0 >= prev.bbox[2] - 0.5 * prev.size
                and prev.lines <= ROW_MAX_LINES
                and b.lines <= ROW_MAX_LINES
            ):
                pass  # next to it, on the same row
            elif x0 >= cur.x1 + MIN_GUTTER:
                if abs(y1 - cur.top) > COLUMN_TOP_TOL * prev.size:
                    return f"column starts at a different height at block {b.order}", len(cols), []
                if len(cols) >= MAX_COLUMNS:
                    return "more than three columns", len(cols), []
                cols.append(_Column(x0, x1, y1, 0))
            elif x0 >= cur.x1:
                return f"columns too close together at block {b.order}", len(cols), []
            elif x0 >= prev.bbox[2]:
                return "interleaved columns", len(cols), []
            else:
                return f"jumps back up the page at block {b.order}", len(cols), []
        cols[-1].grow(b)
        prev = b
    for left, right in itertools.pairwise(cols):
        if right.x0 < left.x1 + MIN_GUTTER:
            return "interleaved columns", len(cols), []
    if len(cols) > 1:
        widths = [c.x1 - c.x0 for c in cols]
        if min(widths) < COLUMN_WIDTH_RATIO * max(widths):
            return "columns of different width", len(cols), []
    return None, len(cols), [(c.x0, c.x1) for c in cols] if len(cols) > 1 else []


def _merge(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for lo, hi in sorted(ranges):
        if out and lo <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], hi))
        else:
            out.append((lo, hi))
    return out


def check_order(blocks: Sequence[Block]) -> Order:
    """Verify the content order of the blocks (running headers and footers already left out)."""
    if not blocks:
        return Order()
    problem = _overlap_problem(blocks)
    if problem is not None:
        return Order(problem)
    left = min(b.bbox[0] for b in blocks)
    right = max(b.bbox[2] for b in blocks)
    wide_at = WIDE_FRACTION * (right - left)
    bands: list[list[Block]] = []
    wide_flags: list[bool] = []
    for b in blocks:
        wide = (b.bbox[2] - b.bbox[0]) >= wide_at
        if bands and not wide and not wide_flags[-1]:
            bands[-1].append(b)
        else:
            bands.append([b])
            wide_flags.append(wide)
    out = Order(bands=bands)
    floor: float | None = None
    for band, wide in zip(bands, wide_flags, strict=True):
        top = max(b.bbox[3] for b in band)
        if floor is not None and top > floor + DOWN_TOL * band[0].size:
            first = min(band, key=lambda b: b.order)
            out.reason = f"jumps back up the page at block {first.order}"
            return out
        reason, n, found = (None, 1, []) if wide else _band(band)
        out.columns = max(out.columns, n)
        out.ranges = _merge(out.ranges + found)
        if reason is not None:
            out.reason = reason
            return out
        floor = min(b.bbox[1] for b in band)
    return out

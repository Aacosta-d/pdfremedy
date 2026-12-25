"""Find candidates that sit next to a graphic that was left alone.

A candidate whose box, grown by ``REACH`` on every side, meets the boxes of ``NEIGHBOURS`` or
more untagged paths that were left alone is part of that graphic (a QR code, a chart, an
icon), not a rule or a border. One round only: the answer does not depend on the order, and a
candidate that is dropped does not count as a neighbour of another.
"""

from __future__ import annotations

from collections.abc import Sequence

from pdfremedy.fixes._artifact_shapes import Pairs
from pdfremedy.fixes._linktext import Rect

REACH = 3.0  # points, on every side
NEIGHBOURS = 3  # boxes left alone that make a graphic
CELL = 32.0  # points: side of a grid cell
MAX_CELLS = 64  # cells one box may cover; a bigger box is checked against every candidate
MAX_PAIRS = 2_000_000  # comparisons per page; past it every candidate is treated as near


def _cells(b: Rect) -> tuple[int, int, int, int]:
    return (int(b[0] // CELL), int(b[1] // CELL), int(b[2] // CELL), int(b[3] // CELL))


def near_graphics(
    candidates: Sequence[Rect], left: Sequence[Rect], pairs: Pairs | None = None
) -> set[int] | None:
    """Indexes of the ``candidates`` that sit next to ``NEIGHBOURS`` or more ``left`` boxes.
    None when the page needs more than ``MAX_PAIRS`` comparisons (treat every candidate as
    near). With ``pairs``, the comparisons also count against the document's budget."""
    grid: dict[tuple[int, int], list[int]] = {}
    big: list[int] = []
    for i, b in enumerate(left):
        x0, y0, x1, y1 = _cells(b)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > MAX_CELLS:
            big.append(i)
            continue
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                grid.setdefault((cx, cy), []).append(i)
    budget = MAX_PAIRS if pairs is None else max(min(MAX_PAIRS, pairs.left), 0)
    allowed = budget
    near: set[int] = set()
    for ci, c in enumerate(candidates):
        g = (c[0] - REACH, c[1] - REACH, c[2] + REACH, c[3] + REACH)
        x0, y0, x1, y1 = _cells(g)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > MAX_CELLS:
            seen = set(range(len(left)))
        else:
            seen = set(big)
            for cx in range(x0, x1 + 1):
                for cy in range(y0, y1 + 1):
                    seen.update(grid.get((cx, cy), ()))
        hits = 0
        for li in seen:
            budget -= 1
            if budget < 0:
                if pairs is not None:
                    pairs.take(allowed)
                return None
            b = left[li]
            if b[0] <= g[2] and b[2] >= g[0] and b[1] <= g[3] and b[3] >= g[1]:
                hits += 1
                if hits >= NEIGHBOURS:
                    near.add(ci)
                    break
    if pairs is not None:
        pairs.take(allowed - budget)
    return near

"""Find dense groups of parallel marks, such as barcodes, hatching and QR-like patterns.

Two candidates are neighbours when they run the same way (both horizontal or both vertical,
judged by their boxes), overlap along their length by at least half of the shorter one, and
sit at most ``GAP`` apart across. A group of ``DENSE`` or more neighbours chained together is
a pattern, not a rule or a border.
"""

from __future__ import annotations

from collections.abc import Sequence

from pdfremedy.fixes._linktext import Rect

GAP = 3.0  # points across
OVERLAP = 0.5  # of the shorter length
DENSE = 12  # members that make a pattern
MAX_PAIRS = 2_000_000  # comparisons per page; past it every candidate is treated as dense


def _find(parent: list[int], i: int) -> int:
    while parent[i] != i:
        parent[i] = parent[parent[i]]
        i = parent[i]
    return i


def _group(boxes: Sequence[Rect], horizontal: bool, budget: list[int]) -> list[list[int]]:
    """Connected groups (by index) of boxes that all run the same way."""
    if horizontal:
        items = [(b[0], b[2], b[1], b[3], i) for i, b in enumerate(boxes)]
    else:
        items = [(b[1], b[3], b[0], b[2], i) for i, b in enumerate(boxes)]
    items.sort(key=lambda t: t[2])  # by the low edge across
    parent = list(range(len(boxes)))
    for a, (alo, ahi, _, achi, ai) in enumerate(items):
        for blo, bhi, bclo, _, bi in items[a + 1 :]:
            if bclo > achi + GAP:
                break
            budget[0] -= 1
            if budget[0] < 0:
                return [list(range(len(boxes)))]
            along = min(ahi, bhi) - max(alo, blo)
            if along >= OVERLAP * min(ahi - alo, bhi - blo):
                parent[_find(parent, ai)] = _find(parent, bi)
    groups: dict[int, list[int]] = {}
    for i in range(len(boxes)):
        groups.setdefault(_find(parent, i), []).append(i)
    return list(groups.values())


def dense_groups(boxes: Sequence[Rect]) -> list[list[int]]:
    """Groups of ``DENSE`` or more parallel neighbours, as lists of indexes into ``boxes``."""
    budget = [MAX_PAIRS]
    out: list[list[int]] = []
    for horizontal in (True, False):
        mine = [i for i, b in enumerate(boxes) if ((b[2] - b[0]) >= (b[3] - b[1])) == horizontal]
        picked = [boxes[i] for i in mine]
        out.extend(
            [mine[j] for j in g] for g in _group(picked, horizontal, budget) if len(g) >= DENSE
        )
    return out

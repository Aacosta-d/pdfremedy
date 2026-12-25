"""Geometry for the corner and invisible-rectangle rules of ``artifacts-graphics``.

:class:`Underlay` answers whether anything was painted under a rectangle so far.
:func:`corners` picks the tiny rectangles that hang from a rule. Both look boxes up in a grid
and count their comparisons, so a hostile page costs a bounded amount of work; when the budget
runs out the answer is the one that leaves shapes alone.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from pdfremedy.fixes._linktext import Rect

CELL = 32.0  # points: side of a grid cell
FAR = 1e9  # points: no real page reaches this far
MAX_CELLS = 64  # cells one box may cover; a bigger box is compared with every query
MAX_PAIRS = 2_000_000  # comparisons per page and per question
MAX_ENTRIES = 500_000  # grid entries of the painted boxes of one page
OVERLAP = 0.15  # points: more than this in both directions and a box is over another
MIN_PAINT = 0.5  # points: a painted box thinner than this still marks a row of pixels
TOUCH = 0.1  # points: the largest gap between a corner and what it touches
MAX_CLUSTER = 8  # different tiny rectangles touching each other; more are a drawing


class Spent(Exception):
    """The comparison budget ran out."""


def _cells(box: Rect) -> tuple[int, int, int, int] | None:
    """The grid cells ``box`` covers, or None if it is too big (or absurd) to list them."""
    if not all(abs(v) < FAR for v in box):  # False for infinities and NaN too
        return None
    x0, y0, x1, y1 = (int(v // CELL) for v in box)
    return None if (x1 - x0 + 1) * (y1 - y0 + 1) > MAX_CELLS else (x0, y0, x1, y1)


class Grid:
    def __init__(self) -> None:
        self.boxes: list[Rect] = []
        self.entries = 0
        self.left = MAX_PAIRS
        self._cells: dict[tuple[int, int], list[int]] = {}
        self._big: list[int] = []

    def add(self, box: Rect) -> None:
        i = len(self.boxes)
        self.boxes.append(box)
        cells = _cells(box)
        if cells is None:
            self._big.append(i)
            self.entries += 1
            return
        x0, y0, x1, y1 = cells
        for cx in range(x0, x1 + 1):
            for cy in range(y0, y1 + 1):
                self._cells.setdefault((cx, cy), []).append(i)
                self.entries += 1

    def around(self, box: Rect) -> Iterator[int]:
        """Indexes of the boxes that may meet ``box`` (some more than once)."""
        cells = _cells(box)
        if cells is None:
            found: list[Sequence[int]] = [range(len(self.boxes))]
        else:
            x0, y0, x1, y1 = cells
            found = [self._big]
            for cx in range(x0, x1 + 1):
                for cy in range(y0, y1 + 1):
                    self.left -= 1
                    found.append(self._cells.get((cx, cy), ()))
        for group in found:
            for i in group:
                self.left -= 1
                if self.left < 0:
                    raise Spent
                yield i


def over(a: Rect, b: Rect) -> bool:
    """The two boxes share more than ``OVERLAP`` across and up."""
    return (
        min(a[2], b[2]) - max(a[0], b[0]) > OVERLAP and min(a[3], b[3]) - max(a[1], b[1]) > OVERLAP
    )


def grown(box: Rect, by: float) -> Rect:
    return (box[0] - by, box[1] - by, box[2] + by, box[3] + by)


def _painted(box: Rect) -> Rect:
    x = max(MIN_PAINT - (box[2] - box[0]), 0.0) / 2
    y = max(MIN_PAINT - (box[3] - box[1]), 0.0) / 2
    return (box[0] - x, box[1] - y, box[2] + x, box[3] + y)


class Underlay:
    """The boxes of everything painted so far on a page."""

    def __init__(self) -> None:
        self.anything = False
        """Something was painted, text included."""
        self._pending: list[Rect] = []
        self._grid = Grid()
        self._blind = False

    def add(self, box: Rect | None) -> None:
        """Paint ``box``; None is paint whose place is not known: it is under everything."""
        self.anything = True
        if box is None:
            self._blind = True
        elif not self._blind:
            self._pending.append(_painted(box))

    def clear(self, box: Rect) -> bool:
        """True if no painted box is under ``box``."""
        if self._blind:
            return False
        for b in self._pending:
            self._grid.add(b)
            if self._grid.entries > MAX_ENTRIES:
                self._blind = True
                return False
        self._pending.clear()
        try:
            return not any(over(box, self._grid.boxes[i]) for i in self._grid.around(box))
        except Spent:
            self._blind = True
            return False


def _touch(a: Rect, b: Rect) -> bool:
    return (
        max(a[0], b[0]) - min(a[2], b[2]) <= TOUCH + 1e-6
        and max(a[1], b[1]) - min(a[3], b[3]) <= TOUCH + 1e-6
    )


def corners(tiny: Sequence[Rect], lines: Sequence[Rect]) -> set[int]:
    """Indexes of the ``tiny`` rectangles that touch one of ``lines``, directly or through
    other tiny ones. A group of more than ``MAX_CLUSTER`` different ones is a drawing and is
    left out. Empty when the page needs more comparisons than the budget."""
    if not tiny or not lines:
        return set()
    rules, dots = Grid(), Grid()
    for b in lines:
        rules.add(b)
    # equal rectangles painted twice are one place
    places: dict[Rect, list[int]] = {}
    for i, b in enumerate(tiny):
        place = (round(b[0], 2), round(b[1], 2), round(b[2], 2), round(b[3], 2))
        places.setdefault(place, []).append(i)
    keys = list(places)
    for b in keys:
        dots.add(b)
    out: set[int] = set()
    seen: set[int] = set()
    try:
        for start in range(len(keys)):
            if start in seen:
                continue
            seen.add(start)
            group = [start]
            anchored = False
            for k in group:  # grows while it is walked
                reach = grown(keys[k], TOUCH)
                anchored = anchored or any(
                    _touch(keys[k], rules.boxes[i]) for i in rules.around(reach)
                )
                for j in dots.around(reach):
                    if j not in seen and _touch(keys[k], dots.boxes[j]):
                        seen.add(j)
                        group.append(j)
            if anchored and len(group) <= MAX_CLUSTER:
                out.update(i for k in group for i in places[keys[k]])
    except Spent:
        return set()
    return out

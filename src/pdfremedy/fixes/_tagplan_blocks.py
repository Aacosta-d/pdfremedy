"""Group the characters of a page into lines and text blocks, in content-stream order.

The order of the blocks is the order in which the file draws them. Nothing is sorted by
position here: whether that order is a sane reading order is decided by ``_tagplan_order``.

A segment is a run of characters of one operator on one baseline without a big gap. A line is a
run of segments on one baseline that go left to right. A block is a run of lines that go down the
page, overlap in x, have about the same size and are not further apart than a paragraph gap.
Text operators whose segments end up in different blocks cannot be split without rewriting the
string, so those blocks are merged.
"""

from __future__ import annotations

import bisect
import itertools
import math
import statistics
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._tagplan_read import Ch

BASELINE_TOL = 0.5  # of the font size: letters this far apart vertically are on one line
SEGMENT_GAP = 3.0  # of the font size: a wider gap inside one line starts a new segment
BLOCK_GAP = 1.5  # of the page's line spacing: a wider step down starts a new block
SIZE_CHANGE = 0.15  # relative: a bigger change of font size starts a new block
MIN_STEP = 0.3  # of the font size: a smaller step down is the same row, not the next line
MAX_STEP = 3.0  # of the font size: the line spacing measured on the page stays under this
MAX_BLOCKS_PER_PAGE = 5_000
BOLD_GAP = 1.3  # of the line spacing: the space above a bold line that starts a block


def size_class(size: float) -> float:
    """A font size rounded to 0.5 pt."""
    return round(size * 2) / 2


class TooManyBlocks(Exception):
    pass


@dataclass(frozen=True)
class Piece:
    """The characters of one operator on one line: its operator index and box."""

    op: int
    bbox: Rect
    text: str = ""
    """The text of the piece, without the spaces at its ends."""


@dataclass(frozen=True)
class LineData:
    bbox: Rect
    pieces: tuple[Piece, ...]
    """In content order, which is left to right on the line."""
    stats: tuple[tuple[float, int, int], ...] = ()
    """Per font size (rounded to 0.5 pt): letters, and how many of them are in a bold font."""


@dataclass(frozen=True)
class Unit:
    """One marked-content unit: the instructions from ``first`` to ``last`` (the operators
    that draw it and what lies between them), never crossing a BT or ET."""

    first: int
    last: int
    bbox: Rect
    fragment: bool = False
    """A short fragment attached to a line of another block."""
    pieces: tuple[tuple[int, Piece], ...] = ()
    """The pieces of the unit in reading order, each with the index of its line in the block."""


@dataclass(frozen=True)
class Item:
    """A list item: ``label`` holds the units of the label (none when the label shares an
    operator with the text), ``body`` the rest."""

    label: tuple[Unit, ...]
    body: tuple[Unit, ...]


@dataclass(eq=False)
class ListPlan:
    items: list[Item] = field(default_factory=lambda: [])


@dataclass(frozen=True)
class Part:
    """Some lines of a block: paragraph ``units``, or (``units`` empty) the list ``lst``, which
    may go on in the next blocks."""

    units: tuple[Unit, ...] = ()
    lst: ListPlan | None = None


@dataclass
class Block:
    order: int
    bbox: Rect
    """In pdfminer's page space (origin bottom left, as the reader sees the page)."""
    text: str
    size: float
    """Dominant font size, in points."""
    lines: int
    ops: tuple[int, ...]
    """Indexes of the text-showing operators of the block, in content order."""
    forms: tuple[int, ...] = ()
    """The operators of ``ops`` that are a ``Do`` of a form XObject drawing text."""
    artifact: bool = False
    """Set by the running header and footer detection."""
    placed: bool = False
    """Ordered by its position (a one-line text in the margin), not by content order."""
    line_data: tuple[LineData, ...] = ()
    candidate: bool = False
    """A fragment that could attach to a line of another block: at most a few letters on one
    line whose glyphs touch no other glyph."""
    attached_to: int | None = None
    """Order of the block whose line this fragment was attached to."""
    rotated: bool = False
    """A single rotated line in a side margin, placed at the end of the page's order."""
    units: tuple[Unit, ...] = ()
    """The marked-content units of the block in reading order (line, then x)."""
    original: tuple[Any, ...] | None = None
    """What the block was before it took the units of the heading after it."""
    rejected: str = ""
    """Why a block that looked like a heading by size or boldness was left a paragraph."""
    absorbed: bool = False
    """Its units were given to the heading block before it, which now holds both."""
    role: str = "P"
    """``P``, or ``H1`` to ``H3`` when the whole block is a heading."""
    parts: tuple[Part, ...] = ()
    """When lists take some of the block's lines: its content in order, as paragraph parts and
    items of lists. Empty when the block is one element."""

    @property
    def first(self) -> int:
        return self.ops[0]

    @property
    def last(self) -> int:
        return self.ops[-1]


@dataclass
class _Segment:
    chars: list[Ch] = field(default_factory=lambda: [])
    op: int = -1

    def add(self, ch: Ch) -> None:
        self.chars.append(ch)

    @property
    def solid(self) -> list[Ch]:
        return [c for c in self.chars if not c.blank]


@dataclass
class _Line:
    segs: list[_Segment]
    x0: float
    x1: float
    y0: float
    y1: float
    base: float
    size: float
    text: str
    bold: bool = False
    """Every letter is in a bold font."""


def _line_data(ln: _Line) -> LineData:
    pieces: list[Piece] = []
    stats: dict[float, list[int]] = {}
    for seg in ln.segs:
        solid = seg.solid
        pieces.append(
            Piece(
                seg.op,
                (
                    min(c.x0 for c in solid),
                    min(c.y0 for c in solid),
                    max(c.x1 for c in solid),
                    max(c.y1 for c in solid),
                ),
                "".join(c.text for c in seg.chars).strip(),
            )
        )
        for c in solid:
            got = stats.setdefault(size_class(c.size), [0, 0])
            got[0] += len(c.text)
            got[1] += len(c.text) if c.bold else 0
    return LineData(
        (ln.x0, ln.y0, ln.x1, ln.y1),
        tuple(pieces),
        tuple((k, v[0], v[1]) for k, v in sorted(stats.items())),
    )


def _size_of(chars: list[Ch]) -> float:
    counts = Counter(round(c.size, 1) for c in chars)
    return max(counts, key=lambda k: (counts[k], k))


def _segments(chars: list[Ch]) -> list[_Segment]:
    out: list[_Segment] = []
    cur: _Segment | None = None
    prev: Ch | None = None
    for ch in chars:
        solid = not ch.blank
        if cur is not None and prev is not None and solid:
            size = max(ch.size, 1e-3)
            if (
                ch.op != cur.op
                or abs(ch.base - prev.base) > BASELINE_TOL * size
                or ch.x0 - prev.x1 > SEGMENT_GAP * size
                or ch.x0 < prev.x0 - size
            ):
                cur = None
        if cur is None:
            if not solid:
                continue  # a space before any letter of the segment
            cur = _Segment(op=ch.op)
            out.append(cur)
        cur.add(ch)
        if solid:
            prev = ch
    return out


def _make_line(segs: list[_Segment]) -> _Line:
    solid = [c for s in segs for c in s.solid]
    text = " ".join("".join(c.text for c in s.chars).strip() for s in segs)
    return _Line(
        segs,
        min(c.x0 for c in solid),
        max(c.x1 for c in solid),
        min(c.y0 for c in solid),
        max(c.y1 for c in solid),
        statistics.median(c.base for c in solid),
        _size_of(solid),
        text,
        all(c.bold for c in solid),
    )


class _Growing:
    """A line still being read: what the next segment is compared with, kept up to date
    without going over the whole line again (a file may draw each letter on its own)."""

    def __init__(self) -> None:
        self.segs: list[_Segment] = []
        self.x1: float | None = None
        self.bases: list[float] = []  # sorted
        self.unsorted: list[float] = []
        self.unsortable = False  # a base is not a number
        self.sizes: Counter[float] = Counter()

    def add(self, seg: _Segment, solid: list[Ch]) -> None:
        self.segs.append(seg)
        for c in solid:
            self.x1 = c.x1 if self.x1 is None else max(self.x1, c.x1)
            bisect.insort(self.bases, c.base)
            self.unsorted.append(c.base)
            self.unsortable = self.unsortable or math.isnan(c.base)
            self.sizes[round(c.size, 1)] += 1

    @property
    def base(self) -> float:
        if self.unsortable:
            return statistics.median(self.unsorted)
        middle = len(self.bases) // 2
        if len(self.bases) % 2:
            return self.bases[middle]
        return (self.bases[middle - 1] + self.bases[middle]) / 2

    @property
    def size(self) -> float:
        return max(self.sizes, key=lambda k: (self.sizes[k], k))


def _lines(segments: list[_Segment]) -> list[_Line]:
    out: list[_Growing] = []
    for seg in segments:
        solid = seg.solid
        if not solid:
            continue
        x0 = min(c.x0 for c in solid)
        base = statistics.median(c.base for c in solid)
        size = _size_of(solid)
        cur = out[-1] if out else None
        if (
            cur is not None
            and cur.x1 is not None
            and abs(base - cur.base) <= BASELINE_TOL * min(size, cur.size)
            and x0 >= cur.x1 - 0.5 * size
            and x0 - cur.x1 <= SEGMENT_GAP * size
        ):
            cur.add(seg, solid)
            continue
        out.append(_Growing())
        out[-1].add(seg, solid)
    return [_make_line(line.segs) for line in out]


def _spacing(lines: list[_Line]) -> float:
    """The usual distance between the baselines of consecutive lines of the body text."""
    if not lines:
        return 12.0
    sizes: Counter[float] = Counter()
    for ln in lines:
        sizes[round(ln.size, 1)] += len(ln.text)
    body = max(sizes, key=lambda k: (sizes[k], k))
    steps: list[float] = []
    for a, b in itertools.pairwise(lines):
        step = a.base - b.base
        if (
            abs(round(b.size, 1) - body) <= SIZE_CHANGE * body
            and abs(round(a.size, 1) - body) <= SIZE_CHANGE * body
            and MIN_STEP * body < step < MAX_STEP * body
            and b.x0 <= a.x1
            and b.x1 >= a.x0
        ):
            steps.append(step)
    return statistics.median(steps) if steps else 1.2 * body


def _bold_edge(block: list[_Line], ln: _Line, step: float, spacing: float) -> bool:
    """A change between bold and regular lines that starts a new block: a bold line with extra
    space above it, or regular text after a block that is bold from its first line. A whole
    bold line inside a paragraph with normal spacing does not split it."""
    if ln.bold == block[-1].bold:
        return False
    if ln.bold:
        return step >= BOLD_GAP * spacing
    return all(b.bold for b in block)


def _joins(block: list[_Line], ln: _Line, spacing: float) -> bool:
    prev = block[-1]
    step = prev.base - ln.base
    size = prev.size
    bx0 = min(b.x0 for b in block)
    bx1 = max(b.x1 for b in block)
    return (
        step > MIN_STEP * size
        and step <= BLOCK_GAP * spacing
        and abs(ln.size - prev.size) <= SIZE_CHANGE * max(ln.size, prev.size)
        and not _bold_edge(block, ln, step, spacing)
        and ln.x0 <= bx1
        and ln.x1 >= bx0
    )


def build_blocks(chars: list[Ch]) -> tuple[list[Block], int, set[int]]:
    """The blocks of a page in content order, how many blocks were merged because one
    operator's text fell into two of them, and the form operators whose text fell into more than
    one block before merging (such a form is not one block)."""
    lines = _lines(_segments(chars))
    spacing = _spacing(lines)
    groups: list[list[_Line]] = []
    for ln in lines:
        if groups and _joins(groups[-1], ln, spacing):
            groups[-1].append(ln)
        else:
            groups.append([ln])
            if len(groups) > MAX_BLOCKS_PER_PAGE:
                raise TooManyBlocks
    # an operator split over several blocks: join those blocks (they are neighbours in order)
    block_of: dict[int, int] = {}
    split_forms: set[int] = set()
    form_base: dict[int, float] = {}
    parent = list(range(len(groups)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for bi, group in enumerate(groups):
        for ln in group:
            for seg in ln.segs:
                other = block_of.setdefault(seg.op, bi)
                base = statistics.median(c.base for c in seg.solid)
                if seg.chars[0].form:
                    form_base.setdefault(seg.op, base)
                if other != bi:
                    # pieces of a form on one baseline are merged like any operator's; pieces
                    # on different baselines are different blocks
                    size = max(c.size for c in seg.solid)
                    if seg.chars[0].form and abs(base - form_base[seg.op]) > BASELINE_TOL * size:
                        split_forms.add(seg.op)
                    # also everything between them, to keep the blocks one range
                    first = min(other, bi)
                    for k in range(first, max(other, bi) + 1):
                        ra, rb = find(k), find(first)
                        parent[max(ra, rb)] = min(ra, rb)
    merged: dict[int, list[_Line]] = {}
    for bi, group in enumerate(groups):
        merged.setdefault(find(bi), []).extend(group)
    merges = len(groups) - len(merged)
    blocks: list[Block] = []
    for key in sorted(merged):
        group = merged[key]
        solid = [c for ln in group for s in ln.segs for c in s.solid]
        ops = sorted({c.op for c in solid})
        blocks.append(
            Block(
                len(blocks),
                (
                    min(c.x0 for c in solid),
                    min(c.y0 for c in solid),
                    max(c.x1 for c in solid),
                    max(c.y1 for c in solid),
                ),
                " ".join(ln.text for ln in group),
                _size_of(solid),
                len(group),
                tuple(ops),
                forms=tuple(sorted({c.op for c in solid if c.form})),
                line_data=tuple(_line_data(ln) for ln in group),
            )
        )
    return blocks, merges, split_forms

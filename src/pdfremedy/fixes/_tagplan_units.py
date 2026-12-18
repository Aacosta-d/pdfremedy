"""Inline fragments and the marked-content units of each block.

A fragment is a block of at most ``MAX_FRAGMENT_CHARS`` letters on one line whose glyphs touch no
other glyph: a list label in a hanging indent, a superscript such as "th", a ")" or "Date:"
drawn later than the line it belongs to. Content order says nothing about where it goes, so it
is attached to the line of another block that it sits on (its box overlaps the line's band by
at least ``ATTACH_OVERLAP`` of its height and lies within ``MAX_ATTACH_GAP`` font sizes of the
line) and read in that line, by x position. It leaves the reading-order check.

Every block ends with an ordered list of units, each one a run of operators that a later step
wraps in one marked-content sequence. Units never cross a text object (BT to ET), never hold
the text of another block, and never split an operator: a page where that cannot be done is
refused.
"""

from __future__ import annotations

import bisect
from collections.abc import Sequence

from pdfremedy.fixes._tagplan_blocks import Block, Piece, Unit
from pdfremedy.fixes._tagplan_read import Ch

MAX_FRAGMENT_CHARS = 4
ATTACH_OVERLAP = 0.5  # of the fragment's height: how much of it must lie in the line's band
MAX_ATTACH_GAP = 2.0  # of the fragment's font size: how far from the line it may sit sideways
GLYPH_TOL = 0.5  # points: glyph boxes are shrunk by this on every side before they are compared
MAX_GLYPH_CHECKS = 20_000_000

FRAGMENT_INSIDE = "a fragment lies inside the text of its line"
FRAGMENT_SPLIT = "a fragment would split a text operator"
UNIT_SPLIT = "a text operator would have to be split between units"


def mark_candidates(blocks: Sequence[Block], chars: Sequence[Ch]) -> None:
    """Set ``candidate`` on the blocks that may attach: one line, few letters, no glyph
    overlap with other text."""
    pool = sorted((c for c in chars if not c.blank), key=lambda c: c.x0)
    xs = [c.x0 for c in pool]
    widest = max((c.x1 - c.x0 for c in pool), default=0.0)
    budget = MAX_GLYPH_CHECKS
    for b in blocks:
        if b.lines != 1 or b.forms or len("".join(b.text.split())) > MAX_FRAGMENT_CHARS:
            continue
        mine = set(b.ops)
        clear = True
        for c in (c for c in pool if c.op in mine and b.bbox[0] <= c.x0 <= b.bbox[2]):
            lo = bisect.bisect_left(xs, c.x0 - widest)
            hi = bisect.bisect_right(xs, c.x1)
            budget -= hi - lo
            if budget < 0:
                return
            for o in pool[lo:hi]:
                if o.op in mine:
                    continue
                w = min(c.x1, o.x1) - max(c.x0, o.x0) - 2 * GLYPH_TOL
                h = min(c.y1, o.y1) - max(c.y0, o.y0) - 2 * GLYPH_TOL
                if w > 0 and h > 0:
                    clear = False
                    break
            if not clear:
                break
        b.candidate = clear


def _column(ranges: Sequence[tuple[float, float]], x0: float, x1: float) -> int:
    """The column whose range is nearest to the centre of a box (0 when there is one column)."""
    mid = (x0 + x1) / 2
    return min(
        range(len(ranges)),
        key=lambda i: max(0.0, ranges[i][0] - mid, mid - ranges[i][1]),
        default=0,
    )


def _target(
    frag: Block, targets: Sequence[Block], ranges: Sequence[tuple[float, float]] = ()
) -> tuple[Block, int] | None:
    """The block and line index the fragment sits on, the closest one sideways. With several
    columns, only a line in the fragment's own column."""
    mine = _column(ranges, frag.bbox[0], frag.bbox[2]) if ranges else 0
    x0, y0, x1, y1 = frag.bbox
    height = max(y1 - y0, 1e-6)
    best: tuple[float, int, int] | None = None
    found: dict[int, Block] = {}
    for b in targets:
        found[b.order] = b
        for li, line in enumerate(b.line_data):
            lb = line.bbox
            if ranges and _column(ranges, lb[0], lb[2]) != mine:
                continue
            overlap = min(y1, lb[3]) - max(y0, lb[1])
            if overlap < ATTACH_OVERLAP * height:
                continue
            gap = max(0.0, lb[0] - x1, x0 - lb[2])
            if gap > MAX_ATTACH_GAP * frag.size:
                continue
            key = (gap, b.order, li)
            if best is None or key < best:
                best = key
    if best is None:
        return None
    return found[best[1]], best[2]


def attach_fragments(
    blocks: Sequence[Block], ranges: Sequence[tuple[float, float]] = ()
) -> dict[tuple[int, int], list[Block]]:
    """Attach the candidates that sit on a line. Returns the fragments per (block order, line
    index); the fragments get ``attached_to``."""
    targets = [b for b in blocks if not b.candidate and not b.artifact and not b.rotated]
    out: dict[tuple[int, int], list[Block]] = {}
    for b in blocks:
        if not b.candidate or b.artifact:
            continue
        hit = _target(b, targets, ranges)
        if hit is None:
            continue
        target, li = hit
        b.attached_to = target.order
        out.setdefault((target.order, li), []).append(b)
    return out


def _tid(text_of: dict[int, int], op: int) -> int:
    """The text object of an operator; one that is not in a text object is its own."""
    return text_of.get(op, -1 - op)


def _runs(
    items: Sequence[tuple[int, Piece | Block]],
    text_of: dict[int, int],
    solid: list[int],
    own: set[int],
) -> list[tuple[list[tuple[int, Piece]], bool]]:
    """Split the ordered pieces of a block into runs, one per unit, each flagged when it is a
    fragment. A run breaks at a fragment, at the end of a text object and where the text of
    another block lies between two pieces. Each piece keeps the index of its line."""
    runs: list[tuple[list[tuple[int, Piece]], bool]] = []
    cur: list[tuple[int, Piece]] = []
    for li, item in items:
        if isinstance(item, Block):
            if cur:
                runs.append((cur, False))
                cur = []
            frag: list[tuple[int, Piece]] = []
            for k, op in enumerate(item.ops):
                if frag and _tid(text_of, frag[-1][1].op) != _tid(text_of, op):
                    runs.append((frag, True))
                    frag = []
                frag.append((li, Piece(op, item.bbox, item.text if k == 0 else "")))
            runs.append((frag, True))
            continue
        if cur:
            prev = cur[-1][1].op
            lo = bisect.bisect_right(solid, min(prev, item.op))
            hi = bisect.bisect_left(solid, max(prev, item.op))
            foreign = any(o not in own for o in solid[lo:hi])
            if _tid(text_of, prev) != _tid(text_of, item.op) or foreign:
                runs.append((cur, False))
                cur = []
        cur.append((li, item))
    if cur:
        runs.append((cur, False))
    return runs


def make_unit(run: Sequence[tuple[int, Piece]], fragment: bool) -> Unit:
    ops = [p.op for _, p in run]
    box = (
        min(p.bbox[0] for _, p in run),
        min(p.bbox[1] for _, p in run),
        max(p.bbox[2] for _, p in run),
        max(p.bbox[3] for _, p in run),
    )
    return Unit(min(ops), max(ops), box, fragment=fragment, pieces=tuple(run))


def build_units(
    blocks: Sequence[Block],
    fragments: dict[tuple[int, int], list[Block]],
    text_of: dict[int, int],
    solid: list[int],
) -> str | None:
    """Set ``units`` on every block. Returns why the page cannot be done, or None."""
    for b in blocks:
        if b.attached_to is not None:
            continue
        own = set(b.ops)
        items: list[tuple[int, Piece | Block]] = []
        for li, line in enumerate(b.line_data):
            pieces = list(line.pieces)
            frags = sorted(fragments.get((b.order, li), []), key=lambda f: f.bbox[0])
            at = 0
            for f in frags:
                while at < len(pieces) and pieces[at].bbox[2] <= f.bbox[0] + GLYPH_TOL:
                    items.append((li, pieces[at]))
                    at += 1
                if at < len(pieces) and pieces[at].bbox[0] < f.bbox[2] - GLYPH_TOL:
                    return FRAGMENT_INSIDE
                last = items[-1][1] if items else None
                if (
                    isinstance(last, Piece)
                    and at < len(pieces)
                    and pieces[at].op == last.op
                    and pieces[at] is not last
                ):
                    return FRAGMENT_SPLIT
                items.append((li, f))
            items.extend((li, p) for p in pieces[at:])
        units: list[Unit] = []
        used: dict[int, int] = {}
        for n, (run, is_frag) in enumerate(_runs(items, text_of, solid, own)):
            for _, p in run:
                if used.setdefault(p.op, n) != n:
                    return UNIT_SPLIT
            units.append(make_unit(run, is_frag))
        b.units = tuple(units)
    return None

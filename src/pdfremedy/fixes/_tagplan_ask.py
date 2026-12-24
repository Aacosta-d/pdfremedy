"""The pages whose reading order a person can settle (docs/decisions/0013).

A page is asked only when the reading-order gate is the one thing that refused it, and when
its blocks can be put in a right order at all: a block that mixes two columns, or a table
read column by column, has none. Read-only.
"""

from __future__ import annotations

import hashlib
import itertools
import re
from dataclasses import dataclass
from typing import Any

import pikepdf

from pdfremedy.core.model import MAX_ORDER_BLOCKS
from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._tagplan_blocks import Block, Piece

MAX_TEXT_SHOWN = 160  # characters of a block shown in the list
SHORT_LINE = 25  # characters: a column of lines shorter than this is labels or cells
PAIRED_LINES = 3  # lines of two blocks side by side that sit on the same baselines
SAME_LINE = 0.3  # of the font size: how far apart the bottoms of two paired lines may be
MAX_ASKED_FIGURES = 10  # more drawings than this: a logo or a chart drawn in pieces
NUMBER_BLOCKS = 3  # blocks of bare numbers in one column: numbered lines, or table cells
VIEW_TOL = 1.0  # points
WORD_GAP = 0.15  # of the font size: a wider gap between two pieces of a line is a space
_NUMBERS = re.compile(r"\d{1,4}(?: \d{1,4})*")

Box = tuple[float, float, float, float]
"""Left, top, right, bottom as fractions of the visible page."""


@dataclass(frozen=True)
class OrderQuestion:
    page: int
    """1-based."""
    id: str
    """Fingerprint of the page, its split into blocks and what is shown."""
    texts: tuple[str, ...]
    """One per block, in the proposed order (the order the file draws them)."""
    boxes: tuple[tuple[Box, ...], ...]
    """For each block: its box, and the boxes of the short fragments read with it."""
    png: bytes | None = None
    missing: str | None = None
    """Why there is no picture."""


def shown(plan: Any) -> list[Block]:
    """The blocks of a page that have a place in the reading order, as the file draws them."""
    blocks = [b for b in plan.blocks if not b.artifact and b.attached_to is None]
    return sorted(blocks, key=lambda b: (b.rotated, b.first))


def block_text(b: Block) -> str:
    """The text of a block in the order it will be read, its attached fragments included.
    Pieces of one line that touch are one word."""
    out = ""
    last: tuple[int, Piece] | None = None
    for u in b.units:
        for li, p in u.pieces:
            if not p.text:
                continue
            if last is not None and (
                li != last[0] or p.bbox[0] - last[1].bbox[2] > WORD_GAP * b.size
            ):
                out += " "
            out += p.text
            last = (li, p)
    return " ".join((out or b.text).split())


def _line_lengths(b: Block) -> list[int]:
    return [sum(len(p.text) for p in line.pieces) for line in b.line_data]


def _paired(a: Block, b: Block) -> bool:
    """Two blocks side by side whose lines sit on the same baselines, at least one of them in
    short lines: labels and their values, or cells, split by column instead of by row."""
    if not (a.bbox[2] <= b.bbox[0] or b.bbox[2] <= a.bbox[0]):
        return False
    bottoms = [line.bbox[1] for line in b.line_data]
    pairs = 0
    last: float | None = None
    for y in sorted(line.bbox[1] for line in a.line_data):
        if last is not None and y - last <= SAME_LINE * a.size:
            continue  # pieces of one row count once
        last = y
        pairs += any(abs(y - o) <= SAME_LINE * a.size for o in bottoms)
    if pairs < PAIRED_LINES:
        return False
    return any(sorted(n)[len(n) // 2] < SHORT_LINE for n in (_line_lengths(a), _line_lengths(b)))


def _number_column(blocks: list[Block]) -> bool:
    numbers = [b for b in blocks if _NUMBERS.fullmatch(block_text(b))]
    return any(
        sum(min(a.bbox[2], o.bbox[2]) > max(a.bbox[0], o.bbox[0]) for o in numbers) >= NUMBER_BLOCKS
        for a in numbers
    )


def ask_problem(plan: Any) -> str | None:
    """Why the reading order of this page, refused for its order, cannot be asked; None if it
    can."""
    blocks = shown(plan)
    if len(blocks) < 2:
        return "there are not two blocks to put in order"
    if len(blocks) > MAX_ORDER_BLOCKS:
        return f"the page has more than {MAX_ORDER_BLOCKS} blocks of text"
    if len(plan.figures) > MAX_ASKED_FIGURES:
        return (
            f"the page has more than {MAX_ASKED_FIGURES} separate drawings, which a screen "
            "reader would announce one by one"
        )
    if any(f.bbox is None for f in plan.figures):
        return "the page has a drawing whose place is not known"
    texts = [block_text(b) for b in blocks]
    if any(not t or "(cid:" in t or "\ufffd" in t for t in texts):
        return "some of its text cannot be read"
    x0, y0, x1, y1 = plan.view
    if any(
        b.bbox[0] < x0 - VIEW_TOL
        or b.bbox[1] < y0 - VIEW_TOL
        or b.bbox[2] > x1 + VIEW_TOL
        or b.bbox[3] > y1 + VIEW_TOL
        for b in blocks
    ):
        return "some of its text is outside the visible page"
    if _number_column(blocks):
        return "it numbers its lines, or has a column of numbers, apart from their text"
    if any(_paired(a, b) for a, b in itertools.combinations(blocks, 2)):
        return "it has blocks side by side that belong together line by line, like a table"
    return None


def _fraction(r: Rect, view: Rect) -> Box:
    w, h = max(view[2] - view[0], 1e-6), max(view[3] - view[1], 1e-6)

    def part(v: float) -> float:
        return round(min(1.0, max(0.0, v)), 4)

    return (
        part((r[0] - view[0]) / w),
        part((view[3] - r[3]) / h),
        part((r[2] - view[0]) / w),
        part((view[3] - r[1]) / h),
    )


def _fingerprint(plan: Any, content: bytes, blocks: list[Block]) -> str:
    """The page's content and everything the question is made of. Any change in the file or in
    the way the planner splits it gives another value."""
    digest = hashlib.sha256()

    def add(*values: object) -> None:
        digest.update(repr(values).encode("utf-8", "surrogatepass") + b"\n")

    def box(r: Rect) -> tuple[float, ...]:
        return tuple(round(v, 1) for v in r)

    add("order-1", plan.index, box((0.0, 0.0, *plan.size)), box(plan.view))
    add(hashlib.sha256(content).hexdigest())
    for b in blocks:
        units = [(u.first, u.last, [p.op for _, p in u.pieces]) for u in b.units]
        add("block", box(b.bbox), b.ops, units, block_text(b))
    for b in plan.blocks:
        if b.artifact:
            add("artifact", box(b.bbox), b.ops)
    for f in plan.figures:
        add("figure", f.spans)
    return digest.hexdigest()


def question(pdf: pikepdf.Pdf, plan: Any) -> OrderQuestion:
    page: pikepdf.Page = pdf.pages[int(plan.index)]
    content = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(page))
    blocks = shown(plan)
    boxes: list[tuple[Box, ...]] = []
    for b in blocks:
        rects = [b.bbox] + [o.bbox for o in plan.blocks if o.attached_to == b.order]
        boxes.append(tuple(_fraction(r, plan.view) for r in rects))
    return OrderQuestion(
        plan.index + 1,
        _fingerprint(plan, content, blocks),
        tuple(block_text(b)[:MAX_TEXT_SHOWN] for b in blocks),
        tuple(boxes),
    )


__all__ = ["OrderQuestion", "ask_problem", "block_text", "question", "shown"]

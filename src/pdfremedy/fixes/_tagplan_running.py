"""Running headers, footers and page numbers: blocks that are page furniture, not content.

Three rules, all only for blocks in the top or bottom margin. The first two need a document of
at least ``MIN_PAGES`` pages; the third works on any:

- the same text (digits counted as one symbol) at the same place on at least half of the
  pages, or at one place on nearly all (90%) of the odd, or of the even, pages (a footer that
  is set differently on facing pages, so each version is on just under half of the pages);
- a short number, or "page N" and "page N of M", that goes up by one from one page to the
  next, on at least ``MIN_CHAIN`` pages.

Marked blocks are artifacts and do not count in the reading-order check.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from pdfremedy.fixes._tagplan_blocks import Block

MIN_PAGES = 3
SHORT_DOCUMENT = 6  # fewer pages: text must repeat letter for letter, digits included
MARGIN = 0.12  # of the page height: the top and bottom strips where furniture lives
POSITION_TOL = 3.0  # points: how far a repeated block may move from page to page
MIN_CHAIN = 3  # pages in a run of page numbers
MIN_MIRRORED = 3  # pages of one parity that make a mirrored footer
MIRROR_SHARE = 0.9  # of the pages of that parity
MAX_TEXT = 200  # a longer block is not furniture
_NUMBER = re.compile(r"^(?:page\s+|p\.\s*)?(\d{1,4})(?:\s*(?:of|/)\s*\d{1,4})?$", re.IGNORECASE)
_SPACES = re.compile(r"\s+")
_DIGITS = re.compile(r"\d+")


def _edge(b: Block, height: float) -> str | None:
    mid = (b.bbox[1] + b.bbox[3]) / 2
    if mid >= height * (1 - MARGIN):
        return "top"
    if mid <= height * MARGIN:
        return "bottom"
    return None


def mid_in_margin(y0: float, y1: float, height: float) -> bool:
    """True if the middle of a box lies in the top or bottom strip of the page."""
    mid = (y0 + y1) / 2
    return mid >= height * (1 - MARGIN) or mid <= height * MARGIN


def in_margin(b: Block, height: float) -> bool:
    """True if the block sits in the top or bottom strip of the page."""
    return _edge(b, height) is not None


def _key(text: str) -> str:
    return _DIGITS.sub("#", _SPACES.sub(" ", text.strip()))


def _mirrored(seen: set[int], n: int) -> bool:
    """A footer that is set differently on odd and even pages (mirrored margins, the text in
    another order): it sits at one place on at least ``MIRROR_SHARE`` of the pages of its own
    parity, which no body text does."""
    if len(seen) < MIN_MIRRORED or len({p % 2 for p in seen}) != 1:
        return False
    parity = next(iter(seen)) % 2
    return len(seen) >= MIRROR_SHARE * len(range(parity, n, 2))


def _alone(b: Block, blocks: Sequence[Block]) -> bool:
    """No other block shares the line of ``b`` (their vertical extents overlap by half)."""
    h = max(b.bbox[3] - b.bbox[1], 1e-6)
    return not any(
        o is not b and min(b.bbox[3], o.bbox[3]) - max(b.bbox[1], o.bbox[1]) > 0.5 * h
        for o in blocks
    )


def mark_running(pages: Sequence[tuple[float, Sequence[Block]]]) -> int:
    """Set ``artifact`` on the furniture blocks. ``pages`` has, for each page of the document,
    its height and its blocks (none for a page that cannot be read). Returns how many blocks
    were marked."""
    n = len(pages)
    groups: dict[str, list[tuple[int, Block]]] = {}
    numbers: list[list[tuple[int, str, Block]]] = [[] for _ in range(n)]
    for p, (height, blocks) in enumerate(pages):
        for b in blocks:
            edge = _edge(b, height)
            if edge is None or len(b.text) > MAX_TEXT or not b.text.strip():
                continue
            m = _NUMBER.match(_SPACES.sub(" ", b.text.strip()))
            if m:
                if _alone(b, blocks):
                    numbers[p].append((int(m.group(1)), edge, b))
                if n < SHORT_DOCUMENT:
                    continue  # in a short document a number is furniture only as its page's
            groups.setdefault(
                _key(b.text) if n >= SHORT_DOCUMENT else _SPACES.sub(" ", b.text.strip()), []
            ).append((p, b))
    need = (n + 1) // 2
    marked: set[int] = set()
    # a number in the margin that is the number of its own page, in a document of any length
    for p in range(n):
        marked.update(id(b) for value, _, b in numbers[p] if value == p + 1)
    for key in sorted(groups if n >= MIN_PAGES else ()):
        members = groups[key]
        taken: set[int] = set()
        for _, anchor in members:
            if id(anchor) in taken:
                continue
            same = [
                (p, b)
                for p, b in members
                if abs(b.bbox[0] - anchor.bbox[0]) <= POSITION_TOL
                and abs(b.bbox[3] - anchor.bbox[3]) <= POSITION_TOL
            ]
            taken.update(id(b) for _, b in same)
            seen = {p for p, _ in same}
            if len(seen) >= need or _mirrored(seen, n):
                marked.update(id(b) for _, b in same)
    # page numbers that go up by one, wherever they sit
    nxt: dict[int, int] = {}
    flat: list[tuple[int, int, str, Block]] = []
    for p in range(n):
        for value, edge, b in numbers[p]:
            flat.append((p, value, edge, b))
    index = {id(b): i for i, (_, _, _, b) in enumerate(flat)}
    for i, (p, value, edge, _) in enumerate(flat if n >= SHORT_DOCUMENT else ()):
        for j in range(i + 1, len(flat)):
            q, v2, e2, b2 = flat[j]
            if q > p + 1:
                break
            if q == p + 1 and v2 == value + 1 and e2 == edge:
                nxt[i] = index[id(b2)]
                break
    has_prev = set(nxt.values())
    for start in range(len(flat) if n >= SHORT_DOCUMENT else 0):
        if start in has_prev:
            continue
        chain = [start]
        while chain[-1] in nxt:
            chain.append(nxt[chain[-1]])
        if len(chain) >= MIN_CHAIN:
            marked.update(id(flat[i][3]) for i in chain)
    count = 0
    for _, blocks in pages:
        for b in blocks:
            if id(b) in marked:
                b.artifact = True
                count += 1
    return count

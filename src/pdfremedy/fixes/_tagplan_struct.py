"""Headings and lists of a planned document.

See docs/decisions/0007-basic-tagging.md. Both are decided only where the page is clear, and
anything doubtful stays a paragraph.

Lists (``find_lists``, per page): a label is a bullet character or an ordinal ("1.", "a)",
"(iv)") at the start of a line, in a piece of its own or at the start of the line's first
piece. A list is two or more items one after the other in reading order whose labels are the
same bullet, or the same ordinal style going up by exactly one, and whose left edges line up.
Lines indented to the item text belong to the item (a nested list stays text inside it). A
block that holds items is cut into parts at the label lines, and the units of the block are cut
at piece level; if that would split a text operator the run is left as paragraphs.

Headings (``find_headings``, whole document): body text is the font size with the most letters.
A block is a heading when it is short, does not end like a sentence, has one size, is followed
by body text and is clearly larger than the body (or bold at body size when the body is not).
Levels come from the sizes, at most three, and never skip one.
"""

from __future__ import annotations

import itertools
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from pdfremedy.fixes._tagplan_blocks import (
    BLOCK_GAP,
    Block,
    Item,
    ListPlan,
    Part,
    Piece,
    Unit,
)
from pdfremedy.fixes._tagplan_running import MARGIN, in_margin
from pdfremedy.fixes._tagplan_units import make_unit

HEADING_RATIO = 1.15  # of the body size: a block this much larger can be a heading
MAX_HEADING_LINES = 2
MAX_HEADING_CHARS = 120
MAX_HEADING_LEVELS = 3
MAX_CHAIN = 3  # heading-like blocks in a row that may be followed by one body block
SENTENCE_END = (".", ":", ";", ",")
LINE_HEIGHT = 1.2  # of the font size: the usual distance between baselines
MIN_WEAK_ITEMS = 3  # items a list marked only with "-" or "*" needs
WEAK_BULLETS = (("bullet", "-"), ("bullet", "*"))
ROW_OVERLAP = 0.25  # of a heading's height: another block this far into its row shares the row
CENTRE_TOL = 4.0  # points: how far from the middle of its column a centred heading may be
BOLD_SPACE = 0.5  # of the body size: the space a bold heading needs above it
BODY_TOL = 0.5  # points: a size this close to the body size is body text
LABEL_TOL = 2.0  # points: how far the left edges of labels may differ
LABEL_GAP = 0.15  # of the font size: the room a label needs before its text
BULLETS = frozenset(  # bullets, dashes, check marks, arrows, and the Symbol and Wingdings bullets
    "\u2022\u25e6\u25aa\u25ab\u25a0\u25a1\u2023\u2043\u2013-*\u2713\u2714\u27a2\u25ba"
    "\uf0b7\uf0a7\uf0d8\uf076\uf0fc"
)
_ROMAN_NUMERALS = "i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx"
_ROMAN = {r: n for n, r in enumerate(_ROMAN_NUMERALS.split(), 1)}
_ORDINAL = re.compile(r"(?:\(([0-9]{1,3}|[a-z]|[ivx]{1,5})\)|([0-9]{1,3}|[a-z]|[ivx]{1,5})([.)]))")
_WITH_TEXT = re.compile(r"(\S+)\s+\S")

Style = tuple[str, str]
Key = tuple[Any, ...]
Cand = tuple[Style, int | None]


def reading_parts(plan: Any) -> tuple[list[Block], list[Block], list[Block], list[Block]]:
    """The blocks of a page that are tagged, as (top margin, body, bottom margin, rotated):
    the order the tree lists them in, apart from figures."""
    if plan.order is not None:  # a person confirmed it: one sequence, as they put it
        return [], [b for b in plan.order if not b.absorbed], [], []
    height = plan.size[1]
    body: list[Block] = []
    top: list[Block] = []
    bottom: list[Block] = []
    turned: list[Block] = []
    for b in plan.blocks:
        if b.artifact or b.attached_to is not None or b.absorbed:
            continue
        if b.rotated:
            turned.append(b)
        elif b.placed:
            (top if (b.bbox[1] + b.bbox[3]) / 2 >= height / 2 else bottom).append(b)
        else:
            body.append(b)
    body.sort(key=lambda b: b.first)
    top.sort(key=lambda b: (-b.bbox[3], b.bbox[0], b.order))
    bottom.sort(key=lambda b: (-b.bbox[3], b.bbox[0], b.order))
    return top, body, bottom, turned


def reading_blocks(plan: Any) -> list[Block]:
    """The blocks of a page that headings and lists may use, in reading order (rotated margin
    lines are left out)."""
    top, body, bottom, _ = reading_parts(plan)
    # a confirmed order holds the rotated lines too: read where they are, never headings
    return [b for b in top + body + bottom if b.units and not b.rotated]


# ---------------------------------------------------------------------------------- lists


def label_candidates(token: str) -> list[Cand]:
    """What a label token can be: (style, value), value None for bullets. "i." is both the
    letter and the roman numeral."""
    if token in BULLETS:
        return [(("bullet", token), None)]
    m = _ORDINAL.fullmatch(token)
    if m is None:
        return []
    core = m.group(1) or m.group(2)
    form = "()" if m.group(1) else m.group(3)
    out: list[Cand] = []
    if core.isdigit():
        out.append((("num", form), int(core)))
    else:
        if len(core) == 1:
            out.append((("alpha", form), ord(core) - 96))
        if core in _ROMAN:
            out.append((("roman", form), _ROMAN[core]))
    return out


@dataclass
class _Label:
    cands: list[Cand]
    x0: float
    text_x: float | None
    """Where the text starts when the label is a piece of its own, else None."""
    own: bool
    """The label is a piece of its own that no other piece shares an operator with."""


@dataclass
class _Rec:
    block: Block
    li: int
    pieces: list[Piece]
    x0: float
    label: _Label | None
    low: bool = False
    """The line sits in the bottom margin band of the page."""


def _pieces_by_line(b: Block) -> dict[int, list[Piece]]:
    out: dict[int, list[Piece]] = {}
    for u in b.units:
        for li, p in u.pieces:
            out.setdefault(li, []).append(p)
    return out


def _label_of(b: Block, pieces: list[Piece]) -> _Label | None:
    first = pieces[0]
    if label_candidates(first.text) and len(pieces) > 1:
        nxt = pieces[1]
        if nxt.bbox[0] - first.bbox[2] >= LABEL_GAP * b.size:
            own = all(p.op != first.op for p in pieces[1:])
            return _Label(label_candidates(first.text), first.bbox[0], nxt.bbox[0], own)
    m = _WITH_TEXT.match(first.text)
    if m and label_candidates(m.group(1)):
        return _Label(label_candidates(m.group(1)), first.bbox[0], None, False)
    return None


def _records(blocks: list[Block], height: float) -> list[_Rec]:
    recs: list[_Rec] = []
    for b in blocks:
        by_line = _pieces_by_line(b)
        for li, line in enumerate(b.line_data):
            pieces = by_line.get(li, [])
            label = _label_of(b, pieces) if pieces and not b.rotated else None
            low = (line.bbox[1] + line.bbox[3]) / 2 <= height * MARGIN
            recs.append(_Rec(b, li, pieces, line.bbox[0], label, low))
    return recs


def _advance(states: list[Cand] | None, cands: list[Cand]) -> tuple[list[Cand] | None, str]:
    """The next item of a run: ``ok`` with the new states, ``different`` when it is another kind
    of list, ``bad`` when it is the same kind but does not go on from the one before."""
    if states is None:
        return cands, "ok"
    same = [c for c in cands if any(c[0] == s[0] for s in states)]
    if not same:
        return None, "different"
    if same[0][0][0] == "bullet":
        return same, "ok"
    kept = [c for c in same if any(c[0] == s[0] and c[1] == (s[1] or 0) + 1 for s in states)]
    return (kept, "ok") if kept else (None, "bad")


def _block_gap(a: _Rec, b: _Rec) -> bool:
    """The line ``b`` is set apart from the line ``a`` above it by a gap that starts a block."""
    step = a.block.line_data[a.li].bbox[3] - b.block.line_data[b.li].bbox[3]
    return step >= BLOCK_GAP * LINE_HEIGHT * a.block.size


def _threshold(lab: _Label) -> float:
    if lab.text_x is None:
        return lab.x0 + LABEL_TOL
    return max(lab.text_x - LABEL_TOL, lab.x0 + LABEL_TOL)


def _runs(recs: list[_Rec]) -> list[list[list[_Rec]]]:
    """The lists of a page: each a list of items, each item the lines it takes."""
    runs: list[list[list[_Rec]]] = []
    n = len(recs)
    i = 0
    while i < n:
        if recs[i].label is None:
            i += 1
            continue
        first = recs[i].label
        if first is None:
            break
        run: list[list[_Rec]] = []
        states: list[Cand] | None = None
        bad = False
        j = i
        while j < n:
            lab = recs[j].label
            if lab is None or abs(lab.x0 - first.x0) > LABEL_TOL:
                break
            states, status = _advance(states, lab.cands)
            if status == "different":
                break
            if status == "bad":
                bad = True
                break
            k = j + 1
            limit = _threshold(lab)
            while (
                k < n
                and recs[k].block is recs[j].block
                and recs[k].x0 >= limit
                and not _block_gap(recs[k - 1], recs[k])
            ):
                k += 1
            run.append(recs[j:k])
            j = k
        weak = first.cands[0][0] in WEAK_BULLETS
        if weak and (len(run) < MIN_WEAK_ITEMS or any(r.low for item in run for r in item)):
            bad = True
        if len(run) >= 2 and not bad:
            runs.append(run)
        i = max(j, i + 1)
    return runs


def _feasible(run: list[list[_Rec]]) -> bool:
    """No text operator is shared between two groups of the cut (label, body of an item, the
    rest of the blocks)."""
    inside: dict[int, object] = {}
    taken: set[tuple[int, int]] = set()
    for n, item in enumerate(run):
        for r in item:
            taken.add((id(r.block), r.li))
            for k, p in enumerate(r.pieces):
                group: object = (n, "lbl" if k == 0 and r is item[0] and _splits(r) else "body")
                if inside.setdefault(p.op, group) != group:
                    return False
    blocks = {id(r.block): r.block for item in run for r in item}
    for b in blocks.values():
        for li, pieces in _pieces_by_line(b).items():
            if (id(b), li) not in taken and any(p.op in inside for p in pieces):
                return False
    return True


def _splits(r: _Rec) -> bool:
    lab = r.label
    return lab is not None and lab.text_x is not None and lab.own


def _cut(block: Block, keys: dict[tuple[int, int], Key]) -> dict[Key, list[Unit]]:
    """The units of ``block`` cut where the group of a piece changes. ``keys`` maps (line,
    index of the piece in the line) to the group."""
    seen: dict[int, int] = {}
    out: dict[Key, list[Unit]] = {}
    for u in block.units:
        chunk: list[tuple[int, Piece]] = []
        key: Key = ()
        for li, p in u.pieces:
            at = seen.get(li, 0)
            seen[li] = at + 1
            k = keys[(li, at)]
            if chunk and k != key:
                out.setdefault(key, []).append(make_unit(chunk, u.fragment))
                chunk = []
            key = k
            chunk.append((li, p))
        if chunk:
            out.setdefault(key, []).append(make_unit(chunk, u.fragment))
    return out


def find_lists(plan: Any) -> int:
    """Cut the blocks of the page that hold list items into parts. Returns the number of
    lists. Sets ``plan.lists`` and ``Block.parts``; leaves the page as it was if the cut would
    break the units."""
    blocks = reading_blocks(plan)
    if plan.order is not None:  # a rotated line between two items ends the list
        blocks = [b for b in reading_parts(plan)[1] if b.units]
    plan.lists = []
    runs = [r for r in _runs(_records(blocks, plan.size[1])) if _feasible(r)]
    if not runs:
        return 0
    lists = [ListPlan() for _ in runs]
    item_of: dict[tuple[int, int], tuple[int, int]] = {}  # (block, line) -> (list, item)
    lead: dict[tuple[int, int], _Rec] = {}
    touched: dict[int, Block] = {}
    for ri, run in enumerate(runs):
        for ii, item in enumerate(run):
            lead[(ri, ii)] = item[0]
            for r in item:
                item_of[(id(r.block), r.li)] = (ri, ii)
                touched[id(r.block)] = r.block
    new_parts: dict[int, tuple[Part, ...]] = {}
    pieces_of: dict[tuple[int, int], dict[str, list[Unit]]] = {}
    for b in touched.values():
        keys: dict[tuple[int, int], Key] = {}
        by_line = _pieces_by_line(b)
        para = 0
        in_list = False
        for li in range(len(b.line_data)):
            at = item_of.get((id(b), li))
            count = len(by_line.get(li, []))
            if at is None:
                if in_list:
                    para += 1
                    in_list = False
                keys.update({(li, k): ("p", para) for k in range(count)})
                continue
            in_list = True
            head = lead[at]
            cut_label = head.block is b and head.li == li and _splits(head)
            for k in range(count):
                keys[(li, k)] = ("item", at, "lbl" if cut_label and k == 0 else "body")
        parts: list[Part] = []
        for key, units in _cut(b, keys).items():
            if key[0] == "p":
                parts.append(Part(units=tuple(units)))
                continue
            _, at, which = key
            if not parts or parts[-1].lst is not lists[int(at[0])]:
                parts.append(Part(lst=lists[int(at[0])]))
            pieces_of.setdefault(at, {}).setdefault(which, []).extend(units)
        new_parts[id(b)] = tuple(parts)
    for ri, run in enumerate(runs):
        for ii in range(len(run)):
            got = pieces_of.get((ri, ii), {})
            if not got.get("body"):
                return 0
            lists[ri].items.append(Item(tuple(got.get("lbl", [])), tuple(got["body"])))
    units = [
        u for item in (i for lst in lists for i in lst.items) for u in (*item.label, *item.body)
    ]
    for b in blocks:
        units += (
            [u for part in new_parts[id(b)] for u in part.units] if id(b) in new_parts else b.units
        )
    ordered = sorted(units, key=lambda u: (u.first, u.last))
    if any(y.first <= x.last for x, y in itertools.pairwise(ordered)):
        return 0
    for b in touched.values():
        b.parts = new_parts[id(b)]
    plan.lists = lists
    return len(lists)


# ------------------------------------------------------------------------------- headings


def _block_stats(b: Block) -> tuple[Counter[float], int]:
    sizes: Counter[float] = Counter()
    bold = 0
    for line in b.line_data:
        for size, n, nb in line.stats:
            sizes[size] += n
            bold += nb
    return sizes, bold


def body_size(blocks: list[Block]) -> tuple[float, bool] | None:
    """The size with the most letters, and whether most of those letters are bold."""
    sizes: Counter[float] = Counter()
    bold: Counter[float] = Counter()
    for b in blocks:
        for line in b.line_data:
            for size, n, nb in line.stats:
                sizes[size] += n
                bold[size] += nb
    if not sizes:
        return None
    top = max(sizes, key=lambda k: (sizes[k], k))
    return top, bold[top] * 2 > sizes[top]


def heading_size(b: Block, body: float, body_bold: bool) -> float | None:
    """The size class of ``b`` if it looks like a heading before looking at what follows it.
    A block that is large or bold enough but fails another test gets ``rejected`` set."""
    sizes, bold = _block_stats(b)
    if len(sizes) != 1:
        return None
    (size,) = sizes
    if size < body * HEADING_RATIO and not (
        size == body and not body_bold and bold == sum(sizes.values())
    ):
        return None
    text = b.text.strip()
    if b.parts:
        b.rejected = "holds list items"
    elif b.lines > MAX_HEADING_LINES or len(b.text) > MAX_HEADING_CHARS:
        b.rejected = "too long"
    elif not text or text.endswith(SENTENCE_END):
        b.rejected = "ends like a sentence"
    else:
        return size
    return None


def _gap_above(p: Any, b: Block) -> float | None:
    """The space between ``b`` and the block right above it that overlaps it sideways, or None
    when nothing is above it on the page."""
    gaps = [
        o.bbox[1] - b.bbox[3]
        for o in reading_blocks(p)
        if o is not b
        and o.bbox[1] >= b.bbox[3] - 1
        and min(o.bbox[2], b.bbox[2]) > max(o.bbox[0], b.bbox[0])
    ]
    return min(gaps) if gaps else None


def _centred_in_column(p: Any, b: Block) -> bool:
    """``b`` is centred in the column of body text it sits over (the x-extent of the blocks
    outside the margin bands that overlap it sideways)."""
    column = [
        o
        for o in reading_blocks(p)
        if o is not b
        and not o.placed
        and not in_margin(o, p.size[1])
        and min(b.bbox[2], o.bbox[2]) > max(b.bbox[0], o.bbox[0])
    ]
    if not column:
        return False
    left = min(o.bbox[0] for o in column)
    right = max(o.bbox[2] for o in column)
    return abs((b.bbox[0] + b.bbox[2]) - (left + right)) / 2 <= CENTRE_TOL


def _clear(p: Any, b: Block, size: float, body: float) -> bool:
    """A heading candidate stands alone: no other block shares its row, and a bold line at
    body size starts its column or is centred in it, with space above."""
    height = max(b.bbox[3] - b.bbox[1], 1e-6)
    others = [o for o in reading_blocks(p) if o is not b]
    for o in others:
        if min(b.bbox[3], o.bbox[3]) - max(b.bbox[1], o.bbox[1]) > ROW_OVERLAP * height:
            b.rejected = "shares its row with another block"
            return False
    if size >= body * HEADING_RATIO:
        return True
    column = [o for o in others if min(b.bbox[2], o.bbox[2]) > max(b.bbox[0], o.bbox[0])]
    left = min([b.bbox[0], *(o.bbox[0] for o in column)])
    right = max([b.bbox[2], *(o.bbox[2] for o in column)])
    at_left = abs(b.bbox[0] - left) <= LABEL_TOL
    centred = abs((b.bbox[0] + b.bbox[2]) - (left + right)) / 2 <= CENTRE_TOL
    if not (at_left or centred):
        b.rejected = "bold line not at its column's edge or centre"
        return False
    gap = _gap_above(p, b)
    if gap is not None and gap < BOLD_SPACE * body:
        b.rejected = "bold line without space above"
        return False
    return True


def find_headings(pages: list[Any]) -> int:
    """Set the ``role`` of the heading blocks of the document. Returns how many levels were
    lowered to avoid a skipped one. Text in the top and bottom margins is never a heading and
    does not count towards the body size."""
    entries = [
        (p, b) for p in pages if p.refused is None for b in reading_blocks(p) if not b.placed
    ]
    order = [b for _, b in entries]
    got = body_size([b for p, b in entries if not in_margin(b, p.size[1])])
    if got is None:
        return 0
    body, body_bold = got
    cand = [heading_size(b, body, body_bold) for b in order]
    for i, (p, b) in enumerate(entries):
        size = cand[i]
        if size is None:
            continue
        if in_margin(b, p.size[1]) and size < body * HEADING_RATIO and not _centred_in_column(p, b):
            b.rejected = "body-size line in the top or bottom band"
            cand[i] = None
        elif not _clear(p, b, size, body):
            cand[i] = None
    found: list[tuple[int, float]] = []
    for i, size in enumerate(cand):
        if size is None:
            continue
        j = i + 1
        while j < len(order) and cand[j] is not None and j - i <= MAX_CHAIN:
            j += 1
        if j >= len(order) or cand[j] is not None:
            order[i].rejected = (
                "nothing after it" if j >= len(order) else "followed by more heading-like blocks"
            )
            continue
        nxt = _block_stats(order[j])[0]
        if not nxt or max(nxt) > size:
            order[i].rejected = "the next block is larger"
            continue
        if not any(abs(s - body) <= BODY_TOL for s in nxt):
            order[i].rejected = "the next block is not at body size"
            continue
        found.append((i, size))
    classes = sorted({s for _, s in found}, reverse=True)[:MAX_HEADING_LEVELS]
    level_of = {s: n for n, s in enumerate(classes, 1)}
    clamps = 0
    prev = 0
    for i, size in found:
        if size not in level_of:
            order[i].rejected = "its size is beyond the three heading levels"
            continue
        level = min(level_of[size], prev + 1)
        clamps += level < level_of[size]
        order[i].role = f"H{level}"
        prev = level
    _merge_headings(pages, order)
    return clamps


def plain(plan: Any) -> None:
    """Take every heading and list off the page: paragraphs only."""
    for b in plan.blocks:
        b.role = "P"
        b.parts = ()
        b.absorbed = False
        if b.original is not None:
            b.units, b.lines, b.text, b.bbox, b.ops = b.original
            b.original = None
    plan.lists = []


def _merge_headings(pages: list[Any], order: list[Block]) -> None:
    """Consecutive heading blocks of one page with the same role, size and boldness, close
    together and aligned, become one heading: the first block holds the units of both. A
    merged heading still has to be a short heading, so nothing is merged past the limits."""
    page_of = {id(b): n for n, p in enumerate(pages) if p.refused is None for b in p.blocks}
    last: Block | None = None
    for b in order:
        if b.role == "P" or b.parts:
            last = None
            continue
        if (
            last is not None
            and _joins(last, b, page_of)
            and last.lines + b.lines <= MAX_HEADING_LINES
            and len(f"{last.text} {b.text}") <= MAX_HEADING_CHARS
        ):
            if last.original is None:
                last.original = (last.units, last.lines, last.text, last.bbox, last.ops)
            last.units += b.units
            last.lines += b.lines
            last.text = f"{last.text} {b.text}"
            last.ops = tuple(sorted(set(last.ops) | set(b.ops)))
            last.bbox = (
                min(last.bbox[0], b.bbox[0]),
                min(last.bbox[1], b.bbox[1]),
                max(last.bbox[2], b.bbox[2]),
                max(last.bbox[3], b.bbox[3]),
            )
            b.absorbed = True
            continue
        last = b


def _joins(a: Block, b: Block, page_of: dict[int, int]) -> bool:
    if a.role != b.role or page_of.get(id(a)) != page_of.get(id(b)):
        return False
    sa, ba = _block_stats(a)
    sb, bb = _block_stats(b)
    if set(sa) != set(sb) or (ba == sum(sa.values())) != (bb == sum(sb.values())):
        return False
    left = abs(a.bbox[0] - b.bbox[0]) <= LABEL_TOL
    centre = abs((a.bbox[0] + a.bbox[2]) - (b.bbox[0] + b.bbox[2])) / 2 <= LABEL_TOL
    if not (left or centre):
        return False
    size = next(iter(sa))
    gap = a.bbox[1] - b.bbox[3]
    return 0 <= gap < BLOCK_GAP * 1.2 * size


__all__ = ["find_headings", "find_lists", "reading_blocks", "reading_parts"]

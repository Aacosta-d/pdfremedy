"""Turn the plan of one page into marked content, and check what was written.

``sequences`` maps the plan onto instruction ranges that will each get a ``BDC``/``BMC`` ... ``EMC``
pair: one per text unit (``/P`` with an MCID), one per piece of a figure (``/Figure`` with an
MCID), one per artifact path or running header/footer. ``rewrite`` inserts the operators and
``verify`` reads the result back. Any doubt is an error string, never a half-written page: the
caller writes nothing unless every page passes.

Rules a range must meet (otherwise the document is refused):

- it holds no ``BT`` or ``ET``, and opens and closes at the same ``q``/``Q`` depth, the same
  marked-content depth and the same side of a text object;
- it neither starts nor ends inside a path (from the first construction operator to the
  painting operator, ``W n`` included);
- it overlaps no other range;
- every painting operator of the page ends up inside a range.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

import pikepdf
from pikepdf import Name

from pdfremedy.fixes._tagplan import PagePlan
from pdfremedy.fixes._tagplan_blocks import Block, ListPlan
from pdfremedy.fixes._tagplan_marks import Existing
from pdfremedy.fixes._tagplan_struct import reading_parts
from pdfremedy.fixes.artifacts_graphics import _BETWEEN  # pyright: ignore[reportPrivateUsage]

_SHOW = frozenset({"Tj", "TJ", "'", '"'})
_PATH_PAINT = frozenset({"f", "F", "f*", "B", "B*", "b", "b*", "S", "s"})
_PATH_END = _PATH_PAINT | {"n"}
_PATH_BUILD = frozenset({"m", "l", "c", "v", "y", "re", "h"})
_PAINT = _PATH_PAINT | _SHOW | {"sh", "Do", "EI"}
_OPEN = frozenset({"BDC", "BMC"})

PARAGRAPH, FIGURE, ARTIFACT, PAGINATION = "P", "Figure", "Artifact", "Pagination"


@dataclass(frozen=True)
class Seq:
    """Instructions ``start`` to ``end`` (inclusive) go into one marked-content sequence.
    ``element`` is the index of the structure element that owns it (None for artifacts) and
    ``rank`` its place among the sequences of that element."""

    start: int
    end: int
    kind: str
    element: int | None = None
    rank: float = 0
    tag: str = "P"
    """The name of the marked-content tag of a text range (``P``, ``H1``, ``Lbl``...)."""


@dataclass
class Element:
    """A structure element: it holds marked content (``mcids``) or other elements (``kids``)."""

    tag: str
    mcids: list[int] = field(default_factory=lambda: [])
    kids: list[Element] = field(default_factory=lambda: [])


def walk(top: list[Element]) -> list[Element]:
    """Every element of the trees, each one before its kids: the order they were made in."""
    out: list[Element] = []
    for el in top:
        out.append(el)
        out += walk(el.kids)
    return out


def name_of(instr: Any) -> str:
    return "EI" if isinstance(instr, pikepdf.ContentStreamInlineImage) else str(instr.operator)


@dataclass
class _State:
    """The state after each instruction (index i) of the original content."""

    q: list[int]
    mc: list[int]
    text: list[bool]
    path: list[bool]
    names: list[str]


def _states(instructions: list[Any]) -> _State:
    st = _State([], [], [], [], [])
    q = mc = 0
    text = path = False
    for instr in instructions:
        op = name_of(instr)
        if op == "q":
            q += 1
        elif op == "Q":
            q -= 1
        elif op in _OPEN:
            mc += 1
        elif op == "EMC":
            mc -= 1
        elif op == "BT":
            text = True
        elif op == "ET":
            text = False
        if op in _PATH_BUILD:
            path = True
        elif op in _PATH_END:
            path = False
        st.q.append(q)
        st.mc.append(mc)
        st.text.append(text)
        st.path.append(path)
        st.names.append(op)
    return st


def _before(values: list[Any], i: int, zero: Any) -> Any:
    return values[i - 1] if i > 0 else zero


def _range_problem(st: _State, s: int, e: int) -> str | None:
    q0, mc0, t0 = _before(st.q, s, 0), _before(st.mc, s, 0), _before(st.text, s, False)
    if _before(st.path, s, False) or st.path[e]:
        return "marked content would cut a path"
    if st.q[e] != q0 or st.mc[e] != mc0 or st.text[e] != t0:
        return "marked content would not nest with q/Q, BT/ET or existing marked content"
    for i in range(s, e + 1):
        if st.names[i] in ("BT", "ET") or st.q[i] < q0 or st.mc[i] < mc0:
            return "marked content would not nest with q/Q, BT/ET or existing marked content"
    return None


Entry = tuple[str, Any, float]  # kind, what it is, top edge


def _top(units: tuple[Any, ...] | list[Any]) -> float:
    return max((u.bbox[3] for u in units), default=0.0)


def _expand(b: Block, seen: set[int]) -> list[Entry]:
    """The reading-order entries of one block: itself, or its parts (a list is listed where
    its first item is)."""
    if not b.parts:
        return [("block", b, b.bbox[3])]
    out: list[Entry] = []
    for part in b.parts:
        if part.lst is None:
            out.append(("part", part, _top(part.units)))
        elif id(part.lst) not in seen:
            seen.add(id(part.lst))
            first = part.lst.items[0]
            out.append(("list", part.lst, _top(first.label + first.body)))
    return out


def _reading_order(plan: PagePlan) -> list[Entry]:
    """The elements of the page in reading order: blocks, parts of blocks, lists and figures."""
    top, blocks, bottom, turned = reading_parts(plan)
    seen: set[int] = set()
    body: list[tuple[int, Entry]] = [(b.first, e) for b in blocks for e in _expand(b, seen)]
    body += [(f.spans[0][0], ("figure", f, 0.0)) for f in plan.figures if f.bbox is None]
    if plan.order is None:  # a confirmed order stays as it is (and has no unplaced figure)
        body.sort(key=lambda t: t[0])
    order: list[Entry] = (
        [e for b in top for e in _expand(b, seen)]
        + [e for _, e in body]
        + [e for b in bottom for e in _expand(b, seen)]
        + [e for b in turned for e in _expand(b, seen)]
    )
    # a figure with a known box goes right before the first block that starts below its top
    # edge (the tree order only: the content stream is untouched), or at the end
    placed = sorted(
        (f for f in plan.figures if f.bbox is not None),
        key=lambda f: (-(f.bbox[3] if f.bbox else 0.0), f.bbox[0] if f.bbox else 0.0),
    )
    for f in placed:
        top_edge = f.bbox[3] if f.bbox else 0.0
        at = next(
            (n for n, (k, _, edge) in enumerate(order) if k != "figure" and edge < top_edge),
            len(order),
        )
        order.insert(at, ("figure", f, top_edge))
    return order


def _join_blank(i: int, blocks: list[tuple[Any, int | None, list[Seq]]]) -> Seq | None:
    """A text operator that shows only spaces becomes one more unit of the block before it in
    content order (read right after that block's last unit), or of the block after it when
    nothing precedes it (read before that block's first unit)."""
    before = [(max(q.end for q in got), n) for n, (_, _, got) in enumerate(blocks) if got]
    before = [t for t in before if t[0] < i]
    if before:
        _, n = max(before)
        _, element, got = blocks[n]
        last = max(got, key=lambda q: q.end)
        return Seq(i, i, last.kind, element, last.rank + 0.5, last.tag)
    after = [(min(q.start for q in got), n) for n, (_, _, got) in enumerate(blocks) if got]
    if not after:
        return None
    _, n = min(after)
    _, element, got = blocks[n]
    first = min(got, key=lambda q: q.start)
    return Seq(i, i, first.kind, element, first.rank - 0.5, first.tag)


class _Build:
    """The elements of a page, made in the order they are read, and the ranges that belong to
    them."""

    def __init__(self) -> None:
        self.flat: list[Element] = []
        self.top: list[Element] = []
        self.seqs: list[Seq] = []
        self.mine: list[tuple[Any, int | None, list[Seq]]] = []

    def node(self, tag: str, parent: Element | None = None) -> Element:
        el = Element(tag)
        self.flat.append(el)
        (self.top if parent is None else parent.kids).append(el)
        return el

    def leaf(self, tag: str, units: tuple[Any, ...], parent: Element | None = None) -> None:
        index = len(self.flat)
        self.node(tag, parent)
        got = [Seq(u.first, u.last, PARAGRAPH, index, rank, tag) for rank, u in enumerate(units)]
        self.seqs += got
        self.mine.append((None, index, got))

    def list(self, lst: ListPlan) -> None:
        top = self.node("L")
        for item in lst.items:
            li = self.node("LI", top)
            if item.label:
                self.leaf("Lbl", item.label, li)
            self.leaf("LBody", item.body, li)


def sequences(plan: PagePlan, instructions: list[Any]) -> tuple[list[Seq], list[Element]] | str:
    """The ranges to mark, sorted by position, and the page's structure elements in reading
    order (the top ones; lists hold their items). A string is the reason the page cannot be
    done."""
    build = _Build()
    for kind, item, _ in _reading_order(plan):
        if kind == "block":
            if not item.units:
                return "a text block has no units"
            build.leaf(item.role, item.units)
        elif kind == "part":
            build.leaf(PARAGRAPH, item.units)
        elif kind == "list":
            build.list(item)
        else:
            index = len(build.flat)
            build.node(FIGURE)
            build.seqs += [Seq(a, b, FIGURE, index, rank) for rank, (a, b) in enumerate(item.spans)]
    seqs, mine = build.seqs, build.mine
    for b in plan.blocks:
        if b.artifact and b.units:
            got = [Seq(u.first, u.last, PAGINATION) for u in b.units]
            seqs += got
            mine.append((b, None, got))
    for mark in plan.decorative:
        seqs += [Seq(a, b, ARTIFACT) for a, b in mark.spans]
    seqs.sort(key=lambda s: (s.start, s.end))
    for a, b in itertools.pairwise(seqs):
        if b.start <= a.end:
            return "two marked-content ranges overlap"
    for s in seqs:
        if s.end < s.start or s.end >= len(instructions):
            return "a marked-content range lies outside the page"
    st = _states(instructions)
    seqs = _merge_artifacts(seqs, st)
    covered = _cover(seqs, len(instructions))
    solid = set(plan.solid_ops)
    extra: list[Seq] = []
    art = plan.existing.inside_art
    for i, op in enumerate(st.names):
        if op not in _PAINT or covered[i] or i in art:
            continue
        if op in _SHOW and i not in solid:
            joined = _join_blank(i, mine)  # shows nothing visible (spaces): joins a block
            if joined is None:
                return "text of spaces with no block to join"
            extra.append(joined)
        else:
            return f"a {op} operator is not part of the plan"
    seqs = sorted(seqs + extra, key=lambda s: s.start)
    got_seqs = _absorb(seqs, st, plan.existing)
    if isinstance(got_seqs, str):
        return got_seqs
    seqs = got_seqs
    for s in seqs:
        why = _range_problem(st, s.start, s.end)
        if why is not None:
            return why
    return seqs, build.top


def _union(hit: list[Seq], a: int, b: int) -> Seq:
    first = min(hit, key=lambda s: s.start)
    lo = min(a, first.start)
    hi = max(b, max(s.end for s in hit))
    return Seq(lo, hi, first.kind, first.element, min(s.rank for s in hit), first.tag)


def _absorb(seqs: list[Seq], st: _State, ex: Existing) -> list[Seq] | str:
    """Settle the existing marked content that is not an artifact and has a meaning of its own
    (a ``/Span`` with ``/ActualText``...). Each such sequence must end up whole inside one new
    sequence, so the new sequence grows to cover it, or holds the text of a single block, or the
    page is refused. New sequences with an MCID never hold or cross an existing artifact."""
    seqs = list(seqs)
    for a, b in ex.strict:
        hit = [s for s in seqs if s.start <= b and a <= s.end]
        if not hit:
            continue
        if any(s.kind not in (PARAGRAPH, PAGINATION) for s in hit):
            return "existing marked content holds a drawing or an image that the plan would mark"
        if len({s.element for s in hit}) > 1:
            return "existing marked content holds the text of more than one unit"
        grown = _union(hit, a, b)
        others = [s for s in seqs if s not in hit]
        ranks = [s.rank for s in sorted(hit, key=lambda s: s.start)]
        in_order = ranks == sorted(ranks) and not any(
            o.element == grown.element and o.element is not None and ranks[0] < o.rank < ranks[-1]
            for o in others
        )
        if (
            in_order  # one sequence is read in content order
            and _range_problem(st, grown.start, grown.end) is None
            and not any(grown.start <= o.end and o.start <= grown.end for o in others)
            and not (
                grown.kind == PARAGRAPH
                and any(grown.start <= y and x <= grown.end for x, y in ex.art)
            )
        ):
            seqs = [*others, grown]
        elif not all(a <= s.start and s.end <= b for s in hit):
            return "existing marked content would cut a new sequence"
    for s in seqs:
        if s.kind in (PARAGRAPH, FIGURE) and any(s.start <= y and x <= s.end for x, y in ex.art):
            return "an existing artifact lies inside or across the text or figure around it"
    return sorted(seqs, key=lambda s: (s.start, s.end))


def _cover(seqs: list[Seq], n: int) -> list[bool]:
    covered = [False] * n
    for s in seqs:
        for i in range(s.start, s.end + 1):
            covered[i] = True
    return covered


def _merge_artifacts(seqs: list[Seq], st: _State) -> list[Seq]:
    """Join plain artifact ranges that have only color or line-style operators between them,
    when the joined range still nests."""
    out: list[Seq] = []
    for s in seqs:
        if out and out[-1].kind == ARTIFACT == s.kind:
            prev = out[-1]
            if (
                all(st.names[i] in _BETWEEN for i in range(prev.end + 1, s.start))
                and _range_problem(st, prev.start, s.end) is None
            ):
                out[-1] = Seq(prev.start, s.end, ARTIFACT)
                continue
        out.append(s)
    return out


def number(seqs: list[Seq], top: list[Element]) -> dict[int, int]:
    """Give each sequence with an owner an MCID, from 0 in content order, and fill in the
    ``mcids`` of the elements in the order of their ranks. Returns MCID by start index."""
    elements = walk(top)
    mcids: dict[int, int] = {}
    ranked: list[list[tuple[float, int]]] = [[] for _ in elements]
    for s in seqs:
        if s.element is None:
            continue
        mcid = len(mcids)
        mcids[s.start] = mcid
        ranked[s.element].append((s.rank, mcid))
    for el, got in zip(elements, ranked, strict=True):
        el.mcids = [m for _, m in sorted(got)]
    return mcids


def rewrite(
    instructions: list[Any], seqs: list[Seq], mcids: dict[int, int]
) -> tuple[list[Any], set[int]]:
    """The instructions with the marked-content operators added, and the positions of the
    added ones in the new list."""
    starts = {s.start: s for s in seqs}
    ends = {s.end for s in seqs}
    out: list[Any] = []
    added: set[int] = set()

    def add(operands: list[Any], op: str) -> None:
        added.add(len(out))
        out.append(pikepdf.ContentStreamInstruction(operands, pikepdf.Operator(op)))

    for i, instr in enumerate(instructions):
        s = starts.get(i)
        if s is not None:
            if s.kind == ARTIFACT:
                add([pikepdf.Name.Artifact], "BMC")
            elif s.kind == PAGINATION:
                add(
                    [pikepdf.Name.Artifact, pikepdf.Dictionary(Type=pikepdf.Name.Pagination)], "BDC"
                )
            else:
                tag = pikepdf.Name(f"/{s.tag}") if s.kind == PARAGRAPH else pikepdf.Name.Figure
                add([tag, pikepdf.Dictionary(MCID=mcids[i])], "BDC")
        out.append(instr)
        if i in ends:
            add([], "EMC")
    return out, added


def roundtrip_problem(original: list[Any], again: list[Any]) -> str | None:
    """Compare the instructions with those parsed back from their own serialisation, operator
    and operands one by one, so a lossy round trip is caught."""
    if len(original) != len(again):
        return "the content does not survive being written and read back"
    for a, b in zip(original, again, strict=True):
        if isinstance(a, pikepdf.ContentStreamInlineImage) or isinstance(
            b, pikepdf.ContentStreamInlineImage
        ):
            same = pikepdf.unparse_content_stream([a]) == pikepdf.unparse_content_stream([b])
        else:
            same = (
                name_of(a) == name_of(b)
                and len(a.operands) == len(b.operands)
                and all(repr(x) == repr(y) for x, y in zip(a.operands, b.operands, strict=True))
            )
        if not same:
            return "the content does not survive being written and read back"
    return None


def verify(original: list[Any], written: list[Any], added: set[int]) -> str | None:
    """Read the result back. Returns a problem, or None when the added operators are balanced,
    nest with BT/ET and q/Q, cover every painting operator, and are the only difference."""
    if len(written) != len(original) + len(added):
        return "the rewritten content has a different length"
    kept = [instr for i, instr in enumerate(written) if i not in added]
    if pikepdf.unparse_content_stream(kept) != pikepdf.unparse_content_stream(original):
        return "the rewritten content differs from the original"
    names = [name_of(i) for i in written]
    if any(names[i] not in ("BDC", "BMC", "EMC") for i in added):
        return "an operator other than marked content was added"
    stack: list[tuple[bool, int, bool, bool, bool]] = []
    # (ours, q depth, in text, an existing artifact, ours with an MCID) at each open
    q = 0
    text = False
    path = False
    for i, op in enumerate(names):
        ours = i in added
        if ours and op in _OPEN:
            if path:
                return "marked content opens inside a path"
            mcid = op == "BDC" and "/MCID" in written[i].operands[1]
            if mcid and any(e[3] for e in stack):
                return "new text or figure marked inside an existing artifact"
            stack.append((True, q, text, False, mcid))
        elif ours and op == "EMC":
            if not stack or not stack[-1][0] or stack[-1][1] != q or stack[-1][2] != text:
                return "marked content does not nest"
            if path:
                return "marked content closes inside a path"
            stack.pop()
        elif op in _OPEN:
            art = bool(written[i].operands) and written[i].operands[0] == Name.Artifact
            if art and any(e[4] for e in stack):
                return "an existing artifact lies inside new marked content"
            stack.append((False, q, text, art, False))
        elif op == "EMC":
            if not stack or stack[-1][0]:
                return "marked content does not nest"
            stack.pop()
        elif op == "q":
            q += 1
        elif op == "Q":
            q -= 1
        elif op == "BT":
            text = True
        elif op == "ET":
            text = False
        if op in _PATH_BUILD:
            path = True
        elif op in _PATH_END:
            path = False
        if op in _PAINT and not any(e[0] or e[3] for e in stack):
            return "a painting operator is outside marked content"
    if stack:
        return "marked content is not closed"
    return None

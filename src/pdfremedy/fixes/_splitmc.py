"""Cut a marked-content sequence in two at a form field, for ``form-struct``.

Only marked-content operators are added, and a text-showing operator may be cut into two that
show the same bytes one after the other, so the page draws as before. See ADR 0017.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

import pikepdf

from pdfremedy.fixes._mcidtext import Glyph
from pdfremedy.fixes._util import get, is_dict

_SHOW = ("Tj", "TJ", "'", '"')
_PATH = ("m", "l", "c", "v", "y", "h", "re")
_PAINT = ("S", "s", "f", "F", "f*", "B", "B*", "b", "b*", "n")
_REPLACEMENT = ("/ActualText", "/Alt", "/E")


class Unsplittable(Exception):
    """The sequence cannot be cut there. The message says why."""


@dataclass
class _Sequence:
    tag: Any
    props: dict[str, Any]
    start: int  # index of its BDC
    end: int  # index of its EMC
    shows: list[tuple[int, int, int]]  # (index, number of characters, bytes per character)
    in_text: bool  # does it open inside a text object
    level: list[bool]  # for start < i <= end: may instruction i be preceded by EMC BDC


@dataclass
class _Open:
    """A sequence being read."""

    mcid: int
    sequence: _Sequence
    at: tuple[int, bool]
    low: bool = False


def _name(instr: Any) -> str:
    if isinstance(instr, pikepdf.ContentStreamInlineImage):
        return "BI"
    return str(instr.operator)


def _properties(instr: Any, resources: Any) -> dict[str, Any] | None:
    if _name(instr) != "BDC" or len(instr.operands) != 2:
        return None
    props = instr.operands[1]
    if isinstance(props, pikepdf.Name):
        props = get(get(resources, "/Properties"), str(props))
    if not is_dict(props):
        return None
    return {str(k): props[k] for k in list(props.keys())}


def _mcid(props: dict[str, Any] | None) -> int | None:
    value = None if props is None else props.get("/MCID")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _width(font: Any) -> int | None:
    """Bytes per character code, if it is the same for every code."""
    subtype = get(font, "/Subtype")
    if subtype in (pikepdf.Name.Type1, pikepdf.Name.TrueType, pikepdf.Name.MMType1):
        return 1
    if subtype == pikepdf.Name.Type3:
        return 1
    if subtype == pikepdf.Name.Type0 and get(font, "/Encoding") in (
        pikepdf.Name("/Identity-H"),
        pikepdf.Name("/Identity-V"),
    ):
        return 2
    return None


def _strings(instr: Any) -> list[bytes]:
    name = _name(instr)
    operand = instr.operands[-1]
    items = list(operand) if name == "TJ" else [operand]
    return [bytes(x) for x in items if isinstance(x, pikepdf.String)]


class PageContent:
    """The instructions of a page, read once, and the cuts to make in them."""

    def __init__(self, instructions: list[Any], resources: Any) -> None:
        self.instructions = instructions
        self.next_free = 0
        """One more than the highest MCID the content names."""
        self.sequences = 0
        """How many marked-content sequences have an MCID."""
        self._starts: dict[int, int] = {}
        self._found: dict[int, _Sequence | str] = {}
        self._before: dict[int, list[Any]] = {}
        self._instead: dict[int, list[Any]] = {}
        self._dropped: set[int] = set()
        self._read(resources)

    def _read(self, resources: Any) -> None:
        q = 0
        in_text = in_path = False
        width: int | None = None
        saved: list[int | None] = []
        open_: _Open | None = None
        for i, instr in enumerate(self.instructions):
            name = _name(instr)
            if open_ is not None:
                seq = open_.sequence
                seq.level.append((q, in_text) == open_.at and not in_path and not open_.low)
                if name == "EMC":
                    seq.end = i
                    self._found[open_.mcid] = seq
                    open_ = None
                elif name in ("BDC", "BMC", "Do", "BI"):
                    self._found[open_.mcid] = "its marked content holds other content than text"
                    open_ = None
            if open_ is None and name == "BDC":
                props = _properties(instr, resources)
                mcid = _mcid(props)
                if mcid is not None and props is not None:
                    self.sequences += 1
                    self.next_free = max(self.next_free, mcid + 1)
                    self._starts[mcid] = self._starts.get(mcid, 0) + 1
                    seq = _Sequence(instr.operands[0], props, i, i, [], in_text, [])
                    open_ = _Open(mcid, seq, (q, in_text))
            if name == "q":
                saved.append(width)
                q += 1
            elif name == "Q":
                q -= 1
                width = saved.pop() if saved else None
            elif name == "BT":
                in_text = True
            elif name == "ET":
                in_text = False
            elif name == "Tf" and instr.operands:
                width = _width(get(get(resources, "/Font"), str(instr.operands[0])))
            elif name == "gs" and instr.operands:
                state = get(get(resources, "/ExtGState"), str(instr.operands[0]))
                if get(state, "/Font") is not None:
                    width = None
            elif name in _PATH:
                in_path = True
            elif name in _PAINT:
                in_path = False
            if open_ is not None and i > open_.sequence.start:
                open_.low = open_.low or q < open_.at[0] or (open_.at[1] and not in_text)
                if name in _SHOW:
                    data = _strings(instr)
                    if width is None or any(len(s) % width for s in data):
                        reason = "its font does not show where one character ends"
                        self._found[open_.mcid] = reason
                        open_ = None
                    else:
                        count = sum(len(s) for s in data) // width
                        open_.sequence.shows.append((i, count, width))
        if open_ is not None:
            self._found[open_.mcid] = "its marked content is never closed"

    def split(
        self, mcid: int, cuts: list[int], characters: int, first_new: int
    ) -> list[tuple[int, int]]:
        """Cut the sequence ``mcid`` before its characters ``cuts`` (ascending, each in
        ``1 .. characters - 1``) and return its parts in order as ``(MCID, characters)``:
        the first keeps ``mcid``, the others are numbered from ``first_new``.
        ``characters`` is how many characters the text reader found in it."""
        if self._starts.get(mcid) != 1:
            raise Unsplittable("its marked content is not on the page exactly once")
        seq = self._found[mcid]
        if isinstance(seq, str):
            raise Unsplittable(seq)
        if any(key in seq.props for key in _REPLACEMENT):
            raise Unsplittable("its marked content has replacement text")
        if sum(n for _, n, _ in seq.shows) != characters:
            raise Unsplittable("the characters of its marked content cannot be told apart")
        builder = _Builder(self.instructions, seq, cuts, mcid, first_new)
        try:
            builder.in_place()
        except Unsplittable:
            if seq.in_text:
                raise
            builder = _Builder(self.instructions, seq, cuts, mcid, first_new)
            builder.by_text_objects()
        # sequences do not overlap, so neither do their edits
        self._before.update(builder.before)
        self._instead.update(builder.instead)
        self._dropped |= builder.dropped
        return builder.parts()

    def written(self) -> list[Any]:
        """The instructions with every cut made."""
        out: list[Any] = []
        for i, instr in enumerate(self.instructions):
            out += self._before.get(i, [])
            if i not in self._dropped:
                out += self._instead.get(i, [instr])
        return out


def _closing() -> Any:
    return pikepdf.ContentStreamInstruction([], pikepdf.Operator("EMC"))


def _cut_show(instr: Any, at: int) -> tuple[Any, Any]:
    """``instr`` as two operators: the first shows its first ``at`` bytes."""
    name = _name(instr)
    if name not in ("Tj", "TJ"):
        raise Unsplittable("the field is inside a line written with one operator")
    items = list(instr.operands[0]) if name == "TJ" else [instr.operands[0]]
    first: list[Any] = []
    second: list[Any] = []
    left = at
    for item in items:
        if not isinstance(item, pikepdf.String):
            (first if left > 0 else second).append(item)
            continue
        data = bytes(item)
        if left > 0:
            first.append(pikepdf.String(data[:left]) if left < len(data) else item)
        if left < len(data):
            second.append(pikepdf.String(data[max(left, 0) :]) if left > 0 else item)
        left -= len(data)
    operator = instr.operator
    if name == "Tj":
        return (
            pikepdf.ContentStreamInstruction(first, operator),
            pikepdf.ContentStreamInstruction(second, operator),
        )
    return (
        pikepdf.ContentStreamInstruction([pikepdf.Array(first)], operator),
        pikepdf.ContentStreamInstruction([pikepdf.Array(second)], operator),
    )


def _opening(seq: _Sequence, mcid: int) -> Any:
    props = pikepdf.Dictionary(seq.props)
    props["/MCID"] = mcid
    return pikepdf.ContentStreamInstruction([seq.tag, props], pikepdf.Operator("BDC"))


class _Builder:
    """Collects what goes before each instruction, and what takes its place."""

    def __init__(
        self,
        instructions: list[Any],
        seq: _Sequence,
        cuts: list[int],
        mcid: int,
        first_new: int,
    ) -> None:
        self.instructions = instructions
        self.seq = seq
        self.cuts = cuts
        self.ids = [mcid]
        self.counts = [0]
        self.next = first_new
        self.before: dict[int, list[Any]] = {}
        self.instead: dict[int, list[Any]] = {}
        self.dropped: set[int] = set()
        self.done = 0

    def parts(self) -> list[tuple[int, int]]:
        return list(zip(self.ids, self.counts, strict=True))

    def _new_part(self) -> list[Any]:
        """Close the open sequence and open the next one."""
        self.ids.append(self.next)
        self.counts.append(0)
        self.next += 1
        return [_closing(), _opening(self.seq, self.ids[-1])]

    def _show(self, index: int, count: int, width: int, place: int | None, may_cut: bool) -> None:
        """Account for one text-showing operator, cutting before or inside it. ``place`` is
        where a sequence may be cut ahead of it, if anywhere."""
        here = [c for c in self.cuts if self.done <= c < self.done + count]
        if here and here[0] == self.done and self.done:
            if place is None:
                raise Unsplittable("text objects or graphics states cross the place")
            self.before.setdefault(place, []).extend(self._new_part())
            here = here[1:]
        if here:
            if not may_cut:
                raise Unsplittable("text objects or graphics states cross the place")
            rest = self.instructions[index]
            parts: list[Any] = []
            gone = self.done
            for cut in here:
                first, rest = _cut_show(rest, (cut - gone) * width)
                self.counts[-1] += cut - gone
                parts += [first, *self._new_part()]
                gone = cut
            self.counts[-1] += self.done + count - gone
            self.instead[index] = [*parts, rest]
        else:
            self.counts[-1] += count
        self.done += count

    def in_place(self) -> None:
        """Cut the sequence where it stands, if each place is at its own level."""
        seq = self.seq
        previous = seq.start
        for index, count, width in seq.shows:
            places = [p for p in range(previous + 1, index + 1) if seq.level[p - seq.start - 1]]
            self._show(
                index,
                count,
                width,
                places[-1] if places else None,
                seq.level[index - seq.start - 1],
            )
            if count:
                previous = index

    def by_text_objects(self) -> None:
        """For a sequence around whole text objects, such as ``BDC BT .. ET re f EMC``: give
        each text object its own sequence inside it, and each stretch of painting between
        them one of its own, so that the text can be cut."""
        seq = self.seq
        shows = {i: (n, width) for i, n, width in seq.shows}
        self.dropped = {seq.start, seq.end}
        used = False  # has the original MCID its sequence yet

        def open_part() -> list[Any]:
            nonlocal used
            if not used:
                used = True
                return [_opening(seq, self.ids[0])]
            return self._new_part()[1:]

        gap: list[int] = []
        i = seq.start + 1
        while i <= seq.end:
            name = _name(self.instructions[i])
            if i < seq.end and name != "BT":
                gap.append(i)
                i += 1
                continue
            self._painting(gap, open_part)
            gap = []
            if i == seq.end:
                break
            close = next(
                (j for j in range(i + 1, seq.end) if _name(self.instructions[j]) == "ET"), None
            )
            if close is None:
                raise Unsplittable("text objects or graphics states cross the place")
            if any(shows.get(j, (0, 0))[0] for j in range(i, close)):
                self.before.setdefault(i + 1, []).extend(open_part())
                first = True
                for j in range(i + 1, close):
                    if j in shows:
                        count, width = shows[j]
                        # a cut where the text object begins is already made
                        cuts = self.cuts
                        if first:
                            self.cuts = [c for c in cuts if c != self.done]
                        self._show(j, count, width, j, True)
                        self.cuts = cuts
                        first = first and not count
                self.before.setdefault(close, []).append(_closing())
            i = close + 1

    def _painting(self, gap: list[int], open_part: Callable[[], list[Any]]) -> None:
        names = [_name(self.instructions[i]) for i in gap]
        painted = [k for k, n in enumerate(names) if n == "sh" or (n in _PAINT and n != "n")]
        if not painted:
            return
        low = next(k for k, n in enumerate(names) if n in _PATH or n == "sh")
        high = painted[-1]
        depth = 0
        for n in names[low : high + 1]:
            depth += (n == "q") - (n == "Q")
            if depth < 0:
                raise Unsplittable("text objects or graphics states cross the place")
        if depth:
            raise Unsplittable("text objects or graphics states cross the place")
        self.before.setdefault(gap[low], []).extend(open_part())
        self.before.setdefault(gap[high] + 1, []).insert(0, _closing())


def renumber(glyphs: list[Glyph], cut: dict[int, list[tuple[int, int]]]) -> list[Glyph]:
    """``glyphs`` as they are read after the sequences in ``cut`` were cut into their parts."""
    ids = {
        mcid: iter([new for new, count in parts for _ in range(count)])
        for mcid, parts in cut.items()
    }
    return [replace(g, mcid=next(ids[g.mcid])) if g.mcid in ids else g for g in glyphs]

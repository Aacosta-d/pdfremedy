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


def used_mcids(instructions: list[Any], resources: Any) -> int:
    """One more than the highest MCID the content names."""
    found = [_mcid(_properties(i, resources)) for i in instructions]
    return max((m + 1 for m in found if m is not None), default=0)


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


def _read(instructions: list[Any], resources: Any, mcid: int) -> _Sequence:
    starts = [i for i, x in enumerate(instructions) if _mcid(_properties(x, resources)) == mcid]
    if len(starts) != 1:
        raise Unsplittable("its marked content is not on the page exactly once")
    start = starts[0]
    q = 0
    in_text = in_path = False
    width: int | None = None
    saved: list[int | None] = []
    at: tuple[int, bool] | None = None
    low = False
    shows: list[tuple[int, int, int]] = []
    level: list[bool] = []
    for i, instr in enumerate(instructions):
        name = _name(instr)
        if at is not None:
            level.append((q, in_text) == at and not in_path and not low)
            if name == "EMC":
                props = _properties(instructions[start], resources) or {}
                return _Sequence(
                    instructions[start].operands[0], props, start, i, shows, at[1], level
                )
            if name in ("BDC", "BMC", "Do", "BI"):
                raise Unsplittable("its marked content holds other content than text")
        if i == start:
            at = (q, in_text)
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
        if at is not None and i > start:
            low = low or q < at[0] or (at[1] and not in_text)
            if name in _SHOW:
                data = _strings(instr)
                if width is None or any(len(s) % width for s in data):
                    raise Unsplittable("its font does not show where one character ends")
                shows.append((i, sum(len(s) for s in data) // width, width))
    raise Unsplittable("its marked content is never closed")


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


def split(
    instructions: list[Any],
    resources: Any,
    mcid: int,
    cuts: list[int],
    characters: int,
    first_new: int,
) -> tuple[list[Any], list[tuple[int, int]]]:
    """``instructions`` with the sequence ``mcid`` cut before its characters ``cuts``
    (ascending, each in ``1 .. characters - 1``), and its parts in order as
    ``(MCID, characters)``: the first keeps ``mcid``, the others are numbered from
    ``first_new``. ``characters`` is how many characters the text reader found in it."""
    seq = _read(instructions, resources, mcid)
    if any(key in seq.props for key in _REPLACEMENT):
        raise Unsplittable("its marked content has replacement text")
    if sum(n for _, n, _ in seq.shows) != characters:
        raise Unsplittable("the characters of its marked content cannot be told apart")
    builder = _Builder(instructions, seq, cuts, mcid, first_new)
    try:
        builder.in_place()
    except Unsplittable:
        if seq.in_text:
            raise
        builder = _Builder(instructions, seq, cuts, mcid, first_new)
        builder.by_text_objects()
    return builder.result()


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

    def result(self) -> tuple[list[Any], list[tuple[int, int]]]:
        out: list[Any] = []
        for i, instr in enumerate(self.instructions):
            out += self.before.get(i, [])
            if i not in self.dropped:
                out += self.instead.get(i, [instr])
        return out, list(zip(self.ids, self.counts, strict=True))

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


def renumber(glyphs: list[Glyph], mcid: int, parts: list[tuple[int, int]]) -> list[Glyph]:
    """``glyphs`` as they are read after :func:`split`."""
    ids = [new for new, count in parts for _ in range(count)]
    out: list[Glyph] = []
    seen = 0
    for glyph in glyphs:
        if glyph.mcid == mcid:
            glyph = replace(glyph, mcid=ids[seen])
            seen += 1
        out.append(glyph)
    return out

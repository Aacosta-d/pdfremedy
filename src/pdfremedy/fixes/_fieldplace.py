"""Where on its page is a form field read? For ``form-struct``, the fields the structure tree
does not name. The proof is the page's own text: its characters, with their marked-content IDs,
and which element each ID belongs to. See ADR 0017.

Boxes are in pdfminer's layout space: ``(x0, y0, x1, y1)`` with y going up.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._mcidtext import Glyph, inside

# In line heights of the text beside the field (ADR 0017, "How far the text may be")
ADJACENT = 1.0  # a label this close beside the field is its own
MAX_GAP = 8.0  # further than this, the text is another column's
CAPTION = 1.5  # text this close above or below the field may be its caption


class Hold(Exception):
    """The page does not show where the field is read. The message says why."""


class Inside(Hold):
    """The field is inside these marked-content sequences."""

    def __init__(self, mcids: frozenset[int]) -> None:
        super().__init__("it is inside a marked content sequence, with text before and after it")
        self.mcids = mcids


@dataclass(frozen=True)
class Place:
    """Right after (or before) the marked content ``mcids``."""

    mcids: frozenset[int]
    after: bool
    under: bool  # the text is under the field, not beside it
    other: int | None = None
    """For a field beside text: the MCID of the nearest text on the other side of its line."""


def same_line(box: Rect, field: Rect) -> bool:
    """At least half of the height of ``box`` is within the height of ``field``."""
    overlap = min(box[3], field[3]) - max(box[1], field[1])
    return box[3] > box[1] and overlap >= 0.5 * (box[3] - box[1])


def fields_share_line(a: Rect, b: Rect) -> bool:
    overlap = min(a[3], b[3]) - max(a[1], b[1])
    return overlap >= 0.5 * min(a[3] - a[1], b[3] - b[1])


def _centre(box: Rect) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _side(glyph: Glyph, field: Rect) -> int:
    """-1 if the character is read before the field (above it, or left of it on its line),
    1 if after."""
    x, y = _centre(field)
    if glyph.box is not None and same_line(glyph.box, field):
        return -1 if glyph.cx < x else 1
    return -1 if glyph.cy > y else 1


def _lines(glyphs: Iterable[Glyph]) -> int:
    count = 0
    last: float | None = None
    for glyph in sorted(glyphs, key=lambda g: -g.cy):
        height = glyph.box[3] - glyph.box[1] if glyph.box else 0.0
        if last is None or last - glyph.cy > height / 2:
            count += 1
            last = glyph.cy
    return count


def _is_inside_sequence(glyphs: Sequence[Glyph], mcids: frozenset[int], field: Rect) -> set[int]:
    """The sides (-1 before, 1 after) of the field on which these sequences have text."""
    return {
        _side(g, field)
        for g in glyphs
        if g.mcid in mcids and not g.blank and not inside(g, [field])
    }


def _gap(glyph: Glyph, field: Rect) -> float:
    """The distance from the field to a character beside it, in that character's height."""
    if glyph.box is None:
        return 0.0
    height = glyph.box[3] - glyph.box[1]
    return max(field[0] - glyph.box[2], glyph.box[0] - field[2], 0.0) / height


def _has_caption(glyphs: Sequence[Glyph], field: Rect, beside: int | None) -> bool:
    """Text of another sequence directly above or below the field."""
    for g in glyphs:
        if g.blank or g.box is None or g.mcid == beside or same_line(g.box, field):
            continue
        x0, y0, x1, y1 = g.box
        height = y1 - y0
        distance = max(y0 - field[3], field[1] - y1)
        if min(x1, field[2]) > max(x0, field[0]) and distance <= CAPTION * height:
            return True
    return False


def locate(field: Rect, glyphs: Sequence[Glyph], placed: Sequence[Rect]) -> Place:
    """``glyphs`` are those of the field's page that are not artifacts; ``placed`` the boxes of
    the fields there that the tree already names. Raises :class:`Hold`."""
    under = [g for g in glyphs if inside(g, [field]) and not (g.blank and g.mcid is None)]
    if under:
        if any(g.mcid is None for g in under):
            raise Hold("the text under it is not tagged")
        mcids = frozenset(g.mcid for g in under if g.mcid is not None)
        sides = _is_inside_sequence(glyphs, mcids, field)
        if len(sides) > 1:
            raise Inside(mcids)
        return Place(mcids, after=sides != {1}, under=True)

    line = [g for g in glyphs if not g.blank and g.box and same_line(g.box, field)]
    if not line:
        raise Hold("there is no text on its line to show where it is read")
    tallest = max(g.box[3] - g.box[1] for g in line if g.box)
    if field[3] - field[1] > 2 * tallest and _lines(line) > 1:
        raise Hold("it is beside several lines of text")
    x, _ = _centre(field)
    left = max((g for g in line if g.cx < x), key=lambda g: g.box[2] if g.box else 0, default=None)
    right = min(
        (g for g in line if g.cx >= x), key=lambda g: g.box[0] if g.box else 0, default=None
    )
    anchor = left or right
    if left and right and _gap(left, field) > ADJACENT and _gap(right, field) <= ADJACENT:
        anchor = right
    if anchor is None:  # line is not empty, so one of the two is there
        raise Hold("there is no text on its line to show where it is read")
    gap = _gap(anchor, field)
    if gap > MAX_GAP or (gap > ADJACENT and _has_caption(glyphs, field, anchor.mcid)):
        raise Hold("the text on its line is too far away to be its label")
    low, high = sorted((anchor.cx, x))
    if any(fields_share_line(o, field) and low < _centre(o)[0] < high for o in placed):
        raise Hold("another field lies between it and the text beside it")
    if anchor.mcid is None:
        raise Hold("the text beside it is not tagged")
    mcids = frozenset((anchor.mcid,))
    after = anchor is left
    if (1 if after else -1) in _is_inside_sequence(glyphs, mcids, field):
        raise Inside(mcids)
    other = right if after else None
    return Place(mcids, after, under=False, other=None if other is None else other.mcid)


def label_of_mark(field: Rect, glyphs: Sequence[Glyph], mcids: frozenset[int]) -> int | None:
    """For a field over a drawn mark, such as a box character: the MCID of the text right
    beside it, its label."""
    mark = "".join(g.text for g in glyphs if g.mcid in mcids and inside(g, [field]))
    if not mark.strip(" _\t\xa0") or any(c.isalnum() for c in mark):
        return None
    right = [
        g
        for g in glyphs
        if g.box
        and any(c.isalnum() for c in g.text)
        and same_line(g.box, field)
        and g.cx > field[2]
    ]
    label = min(right, key=lambda g: g.cx, default=None)
    if label is None or label.mcid in mcids or _gap(label, field) > ADJACENT:
        return None
    return label.mcid


def cut_point(sequence: Sequence[Glyph], field: Rect) -> int:
    """How many characters of a sequence (in content order) are read before the field: those
    left of its centre on its line, those above, and blanks and underscores under it. 0 or
    ``len(sequence)`` means the sequence does not need cutting."""
    sides = [
        None if g.blank else -1 if inside(g, [field]) and g.text == "_" else _side(g, field)
        for g in sequence
    ]
    cut = next((i for i, side in enumerate(sides) if side == 1), len(sequence))
    while cut < len(sequence):
        g = sequence[cut]
        if not (g.blank or (g.text == "_" and cut and sequence[cut - 1].text == "_")):
            break
        cut += 1
    if -1 in sides[cut:]:
        raise Hold("the text around it is not drawn in reading order")
    if 0 < cut < len(sequence):
        a, b = sequence[cut - 1], sequence[cut]
        both = a.text.isalnum() and b.text.isalnum()
        if both and a.box and b.box and same_line(a.box, field) and b.box[0] - a.box[2] < 1:
            raise Hold("it lies over the middle of a word")
    return cut


def in_reading_order(fields: dict[Any, Rect]) -> list[Any]:
    """Keys of ``fields`` line by line from the top, each line from the left."""
    lines: list[list[Any]] = []
    for key in sorted(fields, key=lambda k: -_centre(fields[k])[1]):
        if lines and fields_share_line(fields[lines[-1][0]], fields[key]):
            lines[-1].append(key)
        else:
            lines.append([key])
    return [key for line in lines for key in sorted(line, key=lambda k: fields[k][0])]

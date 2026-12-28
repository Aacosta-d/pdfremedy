"""Where on its page is a form field read? For ``form-struct``, the fields the structure tree
does not name. The proof is the page's own text: its characters, with their marked-content IDs,
and which element each ID belongs to. See ADR 0017.

Boxes are in pdfminer's layout space: ``(x0, y0, x1, y1)`` with y going up.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right, insort
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Any

from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._mcidtext import Glyph, inside

# In line heights of the text beside the field (ADR 0017, "How far the text may be")
ADJACENT = 1.0  # a label this close beside the field is its own
MAX_GAP = 8.0  # further than this, the text is another column's
CAPTION = 1.5  # text this close above or below the field may be its caption
BELOW = 1.0  # a caption under the field is this close; further down it is the next text
COLUMN_GAP = 1.0  # a wider gap in a caption line starts the next column's caption
OVERHANG = 0.5  # of the field's width: a caption reaching further out is not its own

# why a field is held that a person can settle by saying which text it is read after
SEVERAL_LINES = "it is beside several lines of text"
NO_LINE_TEXT = "there is no text on its line to show where it is read"
TOO_FAR = "the text on its line is too far away to be its label"
FIELD_BETWEEN = "another field lies between it and the text beside it"
SEVERAL_CAPTIONS = "more than one piece of text above or below it could be its caption"
UNCLEAR_CAPTION = "the text above or below it is not clearly its caption"
ROW_SIDES = "the fields of its row do not all have a caption on the same side"


class Hold(Exception):
    """The page does not show where the field is read. The message says why."""


class Alone(Hold):
    """Nothing on the field's line shows where it is read: a caption may."""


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


class PageText:
    """The glyphs of a page, indexed so that a field only looks at those level with it."""

    def __init__(self, glyphs: Sequence[Glyph]) -> None:
        self.glyphs = glyphs
        self._by_height = sorted(range(len(glyphs)), key=lambda i: glyphs[i].cy)
        self._heights = [glyphs[i].cy for i in self._by_height]
        self._runs: dict[int, list[Glyph]] = {}
        for g in glyphs:
            if g.mcid is not None:
                self._runs.setdefault(g.mcid, []).append(g)

    def level(self, field: Rect) -> list[Glyph]:
        """Those with their centre within the height of ``field``, in content order. No other
        glyph can be under the field or on its line."""
        low = bisect_left(self._heights, field[1] - 1)
        high = bisect_right(self._heights, field[3] + 1)
        return [self.glyphs[i] for i in sorted(self._by_height[low:high])]

    def of(self, mcids: Iterable[int]) -> list[Glyph]:
        return [g for mcid in mcids for g in self._runs.get(mcid, ())]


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


def locate(field: Rect, page: PageText, placed: Sequence[Rect]) -> Place:
    """``page`` holds the glyphs of the field's page that are not artifacts; ``placed`` the
    boxes of the fields there that the tree already names. Raises :class:`Hold`."""
    level = page.level(field)
    under = [g for g in level if inside(g, [field]) and not (g.blank and g.mcid is None)]
    if under:
        if any(g.mcid is None for g in under):
            raise Hold("the text under it is not tagged")
        mcids = frozenset(g.mcid for g in under if g.mcid is not None)
        sides = _is_inside_sequence(page.of(mcids), mcids, field)
        if len(sides) > 1:
            raise Inside(mcids)
        return Place(mcids, after=sides != {1}, under=True)

    line = [g for g in level if not g.blank and g.box and same_line(g.box, field)]
    if not line:
        raise Alone(NO_LINE_TEXT)
    tallest = max(g.box[3] - g.box[1] for g in line if g.box)
    if field[3] - field[1] > 2 * tallest and _lines(line) > 1:
        raise Hold(SEVERAL_LINES)
    x, _ = _centre(field)
    left = max((g for g in line if g.cx < x), key=lambda g: g.box[2] if g.box else 0, default=None)
    right = min(
        (g for g in line if g.cx >= x), key=lambda g: g.box[0] if g.box else 0, default=None
    )
    anchor = left or right
    if left and right and _gap(left, field) > ADJACENT and _gap(right, field) <= ADJACENT:
        anchor = right
    if anchor is None:  # line is not empty, so one of the two is there
        raise Alone(NO_LINE_TEXT)
    gap = _gap(anchor, field)
    if gap > MAX_GAP or (gap > ADJACENT and _has_caption(page.glyphs, field, anchor.mcid)):
        raise Alone(TOO_FAR)
    low, high = sorted((anchor.cx, x))
    if any(fields_share_line(o, field) and low < _centre(o)[0] < high for o in placed):
        raise Hold(FIELD_BETWEEN)
    if anchor.mcid is None:
        raise Hold("the text beside it is not tagged")
    mcids = frozenset((anchor.mcid,))
    after = anchor is left
    if (1 if after else -1) in _is_inside_sequence(page.of(mcids), mcids, field):
        raise Inside(mcids)
    other = right if after else None
    return Place(mcids, after, under=False, other=None if other is None else other.mcid)


def in_empty_column(
    field: Rect,
    empty: tuple[float, float] | None,
    label: tuple[float, float] | None,
    *,
    next_left: float | None,
    last: bool,
    label_first: bool,
    tolerance: float,
) -> bool:
    """Is a field beside the text of one table cell in the empty cell past it? ``empty`` and
    ``label`` are the left and right edges of the text that other rows have in those two
    columns, ``next_left`` where the column after the empty one starts, ``last`` whether there
    is none. False if it is shown to be in the text's column. Raises :class:`Hold`."""
    x0, x1 = field[0], field[2]
    there = empty is not None and x0 >= empty[0] - tolerance
    if there and empty is not None and not last:
        there = x1 <= empty[1] + 1 if next_left is None else x0 < empty[1] and x1 <= next_left + 1
    if label_first:
        # Ending before the empty column's text is not enough: that text can be right-aligned
        # in a column that starts further left. So it must also start where the text does.
        here = label is not None and (
            x1 <= label[1] + 1
            or (empty is not None and x1 <= empty[0] + 1 and x0 <= label[1] + tolerance)
        )
    else:
        here = label is not None and x0 >= label[0] - 1
    if there == here:
        raise Hold("the other rows of its table do not show which cell it is in")
    return there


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


# ---- the texts a person can choose from, when the page does not settle the place


def _away(box: Rect, field: Rect) -> float:
    dx = max(field[0] - box[2], box[0] - field[2], 0.0)
    dy = max(field[1] - box[3], box[1] - field[3], 0.0)
    return dx * dx + dy * dy


class Nearest:
    """The sequences of a page that have words, looked up by their distance to a field."""

    def __init__(self, runs: dict[int, list[Glyph]]) -> None:
        self.boxes: dict[int, list[Rect]] = {}
        self.around: dict[int, Rect] = {}
        for mcid, run in runs.items():
            boxes = [g.box for g in run if g.box and not g.blank]
            if not boxes or not any(c.isalnum() for g in run for c in g.text):
                continue
            self.boxes[mcid] = boxes
            self.around[mcid] = (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )

    def to(self, field: Rect, count: int) -> list[int]:
        """The MCIDs of the ``count`` closest ones, the closest first."""
        # the box around a sequence is never further away than its characters, so most
        # sequences need not be measured character by character
        best: list[tuple[float, int]] = []
        for least, mcid in sorted((_away(box, field), m) for m, box in self.around.items()):
            if len(best) == count and least > best[-1][0]:
                break
            insort(best, (min(_away(b, field) for b in self.boxes[mcid]), mcid))
            del best[count:]
        return [mcid for _, mcid in best]


def words(run: Sequence[Glyph]) -> str:
    """The text of a sequence, with a space where the page leaves a gap or starts a line."""
    out: list[str] = []
    last: Glyph | None = None
    for g in run:
        if last is not None and last.box and g.box:
            height = max(last.box[3] - last.box[1], 1.0)
            gap = g.box[0] - last.box[2]
            if abs(g.cy - last.cy) > height / 2 or gap > 0.15 * height or gap < -height:
                out.append(" ")
        out.append(g.text)
        last = g
    return "".join(out)


def side_of(field: Rect, run: Sequence[Glyph]) -> str:
    """Where the sequence is, seen from the field: for two choices with the same text."""
    boxes = [g.box for g in run if g.box and not g.blank]
    box = min(boxes, key=lambda b: _away(b, field))
    if same_line(box, field):
        return "left of the field" if _centre(box)[0] < _centre(field)[0] else "right of the field"
    return "above the field" if _centre(box)[1] > _centre(field)[1] else "below the field"


# ---- a caption above or below the field


@dataclass(frozen=True)
class Caption:
    """A field read at its caption: right after it (above the field) or right before it
    (below). Indexes are into the glyphs given to :func:`captions`."""

    mcid: int
    after: bool
    cut: int
    """Characters of the caption's sequence that are read before the field."""
    anchor: int
    """A character of the field's own part of the caption."""
    across: tuple[int, int] | None
    """The characters on either side of the cut, if the sequence has to be cut."""


@dataclass(frozen=True)
class _Chunk:
    """The part of a caption line that is over or under the field."""

    first: int
    last: int
    x0: float
    x1: float
    cy: float
    height: float


def _near(glyph: Glyph, field: Rect, above: bool) -> float | None:
    """How far above (or below) the field a character is, in its height, if close enough."""
    if glyph.box is None or not glyph.text.strip():
        return None
    x0, y0, x1, y1 = glyph.box
    if y1 <= y0 or min(x1, field[2]) <= max(x0, field[0]):
        return None
    distance = (y0 - field[3] if above else field[1] - y1) / (y1 - y0)
    return distance if -0.5 <= distance <= CAPTION else None


def _chunk(
    glyphs: Sequence[Glyph], run: Sequence[int], nearest: Glyph, field: Rect
) -> _Chunk | None:
    """``run`` are the indexes of the caption's sequence. None if the line has no single part
    at the field, that part has no words, or it reaches well past the field."""
    height = nearest.box[3] - nearest.box[1] if nearest.box else 0.0
    line = sorted(
        (
            (g.box[0], g.box[2], i)
            for i in run
            if (g := glyphs[i]).box and not g.blank and abs(g.cy - nearest.cy) < height / 2
        ),
    )
    parts: list[list[tuple[float, float, int]]] = []
    for item in line:
        if parts and item[0] - parts[-1][-1][1] <= COLUMN_GAP * height:
            parts[-1].append(item)
        else:
            parts.append([item])
    here = [p for p in parts if min(p[-1][1], field[2]) > max(p[0][0], field[0])]
    if len(here) > 1:  # a neighbour's caption may start under this field
        here = [
            p
            for p in here
            if min(p[-1][1], field[2]) - max(p[0][0], field[0]) >= (p[-1][1] - p[0][0]) / 2
        ]
    if len(here) != 1:
        return None
    x0, x1 = here[0][0][0], here[0][-1][1]
    if max(field[0] - x0, x1 - field[2]) > OVERHANG * (field[2] - field[0]):
        return None
    indexes = [i for _, _, i in here[0]]
    if not any(c.isalnum() for i in indexes for c in glyphs[i].text):
        return None
    return _Chunk(min(indexes), max(indexes), x0, x1, nearest.cy, height)


def _caption_cut(
    glyphs: Sequence[Glyph], run: Sequence[int], chunk: _Chunk, field: Rect, after: bool
) -> Caption:
    cut = run.index(chunk.last) + 1 if after else run.index(chunk.first)
    while after and cut < len(run) and glyphs[run[cut]].blank:
        cut += 1
    _, middle = _centre(field)
    for at, index in enumerate(run):
        g = glyphs[index]
        if g.blank:
            continue
        if abs(g.cy - chunk.cy) < chunk.height / 2:
            before = g.cx <= chunk.x1 if after else g.cx < chunk.x0
        else:
            before = g.cy > middle
        if before != (at < cut):
            raise Hold("the text around it is not drawn in reading order")
    across = (run[cut - 1], run[cut]) if 0 < cut < len(run) else None
    mcid = glyphs[chunk.first].mcid or 0  # a run of one sequence
    return Caption(mcid, after, cut, chunk.first if not after else chunk.last, across)


class _Edges:
    """The characters of a page by height, to look only at those close above or below."""

    def __init__(self, glyphs: Sequence[Glyph]) -> None:
        # a box that is not finite has no place, and would break the order of the lists
        boxes = [
            (g.box, i)
            for i, g in enumerate(glyphs)
            if g.box and not g.artifact and all(map(isfinite, g.box))
        ]
        self._tallest = max((b[3] - b[1] for b, _ in boxes), default=0.0)
        self._low = sorted((b[1], i) for b, i in boxes)
        self._high = sorted((b[3], i) for b, i in boxes)

    def close(self, field: Rect, above: bool) -> list[int]:
        """No other character can pass :func:`_near`."""
        reach, over = CAPTION * self._tallest + 1, 0.5 * self._tallest + 1
        if above:
            edges, low, high = self._low, field[3] - over, field[3] + reach
        else:
            edges, low, high = self._high, field[1] - reach, field[1] + over
        return [i for _, i in edges[bisect_left(edges, (low,)) : bisect_right(edges, (high,))]]


def captions(fields: dict[Any, Rect], glyphs: Sequence[Glyph]) -> dict[Any, Caption | Hold]:
    """For fields with nothing on their line: the caption each is read at, or why none. A
    field with no text close above or below is not in the result. The fields of one line of
    the page must all take their captions from the same side (ADR 0017)."""
    runs: dict[int, list[int]] = {}
    for i, g in enumerate(glyphs):
        if g.mcid is not None and not g.artifact:
            runs.setdefault(g.mcid, []).append(i)
    edges = _Edges(glyphs)
    out: dict[Any, Caption | Hold] = {}
    sides: dict[Any, dict[bool, _Chunk]] = {}
    for key, field in fields.items():
        near: dict[bool, Glyph] = {}
        mcids: set[int | None] = set()
        for above in (True, False):
            found = [
                (d, i)
                for i in edges.close(field, above)
                if (d := _near(glyphs[i], field, above)) is not None
            ]
            if found:
                distance, nearest = min(found)
                if above or distance <= BELOW:
                    near[above] = glyphs[nearest]
                mcids.update(glyphs[i].mcid for _, i in found)
        if not mcids:
            continue
        if len(mcids) > 1:
            out[key] = Hold(SEVERAL_CAPTIONS)
            continue
        (mcid,) = mcids
        if mcid is None:
            out[key] = Hold("the text above or below it is not tagged")
            continue
        chunks = {
            above: chunk
            for above, g in near.items()
            if (chunk := _chunk(glyphs, runs[mcid], g, field)) is not None
        }
        if chunks:
            sides[key] = chunks
        else:
            out[key] = Hold(UNCLEAR_CAPTION)

    order = in_reading_order(fields)
    rows: list[list[Any]] = []
    for key in order:
        if rows and fields_share_line(fields[rows[-1][0]], fields[key]):
            rows[-1].append(key)
        else:
            rows.append([key])
    chosen: dict[Any, bool] = {}
    for row in rows:
        common = {True, False}
        for key in row:
            common &= sides.get(key, {}).keys()
        if len(row) == 1 and len(common) == 2:
            # both sides are one sequence: before the lower text is also after the upper one
            chunks = sides[row[0]]
            between = runs[glyphs[chunks[False].first].mcid or 0]
            gap = between[between.index(chunks[True].last) + 1 : between.index(chunks[False].first)]
            if chunks[True].last < chunks[False].first and all(glyphs[i].blank for i in gap):
                common = {False}
        if len(common) == 1:
            chosen.update(dict.fromkeys(row, common.pop()))
            continue
        reason = (
            "it has text above and below, and either could be its caption" if common else ROW_SIDES
        )
        for key in row:
            if key in sides:
                out[key] = Hold(reason)

    taken: dict[tuple[int, int], list[Any]] = {}
    for key, above in chosen.items():
        chunk = sides[key][above]
        taken.setdefault((chunk.first, chunk.last), []).append(key)
    for chunk_keys in taken.values():
        for key in chunk_keys:
            if len(chunk_keys) > 1:
                out[key] = Hold("another field could have the same caption")
                continue
            chunk = sides[key][chosen[key]]
            run = runs[glyphs[chunk.first].mcid or 0]
            try:
                out[key] = _caption_cut(glyphs, run, chunk, fields[key], chosen[key])
            except Hold as why:
                out[key] = why
    return out

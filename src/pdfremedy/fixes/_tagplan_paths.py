"""Paths that are not decorative by the artifacts-graphics rules: artifact or figure?

Every painted path outside marked content that ``artifacts-graphics`` leaves alone has a label
for why it was left: ``curve``, ``other`` (several subpaths, clips, slanted shapes, wide strokes),
``sliver`` (a thin dot or square), ``short`` (a thin straight line that is only too short),
``frame`` (a stroked rectangle), ``strip`` (a filled rectangle, long and thin by ratio, at most
``MAX_STRIP`` thick), ``line`` (a rule dropped by the neighbourhood rule), ``strike`` (a line
through text), ``pattern`` (one of many parallel lines) or ``bar`` (a filled rectangle with no
text in it).

Touching paths form a drawing. A drawing is made of artifacts when all of its paths are
``short``, ``line``, ``strip`` or ``frame`` (straight, thin, outlined or a long thin fill) and it
encloses text (text inside its box): the borders of a table, a frame around a notice. Dots and
squares (``sliver``) may sit where two borders cross, but never outnumber the lines twice over:
a code is mostly dots. Separately, a ``line`` (a rule, a separator, an underline) is an artifact
even if it encloses nothing, unless three or more paths that stay figures lie next to it.
Anything else stays a figure, so a chart (bars, curves, axes that touch them), a QR code or a
logo is never hidden, even if it has labels.
"""

from __future__ import annotations

from collections.abc import Container, Sequence
from dataclasses import dataclass

from pdfremedy.fixes._artifact_chars import PageChars
from pdfremedy.fixes._artifact_near import near_graphics
from pdfremedy.fixes._artifact_scan import Span
from pdfremedy.fixes._linktext import Rect

MAX_DRAWING_BOXES = 3_000  # paths of one page that are joined into drawings one by one
DRAWING_REACH = 1.0  # points: paths this close are one drawing
MIN_TEXT_INSIDE = 1  # characters a drawing must enclose to be a frame or a grid
MAX_STRIP = 6.0  # points: a filled strip thicker than this is a bar, not a border
CHECK_BUDGET = 20_000_000
ARTIFACT_LABELS = frozenset({"short", "line", "frame", "strip"})


@dataclass(frozen=True)
class Member:
    span: Span
    label: str


def _touches(a: Member, b: Member) -> bool:
    """Do the two paths meet? The outline of a frame meets what crosses its edge, not what
    lies well inside it."""
    ab, bb = a.span.bbox, b.span.bbox
    if not (
        bb[0] <= ab[2] + DRAWING_REACH
        and bb[2] >= ab[0] - DRAWING_REACH
        and bb[1] <= ab[3] + DRAWING_REACH
        and bb[3] >= ab[1] - DRAWING_REACH
    ):
        return False
    for frame, other in ((a, bb), (b, ab)):
        f = frame.span.bbox
        if frame.label == "frame":
            inner = (
                f[0] + DRAWING_REACH,
                f[1] + DRAWING_REACH,
                f[2] - DRAWING_REACH,
                f[3] - DRAWING_REACH,
            )
            if (
                other[0] > inner[0]
                and other[1] > inner[1]
                and other[2] < inner[2]
                and other[3] < inner[3]
            ):
                return False  # entirely inside the frame
    return True


def box_of(members: Sequence[Member]) -> Rect:
    boxes = [m.span.bbox for m in members]
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def group(members: Sequence[Member]) -> list[list[Member]]:
    """Join paths that touch (within ``DRAWING_REACH``) into drawings, in page order."""
    if not members:
        return []
    items = sorted(members, key=lambda m: (m.span.bbox, m.span.start))
    if len(items) > MAX_DRAWING_BOXES:
        return [items]
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(items):
        ab = a.span.bbox
        for j in range(i + 1, len(items)):
            bb = items[j].span.bbox
            if bb[0] > ab[2] + DRAWING_REACH:
                break  # sorted by x0: no later box starts closer
            if _touches(a, items[j]):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    groups: dict[int, list[Member]] = {}
    for i, m in enumerate(items):
        groups.setdefault(find(i), []).append(m)
    out = [sorted(g, key=lambda m: m.span.start) for g in groups.values()]
    out.sort(key=lambda g: g[0].span.start)
    return out


def split(
    groups: Sequence[list[Member]], chars: PageChars
) -> tuple[list[list[Member]], list[list[Member]]]:
    """(drawings that are artifacts, drawings that are figures). A drawing is an artifact when
    its paths are all straight and it encloses text."""
    budget = [CHECK_BUDGET]
    artifacts: list[list[Member]] = []
    figures: list[list[Member]] = []
    for g in groups:
        lines = sum(m.label in ARTIFACT_LABELS for m in g)
        dots = sum(m.label == "sliver" for m in g)
        # a grid has a dot where two borders cross; a code is nothing but dots
        ok = lines + dots == len(g) and dots <= 2 * lines
        inside = chars.inside(box_of(g), budget) if ok else None
        if inside is not None and inside[0] >= MIN_TEXT_INSIDE:
            artifacts.append(g)
        else:
            figures.append(g)
    return artifacts, figures


def resolve_lines(
    artifacts: list[list[Member]], figures: list[list[Member]]
) -> tuple[list[list[Member]], list[list[Member]]]:
    """Rules, separators and underlines (``line``: thin, straight, at least 6 pt) are artifacts
    even when they enclose nothing, unless the neighbourhood rule of artifacts-graphics holds
    for them: three or more other paths that stay figures lie next to them (a chart's axis
    beside its bars, the edge of a code). Counted against the final figures, one round."""
    lines = [m for g in artifacts + figures for m in g if m.label == "line"]
    if not lines:
        return artifacts, figures
    fig_boxes = [m.span.bbox for g in figures for m in g if m.label != "line"]
    near = near_graphics([m.span.bbox for m in lines], fig_boxes)
    stay = set(range(len(lines))) if near is None else near
    stays = {id(m) for i, m in enumerate(lines) if i in stay}
    out_art: list[list[Member]] = []
    out_fig: list[list[Member]] = []
    for g in artifacts:
        rest = [m for m in g if id(m) not in stays or m.label != "line"]
        out_art.append(rest)
        out_fig.extend([m] for m in g if id(m) in stays)
    for g in figures:
        keep = [m for m in g if m.label != "line" or id(m) in stays]
        out_art.extend([m] for m in g if m.label == "line" and id(m) not in stays)
        if keep:
            out_fig.append(keep)
    return [g for g in out_art if g], out_fig


JOIN_GAP = 1.0  # points: how far a short piece may be from the border it continues
MAX_JOIN_CHECKS = 2_000_000
SPLINTER_WIDTH = 1.0  # points: the short side of a splinter of a table rule
SPLINTER_LENGTH = 3.0  # points: its long side
SPLINTER_TOL = 0.5  # points: how far its centre line may be from the border's
_EPS = 1e-6


def _continues(p: Rect, b: Rect) -> bool:
    """Is ``p`` on the same line as ``b`` (both mostly vertical or both mostly horizontal) and
    no more than ``JOIN_GAP`` away from it?"""
    p_vertical = (p[3] - p[1]) >= (p[2] - p[0])
    b_vertical = (b[3] - b[1]) >= (b[2] - b[0])
    if p_vertical != b_vertical:
        return False
    across = max(p[0], b[0]) - min(p[2], b[2]) if p_vertical else max(p[1], b[1]) - min(p[3], b[3])
    along = max(p[1], b[1]) - min(p[3], b[3]) if p_vertical else max(p[0], b[0]) - min(p[2], b[2])
    return across <= JOIN_GAP and along <= JOIN_GAP


def _at_an_end(p: Rect, b: Rect) -> bool:
    """Does the piece ``p`` continue the border ``b`` at one of its ends? Their centre lines are
    within ``SPLINTER_TOL``, the piece does not run across the border (a square fits either way)
    and an end of the border is inside the piece or no more than ``JOIN_GAP`` from it. A mark
    in the middle of a line (a point on a number line, a value on an axis) does not."""
    for across, along in ((0, 1), (1, 0)):
        thick = b[across + 2] - b[across]
        if thick > MAX_STRIP or b[along + 2] - b[along] <= thick:
            continue  # not a border that runs this way
        if p[along + 2] - p[along] < p[across + 2] - p[across] - _EPS:
            continue
        centres = (p[across] + p[across + 2]) - (b[across] + b[across + 2])
        if abs(centres) / 2 <= SPLINTER_TOL and any(
            p[along] - JOIN_GAP <= end <= p[along + 2] + JOIN_GAP
            for end in (b[along], b[along + 2])
        ):
            return True
    return False


def join_splinters(
    artifacts: list[list[Member]],
    figures: list[list[Member]],
    marked: Sequence[Rect],
    filled: Container[int],
) -> tuple[list[list[Member]], list[list[Member]]]:
    """A table drawn cell by cell leaves splinters where the rules meet. A drawing of a single
    filled rectangle (``short`` or ``sliver``), at most ``SPLINTER_WIDTH`` by ``SPLINTER_LENGTH``,
    that continues a border already taken as an artifact at one of its ends is part of that
    border. ``marked`` holds the boxes of the decorative paths; the borders of the artifact
    drawings count too. ``filled`` holds the indexes of the operators that only fill: the box of
    a stroke leaves out its width. One round, like ``join_pieces``."""
    borders = list(marked) + [
        m.span.bbox for g in artifacts for m in g if m.label in ARTIFACT_LABELS - {"frame"}
    ]
    pieces: list[list[Member]] = []
    for g in figures:
        if len(g) != 1 or g[0].label not in ("short", "sliver"):
            continue
        if g[0].span.end not in filled:
            continue
        x0, y0, x1, y1 = g[0].span.bbox
        short, long = sorted((x1 - x0, y1 - y0))
        if short <= SPLINTER_WIDTH + _EPS and long <= SPLINTER_LENGTH + _EPS:
            pieces.append(g)
    if not borders or not pieces or len(borders) * len(pieces) > MAX_JOIN_CHECKS:
        return artifacts, figures
    joined = {id(g) for g in pieces if any(_at_an_end(g[0].span.bbox, b) for b in borders)}
    return (
        artifacts + [g for g in figures if id(g) in joined],
        [g for g in figures if id(g) not in joined],
    )


def join_pieces(
    artifacts: list[list[Member]], figures: list[list[Member]]
) -> tuple[list[list[Member]], list[list[Member]]]:
    """A short straight piece (``short``: thin, straight, under 6 pt) that lies on the same
    line as a border already confirmed as an artifact, and within ``JOIN_GAP`` of it, is one
    more piece of that border. One round: only the borders found before count, so pieces that
    join do not pull in others. Dots and squares (``sliver``), patterns and curves never join."""
    borders = [m.span.bbox for g in artifacts for m in g if m.label != "frame"]
    pieces = [g for g in figures if all(m.label == "short" for m in g)]
    if not borders or not pieces or len(borders) * sum(map(len, pieces)) > MAX_JOIN_CHECKS:
        return artifacts, figures
    joined = {
        id(g) for g in pieces if all(any(_continues(m.span.bbox, b) for b in borders) for m in g)
    }
    return (
        artifacts + [g for g in figures if id(g) in joined],
        [g for g in figures if id(g) not in joined],
    )

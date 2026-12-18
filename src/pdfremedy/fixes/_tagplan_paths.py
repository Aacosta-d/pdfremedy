"""Paths that are not decorative by the artifacts-graphics rules: artifact or figure?

Every painted path outside marked content that ``artifacts-graphics`` leaves alone has a label
for why it was left: ``curve``, ``other`` (several subpaths, clips, slanted shapes, wide strokes),
``sliver`` (a thin dot or square), ``short`` (a thin straight line that is only too short),
``frame`` (a stroked rectangle), ``line``
(a rule dropped by the neighbourhood rule), ``strike`` (a line through text), ``pattern`` (one of
many parallel lines) or ``bar`` (a filled rectangle with no text in it).

Touching paths form a drawing. A drawing is made of artifacts when all of its paths are
``short``, ``line`` or ``frame`` (straight, thin or outlined) and there is text inside it or
within ``TEXT_REACH`` of it: the borders of a table (cell borders come in short pieces), a
frame around a notice. Dots and squares (``sliver``)
may sit where two borders cross, but never outnumber the lines twice over: a code is mostly dots.
Anything else stays a figure, so a chart (bars, curves, axes that touch them), a QR code or a
logo is never hidden, even if it has labels.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from pdfremedy.fixes._artifact_chars import PageChars
from pdfremedy.fixes._artifact_scan import Span
from pdfremedy.fixes._linktext import Rect

MAX_DRAWING_BOXES = 3_000  # paths of one page that are joined into drawings one by one
DRAWING_REACH = 1.0  # points: paths this close are one drawing
MIN_TEXT_INSIDE = 1  # characters a drawing must have inside, or near, to be a frame or a grid
TEXT_REACH = 30.0  # points: how far from a border the text of its cell may start
CHECK_BUDGET = 20_000_000
MIN_GRID = 4  # confirmed border paths that make a page's borders a grid the rest may join
ARTIFACT_LABELS = frozenset({"short", "line", "frame"})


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


def _inside(inner: Rect, outer: Rect) -> bool:
    return (
        inner[0] >= outer[0] - DRAWING_REACH
        and inner[1] >= outer[1] - DRAWING_REACH
        and inner[2] <= outer[2] + DRAWING_REACH
        and inner[3] <= outer[3] + DRAWING_REACH
    )


def split(
    groups: Sequence[list[Member]], chars: PageChars
) -> tuple[list[list[Member]], list[list[Member]]]:
    """(drawings that are artifacts, drawings that are figures)."""
    budget = [CHECK_BUDGET]
    verdict: list[bool] = []
    straight: list[bool] = []
    for g in groups:
        lines = sum(m.label in ARTIFACT_LABELS for m in g)
        dots = sum(m.label == "sliver" for m in g)
        # a grid has a dot where two borders cross; a code is nothing but dots
        ok = lines + dots == len(g) and dots <= 2 * lines
        straight.append(ok)
        x0, y0, x1, y1 = box_of(g)
        reach = (x0 - TEXT_REACH, y0 - TEXT_REACH, x1 + TEXT_REACH, y1 + TEXT_REACH)
        inside = chars.inside(reach, budget) if ok else None
        verdict.append(inside is not None and inside[0] >= MIN_TEXT_INSIDE)
    # a straight piece inside the box of the borders already confirmed is one of them too (the
    # edge of a table can sit far from the text of its cells)
    confirmed = [m for g, v in zip(groups, verdict, strict=True) if v for m in g]
    if len(confirmed) >= MIN_GRID:
        area = box_of(confirmed)
        for i, g in enumerate(groups):
            if straight[i] and not verdict[i] and _inside(box_of(g), area):
                verdict[i] = True
    artifacts = [g for g, v in zip(groups, verdict, strict=True) if v]
    figures = [g for g, v in zip(groups, verdict, strict=True) if not v]
    return artifacts, figures

"""The plan ``tag-basic`` would follow for an untagged document. Read-only: nothing is written.

See docs/decisions/0007-basic-tagging.md. For each page the plan holds

- the text blocks in content-stream order (``_tagplan_blocks``), each with the instructions that
  draw it, so a later step can wrap them in marked content;
- the figures: images, forms without text, shadings and drawings that are not decorative;
- the paths the ``artifacts-graphics`` rules call decorative (all text counts as tagged, since
  every text block will be);
- why the page is refused, if it is.

A document is tagged only if every page is accepted and the document has text. Nothing here
uses a clock: every limit is a count.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes._artifact_chars import PageChars
from pdfremedy.fixes._artifact_scan import (
    IDENTITY,
    Budget,
    Counts,
    Matrix,
    multiply,
    scan_page,
)
from pdfremedy.fixes._bounds import _page_streams, bounds_of, decoded_size  # pyright: ignore[reportPrivateUsage]
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._linktext import Rect, number, to_layout_space
from pdfremedy.fixes._tagplan_blocks import Block, TooManyBlocks, build_blocks
from pdfremedy.fixes._tagplan_order import check_order
from pdfremedy.fixes._tagplan_read import PageRead, read_pages
from pdfremedy.fixes._tagplan_running import in_margin, mark_running
from pdfremedy.fixes._util import get, inherited, struct_root
from pdfremedy.fixes.artifacts_graphics import (
    PageAnalysis,
    _check_page,  # pyright: ignore[reportPrivateUsage]
    _drop_near_graphics,  # pyright: ignore[reportPrivateUsage]
    _drop_patterns,  # pyright: ignore[reportPrivateUsage]
    _horizontal,  # pyright: ignore[reportPrivateUsage]
)

MAX_PAGE_CONTENT_BYTES = 16 * 1024 * 1024
MAX_DRAWING_BOXES = 3_000  # boxes of one page that are joined into drawings one by one
DRAWING_REACH = 1.0  # points: boxes this close are one drawing

TOO_MUCH = "too much content"
MARGIN_ORDER = "text in the top or bottom margin is drawn out of order"


@dataclass(frozen=True)
class Figure:
    kind: str
    """``image``, ``form``, ``shading`` or ``drawing``."""
    bbox: Rect | None
    """In pdfminer's page space; None for a shading, whose area is not tracked."""


@dataclass
class PagePlan:
    index: int
    size: tuple[float, float] = (0.0, 0.0)
    """Width and height as the reader sees the page."""
    blocks: list[Block] = field(default_factory=lambda: [])
    figures: list[Figure] = field(default_factory=lambda: [])
    decorative: list[Rect] = field(default_factory=lambda: [])
    """Paths the artifacts-graphics rules mark, in page space."""
    merges: int = 0
    columns: int = 1
    paths_left: int = 0
    """Boxes of painted paths that are neither decorative nor text."""
    has_text: bool = False
    """The page draws text, even if the page was refused before its blocks were built."""
    refused: str | None = None


@dataclass
class DocumentPlan:
    pages: list[PagePlan] = field(default_factory=lambda: [])
    already_tagged: bool = False
    has_text: bool = False
    has_lang: bool = False
    running: int = 0
    """Blocks taken as running headers, footers or page numbers."""

    @property
    def refused_pages(self) -> list[PagePlan]:
        return [p for p in self.pages if p.refused is not None]

    @property
    def reason(self) -> str | None:
        """Why the document is not tagged, or None if it would be."""
        if self.already_tagged:
            return "already tagged"
        if not self.has_text:
            return "no text, needs OCR"
        refused = self.refused_pages
        if refused:
            return f"page {refused[0].index + 1}: {refused[0].refused}"
        return None

    @property
    def accepted(self) -> bool:
        return self.reason is None


def _names(instructions: list[Any]) -> list[str]:
    return [
        "EI" if isinstance(i, pikepdf.ContentStreamInlineImage) else str(i.operator)
        for i in instructions
    ]


def _page_size(mediabox: tuple[float, float, float, float], rotate: int) -> tuple[float, float]:
    w, h = mediabox[2] - mediabox[0], mediabox[3] - mediabox[1]
    return (h, w) if rotate in (90, 270) else (w, h)


def _unit_box(ctm: Matrix) -> Rect:
    pts = [(0, 0), (1, 0), (0, 1), (1, 1)]
    xs = [ctm[0] * x + ctm[2] * y + ctm[4] for x, y in pts]
    ys = [ctm[1] * x + ctm[3] * y + ctm[5] for x, y in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _form_box(form: Any, ctm: Matrix) -> Rect | None:
    box = get(form, "/BBox")
    if not isinstance(box, pikepdf.Array) or len(box) != 4:
        return None
    nums = [number(v) for v in box]
    if any(n is None for n in nums):
        return None
    x0, y0, x1, y1 = (float(n) for n in nums if n is not None)
    matrix = get(form, "/Matrix")
    m = IDENTITY
    if isinstance(matrix, pikepdf.Array) and len(matrix) == 6:
        vals = [number(v) for v in matrix]
        if all(v is not None for v in vals):
            v = [float(x) for x in vals if x is not None]
            m = (v[0], v[1], v[2], v[3], v[4], v[5])
    full = multiply(m, ctm)
    corners = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
    xs = [full[0] * x + full[2] * y + full[4] for x, y in corners]
    ys = [full[1] * x + full[3] * y + full[5] for x, y in corners]
    return (min(xs), min(ys), max(xs), max(ys))


def _xobjects(instructions: list[Any], resources: Any) -> list[tuple[str, Rect | None]]:
    """Images, forms and shadings the page draws, in default user space (the page's own
    content: a form's inside is not looked at)."""
    out: list[tuple[str, Rect | None]] = []
    ctm = IDENTITY
    stack: list[Matrix] = []
    for instr in instructions:
        if isinstance(instr, pikepdf.ContentStreamInlineImage):
            out.append(("image", _unit_box(ctm)))
            continue
        op = str(instr.operator)
        ops = list(instr.operands)
        if op == "q":
            stack.append(ctm)
        elif op == "Q":
            if stack:
                ctm = stack.pop()
        elif op == "cm" and len(ops) == 6:
            vals = [number(v) for v in ops]
            if all(v is not None for v in vals):
                v = [float(x) for x in vals if x is not None]
                ctm = multiply((v[0], v[1], v[2], v[3], v[4], v[5]), ctm)
        elif op == "sh":
            out.append(("shading", None))
        elif op == "Do" and len(ops) == 1 and isinstance(ops[0], pikepdf.Name):
            xobj = get(get(resources, "/XObject"), str(ops[0]))
            sub = get(xobj, "/Subtype")
            if sub == pikepdf.Name.Image:
                out.append(("image", _unit_box(ctm)))
            elif sub == pikepdf.Name.Form:
                out.append(("form", _form_box(xobj, ctm)))
    return out


def _drawings(boxes: list[Rect]) -> list[Rect]:
    """Join boxes that touch into drawings; each result is the box of one drawing. Past
    ``MAX_DRAWING_BOXES`` the page's boxes are one drawing."""
    if not boxes:
        return []
    if len(boxes) > MAX_DRAWING_BOXES:
        return [
            (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
        ]
    items = sorted(boxes)
    parent = list(range(len(items)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(items):
        for j in range(i + 1, len(items)):
            b = items[j]
            if b[0] > a[2] + DRAWING_REACH:
                break  # sorted by x0: no later box starts closer
            if b[1] <= a[3] + DRAWING_REACH and b[3] >= a[1] - DRAWING_REACH:
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
    groups: dict[int, Rect] = {}
    for i, b in enumerate(items):
        r = find(i)
        g = groups.get(r)
        groups[r] = (
            b if g is None else (min(g[0], b[0]), min(g[1], b[1]), max(g[2], b[2]), max(g[3], b[3]))
        )
    return [groups[k] for k in sorted(groups)]


def _page_chars(read: PageRead) -> PageChars:
    solid = [c for c in read.chars if not c.blank]
    solid.sort(key=lambda c: (c.x0 + c.x1) / 2)
    return PageChars(
        read.mediabox,
        read.rotate,
        [(c.x0 + c.x1) / 2 for c in solid],
        [((c.x0 + c.x1) / 2, (c.y0 + c.y1) / 2, True) for c in solid],
        [(c.x0, c.y0, c.x1, c.y1) for c in solid],
    )


def _plan_page(
    pdf: pikepdf.Pdf, plan: PagePlan, read: PageRead, memo: dict[tuple[int, int], Counts]
) -> None:
    page = pdf.pages[plan.index]
    plan.size = _page_size(read.mediabox, read.rotate)
    plan.has_text = read.form_text or any(not c.blank for c in read.chars)
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:
        plan.refused = "the page content could not be read"
        return
    if _names(instructions) != read.ops:
        plan.refused = "operators do not match"
        return
    for flag, why in (
        (read.form_text, "text inside a form XObject"),
        (read.invisible, "invisible text"),
        (read.rotated, "rotated text"),
        (read.vertical, "vertical text"),
    ):
        if flag:
            plan.refused = why
            return
    try:
        plan.blocks, plan.merges = build_blocks(read.chars)
    except TooManyBlocks:
        plan.refused = TOO_MUCH
        return
    resources = inherited(page.obj, "/Resources")
    try:
        scan = scan_page(instructions, resources, Budget(), memo)
    except ScanLimit:
        plan.refused = TOO_MUCH
        return
    except Exception:
        plan.refused = "the page content could not be read"
        return
    if scan.problem is not None:
        plan.refused = f"the page content cannot be trusted: {scan.problem}"
        return
    analysis = PageAnalysis(plan.index, scan, instructions, list(scan.thin), left=list(scan.left))
    if scan.boxes or _needs_text(pdf, analysis):
        note = _check_page(pdf, analysis, _page_chars(read))
        if note is not None:
            plan.refused = note.removeprefix("Page left alone: ").rstrip(".")
            return
    _drop_near_graphics(analysis)
    _drop_patterns(analysis)

    def moved(r: Rect) -> Rect:
        return to_layout_space(r, read.mediabox, read.rotate)

    plan.decorative = [moved(s.bbox) for s in analysis.decorative]
    plan.paths_left = len(analysis.left)
    plan.figures = [
        Figure(k, None if b is None else moved(b)) for k, b in _xobjects(instructions, resources)
    ]
    plan.figures.extend(Figure("drawing", moved(b)) for b in _drawings(analysis.left))


def _needs_text(pdf: pikepdf.Pdf, analysis: PageAnalysis) -> bool:
    return bool(_horizontal(pdf, analysis))


def plan_document(pdf: pikepdf.Pdf, ctx: Context) -> DocumentPlan:
    """What ``tag-basic`` would do to ``pdf``, which must be the file at ``ctx.source``."""
    doc = DocumentPlan()
    if struct_root(pdf) is not None:
        doc.already_tagged = True
        return doc
    lang = get(pdf.Root, "/Lang")
    doc.has_lang = isinstance(lang, pikepdf.String) and bool(str(lang).strip())
    bounds = bounds_of(pdf, ctx)
    doc.pages = [PagePlan(i) for i in range(len(pdf.pages))]
    wanted: dict[int, int] = {}
    for plan in doc.pages:
        obj = pdf.pages[plan.index].obj
        total = sum(decoded_size(s, MAX_PAGE_CONTENT_BYTES) for s in _page_streams(obj))
        if bounds.problem([plan.index]) is not None or total > MAX_PAGE_CONTENT_BYTES:
            plan.refused = TOO_MUCH
        else:
            wanted[plan.index] = obj.objgen[0]
    memo: dict[tuple[int, int], Counts] = {}
    seen: set[int] = set()
    for index, got in read_pages(ctx.source, wanted):
        seen.add(index)
        plan = doc.pages[index]
        if isinstance(got, str):
            plan.refused = got
        else:
            _plan_page(pdf, plan, got, memo)
    for index in wanted:
        if index not in seen:
            doc.pages[index].refused = "the page text could not be read"
    doc.has_text = any(p.has_text for p in doc.pages)
    doc.running = mark_running([(p.size[1], p.blocks) for p in doc.pages])
    for plan in doc.pages:
        if plan.refused is None:
            order = check_order([b for b in plan.blocks if not b.artifact])
            plan.columns = order.columns
            plan.refused = order.reason
            if order.reason is not None and "overlaps" not in order.reason:
                body = [b for b in plan.blocks if not b.artifact]
                inner = [b for b in body if not in_margin(b, plan.size[1])]
                if len(inner) < len(body) and check_order(inner).reason is None:
                    plan.refused = MARGIN_ORDER
    return doc
    lang = get(pdf.Root, "/Lang")
    doc.has_lang = isinstance(lang, pikepdf.String) and bool(str(lang).strip())
    bounds = bounds_of(pdf, ctx)
    doc.pages = [PagePlan(i) for i in range(len(pdf.pages))]
    wanted: dict[int, int] = {}
    for plan in doc.pages:
        obj = pdf.pages[plan.index].obj
        total = sum(decoded_size(s, MAX_PAGE_CONTENT_BYTES) for s in _page_streams(obj))
        if bounds.problem([plan.index]) is not None or total > MAX_PAGE_CONTENT_BYTES:
            plan.refused = TOO_MUCH
        else:
            wanted[plan.index] = obj.objgen[0]
    memo: dict[tuple[int, int], Counts] = {}
    seen: set[int] = set()
    for index, got in read_pages(ctx.source, wanted):
        seen.add(index)
        plan = doc.pages[index]
        if isinstance(got, str):
            plan.refused = got
        else:
            _plan_page(pdf, plan, got, memo)
    for index in wanted:
        if index not in seen:
            doc.pages[index].refused = "the page text could not be read"
    doc.has_text = any(p.has_text for p in doc.pages)
    doc.running = mark_running([(p.size[1], p.blocks) for p in doc.pages])
    for plan in doc.pages:
        if plan.refused is None:
            order = check_order([b for b in plan.blocks if not b.artifact])
            plan.columns = order.columns
            plan.refused = order.reason
            if order.reason is not None and "overlaps" not in order.reason:
                inner = [
                    b for b in plan.blocks if not b.artifact and not in_margin(b, plan.size[1])
                ]
                if len(inner) < len(plan.blocks) and check_order(inner).reason is None:
                    plan.refused = MARGIN_ORDER
    return doc


__all__ = ["DocumentPlan", "Figure", "PagePlan", "plan_document"]

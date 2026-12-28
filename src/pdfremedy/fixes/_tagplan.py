"""The plan ``tag-basic`` would follow for an untagged document. Read-only: nothing is written.

See docs/decisions/0007-basic-tagging.md. For each page the plan holds

- the text blocks in content-stream order (``_tagplan_blocks``), each with the instructions that
  draw it, so a later step can wrap them in marked content. Text drawn by a form XObject is one
  block per ``Do``;
- the figures: images, forms without text, shadings and drawings that are not artifacts;
- the artifact paths: the ones the ``artifacts-graphics`` rules call decorative (all text counts
  as tagged, since every text block will be) and the straight borders of a drawing that
  encloses text (``_tagplan_paths``);
- why the page is refused, if it is.

Every figure and artifact path carries its instruction index ranges. A document is tagged only
if every page is accepted and the document has text. Nothing here uses a clock: every limit is a
count.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes import _pages
from pdfremedy.fixes._artifact_chars import PageChars
from pdfremedy.fixes._artifact_scan import (
    IDENTITY,
    LINE_RATIO,
    MIN_LINE,
    Budget,
    Counts,
    Matrix,
    Span,
    multiply,
    scan_page,
)
from pdfremedy.fixes._bounds import (
    bounds_of,
    decoded_size,
    page_streams,  # pyright: ignore[reportPrivateUsage]
)
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._linktext import Rect, number, to_layout_space
from pdfremedy.fixes._tagplan_ask import OrderQuestion, ask_problem, question, shown
from pdfremedy.fixes._tagplan_blocks import (
    BLOCK_GAP,
    Block,
    LineData,
    ListPlan,
    Piece,
    TooManyBlocks,
    build_blocks,
)
from pdfremedy.fixes._tagplan_marks import MARK_OC, Existing, read_marks
from pdfremedy.fixes._tagplan_order import check_order
from pdfremedy.fixes._tagplan_paths import (
    MAX_STRIP,
    Member,
    box_of,
    group,
    join_pieces,
    join_splinters,
    resolve_lines,
    split,
)
from pdfremedy.fixes._tagplan_read import (
    MAX_CHARS_PER_DOCUMENT,
    OTHER_PAGE,
    TOO_MUCH,
    Ch,
    PageRead,
    read_pages,
)
from pdfremedy.fixes._tagplan_running import in_margin, mark_running, mid_in_margin
from pdfremedy.fixes._tagplan_struct import find_headings, find_lists
from pdfremedy.fixes._tagplan_units import attach_fragments, build_units, mark_candidates
from pdfremedy.fixes._util import get, inherited, is_dict, struct_root
from pdfremedy.fixes.artifacts_graphics import (
    PageAnalysis,
    _check_page,  # pyright: ignore[reportPrivateUsage]
    _drop_near_graphics,  # pyright: ignore[reportPrivateUsage]
    _drop_patterns,  # pyright: ignore[reportPrivateUsage]
    _horizontal,  # pyright: ignore[reportPrivateUsage]
)

MAX_PAGE_CONTENT_BYTES = 16 * 1024 * 1024
MAX_PLACED_CHARS = 120  # longest one-line margin text that may be ordered by its position
MAX_FORM_OPERATORS = 100_000  # read from one form when checking that it draws only text
MAX_FORM_DEPTH = 8
ROTATED_LINE_TOL = 0.5  # of the font size: how far apart the letters of one rotated line sit
MAX_ROTATED_CHARS = 120  # letters of the one rotated line that may sit in a side margin
_SHOWING = frozenset({"Tj", "TJ", "'", '"'})
_PAINT = frozenset({"f", "F", "f*", "B", "B*", "b", "b*", "S", "s", "sh"})

MARGIN_ORDER = "text in the top or bottom margin is drawn out of order"
FORM_SPLIT = "text of a form falls into more than one block"
FORM_MORE = "a form draws more than text"
MAX_FIGURES_PER_PAGE = 2_000
TOO_MANY_FIGURES = "too many figures on the page"
ART_TEXT = "an existing artifact holds text outside the top and bottom margins"
ART_CUTS_PATH = "an existing artifact holds only part of a drawing"
TINY_DRAWING = "pieces of a drawing too small to tell apart from a border"
FORM_ROLE = "a form is a running header or footer on some pages and content on others"


@dataclass(frozen=True)
class Mark:
    """A decorative path or a border: its box (page space) and the instruction ranges (first
    construction operator to painting operator, inclusive) that draw it."""

    bbox: Rect
    spans: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class Figure:
    kind: str
    """``image``, ``form``, ``shading`` or ``drawing``."""
    bbox: Rect | None
    """In pdfminer's page space; None for a shading, whose area is not tracked."""
    spans: tuple[tuple[int, int], ...] = ()
    """Instruction ranges that draw it (one index for an image, a form or a shading)."""


@dataclass
class PagePlan:
    index: int
    size: tuple[float, float] = (0.0, 0.0)
    """Width and height as the reader sees the page."""
    blocks: list[Block] = field(default_factory=lambda: [])
    figures: list[Figure] = field(default_factory=lambda: [])
    decorative: list[Mark] = field(default_factory=lambda: [])
    """Artifact paths: decorative ones and the straight borders of drawings with text in them."""
    form_objs: dict[int, tuple[int, int]] = field(default_factory=lambda: {})
    """Object number and generation of the form that each text-drawing ``Do`` draws."""
    merges: int = 0
    columns: int = 1
    paths_left: int = 0
    """Painted paths that are neither decorative nor text."""
    placed: int = 0
    """Margin lines ordered by their position instead of content order."""
    fragments: int = 0
    """Short fragments attached to a line of another block."""
    rotated_lines: int = 0
    """Rotated lines in a side margin, placed at the end of the order."""
    op_text: dict[int, int] = field(default_factory=lambda: {})
    """Text object (BT to ET) of each operator that draws text."""
    solid_ops: list[int] = field(default_factory=lambda: [])
    """Operators that draw at least one visible character, in order."""
    op_count: int = 0
    """Instructions of the page's content, checked against the ones pdfminer ran."""
    has_text: bool = False
    """The page draws text, even if the page was refused before its blocks were built."""
    lists: list[ListPlan] = field(default_factory=lambda: [])
    """The lists of the page, set once the page is accepted."""
    existing: Existing = field(default_factory=Existing)
    """The marked content the page had before tagging."""
    refused: str | None = None
    view: Rect = (0.0, 0.0, 0.0, 0.0)
    """The visible part of the page (/CropBox) in the space of the blocks."""
    order_doubt: bool = False
    """Refused only because the order of its blocks cannot be shown to be right."""
    unaskable: str | None = None
    """Why a person cannot settle that order either."""
    order: list[Block] | None = None
    """The blocks in the reading order a person confirmed."""


@dataclass
class DocumentPlan:
    pages: list[PagePlan] = field(default_factory=lambda: [])
    already_tagged: bool = False
    has_text: bool = False
    has_lang: bool = False
    running: int = 0
    """Blocks taken as running headers, footers or page numbers."""
    clamps: int = 0
    """Headings given a lower level than their size says, so that no level is skipped."""
    questions: list[OrderQuestion] = field(default_factory=lambda: [])
    """The pages whose reading order a person can settle."""
    stale_orders: list[int] = field(default_factory=lambda: [])
    """Pages (1-based) with an answered order that does not match the page."""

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


@dataclass(frozen=True)
class _Drawn:
    index: int
    kind: str
    bbox: Rect | None
    obj: Any = None


def _xobjects(instructions: list[Any], resources: Any) -> list[_Drawn]:
    """Images, forms and shadings the page draws, in default user space (the page's own
    content: a form's inside is not looked at)."""
    out: list[_Drawn] = []
    ctm = IDENTITY
    stack: list[Matrix] = []
    for index, instr in enumerate(instructions):
        if isinstance(instr, pikepdf.ContentStreamInlineImage):
            out.append(_Drawn(index, "image", _unit_box(ctm)))
            continue
        op = str(instr.operator)
        # reading the operands is slow, and most instructions are of no interest here
        ops = list(instr.operands) if op in ("cm", "Do") else []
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
            out.append(_Drawn(index, "shading", None))
        elif op == "Do" and len(ops) == 1 and isinstance(ops[0], pikepdf.Name):
            xobj = get(get(resources, "/XObject"), str(ops[0]))
            sub = get(xobj, "/Subtype")
            if sub == pikepdf.Name.Image:
                out.append(_Drawn(index, "image", _unit_box(ctm)))
            elif sub == pikepdf.Name.Form and isinstance(xobj, pikepdf.Stream):
                out.append(_Drawn(index, "form", _form_box(xobj, ctm), xobj))
    return out


def _draws_only_text(
    form: pikepdf.Stream,
    resources: Any,
    memo: dict[tuple[int, int], bool],
    depth: int = 0,
) -> bool:
    """True if the form (and the forms it draws) paint nothing but text."""
    og = form.objgen
    if og != (0, 0) and og in memo:
        return memo[og]
    inner = get(form, "/Resources")
    res = inner if is_dict(inner) else resources
    ok = True
    try:
        for n, instr in enumerate(pikepdf.parse_content_stream(form)):
            if n >= MAX_FORM_OPERATORS or isinstance(instr, pikepdf.ContentStreamInlineImage):
                ok = False
                break
            op = str(instr.operator)
            if op in _PAINT:
                ok = False
                break
            if op == "Do":
                ops = list(instr.operands)
                xobj = get(get(res, "/XObject"), str(ops[0])) if ops else None
                if isinstance(xobj, pikepdf.Stream) and get(xobj, "/Subtype") == pikepdf.Name.Form:
                    if depth >= MAX_FORM_DEPTH or not _draws_only_text(xobj, res, memo, depth + 1):
                        ok = False
                        break
                else:
                    ok = False  # an image, or something that cannot be looked at
                    break
    except Exception:
        ok = False
    if og != (0, 0):
        memo[og] = ok
    return ok


def _text_objects(plan: PagePlan, instructions: list[Any]) -> None:
    wanted = set(plan.solid_ops)
    tid = 0
    inside = False
    for index, instr in enumerate(instructions):
        if isinstance(instr, pikepdf.ContentStreamInlineImage):
            continue
        op = str(instr.operator)
        if op == "BT":
            tid += 1
            inside = True
        elif op == "ET":
            inside = False
        if index in wanted and inside:
            plan.op_text[index] = tid


def _rotated_block(plan: PagePlan, turned: list[Ch]) -> str | None:
    """Add the one rotated line that sits in a side margin; refuse anything else."""
    flat_ops = {op for b in plan.blocks for op in b.ops}
    if flat_ops & {c.op for c in turned}:
        return "rotated text shares an operator with horizontal text"
    if len(turned) > MAX_ROTATED_CHARS or not plan.blocks:
        return "rotated text"
    x0, y0 = min(c.x0 for c in turned), min(c.y0 for c in turned)
    x1, y1 = max(c.x1 for c in turned), max(c.y1 for c in turned)
    size = max(c.size for c in turned)
    along_y = (y1 - y0) >= (x1 - x0)
    mid = [((c.x0 + c.x1) if along_y else (c.y0 + c.y1)) / 2 for c in turned]
    if max(mid) - min(mid) > ROTATED_LINE_TOL * size:
        return "rotated text"  # more than one line
    left = min(b.bbox[0] for b in plan.blocks)
    right = max(b.bbox[2] for b in plan.blocks)
    if not (x1 < left or x0 > right):
        return "rotated text"
    ops = sorted({c.op for c in turned})
    pieces = tuple(
        Piece(
            op,
            (
                min(c.x0 for c in turned if c.op == op),
                min(c.y0 for c in turned if c.op == op),
                max(c.x1 for c in turned if c.op == op),
                max(c.y1 for c in turned if c.op == op),
            ),
        )
        for op in ops
    )
    text = "".join(c.text for c in turned).strip()
    plan.blocks.append(
        Block(
            len(plan.blocks),
            (x0, y0, x1, y1),
            text,
            size,
            1,
            tuple(ops),
            placed=True,
            rotated=True,
            line_data=(LineData((x0, y0, x1, y1), pieces),),
        )
    )
    plan.rotated_lines = 1
    return None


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


def _box_label(b: Rect) -> str:
    """A filled rectangle with no text in it: a strip (long and thin, a border or a separator)
    or a bar."""
    w, h = b[2] - b[0], b[3] - b[1]
    short, long = min(w, h), max(w, h)
    if short <= MAX_STRIP and long >= LINE_RATIO * short and long >= MIN_LINE:
        return "strip"
    return "bar"


def _members(scan_thin: list[Span], scan: Any, dec: list[set[Span]]) -> list[Member]:
    """The paths nobody marked, with why. ``dec`` holds the decorative spans after each step:
    after the text check, after the neighbourhood rule and after the pattern rule."""
    after_text, after_near, after_patterns = dec
    out = [Member(span, label) for span, label in scan.left_spans]
    out += [Member(s, "strike") for s in scan_thin if s not in after_text]
    for s in scan.boxes:
        if s not in after_text:
            out.append(Member(s, _box_label(s.bbox)))
    out += [Member(s, "line") for s in after_text - after_near]
    out += [Member(s, "pattern") for s in after_near - after_patterns]
    return out


def _view(page: pikepdf.Page, read: PageRead) -> Rect:
    """What a viewer shows: the part of /CropBox that lies on the page (/MediaBox)."""
    media = read.mediabox
    nums = [number(v) for v in page.cropbox]
    values = [float(n) for n in nums if n is not None]
    shown = media
    if len(values) == 4:
        x0, y0, x1, y1 = values
        crop = (
            max(min(x0, x1), min(media[0], media[2])),
            max(min(y0, y1), min(media[1], media[3])),
            min(max(x0, x1), max(media[0], media[2])),
            min(max(y0, y1), max(media[1], media[3])),
        )
        if crop[0] < crop[2] and crop[1] < crop[3]:
            shown = crop
    return to_layout_space(shown, media, read.rotate)


def _plan_page(
    pdf: pikepdf.Pdf,
    plan: PagePlan,
    read: PageRead,
    memo: dict[tuple[int, int], Counts],
    forms_memo: dict[tuple[int, int], bool],
) -> None:
    page = pdf.pages[plan.index]
    plan.size = _page_size(read.mediabox, read.rotate)
    plan.view = _view(page, read)
    plan.has_text = any(not c.blank for c in read.chars)
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:
        plan.refused = "the page content could not be read"
        return
    if _names(instructions) != read.ops:
        plan.refused = "operators do not match"
        return
    plan.op_count = len(instructions)
    resources = inherited(page.obj, "/Resources")
    existing = read_marks(instructions, resources)
    if isinstance(existing, str):
        plan.refused = existing
        return
    plan.existing = existing
    mine = [c for c in read.chars if c.op not in existing.inside_art]
    plan.has_text = any(not c.blank for c in mine)
    # text the producer left out of the reading is trusted only where headers and footers go
    if any(
        not c.blank and c.op in existing.inside_art and not mid_in_margin(c.y0, c.y1, plan.size[1])
        for c in read.chars
    ):
        plan.refused = ART_TEXT
        return
    for flag, why in (
        (read.invisible, "invisible text"),
        (read.vertical, "vertical text"),
    ):
        if flag:
            plan.refused = why
            return
    flat = [c for c in mine if not c.rotated]
    try:
        plan.blocks, plan.merges, split_forms = build_blocks(flat)
    except TooManyBlocks:
        plan.refused = TOO_MUCH
        return
    turned = [c for c in mine if c.rotated]
    if turned:
        why = _rotated_block(plan, turned)
        if why is not None:
            plan.refused = why
            return
    mark_candidates(plan.blocks, flat)
    plan.solid_ops = sorted({c.op for c in mine if not c.blank})
    _text_objects(plan, instructions)
    if split_forms:
        plan.refused = FORM_SPLIT
        return
    drawn = [d for d in _xobjects(instructions, resources) if d.index not in existing.inside_art]
    if any(d.obj is not None and get(d.obj, "/OC") is not None for d in drawn):
        plan.refused = MARK_OC
        return
    text_forms = {op for b in plan.blocks for op in b.forms}
    by_index = {d.index: d for d in drawn}
    for op in sorted(text_forms):
        d = by_index.get(op)
        if d is None or d.obj is None:
            plan.refused = "text drawn by something that is not a plain form"
            return
        if not _draws_only_text(d.obj, resources, forms_memo):
            plan.refused = FORM_MORE
            return
        plan.form_objs[op] = d.obj.objgen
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
    chars = _page_chars(read)
    analysis = PageAnalysis(plan.index, scan, list(scan.thin), left=list(scan.left))
    if scan.boxes or bool(_horizontal(pdf, analysis)):
        note = _check_page(pdf, analysis, chars)
        if note is not None:
            plan.refused = note.removeprefix("Page left alone: ").rstrip(".")
            return
    after_text = set(analysis.decorative)
    _drop_near_graphics(analysis)
    after_near = set(analysis.decorative)
    _drop_patterns(analysis)
    after_patterns = set(analysis.decorative)

    def moved(r: Rect) -> Rect:
        return to_layout_space(r, read.mediabox, read.rotate)

    members = _members(scan.thin, scan, [after_text, after_near, after_patterns])
    spans = [s for s in analysis.decorative] + [m.span for m in members]
    if any((s.start in existing.inside_art) != (s.end in existing.inside_art) for s in spans):
        plan.refused = ART_CUTS_PATH
        return
    decorative = [s for s in analysis.decorative if s.start not in existing.inside_art]
    marks = [Mark(moved(s.bbox), ((s.start, s.end),)) for s in decorative]
    members = [m for m in members if m.span.start not in existing.inside_art]
    plan.paths_left = len(members)
    artifact_groups, figure_groups = join_splinters(
        *join_pieces(*resolve_lines(*split(group(members), chars))),
        [s.bbox for s in decorative],
        {i for i, name in enumerate(read.ops) if name in ("f", "F", "f*")},
    )
    for g in artifact_groups:
        marks.append(Mark(moved(box_of(g)), tuple((m.span.start, m.span.end) for m in g)))
    if (
        len(figure_groups) + sum(1 for d in drawn if d.index not in text_forms)
        > MAX_FIGURES_PER_PAGE
    ):
        plan.refused = TOO_MANY_FIGURES
        return
    for g in figure_groups:
        if len(g) == 1:
            x0, y0, x1, y1 = box_of(g)
            if x1 - x0 < MIN_LINE and y1 - y0 < MIN_LINE:
                plan.refused = TINY_DRAWING
                return
    plan.decorative = sorted(marks, key=lambda m: m.spans[0])
    figures = [
        Figure(d.kind, None if d.bbox is None else moved(d.bbox), ((d.index, d.index),))
        for d in drawn
        if d.index not in text_forms
    ]
    figures += [
        Figure("drawing", moved(box_of(g)), tuple((m.span.start, m.span.end) for m in g))
        for g in figure_groups
    ]
    plan.figures = sorted(figures, key=lambda f: f.spans[0])


def _gate(plan: PagePlan) -> None:
    """The reading-order gate, with the one exception: a one-line text in the top or bottom
    margin is ordered by its position when content order is what breaks the page."""
    pre = check_order(
        [b for b in plan.blocks if not b.candidate and not b.artifact and not b.rotated]
    )
    fragments = attach_fragments(plan.blocks, pre.ranges if pre.reason is None else [])
    why = build_units(plan.blocks, fragments, plan.op_text, plan.solid_ops)
    if why is not None:
        plan.refused = why
        return
    plan.fragments = sum(1 for b in plan.blocks if b.attached_to is not None)
    body = [b for b in plan.blocks if not b.artifact and b.attached_to is None and not b.rotated]
    order = check_order(body)
    plan.columns = order.columns
    plan.refused = order.reason
    if order.reason is None or "overlaps" in order.reason:
        return
    height = plan.size[1]
    movable = [
        b for b in body if b.lines == 1 and len(b.text) <= MAX_PLACED_CHARS and in_margin(b, height)
    ]
    ids = {id(b) for b in movable}
    rest = check_order([b for b in body if id(b) not in ids])
    if movable and rest.reason is None and rest.columns == 1 and _apart(movable, body, ids):
        for b in movable:
            b.placed = True
        plan.placed = len(movable)
        plan.columns = rest.columns
        plan.refused = None
        return
    inner = [b for b in body if not in_margin(b, height)]
    if len(inner) < len(body) and check_order(inner).reason is None:
        plan.refused = MARGIN_ORDER
    # no bands means the gate stopped at text on top of text, before it looked at the order
    plan.order_doubt = bool(order.bands)


def _settle_orders(doc: DocumentPlan, pdf: pikepdf.Pdf, ctx: Context) -> None:
    """Make the question of each page a person can settle, and apply the answers that match."""
    given = ctx.options.answers.orders if ctx.options.answers is not None else ()
    answers = {a.page: a for a in given}
    for plan in doc.pages:
        if not plan.order_doubt:
            continue
        plan.unaskable = ask_problem(plan)
        if plan.unaskable is not None:
            continue
        asked = question(pdf, plan)
        doc.questions.append(asked)
        answer = answers.get(asked.page)
        if answer is None or answer.id != asked.id:
            continue
        blocks = shown(plan)
        if sorted(answer.order) != list(range(1, len(blocks) + 1)):
            continue
        del answers[asked.page]
        plan.order = [blocks[n - 1] for n in answer.order]
        plan.refused = None
    doc.stale_orders = sorted(answers)


def _apart(movable: list[Block], body: list[Block], ids: set[int]) -> bool:
    """Every line to be placed is a block gap away from the nearest body block."""
    rest = [b for b in body if id(b) not in ids]
    for b in movable:
        for o in rest:
            gap = max(0.0, o.bbox[1] - b.bbox[3], b.bbox[1] - o.bbox[3])
            if gap < BLOCK_GAP * b.size:
                return False
    return True


def _check_form_roles(doc: DocumentPlan) -> None:
    """A form drawn as a running artifact on some pages and as content on others: refuse the
    pages that draw it."""
    roles: dict[tuple[int, int], set[bool]] = {}
    pages: dict[tuple[int, int], set[int]] = {}
    for plan in doc.pages:
        for b in plan.blocks:
            for op in b.forms:
                og = plan.form_objs.get(op)
                if og is None:
                    continue  # the page was refused before its forms were looked at
                roles.setdefault(og, set()).add(b.artifact)
                pages.setdefault(og, set()).add(plan.index)
    for og, kinds in roles.items():
        if len(kinds) > 1:
            for index in pages[og]:
                if doc.pages[index].refused is None:
                    doc.pages[index].refused = FORM_ROLE


def _plan_run(source: Path, wanted: dict[int, int]) -> Iterator[tuple[int, tuple[int, PagePlan]]]:
    """The plan of each page, and how many characters it has."""
    memo: dict[tuple[int, int], Counts] = {}
    forms_memo: dict[tuple[int, int], bool] = {}
    with _pages.opened(source) as pdf:
        for index, got in read_pages(source, wanted):
            plan = PagePlan(index)
            if isinstance(got, str):
                plan.refused = got
                yield index, (0, plan)
            else:
                _plan_page(pdf, plan, got, memo, forms_memo)
                yield index, (len(got.chars), plan)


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
        total = sum(decoded_size(s, MAX_PAGE_CONTENT_BYTES) for s in page_streams(obj))
        if bounds.problem([plan.index]) is not None or total > MAX_PAGE_CONTENT_BYTES:
            plan.refused = TOO_MUCH
        else:
            wanted[plan.index] = obj.objgen[0]
    memo: dict[tuple[int, int], Counts] = {}
    forms_memo: dict[tuple[int, int], bool] = {}
    seen: set[int] = set()
    if _pages.in_parallel(len(wanted)):
        spent = 0
        for index, (chars, plan) in _pages.read(_plan_run, ctx.source, wanted):
            seen.add(index)
            if spent >= MAX_CHARS_PER_DOCUMENT:
                doc.pages[index].refused = plan.refused if plan.refused == OTHER_PAGE else TOO_MUCH
                continue
            spent += chars
            doc.pages[index] = plan
    else:
        for index, got in read_pages(ctx.source, wanted):
            seen.add(index)
            plan = doc.pages[index]
            if isinstance(got, str):
                plan.refused = got
            else:
                _plan_page(pdf, plan, got, memo, forms_memo)
    for index in wanted:
        if index not in seen:
            doc.pages[index].refused = "the page text could not be read"
    doc.has_text = any(p.has_text for p in doc.pages)
    doc.running = mark_running([(p.size[1], p.blocks) for p in doc.pages])
    _check_form_roles(doc)
    for plan in doc.pages:
        if plan.refused is None:
            _gate(plan)
    _settle_orders(doc, pdf, ctx)
    for plan in doc.pages:
        if plan.refused is None:
            find_lists(plan)
    doc.clamps = find_headings(doc.pages)
    return doc


__all__ = ["DocumentPlan", "Figure", "Mark", "PagePlan", "plan_document"]

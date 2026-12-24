"""A small content-stream interpreter that finds painted paths outside marked content.

It tracks only what the ``artifacts-graphics`` pass needs: the transformation matrix (``q``,
``Q``, ``cm``), the marked-content stack, text objects and the path being built. It never
runs anything from the file; the operands are only read as numbers.

Positions are in default user space: every point goes through the current matrix.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.fixes._content import MAX_FORM_DEPTH, ScanLimit
from pdfremedy.fixes._linktext import number
from pdfremedy.fixes._util import get, is_dict

THIN = 2.0  # points
MIN_LINE = 6.0  # points: a shorter mark is a dot or a speck, not a rule
LINE_RATIO = 5.0  # a rule is at least this many times longer than it is thick


MAX_OPERATORS = 1_000_000  # per page; parsing and interpreting cost about 5 us an operator
MAX_DOCUMENT_OPERATORS = 60_000_000  # per document, about 5 min, so a hostile file stays bounded


@dataclass
class Budget:
    left: int = MAX_OPERATORS  # operators this page may still have read


_EPS = 1e-3
Matrix = tuple[float, float, float, float, float, float]
Rect = tuple[float, float, float, float]
IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_FILL = frozenset({"f", "F", "f*"})
_FILL_STROKE = frozenset({"B", "B*", "b", "b*"})
_STROKE = frozenset({"S", "s"})
_PAINT = _FILL | _FILL_STROKE | _STROKE
_BUILD = frozenset({"m", "l", "c", "v", "y", "h", "re"})
_SHOW = frozenset({"Tj", "TJ", "'", '"'})
_FILL_COLOUR = frozenset({"g", "rg", "k"})
_NEEDS_OPERANDS = _BUILD | _FILL_COLOUR | {"cs", "sc", "scn", "w", "gs", "cm", "Do"}
_NO_OPERANDS: list[Any] = []


# what decides how a fill looks: colour space, colour, and the names of the ExtGStates set so
# far (transparency), each at its last use
Fill = tuple[str, str, tuple[str, ...]]


def _words(ops: Sequence[Any]) -> str:
    return " ".join(str(x) for x in ops)


def is_name(obj: Any) -> bool:
    return isinstance(obj, pikepdf.Name)


def multiply(m: Matrix, n: Matrix) -> Matrix:
    """``m`` then ``n`` (PDF row-vector convention: the new CTM of ``m cm`` is ``m x CTM``)."""
    return (
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    )


def _apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _numbers(operands: Sequence[Any], count: int) -> list[float] | None:
    if len(operands) != count:
        return None
    out: list[float] = []
    for o in operands:
        n = number(o)
        if n is None:
            return None
        out.append(n)
    return out


@dataclass
class Counts:
    """What stays outside marked content and was not (or could not be) marked."""

    curves: int = 0
    other_paths: int = 0
    images: int = 0
    shadings: int = 0
    untagged_text: int = 0
    in_forms: int = 0

    def add(self, other: Counts) -> None:
        self.curves += other.curves
        self.other_paths += other.other_paths
        self.images += other.images
        self.shadings += other.shadings
        self.untagged_text += other.untagged_text
        self.in_forms += other.in_forms

    @property
    def total(self) -> int:
        return (
            self.curves
            + self.other_paths
            + self.images
            + self.shadings
            + self.untagged_text
            + self.in_forms
        )


@dataclass(frozen=True)
class Span:
    """A painted path: instruction indexes ``start`` (first construction operator) to ``end``
    (painting operator), and its bounding box in default user space."""

    start: int
    end: int
    bbox: Rect


@dataclass
class PageScan:
    thin: list[Span] = field(default_factory=lambda: [])
    """Decorative without looking at text (rules 1 and 2)."""
    boxes: list[Span] = field(default_factory=lambda: [])
    """Filled rectangles thicker than 2 pt: decorative if only tagged text is in them."""
    fills: dict[int, Fill] = field(default_factory=lambda: {})
    """For each of ``boxes`` that is only filled, with no outline, by its ``start``: how."""
    counts: Counts = field(default_factory=Counts)
    left: list[Rect] = field(default_factory=lambda: [])
    """Boxes of the paths counted in ``counts`` (curves, other paths); for the review tool."""
    left_spans: list[tuple[Span, str]] = field(default_factory=lambda: [])
    """The same paths as ``left`` with their instruction range and why they were left:
    ``curve``, ``other`` (several subpaths, clips, slanted shapes), ``short`` (a thin straight
    line that is only too short), ``sliver`` (a thin dot or square) or ``frame`` (a stroked
    rectangle). For ``tag-basic``."""
    rejected_rects: int = 0
    """Thin rectangles that are not line-like (too short or too square): rule 2."""
    rejected_lines: int = 0
    """Straight lines that are too wide once the line width counts, or too short: rule 1."""
    problem: str | None = None


@dataclass
class _Path:
    start: int
    in_text: bool
    subs: int = 0
    pts: list[tuple[float, float]] = field(default_factory=lambda: [])
    is_re: bool = False
    after_re: bool = False
    closed: bool = False
    curve: bool = False
    clip: bool = False
    broken: bool = False
    box: Rect | None = None  # hull of every point, control points included

    def _grow(self, x: float, y: float) -> None:
        b = self.box
        self.box = (
            (x, y, x, y) if b is None else (min(b[0], x), min(b[1], y), max(b[2], x), max(b[3], y))
        )

    def build(self, op: str, ops: Sequence[Any], ctm: Matrix) -> None:
        count = {"m": 2, "l": 2, "c": 6, "v": 4, "y": 4}.get(op)
        if count is not None:
            nums = _numbers(ops, count) or []
            for i in range(0, len(nums), 2):
                self._grow(*_apply(ctm, nums[i], nums[i + 1]))
        elif op == "re":
            nums = _numbers(ops, 4)
            if nums is not None:
                x, y, w, h = nums
                for cx, cy in ((x, y), (x + w, y), (x + w, y + h), (x, y + h)):
                    self._grow(*_apply(ctm, cx, cy))
        self._build(op, ops, ctm)

    def _build(self, op: str, ops: Sequence[Any], ctm: Matrix) -> None:
        if op == "m":
            v = _numbers(ops, 2)
            if v is None:
                self.broken = True
                return
            self.subs += 1
            self.after_re = False
            if self.subs == 1:
                self.pts = [_apply(ctm, v[0], v[1])]
        elif op == "re":
            v = _numbers(ops, 4)
            if v is None:
                self.broken = True
                return
            self.subs += 1
            if self.subs == 1:
                x, y, w, h = v
                self.is_re = True
                self.after_re = True
                self.closed = True
                self.pts = [
                    _apply(ctm, x, y),
                    _apply(ctm, x + w, y),
                    _apply(ctm, x + w, y + h),
                    _apply(ctm, x, y + h),
                ]
        elif op == "h":
            if self.subs == 0:
                self.broken = True
            elif self.subs == 1:
                self.closed = True
        else:  # l c v y
            if self.subs == 0 or (self.subs == 1 and self.after_re):
                self.broken = True
                return
            if op != "l":
                self.curve = True
                return
            if self.subs == 1:
                v = _numbers(ops, 2)
                if v is None:
                    self.broken = True
                    return
                if len(self.pts) < 8:
                    self.pts.append(_apply(ctm, v[0], v[1]))
                else:
                    self.broken = True


def _bbox(pts: Sequence[tuple[float, float]]) -> Rect:
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _is_rectangle(pts: Sequence[tuple[float, float]]) -> bool:
    """Four corners (a fifth point may repeat the first) that walk the edges of a box with
    sides parallel to the axes."""
    if len(pts) == 5 and abs(pts[4][0] - pts[0][0]) < _EPS and abs(pts[4][1] - pts[0][1]) < _EPS:
        pts = pts[:4]
    if len(pts) != 4:
        return False
    x0, y0, x1, y1 = _bbox(pts)
    for i, (x, y) in enumerate(pts):
        if not (abs(x - x0) < _EPS or abs(x - x1) < _EPS):
            return False
        if not (abs(y - y0) < _EPS or abs(y - y1) < _EPS):
            return False
        nx, ny = pts[(i + 1) % 4]
        if abs(nx - x) >= _EPS and abs(ny - y) >= _EPS:
            return False  # a diagonal edge
    return True


def line_scale(ctm: Matrix) -> float:
    """A conservative factor for how much the matrix magnifies a length: the larger of the
    area scale and the scale along each axis."""
    a, b, c, d = ctm[:4]
    return max(math.sqrt(abs(a * d - b * c)), math.hypot(a, b), math.hypot(c, d))


def _classify(
    path: _Path,
    op: str,
    index: int,
    scan: PageScan,
    ctm: Matrix,
    width: float,
    fill: Fill,
) -> None:
    """Decide what a painted path outside marked content is, and record it."""
    if path.subs == 0:
        return

    def leave(kind: str, label: str = "other") -> None:
        setattr(scan.counts, kind, getattr(scan.counts, kind) + 1)
        if path.box is not None:
            scan.left.append(path.box)
            scan.left_spans.append((Span(path.start, index, path.box), label))

    if path.broken or path.clip or path.subs != 1:
        leave("other_paths")
        return
    if path.curve:
        leave("curves", "curve")
        return
    pts = path.pts
    # Rule 1: a single straight segment, stroked.
    if not path.is_re and len(pts) == 2 and op in _STROKE:
        box = _bbox(pts)
        short = min(box[2] - box[0], box[3] - box[1])
        if short > THIN + _EPS:
            leave("other_paths")
            return
        length = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
        if max(short, abs(width) * line_scale(ctm)) > THIN + _EPS or length < MIN_LINE - _EPS:
            scan.rejected_lines += 1
            thin = max(short, abs(width) * line_scale(ctm)) <= THIN + _EPS
            leave("other_paths", "short" if thin else "other")
            return
        scan.thin.append(Span(path.start, index, box))
        return
    fill_ok = op in _FILL | _FILL_STROKE if path.is_re else op in _FILL
    if fill_ok and (path.is_re or _is_rectangle(pts)):
        box = _bbox(pts)
        span = Span(path.start, index, box)
        short = min(box[2] - box[0], box[3] - box[1])
        long = max(box[2] - box[0], box[3] - box[1])
        if short <= THIN + _EPS:
            if long >= LINE_RATIO * short - _EPS and long >= MIN_LINE - _EPS:
                scan.thin.append(span)  # rule 2: line-like, whatever its direction
            else:
                scan.rejected_rects += 1  # a dot or a square, maybe part of a code
                leave("other_paths", "short" if long >= LINE_RATIO * short - _EPS else "sliver")
        elif _is_rectangle(pts):
            scan.boxes.append(span)  # rule 3 needs the text on the page
            if op in _FILL:
                scan.fills[span.start] = fill
        else:
            leave("other_paths")  # a re under a rotation or shear
        return
    leave("other_paths", "frame" if path.is_re and op in _STROKE else "other")


def _count_form(
    form: Any,
    resources: Any,
    active: frozenset[tuple[int, int]],
    depth: int,
    budget: Budget,
    memo: dict[tuple[int, int], Counts],
) -> Counts:
    """Items a form draws outside marked content. Marked content inside the form counts as
    covered, like :mod:`_content` does."""
    og = form.objgen
    if og != (0, 0) and og in memo:
        return memo[og]
    out = Counts()
    mc = 0
    for instr in pikepdf.parse_content_stream(form):
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            if mc == 0:
                out.images += 1
            continue
        budget.left -= 1
        if budget.left < 0:
            raise ScanLimit("too many operators")
        op = str(instr.operator)
        if op in ("BMC", "BDC"):
            mc += 1
        elif op == "EMC":
            mc = max(0, mc - 1)
        elif mc:
            continue
        elif op in _PAINT:
            out.other_paths += 1
        elif op in _SHOW:
            out.untagged_text += 1
        elif op == "sh":
            out.shadings += 1
        elif (
            op == "Do" and len(instr.operands) == 1 and isinstance(instr.operands[0], pikepdf.Name)
        ):
            xobj = get(get(resources, "/XObject"), str(instr.operands[0]))
            sub = get(xobj, "/Subtype")
            if sub == pikepdf.Name.Image:
                out.images += 1
            elif sub == pikepdf.Name.Form and isinstance(xobj, pikepdf.Stream):
                sog = xobj.objgen
                if (sog != (0, 0) and sog in active) or depth >= MAX_FORM_DEPTH:
                    if depth >= MAX_FORM_DEPTH:
                        raise ScanLimit("forms nested too deeply")
                    continue
                inner = get(xobj, "/Resources")
                inner = inner if is_dict(inner) else resources
                out.add(_count_form(xobj, inner, active | {sog}, depth + 1, budget, memo))
    if og != (0, 0):
        memo[og] = out
    return out


def _ext_line_width(resources: Any, ops: Sequence[Any]) -> float | None:
    """The /LW of the named ExtGState, if it has one."""
    if len(ops) != 1 or not isinstance(ops[0], pikepdf.Name):
        return None
    state = get(get(resources, "/ExtGState"), str(ops[0]))
    return number(get(state, "/LW")) if is_dict(state) else None


def scan_page(
    instructions: Sequence[Any],
    resources: Any,
    budget: Budget,
    form_memo: dict[tuple[int, int], Counts],
) -> PageScan:
    """Find the painted paths of one page that are outside marked content. ``problem`` is set
    when the content cannot be trusted (unbalanced marked content, unreadable operands)."""
    scan = PageScan()
    ctm = IDENTITY
    stack: list[tuple[Matrix, float, Fill]] = []
    width = 1.0  # line width, in the units of the matrix at the time of painting
    fill: Fill = ("", "", ())
    mc = 0
    in_text = False
    path: _Path | None = None
    for index, instr in enumerate(instructions):
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            if path is not None:
                path.broken = True
            if mc == 0:
                scan.counts.images += 1
            continue
        budget.left -= 1
        if budget.left < 0:
            raise ScanLimit("too many operators")
        op = str(instr.operator)
        # building the operand list is the slowest step, so only for operators that read it
        ops: list[Any] = list(instr.operands) if op in _NEEDS_OPERANDS else _NO_OPERANDS
        if op in _BUILD:
            if path is None:
                path = _Path(index, in_text)
                if mc:
                    path.broken = True  # not ours; kept only to find its painting operator
            path.build(op, ops, ctm)
            continue
        if op in ("W", "W*"):
            if path is not None:
                path.clip = True
            continue
        if path is not None:
            if op in _PAINT or op == "n":
                finished, path = path, None
                if op == "n" or mc or finished.in_text or in_text:
                    continue
                _classify(finished, op, index, scan, ctm, width, fill)
                continue
            path.broken = True  # something other than path building inside a path
        if op == "q":
            stack.append((ctm, width, fill))
        elif op == "Q":
            if stack:
                ctm, width, fill = stack.pop()
        elif op == "w":
            v = _numbers(ops, 1)
            if v is not None:
                width = v[0]
        elif op in _FILL_COLOUR:
            fill = ("", f"{op} {_words(ops)}", fill[2])
        elif op == "cs":
            fill = (_words(ops), "", fill[2])
        elif op in ("sc", "scn"):
            fill = (fill[0], _words(ops), fill[2])
        elif op == "gs":
            name = _words(ops)
            fill = (fill[0], fill[1], (*(x for x in fill[2] if x != name), name))
            lw = _ext_line_width(resources, ops)
            if lw is not None:
                width = lw
        elif op == "cm":
            v = _numbers(ops, 6)
            if v is None:
                scan.problem = "unreadable matrix"
                return scan
            ctm = multiply((v[0], v[1], v[2], v[3], v[4], v[5]), ctm)
        elif op in ("BMC", "BDC"):
            mc += 1
        elif op == "EMC":
            if mc == 0:
                scan.problem = "unbalanced marked content"
                return scan
            mc -= 1
        elif op == "BT":
            in_text = True
        elif op == "ET":
            in_text = False
        elif mc:
            continue
        elif op in _SHOW:
            scan.counts.untagged_text += 1
        elif op == "sh":
            scan.counts.shadings += 1
        elif op == "Do" and len(ops) == 1 and isinstance(ops[0], pikepdf.Name):
            xobj = get(get(resources, "/XObject"), str(ops[0]))
            sub = get(xobj, "/Subtype")
            if sub == pikepdf.Name.Image:
                scan.counts.images += 1
            elif sub == pikepdf.Name.Form and isinstance(xobj, pikepdf.Stream):
                inner = get(xobj, "/Resources")
                inner = inner if is_dict(inner) else resources
                og = xobj.objgen
                scan.counts.in_forms += _count_form(
                    xobj, inner, frozenset({og}), 1, budget, form_memo
                ).total
    if mc:
        scan.problem = "unbalanced marked content"
    return scan

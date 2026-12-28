"""A small content-stream interpreter that finds painted paths outside marked content.

It tracks only what the ``artifacts-graphics`` pass needs: the transformation matrix (``q``,
``Q``, ``cm``), the marked-content stack, text objects and the path being built. It never
runs anything from the file; the operands are only read as numbers.

Positions are in default user space: every point goes through the current matrix.

For the invisible-rectangle rule it also tracks whether the fill colour is plain white, which
ExtGStates could make white show, and the box of everything painted so far, marked or not.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.fixes._artifact_shapes import Pairs, Underlay, grown
from pdfremedy.fixes._content import MAX_FORM_DEPTH, ScanLimit
from pdfremedy.fixes._linktext import number
from pdfremedy.fixes._structtree import plain_int
from pdfremedy.fixes._util import get, is_dict

THIN = 2.0  # points
MIN_LINE = 6.0  # points: a shorter mark is a dot or a speck, not a rule
LINE_RATIO = 5.0  # a rule is at least this many times longer than it is thick
FRAME_MIN = 12.0  # points: both sides of a frame are longer than this


MAX_OPERATORS = 1_000_000  # per page; parsing and interpreting cost about 5 us an operator
MAX_DOCUMENT_OPERATORS = 60_000_000  # per document, about 5 min, so a hostile file stays bounded


@dataclass
class Budget:
    left: int = MAX_OPERATORS  # operators this page may still have read
    forms: dict[tuple[int, int], int] = field(default_factory=lambda: {})
    """What each form read for this page took of it, without the forms inside."""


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
_NEEDS_OPERANDS = _BUILD | _FILL_COLOUR | {"cs", "sc", "scn", "w", "M", "gs", "cm", "Do"}
_WHITE = {
    "/DeviceGray": (1.0,),
    "/DeviceRGB": (1.0, 1.0, 1.0),
    "/DeviceCMYK": (0.0, 0.0, 0.0, 0.0),
}
_COLOUR_SPACE = {"g": "/DeviceGray", "rg": "/DeviceRGB", "k": "/DeviceCMYK"}
_DEFAULTS = {
    "/DeviceGray": "/DefaultGray",
    "/DeviceRGB": "/DefaultRGB",
    "/DeviceCMYK": "/DefaultCMYK",
}
MITER = 10.0  # the default miter limit
_NO_OPERANDS: list[Any] = []
# marked content with no MCID that still says what it holds is content
_CLAIMS = frozenset({"/Figure", "/Form", "/Formula", "/ADBE_FillSign"})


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
    claimed: int = 0
    """Paths in marked content that has no MCID but says it is content (``strict`` only)."""

    def add(self, other: Counts) -> None:
        self.curves += other.curves
        self.other_paths += other.other_paths
        self.images += other.images
        self.shadings += other.shadings
        self.untagged_text += other.untagged_text
        self.in_forms += other.in_forms
        self.claimed += other.claimed

    @property
    def total(self) -> int:
        return (
            self.curves
            + self.other_paths
            + self.images
            + self.shadings
            + self.untagged_text
            + self.in_forms
            + self.claimed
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
    tiny: list[Span] = field(default_factory=lambda: [])
    """Filled ``re`` rectangles at most 2 pt across both ways: corners of borders, or dots."""
    frames: list[Span] = field(default_factory=lambda: [])
    """``re`` rectangles only stroked, more than 12 pt across both ways."""
    white: list[tuple[Span, bool]] = field(default_factory=lambda: [])
    """Untagged white rectangles with no paint under them. The flag is True when something was
    painted before, so the pass must also check that no text is under them."""
    reach: dict[int, float] = field(default_factory=lambda: {})
    """Half the line width of each stroked line of ``thin``, by its ``start``."""
    artifact_lines: list[Rect] = field(default_factory=lambda: [])
    """Boxes of the rules that are already inside ``/Artifact``."""


@dataclass(frozen=True)
class _Look:
    """The part of the graphics state that only the invisible-rectangle rule reads."""

    space: str = ""  # a device colour space chosen for filling, or "" for any other
    white: bool = False
    changed: frozenset[str] = frozenset()  # ExtGState settings that may make white show
    miter: float = MITER


def _is_white(space: str, ops: Sequence[Any]) -> bool:
    want = _WHITE.get(space)
    return want is not None and _numbers(ops, len(want)) == list(want)


def _with_state(look: _Look, resources: Any, ops: Sequence[Any]) -> _Look:
    """``look`` after ``gs``."""
    state: Any = None
    if len(ops) == 1 and isinstance(ops[0], pikepdf.Name):
        state = get(get(resources, "/ExtGState"), str(ops[0]))
    if not is_dict(state):
        return _Look(look.space, look.white, look.changed | {"unreadable"}, look.miter)
    changed = set(look.changed)

    def note(key: str, value: Any, plain: bool) -> None:
        if value is not None:
            (changed.discard if plain else changed.add)(key)

    blend = get(state, "/BM")
    note("/BM", blend, is_name(blend) and str(blend) in ("/Normal", "/Compatible"))
    for key in ("/CA", "/ca"):
        value = get(state, key)
        note(key, value, number(value) == 1)
    mask = get(state, "/SMask")
    note("/SMask", mask, is_name(mask) and str(mask) == "/None")
    over_stroke = get(state, "/OP")
    over_fill = get(state, "/op")
    note("/OP", over_stroke, over_stroke is False)
    fill = over_stroke if over_fill is None else over_fill
    note("/op", fill, fill is False)
    for key in ("/TR", "/TR2"):
        value = get(state, key)
        note(key, value, is_name(value) and str(value) in ("/Identity", "/Default"))
    limit = number(get(state, "/ML"))
    return _Look(look.space, look.white, frozenset(changed), look.miter if limit is None else limit)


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
    marked: bool = False  # begun inside marked content, so not ours to mark
    blind: bool = False  # a point could not be read, so the box may be too small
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
            self.blind = self.blind or not nums
            for i in range(0, len(nums), 2):
                self._grow(*_apply(ctm, nums[i], nums[i + 1]))
        elif op == "re":
            nums = _numbers(ops, 4)
            self.blind = self.blind or nums is None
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

    if path.broken or path.marked or path.clip or path.subs != 1:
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
        scan.reach[path.start] = abs(width) * line_scale(ctm) / 2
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
                if path.is_re and op in _FILL and long <= THIN + _EPS and _is_rectangle(pts):
                    scan.tiny.append(span)
                scan.rejected_rects += 1  # a dot or a square, maybe part of a code
                leave("other_paths", "short" if long >= LINE_RATIO * short - _EPS else "sliver")
        elif _is_rectangle(pts):
            scan.boxes.append(span)  # rule 3 needs the text on the page
            if op in _FILL:
                scan.fills[span.start] = fill
        else:
            leave("other_paths")  # a re under a rotation or shear
        return
    frame = path.is_re and op in _STROKE
    if frame and _is_rectangle(pts):
        x0, y0, x1, y1 = _bbox(pts)
        if min(x1 - x0, y1 - y0) > FRAME_MIN:
            scan.frames.append(Span(path.start, index, (x0, y0, x1, y1)))
    leave("other_paths", "frame" if frame else "other")


def _rule_box(path: _Path, op: str, ctm: Matrix, width: float) -> Rect | None:
    """The painted box of a path that looks like a rule: a straight stroked line or a thin
    filled rectangle, at least 6 pt long. None for any other shape."""
    if path.broken or path.clip or path.curve or path.subs != 1 or not path.pts:
        return None
    box = _bbox(path.pts)
    short = min(box[2] - box[0], box[3] - box[1])
    long = max(box[2] - box[0], box[3] - box[1])
    if short > THIN + _EPS or long < MIN_LINE - _EPS:
        return None
    if not path.is_re and len(path.pts) == 2 and op in _STROKE:
        half = abs(width) * line_scale(ctm) / 2
        return grown(box, half) if half * 2 <= THIN + _EPS else None
    if path.is_re and op in _FILL | _FILL_STROKE and long >= LINE_RATIO * short - _EPS:
        return box
    return None


def _painted_box(path: _Path, op: str, ctm: Matrix, width: float, miter: float) -> Rect | None:
    """A box that holds everything the painted path marks, or None when that is not known."""
    if path.blind or path.box is None:
        return None
    if op in _FILL:
        return path.box
    line = width * line_scale(ctm)
    # twice the half width of a right angle; a mitred joint of a free shape reaches further
    simple = path.subs == 1 and not path.curve and (path.is_re or len(path.pts) <= 2)
    return grown(path.box, max(abs(line) * (1.0 if simple else max(miter / 2, 1.0)), 0.5))


def _placed(ctm: Matrix, box: Sequence[float]) -> Rect:
    x0, y0, x1, y1 = box
    return _bbox([_apply(ctm, x, y) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))])


def xobject_box(xobj: Any, ctm: Matrix) -> Rect | None:
    """Where an image or a form can paint, or None when that is not known."""
    sub = get(xobj, "/Subtype")
    if sub == pikepdf.Name.Image:
        return _placed(ctm, (0, 0, 1, 1))
    if sub != pikepdf.Name.Form:
        return None
    try:
        box = [float(v) for v in get(xobj, "/BBox")]
        matrix = get(xobj, "/Matrix")
        m = IDENTITY if matrix is None else tuple(float(v) for v in matrix)
        if len(box) != 4 or len(m) != 6:
            return None
        return _placed(multiply((m[0], m[1], m[2], m[3], m[4], m[5]), ctm), box)
    except Exception:
        return None


def count_form(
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
    mc = own = 0
    for instr in pikepdf.parse_content_stream(form):
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            if mc == 0:
                out.images += 1
            continue
        budget.left -= 1
        if budget.left < 0:
            raise ScanLimit("too many operators")
        own += 1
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
                out.add(count_form(xobj, inner, active | {sog}, depth + 1, budget, memo))
    if og != (0, 0):
        memo[og] = out
        budget.forms[og] = own
    return out


def _ext_line_width(resources: Any, ops: Sequence[Any]) -> float | None:
    """The /LW of the named ExtGState, if it has one."""
    if len(ops) != 1 or not isinstance(ops[0], pikepdf.Name):
        return None
    state = get(get(resources, "/ExtGState"), str(ops[0]))
    return number(get(state, "/LW")) if is_dict(state) else None


def mark_kind(instr: Any, resources: Any) -> str:
    """What marked content means for veraPDF: "covered" (an MCID or an artifact), "claimed"
    (no MCID, but it says it is content) or "none", which counts as if it was not there."""
    operands = list(instr.operands)
    tag = str(operands[0]) if operands else ""
    if tag == "/Artifact":
        return "covered"
    props: Any = None
    if str(instr.operator) == "BDC" and len(operands) == 2:
        props = operands[1]
        if isinstance(props, pikepdf.Name):
            props = get(get(resources, "/Properties"), str(props))
        mcid = plain_int(get(props, "/MCID"))
        if mcid is not None and mcid >= 0:
            return "covered"
    said = any(get(props, key) is not None for key in ("/Alt", "/ActualText", "/E"))
    return "claimed" if tag in _CLAIMS or said else "none"


def scan_page(
    instructions: Sequence[Any],
    resources: Any,
    budget: Budget,
    form_memo: dict[tuple[int, int], Counts],
    pairs: Pairs | None = None,
    *,
    strict: bool = False,
) -> PageScan:
    """Find the painted paths of one page that are outside marked content. ``problem`` is set
    when the content cannot be trusted (unbalanced marked content, unreadable operands).
    ``white`` is filled only when ``pairs``, the comparisons of the document, is given.

    Without ``strict`` anything inside marked content is left out. With it, only what an MCID
    or an artifact covers is: see :func:`mark_kind`."""
    scan = PageScan()
    ctm = IDENTITY
    stack: list[tuple[Matrix, float, Fill, _Look]] = []
    look = _Look()
    under = None if pairs is None else Underlay(pairs)
    artifact = 0  # the marked-content depth where the outermost /Artifact began
    spaces = get(resources, "/ColorSpace")
    remapped = {space for space, name in _DEFAULTS.items() if get(spaces, name) is not None}
    width = 1.0  # line width, in the units of the matrix at the time of painting
    fill: Fill = ("", "", ())
    marks: list[str] = []  # the kind of each open marked content
    covered = claimed = 0
    in_text = False
    path: _Path | None = None
    for index, instr in enumerate(instructions):
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            if path is not None:
                path.broken = True
            if not covered:
                scan.counts.images += 1
            if under is not None:
                under.add(_placed(ctm, (0, 0, 1, 1)))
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
                path.marked = bool(covered or claimed)
            path.build(op, ops, ctm)
            continue
        if op in ("W", "W*"):
            if path is not None:
                path.clip = True
            continue
        if path is not None:
            if op in _PAINT or op == "n":
                finished, path = path, None
                if op == "n" or (finished.subs == 0 and not finished.blind):
                    continue
                unmarked = not (covered or claimed or finished.in_text or in_text)
                ours = unmarked and not finished.marked
                if under is not None and (
                    ours
                    and op in _FILL
                    and finished.is_re
                    and finished.subs == 1
                    and not (finished.broken or finished.blind or finished.clip)
                    and look.white
                    and not look.changed
                    and _is_rectangle(finished.pts)
                    and under.clear(_bbox(finished.pts))
                ):
                    span = Span(finished.start, index, _bbox(finished.pts))
                    scan.white.append((span, under.anything))
                elif under is not None:
                    under.add(_painted_box(finished, op, ctm, width, look.miter))
                if unmarked:
                    _classify(finished, op, index, scan, ctm, width, fill)
                elif claimed and not covered and op in _PAINT:
                    scan.counts.claimed += 1
                    if finished.box is not None:
                        scan.left.append(finished.box)
                elif artifact:
                    rule = _rule_box(finished, op, ctm, width)
                    if rule is not None:
                        scan.artifact_lines.append(rule)
                continue
            path.broken = True  # something other than path building inside a path
        if op == "q":
            stack.append((ctm, width, fill, look))
        elif op == "Q":
            if stack:
                ctm, width, fill, look = stack.pop()
        elif op == "w":
            v = _numbers(ops, 1)
            if v is not None:
                width = v[0]
        elif op == "M":
            v = _numbers(ops, 1)
            if v is not None:
                look = _Look(look.space, look.white, look.changed, v[0])
        elif op in _FILL_COLOUR:
            fill = ("", f"{op} {_words(ops)}", fill[2])
            space = _COLOUR_SPACE[op]
            space = "" if space in remapped else space
            look = _Look(space, _is_white(space, ops), look.changed, look.miter)
        elif op == "cs":
            fill = (_words(ops), "", fill[2])
            space = _words(ops)
            space = space if space in _WHITE and space not in remapped else ""
            look = _Look(space, False, look.changed, look.miter)
        elif op in ("sc", "scn"):
            fill = (fill[0], _words(ops), fill[2])
            look = _Look(look.space, _is_white(look.space, ops), look.changed, look.miter)
        elif op == "gs":
            look = _with_state(look, resources, ops)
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
            tag = str(instr.operands[0]) if len(instr.operands) else ""
            kind = mark_kind(instr, resources) if strict else "covered"
            marks.append(kind)
            covered += kind == "covered"
            claimed += kind == "claimed"
            if not artifact and tag == "/Artifact":
                artifact = len(marks)
        elif op == "EMC":
            if not marks:
                scan.problem = "unbalanced marked content"
                return scan
            if len(marks) == artifact:
                artifact = 0
            kind = marks.pop()
            covered -= kind == "covered"
            claimed -= kind == "claimed"
        elif op == "BT":
            in_text = True
        elif op == "ET":
            in_text = False
        elif op in _SHOW:
            if under is not None:
                under.anything = True  # where the text is, the pass asks pdfminer
            if not covered:
                scan.counts.untagged_text += 1
        elif op == "sh":
            if under is not None:
                under.add(None)  # a shading fills the clipping path, which is not tracked
            if not covered:
                scan.counts.shadings += 1
        elif op == "Do":
            if len(ops) != 1 or not isinstance(ops[0], pikepdf.Name):
                if under is not None:
                    under.add(None)
                continue
            xobj = get(get(resources, "/XObject"), str(ops[0]))
            if under is not None:
                under.add(xobject_box(xobj, ctm))
            if covered:
                continue
            sub = get(xobj, "/Subtype")
            if sub == pikepdf.Name.Image:
                scan.counts.images += 1
            elif sub == pikepdf.Name.Form and isinstance(xobj, pikepdf.Stream):
                inner = get(xobj, "/Resources")
                inner = inner if is_dict(inner) else resources
                og = xobj.objgen
                scan.counts.in_forms += count_form(
                    xobj, inner, frozenset({og}), 1, budget, form_memo
                ).total
    if marks:
        scan.problem = "unbalanced marked content"
    return scan

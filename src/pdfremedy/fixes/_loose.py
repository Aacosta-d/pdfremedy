"""Pictures a tagged document paints outside any tag or artifact mark (docs/decisions/0020).

``review`` and ``--answers`` use the same code, so the fingerprint a person answered is the one
that is looked up again. An item is one operator of a page's own content: ``Do`` of an image
or of a form with no text, an inline image, or ``sh``.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import zlib
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Any

import pikepdf

from pdfremedy.fixes import _structtree
from pdfremedy.fixes._artifact_scan import (
    IDENTITY,
    MAX_DOCUMENT_OPERATORS,
    Budget,
    Counts,
    Matrix,
    Rect,
    count_form,
    mark_kind,
    multiply,
    xobject_box,
)
from pdfremedy.fixes._bounds import Bounds
from pdfremedy.fixes._content import MAX_FORM_DEPTH, MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._figures import PageContent, read_page
from pdfremedy.fixes._linktext import annotation_rect, number, to_layout_space
from pdfremedy.fixes._tagwrite import name_of, roundtrip_problem
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict, struct_root
from pdfremedy.render import Renderer

MAX_SPOTS = 20_000  # per document
MAX_OPERATORS = MAX_DOCUMENT_OPERATORS  # per document
MAX_DIGEST_BYTES = 512 * 1024 * 1024  # of stream data per document
MAX_DIGEST_NODES = 10_000  # per object, not counting plain numbers and booleans
MAX_DIGEST_VALUES = 5_000_000  # plain numbers and booleans per document
SAME = 1.0  # points: boxes this close are the same place
_SHOW = frozenset({"Tj", "TJ", "'", '"'})
_PAINT = frozenset({"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"})
_END_PATH = _PAINT | {"n"}
_POINTS = {"m": 2, "l": 2, "c": 6, "v": 4, "y": 4, "re": 4}
_CURVES = frozenset({"c", "v", "y"})
_STROKES = frozenset({"S", "s", "B", "B*", "b", "b*"})
_FILLS = frozenset({"f", "F", "f*", "B", "B*", "b", "b*"})
_DEVICE = {"g": "/DeviceGray", "rg": "/DeviceRGB", "k": "/DeviceCMYK"}
_SPACES = frozenset({*_DEVICE.values(), "/Pattern"})
# line state and ExtGState entries that change how paint looks, with their defaults
_LINE = {"w": "[1.0]", "J": "[0.0]", "j": "[0.0]", "M": "[10.0]", "d": "[[], 0.0]"}
_EXT = {
    "/ca": (1,),
    "/CA": (1,),
    "/BM": ("/Normal", "/Compatible"),
    "/SMask": ("/None",),
    "/AIS": (False,),
    "/OP": (False,),
    "/op": (False,),
    "/TR": ("/Identity",),
    "/TR2": ("/Default",),
    "/OPM": (0,),
    "/RI": ("/RelativeColorimetric",),
}
_EXT_LINE = {"/LW": "w", "/LC": "J", "/LJ": "j", "/ML": "M", "/D": "d"}
# entries for text or for printing presses; any other one that is not known is not comparable
_EXT_OTHER = frozenset(
    {"/Type", "/Font", "/SA", "/FL", "/SM", "/TK", "/HT", "/BG", "/BG2", "/UCR", "/UCR2"}
    | {"/AAPL:AA"}
)
_STYLE = frozenset(
    {*["g", "rg", "k", "cs", "sc", "scn", "G", "RG", "K", "CS", "SC", "SCN", "gs", "Tr"], *_LINE}
)
_SKIP = frozenset({"/Parent", "/Length", "/StructParent", "/StructParents"})
# elements that only group others: a picture can go between their kids
_GROUPING = frozenset({"/Document", "/Part", "/Art", "/Sect", "/Div", "/NonStruct"})


@dataclass(frozen=True)
class Spot:
    page: int
    ordinal: int
    """Which ``Do``, inline image or ``sh`` of the page it is."""
    index: int
    """Its place in the parsed content stream."""
    box: Rect | None
    """Where it paints, in default user space; None for a shading with no clipping path."""
    counts: Counts
    """What it adds to the summary of ``artifacts-graphics``."""
    artifacts: bool
    """It is a form that holds artifact marks, which cannot sit inside tagged content."""


@dataclass
class Item:
    """One question: the same object at the same size, wherever it is painted."""

    id: str
    spots: list[Spot]

    @property
    def pages(self) -> list[int]:
        return list(dict.fromkeys(s.page for s in self.spots))

    @property
    def same_place(self) -> bool:
        """It is page furniture: several pages, always at the same place."""
        first = self.spots[0].box
        return (
            len(self.spots) > 1
            and len(self.pages) == len(self.spots)
            and first is not None
            and all(
                s.box is not None
                and all(abs(a - b) <= SAME for a, b in zip(s.box, first, strict=True))
                for s in self.spots
            )
        )


@dataclass
class Found:
    items: list[Item] = field(default_factory=lambda: [])
    with_text: int = 0
    """Untagged forms that hold text, which are not asked."""
    too_large: int = 0
    """Untagged items too large to compare, which are not asked."""
    unread: int = 0
    """Pages that could not be read."""


class _TooLarge(Exception):
    """This object cannot be compared; the others still can."""


class _Digest:
    """A hash of what an object holds, following what it refers to."""

    def __init__(self) -> None:
        self.memo: dict[tuple[int, int], str | None] = {}
        self.bytes = 0
        self.values = 0

    def of(self, obj: Any) -> str:
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0) and og in self.memo:
            known = self.memo[og]
            if known is None:
                raise _TooLarge
            return known
        h = hashlib.sha256()
        seen: set[tuple[int, int]] = set()
        nodes = 0

        def walk(x: Any, depth: int) -> None:
            nonlocal nodes
            if not isinstance(x, pikepdf.Object):
                self.values += 1
                if self.values > MAX_DIGEST_VALUES:
                    raise _TooLarge
                h.update(repr(x).encode() + b" ")
                return
            nodes += 1
            if nodes > MAX_DIGEST_NODES or depth > MAX_DEPTH:
                raise _TooLarge
            if x.is_indirect:
                if x.objgen in seen:
                    h.update(b"<seen>")
                    return
                seen.add(x.objgen)
            if isinstance(x, pikepdf.Stream):
                data = x.read_raw_bytes()
                self.bytes += len(data)
                if self.bytes > MAX_DIGEST_BYTES:
                    raise ScanLimit("too much data to compare")
                h.update(hashlib.sha256(data).digest())
            if isinstance(x, pikepdf.Dictionary | pikepdf.Stream):
                for key in sorted(str(k) for k in x.keys()):  # noqa: SIM118
                    if key not in _SKIP:
                        h.update(key.encode())
                        walk(x.get(key), depth + 1)
            elif isinstance(x, pikepdf.Array):
                h.update(b"[")
                for item in x:
                    walk(item, depth + 1)
                h.update(b"]")
            elif isinstance(x, pikepdf.String):
                h.update(bytes(x))
            else:
                h.update(str(x).encode())

        try:
            walk(obj, 0)
        except _TooLarge:
            if og != (0, 0):
                self.memo[og] = None
            raise
        out = h.hexdigest()
        if og != (0, 0):
            self.memo[og] = out
        return out


@dataclass
class _Form:
    tagged: bool = False
    """It holds tagged content, or cannot be read."""
    text: bool = False
    paints: bool = False
    """It paints something that no mark covers."""
    artifacts: bool = False
    fills: bool = False
    """It paints with a fill colour, which it may take from the page."""
    strokes: bool = False
    needs: set[tuple[str, str]] = field(default_factory=lambda: set())
    """(category, name) of what it, or a form in it, looks up in the page's resources."""


def _stencil(obj: Any) -> bool:
    return bool(get(obj, "/ImageMask"))


def _inline(instr: Any) -> Any:
    """The dictionary of an inline image."""
    return instr.iimage.obj


def _inspect_form(form: Any, resources: Any) -> _Form:
    out = _Form()
    budget = MAX_OPERATORS // 300
    seen: set[tuple[tuple[int, int], bool]] = set()

    def walk(form: Any, resources: Any, covered: bool, depth: int, from_page: bool) -> None:
        nonlocal budget
        key = (form.objgen, covered)
        if key in seen:
            return
        seen.add(key)
        if depth > MAX_FORM_DEPTH or get(form, "/StructParents") is not None:
            out.tagged = True
            return
        own = get(form, "/Resources")
        if is_dict(own):
            from_page = False
        else:
            own = resources

        def need(category: str, name: Any) -> None:
            if from_page and isinstance(name, pikepdf.Name):
                out.needs.add((category, str(name)))

        form.read_bytes()  # a stream that cannot be decoded may parse as empty
        marks: list[bool] = []
        for instr in pikepdf.parse_content_stream(form):
            budget -= 1
            if budget < 0:
                out.tagged = True
                return
            inside = covered or any(marks)
            op = name_of(instr)
            out.fills |= op in _FILLS
            out.strokes |= op in _STROKES
            operands = [] if op == "EI" else list(instr.operands)
            if op == "gs":
                need("/ExtGState", operands[0])
            elif op in ("cs", "CS"):
                need("/ColorSpace", operands[0])
            elif op in ("scn", "SCN") and operands:
                need("/Pattern", operands[-1])
            elif op == "sh":
                need("/Shading", operands[0])
            elif op == "Tf":
                need("/Font", operands[0])
            elif op == "BDC" and len(operands) == 2:
                need("/Properties", operands[1])
            elif op == "Do":
                need("/XObject", operands[0])
            elif op == "EI":
                out.fills |= _stencil(_inline(instr))
                need("/ColorSpace", get(_inline(instr), "/ColorSpace"))
            if op in ("BMC", "BDC"):
                tag = str(operands[0]) if operands else ""
                out.artifacts |= tag == "/Artifact"
                mark = mark_kind(instr, own) == "covered"
                out.tagged |= mark and tag != "/Artifact"
                marks.append(mark)
            elif op == "EMC":
                if marks:
                    marks.pop()
            elif op in _SHOW:
                out.text = True
            elif op in _PAINT or op in ("sh", "EI"):
                out.paints |= not inside
            elif op == "Do":
                inner = get(get(own, "/XObject"), str(instr.operands[0]))
                if not isinstance(inner, pikepdf.Stream) or get(inner, "/StructParent") is not None:
                    out.tagged = True
                elif get(inner, "/Subtype") == pikepdf.Name.Form:
                    walk(inner, own, inside, depth + 1, from_page)
                else:
                    out.paints |= not inside
                    out.fills |= _stencil(inner)

    try:
        walk(form, resources, False, 1, True)
    except Exception:
        out.tagged = True
    return out


Colour = tuple[str, tuple[float, ...]] | None


@dataclass(frozen=True)
class _State:
    """The part of the graphics state that changes how an object looks."""

    ctm: Matrix = IDENTITY
    clip: Rect | None = None
    """The box of the clipping path."""
    odd_clip: bool = False
    """The clipping path is not a plain rectangle, so its box does not say what it cuts."""
    fill: Colour = ("/DeviceGray", (0.0,))
    stroke: Colour = ("/DeviceGray", (0.0,))
    line: tuple[tuple[str, str], ...] = ()
    ext: tuple[tuple[str, str], ...] | None = ()
    """ExtGState entries that are not the default; None when they cannot be compared."""
    text_clip: bool = False
    """The text rendering mode adds what is shown to the clipping path."""


def _is_rectangle(paths: list[list[tuple[float, float]]]) -> bool:
    paths = [p for p in paths if len(p) > 1]
    if len(paths) != 1:
        return False
    points = paths[0]
    if len(points) == 5 and points[0] == points[-1]:
        points = points[:-1]
    return len(points) == 4 and all(
        abs(a[0] - b[0]) < 0.01 or abs(a[1] - b[1]) < 0.01
        for a, b in zip(points, points[1:] + points[:1], strict=True)
    )


class _Path:
    """The path being built, for the clipping path it may become. Control points count, so
    its box can be larger than the path, never smaller."""

    def __init__(self) -> None:
        self.paths: list[list[tuple[float, float]]] = []
        self.curved = False
        self.pending = False

    def see(self, op: str, instr: Any, state: _State) -> _State:
        if op in _POINTS:
            values = [number(v) for v in instr.operands]
            nums = [v for v in values if v is not None]
            if len(nums) != _POINTS[op] or len(values) != len(nums):
                raise ValueError("unreadable path")
            if op == "re":
                x, y, w, h = nums
                nums = [x, y, x + w, y, x + w, y + h, x, y + h]
            a, b, c, d, e, f = state.ctm
            points = [
                (a * x + c * y + e, b * x + d * y + f)
                for x, y in zip(nums[::2], nums[1::2], strict=True)
            ]
            self.curved |= op in _CURVES
            if op in ("m", "re") or not self.paths:
                self.paths.append(points)
            else:
                self.paths[-1].extend(points)
            return state
        if op in ("W", "W*"):
            self.pending = True
            return state
        if self.pending and self.paths:
            xs = [p[0] for path in self.paths for p in path]
            ys = [p[1] for path in self.paths for p in path]
            new = (min(xs), min(ys), max(xs), max(ys))
            old = state.clip or new
            state = replace(
                state,
                clip=(
                    max(old[0], new[0]),
                    max(old[1], new[1]),
                    min(old[2], new[2]),
                    min(old[3], new[3]),
                ),
                odd_clip=state.odd_clip or self.curved or not _is_rectangle(self.paths),
            )
        self.paths, self.curved, self.pending = [], False, False
        return state


def _cut_of(clip: Rect | None, box: Rect) -> tuple[int, ...] | None:
    """What the clip leaves of ``box``, from its corner in half points; None if all of it."""
    if clip is None or (
        clip[0] <= box[0] + 0.5
        and clip[1] <= box[1] + 0.5
        and clip[2] >= box[2] - 0.5
        and clip[3] >= box[3] - 0.5
    ):
        return None
    left = (max(clip[0], box[0]), max(clip[1], box[1]))
    right = (min(clip[2], box[2]), min(clip[3], box[3]))
    return tuple(round((v - box[i % 2]) * 2) for i, v in enumerate((*left, *right)))


def _matrix(operands: list[Any]) -> Matrix | None:
    values = [number(v) for v in operands]
    if len(values) != 6 or any(v is None for v in values):
        return None
    a, b, c, d, e, f = (float(v) for v in values if v is not None)
    return (a, b, c, d, e, f)


class _Finder:
    def __init__(self) -> None:
        self.digest = _Digest()
        self.forms: dict[tuple[Any, ...], _Form] = {}
        self.form_counts: dict[tuple[int, int], Counts] = {}
        self.budget = MAX_OPERATORS
        self.total = 0
        self.groups: dict[tuple[Any, ...], list[tuple[Spot, str, Any]]] = {}
        self.found = Found()

    def colour(self, op: str, instr: Any, old: Colour, resources: Any) -> Colour:
        operands = list(instr.operands)
        if op.lower() == "cs":
            name = str(operands[0])
            if name in _SPACES:
                return (name, ())
            space = get(get(resources, "/ColorSpace"), name)
            try:
                return None if space is None else (self.digest.of(space), ())
            except _TooLarge:
                return None
        values = [number(v) for v in operands]
        nums = tuple(v for v in values if v is not None)
        if len(nums) != len(values):
            return None  # a pattern
        if op.lower() in _DEVICE:
            return (_DEVICE[op.lower()], nums)
        return None if old is None else (old[0], nums)

    def ext(self, state: _State, name: str, resources: Any) -> _State:
        found = get(get(resources, "/ExtGState"), name)
        if state.ext is None or not is_dict(found):
            return replace(state, ext=None)
        kept = dict(state.ext)
        for key, defaults in _EXT.items():
            value = get(found, key)
            if value is None:
                continue
            if isinstance(value, pikepdf.Name):
                value = str(value)
            if not isinstance(value, pikepdf.Object) and value in defaults:
                kept.pop(key, None)
            elif key == "/SMask":
                return replace(state, ext=None)  # its look depends on where it was set
            elif isinstance(value, pikepdf.Object):
                try:
                    kept[key] = self.digest.of(value)
                except _TooLarge:
                    return replace(state, ext=None)
            else:
                kept[key] = str(value)
        known = {*_EXT, *_EXT_LINE, *_EXT_OTHER}
        if any(str(key) not in known for key in found.keys()):  # noqa: SIM118
            return replace(state, ext=None)
        for key, op in _EXT_LINE.items():
            value = get(found, key)
            if value is not None:
                state = self.line(state, op, list(value) if key == "/D" else [value])
        return replace(state, ext=tuple(sorted(kept.items())))

    def line(self, state: _State, op: str, operands: list[Any]) -> _State:
        value = repr(
            [[float(x) for x in v] if isinstance(v, pikepdf.Array) else float(v) for v in operands]
        )
        kept = dict(state.line)
        if value == _LINE[op]:
            kept.pop(op, None)
        else:
            kept[op] = value
        return replace(state, line=tuple(sorted(kept.items())))

    def style(self, state: _State, op: str, instr: Any, resources: Any) -> _State:
        """``state`` after an operator that changes how things look."""
        if op in ("g", "rg", "k", "cs", "sc", "scn"):
            return replace(state, fill=self.colour(op, instr, state.fill, resources))
        if op in ("G", "RG", "K", "CS", "SC", "SCN"):
            return replace(state, stroke=self.colour(op, instr, state.stroke, resources))
        if op in _LINE:
            return self.line(state, op, list(instr.operands))
        if op == "gs":
            return self.ext(state, str(instr.operands[0]), resources)
        return replace(state, text_clip=(number(instr.operands[0]) or 0) >= 4)

    def page(self, index: int, page: pikepdf.Page) -> None:
        resources = inherited(page.obj, "/Resources")
        turn = inherited(page.obj, "/Rotate")
        turn = turn % 360 if isinstance(turn, int) else 0
        state = _State()
        path = _Path()
        stack: list[_State] = []
        marks: list[tuple[bool, bool]] = []  # covers, is a layer
        in_text = False
        ordinal = 0
        for at, instr in enumerate(pikepdf.parse_content_stream(page)):
            self.budget -= 1
            if self.budget < 0:
                raise ScanLimit("too many operators")
            op = name_of(instr)
            if op in _POINTS or op in ("W", "W*") or op in _END_PATH:
                state = path.see(op, instr, state)
            elif op == "q":
                stack.append(state)
            elif op == "Q":
                if stack:
                    state = stack.pop()
            elif op == "cm":
                m = _matrix(list(instr.operands))
                if m is None:
                    raise ValueError("unreadable matrix")
                state = replace(state, ctm=multiply(m, state.ctm))
            elif op in _STYLE:
                try:
                    state = self.style(state, op, instr, resources)
                except ScanLimit:
                    raise
                except Exception:  # odd operands: what follows is not compared
                    state = replace(state, ext=None)
            elif op in _SHOW:
                if state.text_clip:
                    state = replace(state, odd_clip=True)
            elif op in ("BMC", "BDC"):
                operands = list(instr.operands)
                layer = bool(operands) and str(operands[0]) == "/OC"
                marks.append((mark_kind(instr, resources) == "covered", layer))
            elif op == "EMC":
                if marks:
                    marks.pop()
            elif op in ("BT", "ET"):
                in_text = op == "BT"
            elif op in ("Do", "EI", "sh"):
                ordinal += 1
                if not any(covers for covers, _ in marks) and not in_text:
                    layered = any(layer for _, layer in marks)
                    try:
                        self.item(index, ordinal, at, instr, op, resources, state, turn, layered)
                    except _TooLarge:
                        self.found.too_large += 1

    def item(
        self,
        page: int,
        ordinal: int,
        at: int,
        instr: Any,
        op: str,
        resources: Any,
        state: _State,
        turn: int,
        layered: bool,
    ) -> None:
        ctm = state.ctm
        counts = Counts()
        artifacts = False
        box: Rect | None = None
        fills = strokes = lines = False  # what it takes from the current colours and lines
        extra: list[tuple[str, str, str]] = []  # what it takes from the page's resources
        if op == "EI":
            data = pikepdf.unparse_content_stream([instr])
            digest = hashlib.sha256(data).hexdigest()
            counts.images = 1
            box = xobject_box(pikepdf.Dictionary(Subtype=pikepdf.Name.Image), ctm)
            image = _inline(instr)
            fills = _stencil(image)
            space = get(image, "/ColorSpace")
            for name in space if isinstance(space, pikepdf.Array) else [space]:
                if isinstance(name, pikepdf.Name):
                    found = get(get(resources, "/ColorSpace"), str(name))
                    if found is not None:
                        extra.append(("/ColorSpace", str(name), self.digest.of(found)))
        elif op == "sh":
            shading = get(get(resources, "/Shading"), str(instr.operands[0]))
            if shading is None:
                return
            digest = self.digest.of(shading)
            counts.shadings = 1
            clip = state.clip
            box = clip if clip and clip[2] > clip[0] and clip[3] > clip[1] else None
        else:
            obj = get(get(resources, "/XObject"), str(instr.operands[0]))
            if not isinstance(obj, pikepdf.Stream) or get(obj, "/StructParent") is not None:
                return
            kind = get(obj, "/Subtype")
            if kind == pikepdf.Name.Image:
                counts.images = 1
                fills = _stencil(obj)
            elif kind == pikepdf.Name.Form:
                own = get(obj, "/Resources")
                where: Any = None
                if not is_dict(own):
                    where = resources.objgen if is_dict(resources) else (0, 0)
                    where = where if where != (0, 0) else ("page", page)
                key = (obj.objgen, where)
                form = self.forms.get(key)
                if form is None:
                    form = self.forms[key] = _inspect_form(obj, resources)
                if form.tagged or not (form.paints or form.text):
                    return
                if form.text:
                    self.found.with_text += 1
                    return
                artifacts = form.artifacts
                fills, strokes = form.fills, form.strokes
                lines = strokes
                for category, name in sorted(form.needs):
                    found = get(get(resources, category), name)
                    value = "" if found is None else self.digest.of(found)
                    extra.append((category, name, value))
                counts.in_forms = count_form(
                    obj,
                    own if is_dict(own) else resources,
                    frozenset({obj.objgen}),
                    1,
                    Budget(),
                    self.form_counts if is_dict(own) else {},
                ).total
            else:
                return
            digest = self.digest.of(obj)
            box = xobject_box(obj, ctm)
        self.total += 1
        if self.total > MAX_SPOTS:
            raise ScanLimit("too many pictures")
        spot = Spot(page, ordinal, at, box, counts, artifacts)
        # merge only what is known to look the same
        unsure = (
            box is None
            or op == "sh"  # a shading looks as its clipping path cuts it
            or layered
            or state.odd_clip
            or state.ext is None
            or (fills and state.fill is None)
            or (strokes and state.stroke is None)
        )
        if box is None or unsure:
            self.groups[(digest, page, ordinal)] = [(spot, digest, None)]
            return
        scale = max(abs(v) for v in ctm[:4]) or 1.0
        look = (
            round((box[2] - box[0]) * 2),
            round((box[3] - box[1]) * 2),
            tuple(round(v / scale, 2) + 0.0 for v in ctm[:4]),  # flipped or turned
            turn,
            _cut_of(state.clip, box),
            state.ext,
            state.fill if fills else None,
            state.stroke if strokes else None,
            state.line if lines else None,
            tuple(extra),
        )
        self.groups.setdefault((digest, look), []).append((spot, digest, look))


def _cannot_paint_pictures(page: pikepdf.Page) -> bool:
    """True if the page has no XObject or shading to name, and nothing like an inline image.
    Parsing a long text page for nothing takes most of the time in a large catalog."""
    resources = inherited(page.obj, "/Resources")
    for category in ("/XObject", "/Shading"):
        found = get(resources, category)
        if found is not None and not (is_dict(found) and len(found) == 0):
            return False
    contents = get(page.obj, "/Contents")
    streams = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
    return all(isinstance(s, pikepdf.Stream) and b"BI" not in s.read_bytes() for s in streams)


def find_loose(pdf: pikepdf.Pdf, bounds: Bounds) -> Found:
    """Every untagged picture of a tagged document, grouped into questions, in page order.
    Raises :class:`ScanLimit` when there is too much to look at."""
    finder = _Finder()
    if struct_root(pdf) is None:
        return finder.found
    for index, page in enumerate(pdf.pages):
        if bounds.page_problem(index) is not None:
            finder.found.unread += 1
            continue
        try:
            if not _cannot_paint_pictures(page):
                finder.page(index, page)
        except ScanLimit:
            raise
        except Exception:
            finder.found.unread += 1
    for group in finder.groups.values():
        spots = [s for s, _, _ in group]
        where = [
            [s.page, s.ordinal, None if s.box is None else [round(v, 1) for v in s.box]]
            for s in spots
        ]
        data = json.dumps(["loose", group[0][1], where, group[0][2]]).encode()
        finder.found.items.append(Item(hashlib.sha256(data).hexdigest(), spots))
    finder.found.items.sort(key=lambda i: (i.spots[0].page, i.spots[0].ordinal))
    return finder.found


# -- where a described picture goes in the structure tree


class Unclear(Exception):
    """Why no place can be shown to be right. The text ends a sentence for the report."""


@dataclass
class Block:
    """A place in the reading order with what it draws on one page: an element that sits in
    grouping elements only, or marked content that a grouping element holds itself."""

    parent: Any
    path: tuple[int, ...]
    """Kid numbers from the root: tuples compare in reading order. The last is the place in
    ``parent``."""
    elem: Any
    """The element, or None for marked content."""
    box: Rect | None = None
    """In the page as it is shown, y up."""


@dataclass
class Anchor:
    ref: Block
    after: bool


class Places:
    """Finds the place of pictures. Reads the tree before anything is added to it."""

    def __init__(self, pdf: pikepdf.Pdf, renderer: Renderer) -> None:
        self.pdf = pdf
        self.renderer = renderer
        self.root = struct_root(pdf)
        self.roles = _structtree.role_map(self.root)
        parent_tree = get(self.root, "/ParentTree")
        if parent_tree is None:
            raise Unclear("the document has no /ParentTree")
        try:
            self.entries = _structtree.read_number_tree(parent_tree)
        except _structtree.TreeUnreadable:
            raise Unclear("the structure tree is damaged") from None
        self.index = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
        # everything below is kept, so a page with many pictures is read once
        self.reads: dict[int, PageContent] = {}
        self.cache: dict[int, list[Block] | Unclear] = {}
        self.spans: dict[tuple[int, int], tuple[int, int]] = {}
        self.kid_maps: dict[tuple[int, int], dict[tuple[int, int], int]] = {}
        self.content_maps: dict[tuple[int, int], dict[tuple[int, int], int]] = {}
        self.betweens: dict[int, Anchor | Unclear] = {}
        self.keys = Counter(_structtree.plain_int(get(p.obj, "/StructParents")) for p in pdf.pages)

    def read(self, page: int) -> PageContent:
        if page not in self.reads:
            try:
                self.reads[page] = read_page(self.pdf.pages[page])
            except Exception:
                raise Unclear("the page could not be read") from None
        return self.reads[page]

    def kid_at(self, parent: Any, elem: Any) -> int:
        """Where ``elem`` is in the /K of ``parent``."""
        og = parent.objgen
        found: dict[tuple[int, int], int] | None = self.kid_maps.get(og) if og != (0, 0) else None
        if found is None:
            found = {}
            for i, kid in enumerate(_structtree.kids_of(parent)):
                if is_dict(kid):
                    found.setdefault(kid.objgen, i)
            self.kid_maps[og] = found
        if elem.objgen not in found:
            raise Unclear("the structure tree is damaged")
        return found[elem.objgen]

    def layout(self, page: int, rect: Rect) -> Rect:
        obj = self.pdf.pages[page].obj
        box = None
        for key in ("/CropBox", "/MediaBox"):
            box = box or annotation_rect({"/Rect": inherited(obj, key)})
        if box is None:
            raise Unclear("the page has no size")
        turn = inherited(obj, "/Rotate")
        turn = turn % 360 if isinstance(turn, int) else 0
        return to_layout_space(rect, box, turn)

    def _block(self, owner: Any, page: int, mcid: int) -> Block | None:
        """Where the content of ``owner`` is in the reading order; None for an /Artifact
        element with no parent, which some producers leave outside the tree."""
        if get(owner, "/P") is None and get(owner, "/S") == pikepdf.Name.Artifact:
            return None
        chain = [owner]
        seen: set[tuple[int, int]] = set()
        while chain[-1].objgen != self.root.objgen:
            elem = chain[-1]
            parent = get(elem, "/P")
            if (
                not is_dict(parent)
                or elem.objgen == (0, 0)
                or elem.objgen in seen
                or len(chain) > MAX_DEPTH
            ):
                raise Unclear("the structure tree is damaged")
            seen.add(elem.objgen)
            chain.append(parent)
        chain.reverse()
        path: list[int] = []
        for parent, elem in itertools.pairwise(chain):
            path.append(self.kid_at(parent, elem))
            if _structtree.element_role(elem, self.roles) not in _GROUPING:
                return Block(parent, tuple(path), elem)
        path.append(self._content_at(owner, page, mcid))
        return Block(owner, tuple(path), None)

    def _content_at(self, owner: Any, page: int, mcid: int) -> int:
        og = owner.objgen
        found: dict[tuple[int, int], int] | None = self.content_maps.get(og)
        if found is None:
            found = {}
            for i, kid in enumerate(_structtree.kids_of(owner)):
                where = get(owner, "/Pg")
                number: Any = kid
                if is_dict(kid):
                    if get(kid, "/Type") != pikepdf.Name.MCR:
                        continue
                    where = get(kid, "/Pg") if is_dict(get(kid, "/Pg")) else where
                    number = get(kid, "/MCID")
                value = _structtree.plain_int(number)
                if is_dict(where) and where.objgen in self.index and value is not None:
                    found.setdefault((self.index[where.objgen], value), i)
            self.content_maps[og] = found
        if (page, mcid) not in found:
            raise Unclear("the structure tree is damaged")
        return found[(page, mcid)]

    def blocks(self, page: int) -> list[Block]:
        """The blocks with marked content on the page, in reading order."""
        if page not in self.cache:
            try:
                self.cache[page] = self._blocks(page)
            except Unclear as unclear:
                self.cache[page] = unclear
        out = self.cache[page]
        if isinstance(out, Unclear):
            raise out
        return out

    def _blocks(self, page: int) -> list[Block]:
        obj = self.pdf.pages[page].obj
        read = self.read(page)
        found: dict[tuple[int, ...], Block] = {}
        if read.marks:
            if not self.renderer.safe(page):
                raise Unclear("the page is too large to lay out")
            key = _structtree.plain_int(get(obj, "/StructParents"))
            array = None if key is None else self.entries.get(key)
            if not isinstance(array, pikepdf.Array):
                raise Unclear("the page has no marked-content list in the /ParentTree")
            drawn = self.renderer.boxes(page)
            owners: list[Any] = list(array)
            for mcid in read.marks:
                owner: Any = owners[mcid] if mcid < len(owners) else None
                if not is_dict(owner):
                    raise Unclear("some content of the page is not connected to the tree")
                made = self._block(owner, page, mcid)
                if made is None:
                    continue
                block = found.setdefault(made.path, made)
                for rect in drawn.get(mcid, []):
                    a = self.layout(page, rect)
                    b = block.box or a
                    block.box = (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))
        return sorted(found.values(), key=lambda b: b.path)

    def span(self, block: Block, page: int) -> tuple[int, int]:
        """The first and last page the block of ``page`` has content on."""
        elem = block.elem
        if elem is None:
            return page, page
        og = elem.objgen
        if og not in self.spans:
            pages: list[int] = []
            todo: list[tuple[Any, Any]] = [(elem, get(elem, "/Pg"))]
            nodes = 0
            seen: set[tuple[int, int]] = set()
            while todo:
                node, at_page = todo.pop()
                nodes += 1
                if nodes > MAX_TREE_NODES:
                    raise ScanLimit("structure tree too large")
                if node.objgen != (0, 0):
                    if node.objgen in seen:
                        continue
                    seen.add(node.objgen)
                own = get(node, "/Pg")
                at_page = own if is_dict(own) else at_page
                for kid in _structtree.kids_of(node):
                    at = at_page
                    if is_dict(kid):
                        if get(kid, "/Type") not in (pikepdf.Name.MCR, pikepdf.Name.OBJR):
                            todo.append((kid, at_page))
                            continue
                        at = get(kid, "/Pg") if is_dict(get(kid, "/Pg")) else at_page
                    if is_dict(at) and at.objgen in self.index:
                        pages.append(self.index[at.objgen])
            if not pages:
                raise Unclear("the pages of the content next to it are not known")
            self.spans[og] = (min(pages), max(pages))
        return self.spans[og]

    def anchor(self, page: int, box: Rect | None) -> Anchor:
        """After the last block that starts above the middle of the picture, or before the first
        block if none does. Held unless every such block is read before every other."""
        if box is None:
            raise Unclear("its place on the page is not known")
        shown = self.layout(page, box)
        middle = (shown[1] + shown[3]) / 2
        last: Block | None = None  # the last block that starts above the middle
        first: Block | None = None  # the first that does not
        for block in self.blocks(page):
            if block.box is None:
                continue
            if block.box[3] > middle:
                last = block
            elif first is None:
                first = block
        if last is None and first is None:
            return self._between_cached(page)
        if last is not None and first is not None and last.path > first.path:
            raise Unclear("the text around it is not read from top to bottom")
        if last is not None:
            if self.span(last, page)[1] > page:
                raise Unclear("the text above it goes on to a later page")
            return Anchor(last, after=True)
        assert first is not None  # noqa: S101
        if self.span(first, page)[0] < page:
            raise Unclear("the text below it starts on an earlier page")
        return Anchor(first, after=False)

    def _between_cached(self, page: int) -> Anchor:
        if page not in self.betweens:
            try:
                self.betweens[page] = self._between(page)
            except Unclear as unclear:
                self.betweens[page] = unclear
        out = self.betweens[page]
        if isinstance(out, Unclear):
            raise out
        return out

    def _between(self, page: int) -> Anchor:
        """For a page with no tagged content: between the pages before and after it."""
        earlier = range(page - 1, -1, -1)
        later = range(page + 1, len(self.pdf.pages))
        before = next(((p, b) for p in earlier if (b := self.blocks(p))), None)
        after = next(((p, b) for p in later if (b := self.blocks(p))), None)
        if before and after and before[1][-1].path > after[1][0].path:
            raise Unclear("the pages around it are not read in page order")
        if before:
            if self.span(before[1][-1], before[0])[1] > page:
                raise Unclear("the text before it goes on to a later page")
            return Anchor(before[1][-1], after=True)
        if after:
            if self.span(after[1][0], after[0])[0] < page:
                raise Unclear("the text after it starts on an earlier page")
            return Anchor(after[1][0], after=False)
        raise Unclear("the document has no tagged content to place it next to")


# -- writing


def shared_content(pdf: pikepdf.Pdf) -> set[int]:
    """Pages whose content stream another page uses too."""
    users: dict[tuple[int, int], set[int]] = {}
    pages: dict[tuple[int, int], int] = {}
    for i, page in enumerate(pdf.pages):
        pages[page.obj.objgen] = pages.get(page.obj.objgen, 0) + 1
        contents = get(page.obj, "/Contents")
        streams = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
        for stream in streams:
            if isinstance(stream, pikepdf.Stream):
                users.setdefault(stream.objgen, set()).add(i)
    out = {i for found in users.values() if len(found) > 1 for i in found}
    out |= {i for i, p in enumerate(pdf.pages) if pages[p.obj.objgen] > 1}
    return out


def can_rewrite(pdf: pikepdf.Pdf, page: int) -> bool:
    try:
        instructions = list(pikepdf.parse_content_stream(pdf.pages[page]))
        data = pikepdf.unparse_content_stream(instructions)
        again = list(pikepdf.parse_content_stream(pdf.make_stream(data)))
    except Exception:
        return False
    return roundtrip_problem(instructions, again) is None


def wrap(pdf: pikepdf.Pdf, page: int, marks: dict[int, Any]) -> None:
    """Put each instruction named in ``marks`` inside its marked content, one by one."""
    end = pikepdf.ContentStreamInstruction([], pikepdf.Operator("EMC"))
    out: list[Any] = []
    for i, instr in enumerate(pikepdf.parse_content_stream(pdf.pages[page])):
        out.extend((marks[i], instr, end) if i in marks else (instr,))
    stream = pdf.make_stream(zlib.compress(pikepdf.unparse_content_stream(out), 9))
    stream["/Filter"] = pikepdf.Name.FlateDecode
    pdf.pages[page].obj["/Contents"] = stream


def artifact_mark() -> Any:
    return pikepdf.ContentStreamInstruction([pikepdf.Name.Artifact], pikepdf.Operator("BMC"))


def figure_mark(mcid: int) -> Any:
    return pikepdf.ContentStreamInstruction(
        [pikepdf.Name.Figure, pikepdf.Dictionary(MCID=mcid)], pikepdf.Operator("BDC")
    )

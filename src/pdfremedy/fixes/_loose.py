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
from dataclasses import dataclass, field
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
from pdfremedy.fixes._figures import read_page
from pdfremedy.fixes._linktext import annotation_rect, number, to_layout_space
from pdfremedy.fixes._tagwrite import name_of, roundtrip_problem
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict, struct_root
from pdfremedy.render import Renderer

MAX_SPOTS = 20_000  # per document
MAX_OPERATORS = MAX_DOCUMENT_OPERATORS  # per document
MAX_DIGEST_BYTES = 512 * 1024 * 1024  # of stream data per document
MAX_DIGEST_NODES = 10_000  # per object
SAME = 1.0  # points: boxes this close are the same place
_SHOW = frozenset({"Tj", "TJ", "'", '"'})
_PAINT = frozenset({"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"})
_END_PATH = _PAINT | {"n"}
_POINTS = {"m": 2, "l": 2, "c": 6, "v": 4, "y": 4, "re": 4}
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
    unread: int = 0
    """Pages that could not be read."""


class _Digest:
    """A hash of what an object holds, following what it refers to."""

    def __init__(self) -> None:
        self.memo: dict[tuple[int, int], str] = {}
        self.bytes = 0

    def of(self, obj: Any) -> str:
        og = getattr(obj, "objgen", (0, 0))
        if og != (0, 0) and og in self.memo:
            return self.memo[og]
        h = hashlib.sha256()
        seen: set[tuple[int, int]] = set()
        nodes = 0

        def walk(x: Any, depth: int) -> None:
            nonlocal nodes
            nodes += 1
            if nodes > MAX_DIGEST_NODES or depth > MAX_DEPTH:
                raise ScanLimit("object too large to compare")
            if not isinstance(x, pikepdf.Object):
                h.update(repr(x).encode())
                return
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

        walk(obj, 0)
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


def _inspect_form(form: Any, resources: Any) -> _Form:
    out = _Form()
    budget = MAX_OPERATORS // 300
    seen: set[tuple[tuple[int, int], bool]] = set()

    def walk(form: Any, resources: Any, covered: bool, depth: int) -> None:
        nonlocal budget
        key = (form.objgen, covered)
        if key in seen:
            return
        seen.add(key)
        if depth > MAX_FORM_DEPTH or get(form, "/StructParents") is not None:
            out.tagged = True
            return
        own = get(form, "/Resources")
        own = own if is_dict(own) else resources
        form.read_bytes()  # a stream that cannot be decoded may parse as empty
        marks: list[bool] = []
        for instr in pikepdf.parse_content_stream(form):
            budget -= 1
            if budget < 0:
                out.tagged = True
                return
            inside = covered or any(marks)
            op = name_of(instr)
            if op in ("BMC", "BDC"):
                operands = list(instr.operands)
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
                    walk(inner, own, inside, depth + 1)
                else:
                    out.paints |= not inside

    try:
        walk(form, resources, False, 1)
    except Exception:
        out.tagged = True
    return out


class _Clip:
    """The box of the clipping path, which is all a shading says about its area. Control
    points count, so the box can be larger than the path, never smaller."""

    def __init__(self) -> None:
        self.box: Rect | None = None
        self._points: list[tuple[float, float]] = []
        self._pending = False

    def see(self, op: str, instr: Any, ctm: Matrix) -> None:
        if op in _POINTS:
            values = [number(v) for v in instr.operands]
            nums = [v for v in values if v is not None]
            if len(nums) != _POINTS[op] or len(values) != len(nums):
                raise ValueError("unreadable path")
            if op == "re":
                x, y, w, h = nums
                nums = [x, y, x + w, y, x + w, y + h, x, y + h]
            a, b, c, d, e, f = ctm
            for x, y in zip(nums[::2], nums[1::2], strict=True):
                self._points.append((a * x + c * y + e, b * x + d * y + f))
        elif op in ("W", "W*"):
            self._pending = True
        elif op in _END_PATH:
            if self._pending and self._points:
                xs, ys = [p[0] for p in self._points], [p[1] for p in self._points]
                new = (min(xs), min(ys), max(xs), max(ys))
                old = self.box or new
                self.box = (
                    max(old[0], new[0]),
                    max(old[1], new[1]),
                    min(old[2], new[2]),
                    min(old[3], new[3]),
                )
            self._points, self._pending = [], False


def _matrix(operands: list[Any]) -> Matrix | None:
    values = [number(v) for v in operands]
    if len(values) != 6 or any(v is None for v in values):
        return None
    a, b, c, d, e, f = (float(v) for v in values if v is not None)
    return (a, b, c, d, e, f)


class _Finder:
    def __init__(self) -> None:
        self.digest = _Digest()
        self.forms: dict[tuple[int, int], _Form] = {}
        self.form_counts: dict[tuple[int, int], Counts] = {}
        self.budget = MAX_OPERATORS
        self.total = 0
        self.groups: dict[tuple[Any, ...], list[tuple[Spot, str]]] = {}
        self.found = Found()

    def page(self, index: int, page: pikepdf.Page) -> None:
        resources = inherited(page.obj, "/Resources")
        ctm = IDENTITY
        clip = _Clip()
        stack: list[tuple[Matrix, Rect | None]] = []
        marks: list[bool] = []
        in_text = False
        ordinal = 0
        for at, instr in enumerate(pikepdf.parse_content_stream(page)):
            self.budget -= 1
            if self.budget < 0:
                raise ScanLimit("too many operators")
            op = name_of(instr)
            if op in _POINTS or op in ("W", "W*") or op in _END_PATH:
                clip.see(op, instr, ctm)
            elif op == "q":
                stack.append((ctm, clip.box))
            elif op == "Q":
                if stack:
                    ctm, clip.box = stack.pop()
            elif op == "cm":
                m = _matrix(list(instr.operands))
                if m is None:
                    raise ValueError("unreadable matrix")
                ctm = multiply(m, ctm)
            elif op in ("BMC", "BDC"):
                marks.append(mark_kind(instr, resources) == "covered")
            elif op == "EMC":
                if marks:
                    marks.pop()
            elif op in ("BT", "ET"):
                in_text = op == "BT"
            elif op in ("Do", "EI", "sh"):
                ordinal += 1
                if not any(marks) and not in_text:
                    self.item(index, ordinal, at, instr, op, resources, ctm, clip.box)

    def item(
        self,
        page: int,
        ordinal: int,
        at: int,
        instr: Any,
        op: str,
        resources: Any,
        ctm: Matrix,
        clip: Rect | None,
    ) -> None:
        counts = Counts()
        artifacts = False
        box: Rect | None = None
        if op == "EI":
            data = pikepdf.unparse_content_stream([instr])
            digest = hashlib.sha256(data).hexdigest()
            counts.images = 1
            box = xobject_box(pikepdf.Dictionary(Subtype=pikepdf.Name.Image), ctm)
        elif op == "sh":
            shading = get(get(resources, "/Shading"), str(instr.operands[0]))
            if shading is None:
                return
            digest = self.digest.of(shading)
            counts.shadings = 1
            box = clip if clip and clip[2] > clip[0] and clip[3] > clip[1] else None
        else:
            obj = get(get(resources, "/XObject"), str(instr.operands[0]))
            if not isinstance(obj, pikepdf.Stream) or get(obj, "/StructParent") is not None:
                return
            kind = get(obj, "/Subtype")
            if kind == pikepdf.Name.Image:
                counts.images = 1
            elif kind == pikepdf.Name.Form:
                form = self.forms.get(obj.objgen)
                if form is None:
                    form = self.forms[obj.objgen] = _inspect_form(obj, resources)
                if form.tagged or not (form.paints or form.text):
                    return
                if form.text:
                    self.found.with_text += 1
                    return
                artifacts = form.artifacts
                inner = get(obj, "/Resources")
                counts.in_forms = count_form(
                    obj,
                    inner if is_dict(inner) else resources,
                    frozenset({obj.objgen}),
                    1,
                    Budget(),
                    self.form_counts,
                ).total
            else:
                return
            digest = self.digest.of(obj)
            box = xobject_box(obj, ctm)
        self.total += 1
        if self.total > MAX_SPOTS:
            raise ScanLimit("too many pictures")
        spot = Spot(page, ordinal, at, box, counts, artifacts)
        if box is None or op == "sh":  # a shading looks as its clipping path cuts it
            key: tuple[Any, ...] = (digest, page, ordinal)
        else:
            key = (digest, round((box[2] - box[0]) * 2), round((box[3] - box[1]) * 2))
        self.groups.setdefault(key, []).append((spot, digest))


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
            finder.page(index, page)
        except ScanLimit:
            raise
        except Exception:
            finder.found.unread += 1
    for group in finder.groups.values():
        spots = [s for s, _ in group]
        where = [
            [s.page, s.ordinal, None if s.box is None else [round(v, 1) for v in s.box]]
            for s in spots
        ]
        data = json.dumps(["loose", group[0][1], where]).encode()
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
        self.cache: dict[int, list[Block]] = {}
        self.spans: dict[tuple[int, int], tuple[int, int]] = {}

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
            path.append(kid_at(parent, elem))
            if _structtree.element_role(elem, self.roles) not in _GROUPING:
                return Block(parent, tuple(path), elem)
        path.append(self._content_at(owner, page, mcid))
        return Block(owner, tuple(path), None)

    def _content_at(self, owner: Any, page: int, mcid: int) -> int:
        for i, kid in enumerate(_structtree.kids_of(owner)):
            where = get(owner, "/Pg")
            number: Any = kid
            if is_dict(kid):
                if get(kid, "/Type") != pikepdf.Name.MCR:
                    continue
                where = get(kid, "/Pg") if is_dict(get(kid, "/Pg")) else where
                number = get(kid, "/MCID")
            here = is_dict(where) and self.index.get(where.objgen) == page
            if here and _structtree.plain_int(number) == mcid:
                return i
        raise Unclear("the structure tree is damaged")

    def blocks(self, page: int) -> list[Block]:
        """The blocks with marked content on the page, in reading order."""
        if page in self.cache:
            return self.cache[page]
        obj = self.pdf.pages[page].obj
        try:
            read = read_page(self.pdf.pages[page])
        except Exception:
            raise Unclear("the page could not be read") from None
        found: dict[tuple[int, ...], Block] = {}
        if read.marks:
            if not self.renderer.safe(page):
                raise Unclear("the page is too large to lay out")
            key = _structtree.plain_int(get(obj, "/StructParents"))
            array = None if key is None else self.entries.get(key)
            if not isinstance(array, pikepdf.Array):
                raise Unclear("the page has no marked-content list in the /ParentTree")
            drawn = self.renderer.boxes(page)
            for mcid in read.marks:
                owner: Any = array[mcid] if mcid < len(array) else None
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
        out = sorted(found.values(), key=lambda b: b.path)
        self.cache[page] = out
        return out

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
        blocks = [b for b in self.blocks(page) if b.box is not None]
        if not blocks:
            return self._between(page)
        higher = [b for b in blocks if b.box is not None and b.box[3] > middle]
        lower = [b for b in blocks if b not in higher]
        if higher and lower and higher[-1].path > lower[0].path:
            raise Unclear("the text around it is not read from top to bottom")
        if higher:
            if self.span(higher[-1], page)[1] > page:
                raise Unclear("the text above it goes on to a later page")
            return Anchor(higher[-1], after=True)
        if self.span(lower[0], page)[0] < page:
            raise Unclear("the text below it starts on an earlier page")
        return Anchor(lower[0], after=False)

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


def kid_at(parent: Any, elem: Any) -> int:
    og = elem.objgen
    for i, kid in enumerate(_structtree.kids_of(parent)):
        if is_dict(kid) and kid.objgen == og:
            return i
    raise Unclear("the structure tree is damaged")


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

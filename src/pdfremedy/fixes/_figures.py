"""The /Figure elements of the structure tree and the marked content they hold.

``review`` and ``--answers`` use the same code, so the fingerprint a person answered is the one
that is looked up again. PDFs are untrusted: every walk has a visited set and a cap.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.fixes._bounds import Bounds
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._structtree import element_role, kids_of, plain_int, role_map
from pdfremedy.fixes._tagwrite import name_of
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict, struct_root

Rect = tuple[float, float, float, float]

_SHOW = frozenset({"Tj", "TJ", "'", '"'})
_LINKS = frozenset({"/Link", "/Reference", "/Annot"})
MAX_FORMS = 500  # reachable from one form; more counts as unreadable
MAX_FORM_OPERATORS = 2_000_000


@dataclass
class Marks:
    """Where one MCID of a page is in its content stream."""

    opens: list[int] = field(default_factory=lambda: [])
    """Positions of the BDC instructions that open it."""
    nested: bool = False
    """It encloses another MCID, or another MCID encloses it."""
    digest: Any = field(default_factory=hashlib.sha256)
    has_text: bool = False
    """It shows text, itself or in a form it draws."""
    hides_tags: bool = False
    """It draws a form that holds tagged content, or that cannot be read."""


@dataclass
class PageContent:
    instructions: list[Any]
    marks: dict[int, Marks]


def _mcid(operands: list[Any], resources: Any) -> int | None:
    if len(operands) != 2:
        return None
    props = operands[1]
    if isinstance(props, pikepdf.Name):
        props = get(get(resources, "/Properties"), str(props))
    value = plain_int(get(props, "/MCID"))
    return value if value is not None and value >= 0 else None


def _tagged_object(obj: Any) -> bool:
    return get(obj, "/StructParent") is not None or get(obj, "/StructParents") is not None


def _inspect_drawn(obj: Any, resources: Any) -> tuple[bool, bool]:
    """(holds tagged content or cannot be read, shows text) for an XObject drawn by ``Do``,
    following the forms it draws. Each form is read once, so a cycle ends."""
    if not isinstance(obj, pikepdf.Stream):
        return True, False
    todo: list[tuple[Any, Any]] = [(obj, resources)]
    seen: set[tuple[int, int]] = set()
    budget = MAX_FORM_OPERATORS
    text = False
    while todo:
        form, outer = todo.pop()
        if form.objgen in seen:
            continue
        seen.add(form.objgen)
        if len(seen) > MAX_FORMS or _tagged_object(form):
            return True, text
        if get(form, "/Subtype") != pikepdf.Name.Form:
            continue
        own = get(form, "/Resources")
        own = own if is_dict(own) else outer
        try:
            form.read_bytes()  # a stream that cannot be decoded may parse as empty
            instructions: list[Any] = list(pikepdf.parse_content_stream(form))
        except Exception:
            return True, text
        budget -= len(instructions)
        if budget < 0:
            return True, text
        for instr in instructions:
            op = name_of(instr)
            if op in _SHOW:
                text = True
            elif op == "BDC" and _mcid(list(instr.operands), own) is not None:
                return True, text
            elif op == "Do":
                inner = get(get(own, "/XObject"), str(instr.operands[0]))
                if not isinstance(inner, pikepdf.Stream):
                    return True, text
                todo.append((inner, own))
    return False, text


def read_page(page: pikepdf.Page) -> PageContent:
    """The page's instructions and, for each MCID, its place and a digest of what it draws."""
    instructions: list[Any] = list(pikepdf.parse_content_stream(page))
    resources = inherited(page.obj, "/Resources")
    marks: dict[int, Marks] = {}
    stack: list[int | None] = []
    drawn: dict[str, tuple[bool, bool]] = {}
    for i, instr in enumerate(instructions):
        op = name_of(instr)
        if op in ("BDC", "BMC"):
            mcid = _mcid(list(instr.operands), resources) if op == "BDC" else None
            if mcid is not None:
                found = marks.setdefault(mcid, Marks())
                found.opens.append(i)
                outer = [m for m in stack if m is not None]
                if outer:
                    found.nested = True
                    for m in outer:
                        marks[m].nested = True
            stack.append(mcid)
        elif op == "EMC":
            if stack:
                stack.pop()
        else:
            around = [m for m in stack if m is not None]
            if not around:
                continue
            marks[around[-1]].digest.update(pikepdf.unparse_content_stream([instr]) + b"\n")
            hides, text = False, op in _SHOW
            if op == "Do":
                name = str(instr.operands[0]) if instr.operands else ""
                if name not in drawn:
                    obj = get(get(resources, "/XObject"), name)
                    drawn[name] = _inspect_drawn(obj, resources)
                hides, text = drawn[name]
            for m in around:
                marks[m].hides_tags |= hides
                marks[m].has_text |= text
    return PageContent(instructions, marks)


@dataclass
class Figure:
    elem: Any
    parent: Any
    path: tuple[int, ...]
    described: bool
    """It has a non-empty /Alt or /ActualText."""
    content: list[tuple[int, int]] = field(default_factory=lambda: [])
    """(page index, MCID) of the marked content below it, in tree order."""
    objects: list[tuple[int, Rect]] = field(default_factory=lambda: [])
    """(page index, rectangle) of the annotations below it."""
    pages: list[int] = field(default_factory=lambda: [])
    plain: bool = True
    """Its /K holds only marked content of page streams."""
    unplaced: bool = False
    """Some of its content has no page, or is inside a form XObject."""
    linked: bool = False
    """An element above it is a link, a reference or an annotation."""
    bbox: Rect | None = None
    """The /BBox of its Layout attributes."""
    fingerprint: str = ""


@dataclass
class Tree:
    figures: list[Figure]
    refs: Counter[tuple[int, int]]
    """How often the tree references each (page index, MCID)."""
    repeated: set[tuple[int, int]]
    """Object ids of elements that appear more than once in the tree."""
    pages: dict[int, PageContent | None]
    """Content of the pages that hold figure content; None if it could not be read."""


def _rect(value: Any) -> Rect | None:
    if not isinstance(value, pikepdf.Array) or len(value) != 4:
        return None
    try:
        a, b, c, d = (float(v) for v in value)
    except (TypeError, ValueError):
        return None
    if not all(-1e6 < v < 1e6 for v in (a, b, c, d)):
        return None
    return (min(a, c), min(b, d), max(a, c), max(b, d))


def _layout_bbox(elem: Any) -> Rect | None:
    attrs = get(elem, "/A")
    items = list(attrs) if isinstance(attrs, pikepdf.Array) else [attrs]
    for item in items[:32]:
        if is_dict(item) and get(item, "/O") == pikepdf.Name.Layout:
            found = _rect(get(item, "/BBox"))
            if found is not None:
                return found
    return None


def _has_text(elem: Any) -> bool:
    for key in ("/Alt", "/ActualText"):
        value = get(elem, key)
        # a string that holds only a byte order mark is empty text
        if isinstance(value, pikepdf.String) and bytes(value) not in (
            b"",
            b"\xfe\xff",
            b"\xef\xbb\xbf",
        ):
            return True
    return False


class _Walk:
    def __init__(self, pdf: pikepdf.Pdf) -> None:
        self.index: dict[tuple[int, int], int] = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
        self.tree = Tree([], Counter(), set(), {})
        self.roles: dict[str, str] = {}
        self.seen: set[tuple[int, int]] = set()
        self.nodes = 0

    def page_of(self, obj: Any) -> int | None:
        return self.index.get(obj.objgen) if is_dict(obj) else None

    def visit(
        self,
        elem: Any,
        parent: Any,
        path: tuple[int, ...],
        page: int | None,
        above: list[Figure],
        linked: bool = False,
    ) -> None:
        self.nodes += 1
        if self.nodes > MAX_TREE_NODES or len(path) > MAX_DEPTH * 4:
            raise ScanLimit("structure tree too large or too deep")
        og = elem.objgen
        if og != (0, 0):
            if og in self.seen:
                self.tree.repeated.add(og)
                return
            self.seen.add(og)
        own = self.page_of(get(elem, "/Pg"))
        page = own if own is not None else page
        role = element_role(elem, self.roles)
        if role == "/Figure":
            figure = Figure(
                elem, parent, path, _has_text(elem), bbox=_layout_bbox(elem), linked=linked
            )
            self.tree.figures.append(figure)
            here = figure
            above = [*above, figure]
        else:
            here = None
        for i, item in enumerate(kids_of(elem)):
            mcid = plain_int(item)
            at = page
            if mcid is None and is_dict(item):
                kind = get(item, "/Type")
                if kind == pikepdf.Name.OBJR:
                    if here is not None:
                        here.plain = False
                    target = get(item, "/Obj")
                    where = self.page_of(get(item, "/Pg"))
                    where = where if where is not None else page
                    box = _rect(get(target, "/Rect"))
                    if where is not None and box is not None:
                        for f in above:
                            f.objects.append((where, box))
                            _add_page(f, where)
                    continue
                if kind != pikepdf.Name.MCR:
                    if here is not None:
                        here.plain = False
                    below = linked or role in _LINKS
                    self.visit(item, elem, (*path, i), page, above, below)
                    continue
                mcid = plain_int(get(item, "/MCID"))
                found = self.page_of(get(item, "/Pg"))
                at = found if found is not None else page
                if get(item, "/Stm") is not None:
                    for f in above:
                        f.unplaced = True
                        f.plain = False
                        if at is not None:
                            _add_page(f, at)
                    continue
            if mcid is None or mcid < 0 or at is None:
                for f in above:
                    f.unplaced = True
                    f.plain = False
                continue
            self.tree.refs[(at, mcid)] += 1
            for f in above:
                f.content.append((at, mcid))
                _add_page(f, at)
        if here is not None and not here.pages and own is not None:
            here.pages.append(own)  # /Pg says less than the content: it can name another page


def _add_page(figure: Figure, page: int) -> None:
    if page not in figure.pages:
        figure.pages.append(page)


def _fingerprint(figure: Figure, pages: dict[int, PageContent | None]) -> str:
    content: list[list[Any]] = []
    for page, mcid in figure.content:
        read = pages.get(page)
        marks = None if read is None else read.marks.get(mcid)
        content.append([page, mcid, None if marks is None else marks.digest.hexdigest()])
    data = [
        list(figure.path),
        figure.pages,
        content,
        [[page, list(box)] for page, box in figure.objects],
    ]
    return hashlib.sha256(json.dumps(data).encode()).hexdigest()


def find_figures(pdf: pikepdf.Pdf, bounds: Bounds) -> Tree:
    """Every /Figure element (after the /RoleMap), in tree order, with its fingerprint. Raises
    :class:`ScanLimit` for a tree too big to walk."""
    walk = _Walk(pdf)
    root = struct_root(pdf)
    if root is None:
        return walk.tree
    walk.roles = role_map(root)
    for i, item in enumerate(kids_of(root)):
        if is_dict(item):
            walk.visit(item, root, (i,), None, [])
    tree = walk.tree
    for figure in tree.figures:
        for page, _ in figure.content:
            if page in tree.pages:
                continue
            read: PageContent | None = None
            if bounds.page_problem(page) is None:
                try:
                    read = read_page(pdf.pages[page])
                except Exception:
                    read = None
            tree.pages[page] = read
        figure.fingerprint = _fingerprint(figure, tree.pages)
    return tree

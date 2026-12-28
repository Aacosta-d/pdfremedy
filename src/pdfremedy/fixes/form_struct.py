"""Give every form field its own Form structure element."""

from __future__ import annotations

import hashlib
import heapq
import io
import zlib
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, ClassVar

import pikepdf

from pdfremedy import report as text_report
from pdfremedy.core.model import MAX_PLACES, Context, Note, PassResult
from pdfremedy.fixes import _fieldplace, _mcidtext, _splitmc, _tagwrite
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit, collect_references
from pdfremedy.fixes._fields import find_fields, place_ids
from pdfremedy.fixes._linktext import Rect, annotation_rect
from pdfremedy.fixes._structtree import (
    ParentTreeEditor,
    TreeUnreadable,
    element_role,
    kids_of,
    own_page,
    plain_int,
    read_parent_tree,
    refers_to,
    resolve_role,
)
from pdfremedy.fixes._util import MAX_DEPTH, MCR, OBJR, get, inherited, is_dict, struct_root

MAX_ANNOTS = 200_000  # per document
MAX_CELL_NODES = 10_000
MAX_MCID = 100_000  # a page cut further than this is not believable
MCID_MARGIN = 64  # unused numbers a page may have below the new ones
MAX_FIELDS = 10_000  # per document
MAX_COMPARISONS = 20_000_000  # fields to place times characters on their pages
_FORM = "/Form"
_Edges = list[tuple[float, tuple[int, int]]]
_DESCRIBED = ("/Alt", "/ActualText", "/E")
# where a run of text taken out of a Form becomes a paragraph, not a span
_GROUPING = ("/Document", "/Part", "/Art", "/Sect", "/Div")
# elements taken out of a Form can also go straight into these
_HOLDS_ELEMENTS = (*_GROUPING, "/TD", "/TH", "/LBody")
_ROW_GROUPS = ("/THead", "/TBody", "/TFoot")
# a Form directly inside one of these would break the structure of a table or a list
_NO_FORM = ("/Table", "/TR", "/THead", "/TBody", "/TFoot", "/L", "/LI")
HIDDEN = 2  # annotation flag bit 2
MAX_CHOICES = 8  # texts a person is offered for one field
MAX_TRIED = 32  # nearest texts looked at to find them
MAX_CHOICE_TEXT = 80
# keys of Context.cache
PLACE_ASKS = "form-struct.asks"  # tuple of Ask: the held fields a person can place
PLACED = "form-struct.placed"  # set of the ids of the answers that were applied

SEVERAL_OWNERS = "the text there belongs to more than one element"
OTHER_TEXT = "the page reads other text between its box and its label"
WRONG_ORDER = "it would be read in the wrong order with another field of its line"
NOT_APPLIED = "the answer about where it is read could not be applied"
AGAINST_ANSWER = (
    "the answer about another field of its line puts them in the wrong order; check that answer"
)
# Why a field is held that a person can settle: the page is readable and tagged, but does not
# show which text is the label. Every other reason is about the structure.
ASKABLE = frozenset(
    {
        _fieldplace.SEVERAL_LINES,
        _fieldplace.NO_LINE_TEXT,
        _fieldplace.TOO_FAR,
        _fieldplace.FIELD_BETWEEN,
        _fieldplace.SEVERAL_CAPTIONS,
        _fieldplace.UNCLEAR_CAPTION,
        _fieldplace.ROW_SIDES,
        SEVERAL_OWNERS,
        OTHER_TEXT,
        WRONG_ORDER,
        NOT_APPLIED,
    }
)

ADDED, WRAPPED, REPAIRED = "added", "wrapped", "repaired"
CUT = "cut"
SPLIT, UNWRAPPED, RETAGGED = "split", "unwrapped", "retagged"
REMOVED = "removed"
_DONE = {
    CUT: "Split {n} run(s) of text where a form field stands inside it.",
    ADDED: "Added {n} form field(s) to the structure tree, beside their text on the page.",
    WRAPPED: "Put {n} form field(s) inside a Form element.",
    REPAIRED: "Repaired the structure tree entry of {n} form field(s).",
    SPLIT: "Gave {n} form field(s) that shared a Form element their own one.",
    UNWRAPPED: "Moved text and other content out of {n} Form element(s), in the same order.",
    RETAGGED: "Changed the type of {n} Form element(s) that held no form field.",
    REMOVED: "Removed {n} empty Form element(s), which held nothing.",
}


@dataclass
class _Widget:
    annot: Any
    page: int  # 1-based
    page_obj: Any

    def visible(self) -> bool:
        """False for hidden fields and fields wholly outside the crop box, which need no tag."""
        flags = plain_int(get(self.annot, "/F"))
        if flags is not None and flags & HIDDEN:
            return False
        rect = annotation_rect(self.annot)
        box = _box(inherited(self.page_obj, "/CropBox")) or _box(
            inherited(self.page_obj, "/MediaBox")
        )
        if rect is None or box is None:
            return True
        return rect[0] < box[2] and rect[2] > box[0] and rect[1] < box[3] and rect[3] > box[1]


def _box(raw: Any) -> tuple[float, float, float, float] | None:
    try:
        a, b, c, d = (float(v) for v in raw)
    except Exception:
        return None
    return min(a, c), min(b, d), max(a, c), max(b, d)


_FIELD, _CONTENT, _ELEMENT, _OTHER = "field", "content", "element", "other"


@dataclass(frozen=True)
class Ask:
    """A held field a person can place, for ``review``."""

    id: str
    annot: tuple[int, int]
    choices: tuple[tuple[str, str], ...]
    """(value of the answer, text) in reading order."""


@dataclass
class _Added:
    """A field put into the tree by its place on the page, and how to take it out again."""

    widget: _Widget
    elem: Any  # what its /ParentTree entry names
    container: Any  # what its /K was added to
    key: int
    old_key: Any
    had_page: bool | None  # for an empty Form that was filled: whether it had a /Pg


class _Report:
    def __init__(self) -> None:
        self.done: dict[tuple[int, str], int] = {}
        self.held: dict[tuple[int, str, str], int] = {}  # page 0: the document

    def did(self, page: int, kind: str, count: int = 1) -> None:
        self.done[(page, kind)] = self.done.get((page, kind), 0) + count

    def hold(self, page: int, reason: str, count: int = 1, what: str = "form field") -> None:
        if count:
            key = (page, reason, what)
            self.held[key] = self.held.get(key, 0) + count

    def result(self) -> PassResult:
        order = list(_DONE)
        changes = tuple(
            Note(_DONE[kind].format(n=n), page or None)
            for (page, kind), n in sorted(
                self.done.items(), key=lambda i: (i[0][0], order.index(i[0][1]))
            )
        )
        pending = tuple(
            Note(f"{n} {what}(s) left alone: {reason}.", page or None)
            for (page, reason, what), n in sorted(self.held.items())
        )
        return PassResult(changes, pending)


def _widgets(pdf: pikepdf.Pdf) -> dict[tuple[int, int], _Widget]:
    out: dict[tuple[int, int], _Widget] = {}
    total = 0
    for number, page in enumerate(pdf.pages, start=1):
        annots = get(page.obj, "/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        for annot in annots:
            total += 1
            if total > MAX_ANNOTS:
                return out
            widget = is_dict(annot) and get(annot, "/Subtype") == pikepdf.Name.Widget
            if widget and annot.objgen != (0, 0):
                out.setdefault(annot.objgen, _Widget(annot, number, page.obj))
    return out


def _is_element(item: Any) -> bool:
    return is_dict(item) and get(item, "/Type") not in (OBJR, MCR)


def _objr_target(item: Any) -> tuple[int, int] | None:
    if not is_dict(item) or get(item, "/Type") != OBJR:
        return None
    target = get(item, "/Obj")
    return target.objgen if is_dict(target) else None


class _Tree:
    """The structure elements in reading order, with the parent each was reached from."""

    def __init__(self, root: Any) -> None:
        self.elements: list[tuple[Any, Any]] = []  # (element, parent), in document order
        self.holders: dict[tuple[int, int], list[Any]] = {}  # annotation: elements naming it
        seen: set[tuple[int, int]] = set()
        stack: list[tuple[Any, Any]] = [(k, root) for k in reversed(kids_of(root))]
        nodes = 0
        while stack:
            elem, parent = stack.pop()
            nodes += 1
            if nodes > MAX_TREE_NODES:
                raise ScanLimit("structure tree too large")
            if not _is_element(elem):
                continue
            og = elem.objgen
            if og != (0, 0):
                if og in seen:
                    continue
                seen.add(og)
            self.elements.append((elem, parent))
            kids = kids_of(elem)
            nodes += len(kids)
            for kid in kids:
                target = _objr_target(kid)
                if target is not None:
                    self.holders.setdefault(target, []).append(elem)
            stack.extend((k, elem) for k in reversed(kids))


class FormStructPass:
    """Make every form field sit alone inside a ``Form`` element (7.18.4-1 and 7.18.4-2).

    Only for tagged documents with a ``/ParentTree``, read completely and strictly first. The
    page content, the field data and ``/Tabs`` are never changed. See ADR 0017.
    """

    name: ClassVar[str] = "form-struct"
    rules: ClassVar[tuple[str, ...]] = ("7.18.4-1", "7.18.4-2")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        widgets = _widgets(pdf)
        if not widgets:
            return PassResult()
        report = _Report()
        if len(widgets) > MAX_FIELDS:
            report.hold(0, "the document has too many form fields", len(widgets))
            return report.result()
        try:
            tree_dict, entries, roles = read_parent_tree(root, _FORM)
            tree = _Tree(root)
        except (TreeUnreadable, ScanLimit) as exc:
            report.hold(0, str(exc), len(widgets))
            return report.result()
        state = _State(pdf, root, tree_dict, entries, roles, widgets, report)
        answers = ctx.options.answers
        if answers is not None:
            state.wanted = {a.id: a.after for a in answers.places}
        loose = state.tag_listed(tree)
        if loose:
            state.add_loose(pdf, ctx, loose)
        state.split_forms(tree)
        state.remove_empty_forms()
        state.finish()
        ctx.cache[PLACE_ASKS] = state.asks()
        ctx.cache[PLACED] = state.applied
        return report.result()


def _field_order(root: Any) -> dict[tuple[int, int], int]:
    """For each annotation the tree names, its position in reading order (the first time)."""
    order: dict[tuple[int, int], int] = {}
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [root]
    nodes = 0
    while stack and nodes < MAX_TREE_NODES:
        item = stack.pop()
        nodes += 1
        target = _objr_target(item)
        if target is not None:
            order.setdefault(target, len(order))
            continue
        if not is_dict(item) or (item.objgen != (0, 0) and item.objgen in seen):
            continue
        seen.add(item.objgen)
        stack.extend(reversed(kids_of(item)))
    return order


def _marks(root: Any) -> Iterator[tuple[tuple[int, int] | None, int]]:
    """(page, MCID) for every time the tree points at page content, in reading order."""
    seen: set[tuple[int, int]] = set()
    stack: list[tuple[Any, tuple[int, int] | None]] = [(root, None)]
    nodes = 0
    while stack and nodes < MAX_TREE_NODES:
        item, page = stack.pop()
        nodes += 1
        mcid = plain_int(item)
        if mcid is None and is_dict(item) and get(item, "/Type") == MCR:
            pg = get(item, "/Pg")
            page = pg.objgen if is_dict(pg) and pg.objgen != (0, 0) else page
            mcid = None if get(item, "/Stm") is not None else plain_int(get(item, "/MCID"))
        if mcid is not None:
            yield page, mcid
            continue
        if not is_dict(item) or (item.objgen != (0, 0) and item.objgen in seen):
            continue
        seen.add(item.objgen)
        pg = get(item, "/Pg")
        page = pg.objgen if is_dict(pg) and pg.objgen != (0, 0) else page
        stack.extend((kid, page) for kid in reversed(kids_of(item)))


def _mcid_order(root: Any, page_og: tuple[int, int]) -> dict[int, int]:
    """For each MCID of the page, its position in reading order (the first time)."""
    order: dict[int, int] = {}
    for page, mcid in _marks(root):
        if page == page_og:
            order.setdefault(mcid, len(order))
    return order


def _marked_on(
    item: Any, page_og: tuple[int, int], owner_page: tuple[int, int] | None
) -> int | None:
    """The MCID of the page's content that the kid ``item`` of an element is, if it is one."""
    mcid = plain_int(item)
    if mcid is None and is_dict(item):
        mcid = plain_int(get(item, "/MCID"))
    if mcid is None or not refers_to(item, {mcid}, page_og, owner_page):
        return None
    return mcid


def _col_span(cell: Any) -> int:
    raw = get(cell, "/A")
    for item in list(raw) if isinstance(raw, pikepdf.Array) else [raw]:
        span = plain_int(get(item, "/ColSpan")) if is_dict(item) else None
        if span is not None and span > 1:
            return span
    return 1


def _grid(cells: list[Any]) -> list[tuple[int, int]]:
    """``(first column, column after the last)`` of each cell of a row."""
    out: list[tuple[int, int]] = []
    start = 0
    for cell in cells:
        end = start + _col_span(cell)
        out.append((start, end))
        start = end
    return out


def _listed_marks(elem: Any, page_og: tuple[int, int]) -> Counter[int]:
    """How often the element itself lists each MCID of the page."""
    theirs = own_page(elem)
    found = (_marked_on(item, page_og, theirs) for item in kids_of(elem))
    return Counter(m for m in found if m is not None)


def _only_blank_replacement(elem: Any) -> bool:
    texts = [value for key in _DESCRIBED if (value := get(elem, key)) is not None]
    return bool(texts) and all(isinstance(v, pikepdf.String) and not str(v).strip() for v in texts)


def _content_streams(page_obj: Any) -> list[tuple[int, int]]:
    contents = get(page_obj, "/Contents")
    items = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
    return [c.objgen for c in items if isinstance(c, pikepdf.Stream)]


def _raw_content(page_obj: Any) -> list[bytes]:
    contents = get(page_obj, "/Contents")
    items = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
    return [c.read_raw_bytes() for c in items if isinstance(c, pikepdf.Stream)]


def _page_text(
    pdf: pikepdf.Pdf, source: Path, pages: dict[int, int]
) -> dict[int, _mcidtext.PageGlyphs]:
    """Glyphs of the pages, read from the source file unless an earlier pass rewrote the
    content of one of them: then from the document as it is now, saved once in memory."""
    with pikepdf.open(source) as original:
        same = all(
            _raw_content(original.pages[i].obj) == _raw_content(pdf.pages[i].obj) for i in pages
        )
    if same:
        return _mcidtext.extract(source, pages)
    data = io.BytesIO()
    pdf.save(data, preserve_pdfa=False, fix_metadata_version=False)
    with pikepdf.open(data) as saved:  # saving renumbers the objects
        renumbered = {i: saved.pages[i].obj.objgen[0] for i in pages}
    return _mcidtext.extract(data, renumbered)


class _State(ParentTreeEditor):
    """The tree being edited."""

    def __init__(
        self,
        pdf: pikepdf.Pdf,
        root: Any,
        tree_dict: Any,
        entries: dict[int, Any],
        roles: dict[str, str],
        widgets: dict[tuple[int, int], _Widget],
        report: _Report,
    ) -> None:
        super().__init__(pdf, root, tree_dict, entries)
        self.roles = roles
        self.widgets = widgets
        self.report = report
        self.made: set[tuple[int, int]] = set()  # Form elements made or filled for a field
        self.new_fields: set[tuple[int, int]] = set()  # annotations added to the tree
        self.boxes: dict[tuple[int, int], Rect] = {}
        self.captions: dict[tuple[int, int], _fieldplace.Caption] = {}
        self.places: dict[tuple[int, int], _fieldplace.Place] = {}
        self.stream_pages: Counter[tuple[int, int]] | None = None
        self.reasons: dict[tuple[int, int], str] = {}  # why a field's text was not cut
        self.referenced: dict[tuple[int, int], set[int]] = {}  # page: MCIDs the tree names
        self.frames: dict[int, _mcidtext.PageGlyphs] = {}
        self.texts: dict[int, dict[tuple[int, int], tuple[float, float]]] = {}  # by page
        self.rows: dict[tuple[int, int], list[Any]] = {}  # by table
        # by page, first row of the table and number of columns: for each column the outermost
        # left and right edges of its text, with their rows
        self.edges: dict[tuple[int, tuple[int, int], int], dict[int, tuple[_Edges, _Edges]]] = {}
        self.wanted: dict[str, str] = {}  # answer id: the text to read the field after
        self.applied: set[str] = set()
        self.pinned: set[tuple[int, int]] = set()  # placed by a person
        self.askable: list[_Widget] = []
        self.runs: dict[int, dict[int, list[_mcidtext.Glyph]]] = {}  # by page, after cuts
        self.rank: dict[tuple[int, int], int] = {}  # of the fields of a page, as it is read
        self._ids: dict[tuple[int, int], str] | None = None
        self.page_keys = {
            page.obj.objgen: key
            for page in pdf.pages
            if (key := plain_int(get(page.obj, "/StructParents"))) is not None
        }

    def _new_element(self, kind: str, parent: Any, kids: list[Any], page: Any) -> Any:
        elem = pikepdf.Dictionary(
            Type=pikepdf.Name.StructElem,
            S=pikepdf.Name(kind),
            P=parent,
            K=pikepdf.Array(kids),
        )
        if page is not None:
            elem.Pg = page
        return self.pdf.make_indirect(elem)

    def _point(self, widget: _Widget, elem: Any, old: Any) -> None:
        """Make the widget's /ParentTree entry name ``elem``, if it named ``old`` or nothing."""
        key = plain_int(get(widget.annot, "/StructParent"))
        entry = None if key is None else self.entries.get(key)
        if entry is None or (is_dict(entry) and entry.objgen == old.objgen):
            self._set_widget_entry(widget, elem)

    # ---- a field whose element is not a Form

    def tag_listed(self, tree: _Tree) -> list[_Widget]:
        """Fix the fields the tree already names, and return the visible ones it does not."""
        loose: list[_Widget] = []
        for og, widget in self.widgets.items():
            if not widget.visible():
                continue
            key = plain_int(get(widget.annot, "/StructParent"))
            entry = None if key is None else self.entries.get(key)
            if is_dict(entry) and element_role(entry, self.roles) == _FORM:
                continue
            holders = {h.objgen: h for h in tree.holders.get(og, [])}
            forms = [h for h in holders.values() if element_role(h, self.roles) == _FORM]
            if entry is None and not holders:
                loose.append(widget)
            elif entry is not None and not is_dict(entry):
                self.report.hold(widget.page, "its /ParentTree entry is not a structure element")
            elif len(forms) > 1:
                self.report.hold(widget.page, "several Form elements name it")
            elif forms and forms[0].objgen != (0, 0):
                self._set_widget_entry(widget, forms[0])
                self.report.did(widget.page, REPAIRED)
            elif entry is not None:
                if entry.objgen in holders:
                    self._wrap(widget, holders[entry.objgen])
                else:
                    self.report.hold(widget.page, "its /ParentTree element does not name it")
            elif len(holders) == 1:
                self._wrap(widget, next(iter(holders.values())))
            else:
                self.report.hold(widget.page, "several elements name it")
        return loose

    def _set_widget_entry(self, widget: _Widget, elem: Any) -> None:
        key = plain_int(get(widget.annot, "/StructParent"))
        if key is None or key < 0:
            key = self.new_key()
            widget.annot.StructParent = key
        self.set_entry(key, elem)

    def _wrap(self, widget: _Widget, parent: Any) -> None:
        """A new Form takes the place of the field's /OBJR in ``parent``."""
        role = element_role(parent, self.roles)
        if role is None or parent.objgen == (0, 0):
            self.report.hold(widget.page, "the element that names it cannot hold a Form")
            return
        if role in _NO_FORM:
            self.report.hold(widget.page, f"it is listed directly in a {role[1:]} element")
            return
        items = kids_of(parent)
        at = next(i for i, k in enumerate(items) if _objr_target(k) == widget.annot.objgen)
        elem = self._new_element(_FORM, parent, [items[at]], widget.page_obj)
        items[at] = elem
        parent.K = pikepdf.Array(items)
        self._set_widget_entry(widget, elem)
        self.report.did(widget.page, WRAPPED)

    # ---- a field that is not in the tree

    def add_loose(self, pdf: pikepdf.Pdf, ctx: Context, loose: list[_Widget]) -> None:
        by_page: dict[int, list[_Widget]] = {}
        for widget in loose:
            by_page.setdefault(widget.page - 1, []).append(widget)
        bounds = bounds_of(pdf, ctx)
        readable: dict[int, list[_Widget]] = {}
        for index, group in sorted(by_page.items()):
            problem = bounds.problem([index])
            if problem is None:
                readable[index] = group
            else:
                self.report.hold(index + 1, f"too much content to read ({problem})", len(group))
        pages = {i: group[0].page_obj.objgen[0] for i, group in readable.items()}
        try:
            found = _page_text(pdf, ctx.source, pages)
        except Exception:
            found = {}
        try:
            for page_og, _, mcid in collect_references(pdf):
                self.referenced.setdefault(page_og, set()).add(mcid)
        except ScanLimit as exc:
            self.report.hold(0, str(exc), len(loose))
            return
        added: dict[tuple[int, int], _Added] = {}
        budget = MAX_COMPARISONS
        for index, group in readable.items():
            page = found.get(index)
            budget -= len(group) * len(page.glyphs) if page is not None else 0
            if budget < 0:
                self.report.hold(index + 1, "too much text to compare the fields with", len(group))
            elif page is None:
                self.report.hold(index + 1, "the page text could not be read", len(group))
            else:
                self._add_on_page(group, page, added)
        self._undo_reversals(added)
        for new in added.values():
            self.report.did(new.widget.page, ADDED)

    def _add_on_page(
        self,
        group: list[_Widget],
        page: _mcidtext.PageGlyphs,
        added: dict[tuple[int, int], _Added],
    ) -> None:
        number, page_obj = group[0].page, group[0].page_obj
        key = self.page_keys.get(page_obj.objgen)
        listed = self.entries.get(key) if key is not None else None
        if not isinstance(listed, pikepdf.Array):
            self.report.hold(
                number, "the page has no marked-content list in the /ParentTree", len(group)
            )
            return
        self.frames[number] = page
        boxes: dict[tuple[int, int], Rect] = {}
        placed: list[Rect] = []
        loose = {w.annot.objgen for w in group}
        for og, widget in self.widgets.items():
            if widget.page != number or not widget.visible():
                continue
            rect = annotation_rect(widget.annot)
            if rect is None:
                continue
            box = page.regions([rect])[0]
            if og in loose:
                boxes[og] = box
            else:
                placed.append(box)
        self.boxes.update(boxes)
        self.report.hold(number, "it has no usable area", len(group) - len(boxes))
        glyphs = self._split_text(number, boxes, list(page.glyphs), placed, listed)
        for og in boxes:
            found = self.captions.get(og)
            if found is None:
                continue
            if found.across and glyphs[found.across[0]].mcid == glyphs[found.across[1]].mcid:
                del self.captions[og]
                self.reasons.setdefault(og, "the text of its caption could not be cut")
                continue
            mcid = glyphs[found.anchor].mcid or 0  # a character of a sequence
            self.places[og] = _fieldplace.Place(frozenset((mcid,)), found.after, under=False)
        text = _fieldplace.PageText([g for g in glyphs if not g.artifact])
        for g in text.glyphs:
            if g.mcid is not None:
                self.runs.setdefault(number, {}).setdefault(g.mcid, []).append(g)
        order = _fieldplace.in_reading_order(boxes)
        self.rank.update({og: i for i, og in enumerate(order)})
        ids = self._field_ids() if self.wanted else {}
        answered = {og: ids[og] for og in order if ids.get(og) in self.wanted}
        # a person's answers go first, so that the program places the others around them
        for og, ident in answered.items():
            try:
                added[og] = self._add_answered(self.widgets[og], self.wanted[ident], listed)
            except _fieldplace.Hold:
                self._held(self.widgets[og], NOT_APPLIED)
            else:
                self.pinned.add(og)
                self.applied.add(ident)
        for og in order:
            if og in answered:
                continue
            widget = self.widgets[og]
            try:
                added[og] = self._add(widget, boxes[og], text, placed, listed)
            except _fieldplace.Hold as why:
                self._held(widget, self.reasons.get(og, str(why)))

    def _held(self, widget: _Widget, reason: str) -> None:
        self.report.hold(widget.page, reason)
        if reason in ASKABLE:
            self.askable.append(widget)

    # ---- a place a person chose

    def _field_ids(self) -> dict[tuple[int, int], str]:
        if self._ids is None:
            found = place_ids(find_fields(self.pdf))
            self._ids = {w.annot.objgen: ident for _, w, ident in found}
        return self._ids

    def _slot(self, mcid: int, listed: Any, page_og: tuple[int, int]) -> tuple[Any, list[Any], int]:
        """The element, its kids and the index for a Form right after the marked content
        ``mcid``. Raises :class:`_fieldplace.Hold` if it cannot go there. Changes nothing."""
        owner = self._owner(listed, frozenset((mcid,)))
        theirs = own_page(owner)
        items = kids_of(owner)
        here = [i for i, k in enumerate(items) if refers_to(k, {mcid}, page_og, theirs)]
        if len(here) != 1:
            raise _fieldplace.Hold("the text there is not listed once in its element")
        if _only_blank_replacement(owner):
            owner, items, here = self._beside(owner, items, here)
        self._can_take_a_form(owner)
        return owner, items, here[0] + 1

    def _add_answered(self, widget: _Widget, after: str, listed: Any) -> _Added:
        page_og = widget.page_obj.objgen
        mcid = int(after.partition("-")[0])
        run = self.runs.get(widget.page, {}).get(mcid)
        # the number alone could be that of other text, if the file was tagged in another way
        if not run or _value(mcid, run) != after or mcid not in _mcid_order(self.root, page_og):
            raise _fieldplace.Hold(NOT_APPLIED)
        owner, items, at = self._slot(mcid, listed, page_og)
        at = self._past_new(items, at, widget.annot.objgen)
        new = self._fill_empty(owner, items, at, True, widget)
        return self._insert(owner, items, at, widget) if new is None else new

    def asks(self) -> tuple[Ask, ...]:
        """The questions for the fields that were held and a person can place."""
        by_page: dict[int, list[_Widget]] = {}
        for widget in self.askable:
            by_page.setdefault(widget.page, []).append(widget)
        if not by_page:
            return ()
        orders: dict[tuple[int, int], dict[int, int]] = {}
        for page, mcid in _marks(self.root):
            if page is None:
                continue
            order = orders.setdefault(page, {})
            order.setdefault(mcid, len(order))
        ids = self._field_ids()
        out: list[Ask] = []
        for number, widgets in by_page.items():
            page_og = widgets[0].page_obj.objgen
            key = self.page_keys.get(page_og)
            listed = self.entries.get(key) if key is not None else None
            if not isinstance(listed, pikepdf.Array):
                continue
            order = orders.get(page_og, {})
            runs = self.runs.get(number, {})
            near = _fieldplace.Nearest(runs)
            fits = _Fits(self, listed, page_og)
            for widget in widgets:
                og = widget.annot.objgen
                if og not in ids:
                    continue
                box = self.boxes[og]
                found = (m for m in near.to(box, MAX_TRIED) if m in order and fits(m))
                choices = sorted(islice(found, MAX_CHOICES), key=order.__getitem__)
                if choices:
                    out.append(Ask(ids[og], og, _texts_of(box, {m: runs[m] for m in choices})))
                if len(out) > MAX_PLACES:  # one more than is listed, so that review can say so
                    return tuple(out)
        return tuple(out)

    def _beside(
        self, owner: Any, items: list[Any], here: list[int]
    ) -> tuple[Any, list[Any], list[int]]:
        """Word wraps a blank to write on in an element whose replacement text is a space;
        a field inside it would be hidden, so it goes right beside it."""
        parent = get(owner, "/P")
        siblings = kids_of(parent) if is_dict(parent) else []
        at_parent = [i for i, k in enumerate(siblings) if is_dict(k) and k.objgen == owner.objgen]
        if len(here) != len(items) or len(at_parent) != 1 or parent.objgen == (0, 0):
            raise _fieldplace.Hold("the text beside it has replacement text that would hide it")
        return parent, siblings, at_parent

    # ---- a field inside a run of text

    def _split_text(
        self,
        number: int,
        boxes: dict[tuple[int, int], Rect],
        glyphs: list[_mcidtext.Glyph],
        placed: list[Rect],
        listed: Any,
    ) -> list[_mcidtext.Glyph]:
        """Cut the marked content that has fields inside it, in the page content and in the
        tree, and return the page's characters with the new IDs. Fields that cannot be
        served stay inside, and are reported when they are placed."""
        visible = [g for g in glyphs if not g.artifact]
        cuts: dict[int, set[int]] = {}
        alone: dict[tuple[int, int], Rect] = {}
        runs: dict[int, list[_mcidtext.Glyph]] = {}
        for g in glyphs:
            if g.mcid is not None:
                runs.setdefault(g.mcid, []).append(g)
        text = _fieldplace.PageText(visible)
        for og, box in boxes.items():
            try:
                _fieldplace.locate(box, text, placed)
            except _fieldplace.Alone:
                alone[og] = box
            except _fieldplace.Inside as why:
                for mcid in why.mcids:
                    run = runs.get(mcid, [])
                    try:
                        cut = _fieldplace.cut_point(run, box)
                    except _fieldplace.Hold as no:
                        self.reasons[og] = str(no)
                        continue
                    if 0 < cut < len(run):
                        cuts.setdefault(mcid, set()).add(cut)
            except _fieldplace.Hold:
                continue
        for og, found in _fieldplace.captions(alone, glyphs).items():
            if isinstance(found, _fieldplace.Hold):
                self.reasons[og] = str(found)
                continue
            owner = listed[found.mcid] if found.mcid < len(listed) else None
            if found.after and self._cell_of(owner) is not None:
                # a heading over a column names cells further down, not one next to it
                self.reasons[og] = "the text above it is in a table cell"
                continue
            self.captions[og] = found
            if found.across:
                cuts.setdefault(found.mcid, set()).add(found.cut)
        if not cuts:
            return glyphs
        page = self.pdf.pages[number - 1]
        try:
            instructions = self._content_of(page)
        except _splitmc.Unsplittable as no:
            self._not_cut(dict.fromkeys(cuts, str(no)), boxes, runs)
            return glyphs
        content = _splitmc.PageContent(instructions, inherited(page.obj, "/Resources"))
        page_og = page.obj.objgen
        named = self.referenced.get(page_og, set())
        next_id = max(len(listed), content.next_free, max(named, default=-1) + 1)
        # the /ParentTree array is padded up to the new MCIDs, so one number in the file must
        # not decide its size: only how much marked content the file really has
        room = max(len(listed), content.sequences + len(named)) + MCID_MARGIN
        if next_id > min(room, MAX_MCID):
            reason = "the page numbers its marked content too far apart"
            self._not_cut(dict.fromkeys(cuts, reason), boxes, runs)
            return glyphs
        uses = Counter(_marks(self.root))
        places: dict[tuple[int, int], Counter[int]] = {}
        done: dict[int, list[tuple[int, int]]] = {}
        owners: dict[int, Any] = {}
        failed: dict[int, str] = {}
        for mcid, wanted in sorted(cuts.items()):
            try:
                owner = self._owner(listed, frozenset((mcid,)))
                self._can_take_a_form(owner)
                if any(get(owner, key) is not None for key in _DESCRIBED):
                    raise _fieldplace.Hold("the text beside it has replacement text")
                if owner.objgen not in places:
                    places[owner.objgen] = _listed_marks(owner, page_og)
                if places[owner.objgen][mcid] != 1:
                    raise _fieldplace.Hold("the text there is not listed once in its element")
                if uses[page_og, mcid] != 1:
                    # a second listing would keep pointing at the first part only
                    raise _fieldplace.Hold("its marked content is listed more than once")
                characters = len(runs.get(mcid, ()))
                parts = content.split(mcid, sorted(wanted), characters, next_id)
            except (_fieldplace.Hold, _splitmc.Unsplittable) as no:
                failed[mcid] = str(no)
                continue
            done[mcid] = parts
            owners[mcid] = owner
            next_id += len(parts) - 1
        self._not_cut(failed, boxes, runs)
        if not done or not self._write(page, instructions, content.written()):
            return glyphs
        self._list_parts(listed, done, owners, page_og, next_id)
        for _ in done:
            self.report.did(number, CUT)
        return _splitmc.renumber(glyphs, done)

    def _list_parts(
        self,
        listed: Any,
        done: dict[int, list[tuple[int, int]]],
        owners: dict[int, Any],
        page_og: tuple[int, int],
        next_id: int,
    ) -> None:
        """Put the new parts after the first one in their element and in the /ParentTree."""
        while len(listed) < next_id:
            listed.append(None)
        for mcid, parts in done.items():
            for n, _ in parts[1:]:
                listed[n] = owners[mcid]
        for owner in {o.objgen: o for o in owners.values()}.values():
            theirs = own_page(owner)
            items: list[Any] = []
            for item in kids_of(owner):
                items.append(item)
                mcid = _marked_on(item, page_og, theirs)
                if mcid is None or mcid not in done:
                    continue
                for n, _ in done[mcid][1:]:
                    if plain_int(item) is not None:
                        items.append(n)
                    else:
                        mcr = pikepdf.Dictionary(dict(item.items()))
                        mcr.MCID = n
                        items.append(mcr)
            owner.K = pikepdf.Array(items)

    def _not_cut(
        self,
        failed: dict[int, str],
        boxes: dict[tuple[int, int], Rect],
        by_mcid: dict[int, list[_mcidtext.Glyph]],
    ) -> None:
        """Why the fields under or beside a sequence that was not cut are held."""
        for mcid, reason in failed.items():
            run = [g for g in by_mcid.get(mcid, ()) if not g.artifact]
            low = min((g.cy for g in run), default=0.0) - 1
            high = max((g.cy for g in run), default=0.0) + 1
            for og, box in boxes.items():
                # both tests need a character centre within the field's height
                if (
                    box[1] <= high
                    and box[3] >= low
                    and any(
                        _mcidtext.inside(g, [box])
                        or (g.box is not None and _fieldplace.same_line(g.box, box))
                        for g in run
                    )
                ):
                    self.reasons[og] = reason
        for og, found in self.captions.items():
            if found.across and found.mcid in failed:
                self.reasons[og] = failed[found.mcid]

    def _content_of(self, page: pikepdf.Page) -> list[Any]:
        if self.stream_pages is None:
            self.stream_pages = Counter(
                og for other in self.pdf.pages for og in set(_content_streams(other.obj))
            )
        if any(self.stream_pages[og] > 1 for og in _content_streams(page.obj)):
            raise _splitmc.Unsplittable("its page shares its content with another page")
        try:
            return list(pikepdf.parse_content_stream(page))
        except Exception:
            raise _splitmc.Unsplittable("the page content could not be read") from None

    def _write(self, page: pikepdf.Page, original: list[Any], written: list[Any]) -> bool:
        """Put ``written`` on the page, if it and the original survive being written."""
        try:
            for instructions in (original, written):
                data = pikepdf.unparse_content_stream(instructions)
                again = list(pikepdf.parse_content_stream(self.pdf.make_stream(data)))
                if _tagwrite.roundtrip_problem(instructions, again) is not None:
                    return False
        except Exception:
            return False
        stream = self.pdf.make_stream(zlib.compress(data, 9))
        stream["/Filter"] = pikepdf.Name.FlateDecode
        page.obj["/Contents"] = stream
        return True

    def _owner(self, listed: Any, mcids: frozenset[int]) -> Any:
        owners: dict[tuple[int, int], Any] = {}
        for mcid in sorted(mcids):
            owner: Any = listed[mcid] if mcid < len(listed) else None
            if not is_dict(owner) or owner.objgen == (0, 0):
                raise _fieldplace.Hold("the text there is not in the /ParentTree")
            owners[owner.objgen] = owner
        if len(owners) != 1:
            raise _fieldplace.Hold(SEVERAL_OWNERS)
        return next(iter(owners.values()))

    def _can_take_a_form(self, elem: Any) -> None:
        role = element_role(elem, self.roles)
        if role is None or role == "/Figure" or role in _NO_FORM:
            raise _fieldplace.Hold("the element with the text beside it cannot hold a Form")
        node = elem
        for _ in range(MAX_DEPTH):
            if not is_dict(node):
                return
            if any(get(node, key) is not None for key in _DESCRIBED):
                raise _fieldplace.Hold("the text beside it has replacement text that would hide it")
            node = get(node, "/P")

    def _add(
        self,
        widget: _Widget,
        box: Rect,
        text: _fieldplace.PageText,
        placed: list[Rect],
        listed: Any,
    ) -> _Added:
        og = widget.annot.objgen
        place = self.places.get(og) or _fieldplace.locate(box, text, placed)
        owner = self._owner(listed, place.mcids)
        page_og, mine = widget.page_obj.objgen, set(place.mcids)
        theirs = own_page(owner)
        items = kids_of(owner)
        here = [i for i, k in enumerate(items) if refers_to(k, mine, page_og, theirs)]
        if not here:
            raise _fieldplace.Hold("the text there is not listed in its element")
        if place.under:
            self._reads_with_label(widget, box, text, place.mcids)
        if len(here) != here[-1] - here[0] + 1:
            raise _fieldplace.Hold("the text under it is split by other content")
        if _only_blank_replacement(owner):
            owner, items, here = self._beside(owner, items, here)
        cell = None
        if not place.under and og not in self.places:
            cell = self._empty_cell(widget.page, box, owner, place, text, listed)
        if cell is not None:
            self._can_take_a_form(cell)
            owner, items = cell, kids_of(cell)
            at = len(items)
        else:
            self._can_take_a_form(owner)
            at = here[-1] + 1 if place.after else here[0]
            if place.after:
                at = self._past_new(items, at, og)
        new = self._fill_empty(owner, items, at, place.after or cell is not None, widget)
        if new is None:
            new = self._insert(owner, items, at, widget)
        return new

    def _reads_with_label(
        self, widget: _Widget, box: Rect, text: _fieldplace.PageText, mcids: frozenset[int]
    ) -> None:
        """A field over a drawn box is read where the box is: hold it if the tree reads other
        text between the box and its label."""
        glyphs = text.glyphs
        label = _fieldplace.label_of_mark(box, text.level(box), mcids)
        if label is None:
            return
        order = _mcid_order(self.root, widget.page_obj.objgen)
        ends = [at for m in (*mcids, label) if (at := order.get(m)) is not None]
        if len(ends) != len(mcids) + 1:
            return
        low, high = min(ends), max(ends)
        worded = {g.mcid for g in glyphs if g.mcid is not None and any(map(str.isalnum, g.text))}
        if any(low < order.get(m, low) < high for m in worded - mcids - {label}):
            raise _fieldplace.Hold(OTHER_TEXT)

    def _past_new(self, items: list[Any], at: int, og: tuple[int, int]) -> int:
        """The place after the fields already put at ``at``, but before one that a person put
        there and that is read later than this one."""
        while at < len(items) and self._is_new(items[at]):
            fields = [_objr_target(items[at])]
            if fields == [None]:
                fields = [_objr_target(k) for k in kids_of(items[at])]
            if any(f in self.pinned and self.rank[f] > self.rank[og] for f in fields if f):
                break
            at += 1
        return at

    def _is_new(self, item: Any) -> bool:
        target = _objr_target(item)
        if target is not None:
            return target in self.new_fields
        return is_dict(item) and item.objgen in self.made

    def _is_empty_form(self, item: Any) -> bool:
        return (
            _is_element(item)
            and item.objgen != (0, 0)
            and element_role(item, self.roles) == _FORM
            and not kids_of(item)
            and not any(get(item, key) is not None for key in _DESCRIBED)
        )

    def _objr(self, widget: _Widget) -> pikepdf.Dictionary:
        return pikepdf.Dictionary(Type=pikepdf.Name.OBJR, Obj=widget.annot, Pg=widget.page_obj)

    def _fill_empty(
        self, owner: Any, items: list[Any], at: int, after: bool, widget: _Widget
    ) -> _Added | None:
        """An empty Form element exactly at the place takes the field."""
        if element_role(owner, self.roles) == _FORM:
            return None
        near = at if after else at - 1
        found = items[near] if 0 <= near < len(items) else None
        if found is None and items:  # the place is at the edge of the element
            parent = get(owner, "/P")
            siblings = kids_of(parent) if is_dict(parent) else []
            mine = [i for i, k in enumerate(siblings) if is_dict(k) and k.objgen == owner.objgen]
            if len(mine) == 1:
                i = mine[0] + (1 if after else -1)
                found = siblings[i] if 0 <= i < len(siblings) else None
        if found is None or not self._is_empty_form(found):
            return None
        had_page = get(found, "/Pg") is not None
        found.K = pikepdf.Array([self._objr(widget)])
        found.Pg = widget.page_obj
        self.made.add(found.objgen)
        return self._record(widget, found, found, had_page=had_page)

    def _insert(self, owner: Any, items: list[Any], at: int, widget: _Widget) -> _Added:
        objr = self._objr(widget)
        if element_role(owner, self.roles) == _FORM:  # split_forms gives it its own later
            elem, item = owner, objr
        else:
            elem = item = self._new_element(_FORM, owner, [objr], widget.page_obj)
            self.made.add(elem.objgen)
        items.insert(at, item)
        owner.K = pikepdf.Array(items)
        return self._record(widget, elem, owner)

    def _record(
        self, widget: _Widget, elem: Any, container: Any, *, had_page: bool | None = None
    ) -> _Added:
        old = get(widget.annot, "/StructParent")
        key = self.new_key()
        widget.annot.StructParent = key
        self.set_entry(key, elem)
        self.new_fields.add(widget.annot.objgen)
        return _Added(widget, elem, container, key, old, had_page)

    def _empty_cell(
        self,
        number: int,
        box: Rect,
        owner: Any,
        place: _fieldplace.Place,
        text: _fieldplace.PageText,
        listed: Any,
    ) -> Any:
        """The one cell with no content between the text and the field, if the text is in a
        table cell and the other rows show that the field is in that cell's column, not in the
        text's. None if it stays with the text."""
        cell = self._cell_of(owner)
        if cell is None:
            return None
        row = get(cell, "/P")
        if not is_dict(row) or element_role(row, self.roles) != "/TR":
            return None
        cells = [k for k in kids_of(row) if _is_element(k)]
        order = [c.objgen for c in cells]
        if cell.objgen not in order:
            return None
        at = order.index(cell.objgen)
        start, end = (at + 1, len(cells)) if place.after else (0, at)
        if place.other is not None and place.other < len(listed):
            beyond = self._cell_of(listed[place.other])
            if beyond is not None and beyond.objgen in order[start:end]:
                end = order.index(beyond.objgen)
        empty = [c for c in cells[start:end] if not self._has_content(c)]
        if len(empty) > 1:
            raise _fieldplace.Hold("several empty table cells could be its own")
        if not empty:
            return None
        grid = _grid(cells)
        label, target = grid[at][0], grid[order.index(empty[0].objgen)][0]
        texts = self._cell_texts(number, text.glyphs, listed)
        columns = self._columns(number, row, grid[-1][1], label, texts)
        height = max((g.box[3] - g.box[1] for g in text.of(place.mcids) if g.box), default=0.0)
        own = texts.get(cell.objgen)
        after_empty = [own[0]] if own is not None and label > target else []
        after_empty += [x0 for c, (x0, _) in columns.items() if c > target]
        inside = _fieldplace.in_empty_column(
            box,
            columns.get(target),
            columns.get(label),
            next_left=min(after_empty, default=None),
            last=grid[order.index(empty[0].objgen)][1] == grid[-1][1],
            label_first=label < target,
            tolerance=height,
        )
        return empty[0] if inside else None

    def _cell_texts(
        self, number: int, glyphs: Sequence[_mcidtext.Glyph], listed: Any
    ) -> dict[tuple[int, int], tuple[float, float]]:
        """For each table cell with text on the page: its left and right edge."""
        if number not in self.texts:
            out: dict[tuple[int, int], tuple[float, float]] = {}
            cells: dict[int, Any] = {}
            for g in glyphs:
                if g.mcid is None or g.box is None or g.blank:
                    continue
                if g.mcid not in cells:
                    owner = listed[g.mcid] if g.mcid < len(listed) else None
                    cells[g.mcid] = self._cell_of(owner)
                cell = cells[g.mcid]
                if cell is not None:
                    x0, x1 = out.get(cell.objgen, (g.box[0], g.box[2]))
                    out[cell.objgen] = (min(x0, g.box[0]), max(x1, g.box[2]))
            self.texts[number] = out
        return self.texts[number]

    def _columns(
        self,
        number: int,
        row: Any,
        width: int,
        label: int,
        texts: dict[tuple[int, int], tuple[float, float]],
    ) -> dict[int, tuple[float, float]]:
        """The left and right edge of the text in each column of the table of ``row``, from
        the rows with as many columns. The text of ``row`` itself does not count for the
        column ``label``."""
        rows = self._rows(row)
        key = (number, rows[0].objgen if rows else row.objgen, width)
        if key not in self.edges:
            found: dict[int, dict[tuple[int, int], tuple[float, float]]] = {}
            for other in rows:
                cells = [k for k in kids_of(other) if _is_element(k)]
                grid = _grid(cells)
                if not grid or grid[-1][1] != width:
                    continue
                for cell, (start, end) in zip(cells, grid, strict=True):
                    edges = texts.get(cell.objgen)
                    if edges is not None and end == start + 1:
                        found.setdefault(start, {})[other.objgen] = edges
            # the two outermost on each side: one of them may be the row that does not count
            self.edges[key] = {
                start: (
                    heapq.nsmallest(2, ((x0, og) for og, (x0, _) in by_row.items())),
                    heapq.nlargest(2, ((x1, og) for og, (_, x1) in by_row.items())),
                )
                for start, by_row in found.items()
            }
        out: dict[int, tuple[float, float]] = {}
        for start, (lefts, rights) in self.edges[key].items():
            skip = row.objgen if start == label else None
            left = next((x for x, og in lefts if og != skip), None)
            right = next((x for x, og in rights if og != skip), None)
            if left is not None and right is not None:
                out[start] = (left, right)
        return out

    def _rows(self, row: Any) -> list[Any]:
        """The rows of the table that ``row`` is in, at most ``MAX_CELL_NODES``."""
        table = get(row, "/P")
        if is_dict(table) and element_role(table, self.roles) in _ROW_GROUPS:
            table = get(table, "/P")
        if not is_dict(table) or element_role(table, self.roles) != "/Table":
            return [row]
        if table.objgen not in self.rows:
            found: list[Any] = []
            for item in kids_of(table)[:MAX_CELL_NODES]:
                if not _is_element(item):
                    continue
                grouped = element_role(item, self.roles) in _ROW_GROUPS
                found += kids_of(item)[:MAX_CELL_NODES] if grouped else [item]
                if len(found) > MAX_CELL_NODES:
                    break
            self.rows[table.objgen] = [
                r
                for r in found[:MAX_CELL_NODES]
                if _is_element(r) and element_role(r, self.roles) == "/TR"
            ]
        return self.rows[table.objgen]

    def _cell_of(self, elem: Any) -> Any:
        node = elem
        for _ in range(MAX_DEPTH):
            if not is_dict(node):
                return None
            if element_role(node, self.roles) in ("/TD", "/TH"):
                return node
            node = get(node, "/P")
        return None

    def _has_content(self, cell: Any) -> bool:
        stack, nodes = [cell], 0
        while stack:
            nodes += 1
            if nodes > MAX_CELL_NODES:
                return True
            item = stack.pop()
            if _is_element(item):
                stack.extend(kids_of(item))
            elif _objr_target(item) not in self.widgets:
                return True
        return False

    def _undo_reversals(self, added: dict[tuple[int, int], _Added]) -> None:
        """Take out again the fields that would be read in the wrong order with another field
        of their line. Where a person put a field, it stays."""
        while added:
            order = _field_order(self.root)
            wrong: set[tuple[int, int]] = set()
            blamed: set[tuple[int, int]] = set()  # against a field that a person placed
            for og, new in added.items():
                box = self.boxes[og]
                for other, widget in self.widgets.items():
                    if other == og or widget.page != new.widget.page or other not in order:
                        continue
                    theirs = self.boxes.get(other) or self._box_of(widget)
                    if theirs is None or not _fieldplace.fields_share_line(box, theirs):
                        continue
                    if (box[0] < theirs[0]) != (order[og] < order[other]):
                        wrong.add(og)
                        if other in self.pinned:
                            blamed.add(og)
                        if other in added:
                            wrong.add(other)
            wrong -= self.pinned
            if not wrong:
                return
            for og in wrong:
                self._remove(added.pop(og))
                self._held(self.widgets[og], AGAINST_ANSWER if og in blamed else WRONG_ORDER)

    def _box_of(self, widget: _Widget) -> Rect | None:
        """The box of a field the tree already named, in the layout space of its page."""
        rect = annotation_rect(widget.annot)
        frame = self.frames.get(widget.page)
        return None if rect is None or frame is None else frame.regions([rect])[0]

    def _remove(self, new: _Added) -> None:
        og = new.widget.annot.objgen
        if new.had_page is None:
            new.container.K = pikepdf.Array(
                [
                    k
                    for k in kids_of(new.container)
                    if _objr_target(k) != og
                    and not (
                        new.elem is not new.container and is_dict(k) and k.objgen == new.elem.objgen
                    )
                ]
            )
        else:
            del new.elem["/K"]
            if not new.had_page:
                del new.elem["/Pg"]
        del self.tree[new.key]
        del self.entries[new.key]
        if new.old_key is None:
            del new.widget.annot["/StructParent"]
        else:
            new.widget.annot.StructParent = new.old_key
        self.new_fields.discard(og)

    # ---- empty Form elements

    def remove_empty_forms(self) -> None:
        """Once every field is in the tree, a Form with nothing in it and nothing said about it
        stands for no field, and goes."""
        keys = (plain_int(get(w.annot, "/StructParent")) for w in self.widgets.values())
        if not all(k is not None and is_dict(self.entries.get(k)) for k in keys):
            return
        named: set[tuple[int, int]] = set()  # elements the /ParentTree names
        for entry in self.entries.values():
            values = entry if isinstance(entry, pikepdf.Array) else [entry]
            named.update(v.objgen for v in values if is_dict(v))
        for elem, parent in _Tree(self.root).elements:
            if not self._is_empty_form(elem) or elem.objgen in named:
                continue
            title = get(elem, "/T")
            if title is not None and str(title):
                continue
            if not self._forget_id(elem):
                continue
            left = [k for k in kids_of(parent) if not (is_dict(k) and k.objgen == elem.objgen)]
            parent.K = pikepdf.Array(left)
            self.report.did(0, REMOVED)

    def _forget_id(self, elem: Any) -> bool:
        """Take the element's /ID out of the /IDTree. False if that cannot be done."""
        ident = get(elem, "/ID")
        ids = get(self.root, "/IDTree")
        if ident is None or not is_dict(ids):
            return True
        try:
            tree = pikepdf.NameTree(ids)
            key = str(ident)
            if key in tree:
                if tree[key].objgen != elem.objgen:
                    return True  # the ID belongs to another element
                del tree[key]
        except Exception:
            return False
        return True

    def split_forms(self, tree: _Tree) -> None:
        # children first, so that a parent moves what its Form children became
        for elem, parent in reversed(tree.elements):
            if element_role(elem, self.roles) == _FORM:
                self._split(elem, parent)

    def _split(self, form: Any, parent: Any) -> None:
        """Replace a Form that holds more than one field, or content beside a field, by its
        content in the same order: one Form per field, the runs of marked content in a P or
        Span of their own, and child elements as they are."""
        if _has_role_attribute(form):
            return
        parts = _parts(form)
        fields = [p for p in parts if p[0] == _FIELD]
        if not parts or (len(parts) == 1 and fields):
            return
        widgets = [self.widgets.get(_objr_target(p[1][0]) or (0, 0)) for p in fields]
        page = next((w.page for w in widgets if w), 0)
        reason = self._cannot_split(form, parent, parts, widgets)
        if reason is not None:
            if widgets:
                self.report.hold(page, reason, len(widgets))
            else:
                self.report.hold(page, reason, what="Form element")
            return
        siblings = kids_of(parent)
        at = next(i for i, k in enumerate(siblings) if is_dict(k) and k.objgen == form.objgen)
        if all(p[0] == _ELEMENT for p in parts):  # only other elements: a group of them
            form.S = pikepdf.Name("/Div")
            self.report.did(page, RETAGGED)
            return
        role = None if parent is self.root else element_role(parent, self.roles)
        text_kind = "/P" if parent is self.root or role in _GROUPING else "/Span"
        old_page, old_pg = own_page(form), get(form, "/Pg")
        # the old element goes on holding the first run of content, so that its /A, which
        # gives the area of that text, and its /ID stay with it; with no content, the first field
        keeper = next((i for i, p in enumerate(parts) if p[0] == _CONTENT), None)
        if keeper is None:
            keeper = next(i for i, p in enumerate(parts) if p[0] == _FIELD)
        new: list[Any] = []
        left = iter(widgets)
        for i, (kind, items) in enumerate(parts):
            if kind == _ELEMENT:
                child = items[0]
                child.P = parent
                if old_pg is not None and get(child, "/Pg") is None:
                    child.Pg = old_pg
                new.append(child)
                continue
            widget = next(left) if kind == _FIELD else None
            if i == keeper:
                elem = form
                form.K = pikepdf.Array(items)
                if widget is None:
                    form.S = pikepdf.Name(text_kind)
                else:
                    if get(items[0], "/Pg") is None:
                        form.Pg = widget.page_obj
                    self._point(widget, form, form)
            elif widget is None:
                elem = self._new_element(text_kind, parent, items, old_pg)
                self._move_content(items, old_page, form, elem)
            else:
                elem = self._new_element(_FORM, parent, items, widget.page_obj)
                self._point(widget, elem, form)
            new.append(elem)
        siblings[at : at + 1] = new
        parent.K = pikepdf.Array(siblings)
        if len(parts) == len(fields):
            self.report.did(page, SPLIT, len(fields) - 1)
        else:
            self.report.did(page, UNWRAPPED if fields else RETAGGED)

    def _cannot_split(
        self,
        form: Any,
        parent: Any,
        parts: list[tuple[str, list[Any]]],
        widgets: list[_Widget | None],
    ) -> str | None:
        if any(p[0] == _OTHER for p in parts) or None in widgets:
            return "its Form element holds something that is not a form field or content"
        if form.objgen == (0, 0) or (parent is not self.root and parent.objgen == (0, 0)):
            return "its Form element cannot be referenced"
        if any(get(form, key) is not None for key in _DESCRIBED):
            return "one description covers more than the field"
        siblings = kids_of(parent)
        if sum(is_dict(k) and k.objgen == form.objgen for k in siblings) != 1:
            return "its Form element is listed twice"
        content = [item for kind, items in parts if kind == _CONTENT for item in items]
        if any(get(item, "/Stm") is not None for item in content):
            return "its Form element holds content of a form XObject"
        role = None if parent is self.root else element_role(parent, self.roles)
        inline = parent is not self.root and role not in _HOLDS_ELEMENTS
        if inline and any(p[0] == _ELEMENT for p in parts):
            return "its Form element holds other elements where they cannot be moved"
        new_kinds = ("/P", "/Span", "/Div")
        if any(resolve_role(k, self.roles) != k for k in new_kinds):
            return "the /RoleMap changes what /P, /Span or /Div means"
        return None

    def _move_content(
        self, items: list[Any], old_page: tuple[int, int] | None, old: Any, new: Any
    ) -> None:
        """Point the /ParentTree page lists of these marked-content references at ``new``."""
        for item in items:
            mcid = plain_int(item)
            pg: Any = None
            if mcid is None:
                mcid, pg = plain_int(get(item, "/MCID")), get(item, "/Pg")
            page = pg.objgen if is_dict(pg) else old_page
            key = self.page_keys.get(page) if page is not None else None
            listed = self.entries.get(key) if key is not None else None
            if mcid is None or not isinstance(listed, pikepdf.Array):
                continue
            if 0 <= mcid < len(listed):
                owner = listed[mcid]
                if is_dict(owner) and owner.objgen == old.objgen:
                    listed[mcid] = new


class _Fits:
    """Can a Form go right after this marked content? For many fields of one page, while the
    tree does not change."""

    def __init__(self, state: _State, listed: Any, page_og: tuple[int, int]) -> None:
        self.state, self.listed, self.page_og = state, listed, page_og
        self.known: dict[int, bool] = {}
        self.owners: dict[tuple[int, int], Counter[int | None]] = {}

    def __call__(self, mcid: int) -> bool:
        if mcid not in self.known:
            try:
                self.known[mcid] = self._look(mcid)
            except _fieldplace.Hold:
                self.known[mcid] = False
        return self.known[mcid]

    def _look(self, mcid: int) -> bool:
        owner = self.state._owner(self.listed, frozenset((mcid,)))  # pyright: ignore[reportPrivateUsage]
        if owner.objgen not in self.owners:
            theirs = own_page(owner)
            self.owners[owner.objgen] = Counter(
                _marked_on(k, self.page_og, theirs) for k in kids_of(owner)
            )
        if self.owners[owner.objgen][mcid] != 1:
            return False
        if _only_blank_replacement(owner):
            self.state._slot(mcid, self.listed, self.page_og)  # pyright: ignore[reportPrivateUsage]
        else:
            self.state._can_take_a_form(owner)  # pyright: ignore[reportPrivateUsage]
        return True


def _value(mcid: int, run: Sequence[_mcidtext.Glyph]) -> str:
    """How an answer names this text: its number, and a check that it is the same text."""
    return f"{mcid}-{hashlib.sha256(_fieldplace.words(run).encode()).hexdigest()[:8]}"


def _texts_of(field: Rect, runs: dict[int, list[_mcidtext.Glyph]]) -> tuple[tuple[str, str], ...]:
    """What a person reads for each choice. Two with the same text say where they are."""
    texts: dict[int, str] = {}
    for mcid, run in runs.items():
        text = text_report.clean(_fieldplace.words(run), 10_000, keep=text_report.JOINERS)
        if len(text) > MAX_CHOICE_TEXT:  # both ends: the field may follow the last words
            half = (MAX_CHOICE_TEXT - 5) // 2
            text = f"{text[:half].rstrip()} ... {text[-half:].lstrip()}"
        texts[mcid] = text
    same = Counter(texts.values())
    sides = {m: (t, _fieldplace.side_of(field, runs[m])) for m, t in texts.items() if same[t] > 1}
    alike: dict[tuple[str, str], list[int]] = {}
    for mcid in _fieldplace.Nearest(runs).to(field, len(runs)):
        if mcid in sides:
            alike.setdefault(sides[mcid], []).append(mcid)
    for (text, side), mcids in alike.items():
        for i, mcid in enumerate(mcids, 1):
            count = f", number {i} counting from the field" if len(mcids) > 1 else ""
            texts[mcid] = f"{text} ({side}{count})"
    return tuple((_value(m, runs[m]), t) for m, t in texts.items())


def _parts(form: Any) -> list[tuple[str, list[Any]]]:
    """The kids of a Form as ``(kind, items)``: fields and elements one by one, content in
    runs."""
    parts: list[tuple[str, list[Any]]] = []
    for item in kids_of(form):
        if plain_int(item) is not None or (is_dict(item) and get(item, "/Type") == MCR):
            if parts and parts[-1][0] == _CONTENT:
                parts[-1][1].append(item)
                continue
            kind = _CONTENT
        elif is_dict(item) and get(item, "/Type") == OBJR:
            kind = _FIELD
        elif is_dict(item):
            kind = _ELEMENT
        else:
            kind = _OTHER
        parts.append((kind, [item]))
    return parts


def _has_role_attribute(form: Any) -> bool:
    """A /PrintField attribute with a Role lets a Form hold more than the field."""
    raw = get(form, "/A")
    items = list(raw) if isinstance(raw, pikepdf.Array) else [raw]
    return any(
        get(a, "/O") == pikepdf.Name.PrintField and get(a, "/Role") is not None for a in items
    )

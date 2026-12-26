"""Give every form field its own Form structure element."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._linktext import annotation_rect
from pdfremedy.fixes._structtree import (
    ParentTreeEditor,
    TreeUnreadable,
    element_role,
    kids_of,
    own_page,
    plain_int,
    read_parent_tree,
    resolve_role,
)
from pdfremedy.fixes._util import get, inherited, is_dict, struct_root

MAX_ANNOTS = 200_000  # per document
_FORM = "/Form"
_DESCRIBED = ("/Alt", "/ActualText", "/E")
# where a run of text taken out of a Form becomes a paragraph, not a span
_GROUPING = ("/Document", "/Part", "/Art", "/Sect", "/Div")
# a Form directly inside one of these would break the structure of a table or a list
_NO_FORM = ("/Table", "/TR", "/THead", "/TBody", "/TFoot", "/L", "/LI")
HIDDEN = 2  # annotation flag bit 2

WRAPPED, REPAIRED = "wrapped", "repaired"
SPLIT, UNWRAPPED = "split", "unwrapped"
_DONE = {
    WRAPPED: "Put {n} form field(s) inside a Form element.",
    REPAIRED: "Repaired the structure tree entry of {n} form field(s).",
    SPLIT: "Gave {n} form field(s) that shared a Form element their own one.",
    UNWRAPPED: "Moved text and other content out of {n} Form element(s), in the same order.",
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


class _Report:
    def __init__(self) -> None:
        self.done: dict[tuple[int, str], int] = {}
        self.held: dict[tuple[int, str], int] = {}  # page 0: the document

    def did(self, page: int, kind: str, count: int = 1) -> None:
        self.done[(page, kind)] = self.done.get((page, kind), 0) + count

    def hold(self, page: int, reason: str, count: int = 1) -> None:
        self.held[(page, reason)] = self.held.get((page, reason), 0) + count

    def result(self) -> PassResult:
        order = list(_DONE)
        changes = tuple(
            Note(_DONE[kind].format(n=n), page or None)
            for (page, kind), n in sorted(
                self.done.items(), key=lambda i: (i[0][0], order.index(i[0][1]))
            )
        )
        pending = tuple(
            Note(f"{n} form field(s) left alone: {reason}.", page or None)
            for (page, reason), n in sorted(self.held.items())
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
    return is_dict(item) and get(item, "/Type") not in (pikepdf.Name.OBJR, pikepdf.Name.MCR)


def _objr_target(item: Any) -> tuple[int, int] | None:
    if not is_dict(item) or get(item, "/Type") != pikepdf.Name.OBJR:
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
        try:
            tree_dict, entries, roles = read_parent_tree(root, _FORM)
            tree = _Tree(root)
        except (TreeUnreadable, ScanLimit) as exc:
            report.hold(0, str(exc), len(widgets))
            return report.result()
        state = _State(pdf, root, tree_dict, entries, roles, widgets, report)
        state.tag_listed(tree)
        state.split_forms(tree)
        state.finish()
        return report.result()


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
            elif forms:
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
            self.report.hold(page, reason, max(1, len(widgets)))
            return
        siblings = kids_of(parent)
        at = next(i for i, k in enumerate(siblings) if is_dict(k) and k.objgen == form.objgen)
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
            self.report.did(page, UNWRAPPED)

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
        inline = parent is not self.root and role not in _GROUPING
        if inline and any(p[0] == _ELEMENT for p in parts):
            return "its Form element holds other elements where they cannot be moved"
        if content and any(resolve_role(k, self.roles) != k for k in ("/P", "/Span")):
            return "the /RoleMap changes what /P or /Span means"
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


def _parts(form: Any) -> list[tuple[str, list[Any]]]:
    """The kids of a Form as ``(kind, items)``: fields and elements one by one, content in
    runs."""
    parts: list[tuple[str, list[Any]]] = []
    for item in kids_of(form):
        if plain_int(item) is not None or (
            is_dict(item) and get(item, "/Type") == pikepdf.Name.MCR
        ):
            if parts and parts[-1][0] == _CONTENT:
                parts[-1][1].append(item)
                continue
            kind = _CONTENT
        elif is_dict(item) and get(item, "/Type") == pikepdf.Name.OBJR:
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

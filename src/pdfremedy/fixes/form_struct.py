"""Give every form field its own Form structure element."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._structtree import (
    ParentTreeEditor,
    TreeUnreadable,
    element_role,
    kids_of,
    plain_int,
    read_parent_tree,
)
from pdfremedy.fixes._util import get, is_dict, struct_root

MAX_ANNOTS = 200_000  # per document
_FORM = "/Form"
_DESCRIBED = ("/Alt", "/ActualText", "/E")

SPLIT = "split"
_DONE = {
    SPLIT: "Gave {n} form field(s) that shared a Form element their own one.",
}


@dataclass
class _Widget:
    annot: Any
    page: int  # 1-based
    page_obj: Any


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
        if entry is not None and not (is_dict(entry) and entry.objgen == old.objgen):
            return
        if key is None or key < 0:
            key = self.new_key()
            widget.annot.StructParent = key
        self.set_entry(key, elem)

    def split_forms(self, tree: _Tree) -> None:
        for elem, parent in tree.elements:
            if element_role(elem, self.roles) == _FORM:
                self._split(elem, parent)

    def _split(self, form: Any, parent: Any) -> None:
        if _has_role_attribute(form):
            return
        items = kids_of(form)
        targets = [_objr_target(k) for k in items]
        if len(items) < 2 or any(t not in self.widgets for t in targets):
            return
        widgets = [self.widgets[t] for t in targets if t is not None]
        page = widgets[0].page
        if form.objgen == (0, 0) or (parent is not self.root and parent.objgen == (0, 0)):
            self.report.hold(page, "its Form element cannot be referenced", len(widgets))
            return
        if any(get(form, key) is not None for key in _DESCRIBED):
            self.report.hold(page, "one description covers several fields", len(widgets))
            return
        siblings = kids_of(parent)
        at = [i for i, k in enumerate(siblings) if is_dict(k) and k.objgen == form.objgen]
        if len(at) != 1:
            self.report.hold(page, "its Form element is listed twice", len(widgets))
            return
        new: list[Any] = []
        for objr, widget in zip(items[1:], widgets[1:], strict=True):
            elem = self._new_element(_FORM, parent, [objr], widget.page_obj)
            self._point(widget, elem, form)
            self.report.did(widget.page, SPLIT)
            new.append(elem)
        form.K = pikepdf.Array([items[0]])
        if get(items[0], "/Pg") is None:
            form.Pg = widgets[0].page_obj
        siblings[at[0] + 1 : at[0] + 1] = new
        parent.K = pikepdf.Array(siblings)


def _has_role_attribute(form: Any) -> bool:
    """A /PrintField attribute with a Role lets a Form hold more than the field."""
    raw = get(form, "/A")
    items = list(raw) if isinstance(raw, pikepdf.Array) else [raw]
    return any(
        get(a, "/O") == pikepdf.Name.PrintField and get(a, "/Role") is not None for a in items
    )

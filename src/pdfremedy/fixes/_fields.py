"""The form fields behind the widget annotations of the pages, grouped as veraPDF sees them.

The field of a widget is the widget itself when it has a /T key, else its /Parent; a widget with
neither is not a field. veraPDF reads /TU on that one dictionary only, and does not ask for a
name for a widget that is hidden or outside the crop box (rule 7.18.1-3). PDFs are untrusted:
every walk has a cap and a visited set.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.fixes._linktext import Rect, annotation_rect
from pdfremedy.fixes._structtree import (
    TreeUnreadable,
    element_role,
    is_objr_for,
    kids_of,
    plain_int,
    read_number_tree,
    role_map,
)
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict, struct_root

MAX_ANNOTS = 200_000  # per document
MAX_WIDGETS = 20_000
MAX_NAME_PARTS = MAX_DEPTH
MAX_PART = 200  # characters of one /T
_HIDDEN = 2  # annotation flag bit 2
_PUSH = 1 << 16  # /Ff bit 17
_RADIO = 1 << 15  # /Ff bit 16


@dataclass
class Widget:
    annot: Any
    page: int  # 0-based
    rect: Rect | None
    counted: bool
    """Not hidden and not outside the crop box: veraPDF asks for a name."""


@dataclass
class Field:
    holder: Any
    """The dictionary whose /TU names the field."""
    widgets: list[Widget] = field(default_factory=lambda: [])

    @property
    def counted(self) -> list[Widget]:
        return [w for w in self.widgets if w.counted]


def readable(value: Any) -> str | None:
    """A /TU or /Alt string that has something a person could read, else None."""
    if not isinstance(value, pikepdf.String):
        return None
    try:
        text = str(value)
    except Exception:
        return None
    return text if any(unicodedata.category(c)[0] not in "CZ" for c in text) else None


def _chain(holder: Any) -> list[Any]:
    """The field and its ancestors."""
    out: list[Any] = []
    seen: set[tuple[int, int]] = set()
    node = holder
    while is_dict(node) and len(out) < MAX_NAME_PARTS:
        if node.objgen != (0, 0):
            if node.objgen in seen:
                break
            seen.add(node.objgen)
        out.append(node)
        node = get(node, "/Parent")
    return out


def _inherit(holder: Any, key: str) -> Any:
    for node in _chain(holder):
        value = get(node, key)
        if value is not None:
            return value
    return None


def partial_name(holder: Any) -> str:
    value = get(holder, "/T")
    if not isinstance(value, pikepdf.String):
        return ""
    try:
        return str(value)[:MAX_PART]
    except Exception:
        return ""


def full_name(holder: Any) -> str:
    return ".".join(p for p in (partial_name(n) for n in reversed(_chain(holder))) if p)


def field_type(holder: Any) -> str:
    """``text``, ``checkbox``, ``radio``, ``button``, ``list``, ``signature`` or ``field``."""
    kind = _inherit(holder, "/FT")
    if kind == pikepdf.Name.Btn:
        flags = plain_int(_inherit(holder, "/Ff")) or 0
        return "button" if flags & _PUSH else "radio" if flags & _RADIO else "checkbox"
    names = {"/Tx": "text", "/Ch": "list", "/Sig": "signature"}
    return names.get(str(kind), "field") if isinstance(kind, pikepdf.Name) else "field"


def _crop_box(page: Any) -> Rect | None:
    for key in ("/CropBox", "/MediaBox"):
        box = annotation_rect({"/Rect": inherited(page, key)})
        if box is not None:
            return box
    return None


def _counted(annot: Any, rect: Rect | None, box: Rect | None) -> bool:
    if (plain_int(get(annot, "/F")) or 0) & _HIDDEN:
        return False
    if rect is None or box is None:
        return True
    return not (box[1] >= rect[3] or box[0] >= rect[2] or box[3] <= rect[1] or box[2] <= rect[0])


def find_fields(pdf: pikepdf.Pdf) -> list[Field]:
    """Every field with a widget on a page, in the order of its first widget."""
    fields: dict[tuple[int, int] | int, Field] = {}
    seen: set[tuple[int, int]] = set()
    annots_seen = widgets = 0
    for number, page in enumerate(pdf.pages):
        annots = get(page.obj, "/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        box = _crop_box(page.obj)
        for annot in annots:
            annots_seen += 1
            if annots_seen > MAX_ANNOTS or widgets >= MAX_WIDGETS:
                return list(fields.values())
            if get(annot, "/Subtype") != pikepdf.Name.Widget:
                continue
            if annot.objgen != (0, 0):
                if annot.objgen in seen:
                    continue
                seen.add(annot.objgen)
            holder = annot if get(annot, "/T") is not None else get(annot, "/Parent")
            if not is_dict(holder):
                continue  # not a field
            widgets += 1
            # a direct dictionary cannot be shared between widgets
            key = holder.objgen if holder.objgen != (0, 0) else -widgets
            rect = annotation_rect(annot)
            found = fields.setdefault(key, Field(holder))
            found.widgets.append(Widget(annot, number, rect, _counted(annot, rect, box)))
    return list(fields.values())


class Elements:
    """The structure element that encloses each widget, through the /ParentTree."""

    def __init__(self, pdf: pikepdf.Pdf) -> None:
        root = struct_root(pdf)
        self._entries: dict[int, Any] = {}
        self._roles: dict[str, str] = {}
        tree = get(root, "/ParentTree")
        if tree is not None:
            try:
                self._entries = read_number_tree(tree)
            except TreeUnreadable:
                return
            self._roles = role_map(root)

    def of(self, widget: Widget) -> Any:
        key = plain_int(get(widget.annot, "/StructParent"))
        elem = None if key is None else self._entries.get(key)
        return elem if is_dict(elem) else None

    def alt(self, widget: Widget) -> str | None:
        return readable(get(self.of(widget), "/Alt"))

    def own_form(self, widget: Widget) -> Any:
        """The ``Form`` element that holds this widget and nothing else, or None."""
        elem = self.of(widget)
        if elem is None or element_role(elem, self._roles) != "/Form":
            return None
        kids = kids_of(elem)
        if len(kids) != 1 or not is_objr_for(kids[0], widget.annot.objgen):
            return None
        return elem


def is_named(item: Field, elements: Elements) -> bool:
    """True if veraPDF would find a readable name for every widget it counts."""
    if readable(get(item.holder, "/TU")) is not None:
        return True
    return all(elements.alt(w) is not None for w in item.counted)


def fingerprints(fields: list[Field]) -> list[str]:
    """One id per field, from what neither ``fix`` nor a second ``review`` changes: its name,
    type, and where its widgets are. Fields that are alike in all of that get an index."""
    seen: Counter[str] = Counter()
    out: list[str] = []
    for item in fields:
        places = [
            [w.page, None if w.rect is None else [round(v, 2) for v in w.rect]]
            for w in item.widgets
        ]
        data = json.dumps([full_name(item.holder), field_type(item.holder), places])
        out.append(hashlib.sha256(f"{data}{seen[data]}".encode()).hexdigest())
        seen[data] += 1
    return out


def place_ids(fields: list[Field]) -> list[tuple[Field, Widget, str]]:
    """One id per widget, for the question where it is read: the field's fingerprint, or one
    made from it for each widget of a field with several (radio buttons)."""
    out: list[tuple[Field, Widget, str]] = []
    for item, ident in zip(fields, fingerprints(fields), strict=True):
        for n, widget in enumerate(item.widgets):
            one = ident
            if len(item.widgets) > 1:
                one = hashlib.sha256(f"{ident}:{n}".encode()).hexdigest()
            out.append((item, widget, one))
    return out

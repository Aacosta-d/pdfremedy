"""Put link annotations inside a Link structure element."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _linktext, _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._structtree import (
    ParentTreeEditor,
    TreeUnreadable,
    element_role,
    find_objr_parents,
    is_objr_for,
    own_page,
    plain_int,
    read_parent_tree,
    refers_to,
)
from pdfremedy.fixes._util import get, is_dict, struct_root

MAX_ANNOTS = 200_000  # per document
HIDDEN = 2  # annotation flag bit 2
_LINK = "/Link"

# what a link needed, in the order the notes list them
WRAPPED, ADDED, REPAIRED = "wrapped", "added", "repaired"
_DONE = {
    WRAPPED: "Put {n} link(s) inside a Link element.",
    ADDED: "Added {n} link(s) to the structure tree.",
    REPAIRED: "Repaired the structure tree entry of {n} link(s).",
}


@dataclass
class _Link:
    annot: Any
    page: int  # 1-based
    page_obj: Any
    key: int | None  # /StructParent
    regions: list[_linktext.Rect] | None


class _Report:
    def __init__(self) -> None:
        self.done: dict[tuple[int, str], int] = {}
        self.held: dict[tuple[int, str], int] = {}  # page 0: the document
        self.counts: dict[str, int] = {}

    def did(self, link: _Link, kind: str) -> None:
        self.done[(link.page, kind)] = self.done.get((link.page, kind), 0) + 1
        self.counts[kind] = self.counts.get(kind, 0) + 1

    def hold(self, link: _Link | None, reason: str, count: int = 1) -> None:
        key = (0 if link is None else link.page, reason)
        self.held[key] = self.held.get(key, 0) + count

    def result(self) -> PassResult:
        changes = tuple(
            Note(_DONE[kind].format(n=n), page)
            for (page, kind), n in sorted(self.done.items(), key=_order)
        )
        pending = tuple(
            Note(f"{n} link(s) left alone: {reason}.", page or None)
            for (page, reason), n in sorted(self.held.items())
        )
        return PassResult(changes, pending)


def _order(item: tuple[tuple[int, str], int]) -> tuple[int, int]:
    (page, kind), _ = item
    return page, list(_DONE).index(kind)


def _hidden(annot: Any) -> bool:
    flags = get(annot, "/F")
    return isinstance(flags, int) and not isinstance(flags, bool) and bool(flags & HIDDEN)


class LinkStructPass:
    """Make every link annotation sit inside a ``Link`` structure element (7.18.5-1).

    Only for tagged documents with a ``/ParentTree``, read completely and strictly first: if
    any node is damaged or a cap is reached, nothing is changed. Nothing is ever removed from
    the structure tree. The link's text stays where it is; the new ``Link`` holds only the
    annotation's ``/OBJR``.

    - A link whose ``/ParentTree`` entry is an element that is not a ``Link`` (after
      ``/RoleMap``), such as ``Reference`` in a Word table of contents: a new ``Link`` takes
      the ``/OBJR``'s place in that element and holds it, and the entry points to it.
    - A link with no ``/StructParent``: the text under it is found with pdfminer, with its
      marked-content IDs. If all of it belongs to one element (through the page's entry in
      the ``/ParentTree``), a ``Link`` holding an ``/OBJR`` goes into that element right after
      that marked content (or the ``/OBJR`` goes straight in if the element already is a
      ``Link``), and the annotation gets a new ``/StructParent``. No tagged text under the
      link, text partly tagged or owned by several elements, and pages over the work bounds
      are reported.
    - A ``/StructParent`` with no ``/ParentTree`` entry, where an ``/OBJR`` in the tree points
      at the annotation: the entry is added, then the first case applies.
    """

    name: ClassVar[str] = "link-struct"
    rules: ClassVar[tuple[str, ...]] = ("7.18.5-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        links = self._links(pdf)
        if not links:
            return PassResult()
        report = _Report()
        try:
            tree_dict, entries, roles = read_parent_tree(root, _LINK)
        except TreeUnreadable as exc:
            report.hold(None, str(exc), len(links))
            return report.result()
        state = _State(pdf, root, tree_dict, entries, roles, report)
        self._run(pdf, ctx, links, state)
        return report.result()

    @staticmethod
    def _links(pdf: pikepdf.Pdf) -> list[_Link]:
        out: list[_Link] = []
        seen: set[tuple[int, int]] = set()
        total = 0
        for number, page in enumerate(pdf.pages, start=1):
            annots = get(page.obj, "/Annots")
            if not isinstance(annots, pikepdf.Array):
                continue
            for annot in annots:
                total += 1
                if total > MAX_ANNOTS:
                    return out
                if not is_dict(annot) or get(annot, "/Subtype") != pikepdf.Name.Link:
                    continue
                og = annot.objgen
                if og == (0, 0) or og in seen:
                    continue
                seen.add(og)
                key = plain_int(get(annot, "/StructParent"))
                regions = _linktext.link_regions(annot)
                out.append(_Link(annot, number, page.obj, key, regions))
        return out

    def _run(self, pdf: pikepdf.Pdf, ctx: Context, links: list[_Link], st: _State) -> None:
        text_links: list[_Link] = []
        lost: list[_Link] = []
        for link in links:
            if link.key is None or link.key < 0:
                if not _hidden(link.annot):
                    text_links.append(link)
                continue
            entry = st.entries.get(link.key)
            if entry is None:
                lost.append(link)
            elif is_dict(entry):
                st.wrap(link, entry)
            else:
                st.report.hold(link, "its /ParentTree entry is not a structure element")
        if lost:
            self._repair(lost, st)
        if text_links:
            self._add(pdf, ctx, text_links, st)
        st.finish()

    @staticmethod
    def _repair(lost: list[_Link], st: _State) -> None:
        try:
            parents = find_objr_parents(st.root, {link.annot.objgen for link in lost})
        except ScanLimit:
            st.report.hold(None, "the structure tree is too large to search", len(lost))
            return
        for link in lost:
            parent = parents.get(link.annot.objgen)
            if parent is None or link.key is None or not is_dict(parent):
                st.report.hold(link, "its /StructParent has no /ParentTree entry")
                continue
            if parent.objgen == (0, 0):
                st.report.hold(link, "its /StructParent has no /ParentTree entry")
                continue
            st.set_entry(link.key, parent)
            st.report.did(link, REPAIRED)
            st.wrap(link, parent)

    def _add(self, pdf: pikepdf.Pdf, ctx: Context, links: list[_Link], st: _State) -> None:
        by_page: dict[int, list[_Link]] = {}
        for link in links:
            if link.regions is None:
                st.report.hold(link, "it has no usable area")
            else:
                by_page.setdefault(link.page - 1, []).append(link)
        bounds = bounds_of(pdf, ctx)
        readable: dict[int, list[_Link]] = {}
        for index, group in sorted(by_page.items()):
            problem = bounds.problem([index])
            if problem is not None:
                for link in group:
                    st.report.hold(link, f"too much content to read ({problem})")
            else:
                readable[index] = group
        pages = {i: group[0].page_obj.objgen[0] for i, group in readable.items()}
        try:
            found = _mcidtext.extract(ctx.source, pages)
        except Exception:
            found = {}
        for index, group in readable.items():
            glyphs = found.get(index)
            if glyphs is None:
                for link in group:
                    st.report.hold(link, "the page text could not be read")
                continue
            shown = sorted(
                (g for g in glyphs.glyphs if not g.blank and g.cx == g.cx), key=lambda g: g.cx
            )
            across = [g.cx for g in shown]
            for link in group:
                regions = glyphs.regions(link.regions or [])
                under = [
                    g
                    for x0, y0, x1, y1 in regions
                    for g in shown[bisect_left(across, x0) : bisect_right(across, x1)]
                    if y0 <= g.cy <= y1
                ]
                st.add_by_text(link, {g.mcid for g in under})


class _State(ParentTreeEditor):
    """The tree being edited."""

    def __init__(
        self,
        pdf: pikepdf.Pdf,
        root: Any,
        tree_dict: Any,
        entries: dict[int, Any],
        roles: dict[str, str],
        report: _Report,
    ) -> None:
        super().__init__(pdf, root, tree_dict, entries)
        self.roles = roles
        self.report = report
        self.made: set[tuple[int, int]] = set()  # Link elements created by this run

    # ---- a link whose parent is not a Link

    def wrap(self, link: _Link, parent: Any) -> None:
        role = element_role(parent, self.roles)
        if role == _LINK:
            return
        if role is None:
            self.report.hold(link, "its parent element has no valid type")
            return
        place = self._find_objr(parent, link.annot.objgen)
        if place is None:
            self.report.hold(link, "its parent element has no /OBJR for it")
            return
        objr, index = place
        page = get(objr, "/Pg")
        if not is_dict(page):
            page = get(link.annot, "/P")
        if not is_dict(page):
            page = link.page_obj
        if objr.objgen == (0, 0):
            objr = pikepdf.Dictionary(dict(objr.items()))
        elem = self.pdf.make_indirect(
            pikepdf.Dictionary(
                Type=pikepdf.Name.StructElem,
                S=pikepdf.Name.Link,
                P=parent,
                K=objr,
                Pg=page,
            )
        )
        if index is None:
            parent.K = elem
        else:
            parent.K[index] = elem
        key = link.key
        if key is None:
            return
        self.set_entry(key, elem)
        self.made.add(elem.objgen)
        self.report.did(link, WRAPPED)

    @staticmethod
    def _find_objr(parent: Any, og: tuple[int, int]) -> tuple[Any, int | None] | None:
        kids = get(parent, "/K")
        if is_objr_for(kids, og):
            return kids, None
        if isinstance(kids, pikepdf.Array):
            for i, item in enumerate(kids):
                if is_objr_for(item, og):
                    return item, i
        return None

    # ---- a link that is not in the tree

    def add_by_text(self, link: _Link, mcids: set[int | None]) -> None:
        """``mcids`` are those of the text under the link."""
        if not mcids:
            self.report.hold(link, "no text under it to find its place in the structure")
            return
        if mcids == {None}:
            self.report.hold(link, "the text under it is not tagged")
            return
        if None in mcids:
            self.report.hold(link, "the text under it is only partly tagged")
            return
        sp = plain_int(get(link.page_obj, "/StructParents"))
        per_page = self.entries.get(sp) if sp is not None else None
        if not isinstance(per_page, pikepdf.Array):
            self.report.hold(link, "the page has no marked-content list in the /ParentTree")
            return
        owners: dict[tuple[int, int], Any] = {}
        for mcid in sorted(m for m in mcids if m is not None):
            owner: Any = per_page[mcid] if mcid < len(per_page) else None
            if not is_dict(owner) or owner.objgen == (0, 0):
                self.report.hold(link, "its text is not in the /ParentTree")
                return
            owners.setdefault(owner.objgen, owner)
        if len(owners) != 1:
            self.report.hold(link, "its text belongs to more than one structure element")
            return
        owner = next(iter(owners.values()))
        role = element_role(owner, self.roles)
        if role is None:
            self.report.hold(link, "the element holding its text has no valid type")
            return
        wanted = {m for m in mcids if m is not None}
        self._insert(link, owner, wanted, direct=role == _LINK)

    def _insert(self, link: _Link, owner: Any, mcids: set[int], *, direct: bool) -> None:
        kids = get(owner, "/K")
        if kids is None:
            self.report.hold(link, "the element holding its text has no content")
            return
        items = list(kids) if isinstance(kids, pikepdf.Array) else [kids]
        page_og = link.page_obj.objgen
        owner_page = own_page(owner)
        last = -1
        for i, item in enumerate(items):
            if refers_to(item, mcids, page_og, owner_page):
                last = i
        if last < 0:
            self.report.hold(link, "its marked content was not found in its structure element")
            return
        objr = pikepdf.Dictionary(Type=pikepdf.Name.OBJR, Obj=link.annot, Pg=link.page_obj)
        if direct:
            new: Any = objr
            target = owner
        else:
            new = self.pdf.make_indirect(
                pikepdf.Dictionary(
                    Type=pikepdf.Name.StructElem,
                    S=pikepdf.Name.Link,
                    P=owner,
                    Pg=link.page_obj,
                    K=pikepdf.Array([objr]),
                )
            )
            target = new
        # after earlier insertions of this run, so links keep their order
        at = last + 1
        while at < len(items) and is_dict(items[at]) and items[at].objgen in self.made:
            at += 1
        items.insert(at, new)
        owner.K = pikepdf.Array(items)
        key = self.new_key()
        link.annot.StructParent = key
        self.set_entry(key, target)
        if not direct:
            self.made.add(new.objgen)
        self.report.did(link, ADDED)

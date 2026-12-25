"""Give a cell that is alone in its row, and fills it, the /ColSpan the tags leave out."""

from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._structtree import kids_of, plain_int
from pdfremedy.fixes._util import get, is_dict, struct_root
from pdfremedy.fixes.table_scope import (
    MAX_SPAN,
    STANDARD_ROLES,
    Cell,
    Held,
    Pages,
    Tree,
    decide,
    fails,
    inherited_page,
    page_of,
)

_SPANS = ("/ColSpan", "/RowSpan")
_NO_UNICODE = re.compile(r"\(cid:\d+\)")  # pdfminer's text for a code it cannot name
_Item = tuple[tuple[int, int], int]  # page object, MCID


class _SpanTree(Tree):
    """:class:`table_scope.Tree`, stricter about rows and spans."""

    def cells(self, row: Any, group: int, *, in_head: bool = False) -> list[Cell]:
        for item in kids_of(row):
            self.spend()
            kind = get(item, "/Type")
            if not is_dict(item) or kind in (pikepdf.Name.MCR, pikepdf.Name.OBJR):
                raise Held("a row has content outside its cells")
        return super().cells(row, group, in_head=in_head)

    def span(self, elem: Any, key: str) -> int:
        own, classes = self.sources(elem)
        for source in [*own, *classes]:
            # veraPDF skips attribute streams and looks inside nested arrays; Tree does not
            if isinstance(source, pikepdf.Array) or (
                isinstance(source, pikepdf.Stream) and any(k in source for k in _SPANS)
            ):
                raise Held("a cell has attributes that cannot be read")
        return super().span(elem, key)

    def sources(self, elem: Any) -> tuple[list[Any], list[Any]]:
        """The attribute objects of an element: its own (/A) and those of its classes (/C)."""

        def items(value: Any) -> list[Any]:
            found = list(value) if isinstance(value, pikepdf.Array) else [value]
            self.spend(len(found))
            return found

        classes: list[Any] = []
        for name in items(get(elem, "/C")):
            if isinstance(name, pikepdf.Name):
                classes.extend(items(self.class_entry(name)))
        return items(get(elem, "/A")), classes

    def lone_content(self, cell: Any) -> list[_Item] | None:
        """Where everything under the cell is, as marked content of pages. None if there is
        nothing, or if some of it cannot be looked up there: an object reference, content in
        a form, content with no page."""
        out: list[_Item] = []
        seen: set[tuple[int, int]] = set()
        stack: list[tuple[Any, Any]] = [(cell, inherited_page(cell))]
        while stack:
            elem, page = stack.pop()
            if elem.objgen != (0, 0):
                if elem.objgen in seen:
                    continue
                seen.add(elem.objgen)
            own = get(elem, "/Pg")
            page = own if is_dict(own) else page
            for item in kids_of(elem):
                self.spend()
                mcid, where = plain_int(item), page
                if is_dict(item):
                    if get(item, "/Type") != pikepdf.Name.MCR:
                        if not isinstance(get(item, "/S"), pikepdf.Name):
                            return None  # an /OBJR, or nothing we know
                        stack.append((item, page))
                        continue
                    if get(item, "/Stm") is not None:
                        return None
                    mcid = plain_int(get(item, "/MCID"))
                    pg = get(item, "/Pg")
                    where = pg if is_dict(pg) else page
                if mcid is None or where is None:
                    return None
                out.append((where.objgen, mcid))
        return out or None


def _wide_cells(tree: _SpanTree, rows: list[list[Cell]]) -> tuple[int, list[Cell]]:
    """The width of the table and the lone cells to widen to it. No cells: leave the table.
    What the cells hold is checked apart."""
    reached = [0] * len(rows)  # columns a row gets from row spans above it
    own = [0] * len(rows)
    for r, row in enumerate(rows):
        for cell in row:
            cell.col_span = tree.span(cell.elem, "/ColSpan")
            cell.row_span = tree.span(cell.elem, "/RowSpan")
            if r + cell.row_span > len(rows):
                return 0, []
            tree.spend(cell.row_span)
            own[r] += cell.col_span
            for y in range(r + 1, r + cell.row_span):
                reached[y] += cell.col_span
    lone = [len(row) == 1 and not reached[r] for r, row in enumerate(rows)]
    others = [own[r] + reached[r] for r in range(len(rows)) if not lone[r]]
    widths = set(others)
    if len(widths) != 1 or len(others) < 2 or len(others) * 2 < len(rows):
        return 0, []
    width = widths.pop()
    if not 2 <= width <= MAX_SPAN:
        return 0, []
    cells = [
        row[0]
        for r, row in enumerate(rows)
        if lone[r] and row[0].col_span == 1 and row[0].row_span == 1
    ]
    return width, cells


@dataclass
class _Plan:
    table: Any
    rows: list[list[Cell]]
    cells: list[Cell]  # the lone cells
    width: int
    page: int
    content: list[list[tuple[int, int]]]  # the (page index, MCID) pairs of each lone cell
    fails_75: bool  # once widened


def _without_new_7_5_1(
    pdf: pikepdf.Pdf, ctx: Context, root: Any, plans: list[_Plan]
) -> list[_Plan]:
    """The plans that trade no failure for another. veraPDF does not test 7.5-1 on an
    irregular table, so a widened one has to pass it, or ``table-scope`` has to give it the
    scopes: asked here with the cells widened and nothing written."""
    if not any(p.fails_75 for p in plans):
        return plans
    tree = Tree(root)
    tree.wide = {c.elem.objgen: p.width for p in plans for c in p.cells}
    try:
        accepted = {found.table.objgen for found in decide(pdf, ctx, tree, root)[0]}
    except ScanLimit:
        accepted = set[tuple[int, int]]()
    accepted.discard((0, 0))  # tables that are not separate objects cannot be told apart
    return [p for p in plans if not p.fails_75 or p.table.objgen in accepted]


def _with_col_span(elem: Any, span: int) -> Any:
    """The element's /A with /ColSpan set in its table attributes. Attribute objects and
    arrays may be shared between elements, so they are copied, never edited."""
    old = get(elem, "/A")
    items: list[Any] = list(old) if isinstance(old, pikepdf.Array) else [old]
    tables = [
        i
        for i, item in enumerate(items)
        if isinstance(item, pikepdf.Dictionary) and get(item, "/O") == pikepdf.Name.Table
    ]
    # every object that says ColSpan 1, so that no two disagree; else the first one there is
    chosen = [i for i in tables if "/ColSpan" in items[i]] or tables[:1]
    for i in chosen:
        # a shallow copy: its keys are never turned into text, which not all of them can be
        items[i] = copy.copy(items[i])
        items[i].ColSpan = span
    if not chosen:
        new = pikepdf.Dictionary(O=pikepdf.Name.Table, ColSpan=span)
        items = [new] if old is None else [*items, new]
    if isinstance(old, pikepdf.Array) or len(items) > 1:
        return pikepdf.Array(items)
    return items[0]


def _unproven(pdf: pikepdf.Pdf, ctx: Context, cells: list[list[tuple[int, int]]]) -> list[bool]:
    """For each cell, given as its (page index, MCID) pairs: True unless its text has a
    letter, or all of it is found as page text and is blank. A lone number is a value in one
    column whose empty neighbours are missing from the tags, not a title. Beside text with a
    letter, marked content that shows none (the shading of a row) is accepted."""
    bounds = bounds_of(pdf, ctx)
    pages = sorted({page for items in cells for page, _ in items})
    ask = {i: pdf.pages[i].obj.objgen[0] for i in pages if bounds.problem([i]) is None}
    try:
        found = _mcidtext.extract(ctx.source, ask)
    except Exception:
        found = {}
    texts: dict[tuple[int, int], list[str]] = {}
    for index, page in found.items():
        for glyph in page.glyphs:
            if glyph.mcid is not None:
                texts.setdefault((index, glyph.mcid), []).append(glyph.text)
    out: list[bool] = []
    for items in cells:
        if any(page not in found for page, _ in items):
            out.append(True)
            continue
        text = "".join("".join(texts.get(i, ())) for i in items)
        letters = any(c.isalpha() for c in _NO_UNICODE.sub("", text))
        unseen = any(i not in texts for i in items)
        out.append(not letters and (unseen or bool(text.strip())))
    return out


class TableSpanPass:
    """Widen title and divider rows made of one cell with no /ColSpan (7.2-42, 7.2-43).

    A table is changed only if every other row covers the same N >= 2 columns, there are at
    least two such rows and they are half the table or more, with the lone cells widened to N
    the table is a full grid, and every lone cell holds only marked content of pages whose
    text has a letter or is all blank (a number belongs to one column). The widened table must
    also pass 7.5-1, or be one that ``table-scope`` gives its scopes. Otherwise nothing in it is
    changed. No note is left for a table that stays irregular: veraPDF rejects it, and
    ``table-scope`` reports the ones it cannot work on.
    """

    name: ClassVar[str] = "table-span"
    rules: ClassVar[tuple[str, ...]] = ("7.2-42", "7.2-43")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        tree = _SpanTree(root)
        pages = Pages(pdf, ctx).index
        numbers = {og: n + 1 for og, n in pages.items()}
        plans: list[_Plan] = []
        try:
            used: Counter[tuple[int, int]] = Counter()
            renamed = {name for name, to in tree.roles.items() if name != to}
            if renamed & STANDARD_ROLES:
                return PassResult()
            for table in tree.tables(root):
                try:
                    rows = tree.rows(table.elem)
                    used.update(c.elem.objgen for row in rows for c in row)
                    if table.nested:
                        continue
                    width, cells = _wide_cells(tree, rows)
                    if not cells:
                        continue
                    for cell in cells:
                        if any("/ColSpan" in s for s in tree.sources(cell.elem)[1] if is_dict(s)):
                            raise Held("a lone cell takes its /ColSpan from a class")
                        tree.wide[cell.elem.objgen] = width
                    try:
                        tree.place(rows)  # raises unless the widened table is a full grid
                        fails_75 = fails(tree, rows)
                    finally:
                        tree.wide.clear()
                    every = [c for row in rows for c in row]
                    content: list[list[tuple[int, int]]] = []
                    for cell in cells:
                        items = tree.lone_content(cell.elem)
                        if items is None or any(pg not in pages for pg, _ in items):
                            raise Held("a lone cell holds more than text of a page")
                        content.append([(pages[pg], m) for pg, m in items])
                    page = page_of(numbers, table.elem, every)
                    plans.append(_Plan(table.elem, rows, cells, width, page, content, fails_75))
                except Held:
                    continue
        except ScanLimit:
            return PassResult()  # table-scope reads the same tree and says so
        doubts = iter(_unproven(pdf, ctx, [items for p in plans for items in p.content]))
        kept: list[_Plan] = []
        for plan in plans:
            if any([next(doubts) for _ in plan.content]):
                continue
            if any(c.elem.objgen == (0, 0) or used[c.elem.objgen] > 1 for c in plan.cells):
                continue
            kept.append(plan)
        done: dict[int, list[int]] = {}  # page (0: unknown) to [cells, tables]
        for plan in _without_new_7_5_1(pdf, ctx, root, kept):
            try:  # everything that can fail comes before the first write of a table
                new = [(c.elem, _with_col_span(c.elem, plan.width)) for c in plan.cells]
            except Exception:  # noqa: S112  (attributes pikepdf cannot copy)
                continue
            for elem, value in new:
                elem.A = value
            count = done.setdefault(plan.page, [0, 0])
            count[0] += len(plan.cells)
            count[1] += 1
        return PassResult(
            tuple(
                Note(f"Set /ColSpan on {c} cell(s) that fill a row, in {t} table(s).", page or None)
                for page, (c, t) in sorted(done.items())
            )
        )

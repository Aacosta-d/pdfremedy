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
_Mark = tuple[int, int]  # page index, MCID
_IN_LINE = 5.0  # points two text edges may differ and still be in line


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
    content: list[list[_Mark]]  # where each lone cell is
    others: list[tuple[int, list[_Mark]]]  # column and place of every cell in the other rows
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


@dataclass
class _Shown:
    """The page text of one marked content sequence."""

    letter: bool = False
    box: tuple[float, float, float, float] | None = None  # None: it is all blank


def _shown(glyphs: list[_mcidtext.Glyph]) -> _Shown:
    text = "".join(g.text for g in glyphs)
    boxes = [g.box for g in glyphs if not g.blank and g.box is not None]
    return _Shown(
        any(c.isalpha() for c in _NO_UNICODE.sub("", text)),
        _union(boxes) if boxes else None,
    )


def _union(boxes: list[tuple[float, float, float, float]]) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = zip(*boxes, strict=True)
    return min(x0), min(y0), max(x1), max(y1)


def _not_a_value(cell: list[_Mark], shown: dict[_Mark, _Shown]) -> bool:
    """True if the cell's text has a letter, or all of it is found and blank. A lone number is
    a value in one column whose empty neighbours are missing from the tags, not a title. Beside
    text with a letter, marked content that shows none (the shading of a row) is accepted."""
    found = [shown[m] for m in cell if m in shown]
    if any(s.letter for s in found):
        return True
    return len(found) == len(cell) and not any(s.box for s in found)


def _placed_like_a_title(plan: _Plan, shown: dict[_Mark, _Shown]) -> bool:
    """True if on every page each lone cell with visible text sits where a title can: not the
    next line of a text that wraps in one column, tagged as a row of its own."""
    starts: dict[int, dict[int, float]] = {}  # page to column to where its text starts
    ends: dict[int, float] = {}
    for col, marks in plan.others:
        for mark in marks:
            found = shown.get(mark)
            if found is None or found.box is None:
                continue
            page = mark[0]
            columns = starts.setdefault(page, {})
            columns[col] = min(columns.get(col, found.box[0]), found.box[0])
            ends[page] = max(ends.get(page, found.box[2]), found.box[2])
    for cell in plan.content:
        boxes: dict[int, list[tuple[float, float, float, float]]] = {}
        for mark in cell:
            found = shown.get(mark)
            if found is not None and found.box is not None:
                boxes.setdefault(mark[0], []).append(found.box)
        for page, parts in boxes.items():
            columns = starts.get(page, {})
            if 0 not in columns or len(columns) < 2:
                return False  # the columns cannot be placed
            left, _, right, _ = _union(parts)
            if not _in_place(left, right, columns, ends[page]):
                return False
    return True


def _in_place(left: float, right: float, columns: dict[int, float], end: float) -> bool:
    """For text from ``left`` to ``right``, in a table whose columns start at ``columns`` and
    whose text ends at ``end``."""
    if left <= columns[0] + _IN_LINE:  # where the first column starts, or before it
        return True
    begun = [x for x in columns.values() if x <= left + _IN_LINE]
    if begun:  # wider than the column it starts in
        later = [x for x in columns.values() if x > max(begun) + _IN_LINE]
        if later and right > min(later) + _IN_LINE:
            return True
    if any(col and abs(left - x) <= _IN_LINE for col, x in columns.items()):
        return False  # in line with a later column, however long it happens to be
    return abs((left + right) - (min(columns.values()) + end)) <= 2 * _IN_LINE  # centred


def _doubtful(pdf: pikepdf.Pdf, ctx: Context, plans: list[_Plan]) -> list[bool]:
    """For each plan, True if some lone cell may not be a title or divider: its page cannot be
    read, or what it shows or where it shows it says otherwise."""
    bounds = bounds_of(pdf, ctx)
    pages = sorted({page for p in plans for cell in p.content for page, _ in cell})
    ask = {i: pdf.pages[i].obj.objgen[0] for i in pages if bounds.problem([i]) is None}
    try:
        read = _mcidtext.extract(ctx.source, ask)
    except Exception:
        read = {}
    glyphs: dict[_Mark, list[_mcidtext.Glyph]] = {}
    for index, page in read.items():
        for glyph in page.glyphs:
            if glyph.mcid is not None:
                glyphs.setdefault((index, glyph.mcid), []).append(glyph)
    shown = {mark: _shown(found) for mark, found in glyphs.items()}
    return [
        any(page not in read for cell in p.content for page, _ in cell)
        or not all(_not_a_value(cell, shown) for cell in p.content)
        or not _placed_like_a_title(p, shown)
        for p in plans
    ]


class TableSpanPass:
    """Widen title and divider rows made of one cell with no /ColSpan (7.2-42, 7.2-43).

    A table is changed only if every other row covers the same N >= 2 columns, there are at
    least two such rows and they are half the table or more, with the lone cells widened to N
    the table is a full grid, and every lone cell holds only marked content of pages whose
    text has a letter or is all blank (a number belongs to one column). Visible text must also
    start where the first column does or before, be wider than the column it starts in, or be
    centred on the table (a wrapped line of one column is none of these). The widened table
    must also pass 7.5-1, or be one that ``table-scope`` gives its scopes. Otherwise nothing in
    it is changed. No note is left for a table that stays irregular: veraPDF rejects it, and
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
                    near = {page for marks in content for page, _ in marks}
                    others: list[tuple[int, list[_Mark]]] = []
                    for row in rows:
                        if row and (len(row) > 1 or row[0].col):  # not alone in its row
                            for cell in row:
                                marks = [
                                    (pages[pg], m)
                                    for pg, m in tree.content(cell.elem)
                                    if pg in pages and pages[pg] in near
                                ]
                                others.append((cell.col, marks))
                    page = page_of(numbers, table.elem, every)
                    plans.append(
                        _Plan(table.elem, rows, cells, width, page, content, others, fails_75)
                    )
                except Held:
                    continue
        except ScanLimit:
            return PassResult()  # table-scope reads the same tree and says so
        kept = [
            plan
            for plan, doubt in zip(plans, _doubtful(pdf, ctx, plans), strict=True)
            if not doubt
            and not any(c.elem.objgen == (0, 0) or used[c.elem.objgen] > 1 for c in plan.cells)
        ]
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

"""Give table cells the /ColSpan the tags leave out, when the page shows it."""

from __future__ import annotations

import copy
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._structtree import kids_of, plain_int
from pdfremedy.fixes._table_rules import Unproven, column_spans, read_pages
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
        return self.page_content(cell) or None

    def page_content(self, cell: Any, *, links: bool = False) -> list[_Item] | None:
        """The same, with an empty list for nothing. With ``links``, object references are
        passed over: an annotation draws no text of the page."""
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
                    if links and get(item, "/Type") == pikepdf.Name.OBJR:
                        continue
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
        return out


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
    spans: list[tuple[Cell, int]]  # the cells to widen
    empty: list[tuple[Any, Any]]  # rows with nothing to remove, each with its parent
    page: int
    fails_75: bool  # once changed
    ruled: bool = False  # the spans come from the ruling lines
    rows: list[list[Cell]] = field(default_factory=lambda: [])  # without the empty ones


@dataclass
class _Lone:
    """A plan for lone cells, still to be checked against the page."""

    plan: _Plan
    content: list[list[_Mark]]  # where each lone cell is
    others: list[tuple[int, list[_Mark]]]  # column and place of every cell in the other rows


@dataclass
class _Ruled:
    """A table to try against its ruling lines."""

    table: Any
    rows: list[list[Cell]]
    content: list[list[list[_Mark]]]  # row by row, cell by cell
    empty: list[tuple[Any, Any]]
    page: int


def _without_new_7_5_1(
    pdf: pikepdf.Pdf, ctx: Context, root: Any, plans: list[_Plan]
) -> list[_Plan]:
    """The plans that trade no failure for another. veraPDF does not test 7.5-1 on an
    irregular table, so a widened one has to pass it, or ``table-scope`` has to give it the
    scopes: asked here with the cells widened and nothing written."""
    if not any(p.fails_75 for p in plans):
        return plans
    tree = Tree(root)
    tree.wide = {c.elem.objgen: span for p in plans for c, span in p.spans}
    tree.dropped = {row.objgen for p in plans for row, _ in p.empty}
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


def _placed_like_a_title(plan: _Lone, shown: dict[_Mark, _Shown]) -> bool:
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


def _doubtful(pdf: pikepdf.Pdf, ctx: Context, plans: list[_Lone]) -> list[bool]:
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


def _lone_plan(
    tree: _SpanTree,
    table: Any,
    rows: list[list[Cell]],
    empty: list[tuple[Any, Any]],
    pages: dict[tuple[int, int], int],
    page: int,
) -> _Lone | None:
    """The lone cells of the table widened to its width, if that alone makes it a full grid."""
    width, cells = _wide_cells(tree, rows)
    if not cells:
        return None
    for cell in cells:
        if any("/ColSpan" in s for s in tree.sources(cell.elem)[1] if is_dict(s)):
            raise Held("a lone cell takes its /ColSpan from a class")
        tree.wide[cell.elem.objgen] = width
    try:
        tree.place(rows)  # raises unless the widened table is a full grid
        fails_75 = fails(tree, rows)
    finally:
        tree.wide.clear()
    content: list[list[_Mark]] = []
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
    plan = _Plan(table, [(c, width) for c in cells], empty, page, fails_75, rows=rows)
    return _Lone(plan, content, others)


def _references(pdf: pikepdf.Pdf, wanted: set[tuple[int, int]]) -> Counter[tuple[int, int]]:
    """How often any object of the file refers to each of ``wanted``."""
    found: Counter[tuple[int, int]] = Counter()
    budget = MAX_TREE_NODES * 4
    for obj in pdf.objects:
        stack: list[Any] = [obj]
        while stack:
            node = stack.pop()
            if isinstance(node, pikepdf.Array):
                items: list[Any] = list(node)
            elif is_dict(node):
                items = [node.get(key) for key in node.keys()]  # noqa: SIM118
            else:
                continue
            budget -= len(items)
            if budget < 0:
                raise ScanLimit("too many objects")
            for item in items:
                if not isinstance(item, pikepdf.Object):
                    continue
                if item.objgen == (0, 0):
                    stack.append(item)
                elif item.objgen in wanted:
                    found[item.objgen] += 1
    return found


def _empty_rows(tree: _SpanTree, table: Any) -> list[tuple[Any, Any]]:
    """The rows of the table with nothing in them, each with the element that holds it."""
    out: list[tuple[Any, Any]] = []
    for child in tree.elements(table):
        parents = [(child, table)]
        if tree.role(child) in ("/THead", "/TBody", "/TFoot"):
            parents = [(row, child) for row in tree.elements(child)]
        for row, parent in parents:
            if (
                tree.role(row) == "/TR"
                and row.objgen != (0, 0)
                and not kids_of(row)
                and not any(get(row, key) is not None for key in ("/ID", "/Alt", "/ActualText"))
            ):
                out.append((row, parent))
    return out


def _keeps_empty(tree: _SpanTree, plan: _Plan) -> str | None:
    """Why the empty rows of the table must stay, or None. Without them veraPDF no longer
    sees the table as irregular, so nothing else in it may be doubtful."""
    if not plan.empty:
        return None
    if len(plan.rows) < 2:
        return "fewer than two rows would be left"
    if any(tree.span(c.elem, "/RowSpan") != 1 for row in plan.rows for c in row):
        return "a cell has a /RowSpan that may cover it"
    widened = {c.elem.objgen for c, _ in plan.spans}
    if not plan.ruled and any(
        len(row) == 1
        and row[0].elem.objgen not in widened
        and tree.attributes(row[0].elem, "/ColSpan")
        for row in plan.rows
    ):
        return "a row is one cell with a /ColSpan that nothing shows to be right"
    return None


def _marks(
    tree: _SpanTree, rows: list[list[Cell]], pages: dict[tuple[int, int], int]
) -> list[list[list[_Mark]]]:
    """Where the content of every cell is. Held if some cell cannot be looked up."""
    out: list[list[list[_Mark]]] = []
    for row in rows:
        found: list[list[_Mark]] = []
        for cell in row:
            items = tree.page_content(cell.elem, links=True)
            if items is None or any(pg not in pages for pg, _ in items):
                raise Held("a cell holds more than text of a page")
            found.append([(pages[pg], m) for pg, m in items])
        out.append(found)
    return out


def _is_grid(tree: _SpanTree, rows: list[list[Cell]]) -> bool:
    try:
        tree.place(rows)
    except Held:
        return False
    return True


def _from_rules(
    pdf: pikepdf.Pdf, ctx: Context, tree: _SpanTree, tables: list[_Ruled]
) -> list[_Plan]:
    """The plans for the tables whose ruling lines prove every /ColSpan."""
    wanted = {page for t in tables for row in t.content for cell in row for page, _ in cell}
    read = read_pages(pdf, ctx, wanted) if wanted else {}
    rules = {page: found[0] for page, found in read.items()}
    plans: list[_Plan] = []
    for table in tables:
        try:
            rows: list[list[tuple[int, Rect] | None]] = []
            for marks, cells in zip(table.content, table.rows, strict=True):
                row: list[tuple[int, Rect] | None] = []
                for items, _ in zip(marks, cells, strict=True):
                    boxes: dict[int, list[Rect]] = {}
                    for page, mcid in items:
                        if page not in read:
                            raise Unproven("a page cannot be read")
                        found = read[page][1].get(mcid, [])
                        tree.spend(len(found))
                        if found:
                            boxes.setdefault(page, []).extend(found)
                    if len(boxes) > 1:
                        raise Unproven("a cell is on two pages")
                    row.append(next(((p, _union(b)) for p, b in boxes.items()), None))
                rows.append(row)
            spans = column_spans(rows, rules)
            changed: list[tuple[Cell, int]] = []
            for cells, row_spans in zip(table.rows, spans, strict=True):
                for cell, span in zip(cells, row_spans, strict=True):
                    said = tree.attributes(cell.elem, "/ColSpan")
                    if said and tree.span(cell.elem, "/ColSpan") != span:
                        raise Unproven("a cell has another /ColSpan")
                    if not said and span > 1:
                        changed.append((cell, span))
            tree.wide = {c.elem.objgen: span for c, span in changed}
            try:
                if not _is_grid(tree, table.rows):
                    continue
                fails_75 = fails(tree, table.rows)
            finally:
                tree.wide = {}
            plan = _Plan(table.table, changed, table.empty, table.page, fails_75, ruled=True)
            plan.rows = table.rows
            plans.append(plan)
        except (Unproven, Held):
            continue
    return plans


class TableSpanPass:
    """Add the /ColSpan that the page shows and the tags leave out (7.2-42, 7.2-43).

    A table that is not a full grid is repaired in one of two ways.

    Lone cells: every other row covers the same N >= 2 columns, there are at least two such
    rows and they are half the table or more, with the lone cells widened to N the table is a
    full grid, and every lone cell holds only marked content of pages whose text has a letter
    or is all blank (a number belongs to one column). Visible text must also start where the
    first column does or before, be wider than the column it starts in, or be centred on the
    table (a wrapped line of one column is none of these).

    Ruling lines, when the first way does not apply: the vertical lines give one set of
    columns, every row with text has one space between lines for each of its cells with the
    text of each inside its own, a row with no text takes the spans its two neighbours agree
    on, no cell has a /RowSpan and none has a /ColSpan that says otherwise.

    A ``TR`` with nothing in it that nothing else refers to is removed when the table is then
    a full grid of at least two rows, with no /RowSpan and no row of one cell with a /ColSpan
    that nothing proves; otherwise the table is reported and left alone. The changed table must
    also pass 7.5-1, or be one that ``table-scope`` gives its scopes. Otherwise nothing in it is
    changed.
    Nested tables are left alone. No other note is left for a table that stays irregular:
    veraPDF rejects it, and ``table-scope`` reports the ones it cannot work on.
    """

    name: ClassVar[str] = "table-span"
    rules: ClassVar[tuple[str, ...]] = ("7.2-42", "7.2-43")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        tree = _SpanTree(root)
        try:
            plans = self._plan(pdf, ctx, tree, root)
        except ScanLimit:
            return PassResult()  # table-scope reads the same tree and says so
        # (page, 0: unknown; spans from ruling lines) to [cells, tables]
        done: dict[tuple[int, bool], list[int]] = {}
        removed: Counter[int] = Counter()  # page to empty rows
        held: Counter[tuple[int, str]] = Counter()
        for plan in _without_new_7_5_1(pdf, ctx, root, plans):
            reason = _keeps_empty(tree, plan)
            if reason is not None:
                held[plan.page, reason] += 1
                continue
            try:  # everything that can fail comes before the first write of a table
                new = [(c.elem, _with_col_span(c.elem, span)) for c, span in plan.spans]
            except Exception:  # noqa: S112  (attributes pikepdf cannot copy)
                continue
            for elem, value in new:
                elem.A = value
            for row, parent in plan.empty:
                kids = [k for k in kids_of(parent) if not (is_dict(k) and k.objgen == row.objgen)]
                parent.K = pikepdf.Array(kids)
            removed[plan.page] += len(plan.empty)
            if plan.spans:
                count = done.setdefault((plan.page, plan.ruled), [0, 0])
                count[0] += len(plan.spans)
                count[1] += 1
        notes: list[Note] = []
        for (page, ruled), (cells, tables) in sorted(done.items()):
            why = "as the ruling lines show" if ruled else "that fill a row"
            text = f"Set /ColSpan on {cells} cell(s) {why}, in {tables} table(s)."
            notes.append(Note(text, page or None))
        for page, rows in sorted(removed.items()):
            if rows:
                notes.append(Note(f"Removed {rows} empty table row(s).", page or None))
        pending = tuple(
            Note(f"{n} table(s) keep an empty row: {reason}.", page or None)
            for (page, reason), n in sorted(held.items())
        )
        return PassResult(tuple(notes), pending)

    @staticmethod
    def _plan(pdf: pikepdf.Pdf, ctx: Context, tree: _SpanTree, root: Any) -> list[_Plan]:
        pages = Pages(pdf, ctx).index
        numbers = {og: n + 1 for og, n in pages.items()}
        renamed = {name for name, to in tree.roles.items() if name != to}
        if renamed & STANDARD_ROLES:
            return []
        tables = tree.tables(root)
        empty = {t.elem.objgen: _empty_rows(tree, t.elem) for t in tables}
        rows_found = {row.objgen for found in empty.values() for row, _ in found}
        referred: Counter[tuple[int, int]] = Counter()
        if rows_found:
            referred = _references(pdf, rows_found)
        plans: list[_Plan] = []
        lone: list[_Lone] = []
        ruled: dict[tuple[int, int], _Ruled] = {}  # by the first cell
        used: Counter[tuple[int, int]] = Counter()
        for table in tables:
            # one reference: the parent's /K
            gone = [(r, p) for r, p in empty[table.elem.objgen] if referred[r.objgen] == 1]
            tree.dropped = {row.objgen for row, _ in gone}
            try:
                rows = tree.rows(table.elem)
                used.update(c.elem.objgen for row in rows for c in row)
                every = [c for row in rows for c in row]
                if table.nested or not every:
                    continue
                page = page_of(numbers, table.elem, every)
                if _is_grid(tree, rows):
                    if gone:  # only the empty rows stand in the way
                        plan = _Plan(table.elem, [], gone, page, fails(tree, rows), rows=rows)
                        plans.append(plan)
                    continue
                try:
                    found = _lone_plan(tree, table.elem, rows, gone, pages, page)
                    if found is not None:
                        lone.append(found)
                except Held:
                    pass
                if all(tree.span(c.elem, "/RowSpan") == 1 for c in every):
                    content = _marks(tree, rows, pages)
                    ruled[every[0].elem.objgen] = _Ruled(table.elem, rows, content, gone, page)
            except Held:
                continue
            finally:
                tree.dropped = set()

        def shared(cells: list[Cell]) -> bool:
            return any(c.elem.objgen == (0, 0) or used[c.elem.objgen] > 1 for c in cells)

        for found, doubt in zip(lone, _doubtful(pdf, ctx, lone), strict=True):
            cells = [c for c, _ in found.plan.spans]
            if not doubt and not shared(cells):
                plans.append(found.plan)
        planned = {c.elem.objgen for p in plans for c, _ in p.spans}
        rest = [
            t
            for t in ruled.values()
            if not shared([c for row in t.rows for c in row])
            and not any(c.elem.objgen in planned for row in t.rows for c in row)
        ]
        return plans + _from_rules(pdf, ctx, tree, rest)

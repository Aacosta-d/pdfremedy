"""Set /Scope on table header cells when the tags leave no doubt what they head."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._structtree import element_role, is_element, kids_of, plain_int, role_map
from pdfremedy.fixes._util import MAX_DEPTH, OBJR, get, is_dict, struct_root

MAX_SPAN = 1_000
MAX_GRID = 2_000_000  # grid slots in one document
_SLACK = 2.0  # points two neighbouring cells may overlap
# Grouping elements that veraPDF looks through (ISO 32000-1, 14.8.4)
_PASS_THROUGH = frozenset({"/NonStruct", "/Div", "/Part"})
_GROUPS = ("/THead", "/TBody", "/TFoot")
STANDARD_ROLES = _PASS_THROUGH | {"/Table", "/TR", "/TH", "/TD", "/Caption", *_GROUPS}
_COLUMN = "/Column"
_ROW = "/Row"


class Held(Exception):
    """This table is left alone; the message says why."""


@dataclass
class Cell:
    elem: Any
    header: bool  # TH
    group: int  # which THead/TBody/TFoot or bare run of rows it belongs to
    scopes: list[Any]
    headers: list[Any]
    in_head: bool = False  # its row is in a THead
    row_span: int = 1
    col_span: int = 1
    row: int = 0
    col: int = 0
    # page index to the box of the text the cell shows there
    boxes: dict[int, tuple[float, float, float, float]] = field(default_factory=lambda: {})


@dataclass
class _Table:
    elem: Any
    nested: bool  # inside another table, or holds one


@dataclass
class Candidate:
    """A table the tags allow changing; the text on its pages has the last word."""

    page: int
    table: Any
    rows: list[list[Cell]]
    width: int
    wanted: list[tuple[Cell, str]]
    content: list[list[tuple[int, int]]]


class Tree:
    """Bounded reading of the structure tree. PDFs are untrusted."""

    def __init__(self, root: Any) -> None:
        self.roles = role_map(root)
        self.classes = get(root, "/ClassMap")
        self.budget = MAX_TREE_NODES
        self.grid_budget = MAX_GRID
        # /ColSpan of cells not written yet, so that ``table-span`` can try them
        self.wide: dict[tuple[int, int], int] = {}
        # empty rows not removed yet, which ``table-span`` reads the table without
        self.dropped: set[tuple[int, int]] = set()

    def role(self, elem: Any) -> str | None:
        return element_role(elem, self.roles)

    def spend(self, n: int = 1) -> None:
        self.budget -= n
        if self.budget < 0:
            raise ScanLimit("structure tree too large")

    def elements(self, elem: Any) -> list[Any]:
        """The structure elements directly under ``elem``."""
        out: list[Any] = []
        for item in kids_of(elem):
            self.spend()
            if is_element(item):
                out.append(item)
        return out

    def children(self, elem: Any) -> Iterator[Any]:
        """Like :meth:`elements`, looking through grouping elements. An element met twice
        means the table cannot be read."""
        seen: set[tuple[int, int]] = set()
        stack = self.elements(elem)[::-1]
        while stack:
            child = stack.pop()
            og = child.objgen
            if og != (0, 0):
                if og in seen:
                    raise Held("its tree uses an element twice")
                seen.add(og)
            if self.role(child) in _PASS_THROUGH:
                stack.extend(self.elements(child)[::-1])
            else:
                yield child

    def tables(self, root: Any) -> list[_Table]:
        found: list[_Table] = []
        seen: set[tuple[int, int]] = set()
        stack: list[tuple[Any, _Table | None]] = [(root, None)]
        while stack:
            elem, outer = stack.pop()
            og = elem.objgen
            if og != (0, 0):
                if og in seen:
                    continue
                seen.add(og)
            if self.role(elem) == "/Table":
                table = _Table(elem, nested=outer is not None)
                if outer is not None:
                    outer.nested = True
                found.append(table)
                outer = table
            stack.extend((kid, outer) for kid in reversed(self.elements(elem)))
        return found

    def lacks_scope(self, table: Any) -> bool:
        """True if some header cell of this table (not of one inside it) has no /Scope."""
        seen: set[tuple[int, int]] = {table.objgen}
        stack = self.elements(table)
        while stack:
            elem = stack.pop()
            if elem.objgen != (0, 0):
                if elem.objgen in seen:
                    continue
                seen.add(elem.objgen)
            role = self.role(elem)
            # "/TH" before the role map counts too, so a map that renames it is reported
            if (role == "/TH" or get(elem, "/S") == pikepdf.Name.TH) and not any(
                isinstance(s, pikepdf.Name) for s in self.attributes(elem, "/Scope")
            ):
                return True
            if role != "/Table":
                stack.extend(self.elements(elem))
        return False

    def attributes(self, elem: Any, key: str) -> list[Any]:
        """Every value of a table attribute, from /A and then from the classes in /C."""
        sources = [get(elem, "/A")]
        names = get(elem, "/C")
        for name in names if isinstance(names, pikepdf.Array) else [names]:
            self.spend()
            if isinstance(name, pikepdf.Name):
                sources.append(self.class_entry(name))
        out: list[Any] = []
        for source in sources:
            for item in source if isinstance(source, pikepdf.Array) else [source]:
                self.spend()
                if is_dict(item) and get(item, "/O") == pikepdf.Name.Table and key in item:
                    out.append(get(item, key))
        return out

    def class_entry(self, name: Any) -> Any:
        """What /ClassMap says under ``name``."""
        try:
            key = str(name)
        except UnicodeDecodeError:
            raise Held("a cell has a class name that cannot be read") from None
        return get(self.classes, key)

    def span(self, elem: Any, key: str) -> int:
        if key == "/ColSpan" and elem.objgen in self.wide:
            return self.wide[elem.objgen]
        values = self.attributes(elem, key)
        if not values:
            return 1
        first = plain_int(values[0])
        if first is None or not 1 <= first <= MAX_SPAN or any(v != first for v in values):
            raise Held(f"a cell has a {key} that cannot be read")
        return first

    def content(self, cell: Any) -> list[tuple[tuple[int, int], int]]:
        """The (page, MCID) of everything tagged inside a cell."""
        out: list[tuple[tuple[int, int], int]] = []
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
                    kind = get(item, "/Type")
                    if kind == OBJR:
                        continue
                    if kind != pikepdf.Name.MCR:
                        stack.append((item, page))
                        continue
                    if get(item, "/Stm") is not None:
                        continue
                    mcid = plain_int(get(item, "/MCID"))
                    pg = get(item, "/Pg")
                    where = pg if is_dict(pg) else page
                if mcid is not None and where is not None:
                    out.append((where.objgen, mcid))
        return out

    # ---- one table

    def rows(self, table: Any) -> list[list[Cell]]:
        rows: list[list[Cell]] = []
        group = 0
        kinds: list[str] = []
        loose = False  # the previous child was a TR directly under the table
        for child in self.children(table):
            role = self.role(child)
            if child.objgen in self.dropped:
                continue
            if role == "/TR":
                if not loose:
                    group += 1
                loose = True
                rows.append(self.cells(child, group))
                kinds.append("/TR")
                continue
            loose = False
            if role == "/Caption":
                continue
            if role not in _GROUPS:
                raise Held("it holds something other than rows")
            group += 1
            kinds.append(role)
            for row in self.children(child):
                if row.objgen in self.dropped:
                    continue
                if self.role(row) != "/TR":
                    raise Held("a row group holds something other than rows")
                rows.append(self.cells(row, group, in_head=role == "/THead"))
        if "/THead" in kinds[1:] or "/TFoot" in kinds[:-1]:
            raise Held("its header or footer rows are out of place")
        return rows

    def cells(self, row: Any, group: int, *, in_head: bool = False) -> list[Cell]:
        out: list[Cell] = []
        for child in self.children(row):
            role = self.role(child)
            if role not in ("/TH", "/TD"):
                raise Held("a row holds something other than cells")
            out.append(
                Cell(
                    child,
                    role == "/TH",
                    group,
                    self.attributes(child, "/Scope"),
                    self.attributes(child, "/Headers"),
                    in_head,
                )
            )
        return out

    def place(self, rows: list[list[Cell]]) -> int:
        """Give every cell its grid position. Returns the width; a table that is not a full
        rectangle is held."""
        taken: set[tuple[int, int]] = set()
        width = 0
        for r, row in enumerate(rows):
            col = 0
            for cell in row:
                cell.row_span = self.span(cell.elem, "/RowSpan")
                cell.col_span = self.span(cell.elem, "/ColSpan")
                while (r, col) in taken:
                    col += 1
                cell.row, cell.col = r, col
                self.grid_budget -= cell.row_span * cell.col_span
                if self.grid_budget < 0:
                    raise ScanLimit("tables too large")
                if r + cell.row_span > len(rows):
                    raise Held("a cell spans past the last row")
                if rows[r + cell.row_span - 1] and rows[r + cell.row_span - 1][0].group != (
                    cell.group
                ):
                    raise Held("a cell spans two row groups")
                for y in range(r, r + cell.row_span):
                    for x in range(col, col + cell.col_span):
                        if (y, x) in taken:
                            raise Held("its cells overlap")
                        taken.add((y, x))
                col += cell.col_span
                width = max(width, col)
        if len(taken) != width * len(rows):
            raise Held("its rows do not all have the same number of columns")
        return width


def fails(tree: Tree, rows: list[list[Cell]]) -> bool:
    """What veraPDF 7.5-1 reports: a header cell with no /Scope, and a data cell (the first
    slot aside) whose /Headers do not all name a header cell."""
    cells = [c for row in rows for c in row]
    if all(any(isinstance(s, pikepdf.Name) for s in c.scopes) for c in cells if c.header):
        return False
    ids = {bytes(i) for c in cells if c.header for i in [_ident(c.elem)] if i is not None}
    for r, row in enumerate(rows):
        for i, cell in enumerate(row):
            if cell.header or (r == 0 and i == 0):
                continue
            named: list[Any] = []
            for value in cell.headers[:1]:
                if isinstance(value, pikepdf.Array):
                    tree.spend(len(value))
                    named = [v for v in value if isinstance(v, pikepdf.String)]
            if not named or any(bytes(v) not in ids for v in named):
                return True
    return False


def _ident(elem: Any) -> Any:
    value = get(elem, "/ID")
    return value if isinstance(value, pikepdf.String) else None


def _header_rows(rows: list[list[Cell]]) -> int:
    """Rows of the header block: nothing but TH, from the first row down."""
    top = 0
    while top < len(rows) and rows[top] and all(c.header for c in rows[top]):
        top += 1
    return top


def _scopes(rows: list[list[Cell]]) -> list[tuple[Cell, str]]:
    """The /Scope each header cell should have, or :class:`Held` if any one is in doubt."""
    cells = [c for row in rows for c in row]
    if any(c.headers for c in cells) or any(get(c.elem, "/ID") is not None for c in cells):
        raise Held("it already uses /Headers or cell IDs")
    top = _header_rows(rows)
    out: list[tuple[Cell, str]] = []
    for r, row in enumerate(rows):
        for cell in row:
            if not cell.header:
                continue
            if r < top:
                if r + cell.row_span > top:
                    raise Held("a column header spans down into the data rows")
                out.append((cell, _COLUMN))
            elif cell.col == 0 and len(row) > 1 and not any(c.header for c in row[1:]):
                out.append((cell, _ROW))
            else:
                raise Held("a header cell is neither in the top rows nor first in its row")
    for cell, scope in out:
        if any(value != pikepdf.Name(scope) for value in cell.scopes):
            raise Held("a header cell has another /Scope already")
    return out


Known = dict[tuple[int, int], tuple[Any, int]]


def inherited_page(elem: Any, known: Known | None = None) -> Any:
    """The /Pg of an element, or of the nearest element above it that has one. ``known`` keeps
    the pages found and how many steps up they were, for a caller that asks about a whole tree
    and does not change it meanwhile."""
    node = elem
    passed: list[tuple[int, int]] = []
    page: Any = None
    far = MAX_DEPTH  # steps from elem to the page
    for step in range(MAX_DEPTH):
        if known is not None:
            og = node.objgen if is_dict(node) else (0, 0)
            if og in known:
                page, more = known[og]
                far = step + more
                break
            passed.append(og)
        pg = get(node, "/Pg")
        if is_dict(pg):
            page, far = pg, step
            break
        node = get(node, "/P")
    if known is not None and page is not None:
        for step, og in enumerate(passed):
            if og != (0, 0):
                known[og] = (page, far - step)
    return page if far < MAX_DEPTH else None


class Pages:
    """Where the tagged text of each page is, read once per page."""

    def __init__(self, pdf: pikepdf.Pdf, ctx: Context) -> None:
        self.pdf = pdf
        self.ctx = ctx
        self.index = {page.obj.objgen: n for n, page in enumerate(pdf.pages)}
        self.read: dict[int, dict[int, list[tuple[float, float, float, float]]]] = {}

    def load(self, wanted: set[int]) -> None:
        """Read all the pages at once: every call to ``extract`` parses the file again."""
        bounds = bounds_of(self.pdf, self.ctx)
        ask = {
            i: self.pdf.pages[i].obj.objgen[0]
            for i in sorted(wanted)
            if bounds.problem([i]) is None
        }
        try:
            found = _mcidtext.extract(self.ctx.source, ask)
        except Exception:
            found = {}
        for index, page in found.items():
            per_mcid: dict[int, list[tuple[float, float, float, float]]] = {}
            for glyph in page.glyphs:
                if glyph.mcid is not None and glyph.box is not None and not glyph.blank:
                    per_mcid.setdefault(glyph.mcid, []).append(glyph.box)
            self.read[index] = per_mcid

    def content(self, tree: Tree, rows: list[list[Cell]]) -> list[list[tuple[int, int]]]:
        """The (page index, MCID) pairs of every cell, row by row."""
        return [
            [(self.index[pg], m) for pg, m in tree.content(c.elem) if pg in self.index]
            for row in rows
            for c in row
        ]


def _locate(
    tree: Tree, pages: Pages, rows: list[list[Cell]], content: list[list[tuple[int, int]]]
) -> None:
    """Give every cell the box of its text on each page, once the pages are loaded."""
    cells = [c for row in rows for c in row]
    for cell, items in zip(cells, content, strict=True):
        found: dict[int, list[tuple[float, float, float, float]]] = {}
        for index, mcid in items:
            per_mcid = pages.read.get(index)
            if per_mcid is None:
                raise Held("the text of its page could not be read")
            boxes = per_mcid.get(mcid, [])
            tree.spend(len(boxes))
            found.setdefault(index, []).extend(boxes)
        cell.boxes = {
            index: (
                min(b[0] for b in boxes),
                min(b[1] for b in boxes),
                max(b[2] for b in boxes),
                max(b[3] for b in boxes),
            )
            for index, boxes in found.items()
            if boxes
        }
    if not any(c.boxes for c in cells):
        raise Held("the text of its cells could not be read")


def _looks_like_a_grid(rows: list[list[Cell]], width: int) -> None:
    """The text of the cells must sit where the tags say: left to right along a row and top
    to bottom down a column. Layout tables and wrong tags fail this."""
    columns: list[list[Cell]] = [[] for _ in range(width)]
    for row in rows:
        for cell in row:
            for x in range(cell.col, cell.col + cell.col_span):
                columns[x].append(cell)
    # (cells in reading order, the box edge where one ends, the edge where the next starts)
    for lines, end, start, sign in ((rows, 2, 0, 1), (columns, 1, 3, -1)):
        for line in lines:
            last: dict[int, float] = {}
            for cell in line:
                for page, box in cell.boxes.items():
                    if page in last and sign * (box[start] - last[page]) < -_SLACK:
                        raise Held("its text is not laid out as the grid the tags describe")
                    last[page] = box[end]


def _is_section(row: list[Cell], width: int) -> bool:
    """A row that reads as a heading for the rows after it: one cell across the table, or a
    first cell followed by nothing."""
    if not row or not row[0].boxes:  # a blank row of a form
        return False
    if len(row) == 1:
        return row[0].col_span == width
    return not any(c.boxes for c in row[1:])


def _doubts(rows: list[list[Cell]], width: int, scopes: list[tuple[Cell, str]]) -> None:
    """Signs, seen in real files, that the header tags do not mean what they say."""
    top = _header_rows(rows)
    body = rows[top:]
    with_header = [r for r, row in enumerate(rows) if any(c.header for c in row)]
    for cell, scope in scopes:
        # "Item | Qty | Price" with only "Item" tagged TH: it heads the column under it
        if scope == _ROW and (
            with_header == [0]
            or (
                cell.in_head
                and any(c.col == 0 and not c.header for row in rows[cell.row + 1 :] for c in row)
            )
        ):
            raise Held("a header in its first row may head a column, not the row")
    if width > 1:
        titles = 0  # rows across the table above the column headers
        while titles < top and _is_section(rows[titles], width):
            titles += 1
        if any(_is_section(row, width) for row in rows[titles:top]):
            raise Held("it has section rows, so the top headers may not cover all of it")
    # "Subject | Personnel" over "Date | ..." is a list of labels and values
    pairs = top and width == 2 and any(scope == _ROW for _, scope in scopes)
    if pairs and any(c.boxes for c in rows[0] if c.col == 1):
        raise Held("it may be a list of labels and values with no header row")
    if top and width > 1 and any(_is_section(row, width) for row in body[:-1]):
        # "Fall" over the columns does not head the rows of a later "Spring"
        raise Held("it has section rows, so the top headers may not cover all of it")
    if top and len(body) == 1 and any(scope == _ROW for _, scope in scopes):
        # days of the week over a single row of dates, the first one tagged as a header
        raise Held("it has one data row, whose first cell may not be a row header")
    if body and any(not c.boxes for row in rows[:top] for c in row):
        # "Class Time" over two columns, then "Main Campus | Engineering Campus"
        filled = {c.col for row in body[1:] for c in row if c.boxes}
        if any(not c.boxes and not c.header and c.col in filled for c in body[0]):
            raise Held("the row under its headers has gaps, like a second header row")


def _with_scope(pdf: pikepdf.Pdf, elem: Any, scope: str) -> None:
    """Add a table attribute object. Existing attribute objects and arrays may be shared
    between elements, so they are never edited."""
    new = pikepdf.Dictionary(O=pikepdf.Name.Table, Scope=pikepdf.Name(scope))
    old = get(elem, "/A")
    if old is None:
        elem.A = new
    elif isinstance(old, pikepdf.Array):
        elem.A = pikepdf.Array([*old, new])
    else:
        elem.A = pikepdf.Array([old, new])


def decide(
    pdf: pikepdf.Pdf, ctx: Context, tree: Tree, root: Any
) -> tuple[list[Candidate], dict[tuple[int, str], int]]:
    """The tables that get scopes, and how many are held for each (page, reason). Writes
    nothing. Raises ``ScanLimit``."""
    pages = {page.obj.objgen: n for n, page in enumerate(pdf.pages, start=1)}
    held: dict[tuple[int, str], int] = {}
    claimed: set[tuple[int, int]] = set()
    text = Pages(pdf, ctx)
    candidates: list[Candidate] = []
    accepted: list[Candidate] = []

    def hold(page: int, exc: Held) -> None:
        held[(page, str(exc))] = held.get((page, str(exc)), 0) + 1

    for table in tree.tables(root):
        page = 0
        try:
            if not tree.lacks_scope(table.elem):
                continue
            renamed = {name for name, to in tree.roles.items() if name != to}
            if tree.role(table.elem) != "/Table" or renamed & STANDARD_ROLES:
                raise Held("the /RoleMap changes what table tags mean")
            rows = tree.rows(table.elem)
            cells = [c for row in rows for c in row]
            page = page_of(pages, table.elem, cells)
            # Before the grid: a table that passes 7.5-1 must leave no note. An
            # irregular grid that fails here also fails veraPDF, either 7.2-15/41/42/43
            # or, for a span past the last row only, 7.5-1 itself.
            if not fails(tree, rows):
                continue
            width = tree.place(rows)
            if table.nested:
                raise Held("it is nested with another table")
            wanted = _scopes(rows)
            headers = {c.elem.objgen for c, _ in wanted}
            if len(headers) != len(wanted) or (0, 0) in headers or headers & claimed:
                raise Held("a header cell is shared or not a separate object")
            claimed |= headers
            content = text.content(tree, rows)
            candidates.append(Candidate(page, table.elem, rows, width, wanted, content))
        except Held as exc:
            hold(page, exc)
    text.load({i for c in candidates for items in c.content for i, _ in items})
    for found in candidates:
        try:
            _locate(tree, text, found.rows, found.content)
            _looks_like_a_grid(found.rows, found.width)
            _doubts(found.rows, found.width, found.wanted)
        except Held as exc:
            hold(found.page, exc)
            continue
        accepted.append(found)
    return accepted, held


class TableScopePass:
    """Give header cells the /Scope that PDF/UA-1 7.5 asks for, when the tags show it.

    A table is changed only if it is a full grid once /RowSpan and /ColSpan are applied, is
    not nested, has no /Headers or cell IDs, every header cell is either in the block of
    all-header rows at the top (``/Column``) or the first cell of a row whose other cells are
    data cells (``/Row``), and the text on the page is laid out as that grid. Otherwise, or
    when the table looks like something else (:func:`_doubts`), the whole table is left
    alone and reported. A table that already passes is not touched.
    """

    name: ClassVar[str] = "table-scope"
    rules: ClassVar[tuple[str, ...]] = ("7.5-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        try:
            accepted, held = decide(pdf, ctx, Tree(root), root)
        except ScanLimit:
            return PassResult(
                pending=(Note("The structure tree is too large; tables were left alone."),)
            )
        done: dict[int, int] = {}  # page (0: unknown) to header cells changed
        for found in accepted:
            for cell, scope in found.wanted:
                if not cell.scopes:
                    _with_scope(pdf, cell.elem, scope)
                    done[found.page] = done.get(found.page, 0) + 1
        changes = tuple(
            Note(f"Set /Scope on {n} table header cell(s).", page or None)
            for page, n in sorted(done.items())
        )
        pending = tuple(
            Note(f"{n} table(s) left without /Scope: {reason}.", page or None)
            for (page, reason), n in sorted(held.items())
        )
        return PassResult(changes, pending)


def page_of(pages: dict[tuple[int, int], int], table: Any, cells: list[Cell]) -> int:
    """The page a table starts on, as far as /Pg says (0: unknown)."""
    for elem in [*(c.elem for c in cells[:4]), table]:
        pg = get(elem, "/Pg")
        if is_dict(pg) and pg.objgen in pages:
            return pages[pg.objgen]
    return 0

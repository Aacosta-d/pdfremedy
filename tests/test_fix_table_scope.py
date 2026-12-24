"""The table-scope pass."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save, tagged_at
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes.table_scope import TableScopePass

Cell = tuple[str, str, int, int]  # tag, text, row span, column span


def parse(spec: str) -> Cell:
    """``"H:Term"``, ``"D:"`` (no text), ``"H:First year:1x3"`` (rows x columns)."""
    parts = spec.split(":")
    rows, cols = (int(n) for n in parts[2].split("x")) if len(parts) > 2 else (1, 1)
    return ("TH" if parts[0] == "H" else "TD"), parts[1], rows, cols


class Doc:
    """A one-page tagged document with one table, its text drawn on the grid it describes."""

    def __init__(
        self, rows: Sequence[Sequence[str]], *, at: Sequence[tuple[float, float]] = ()
    ) -> None:
        self.pdf = new_pdf()
        content = ""
        places = list(at)
        taken: set[tuple[int, int]] = set()
        specs: list[list[tuple[Cell, int | None]]] = []
        mcid = 0
        for r, row in enumerate(rows):
            col = 0
            out: list[tuple[Cell, int | None]] = []
            for spec in row:
                cell = parse(spec)
                while (r, col) in taken:
                    col += 1
                taken |= {(r + y, col + x) for y in range(cell[2]) for x in range(cell[3])}
                if cell[1]:
                    x, y = places.pop(0) if places else (40 + 110 * col, 700 - 20 * r)
                    content += tagged_at(mcid, x, y, cell[1], cell[0])
                    out.append((cell, mcid))
                    mcid += 1
                else:
                    out.append((cell, None))
                col += cell[3]
            specs.append(out)
        self.page = add_page(self.pdf, content)
        self.root = self.pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
        self.doc = self.elem("Document", self.root)
        self.table = self.elem("Table", self.doc)
        self.doc.K = Array([self.table])
        self.root.K = Array([self.doc])
        self.pdf.Root.StructTreeRoot = self.root
        self.rows: list[Any] = []
        self.cells: list[list[Any]] = []
        for out in specs:
            tr = self.elem("TR", self.table)
            cells: list[Any] = []
            for (tag, _, row_span, col_span), m in out:
                cell = self.elem(tag, tr)
                cell.K = Array() if m is None else m
                attrs: dict[str, Any] = {}
                if row_span > 1:
                    attrs["/RowSpan"] = row_span
                if col_span > 1:
                    attrs["/ColSpan"] = col_span
                if attrs:
                    cell.A = Dictionary({**attrs, "/O": Name.Table})
                cells.append(cell)
            tr.K = Array(cells)
            self.rows.append(tr)
            self.cells.append(cells)
        self.table.K = Array(self.rows)

    def elem(self, tag: str, parent: Any) -> Any:
        return self.pdf.make_indirect(
            Dictionary(
                Type=Name.StructElem, S=Name(f"/{tag}"), P=parent, Pg=self.page.obj, K=Array()
            )
        )

    def run(self, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf, Path]:
        path = save(self.pdf, tmp_path / "in.pdf")
        pdf = pikepdf.open(path)
        return TableScopePass().apply(pdf, Context(path)), pdf, path


def scopes(pdf: pikepdf.Pdf) -> list[list[str | None]]:
    """The /Scope of every cell of the first table, row by row, read as veraPDF does."""
    table = pdf.Root.StructTreeRoot.K[0].K[0]

    def rows(node: Any) -> list[Any]:
        if str(node.S) == "/TR":
            return [node]
        return [r for kid in node.K for r in rows(kid)]

    def scope(cell: Any) -> str | None:
        a = cell.get("/A")
        for item in a if isinstance(a, pikepdf.Array) else [a]:
            if isinstance(item, pikepdf.Dictionary) and "/Scope" in item:
                return str(item.Scope)[1:]
        return None

    return [[scope(c) for c in r.K] for kid in table.K for r in rows(kid)]


MATRIX = [["H:", "H:Full", "H:Half"], ["H:Fall", "D:9", "D:5"], ["H:Summer", "D:3", "D:2"]]
SIMPLE = [["H:Term", "H:Days", "H:Room"], ["D:Fall", "D:10", "D:4"], ["D:Spring", "D:8", "D:2"]]


def test_column_and_row_headers(tmp_path: Path) -> None:
    res, pdf, _ = Doc(MATRIX).run(tmp_path)
    assert scopes(pdf) == [["Column"] * 3, ["Row", None, None], ["Row", None, None]]
    assert [(n.message, n.page) for n in res.changes] == [
        ("Set /Scope on 5 table header cell(s).", 1)
    ]
    assert not res.pending


def test_two_header_rows_with_spans(tmp_path: Path) -> None:
    doc = Doc(
        [
            ["H:Name:2x1", "H:Credits:1x2"],
            ["H:Full", "H:Half"],
            ["D:Ann", "D:9", "D:5"],
        ]
    )
    res, pdf, _ = doc.run(tmp_path)
    assert res.changed
    assert scopes(pdf) == [["Column", "Column"], ["Column", "Column"], [None, None, None]]
    assert pdf.Root.StructTreeRoot.K[0].K[0].K[0].K[0].A[0].RowSpan == 2


def test_row_groups_and_grouping_elements(tmp_path: Path) -> None:
    doc = Doc(SIMPLE)
    head, body = doc.elem("THead", doc.table), doc.elem("TBody", doc.table)
    head.K = Array([doc.rows[0]])
    body.K = Array(doc.rows[1:])
    wrap = doc.elem("NonStruct", doc.rows[0])
    wrap.K = Array(doc.cells[0])
    doc.rows[0].K = Array([wrap])
    doc.table.K = Array([doc.elem("Caption", doc.table), head, body])
    res, pdf, _ = doc.run(tmp_path)
    assert res.changed and not res.pending
    cells = pdf.Root.StructTreeRoot.K[0].K[0].K[1].K[0].K[0].K
    assert [c.A.Scope for c in cells] == [Name.Column] * 3


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    _, pdf, path = Doc(MATRIX).run(tmp_path)
    save(pdf, tmp_path / "out.pdf")
    with pikepdf.open(tmp_path / "out.pdf") as again:
        res = TableScopePass().apply(again, Context(path))
    assert not res.changes and not res.pending


def test_existing_attributes_are_kept_and_shared_ones_not_edited(tmp_path: Path) -> None:
    doc = Doc(SIMPLE)
    shared = doc.pdf.make_indirect(Dictionary(O=Name.Table, Headers=Array()))
    del shared.Headers
    layout = doc.pdf.make_indirect(Dictionary(O=Name.Layout, Width=10))
    a, b, c = doc.cells[0]
    a.A = shared
    doc.cells[1][0].A = shared
    b.A = Array([layout, 0])  # with a revision number
    c.C = Name.plain
    doc.root.ClassMap = Dictionary(plain=Dictionary(O=Name.Layout, TextAlign=Name.Center))
    res, pdf, _ = doc.run(tmp_path)
    assert res.changed
    table = pdf.Root.StructTreeRoot.K[0].K[0]
    a, b, c = table.K[0].K
    assert a.A[0].objgen == table.K[1].K[0].A.objgen and "/Scope" not in table.K[1].K[0].A
    assert a.A[1].Scope == Name.Column
    assert b.A[0].Width == 10 and b.A[1] == 0 and b.A[2].Scope == Name.Column
    assert c.A.Scope == Name.Column and Name.plain == c.C


def test_spans_from_a_class_map(tmp_path: Path) -> None:
    doc = Doc([["H:All:1x2"], ["D:a", "D:b"]])
    del doc.cells[0][0].A
    doc.cells[0][0].C = Array([Name.wide, 0])
    doc.root.ClassMap = Dictionary(wide=Dictionary(O=Name.Table, ColSpan=2))
    res, _, _ = doc.run(tmp_path)
    assert res.changed and not res.pending


def test_matching_scope_is_kept_and_the_rest_written(tmp_path: Path) -> None:
    doc = Doc(MATRIX)
    doc.cells[0][1].A = Dictionary(O=Name.Table, Scope=Name.Column)
    res, pdf, _ = doc.run(tmp_path)
    assert res.changes[0].message == "Set /Scope on 4 table header cell(s)."
    assert not isinstance(pdf.Root.StructTreeRoot.K[0].K[0].K[0].K[1].A, pikepdf.Array)


def test_a_table_that_already_passes_is_silent(tmp_path: Path) -> None:
    doc = Doc(MATRIX)
    for cell in [*doc.cells[0], doc.cells[1][0], doc.cells[2][0]]:
        cell.A = Dictionary(O=Name.Table, Scope=Name.Both)
    res, _, _ = doc.run(tmp_path)
    assert not res.changes and not res.pending


@pytest.mark.parametrize(
    "rows",
    [
        [["D:a", "D:b"], ["D:c", "D:d"]],  # no header cells
        [["H:a", "H:b"], ["H:c", "H:d"]],  # no data cells
        [["D:a", "D:b"], ["D:c"]],  # irregular, but nothing veraPDF 7.5 asks of it
    ],
)
def test_tables_with_nothing_to_fix_are_silent(tmp_path: Path, rows: list[list[str]]) -> None:
    res, _, _ = Doc(rows).run(tmp_path)
    assert not res.changes and not res.pending


HELD = {
    "irregular": ([["H:a", "H:b"], ["D:c"]], "same number of columns"),
    "overlap": ([["D:a", "D:b:2x1"], ["D:c:1x2"], ["H:d", "D:e"]], "overlap"),
    "past_the_end": ([["H:a", "H:b"], ["D:c:3x1", "D:d"]], "past the last row"),
    "header_in_the_middle": ([["H:a", "H:b", "H:c"], ["D:d", "H:e", "D:f"]], "neither"),
    "second_header_column": ([["H:a", "H:b", "H:c"], ["H:d", "H:e", "D:f"]], "neither"),
    "later_header_row": ([["H:a", "H:b"], ["D:c", "D:d"], ["H:e", "H:f"]], "neither"),
    "span_into_data": ([["H:a:2x1", "H:b"], ["D:c"]], "spans down"),
    "labels_and_values": ([["H:Subject", "H:HR"], ["H:Date", "D:May"]], "labels and values"),
    "section_row": (
        [["H:a", "H:b", "H:c"], ["D:Spring:1x3"], ["D:d", "D:e", "D:f"]],
        "section rows",
    ),
    "section_heading": (
        [["H:a", "H:b", "H:c"], ["D:d", "D:e", "D:f"], ["H:Spring", "D:", "D:"], MATRIX[1]],
        "section rows",
    ),
    "one_data_row": ([["H:Mon", "H:Tue"], ["H:Dec 7", "D:Dec 8"]], "labels and values"),
    "one_data_row_wide": (
        [["H:Mon", "H:Tue", "H:Wed"], ["H:Dec 7", "D:Dec 8", "D:Dec 9"]],
        "one data row",
    ),
    "second_header_row": (
        [["H:Time", "H:", "H:Day"], ["D:Main", "D:", "D:x"], ["D:8", "D:*", "D:Mon"]],
        "second header row",
    ),
}


@pytest.mark.parametrize("name", HELD)
def test_doubtful_tables_are_left_alone(tmp_path: Path, name: str) -> None:
    rows, reason = HELD[name]
    res, pdf, _ = Doc(rows).run(tmp_path)
    assert not res.changes
    assert len(res.pending) == 1 and reason in res.pending[0].message, res.pending
    assert not any(s for row in scopes(pdf) for s in row)


def test_text_that_is_not_laid_out_as_the_grid(tmp_path: Path) -> None:
    # the second column is drawn to the left of the first
    at = [(300, 700), (40, 700), (40, 680), (150, 680)]
    res, _, _ = Doc([["H:a", "H:b"], ["D:c", "D:d"]], at=at).run(tmp_path)
    assert not res.changes and "laid out" in res.pending[0].message


def test_cells_with_no_readable_text(tmp_path: Path) -> None:
    res, _, _ = Doc([["H:", "H:"], ["D:", "D:"]]).run(tmp_path)
    assert not res.changes and "could not be read" in res.pending[0].message


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda d: d.cells[0][0].__setitem__("/ID", String("h1")), "cell IDs"),
        (
            lambda d: d.cells[1][1].__setitem__(
                "/A", Dictionary(O=Name.Table, Headers=Array([String("nowhere")]))
            ),
            "/Headers",
        ),
        (
            lambda d: d.cells[0][0].__setitem__("/A", Dictionary(O=Name.Table, Scope=Name.Row)),
            "another /Scope",
        ),
        (
            lambda d: d.cells[0][0].__setitem__("/A", Dictionary(O=Name.Table, ColSpan=Name.x)),
            "cannot be read",
        ),
        (
            lambda d: d.cells[0][0].__setitem__("/A", Dictionary(O=Name.Table, ColSpan=10**9)),
            "cannot be read",
        ),
        (lambda d: d.rows[0].__setitem__("/S", Name.P), "other than rows"),
        (lambda d: d.cells[0][0].__setitem__("/S", Name.P), "other than cells"),
        (lambda d: d.root.__setitem__("/RoleMap", Dictionary(TH=Name.TD)), "RoleMap"),
    ],
)
def test_other_refusals(tmp_path: Path, change: Any, reason: str) -> None:
    doc = Doc(MATRIX)
    change(doc)
    res, _, _ = doc.run(tmp_path)
    assert not res.changes
    assert any(reason in n.message for n in res.pending), res.pending


def test_connected_headers_pass_already(tmp_path: Path) -> None:
    doc = Doc([["H:a", "H:b"], ["D:c", "D:d"]])
    for i, th in enumerate(doc.cells[0]):
        th.ID = String(f"h{i}")
    for i, td in enumerate(doc.cells[1]):
        td.A = Dictionary(O=Name.Table, Headers=Array([String(f"h{i}")]))
    res, _, _ = doc.run(tmp_path)
    assert not res.changes and not res.pending


def test_nested_tables_are_left_alone(tmp_path: Path) -> None:
    doc = Doc(SIMPLE)
    inner, tr = doc.elem("Table", doc.cells[1][0]), None
    tr = doc.elem("TR", inner)
    th, td = doc.elem("TH", tr), doc.elem("TD", tr)
    tr.K = Array([th, td])
    inner.K = Array([tr])
    doc.cells[1][0].K = Array([inner])
    res, _, _ = doc.run(tmp_path)
    assert not res.changes
    assert any("nested" in n.message for n in res.pending), res.pending


def test_cycles_and_shared_elements_end(tmp_path: Path) -> None:
    doc = Doc(SIMPLE)
    doc.cells[1][0].K = Array([doc.table])  # a cycle back to the table
    doc.rows[2].K = Array([*doc.cells[2], doc.cells[0][0]])  # one header used twice
    res, _, _ = doc.run(tmp_path)
    assert not res.changes


def test_a_grouping_element_cycle_ends(tmp_path: Path) -> None:
    doc = Doc(SIMPLE)
    div = doc.elem("Div", doc.table)
    div.K = Array([div, *doc.rows])
    doc.table.K = Array([div])
    res, _, _ = doc.run(tmp_path)
    assert not res.changes and "twice" in res.pending[0].message


def test_huge_spans_stop_at_the_grid_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pdfremedy.fixes.table_scope.MAX_GRID", 100)
    res, _, _ = Doc([["H:a:1x900"], ["D:b:1x900"]]).run(tmp_path)
    assert not res.changes and "too large" in res.pending[0].message


def test_untagged_document(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, "q Q")
    path = save(pdf, tmp_path / "in.pdf")
    with pikepdf.open(path) as opened:
        assert TableScopePass().apply(opened, Context(path)) == PassResult()


ITEMS = [["H:Item", "D:Qty", "D:Price"], ["D:Pen", "D:2", "D:1"], ["D:Ink", "D:1", "D:4"]]


@pytest.mark.parametrize("head", [False, True])
def test_a_lone_header_in_a_first_row_of_data_cells(tmp_path: Path, head: bool) -> None:
    # "Item" heads the column under it, not the row beside it
    doc = Doc(ITEMS)
    if head:
        thead = doc.elem("THead", doc.table)
        thead.K = Array([doc.rows[0]])
        doc.table.K = Array([thead, *doc.rows[1:]])
    res, _, _ = doc.run(tmp_path)
    assert not res.changes and "first row" in res.pending[0].message, res.pending


def test_a_mixed_row_in_thead_over_a_data_column(tmp_path: Path) -> None:
    doc = Doc([["D:a", "D:b"], ["H:Item", "D:Qty"], ["D:Pen", "D:2"], ["H:Total", "D:2"]])
    thead = doc.elem("THead", doc.table)
    thead.K = Array(doc.rows[:2])
    doc.table.K = Array([thead, *doc.rows[2:]])
    res, _, _ = doc.run(tmp_path)
    assert not res.changes and "first row" in res.pending[0].message, res.pending


def test_row_headers_from_the_first_row_down_are_still_written(tmp_path: Path) -> None:
    res, pdf, _ = Doc([["H:Name", "D:Ann"], ["H:Term", "D:Fall"]]).run(tmp_path)
    assert res.changed and scopes(pdf) == [["Row", None], ["Row", None]]


@pytest.mark.parametrize(
    "section",
    [["H:Spring:1x3"], ["H:Spring", "H:", "H:"]],
)
def test_a_section_row_right_under_the_headers(tmp_path: Path, section: list[str]) -> None:
    res, _, _ = Doc([["H:a", "H:b", "H:c"], section, ["D:d", "D:e", "D:f"]]).run(tmp_path)
    assert not res.changes and "section rows" in res.pending[0].message, res.pending


def test_a_title_above_the_column_headers_is_not_a_section(tmp_path: Path) -> None:
    rows = [["H:Fees:1x3"], ["H:a", "H:b", "H:c"], ["D:d", "D:e", "D:f"]]
    res, _, _ = Doc(rows).run(tmp_path)
    assert res.changed and not res.pending


def test_a_section_row_of_data_cells(tmp_path: Path) -> None:
    rows = [["H:a", "H:b", "H:c"], SIMPLE[1], ["D:Spring", "D:", "D:"], SIMPLE[2]]
    res, _, _ = Doc(rows).run(tmp_path)
    assert not res.changes and "section rows" in res.pending[0].message, res.pending


@pytest.mark.parametrize("text", ["a", ""])
def test_a_header_used_twice_in_one_table(tmp_path: Path, text: str) -> None:
    doc = Doc([[f"H:{text}", "D:b"], ["H:c", "D:d"]])
    doc.rows[1].K = Array([doc.cells[0][0], doc.cells[1][1]])
    res, pdf, _ = doc.run(tmp_path)
    assert not res.changes and "shared" in res.pending[0].message, res.pending
    assert "/A" not in pdf.Root.StructTreeRoot.K[0].K[0].K[0].K[0]


def test_identity_role_map_entries_are_ignored(tmp_path: Path) -> None:
    doc = Doc(MATRIX)
    doc.root.RoleMap = Dictionary(Div=Name.Div, TH=Name.TH, Table=Name.Table)
    res, _, _ = doc.run(tmp_path)
    assert res.changed and not res.pending


def test_text_of_all_pages_is_read_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = Doc(SIMPLE)
    first = doc.page.obj
    doc.page = add_page(doc.pdf, first.Contents.read_bytes())
    other = doc.elem("Table", doc.doc)
    rows = []
    for source in doc.rows:
        tr = doc.elem("TR", other)
        tr.K = Array([doc.elem(str(c.S)[1:], tr) for c in source.K])
        for cell, old in zip(tr.K, source.K, strict=True):
            cell.K = old.K
        rows.append(tr)
    other.K = Array(rows)
    doc.doc.K = Array([doc.table, other])
    calls: list[int] = []
    real = _mcidtext.extract

    def extract(path: Path, pages: dict[int, int]) -> Any:
        calls.append(len(pages))
        return real(path, pages)

    monkeypatch.setattr(_mcidtext, "extract", extract)
    res, _, _ = doc.run(tmp_path)
    assert len(res.changes) == 2 and calls == [2]


@pytest.mark.parametrize(
    "rows",
    [
        [["H:a", "H:b"], ["D:c:3x1", "D:d:3x1"]],  # past the end: veraPDF still tests it
        [["H:a", "H:b"], ["D:c"]],  # irregular: fails 7.2-43 whatever we say
    ],
)
def test_an_irregular_table_with_connected_headers_is_silent(
    tmp_path: Path, rows: list[list[str]]
) -> None:
    doc = Doc(rows)
    for i, th in enumerate(doc.cells[0]):
        th.ID = String(f"h{i}")
    for td in doc.cells[1]:
        if "/A" not in td:
            td.A = Dictionary(O=Name.Table)
        td.A.Headers = Array([String("h0")])
    res, _, _ = doc.run(tmp_path)
    assert not res.changes and not res.pending, res.pending

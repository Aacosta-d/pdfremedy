"""The table-span pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save
from pikepdf import Array, Dictionary, Name, String
from test_fix_table_scope import Doc

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.table_scope import TableScopePass
from pdfremedy.fixes.table_span import TableSpanPass

BODY = [["D:a", "D:b", "D:c"], ["D:d", "D:e", "D:f"]]
TITLED = [["D:Title"], *BODY]


def run(doc: Doc, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf, Path]:
    path = save(doc.pdf, tmp_path / "in.pdf")
    pdf = pikepdf.open(path)
    return TableSpanPass().apply(pdf, Context(path)), pdf, path


def cells(pdf: pikepdf.Pdf, row: int) -> list[Any]:
    return list(pdf.Root.StructTreeRoot.K[0].K[0].K[row].K)


def span_of(cell: Any) -> list[int]:
    a = cell.get("/A")
    items = a if isinstance(a, pikepdf.Array) else [a]
    return [int(i.ColSpan) for i in items if isinstance(i, Dictionary) and "/ColSpan" in i]


def test_title_and_divider_rows_get_a_span(tmp_path: Path) -> None:
    doc = Doc([["D:Title"], BODY[0], ["D:Spring"], BODY[1]])
    res, pdf, _ = run(doc, tmp_path)
    assert [(n.message, n.page) for n in res.changes] == [
        ("Set /ColSpan on 2 cell(s) that fill a row, in 1 table(s).", 1)
    ]
    assert not res.pending
    for row in (0, 2):
        assert span_of(cells(pdf, row)[0]) == [3]
    assert "/A" not in cells(pdf, 1)[0]


HEADERS = ["H:Term", "H:Days", "H:Room"]


@pytest.mark.parametrize(
    "rows",
    [
        # a header on a divider row, on a footnote row, or in the middle of the table:
        # table-scope sets no scopes, so the widened table would fail 7.5-1
        [HEADERS, BODY[0], ["H:Spring"], BODY[1]],
        [HEADERS, *BODY, ["H:N/A means none"]],
        [["D:Title"], BODY[0], ["D:x", "H:y", "D:z"], BODY[1]],
    ],
)
def test_no_table_that_would_start_to_fail_7_5_1(tmp_path: Path, rows: list[list[str]]) -> None:
    res, pdf, path = run(Doc(rows), tmp_path)
    assert res == PassResult()
    with pikepdf.open(path) as before:
        for new, old in zip(pdf.objects, before.objects, strict=True):
            assert repr(new) == repr(old)


def test_headers_that_have_their_scope_need_nothing_from_table_scope(tmp_path: Path) -> None:
    # table-scope would refuse a header on a divider row, but with a scope 7.5-1 passes
    doc = Doc([HEADERS, BODY[0], ["H:Spring"], BODY[1]])
    for cell in [*doc.cells[0], *doc.cells[2]]:
        cell.A = Dictionary(O=Name.Table, Scope=Name.Column)
    res, _, _ = run(doc, tmp_path)
    assert res.changed


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    _, pdf, path = run(Doc(TITLED), tmp_path)
    save(pdf, tmp_path / "out.pdf")
    with pikepdf.open(tmp_path / "out.pdf") as again:
        assert TableSpanPass().apply(again, Context(path)) == PassResult()


@pytest.mark.parametrize(
    "rows",
    [
        BODY,  # already regular
        [["D:Title:1x3"], *BODY],  # already has the span
        [["D:"], *BODY],  # the lone cell has no content
        [["D:Title:1x2"], *BODY],  # the lone cell has another span
        [["D:Title:2x1"], ["D:b", "D:c"], ["D:d", "D:e", "D:f"], ["D:g", "D:h", "D:i"]],
        [["D:Title"], BODY[0]],  # one other row only
        [["D:T1"], ["D:T2"], ["D:T3"], ["D:T4"], ["D:T5"], *BODY],  # other rows under half
        [["D:Title"], *BODY, ["D:x", "D:y"]],  # another row is short
        [["D:Title"], ["D:a"], ["D:b"]],  # no row has two columns
        [["D:Title"], *BODY, ["D:x:2x1", "D:y", "D:z"]],  # a span past the last row
        [["D:Title"], *BODY, ["D:"]],  # an empty lone cell stays, so the table stays irregular
        # the row under a row span is not a lone cell: it would be widened over column 0
        [["D:a:2x1", "D:b", "D:c"], ["D:d"], ["D:e", "D:f", "D:g"]],
    ],
)
def test_tables_left_alone(tmp_path: Path, rows: list[list[str]]) -> None:
    res, pdf, path = run(Doc(rows), tmp_path)
    assert res == PassResult()
    with pikepdf.open(path) as before:
        for new, old in zip(pdf.objects, before.objects, strict=True):
            assert repr(new) == repr(old)


@pytest.mark.parametrize("value", ["0", "1,405", "$72.00", "*"])
def test_a_lone_value_is_not_widened(tmp_path: Path, value: str) -> None:
    # a total under its column, the empty cells beside it missing from the tags
    res, _, _ = run(Doc([["D:Title"], *BODY, [f"D:{value}"]]), tmp_path)
    assert res == PassResult()


def test_a_lone_blank_cell_with_content_is_widened(tmp_path: Path) -> None:
    res, _, _ = run(Doc([["D: "], *BODY]), tmp_path)
    assert res.changed


def test_a_page_that_cannot_be_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_: Any) -> Any:
        raise RuntimeError

    monkeypatch.setattr("pdfremedy.fixes._mcidtext.extract", fail)
    assert run(Doc(TITLED), tmp_path)[0] == PassResult()


def test_rows_under_a_row_span_count_it(tmp_path: Path) -> None:
    doc = Doc([["D:Title"], ["D:a:2x1", "D:b"], ["D:c"], ["D:d", "D:e"]])
    res, pdf, _ = run(doc, tmp_path)
    assert res.changed and span_of(cells(pdf, 0)[0]) == [2]
    assert span_of(cells(pdf, 2)[0]) == []


def test_row_groups_and_a_custom_role(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    head, body = doc.elem("THead", doc.table), doc.elem("TBody", doc.table)
    head.K = Array([doc.rows[0]])
    body.K = Array(doc.rows[1:])
    doc.table.K = Array([head, body])
    doc.cells[0][0].S = Name.Cell
    doc.root.RoleMap = Dictionary(Cell=Name.TD)
    res, _, _ = run(doc, tmp_path)
    assert res.changed


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d.cells[1][0].__setitem__("/S", Name.P),
        lambda d: d.rows[0].__setitem__("/K", Array([d.cells[0][0], 7])),
        lambda d: d.rows[1].__setitem__("/S", Name.P),
        lambda d: d.root.__setitem__("/RoleMap", Dictionary(TD=Name.TH)),
        # the same cell in two rows
        lambda d: d.rows[2].__setitem__("/K", Array([*d.cells[2][:2], d.cells[0][0]])),
        lambda d: d.cells[1][0].__setitem__("/A", Dictionary(O=Name.Table, ColSpan=Name.x)),
        lambda d: d.cells[1][0].__setitem__("/A", Dictionary(O=Name.Table, ColSpan=10**9)),
        lambda d: d.cells[1][0].__setitem__("/A", Dictionary(O=Name.Table, RowSpan=-1)),
        lambda d: d.cells[1][0].__setitem__("/A", Dictionary(O=Name.Table, ColSpan=1.5)),
        lambda d: d.cells[1][0].__setitem__(
            "/A", Array([Array([Dictionary(O=Name.Table, ColSpan=2)])])
        ),
        lambda d: d.cells[1][0].__setitem__(
            "/A", pikepdf.Stream(d.pdf, b"", O=Name.Table, ColSpan=2)
        ),
    ],
)
def test_unreadable_and_hostile_trees(tmp_path: Path, change: Any) -> None:
    doc = Doc(TITLED)
    change(doc)
    res, _, _ = run(doc, tmp_path)
    assert res == PassResult()


def test_nested_tables_are_left_alone(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    inner = doc.elem("Table", doc.cells[1][0])
    doc.cells[1][0].K = Array([inner])
    res, _, _ = run(doc, tmp_path)
    assert not res.changes


def test_cycles_end(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    doc.cells[0][0].K = Array([doc.cells[0][0]])  # no content, only itself
    res, _, _ = run(doc, tmp_path)
    assert not res.changes

    doc = Doc(TITLED)
    div = doc.elem("Div", doc.table)
    div.K = Array([div, *doc.rows])
    doc.table.K = Array([div])
    assert not run(doc, tmp_path)[0].changes


def test_content_as_an_mcr_or_an_object(tmp_path: Path) -> None:
    for kind in (Name.MCR, Name.OBJR):
        doc = Doc(TITLED)
        doc.cells[0][0].K = Dictionary(Type=kind, MCID=0)
        assert run(doc, tmp_path)[0].changed


def test_huge_spans_are_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    res, _, _ = run(Doc([["D:Title"], ["D:a:1x999", "D:b:1x999"], ["D:c:1x999"] * 2]), tmp_path)
    assert not res.changes  # wider than any span that can be read back
    monkeypatch.setattr("pdfremedy.fixes.table_scope.MAX_GRID", 100)
    res, _, _ = run(Doc([["D:t"], ["D:a:1x400", "D:b"], ["D:c:1x400", "D:d"]]), tmp_path)
    assert res == PassResult()


def test_attribute_objects_are_copied_and_shared_ones_not_edited(tmp_path: Path) -> None:
    doc = Doc([["D:Title"], BODY[0], ["D:Divider"], BODY[1], ["D:Last"], BODY[0]])
    shared = doc.pdf.make_indirect(Dictionary(O=Name.Table, ColSpan=1, Summary=String("s")))
    layout = doc.pdf.make_indirect(Dictionary(O=Name.Layout, Width=10))
    doc.cells[0][0].A = shared
    doc.cells[1][0].A = shared  # in a full row, so it keeps the shared object as it is
    doc.cells[2][0].A = Array([layout, 0, shared, 3])  # revision numbers
    doc.cells[4][0].A = layout
    res, pdf, _ = run(doc, tmp_path)
    assert res.changed
    first, other, divider, last = (cells(pdf, r)[0] for r in (0, 1, 2, 4))
    assert int(other.A.ColSpan) == 1 and other.A.objgen != (0, 0)
    assert int(first.A.ColSpan) == 3 and first.A.Summary == String("s")
    assert divider.A[0].Width == 10 and divider.A[1] == 0 and divider.A[3] == 3
    assert int(divider.A[2].ColSpan) == 3 and len(divider.A) == 4
    assert last.A[0].Width == 10 and "/ColSpan" not in last.A[0] and span_of(last) == [3]


def test_a_table_object_without_a_span_keeps_its_other_keys(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    doc.cells[0][0].A = Dictionary(O=Name.Table, Scope=Name.Column)
    _, pdf, _ = run(doc, tmp_path)
    a = cells(pdf, 0)[0].A
    assert a.Scope == Name.Column and int(a.ColSpan) == 3


def test_spans_from_a_class_map(tmp_path: Path) -> None:
    doc = Doc([["D:Title"], ["D:ab"], BODY[1]])
    doc.cells[1][0].C = Name.wide
    doc.root.ClassMap = Dictionary(wide=Dictionary(O=Name.Table, ColSpan=3))
    res, pdf, _ = run(doc, tmp_path)
    assert not res.changes  # one other row covering 3 is not enough (ab is a lone cell)

    doc = Doc([["D:Title"], BODY[0], ["D:x", "D:y"], BODY[1]])
    doc.cells[2][0].C = Array([Name.two, 0])
    doc.root.ClassMap = Dictionary(two=Dictionary(O=Name.Table, ColSpan=2))
    res, pdf, _ = run(doc, tmp_path)
    assert res.changed and span_of(cells(pdf, 0)[0]) == [3]
    assert pdf.Root.StructTreeRoot.ClassMap.two.ColSpan == 2


def test_a_lone_cell_with_a_span_from_its_class_is_left_alone(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    doc.cells[0][0].C = Name.one
    doc.root.ClassMap = Dictionary(one=Dictionary(O=Name.Table, ColSpan=1))
    assert run(doc, tmp_path)[0] == PassResult()


def test_table_scope_works_on_the_result(tmp_path: Path) -> None:
    doc = Doc([["H:Courses:1x1"], ["H:Term", "H:Days", "H:Room"], ["D:a", "D:b", "D:c"]])
    res, pdf, _ = run(doc, tmp_path)
    assert res.changed
    save(pdf, tmp_path / "mid.pdf")
    with pikepdf.open(tmp_path / "mid.pdf") as mid:
        res = TableScopePass().apply(mid, Context(tmp_path / "mid.pdf"))
        assert res.changes[0].message == "Set /Scope on 4 table header cell(s)."
        assert not res.pending
        assert [c.A[-1].Scope if isinstance(c.A, Array) else c.A.Scope for c in cells(mid, 0)] == [
            Name.Column
        ]


def test_untagged_document(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, "q Q")
    path = save(pdf, tmp_path / "in.pdf")
    with pikepdf.open(path) as opened:
        assert TableSpanPass().apply(opened, Context(path)) == PassResult()

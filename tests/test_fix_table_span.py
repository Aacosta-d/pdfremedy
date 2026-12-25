"""The table-span pass."""

from __future__ import annotations

import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save, tagged_at
from pikepdf import Array, Dictionary, Name, String
from test_fix_table_scope import Doc

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes.table_scope import TableScopePass
from pdfremedy.fixes.table_span import TableSpanPass

BODY = [["D:a", "D:b", "D:c"], ["D:d", "D:e", "D:f"]]
TITLED = [["D:Title"], *BODY]


def run(doc: Doc, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf, Path]:
    folder = Path(tempfile.mkdtemp(dir=tmp_path))  # Windows cannot replace a file that is open
    path = save(doc.pdf, folder / "in.pdf")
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


def test_content_as_an_mcr(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    doc.cells[0][0].K = Dictionary(Type=Name.MCR, MCID=0, Pg=doc.page.obj)
    assert run(doc, tmp_path)[0].changed


def test_content_under_a_child_element(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    para = doc.elem("P", doc.cells[0][0])
    para.K = 0
    doc.cells[0][0].K = Array([para])
    assert run(doc, tmp_path)[0].changed


def _no_page(doc: Doc) -> None:
    for elem in (doc.cells[0][0], doc.rows[0], doc.table, doc.doc):
        del elem.Pg


def _drawing(doc: Doc) -> None:
    data = doc.page.Contents.read_bytes() + b" /TD <</MCID 99>> BDC 300 640 8 8 re f EMC"
    doc.page.Contents = doc.pdf.make_stream(data)
    doc.cells[0][0].K = 99


def _in_a_form(doc: Doc) -> None:
    form = doc.pdf.make_stream(b"", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 1, 1])
    doc.cells[0][0].K = Dictionary(Type=Name.MCR, MCID=0, Stm=form, Pg=doc.page.obj)


@pytest.mark.parametrize(
    "change",
    [
        _no_page,
        _drawing,
        _in_a_form,
        lambda d: d.cells[0][0].__setitem__("/K", Dictionary(Type=Name.OBJR, Obj=d.page.obj)),
        # text and an object, text and an MCID that shows none
        lambda d: d.cells[0][0].__setitem__("/K", Array([0, Dictionary(Type=Name.OBJR)])),
        lambda d: d.cells[0][0].__setitem__("/K", Array([0, Dictionary(MCID=0)])),
        lambda d: d.cells[0][0].__setitem__("/K", Array([0, Array([0])])),
        lambda d: d.cells[0][0].__setitem__("/Pg", d.pdf.make_indirect(Dictionary())),
    ],
)
def test_a_lone_cell_whose_content_is_not_all_page_text(tmp_path: Path, change: Any) -> None:
    doc = Doc(TITLED)
    change(doc)
    assert run(doc, tmp_path)[0] == PassResult()


@pytest.mark.parametrize(
    ("title", "widened"), [("Title", True), ("72", False), (" ", False), (None, False)]
)
def test_shading_beside_the_text(tmp_path: Path, title: str | None, widened: bool) -> None:
    # None: the drawing alone
    doc = Doc([[f"D:{title or ''}"], *BODY])
    data = doc.page.Contents.read_bytes() + b" /TD <</MCID 99>> BDC 300 640 8 8 re f EMC"
    doc.page.Contents = doc.pdf.make_stream(data)
    doc.cells[0][0].K = 99 if title is None else Array([99, 0])
    assert run(doc, tmp_path)[0].changed is widened


# BODY is drawn with its columns at x = 40, 150 and 260; its text ends near 266. Text is 10 pt
# Helvetica, in which an M is 8.33 points wide.
FULL = [(40, 660), (150, 660), (260, 660), (40, 640), (150, 640), (260, 640)]


@pytest.mark.parametrize(
    ("title", "x", "widened"),
    [
        ("Seminar", 40, True),  # where the first column starts
        ("Seminar", 20, True),  # before it
        ("Seminar", 150, False),  # the next line of a text in the second column
        ("Seminar", 100, False),  # in no column's line, and not centred
        ("MMMM", 136, True),  # centred: its middle is at 153
        ("MMMM", 120, False),
        ("M" * 16, 150, True),  # wider than the column it starts in: it ends at 283
        ("M" * 16, 60, True),
        ("M" * 9, 150, False),  # ends at 225, inside its column
        # a wrapped line that happens to be centred: in line with a later column
        ("M" * 1, 150, False),
    ],
)
def test_where_the_lone_text_starts(tmp_path: Path, title: str, x: int, widened: bool) -> None:
    doc = Doc([[f"D:{title}"], *BODY], at=[(x, 700), *FULL])
    assert run(doc, tmp_path)[0].changed is widened


def test_one_wrapped_line_leaves_the_whole_table(tmp_path: Path) -> None:
    rows = [["D:Title"], BODY[0], ["D:Seminar"], BODY[1]]
    at = [(40, 700), *FULL[:3], (150, 650), *FULL[3:]]
    assert run(Doc(rows, at=at), tmp_path)[0] == PassResult()


def test_columns_that_cannot_be_placed(tmp_path: Path) -> None:
    for body in ([["D:", "D:", "D:"]] * 2, [["D:", "D:b", "D:c"]] * 2, [["D:a", "D:", "D:"]] * 2):
        assert run(Doc([["D:Title"], *body]), tmp_path)[0] == PassResult()


@pytest.mark.parametrize(("x", "widened"), [(40, True), (150, False)])
def test_columns_are_read_on_the_page_of_the_lone_text(
    tmp_path: Path, x: int, widened: bool
) -> None:
    # the lone cell is on page 2, where the columns start at 140 and 250
    doc = Doc([["D:"], *BODY, *BODY], at=[*FULL, (140, 660), (250, 660), (290, 660)] * 2)
    second = add_page(
        doc.pdf,
        tagged_at(0, x + 100, 700, "Seminar")
        + tagged_at(1, 140, 660, "a")
        + tagged_at(2, 250, 660, "b"),
    )
    doc.cells[0][0].K = 0
    doc.cells[0][0].Pg = second.obj
    for cell, mcid in ((doc.cells[3][0], 1), (doc.cells[3][1], 2)):
        cell.K = mcid
        cell.Pg = second.obj
    assert run(doc, tmp_path)[0].changed is widened


@pytest.mark.parametrize(("text", "widened"), [("(cid:26)", False), ("Week (cid:26)", True)])
def test_codes_with_no_unicode_are_not_letters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, widened: bool
) -> None:
    real = _mcidtext.extract

    def unnamed(path: Path, pages: dict[int, int]) -> dict[int, _mcidtext.PageGlyphs]:
        return {
            i: replace(p, glyphs=[replace(g, text=text) if g.mcid == 0 else g for g in p.glyphs])
            for i, p in real(path, pages).items()
        }

    monkeypatch.setattr(_mcidtext, "extract", unnamed)
    assert run(Doc(TITLED), tmp_path)[0].changed is widened


def _bad(source: bytes) -> Any:
    return pikepdf.Object.parse(source)


def test_a_key_that_is_not_utf_8_is_copied(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    doc.cells[0][0].A = _bad(b"<< /O /Table /#ff 1 >>")
    res, pdf, _ = run(doc, tmp_path)
    assert res.changed
    a = cells(pdf, 0)[0].A
    assert int(a.ColSpan) == 3 and len(a) == 3


@pytest.mark.parametrize("row", [0, 1])
def test_a_class_name_that_is_not_utf_8(tmp_path: Path, row: int) -> None:
    doc = Doc(TITLED)
    doc.cells[row][0].C = _bad(b"/#ff")
    res, pdf, path = run(doc, tmp_path)
    assert res == PassResult()
    assert TableScopePass().apply(pdf, Context(path)) == PassResult()


def test_table_scope_reports_a_header_with_such_a_class(tmp_path: Path) -> None:
    doc = Doc([["H:a", "H:b"], ["D:c", "D:d"]])
    doc.cells[0][0].C = _bad(b"/#ff")
    path = save(doc.pdf, tmp_path / "in.pdf")
    with pikepdf.open(path) as pdf:
        res = TableScopePass().apply(pdf, Context(path))
    assert not res.changes and "class name" in res.pending[0].message


def test_a_type_that_is_not_utf_8(tmp_path: Path) -> None:
    doc = Doc(TITLED)
    doc.doc.K = Array([doc.table, doc.elem("P", doc.doc)])
    doc.doc.K[1].S = _bad(b"/#ff")
    res, pdf, path = run(doc, tmp_path)
    assert res.changed
    assert TableScopePass().apply(pdf, Context(path)) == PassResult()


def test_nothing_is_written_to_a_table_if_one_cell_cannot_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    def fail_second(value: Any) -> Any:
        calls.append(value)
        if len(calls) == 2:
            raise RuntimeError
        return value.__copy__()

    doc = Doc([["D:Title"], BODY[0], ["D:Spring"], BODY[1]])
    for row in (0, 2):
        doc.cells[row][0].A = Dictionary(O=Name.Table)
    monkeypatch.setattr("pdfremedy.fixes.table_span.copy.copy", fail_second)
    res, pdf, _ = run(doc, tmp_path)
    assert res == PassResult() and len(calls) == 2
    assert all(span_of(cells(pdf, row)[0]) == [] for row in (0, 2))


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

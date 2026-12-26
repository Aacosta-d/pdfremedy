"""table-span: the /ColSpan that ruling lines prove, and empty rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import save
from pikepdf import Array, Dictionary, Name, String
from test_fix_table_scope import Doc

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.table_span import TableSpanPass

# Doc puts column n at x = 40 + 110 n and row r on the baseline 700 - 20 r
LEFT = [36, 146, 256, 366]


def lines(*rows: list[int]) -> str:
    """The vertical borders of each row: thin filled rectangles at these x, meeting."""
    return "".join(f"\n{x} {695 - 20 * r} 0.5 20 re f" for r, xs in enumerate(rows) for x in xs)


FULL = LEFT
MERGED = [36, 146, 366]  # the second cell covers two columns
ONE = [36, 366]
ROWS = [["D:a", "D:b", "D:c"], ["D:d", "D:e"], ["D:f", "D:g", "D:h"], ["D:i", "D:j"]]
GRID = [FULL, MERGED, FULL, MERGED]


def run(doc: Doc, borders: str, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf]:
    page = doc.pdf.pages[0]
    content = page.obj.Contents.read_bytes() + borders.encode()
    page.obj.Contents = doc.pdf.make_stream(content)
    path = save(doc.pdf, tmp_path / "in.pdf")
    pdf = pikepdf.open(path)
    return TableSpanPass().apply(pdf, Context(path)), pdf


def table(pdf: pikepdf.Pdf) -> Any:
    return pdf.Root.StructTreeRoot.K[0].K[0]


def spans(pdf: pikepdf.Pdf) -> list[list[int]]:
    return [[int(c.A.ColSpan) if "/A" in c else 1 for c in row.K] for row in table(pdf).K]


def test_lines_give_the_spans(tmp_path: Path) -> None:
    result, pdf = run(Doc(ROWS), lines(*GRID), tmp_path)
    assert [n.message for n in result.changes] == [
        "Set /ColSpan on 2 cell(s) as the ruling lines show, in 1 table(s)."
    ]
    assert spans(pdf) == [[1, 1, 1], [1, 2], [1, 1, 1], [1, 2]]


@pytest.mark.parametrize(
    "borders",
    [
        "",  # no lines
        lines(ONE, ONE, ONE, ONE),  # only the outer border
        lines(FULL, FULL, FULL, MERGED),  # a row with more spaces than cells
        lines(FULL, [36, 366], FULL, MERGED),  # fewer
        lines(FULL, [36, 160, 366], FULL, MERGED),  # the text of a cell crosses a line
        lines(FULL, MERGED, FULL, [36, 146, 340]),  # a row short of the right edge
    ],
)
def test_lines_that_do_not_prove_it(tmp_path: Path, borders: str) -> None:
    result, pdf = run(Doc(ROWS), borders, tmp_path)
    assert result == PassResult()
    assert spans(pdf) == [[1, 1, 1], [1, 1], [1, 1, 1], [1, 1]]


def test_another_col_span_is_held(tmp_path: Path) -> None:
    doc = Doc(ROWS)
    doc.cells[1][0].A = Dictionary(O=Name.Table, ColSpan=2)
    assert run(doc, lines(*GRID), tmp_path)[0] == PassResult()


def test_a_row_span_is_held(tmp_path: Path) -> None:
    doc = Doc(ROWS)
    doc.cells[0][0].A = Dictionary(O=Name.Table, RowSpan=2)
    assert run(doc, lines(*GRID), tmp_path)[0] == PassResult()


@pytest.mark.parametrize(
    ("neighbour", "done"), [(["D:k", "D:l"], True), (["D:k", "D:l", "D:m"], False)]
)
def test_a_row_with_no_text(tmp_path: Path, neighbour: list[str], done: bool) -> None:
    doc = Doc([ROWS[0], ROWS[1], ["D:", "D:"], neighbour, ROWS[2]])
    grid = [FULL, MERGED, MERGED, FULL if len(neighbour) == 3 else MERGED, FULL]
    result, pdf = run(doc, lines(*grid), tmp_path)
    assert bool(result.changes) is done
    if done:
        assert spans(pdf)[2] == [1, 2]


def test_an_empty_row_goes(tmp_path: Path) -> None:
    result, pdf = run(Doc([[], ["D:a", "D:b"], ["D:c", "D:d"]]), "", tmp_path)
    assert [n.message for n in result.changes] == ["Removed 1 empty table row(s)."]
    assert len(table(pdf).K) == 2


def test_an_empty_row_that_something_refers_to_stays(tmp_path: Path) -> None:
    doc = Doc([[], ["D:a", "D:b"], ["D:c", "D:d"]])
    doc.doc.Ref = Array([doc.rows[0]])
    assert run(doc, "", tmp_path)[0] == PassResult()


@pytest.mark.parametrize("key", ["/ID", "/Alt"])
def test_an_empty_row_with_something_to_say_stays(tmp_path: Path, key: str) -> None:
    doc = Doc([[], ["D:a", "D:b"], ["D:c", "D:d"]])
    doc.rows[0][key] = String("x")
    assert run(doc, "", tmp_path)[0] == PassResult()


def test_an_empty_row_stays_in_a_table_that_stays_irregular(tmp_path: Path) -> None:
    result, pdf = run(Doc([[], ["D:a", "D:b"], ["D:c", "D:d", "D:e"]]), "", tmp_path)
    assert result == PassResult()
    assert len(table(pdf).K) == 3


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([[], ["D:a", "D:b"]], "fewer than two rows would be left"),
        ([[], ["D:a:1x2"], ["D:c", "D:d"]], "nothing shows to be right"),
        ([["D:a:2x1", "D:b"], [], ["D:c"]], "may cover it"),
    ],
)
def test_an_empty_row_that_hides_a_doubt_stays(
    tmp_path: Path, rows: list[list[str]], reason: str
) -> None:
    result, pdf = run(Doc(rows), "", tmp_path)
    assert not result.changes
    assert [reason in n.message for n in result.pending] == [True]
    assert len(table(pdf).K) == len(rows)

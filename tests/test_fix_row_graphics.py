"""The row-graphics pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, render, save, tagged_at
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY
from pdfremedy.fixes.row_graphics import RowGraphicsPass

RULING = "0.5 g 72 600 200 0.5 re f 72 560 200 30 re f 0 G 72 500 200 40 re S"


def doc(tmp_path: Path, drawn: str, *, kind: str = "Span") -> pikepdf.Pdf:
    """A saved and reopened table of one row: a cell with text (MCID 0) and an element of type
    ``kind`` whose marked content (MCID 1) is ``drawn``."""
    pdf = new_pdf()
    content = f"{tagged_at(0, 72, 700, 'Cell', 'TD')}\n/P <</MCID 1>> BDC {drawn} EMC"
    page = add_page(pdf, content)
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))

    def elem(tag: str, parent: Any, **extra: Any) -> Any:
        return pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name(f"/{tag}"), P=parent, **extra)
        )

    table = elem("Table", root)
    row = elem("TR", table)
    cell = elem("TD", row, Pg=page.obj, K=0)
    stray = elem(kind, row, Pg=page.obj, K=1)
    row.K = Array([cell, stray])
    table.K = Array([row])
    root.K = Array([table])
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array([0, Array([cell, stray])])))
    root.ParentTreeNextKey = 1
    page.obj.StructParents = 0
    pdf.Root.StructTreeRoot = root
    return pikepdf.open(save(pdf, tmp_path / "in.pdf"))


def run(pdf: pikepdf.Pdf) -> PassResult:
    return RowGraphicsPass().apply(pdf, Context(Path(pdf.filename)))


def row(pdf: pikepdf.Pdf) -> Any:
    return pdf.Root.StructTreeRoot.K[0].K[0]


def tags(pdf: pikepdf.Pdf) -> list[str]:
    return [
        str(i.operands[0])
        for i in pikepdf.parse_content_stream(pdf.pages[0])
        if str(i.operator) in ("BMC", "BDC")
    ]


@pytest.mark.parametrize(
    ("drawn", "kind"),
    [(RULING, "Span"), (RULING, "Artifact"), ("0.5 g", "P"), ("72 600 9 9 re W n", "Span")],
)
def test_lines_and_shading_become_artifacts(tmp_path: Path, drawn: str, kind: str) -> None:
    pdf = doc(tmp_path, drawn, kind=kind)
    result = run(pdf)
    assert result.changes and not result.pending
    assert [str(k.S) for k in row(pdf).K] == ["/TD"]
    slots = pdf.Root.StructTreeRoot.ParentTree.Nums[1]
    assert slots[1] is None and slots[0].objgen == row(pdf).K[0].objgen
    assert tags(pdf) == ["/TD", "/Artifact"]
    again = run(pdf)
    assert not again.changes and not again.pending


@pytest.mark.parametrize(
    "drawn",
    [
        "BT /F1 9 Tf 72 600 Td (word) Tj ET",
        "72 600 m 100 640 l S",  # slanted
        "72 600 m 80 640 90 640 100 600 c f",  # curve
        "72 600 8 8 re f",  # a small square may be a bullet or a box
        "72 600 8 8 re S",
        "q 20 0 0 20 72 600 cm /Im Do Q",
        "/Sh sh",
        "/Pattern cs /P1 scn 72 600 200 40 re f",
        "BI /W 1 /H 1 /CS /G /BPC 8 ID x EI",
        "/Span <</MCID 2>> BDC 72 600 200 0.5 re f EMC",
    ],
)
def test_anything_else_is_held(tmp_path: Path, drawn: str) -> None:
    pdf = doc(tmp_path, drawn)
    result = run(pdf)
    assert not result.changes and result.pending
    assert len(row(pdf).K) == 2


@pytest.mark.parametrize("key", ["/Alt", "/ActualText", "/E", "/ID"])
def test_described_element_is_held(tmp_path: Path, key: str) -> None:
    pdf = doc(tmp_path, RULING)
    row(pdf).K[1][key] = String("x")
    assert not run(pdf).changes


def test_marked_content_used_twice_is_held(tmp_path: Path) -> None:
    pdf = doc(tmp_path, RULING)
    row(pdf).K[0].K = Array([0, 1])
    assert not run(pdf).changes


def test_disagreeing_parent_tree_is_held(tmp_path: Path) -> None:
    pdf = doc(tmp_path, RULING)
    slots = pdf.Root.StructTreeRoot.ParentTree.Nums[1]
    slots[1] = slots[0]
    assert not run(pdf).changes


@pytest.mark.needs_pdftoppm
def test_looks_the_same(tmp_path: Path) -> None:
    src = Path(doc(tmp_path, RULING).filename)
    out = tmp_path / "out.pdf"
    assert run_pipeline([REGISTRY["row-graphics"]()], src, out).changed
    assert render(out) == render(src)


@pytest.mark.verapdf
def test_verapdf(tmp_path: Path) -> None:
    from test_fix_verapdf import failed_rules

    src = Path(doc(tmp_path, RULING).filename)
    before = failed_rules(src)
    assert "7.2-10" in before
    out = tmp_path / "out.pdf"
    run_pipeline([REGISTRY["row-graphics"]()], src, out)
    assert "7.2-10" not in failed_rules(out)
    assert failed_rules(out) <= before

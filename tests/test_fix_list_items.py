"""The list-items pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save, tagged_at
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY
from pdfremedy.fixes.list_items import ListItemsPass


def doc(tmp_path: Path, kids: list[Any], *, item_pg: bool = True) -> pikepdf.Pdf:
    """A saved and reopened file with one list of one item. ``kids`` of the LI: a type name for
    an element with text, or an int for marked content listed directly."""
    pdf = new_pdf()
    page = add_page(pdf, "")
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))

    def elem(kind: str, parent: Any) -> Any:
        return pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name(f"/{kind}"), P=parent, K=Array([]))
        )

    top = elem("Document", root)
    lst = elem("L", top)
    item = elem("LI", lst)
    if item_pg:
        item.Pg = page.obj
    texts: list[str] = []
    children: list[Any] = []
    for i, kind in enumerate(kids):
        texts.append(tagged_at(i, 72, 700 - 20 * i, f"Text {i}"))
        if isinstance(kind, int):
            children.append(i)
            continue
        child = elem(kind, item)
        child.Pg = page.obj
        child.K = Array([i])
        children.append(child)
    item.K = Array(children)
    lst.K = Array([item])
    top.K = Array([lst])
    root.K = Array([top])
    page.obj.Contents = pdf.make_stream("\n".join(texts).encode())
    pdf.Root.StructTreeRoot = root
    return pikepdf.open(save(pdf, tmp_path / "in.pdf"))


def run(pdf: pikepdf.Pdf) -> PassResult:
    return ListItemsPass().apply(pdf, Context(Path(pdf.filename)))


def li(pdf: pikepdf.Pdf) -> Any:
    return pdf.Root.StructTreeRoot.K[0].K[0].K[0]


def shape(elem: Any) -> list[Any]:
    out: list[Any] = []
    for kid in elem.K:
        if isinstance(kid, int):
            out.append(kid)
            continue
        assert kid.P.objgen == elem.objgen
        inner = shape(kid)
        kind = str(kid.S)[1:]
        out.append((kind, inner) if kind == "LBody" else kind)
    return out


@pytest.mark.parametrize(
    ("kids", "after"),
    [
        (["Lbl", "LBody", "Form"], ["Lbl", ("LBody", [1, "Form"])]),
        (["Lbl", "P", "LBody", "P", "L"], ["Lbl", ("LBody", ["P", 2, "P", "L"])]),
        (["LBody", "Figure", 2], [("LBody", [0, "Figure"]), 2]),
        (["Lbl", "P", "Form"], ["Lbl", ("LBody", ["P", "Form"])]),
        ([0, "Form"], [0, ("LBody", ["Form"])]),
    ],
)
def test_moves_into_the_body(tmp_path: Path, kids: list[Any], after: list[Any]) -> None:
    pdf = doc(tmp_path, kids)
    result = run(pdf)
    assert result.changes and not result.pending
    assert shape(li(pdf)) == after
    again = run(pdf)
    assert not again.changes and not again.pending


@pytest.mark.parametrize(
    "kids",
    [
        ["Figure", "Lbl", "LBody"],  # would cross the label
        ["Lbl", "LBody", "Lbl", "P"],
        ["LBody", 1, "P"],  # would cross marked content
        ["LBody", "P", "LBody"],
        ["Lbl", "LBody", "LI"],
        ["Lbl", "LBody", "Unknown"],
        ["Lbl", "P", 2, "P"],  # no body, in two pieces
        ["P", "Lbl"],
    ],
)
def test_holds(tmp_path: Path, kids: list[Any]) -> None:
    pdf = doc(tmp_path, kids)
    before = shape(li(pdf))
    result = run(pdf)
    assert not result.changes and len(result.pending) == 1
    assert shape(li(pdf)) == before


def test_replaced_body_text_is_left_alone(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["LBody", "P"])
    li(pdf).K[0].ActualText = String("other")
    result = run(pdf)
    assert not result.changes and result.pending


def test_moved_element_keeps_its_page(tmp_path: Path) -> None:
    """An element with no /Pg of its own takes it from above: the new parent's must not win."""
    pdf = doc(tmp_path, ["LBody", "P"])
    other = add_page(pdf, "")
    body, extra = li(pdf).K[0], li(pdf).K[1]
    body.Pg = other.obj
    del extra["/Pg"]
    assert run(pdf).changes
    assert li(pdf).K[0].K[1].Pg.objgen == li(pdf).Pg.objgen


def test_unknown_page_is_left_alone(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["LBody", "P"], item_pg=False)
    del li(pdf).K[1]["/Pg"]
    result = run(pdf)
    assert not result.changes and result.pending


@pytest.mark.verapdf
def test_verapdf(tmp_path: Path) -> None:
    from test_fix_verapdf import failed_rules

    src = Path(doc(tmp_path, ["Lbl", "LBody", "P"]).filename)
    before = failed_rules(src)
    assert "7.2-20" in before
    out = tmp_path / "out.pdf"
    run_pipeline([REGISTRY["list-items"]()], src, out)
    assert failed_rules(out) == before - {"7.2-20"}

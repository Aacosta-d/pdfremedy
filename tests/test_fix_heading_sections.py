"""The heading-sections pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save, tagged_at
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import Context, PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY
from pdfremedy.fixes.heading_sections import HeadingSectionsPass


def doc(tmp_path: Path, shape: list[Any], roles: dict[str, str] | None = None) -> pikepdf.Pdf:
    """A saved and reopened tagged file. ``shape`` lists the kids of the Document: a type name
    for an element with text, ``(type, kids)`` for one with elements, or an int for marked
    content listed directly."""
    pdf = new_pdf()
    page = add_page(pdf, "")
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    texts: list[str] = []

    def make(spec: Any, parent: Any) -> Any:
        if isinstance(spec, int):
            return spec
        kind, kids = (spec, None) if isinstance(spec, str) else spec
        elem = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name(f"/{kind}"), P=parent))
        if kids is None:
            elem.Pg = page.obj
            elem.K = len(texts)
            texts.append(tagged_at(len(texts), 72, 700 - 20 * len(texts), f"Text {kind}"))
        else:
            elem.K = Array([make(kid, elem) for kid in kids])
        return elem

    root.K = Array([make(("Document", shape), root)])
    page.obj.Contents = pdf.make_stream("\n".join(texts).encode())
    if roles:
        root.RoleMap = Dictionary({f"/{k}": Name(f"/{v}") for k, v in roles.items()})
    pdf.Root.StructTreeRoot = root
    return pikepdf.open(save(pdf, tmp_path / "in.pdf"))


def run(pdf: pikepdf.Pdf) -> PassResult:
    return HeadingSectionsPass().apply(pdf, Context(Path(pdf.filename)))


def shape(elem: Any) -> list[Any]:
    out: list[Any] = []
    for kid in elem.K:
        if isinstance(kid, int):
            out.append(kid)
            continue
        assert kid.P.objgen == elem.objgen
        out.append(
            (str(kid.S)[1:], shape(kid)) if isinstance(kid.K, pikepdf.Array) else str(kid.S)[1:]
        )
    return out


def top(pdf: pikepdf.Pdf) -> list[Any]:
    return shape(pdf.Root.StructTreeRoot.K[0])


def test_each_heading_gets_a_section(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["Figure", "H", "P", ("Sect", ["H", "P"]), "H", "P", ("Div", ["P"])])
    result = run(pdf)
    assert result.changes and not result.pending
    assert top(pdf) == [
        "Figure",
        ("Sect", ["H", "P", ("Sect", ["H", "P"])]),
        ("Sect", ["H", "P", ("Div", ["P"])]),
    ]
    again = run(pdf)
    assert not again.changes and not again.pending


def test_nested_nodes_and_role_map(tmp_path: Path) -> None:
    pdf = doc(tmp_path, [("Story", ["Head", "P", "Head"])], {"Story": "Sect", "Head": "H"})
    assert run(pdf).changes
    assert top(pdf) == [("Story", [("Sect", ["Head", "P"]), ("Sect", ["Head"])])]


def test_several_headings_under_the_root(tmp_path: Path) -> None:
    pdf = doc(tmp_path, [])
    root = pdf.Root.StructTreeRoot
    elems = [
        pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.H, P=root)) for _ in range(2)
    ]
    root.K = Array(elems)
    assert run(pdf).changes
    assert [str(k.S) for k in root.K] == ["/Sect", "/Sect"]
    assert [k.P.objgen for k in root.K] == [root.objgen] * 2


@pytest.mark.parametrize(
    "kids",
    [
        ["H", "H", "H2"],  # also numbered headings
        [("TD", ["H", "H"])],  # not a section
        ["H", 7, "H"],  # marked content listed directly
        ["H", "Caption", "H"],  # needs the parent it has
        [("Sect", ["H"]), "H", "H"],  # the first would end up level with the ones below it
        [("Sect", ["H", "H"]), ("Sect", ["H"])],  # one section's headings would go deeper
    ],
)
def test_holds(tmp_path: Path, kids: list[Any]) -> None:
    pdf = doc(tmp_path, kids)
    before = top(pdf)
    result = run(pdf)
    assert not result.changes
    assert len(result.pending) == 1
    assert top(pdf) == before


@pytest.mark.parametrize("kids", [["H", "P"], ["H1", "H1"], [("Sect", ["H"]), ("Sect", ["H"])]])
def test_nothing_to_do(tmp_path: Path, kids: list[Any]) -> None:
    result = run(doc(tmp_path, kids))
    assert not result.changes and not result.pending


def test_shared_element_is_left_alone(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["H", "H"])
    top_elem = pdf.Root.StructTreeRoot.K[0]
    top_elem.K.append(top_elem)
    result = run(pdf)
    assert not result.changes and result.pending


@pytest.mark.verapdf
def test_verapdf(tmp_path: Path) -> None:
    from test_fix_verapdf import failed_rules

    src = Path(doc(tmp_path, ["H", "P", "H"]).filename)
    before = failed_rules(src)
    assert "7.4.4-1" in before
    out = tmp_path / "out.pdf"
    run_pipeline([REGISTRY["heading-sections"]()], src, out)
    assert failed_rules(out) == before - {"7.4.4-1"}

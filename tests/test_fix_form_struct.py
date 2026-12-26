"""The form-struct pass."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pikepdf
from builders import StructDoc, tagged_at
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.form_struct import FormStructPass

TEXT = tagged_at(0, 40, 700, "Name") + tagged_at(1, 40, 600, "Elsewhere")


def widget(
    doc: StructDoc, rect: Sequence[float], *, key: int | None = None, flags: int = 4
) -> pikepdf.Object:
    annot = doc.pdf.make_indirect(
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            FT=Name.Tx,
            T=String(f"field{len(doc.pdf.pages[0].obj.get('/Annots', []))}"),
            Rect=Array(list(rect)),
            F=flags,
        )
    )
    if "/Annots" not in doc.page.obj:
        doc.page.obj.Annots = Array()
    doc.page.obj.Annots.append(annot)
    if "/AcroForm" not in doc.pdf.Root:
        doc.pdf.Root.AcroForm = Dictionary(Fields=Array())
    doc.pdf.Root.AcroForm.Fields.append(annot)
    if key is not None:
        annot.StructParent = key
    return annot


def entry(doc: StructDoc, key: int, elem: Any) -> None:
    doc.nums += [key, elem]
    doc.next_key = max(doc.next_key, key + 1)
    doc.flush()


def form(doc: StructDoc, parent: Any, kids: list[Any], **extra: Any) -> pikepdf.Object:
    elem = doc.pdf.make_indirect(
        Dictionary(Type=Name.StructElem, S=Name.Form, P=parent, Pg=doc.page.obj, **extra)
    )
    elem.K = Array(kids)
    parent.K.append(elem)
    return elem


def shared_form(doc: StructDoc, count: int, **extra: Any) -> pikepdf.Object:
    annots = [widget(doc, [100 + 60 * i, 690, 150 + 60 * i, 712], key=i + 1) for i in range(count)]
    elem = form(doc, doc.doc, [doc.objr(a) for a in annots], **extra)
    for i in range(count):
        entry(doc, i + 1, elem)
    return elem


def run(doc: StructDoc, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf]:
    path = doc.save(tmp_path / "in.pdf")
    pdf = pikepdf.open(path)
    return FormStructPass().apply(pdf, Context(path)), pdf


def again(pdf: pikepdf.Pdf, tmp_path: Path) -> None:
    """A second run changes nothing."""
    path = tmp_path / "out.pdf"
    pdf.save(path)
    with pikepdf.open(path) as second:
        assert not FormStructPass().apply(second, Context(path)).changes


def shape(elem: Any) -> Any:
    """``[type, kid, ...]``: MCIDs as numbers, object references as ``@field``."""
    if isinstance(elem, int):
        return elem
    if elem.get("/Type") == Name.OBJR:
        return f"@{elem.Obj.T}"
    if elem.get("/Type") == Name.MCR:
        return f"mcr{elem.MCID}"
    kids = elem.get("/K", Array())
    kids = list(kids) if isinstance(kids, pikepdf.Array) else [kids]
    return [str(elem.S)[1:], *[shape(k) for k in kids]]


def entries(pdf: pikepdf.Pdf) -> pikepdf.NumberTree:
    return pikepdf.NumberTree(pdf.Root.StructTreeRoot.ParentTree)


def tops(pdf: pikepdf.Pdf) -> list[Any]:
    """The shapes of the Document element's kids, without the two text paragraphs."""
    return [shape(k) for k in pdf.Root.StructTreeRoot.K[0].K][2:]


def assert_entries_agree(pdf: pikepdf.Pdf) -> None:
    """Each widget's /ParentTree entry holds its OBJR."""
    for annot in pdf.pages[0].obj.Annots:
        elem = entries(pdf)[int(annot.StructParent)]
        kids = list(elem.K) if isinstance(elem.K, pikepdf.Array) else [elem.K]
        assert any(
            isinstance(k, pikepdf.Dictionary)
            and k.get("/Obj") is not None
            and k.Obj.objgen == annot.objgen
            for k in kids
        )


# ---- case 1: a Form that holds several fields


def test_shared_form_is_split(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    shared_form(doc, 3, ID=String("f1"))
    res, pdf = run(doc, tmp_path)
    assert tops(pdf) == [["Form", "@field0"], ["Form", "@field1"], ["Form", "@field2"]]
    kids = pdf.Root.StructTreeRoot.K[0].K
    assert kids[2].ID == "f1" and "/ID" not in kids[3]
    assert_entries_agree(pdf)
    assert [(c.message, c.page) for c in res.changes] == [
        ("Gave 2 form field(s) that shared a Form element their own one.", 1)
    ]
    again(pdf, tmp_path)


def test_shared_form_with_a_description_is_held(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    shared_form(doc, 2, Alt=String("Both fields"))
    res, pdf = run(doc, tmp_path)
    assert not res.changes
    assert "one description covers several fields" in res.pending[0].message
    assert tops(pdf) == [["Form", "@field0", "@field1"]]


def test_a_print_field_role_is_left_alone(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    shared_form(doc, 2, A=Dictionary(O=Name.PrintField, Role=Name.cb))
    res, _ = run(doc, tmp_path)
    assert not res.changes and not res.pending


def test_untagged_and_broken_trees(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    shared_form(doc, 2)
    doc.root.ParentTree = Dictionary(Nums=Array([1]))
    res, _ = run(doc, tmp_path)
    assert not res.changes and "/ParentTree" in res.pending[0].message

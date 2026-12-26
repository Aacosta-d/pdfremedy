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


def page_list(doc: StructDoc) -> Any:
    """The page's /ParentTree array, one owner per MCID, as the document will be written."""
    return doc.nums[1]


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
    assert "one description covers more than the field" in res.pending[0].message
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


# ---- case 2: a Form that holds content too


def test_content_moves_beside_the_field(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    annot = widget(doc, [100, 690, 200, 712], key=1)
    mixed = form(
        doc,
        doc.doc,
        [0, doc.objr(annot), Dictionary(Type=Name.MCR, MCID=1, Pg=doc.page.obj)],
        A=Dictionary(O=Name.Layout, BBox=Array([40, 695, 90, 712])),
        ID=String("f1"),
    )
    entry(doc, 1, mixed)
    page_list(doc)[0] = mixed
    page_list(doc)[1] = mixed
    doc.doc.K = Array([mixed])
    doc.flush()
    res, pdf = run(doc, tmp_path)
    kids = pdf.Root.StructTreeRoot.K[0].K
    assert [shape(k) for k in kids] == [["P", 0], ["Form", "@field0"], ["P", "mcr1"]]
    # the attributes and the /ID stay with the text
    assert kids[0].ID == "f1" and "/A" in kids[0] and "/A" not in kids[1]
    listed = entries(pdf)[0]
    assert listed[0].objgen == kids[0].objgen and listed[1].objgen == kids[2].objgen
    assert_entries_agree(pdf)
    assert [c.message for c in res.changes] == [
        "Moved text and other content out of 1 Form element(s), in the same order."
    ]
    again(pdf, tmp_path)


def test_inside_a_paragraph_the_text_becomes_a_span(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    annot = widget(doc, [100, 690, 200, 712], key=1)
    entry(doc, 1, form(doc, doc.elems[0], [0, doc.objr(annot)]))
    page_list(doc)[0] = doc.elems[0].K[1]
    doc.flush()
    _, pdf = run(doc, tmp_path)
    first = pdf.Root.StructTreeRoot.K[0].K[0]
    assert shape(first) == ["P", 0, ["Span", 0], ["Form", "@field0"]]
    assert entries(pdf)[0][0].objgen == first.K[1].objgen
    again(pdf, tmp_path)


def test_a_form_with_text_only_stops_being_a_form(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    widget(doc, [100, 90, 200, 112])  # the pass needs a field in the document
    form(doc, doc.doc, [1])
    _, pdf = run(doc, tmp_path)
    assert tops(pdf)[0] == ["P", 1]


def test_elements_move_out_of_a_form(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    annots = [widget(doc, [100 + 60 * i, 690, 150 + 60 * i, 712], key=i + 1) for i in range(2)]
    sect = doc.pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Sect, K=Array()))
    elem = form(doc, doc.doc, [sect, *[doc.objr(a) for a in annots]])
    sect.P = elem
    entry(doc, 1, elem)
    entry(doc, 2, elem)
    _, pdf = run(doc, tmp_path)
    assert tops(pdf) == [["Sect"], ["Form", "@field0"], ["Form", "@field1"]]
    assert pdf.Root.StructTreeRoot.K[0].K[2].P.objgen == pdf.Root.StructTreeRoot.K[0].objgen
    assert_entries_agree(pdf)
    again(pdf, tmp_path)


# ---- case 3: the field's element is not a Form


def listed_in(doc: StructDoc, parent: Any, key: int) -> pikepdf.Object:
    annot = widget(doc, [100, 690, 200, 712], key=key)
    parent.K = Array([0, doc.objr(annot)])
    entry(doc, key, parent)
    return annot


def test_a_paragraph_parent_gets_a_form(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    listed_in(doc, doc.elems[0], 1)
    res, pdf = run(doc, tmp_path)
    assert shape(pdf.Root.StructTreeRoot.K[0].K[0]) == ["P", 0, ["Form", "@field0"]]
    assert_entries_agree(pdf)
    assert [c.message for c in res.changes] == ["Put 1 form field(s) inside a Form element."]
    again(pdf, tmp_path)


def test_a_field_listed_in_a_table_is_held(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], tags=["TR", "P"])
    listed_in(doc, doc.elems[0], 1)
    res, _ = run(doc, tmp_path)
    assert not res.changes and "a TR element" in res.pending[0].message


def test_the_entry_follows_the_form_that_holds_the_field(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    annot = listed_in(doc, doc.elems[0], 1)
    form(doc, doc.doc, [doc.objr(annot)])
    res, pdf = run(doc, tmp_path)
    assert entries(pdf)[1].objgen == pdf.Root.StructTreeRoot.K[0].K[2].objgen
    assert [c.message for c in res.changes] == [
        "Repaired the structure tree entry of 1 form field(s)."
    ]
    assert_entries_agree(pdf)
    again(pdf, tmp_path)


def test_hidden_and_off_page_fields_need_no_tag(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    widget(doc, [100, 90, 200, 112], flags=2)
    widget(doc, [900, 90, 950, 112])
    res, _ = run(doc, tmp_path)
    assert not res.changes and not res.pending

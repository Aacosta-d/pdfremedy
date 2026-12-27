"""The form-struct pass."""

from __future__ import annotations

import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import (
    EN,
    StructDoc,
    add_page,
    new_pdf,
    paragraph,
    render,
    save,
    tagged_at,
    text_at,
    text_ops,
)
from pdfminer.high_level import extract_text
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import form_struct
from pdfremedy.fixes.form_struct import FormStructPass
from pdfremedy.fixes.tag_basic import TagBasicPass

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


# ---- case 4: a field that is not in the tree


def line(mcid: int, x: float, s: str) -> str:
    return tagged_at(mcid, x, 700, s)


def field_at(doc: StructDoc, x0: float, x1: float, y0: float = 695, y1: float = 712) -> None:
    widget(doc, [x0, y0, x1, y1])


def paragraphs(pdf: pikepdf.Pdf) -> list[Any]:
    return [shape(k) for k in pdf.Root.StructTreeRoot.K[0].K]


ADDED = "Added {} form field(s) to the structure tree, beside their text on the page."


def test_after_the_text_on_its_left(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Phone") + line(1, 260, "Fax"), [0, 1])
    field_at(doc, 300, 360)
    field_at(doc, 80, 200)
    res, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", 0, ["Form", "@field1"]], ["P", 1, ["Form", "@field0"]]]
    assert_entries_agree(pdf)
    assert [c.message for c in res.changes] == [ADDED.format(2)]
    again(pdf, tmp_path)


def test_before_the_text_on_its_right(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 100, "I agree"), [0])
    field_at(doc, 80, 92)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", ["Form", "@field0"], 0]]
    again(pdf, tmp_path)


def test_two_fields_after_one_text_keep_their_order(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Date"), [0])
    field_at(doc, 130, 160)
    field_at(doc, 80, 110)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", 0, ["Form", "@field1"], ["Form", "@field0"]]]


def test_over_a_blank_to_write_on(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Name") + line(1, 80, "________"), [0, 0])
    field_at(doc, 78, 130)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", 0, 1, ["Form", "@field0"]]]
    again(pdf, tmp_path)


@pytest.mark.parametrize(
    ("content", "x0", "x1", "y1", "reason"),
    [
        (line(0, 40, "Name"), 300, 360, 612, "no text on its line"),
        (text_at(40, 700, "Name"), 80, 200, 712, "not tagged"),
        (line(0, 40, "Name") + tagged_at(1, 40, 660, "Other"), 80, 200, 712, "several lines"),
    ],
)
def test_no_proof_no_change(
    tmp_path: Path, content: str, x0: float, x1: float, y1: float, reason: str
) -> None:
    doc = StructDoc(content, [0, 1])
    bottom = {612: 600, 712: 650 if "Other" in content else 695}[int(y1)]
    field_at(doc, x0, x1, bottom, y1)
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert reason in res.pending[0].message


def test_an_empty_form_at_the_place_takes_the_field(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 100, "I agree"), [0])
    empty = doc.pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Form, P=doc.elems[0]))
    doc.elems[0].K = Array([empty, 0])
    field_at(doc, 80, 92)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", ["Form", "@field0"], 0]]
    again(pdf, tmp_path)


def test_replacement_text_that_is_a_space_does_not_hide_the_field(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Name") + line(1, 80, "________"), [0, 1], tags=["P", "Span"])
    blank = doc.elems[1]
    blank.ActualText = String(" ")
    blank.P = doc.elems[0]
    doc.elems[0].K = Array([0, blank])
    doc.doc.K = Array([doc.elems[0]])
    field_at(doc, 78, 130)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", 0, ["Span", 1], ["Form", "@field0"]]]
    again(pdf, tmp_path)


def table_doc(
    rows: Sequence[Sequence[tuple[float, str] | None]], top: float = 700, lead: float = 30
) -> StructDoc:
    """A table with one line of text per cell, ``(x, text)`` or None for an empty cell."""
    content, cells = "", []
    for i, row_ in enumerate(rows):
        for cell in row_:
            if cell is not None:
                content += tagged_at(len(cells), cell[0], top - lead * i, cell[1])
                cells.append(cell)
    doc = StructDoc(content, list(range(len(cells))))
    made = doc.pdf.make_indirect
    table = made(Dictionary(Type=Name.StructElem, S=Name.Table, P=doc.doc))
    left = iter(doc.elems)
    trs = []
    for row_ in rows:
        tr = made(Dictionary(Type=Name.StructElem, S=Name.TR, P=table))
        tds = []
        for cell in row_:
            td = made(Dictionary(Type=Name.StructElem, S=Name.TD, P=tr, K=Array()))
            if cell is not None:
                elem = next(left)
                td.K = Array([elem])
                elem.P = td
            tds.append(td)
        tr.K = Array(tds)
        trs.append(tr)
    table.K = Array(trs)
    doc.doc.K = Array([table])
    return doc


def cell_shapes(pdf: pikepdf.Pdf, row_: int) -> list[Any]:
    return [shape(c) for c in pdf.Root.StructTreeRoot.K[0].K[0].K[row_].K]


HEADER = [(40, "Item"), (100, "Office use only"), (260, "Date")]


@pytest.mark.parametrize("empty", [1, 2])
def test_the_one_empty_cell_of_the_row_takes_the_field(tmp_path: Path, empty: int) -> None:
    header = HEADER if empty == 1 else [*HEADER, (380, "Initials")]
    last = 2 if empty == 1 else 3
    beside = [(40, "Phone"), *[None] * empty, (header[last][0], "Fax")]
    doc = table_doc([header, beside])
    field_at(doc, 100, 160, 665, 682)
    res, pdf = run(doc, tmp_path)
    if empty == 2:
        assert "several empty table cells" in res.pending[0].message
    else:
        assert cell_shapes(pdf, 1)[1] == ["TD", ["Form", "@field0"]]
        assert_entries_agree(pdf)
        again(pdf, tmp_path)


def test_a_field_in_the_column_of_its_label_stays_there(tmp_path: Path) -> None:
    doc = table_doc([[(40, "Description"), (400, "Office use only")], [(40, "Name"), None]])
    field_at(doc, 85, 180, 665, 682)
    _, pdf = run(doc, tmp_path)
    assert cell_shapes(pdf, 1) == [["TD", ["P", 2, ["Form", "@field0"]]], ["TD"]]
    assert_entries_agree(pdf)
    again(pdf, tmp_path)


@pytest.mark.parametrize(
    ("rows", "x0", "x1"),
    [
        ([[(40, "Name"), None]], 85, 180),
        # past the text of its column, but short of where the other column's starts
        ([[(40, "Item"), (130, "Use")], [(40, "Name"), None]], 85, 180),
        # the amount can be right-aligned in a column that starts before the field
        ([[(40, "Item"), (400, "$5.00")], [(40, "Name of the person"), None]], 200, 300),
    ],
    ids=["no-other-rows", "across-the-columns", "right-aligned-column"],
)
def test_a_field_the_table_does_not_place_is_held(
    tmp_path: Path, rows: list[list[tuple[float, str] | None]], x0: float, x1: float
) -> None:
    doc = table_doc(rows)
    top = 700 - 30 * (len(rows) - 1)
    field_at(doc, x0, x1, top - 5, top + 12)
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert "do not show which cell it is in" in res.pending[0].message


@pytest.mark.parametrize("inside", [True, False], ids=["in-the-empty-cell", "with-its-label"])
def test_an_empty_cell_before_the_label(tmp_path: Path, inside: bool) -> None:
    doc = table_doc([[(40, "Yes"), (100, "Item")], [None, (100, "I agree")]])
    x0 = 40 if inside else 82
    field_at(doc, x0, x0 + 12, 665, 682)
    res, pdf = run(doc, tmp_path)
    if inside:
        assert cell_shapes(pdf, 1)[0] == ["TD", ["Form", "@field0"]]
    else:
        # left of the label's text and of its column in the other rows: nothing shows it
        assert not res.changes and "which cell" in res.pending[0].message


def test_fields_that_would_be_read_backwards_are_held(tmp_path: Path) -> None:
    # the tree reads the right-hand text first
    doc = StructDoc(line(0, 260, "Second") + line(1, 40, "First"), [0, 1])
    field_at(doc, 80, 200)
    field_at(doc, 300, 360)
    res, pdf = run(doc, tmp_path)
    assert not res.changes and "wrong order" in res.pending[0].message
    assert paragraphs(pdf) == [["P", 0], ["P", 1]]
    assert all("/StructParent" not in a for a in pdf.pages[0].obj.Annots)


def test_a_form_around_other_elements_becomes_a_group(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    widget(doc, [100, 90, 200, 112])
    elem = form(doc, doc.doc, list(doc.elems))
    for child in doc.elems:
        child.P = elem
    doc.doc.K = Array([elem])
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["Div", ["P", 0], ["P", 1]]]


# ---- case 5: empty Form elements


@pytest.mark.parametrize("loose", [False, True])
def test_empty_forms_go_once_every_field_is_tagged(tmp_path: Path, loose: bool) -> None:
    doc = StructDoc(TEXT, [0, 1])
    shared_form(doc, 2)
    empty = form(doc, doc.doc, [], ID=String("gone"))
    del empty["/K"]
    doc.root.IDTree = doc.pdf.make_indirect(Dictionary(Names=Array([String("gone"), empty])))
    form(doc, doc.doc, [], Alt=String("kept: it says something"))
    if loose:
        widget(doc, [100, 90, 200, 112])
    res, pdf = run(doc, tmp_path)
    removed = "Removed 1 empty Form element(s), which held nothing."
    assert (removed in [c.message for c in res.changes]) != loose
    assert len(tops(pdf)) == (4 if loose else 3)
    assert ("gone" in pikepdf.NameTree(pdf.Root.StructTreeRoot.IDTree)) == loose
    again(pdf, tmp_path)


# ---- hostile input


@pytest.mark.parametrize(
    "kids",
    [
        Array([String("x"), 1.5, Array([1])]),
        Array([Dictionary(Type=Name.OBJR), Dictionary(Type=Name.MCR)]),
        Array([Dictionary(Type=Name.OBJR, Obj=1), 0]),
        String("not a list"),
    ],
)
def test_broken_kids_do_not_crash(tmp_path: Path, kids: Any) -> None:
    doc = StructDoc(TEXT, [0, 1])
    field_at(doc, 80, 200)
    elem = form(doc, doc.doc, [])
    elem.K = kids
    elem.A = Array([1, String("x")])
    _, pdf = run(doc, tmp_path)
    again(pdf, tmp_path)


def test_a_form_that_contains_itself_does_not_loop(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    field_at(doc, 80, 200)
    elem = form(doc, doc.doc, [])
    elem.K = Array([elem, elem])
    run(doc, tmp_path)


def test_too_many_fields_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(form_struct, "MAX_FIELDS", 1)
    doc = StructDoc(TEXT, [0, 1])
    shared_form(doc, 2)
    res, _ = run(doc, tmp_path)
    assert not res.changes and "too many form fields" in res.pending[0].message


# ---- two columns


def test_the_caption_wins_over_the_other_column(tmp_path: Path) -> None:
    # left column: a paragraph. Right column: a field with its caption under it.
    content = line(0, 40, "Terms of use") + tagged_at(1, 400, 682, "Signature")
    doc = StructDoc(content, [0, 1])
    field_at(doc, 390, 520)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", 0], ["P", ["Form", "@field0"], 1]]


def test_a_far_text_with_nothing_else_near_is_the_label(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Total"), [0])
    field_at(doc, 100, 160)
    res, pdf = run(doc, tmp_path)
    assert res.changes and paragraphs(pdf) == [["P", 0, ["Form", "@field0"]]]


def test_the_adjacent_side_wins(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Column one") + line(1, 362, "Yes"), [0, 1])
    field_at(doc, 348, 358)
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf) == [["P", 0], ["P", ["Form", "@field0"], 1]]


# ---- a field inside a run of text: the sequence is cut

SPLIT_TEXT = "Split 1 run(s) of text where a form field stands inside it."


def helvetica_end(text: str, x: float = 40) -> float:
    """Where ``text`` ends when drawn from ``x`` in 10 pt Helvetica."""
    widths = {
        " ": 278,
        "N": 722,
        "a": 556,
        "m": 833,
        "e": 556,
        "_": 556,
        "d": 556,
        "D": 722,
        "t": 278,
    }
    return x + sum(widths[c] for c in text) / 100


def wrapped(body: str, *, outside: bool = False, props: str = "") -> str:
    if outside:  # the sequence is around the text object, and paints a line after it
        return f"/P <</MCID 0{props}>> BDC BT /F1 10 Tf 40 700 Td {body} ET 40 695 200 1 re f EMC"
    return f"BT /F1 10 Tf 40 700 Td /P <</MCID 0{props}>> BDC {body} EMC ET"


def cut_doc(content: str, fields: Sequence[tuple[float, float]]) -> StructDoc:
    doc = StructDoc(content, [0])
    for x0, x1 in fields:
        field_at(doc, x0, x1)
    return doc


def pages_alike(tmp_path: Path, pdf: pikepdf.Pdf) -> None:
    out = tmp_path / "cut.pdf"
    pdf.save(out)
    if shutil.which("pdftoppm"):
        assert render(out) == render(tmp_path / "in.pdf")
    assert extract_text(out) == extract_text(tmp_path / "in.pdf")


@pytest.mark.parametrize(
    "body",
    [
        "(Name ____ Date) Tj",
        "[(Name __) -20 (__ Date)] TJ",
        "(Name ) Tj (____) Tj ( Date) Tj",
    ],
    ids=["one-string", "array", "several-operators"],
)
@pytest.mark.parametrize("outside", [False, True], ids=["in-text-object", "around-it"])
def test_the_sequence_is_cut_at_the_field(tmp_path: Path, body: str, outside: bool) -> None:
    x0 = helvetica_end("Name ")
    doc = cut_doc(wrapped(body, outside=outside), [(x0, x0 + 20)])
    res, pdf = run(doc, tmp_path)
    assert [c.message for c in res.changes] == [SPLIT_TEXT, ADDED.format(1)]
    kids = shape(pdf.Root.StructTreeRoot.K[0].K[0])
    assert kids[:4] == ["P", 0, ["Form", "@field0"], 1]
    listed = entries(pdf)[0]
    assert len({e.objgen for e in listed}) == 1 and len(listed) == (3 if outside else 2)
    ops = [str(i.operator) for i in pikepdf.parse_content_stream(pdf.pages[0])]
    assert ops.count("BDC") == ops.count("EMC") == len(listed)
    pages_alike(tmp_path, pdf)
    again(pdf, tmp_path)


def test_two_fields_in_one_sequence(tmp_path: Path) -> None:
    first = helvetica_end("Name ")
    second = helvetica_end("Name ____ Date ")
    doc = cut_doc(wrapped("(Name ____ Date ____) Tj"), [(second, second + 20), (first, first + 20)])
    _, pdf = run(doc, tmp_path)
    kids = shape(pdf.Root.StructTreeRoot.K[0].K[0])
    assert kids == ["P", 0, ["Form", "@field1"], 1, ["Form", "@field0"]]
    pages_alike(tmp_path, pdf)
    again(pdf, tmp_path)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (wrapped("(Name ____ and date) Tj", props=" /ActualText (x)"), "replacement text"),
        (wrapped("(Name ) Tj /Span BMC (____) Tj EMC ( Date) Tj"), "other content"),
        (wrapped("(Name ____ and date) '"), "one operator"),
    ],
)
def test_a_sequence_that_cannot_be_cut_is_left_alone(
    tmp_path: Path, content: str, reason: str
) -> None:
    x0 = helvetica_end("Name ")
    doc = cut_doc(content, [(x0, x0 + 20)])
    res, pdf = run(doc, tmp_path)
    assert not res.changes and reason in res.pending[0].message
    pages_alike(tmp_path, pdf)


@pytest.mark.parametrize("apart", [True, False], ids=["apart", "together"])
def test_a_field_over_a_drawn_box_is_read_with_its_label(tmp_path: Path, apart: bool) -> None:
    label, other = (2, 1) if apart else (1, 2)
    content = (
        tagged_at(0, 80, 700, "[]")
        + tagged_at(label, 92, 700, "I agree")
        + tagged_at(other, 40, 600, "Elsewhere")
    )
    doc = StructDoc(content, [0, 1, 2])
    field_at(doc, 79, 87)
    res, pdf = run(doc, tmp_path)
    if apart:
        assert not res.changes and "between its box and its label" in res.pending[0].message
    else:
        assert paragraphs(pdf)[0] == ["P", 0, ["Form", "@field0"]]


# ---- a caption above or below the field


def caption_doc(content: str, owners: Sequence[int], *spans: tuple[float, float, float]) -> Any:
    """``spans`` are ``(x0, x1, y)``: fields 12 high with their lower edge at ``y``."""
    doc = StructDoc(content, owners)
    for x0, x1, y in spans:
        widget(doc, [x0, y, x1, y + 12])
    return doc


def test_a_caption_above_takes_the_field_after_it(tmp_path: Path) -> None:
    content = line(0, 40, "Describe the trust") + tagged_at(1, 40, 500, "Elsewhere")
    doc = caption_doc(content, [0, 1], (40, 300, 682))
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf)[0] == ["P", 0, ["Form", "@field0"]]
    again(pdf, tmp_path)


def test_a_caption_below_takes_the_field_before_it(tmp_path: Path) -> None:
    content = tagged_at(0, 40, 690, "Signature") + tagged_at(1, 40, 500, "Elsewhere")
    doc = caption_doc(content, [0, 1], (40, 300, 700))
    _, pdf = run(doc, tmp_path)
    assert paragraphs(pdf)[0] == ["P", ["Form", "@field0"], 0]
    again(pdf, tmp_path)


def test_a_caption_line_for_two_fields_is_cut(tmp_path: Path) -> None:
    content = "/P <</MCID 0>> BDC BT /F1 10 Tf 40 690 Td (Signature) Tj 260 0 Td (Date) Tj ET EMC"
    doc = caption_doc(content, [0], (300, 400, 700), (40, 250, 700))
    _, pdf = run(doc, tmp_path)
    kids = shape(pdf.Root.StructTreeRoot.K[0].K[0])
    assert kids == ["P", ["Form", "@field1"], 0, ["Form", "@field0"], 1]
    pages_alike(tmp_path, pdf)
    again(pdf, tmp_path)


@pytest.mark.parametrize(
    ("content", "spans", "reason"),
    [
        (
            line(0, 40, "Name") + tagged_at(1, 40, 666, "Date"),
            [(40, 300, 678)],
            "more than one piece of text",
        ),
        (
            line(0, 40, "A very long sentence that runs on past the field"),
            [(40, 80, 682)],
            "not clearly its caption",
        ),
        (
            tagged_at(0, 40, 690, "Signature") + tagged_at(1, 320, 714, "Date"),
            [(40, 250, 700), (300, 400, 700)],
            "same side",
        ),
        (
            tagged_at(0, 40, 690, "Signature"),
            [(30, 150, 700), (60, 200, 701)],
            "the same caption",
        ),
    ],
    ids=["two", "too-wide", "row-sides", "shared"],
)
def test_a_doubtful_caption_is_no_proof(
    tmp_path: Path, content: str, spans: list[tuple[float, float, float]], reason: str
) -> None:
    doc = caption_doc(content, [0, 1], *spans)
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert any(reason in note.message for note in res.pending)


def test_a_column_heading_in_a_table_is_not_a_caption(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Quantity"), [0], tags=["TD"])
    widget(doc, [40, 682, 90, 694])
    res, _ = run(doc, tmp_path)
    assert not res.changes and "table cell" in res.pending[0].message


def test_text_with_no_height_is_no_caption(tmp_path: Path) -> None:
    content = "/P <</MCID 0>> BDC BT /F1 0 Tf 40 700 Td (Name) Tj ET EMC"
    doc = caption_doc(content, [0], (30, 90, 682))
    res, _ = run(doc, tmp_path)
    assert not res.changes


def test_a_huge_mcid_does_not_pad_the_parent_tree(tmp_path: Path) -> None:
    x0 = helvetica_end("Name ")
    content = wrapped("(Name ____ Date) Tj") + " /Span <</MCID 2000000>> BDC EMC"
    doc = cut_doc(content, [(x0, x0 + 20)])
    res, pdf = run(doc, tmp_path)
    assert not res.changes and "too far apart" in res.pending[0].message
    assert len(entries(pdf)[0]) == 1
    pages_alike(tmp_path, pdf)


def test_stale_numbers_in_the_tree_do_not_stop_a_cut(tmp_path: Path) -> None:
    x0 = helvetica_end("Name ")
    content = wrapped("(Name ____ Date) Tj") + " " + tagged_at(1, 40, 600, "Elsewhere")
    doc = StructDoc(content, [0, 1])
    field_at(doc, x0, x0 + 20)
    for gone in range(2, 100):  # left in the tree by an editor that dropped the content
        doc.elems[1].K.append(gone)
    res, pdf = run(doc, tmp_path)
    assert [c.message for c in res.changes] == [SPLIT_TEXT, ADDED.format(1)]
    assert shape(pdf.Root.StructTreeRoot.K[0].K[0]) == ["P", 0, ["Form", "@field0"], 100]
    pages_alike(tmp_path, pdf)
    again(pdf, tmp_path)


def test_many_cuts_on_one_page(tmp_path: Path) -> None:
    count = 400
    x0 = helvetica_end("Name ")
    ys = [20 * (count - i) for i in range(count)]
    content = "".join(
        f"BT /F1 10 Tf 40 {y} Td /P <</MCID {i}>> BDC (Name ____ Date) Tj EMC ET\n"
        for i, y in enumerate(ys)
    )
    doc = StructDoc(content, [0] * count)
    doc.page.obj.MediaBox = Array([0, 0, 612, 20 * count + 40])
    for y in ys:
        widget(doc, [x0, y - 5, x0 + 20, y + 12])
    res, pdf = run(doc, tmp_path)
    assert [c.message for c in res.changes] == [
        "Split 400 run(s) of text where a form field stands inside it.",
        ADDED.format(count),
    ]
    paragraph_ = pdf.Root.StructTreeRoot.K[0].K[0]
    expected = [kid for i in range(count) for kid in (i, ["Form", f"@field{i}"], count + i)]
    assert shape(paragraph_) == ["P", *expected]
    listed = entries(pdf)[0]
    assert len(listed) == 2 * count
    assert all(e.objgen == paragraph_.objgen for e in listed)
    assert_entries_agree(pdf)
    ops = pikepdf.parse_content_stream(pdf.pages[0])
    named = [int(i.operands[1].MCID) for i in ops if str(i.operator) == "BDC"]
    assert named == [m for i in range(count) for m in (i, count + i)]
    again(pdf, tmp_path)


def test_one_run_is_enough_after_tag_basic(tmp_path: Path) -> None:
    pdf = new_pdf()
    lines = paragraph(EN, 600)
    add_page(pdf, text_ops(lines) + "\n" + text_at(40, 300, "Name"))
    pdf.Root.Lang = String("en-US")
    annot = pdf.make_indirect(
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Widget,
            FT=Name.Tx,
            T=String("name"),
            Rect=Array([80, 295, 200, 312]),
            F=4,
        )
    )
    pdf.pages[0].obj.Annots = Array([annot])
    pdf.Root.AcroForm = Dictionary(Fields=Array([annot]))
    source = save(pdf, tmp_path / "in.pdf")
    passes = [TagBasicPass(), FormStructPass()]
    first = run_pipeline(passes, source, tmp_path / "out.pdf")
    assert [c.message for c in first.results["form-struct"].changes] == [ADDED.format(1)]
    assert not first.results["form-struct"].pending
    second = run_pipeline(passes, tmp_path / "out.pdf", tmp_path / "again.pdf")
    assert not second.changed


def test_a_sequence_listed_twice_is_not_cut(tmp_path: Path) -> None:
    x0 = helvetica_end("Name ")
    content = wrapped("(Name ____ Date) Tj") + " " + tagged_at(1, 40, 600, "Elsewhere")
    doc = StructDoc(content, [0, 1])
    field_at(doc, x0, x0 + 20)
    doc.elems[1].K.append(0)
    res, pdf = run(doc, tmp_path)
    assert not res.changes and "listed more than once" in res.pending[0].message
    pages_alike(tmp_path, pdf)

"""The link-struct pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import StructDoc, tagged_at, text_at
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.link_struct import LinkStructPass

TEXT = tagged_at(0, 40, 700, "Read the annual report") + tagged_at(1, 40, 600, "Elsewhere")
OVER_TEXT = [30, 695, 200, 712]
OVER_OTHER = [30, 595, 200, 612]


def run(doc: StructDoc, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf]:
    path = doc.save(tmp_path / "in.pdf")
    pdf = pikepdf.open(path)
    return LinkStructPass().apply(pdf, Context(path)), pdf


def parent_tree(pdf: pikepdf.Pdf) -> pikepdf.NumberTree:
    return pikepdf.NumberTree(pdf.Root.StructTreeRoot.ParentTree)


def role(elem: Any) -> str:
    return str(elem.S)


def annot0(pdf: pikepdf.Pdf) -> Any:
    return pdf.pages[0].obj.Annots[0]


# ---- case A: the parent is not a Link


@pytest.mark.parametrize("k", ["single", "array", "indirect"])
def test_reference_parent_gets_a_link(tmp_path: Path, k: str) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link(OVER_TEXT, key=1, k=k)
    res, pdf = run(doc, tmp_path)
    annot = annot0(pdf)
    link = parent_tree(pdf)[1]
    assert role(link) == "/Link"
    objr = link.K
    assert objr.Type == Name.OBJR and objr.Obj.objgen == annot.objgen
    parent = link.P
    assert role(parent) == "/Reference"
    kids = parent.K
    if k == "array":
        assert kids[0] == 5 and kids[1].objgen == link.objgen
    else:
        assert kids.objgen == link.objgen
    assert link.Pg.objgen == pdf.pages[0].obj.objgen
    assert [(c.message, c.page) for c in res.changes] == [
        ("Put 1 link(s) inside a Link element.", 1)
    ]
    assert not res.pending


def test_already_a_link_is_left_alone(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link(OVER_TEXT, key=1, tag="Link")
    res, _ = run(doc, tmp_path)
    assert not res.changes and not res.pending


def test_role_mapped_link_is_left_alone(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], rolemap={"Hyperlink": "Link", "Anchor": "Hyperlink"})
    doc.reference_link(OVER_TEXT, key=1, tag="Anchor")
    res, _ = run(doc, tmp_path)
    assert not res.changes and not res.pending


def test_role_mapped_non_link_is_wrapped_and_cycles_end(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], rolemap={"Toc": "Reference", "A": "B", "B": "A"})
    doc.reference_link(OVER_TEXT, key=1, tag="Toc")
    doc.reference_link(OVER_OTHER, key=2, tag="A")
    res, pdf = run(doc, tmp_path)
    assert res.changes[0].message == "Put 2 link(s) inside a Link element."
    assert role(parent_tree(pdf)[1]) == role(parent_tree(pdf)[2]) == "/Link"


def test_objr_not_in_the_parent_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    _, parent = doc.reference_link(OVER_TEXT, key=1)
    parent.K = Array([5])
    res, pdf = run(doc, tmp_path)
    assert not res.changes
    assert [n.message for n in res.pending] == [
        "1 link(s) left alone: its parent element has no /OBJR for it."
    ]
    assert role(parent_tree(pdf)[1]) == "/Reference"


def test_parent_tree_with_kids_and_limits(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], tree="kids")
    doc.reference_link(OVER_TEXT, key=1)
    doc.reference_link(OVER_OTHER, key=2)
    doc.reference_link([300, 300, 400, 320], key=7)
    res, pdf = run(doc, tmp_path)
    assert res.changes[0].message == "Put 3 link(s) inside a Link element."
    tree = parent_tree(pdf)
    assert [role(tree[k]) for k in (1, 2, 7)] == ["/Link"] * 3
    assert sorted(tree.keys()) == [0, 1, 2, 7]


# ---- case B: no /StructParent


@pytest.mark.parametrize("style", ["array", "mcr"])
def test_link_without_struct_parent_is_added_after_its_text(tmp_path: Path, style: str) -> None:
    doc = StructDoc(TEXT, [0, 1], style=style)
    doc.add_annot(OVER_TEXT)
    res, pdf = run(doc, tmp_path)
    annot = annot0(pdf)
    key = int(annot.StructParent)
    assert key == 1  # ParentTreeNextKey was 1
    link = parent_tree(pdf)[key]
    assert role(link) == "/Link" and role(link.P) == "/P"
    assert link.K[0].Type == Name.OBJR and link.K[0].Obj.objgen == annot.objgen
    owner = pdf.Root.StructTreeRoot.K[0].K[0]
    assert owner.K[-1].objgen == link.objgen and len(owner.K) == 2
    assert int(pdf.Root.StructTreeRoot.ParentTreeNextKey) == key + 1
    assert [(c.message, c.page) for c in res.changes] == [
        ("Added 1 link(s) to the structure tree.", 1)
    ]


def test_owner_with_single_integer_k(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], style="single")
    doc.add_annot(OVER_TEXT)
    _, pdf = run(doc, tmp_path)
    owner = pdf.Root.StructTreeRoot.K[0].K[0]
    assert isinstance(owner.K, pikepdf.Array)
    assert owner.K[0] == 0 and role(owner.K[1]) == "/Link"


def test_owner_with_single_mcr_dictionary(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], style="mcr")
    doc.elems[0].K = doc.elems[0].K[0]  # K is the MCR dictionary itself
    doc.add_annot(OVER_TEXT)
    _, pdf = run(doc, tmp_path)
    owner = pdf.Root.StructTreeRoot.K[0].K[0]
    assert owner.K[0].Type == Name.MCR and role(owner.K[1]) == "/Link"


def test_link_goes_after_the_last_mcid_it_covers_and_keeps_order(tmp_path: Path) -> None:
    content = (
        tagged_at(0, 40, 700, "first part ")
        + tagged_at(1, 120, 700, "second")
        + (tagged_at(2, 40, 600, "tail"))
    )
    doc = StructDoc(content, [0, 0, 0])
    doc.add_annot([35, 695, 200, 712])
    doc.add_annot([36, 696, 201, 713])
    _, pdf = run(doc, tmp_path)
    owner = pdf.Root.StructTreeRoot.K[0].K[0]
    kinds = [x if isinstance(x, int) else role(x) for x in owner.K]
    assert kinds == [0, 1, "/Link", "/Link", 2]
    first, second = owner.K[2], owner.K[3]
    assert first.K[0].Obj.objgen == pdf.pages[0].obj.Annots[0].objgen
    assert second.K[0].Obj.objgen == pdf.pages[0].obj.Annots[1].objgen


def test_text_inside_an_existing_link_gets_the_objr_in_it(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], tags=["Link", "P"])
    doc.add_annot(OVER_TEXT)
    res, pdf = run(doc, tmp_path)
    owner = pdf.Root.StructTreeRoot.K[0].K[0]
    assert [x if isinstance(x, int) else str(x.Type) for x in owner.K] == [0, "/OBJR"]
    assert parent_tree(pdf)[int(annot0(pdf).StructParent)].objgen == owner.objgen
    assert res.changes[0].message == "Added 1 link(s) to the structure tree."


def test_next_key_is_past_everything_in_use(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.page.obj.StructParents = 0
    doc.add_annot(OVER_OTHER, key=40)  # dangling StructParent with no entry
    doc.add_annot(OVER_TEXT)
    doc.root.ParentTreeNextKey = 3
    _, pdf = run(doc, tmp_path)
    assert int(pdf.pages[0].obj.Annots[1].StructParent) == 41


def test_text_owned_by_two_elements_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot([30, 595, 200, 712])  # covers both lines
    res, pdf = run(doc, tmp_path)
    assert not res.changes
    assert [n.message for n in res.pending] == [
        "1 link(s) left alone: its text belongs to more than one structure element."
    ]
    assert "/StructParent" not in annot0(pdf)


def test_no_text_under_the_link_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot([300, 300, 400, 320])
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert "no text under it" in res.pending[0].message


def test_untagged_text_under_the_link_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT + text_at(40, 500, "loose words"), [0, 1])
    doc.add_annot([30, 495, 200, 512])
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert "is not tagged" in res.pending[0].message


def test_partly_tagged_text_is_reported(tmp_path: Path) -> None:
    content = tagged_at(0, 40, 700, "tagged ") + text_at(100, 700, "loose")
    doc = StructDoc(content, [0])
    doc.add_annot([30, 695, 200, 712])
    res, _ = run(doc, tmp_path)
    assert "partly tagged" in res.pending[0].message


def test_artifact_text_is_not_tagged(tmp_path: Path) -> None:
    content = TEXT + "/Artifact BMC\n" + text_at(40, 500, "page 1") + "EMC\n"
    doc = StructDoc(content, [0, 1])
    doc.add_annot([30, 495, 200, 512])
    res, _ = run(doc, tmp_path)
    assert "is not tagged" in res.pending[0].message


def test_text_in_a_form_is_not_tagged(tmp_path: Path) -> None:
    doc = StructDoc("/P <</MCID 0>> BDC /Fm0 Do EMC\n", [0])
    form = doc.pdf.make_stream(
        text_at(40, 700, "Read the annual report").encode(),
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 612, 792],
        Resources=doc.page.obj.Resources,
    )
    doc.page.obj.Resources.XObject = Dictionary(Fm0=form)
    doc.add_annot(OVER_TEXT)
    res, _ = run(doc, tmp_path)
    assert not res.changes and "is not tagged" in res.pending[0].message


def test_named_property_list(tmp_path: Path) -> None:
    content = f"/P /MC0 BDC\n{text_at(40, 700, 'Read the annual report')}EMC\n"
    doc = StructDoc(content, [0])
    doc.page.obj.Resources.Properties = Dictionary(MC0=Dictionary(MCID=0))
    doc.add_annot(OVER_TEXT)
    res, _ = run(doc, tmp_path)
    assert res.changes and not res.pending


@pytest.mark.parametrize("rotate", [90, 180, 270])
def test_rotated_page(tmp_path: Path, rotate: int) -> None:
    doc = StructDoc(TEXT, [0, 1], rotate=rotate)
    doc.add_annot(OVER_TEXT)
    doc.add_annot(OVER_OTHER)
    res, pdf = run(doc, tmp_path)
    assert res.changes[0].message == "Added 2 link(s) to the structure tree."
    owners = [parent_tree(pdf)[int(a.StructParent)].P.objgen for a in pdf.pages[0].obj.Annots]
    assert owners == [pdf.Root.StructTreeRoot.K[0].K[i].objgen for i in (0, 1)]


def test_page_without_struct_parents_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    del doc.page.obj["/StructParents"]
    doc.add_annot(OVER_TEXT)
    res, _ = run(doc, tmp_path)
    assert not res.changes and "no marked-content list" in res.pending[0].message


def test_marked_content_missing_from_its_element(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.elems[0].K = Array([])
    doc.add_annot(OVER_TEXT)
    res, _ = run(doc, tmp_path)
    assert "was not found" in res.pending[0].message


def test_hidden_link_is_ignored_for_text(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot(OVER_TEXT).F = 2
    res, _ = run(doc, tmp_path)
    assert not res.changes and not res.pending


def test_pages_over_the_bounds_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.fixes import _bounds

    monkeypatch.setattr(_bounds, "MAX_PAGE_BYTES", 10)
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot(OVER_TEXT)
    res, pdf = run(doc, tmp_path)
    assert not res.changes and "too much content" in res.pending[0].message
    assert "/StructParent" not in annot0(pdf)


# ---- case C: /StructParent without an entry


def test_missing_entry_is_added_then_wrapped(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link(OVER_TEXT, key=1)
    doc.nums = doc.nums[:2]  # drop the entry for key 1
    doc.flush()
    res, pdf = run(doc, tmp_path)
    assert role(parent_tree(pdf)[1]) == "/Link"
    assert [c.message for c in res.changes] == [
        "Put 1 link(s) inside a Link element.",
        "Repaired the structure tree entry of 1 link(s).",
    ]


def test_parent_tree_with_nothing_in_it(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link(OVER_TEXT, key=1)
    doc.flush()
    del doc.root.ParentTree["/Nums"]
    res, pdf = run(doc, tmp_path)
    assert role(parent_tree(pdf)[1]) == "/Link"
    assert len(res.changes) == 2


def test_missing_entry_with_a_link_parent_is_only_added(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link(OVER_TEXT, key=1, tag="Link")
    doc.nums = doc.nums[:2]
    doc.flush()
    res, pdf = run(doc, tmp_path)
    assert role(parent_tree(pdf)[1]) == "/Link"
    assert [c.message for c in res.changes] == ["Repaired the structure tree entry of 1 link(s)."]


def test_missing_entry_and_no_objr_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot(OVER_TEXT, key=9)
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert (
        res.pending[0].message
        == "1 link(s) left alone: its /StructParent has no /ParentTree entry."
    )


# ---- documents the pass must not touch


def test_untagged_document_is_untouched(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot(OVER_TEXT)
    del doc.pdf.Root["/StructTreeRoot"]
    res, _ = run(doc, tmp_path)
    assert res == PassResult()


def test_tagged_without_parent_tree_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot(OVER_TEXT)
    del doc.root["/ParentTree"]
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert res.pending[0].message == "1 link(s) left alone: the document has no /ParentTree."


def test_no_links_no_notes(tmp_path: Path) -> None:
    res, _ = run(StructDoc(TEXT, [0, 1]), tmp_path)
    assert res == PassResult()


def _damage(doc: StructDoc, how: str) -> None:
    pt = doc.root.ParentTree
    if how == "odd-nums":
        pt.Nums = Array([0, doc.nums[1], 5])
    elif how == "unordered":
        pt.Nums = Array([4, Array(), 1, Array()])
    elif how == "kid-without-limits":
        pt.Kids = Array([Dictionary(Nums=Array([0, doc.nums[1]]))])
        del pt["/Nums"]
    elif how == "outside-limits":
        pt.Kids = Array([Dictionary(Limits=Array([5, 9]), Nums=Array([0, doc.nums[1]]))])
        del pt["/Nums"]
    elif how == "not-a-dict":
        doc.root.ParentTree = Array()
    elif how == "string-key":
        pt.Nums = Array([pikepdf.String("a"), Array()])
    elif how == "empty-kids":
        pt.Kids = Array()
        del pt["/Nums"]
    elif how == "both":
        pt.Kids = Array([Dictionary(Limits=Array([0, 0]), Nums=Array([0, doc.nums[1]]))])
    elif how == "cycle":
        leaf = doc.pdf.make_indirect(Dictionary(Limits=Array([0, 0])))
        leaf.Kids = Array([leaf])
        pt.Kids = Array([leaf])
        del pt["/Nums"]


@pytest.mark.parametrize(
    "how",
    [
        "odd-nums",
        "unordered",
        "kid-without-limits",
        "outside-limits",
        "not-a-dict",
        "string-key",
        "empty-kids",
        "both",
        "cycle",
    ],
)
def test_damaged_parent_tree_changes_nothing(tmp_path: Path, how: str) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link(OVER_TEXT, key=1)
    doc.add_annot(OVER_OTHER)
    _damage(doc, how)
    path = doc.save(tmp_path / "in.pdf")
    before = path.read_bytes()
    pdf = pikepdf.open(path)
    res = LinkStructPass().apply(pdf, Context(path))
    assert not res.changes
    assert res.pending and "left alone" in res.pending[0].message
    assert "/StructParent" not in pdf.pages[0].obj.Annots[1]
    pdf.close()
    assert path.read_bytes() == before


def test_role_map_that_redefines_link_is_reported(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], rolemap={"Link": "Span"})
    doc.reference_link(OVER_TEXT, key=1)
    res, _ = run(doc, tmp_path)
    assert not res.changes
    assert res.pending[0].message == "1 link(s) left alone: the /RoleMap changes what /Link means."


def test_annotation_on_two_pages_is_handled_once(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    annot, _ = doc.reference_link(OVER_TEXT, key=1)
    doc.pdf.add_blank_page()
    doc.pdf.pages[1].obj.Annots = Array([annot])
    res, _ = run(doc, tmp_path)
    assert [c.message for c in res.changes] == ["Put 1 link(s) inside a Link element."]


# ---- idempotence and determinism


def _everything(doc: StructDoc) -> None:
    doc.reference_link(OVER_TEXT, key=1)
    doc.add_annot(OVER_OTHER)
    doc.add_annot([300, 300, 400, 320])


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    _everything(doc)
    first = doc.save(tmp_path / "a.pdf")
    out = tmp_path / "b.pdf"
    from pdfremedy.core.pipeline import run_pipeline

    res = run_pipeline([LinkStructPass()], first, out)
    assert res.changed
    again = run_pipeline([LinkStructPass()], out, tmp_path / "c.pdf")
    # only the link that cannot be placed is still reported
    assert not again.results["link-struct"].changes
    assert len(again.results["link-struct"].pending) == 1


def test_output_is_deterministic(tmp_path: Path) -> None:
    from pdfremedy.core.pipeline import run_pipeline

    doc = StructDoc(TEXT, [0, 1])
    _everything(doc)
    src = doc.save(tmp_path / "a.pdf")
    run_pipeline([LinkStructPass()], src, tmp_path / "o1.pdf")
    run_pipeline([LinkStructPass()], src, tmp_path / "o2.pdf")
    assert (tmp_path / "o1.pdf").read_bytes() == (tmp_path / "o2.pdf").read_bytes()


def test_nothing_is_removed_from_the_tree(tmp_path: Path) -> None:
    def refs(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
        seen: set[tuple[int, int]] = set()
        stack = [pdf.Root.StructTreeRoot]
        while stack:
            node = stack.pop()
            if isinstance(node, pikepdf.Array):
                stack.extend(node)
            elif isinstance(node, pikepdf.Dictionary) and node.objgen not in seen:
                if node.objgen != (0, 0):
                    seen.add(node.objgen)
                stack.extend(v for k, v in node.items() if k in ("/K", "/Kids"))
        return seen

    doc = StructDoc(TEXT, [0, 1])
    _everything(doc)
    path = doc.save(tmp_path / "in.pdf")
    with pikepdf.open(path) as pdf:
        before = refs(pdf)
        LinkStructPass().apply(pdf, Context(path))
        assert before <= refs(pdf)

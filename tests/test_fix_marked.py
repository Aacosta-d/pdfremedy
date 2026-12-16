from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save, tagged_pdf, tagged_text
from hypothesis import given, settings
from hypothesis import strategies as st
from pikepdf import Dictionary, Name

from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes.marked import MarkedPass

TEXT = ["hello world"]


def _run(pdf: pikepdf.Pdf, tmp_path: Path, name: str = "a.pdf") -> PipelineResult:
    src = save(pdf, tmp_path / name)
    return run_pipeline([MarkedPass()], src, tmp_path / f"out-{name}")


def _marked(path: Path) -> object:
    with pikepdf.open(path) as pdf:
        info = pdf.Root.get("/MarkInfo")
        return None if info is None else info.get("/Marked")


def test_sets_marked_when_all_text_is_tagged(tmp_path: Path) -> None:
    res = _run(tagged_pdf([tagged_text(TEXT), tagged_text(TEXT)], [[0], [0]]), tmp_path)
    assert res.changed
    assert _marked(tmp_path / "out-a.pdf") is True


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    _run(tagged_pdf([tagged_text(TEXT)]), tmp_path)
    again = run_pipeline([MarkedPass()], tmp_path / "out-a.pdf", tmp_path / "again.pdf")
    assert not again.changed


def test_artifact_text_counts_as_tagged(tmp_path: Path) -> None:
    content = tagged_text(TEXT) + "\n/Artifact BMC BT /F1 8 Tf (page 1) Tj ET EMC"
    assert _run(tagged_pdf([content]), tmp_path).changed


def test_nested_marked_content_without_mcid_inside_one_with_mcid(tmp_path: Path) -> None:
    content = "/P <</MCID 0>> BDC /Span <</ActualText (x)>> BDC BT /F1 9 Tf (a) Tj ET EMC EMC"
    assert _run(tagged_pdf([content]), tmp_path).changed


def test_properties_resource_mcid(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/P /MC0 BDC BT /F1 9 Tf (a) Tj ET EMC"])
    pdf.pages[0].Resources.Properties = Dictionary(MC0=Dictionary(MCID=0))
    assert _run(pdf, tmp_path).changed


def test_untagged_text_is_left_alone(tmp_path: Path) -> None:
    content = tagged_text(TEXT) + "\nBT /F1 9 Tf (loose) Tj ET"
    res = _run(tagged_pdf([content]), tmp_path)
    assert not res.changed
    assert "outside marked content" in res.results["marked"].pending[0].message
    assert (tmp_path / "out-a.pdf").read_bytes() == (tmp_path / "a.pdf").read_bytes()


def test_marked_content_without_mcid_is_not_enough(tmp_path: Path) -> None:
    content = tagged_text(TEXT) + "\n/Span <</Lang (en)>> BDC BT /F1 9 Tf (x) Tj ET EMC"
    assert not _run(tagged_pdf([content]), tmp_path).changed


def test_text_after_emc_is_untagged(tmp_path: Path) -> None:
    content = "/P <</MCID 0>> BDC EMC BT /F1 9 Tf (x) Tj ET"
    assert not _run(tagged_pdf([content]), tmp_path).changed


@pytest.mark.parametrize("op", ["Tj", "TJ", "'", '"'])
def test_every_text_operator_is_checked(tmp_path: Path, op: str) -> None:
    operands = {"Tj": "(a)", "TJ": "[(a) -20 (b)]", "'": "(a)", '"': "1 2 (a)"}[op]
    content = tagged_text(TEXT) + f"\nBT /F1 9 Tf {operands} {op} ET"
    assert not _run(tagged_pdf([content]), tmp_path).changed


def test_no_structure_tree(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, tagged_text(TEXT))
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert res.results["marked"].pending


def test_tree_without_marked_content_references(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT)], [[]])
    assert not _run(pdf, tmp_path).changed


def test_mcr_reference_counts(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, tagged_text(TEXT))
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    elem = pdf.make_indirect(
        Dictionary(
            Type=Name.StructElem,
            S=Name.P,
            P=root,
            K=Dictionary(Type=Name.MCR, Pg=page.obj, MCID=0),
        )
    )
    root.K = elem
    pdf.Root.StructTreeRoot = root
    assert _run(pdf, tmp_path).changed


def test_existing_marked_true_is_a_no_op(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT) + "\nBT (loose) Tj ET"])
    pdf.Root.MarkInfo = Dictionary(Marked=True)
    assert not _run(pdf, tmp_path).changed


def test_marked_false_is_switched_and_other_keys_kept(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT)])
    pdf.Root.MarkInfo = Dictionary(Marked=False, UserProperties=True)
    assert _run(pdf, tmp_path).changed
    with pikepdf.open(tmp_path / "out-a.pdf") as out:
        assert out.Root.MarkInfo.Marked is True
        assert out.Root.MarkInfo.UserProperties is True


def test_suspects_blocks(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT)])
    pdf.Root.MarkInfo = Dictionary(Marked=False, Suspects=True)
    assert not _run(pdf, tmp_path).changed


@pytest.mark.parametrize("bad", [3, "x", Name.Foo, pikepdf.Array([1])])
def test_malformed_markinfo_is_left_alone(tmp_path: Path, bad: Any) -> None:
    pdf = tagged_pdf([tagged_text(TEXT)])
    pdf.Root.MarkInfo = bad
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert res.results["marked"].pending


def _form(pdf: pikepdf.Pdf, content: str, **extra: Any) -> pikepdf.Object:
    form = pdf.make_stream(
        content.encode(), Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 100, 100], **extra
    )
    form.Resources = Dictionary(Font=pdf.pages[0].Resources.Font)
    return form


def test_untagged_text_inside_form_xobject_blocks(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT) + "\n/Fm0 Do"])
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=_form(pdf, "BT /F1 9 Tf (in form) Tj ET"))
    assert not _run(pdf, tmp_path).changed


def test_form_called_inside_marked_content_is_covered(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/P <</MCID 0>> BDC /Fm0 Do EMC"])
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=_form(pdf, "BT /F1 9 Tf (in form) Tj ET"))
    assert _run(pdf, tmp_path).changed


def _tree(pdf: pikepdf.Pdf, kids: list[Any], elem_pg: Any = None) -> None:
    """A structure tree whose single element has ``kids`` as /K (and /Pg if given)."""
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    elem = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, P=root, K=kids))
    if elem_pg is not None:
        elem.Pg = elem_pg
    root.K = elem
    pdf.Root.StructTreeRoot = root


def _mcr(pg: Any, mcid: int, stm: Any = None) -> Dictionary:
    d = Dictionary(Type=Name.MCR, MCID=mcid)
    if pg is not None:
        d.Pg = pg
    if stm is not None:
        d.Stm = stm
    return d


def test_form_with_its_own_marked_content_needs_an_stm_reference(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, tagged_text(TEXT) + "\n/Fm0 Do")
    form = _form(pdf, tagged_text(TEXT, mcid=1))
    page.Resources.XObject = Dictionary(Fm0=form)
    _tree(pdf, [0, _mcr(page.obj, 1, form)], page.obj)
    assert _run(pdf, tmp_path).changed


def test_form_mcid_referenced_without_stm_is_not_verifiable(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, tagged_text(TEXT) + "\n/Fm0 Do")
    page.Resources.XObject = Dictionary(Fm0=_form(pdf, tagged_text(TEXT, mcid=1)))
    _tree(pdf, [0, 1], page.obj)
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "not referenced" in res.results["marked"].pending[0].message


def test_mcid_missing_from_the_tree_blocks(tmp_path: Path) -> None:
    res = _run(tagged_pdf([tagged_text(TEXT, mcid=5)], [[0]]), tmp_path)
    assert not res.changed
    assert "not referenced" in res.results["marked"].pending[0].message


def test_mcid_referenced_for_another_page_blocks(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, tagged_text(TEXT))
    p2 = add_page(pdf, "q Q")
    _tree(pdf, [0], p2.obj)
    assert not _run(pdf, tmp_path).changed


def test_pg_is_inherited_from_the_nearest_ancestor(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, tagged_text(TEXT))
    other = add_page(pdf, "q Q")
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    outer = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Div, P=root, Pg=other.obj))
    inner = pdf.make_indirect(
        Dictionary(Type=Name.StructElem, S=Name.P, P=outer, Pg=page.obj, K=pikepdf.Array([0]))
    )
    outer.K = pikepdf.Array([inner])
    root.K = outer
    pdf.Root.StructTreeRoot = root
    assert _run(pdf, tmp_path).changed


def test_integer_k_without_any_pg_is_not_a_reference(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, tagged_text(TEXT))
    _tree(pdf, [0])
    assert not _run(pdf, tmp_path).changed


def test_mcr_needs_its_own_pg(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, tagged_text(TEXT))
    _tree(pdf, [_mcr(None, 0)], page.obj)
    assert not _run(pdf, tmp_path).changed


def test_artifact_text_needs_no_reference(tmp_path: Path) -> None:
    content = tagged_text(TEXT) + "\n/Artifact <</MCID 7>> BDC BT /F1 9 Tf (n) Tj ET EMC"
    assert _run(tagged_pdf([content]), tmp_path).changed


def test_innermost_mcid_decides(tmp_path: Path) -> None:
    unref_inner = "/P <</MCID 0>> BDC /Span <</MCID 9>> BDC BT /F1 9 Tf (a) Tj ET EMC EMC"
    assert not _run(tagged_pdf([unref_inner]), tmp_path, "a.pdf").changed
    unref_outer = "/P <</MCID 9>> BDC /Span <</MCID 0>> BDC BT /F1 9 Tf (a) Tj ET EMC EMC"
    assert _run(tagged_pdf([unref_outer]), tmp_path, "b.pdf").changed


def test_unreferenced_mcid_without_text_is_fine(tmp_path: Path) -> None:
    content = tagged_text(TEXT) + "\n/Figure <</MCID 4>> BDC q Q EMC"
    assert _run(tagged_pdf([content]), tmp_path).changed


def test_self_referencing_form_terminates(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/P <</MCID 0>> BDC /Fm0 Do EMC"])
    form = _form(pdf, "/Fm0 Do BT /F1 9 Tf (x) Tj ET")
    form.Resources.XObject = Dictionary(Fm0=form)
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=form)
    assert _run(pdf, tmp_path).changed


def test_form_chain_deeper_than_the_cap_is_reported(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/P <</MCID 0>> BDC /Fm0 Do EMC"])
    forms = [_form(pdf, "BT /F1 9 Tf (x) Tj ET") for _ in range(12)]
    for i, f in enumerate(forms[:-1]):
        f.write(b"/Fm0 Do")
        f.Resources.XObject = Dictionary(Fm0=forms[i + 1])
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=forms[0])
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "too large" in res.results["marked"].pending[0].message


def test_undecodable_content_is_reported_not_raised(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT)])
    bad = pdf.make_stream(b"not flate data at all", Filter=Name.FlateDecode)
    pdf.pages[0].Contents = bad
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "could not be parsed" in res.results["marked"].pending[0].message


def test_wrong_types_in_resources_and_bdc(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/P /Nope BDC BT (a) Tj ET EMC /P 5 BDC BT (b) Tj ET EMC"])
    pdf.pages[0].Resources.Properties = 7
    pdf.pages[0].Resources.XObject = Name.X
    assert not _run(pdf, tmp_path).changed


def test_missing_contents_is_fine(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT)])
    pdf.add_blank_page()
    del pdf.pages[1].obj["/Contents"]
    assert _run(pdf, tmp_path).changed


def test_negative_or_bool_mcid_is_not_marked_content(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(TEXT) + "\n/P <</MCID -1>> BDC BT (a) Tj ET EMC"])
    assert not _run(pdf, tmp_path).changed


def test_cyclic_structure_tree_terminates(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, "BT (a) Tj ET")
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    elem = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, P=root))
    elem.K = pikepdf.Array([elem])
    root.K = elem
    pdf.Root.StructTreeRoot = root
    assert not _run(pdf, tmp_path).changed


@settings(max_examples=40, deadline=None)
@given(
    st.lists(
        st.lists(st.sampled_from(["tagged", "artifact", "loose"]), max_size=4),
        min_size=1,
        max_size=3,
    )
)
def test_marked_exactly_when_nothing_is_loose(layout: list[list[str]]) -> None:
    import tempfile

    snippets = {
        "tagged": "/P <</MCID 0>> BDC BT /F1 9 Tf (a) Tj ET EMC",
        "artifact": "/Artifact <</Type /Pagination>> BDC BT /F1 9 Tf (1) Tj ET EMC",
        "loose": "BT /F1 9 Tf (b) Tj ET",
    }
    pages = ["\n".join(snippets[k] for k in page) or "q Q" for page in layout]
    pdf = tagged_pdf(pages, [[0]] * len(pages))
    with tempfile.TemporaryDirectory() as d:
        res = _run(pdf, Path(d))
        expect = not any("loose" in page for page in layout)
        assert res.changed == expect
        if expect:
            again = run_pipeline([MarkedPass()], Path(d) / "out-a.pdf", Path(d) / "x.pdf")
            assert not again.changed

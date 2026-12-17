from __future__ import annotations

from pathlib import Path

import pikepdf
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bench.fixtures.make import make_tagged_pdf, make_text_pdf
from bench.structure import MAX_DEPTH, StructureCounts, inspect_pdf, is_regression


def test_untagged_is_zero(tmp_path: Path) -> None:
    pages, c = inspect_pdf(make_text_pdf(tmp_path / "a.pdf", ["x", "y"]))
    assert pages == 2
    assert (c.orphans, c.dangling, c.tagged) == (0, 0, False)


def test_consistent_tagged_is_clean(tmp_path: Path) -> None:
    _, c = inspect_pdf(make_tagged_pdf(tmp_path / "a.pdf", [0, 1, 2], [0, 1, 2]))
    assert (c.orphans, c.dangling, c.tagged) == (0, 0, True)


def test_orphan_mcid_counted(tmp_path: Path) -> None:
    _, c = inspect_pdf(make_tagged_pdf(tmp_path / "a.pdf", [0, 1, 2], [0]))
    assert (c.orphans, c.dangling) == (2, 0)


def test_dangling_reference_counted(tmp_path: Path) -> None:
    _, c = inspect_pdf(make_tagged_pdf(tmp_path / "a.pdf", [0], [0, 5, 6]))
    assert (c.orphans, c.dangling) == (0, 2)


def test_mcr_dict_with_own_pg(tmp_path: Path) -> None:
    ok = make_tagged_pdf(tmp_path / "ok.pdf", [0, 1], [0, 1], use_mcr=True, mcr_pg_on_mcr=True)
    _, c = inspect_pdf(ok)
    assert (c.orphans, c.dangling) == (0, 0)
    bad = make_tagged_pdf(tmp_path / "bad.pdf", [0], [0, 9], use_mcr=True, mcr_pg_on_mcr=True)
    _, c = inspect_pdf(bad)
    assert (c.orphans, c.dangling) == (0, 1)


def test_missing_pg_everywhere_counts_as_dangling(tmp_path: Path) -> None:
    path = make_tagged_pdf(tmp_path / "a.pdf", [0], [0])
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        elem = pdf.Root.StructTreeRoot.K[0].K[0]
        del elem["/Pg"]
        pdf.save(path)
    _, c = inspect_pdf(path)
    assert c.dangling == 1
    assert c.orphans == 1


def test_cycle_and_depth_are_guarded(tmp_path: Path) -> None:
    path = make_tagged_pdf(tmp_path / "a.pdf", [0], [0])
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        doc = pdf.Root.StructTreeRoot.K[0]
        elem = doc.K[0]
        elem.K = pikepdf.Array([0, doc])  # cycle back to the parent
        pdf.save(path)
    _, c = inspect_pdf(path)
    assert (c.orphans, c.dangling) == (0, 0)

    deep = make_tagged_pdf(tmp_path / "deep.pdf", [0], [0])
    with pikepdf.open(deep, allow_overwriting_input=True) as pdf:
        node = pdf.Root.StructTreeRoot.K[0]
        for _ in range(MAX_DEPTH + 10):
            child = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructElem, P=node))
            node.K = pikepdf.Array([child])
            node = child
        pdf.save(deep)
    _, c = inspect_pdf(deep)
    assert c.depth_cap_hits >= 1


def test_regression_rule() -> None:
    a = StructureCounts(1, 1, True)
    assert not is_regression(a, StructureCounts(1, 1, True))
    assert not is_regression(a, StructureCounts(0, 0, True))
    assert is_regression(a, StructureCounts(2, 1, True))
    assert is_regression(a, StructureCounts(1, 2, True))


@settings(max_examples=25, deadline=None)
@given(
    content=st.sets(st.integers(0, 15), max_size=8),
    tree=st.sets(st.integers(0, 15), max_size=8),
)
def test_counts_match_set_arithmetic(content: set[int], tree: set[int]) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        p = make_tagged_pdf(Path(d) / "a.pdf", sorted(content), sorted(tree))
        _, c = inspect_pdf(p)
    assert c.orphans == len(content - tree)
    assert c.dangling == len(tree - content)


def _link_pdf(tmp_path: Path, *, how: str) -> Path:
    """A tagged page with one link. ``how``: ok, array, no-entry, no-tree, wrong-obj, no-objr,
    no-struct-parent, kids-ok."""
    pdf = pikepdf.new()
    pdf.add_blank_page()
    page = pdf.pages[0]
    annot = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 0, 9, 9])
    )
    other = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.Annot, Subtype=pikepdf.Name.Link, Rect=[0, 0, 9, 9])
    )
    page.obj.Annots = pikepdf.Array([annot])
    root = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.StructTreeRoot))
    doc = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Document, P=root)
    )
    target = other if how == "wrong-obj" else annot
    objr = pikepdf.Dictionary(Type=pikepdf.Name.OBJR, Obj=target, Pg=page.obj)
    elem = pdf.make_indirect(
        pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Link, P=doc)
    )
    if how == "array":
        elem.K = pikepdf.Array([5, objr])
    elif how == "no-objr":
        elem.K = pikepdf.Array([5])
    else:
        elem.K = objr
    doc.K = pikepdf.Array([elem])
    root.K = pikepdf.Array([doc])
    if how != "no-struct-parent":
        annot.StructParent = 3
    if how == "kids-ok":
        leaf = pdf.make_indirect(pikepdf.Dictionary(Limits=[3, 3], Nums=[3, elem]))
        root.ParentTree = pdf.make_indirect(pikepdf.Dictionary(Kids=[leaf]))
    elif how != "no-tree":
        entries = [] if how == "no-entry" else [3, elem]
        root.ParentTree = pdf.make_indirect(pikepdf.Dictionary(Nums=entries))
    pdf.Root.StructTreeRoot = root
    path = tmp_path / "link.pdf"
    pdf.save(path)
    return path


@pytest.mark.parametrize(
    ("how", "broken"),
    [
        ("ok", 0),
        ("array", 0),
        ("kids-ok", 0),
        ("no-struct-parent", 0),
        ("no-entry", 1),
        ("no-tree", 1),
        ("wrong-obj", 1),
        ("no-objr", 1),
    ],
)
def test_broken_annot_refs(tmp_path: Path, how: str, broken: int) -> None:
    _, c = inspect_pdf(_link_pdf(tmp_path, how=how))
    assert c.broken_annot_refs == broken


def test_shared_annotation_counts_once(tmp_path: Path) -> None:
    path = _link_pdf(tmp_path, how="no-entry")
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        pdf.add_blank_page()
        pdf.pages[1].obj.Annots = pikepdf.Array([pdf.pages[0].obj.Annots[0]])
        pdf.save(path)
    _, c = inspect_pdf(path)
    assert c.broken_annot_refs == 1


def test_broken_refs_are_a_regression_and_old_results_load() -> None:
    a = StructureCounts(0, 0, True, broken_annot_refs=2)
    assert not is_regression(a, StructureCounts(0, 0, True, broken_annot_refs=2))
    assert not is_regression(a, StructureCounts(0, 0, True, broken_annot_refs=0))
    assert is_regression(a, StructureCounts(0, 0, True, broken_annot_refs=3))
    from bench.results import _structure

    old = {"orphans": 1, "dangling": 2, "tagged": True}  # a result file from before the field
    assert _structure(old).broken_annot_refs == 0
    assert a.to_json()["broken_annot_refs"] == 2

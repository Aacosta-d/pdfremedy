from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_link, add_page, new_pdf, save, tagged_pdf, tagged_text
from hypothesis import given, settings
from hypothesis import strategies as st
from pikepdf import Name

from pdfremedy.core.model import Context
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes.tabs_order import TabsOrderPass


def _run(pdf: pikepdf.Pdf, tmp_path: Path) -> PipelineResult:
    return run_pipeline([TabsOrderPass()], save(pdf, tmp_path / "a.pdf"), tmp_path / "out.pdf")


def _tabs(tmp_path: Path) -> list[Any]:
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        return [None if "/Tabs" not in p.obj else str(p.obj.Tabs) for p in pdf.pages]


def test_sets_tabs_only_on_pages_with_annotations(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(["a"])] * 3, [[0]] * 3)
    add_link(pdf, 1)
    res = _run(pdf, tmp_path)
    assert res.changed
    assert [n.page for n in res.results["tabs-order"].changes] == [2]
    assert _tabs(tmp_path) == [None, "/S", None]


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(["a"])])
    add_link(pdf)
    _run(pdf, tmp_path)
    again = run_pipeline([TabsOrderPass()], tmp_path / "out.pdf", tmp_path / "again.pdf")
    assert not again.changed


def test_other_tabs_value_is_replaced(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(["a"])])
    add_link(pdf)
    pdf.pages[0].obj.Tabs = Name.R
    assert _run(pdf, tmp_path).changed
    assert _tabs(tmp_path) == ["/S"]


def test_already_s_is_left_alone(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(["a"])])
    add_link(pdf)
    pdf.pages[0].obj.Tabs = Name.S
    assert not _run(pdf, tmp_path).changed


def test_untagged_document_is_left_alone(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, "BT (a) Tj ET")
    add_link(pdf)
    assert not _run(pdf, tmp_path).changed


def test_empty_annots_array_is_not_an_annotation(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(["a"])])
    pdf.pages[0].obj.Annots = pikepdf.Array()
    assert not _run(pdf, tmp_path).changed


@pytest.mark.parametrize("bad", [5, "x", Name.Foo, pikepdf.Dictionary(A=1)])
def test_annots_of_the_wrong_type_are_reported(tmp_path: Path, bad: Any) -> None:
    pdf = tagged_pdf([tagged_text(["a"])])
    pdf.pages[0].obj.Annots = bad
    # applied in memory: qpdf drops a malformed /Annots when it saves
    res = TabsOrderPass().apply(pdf, Context(source=tmp_path / "x.pdf"))
    assert not res.changed
    assert res.pending[0].page == 1


def test_annots_holding_only_junk_is_not_an_annotation(tmp_path: Path) -> None:
    pdf = tagged_pdf([tagged_text(["a"])])
    pdf.pages[0].obj.Annots = pikepdf.Array([1, "x", Name.Foo, None])
    assert not _run(pdf, tmp_path).changed


@settings(max_examples=25, deadline=None)
@given(st.lists(st.booleans(), min_size=1, max_size=6))
def test_exactly_the_pages_with_annotations_change(has_annot: list[bool]) -> None:
    import tempfile

    pdf = tagged_pdf([tagged_text(["a"])] * len(has_annot), [[0]] * len(has_annot))
    for i, h in enumerate(has_annot):
        if h:
            add_link(pdf, i)
    with tempfile.TemporaryDirectory() as d:
        res = _run(pdf, Path(d))
        assert [n.page for n in res.results["tabs-order"].changes] == [
            i + 1 for i, h in enumerate(has_annot) if h
        ]
        again = run_pipeline([TabsOrderPass()], Path(d) / "out.pdf", None)
        assert not again.changed

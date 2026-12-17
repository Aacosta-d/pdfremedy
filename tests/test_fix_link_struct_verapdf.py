"""link-struct moves 7.18.5-1 from fail to pass on generated PDFs, with no new failure."""

from __future__ import annotations

from pathlib import Path

import pytest
from builders import StructDoc, tagged_at
from test_fix_verapdf import failed_rules

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.verapdf

TEXT = tagged_at(0, 40, 700, "Read the annual report") + tagged_at(1, 40, 600, "Elsewhere")


def _check(doc: StructDoc, tmp_path: Path) -> None:
    src = doc.save(tmp_path / "in.pdf")
    before = failed_rules(src)
    assert "7.18.5-1" in before
    out = tmp_path / "out.pdf"
    res = run_pipeline([REGISTRY["link-struct"]()], src, out)
    assert res.changed
    after = failed_rules(out)
    assert "7.18.5-1" not in after, after
    assert after <= before, after - before


def test_link_without_struct_parent(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.add_annot([30, 695, 200, 712])
    _check(doc, tmp_path)


def test_link_under_a_reference(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1])
    doc.reference_link([30, 695, 200, 712], key=1)
    _check(doc, tmp_path)


def test_both_kinds_with_a_kids_tree(tmp_path: Path) -> None:
    doc = StructDoc(TEXT, [0, 1], tree="kids")
    doc.reference_link([30, 695, 200, 712], key=1)
    doc.add_annot([30, 595, 200, 612])
    _check(doc, tmp_path)

"""tag-basic moves 7.1-3 from fail to pass on a simple generated document."""

from __future__ import annotations

from pathlib import Path

import pytest
from builders import EN, add_page, new_pdf, paragraph, save, text_at, text_ops
from pikepdf import String
from test_fix_verapdf import failed_rules

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.verapdf


def test_7_1_3_stops_failing(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(
        pdf,
        text_ops(paragraph(EN, 800)[:5], top=700)
        + "\n"
        + "0 0 1 rg 100 300 50 50 re f\n"
        + text_at(300, 40, "Page 1"),
    )
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    before = failed_rules(src)
    assert "7.1-3" in before
    out = tmp_path / "out.pdf"
    assert run_pipeline([REGISTRY["tag-basic"]()], src, out).changed
    after = failed_rules(out)
    assert "7.1-3" not in after, after
    assert "6.2-1" not in after, after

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


def test_headings_and_a_list_pass_7_4_2_1_and_7_1_3(tmp_path: Path) -> None:
    from test_fix_tag_basic_structure import BODY, BULLET, para, put

    page = put(72, 670, "Annual report", 16) + para(72, 640, BODY)
    page += put(72, 560, "Background", 13) + para(72, 530, BODY)
    y = 440.0
    for text in ("one", "two", "three"):
        page += put(72, y, BULLET) + put(90, y, f"Item {text}")
        y -= 14
    pdf = new_pdf()
    add_page(pdf, page)
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    assert run_pipeline([REGISTRY["tag-basic"]()], src, out).changed
    from test_fix_tag_basic import outline

    assert [t for t, _ in outline(out)] == ["/H1", "/P", "/H2", "/P", "/L"]
    after = failed_rules(out)
    assert "7.4.2-1" not in after, after
    assert "7.1-3" not in after, after

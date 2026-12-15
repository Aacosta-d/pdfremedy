"""link-contents moves 7.18.5-2 and 7.18.1-2 from fail to pass on a generated PDF."""

from __future__ import annotations

from pathlib import Path

import pytest
from builders import add_page, new_pdf, save
from pikepdf import Array, String
from test_fix_link_contents import link, text_at
from test_fix_verapdf import failed_rules

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.verapdf


def test_links_pass_after_the_fix(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, text_at(40, 700, "Read the annual report") + text_at(40, 600, "Elsewhere"))
    pdf.Root.Lang = String("en")
    page.obj.Annots = Array(
        [
            link(pdf, [30, 695, 200, 712]),  # text under it
            link(pdf, [300, 300, 400, 320], uri="https://example.org/"),  # URL only
            link(pdf, [300, 200, 400, 220], uri="mailto:ana@example.org?subject=x"),
        ]
    )
    src = save(pdf, tmp_path / "in.pdf")
    before = failed_rules(src)
    assert {"7.18.5-2", "7.18.1-2"} <= before
    out = tmp_path / "out.pdf"
    res = run_pipeline([REGISTRY["link-contents"]()], src, out)
    assert res.changed
    after = failed_rules(out)
    assert not ({"7.18.5-2", "7.18.1-2"} & after), after
    assert after <= before, after - before

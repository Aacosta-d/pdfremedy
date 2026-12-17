"""artifacts-graphics moves 7.1-3 from fail to pass when rules and shading were the only cause."""

from __future__ import annotations

from pathlib import Path

import pytest
from builders import add_parent_tree, save, tagged_pdf, tagged_run
from test_fix_verapdf import failed_rules

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.verapdf

CONTENT = "\n".join(
    [
        "0.9 g 40 680 200 30 re f",
        tagged_run("Cell text", 50, 690),
        "0 G 1 w 40 670 m 240 670 l S",
        "0.5 g 40 660 200 1 re f",
        "0 0 0 RG 0.5 w 40 640 m 240 640 l S",
    ]
)


def build(path: Path, content: str) -> Path:
    pdf = tagged_pdf([content])
    add_parent_tree(pdf)
    return save(pdf, path)


def test_rules_and_shading_stop_failing_7_1_3(tmp_path: Path) -> None:
    src = build(tmp_path / "in.pdf", CONTENT)
    before = failed_rules(src)
    assert "7.1-3" in before
    out = tmp_path / "out.pdf"
    res = run_pipeline([REGISTRY["artifacts-graphics"]()], src, out)
    assert res.changed
    after = failed_rules(out)
    assert "7.1-3" not in after, after
    assert after <= before, after - before


def test_a_chart_keeps_failing(tmp_path: Path) -> None:
    content = CONTENT + "\n0 0 1 rg 100 100 30 80 re f"
    src = build(tmp_path / "in.pdf", content)
    out = tmp_path / "out.pdf"
    run_pipeline([REGISTRY["artifacts-graphics"]()], src, out)
    assert "7.1-3" in failed_rules(out)

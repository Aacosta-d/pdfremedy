"""artifacts-graphics must not change how a page looks or what its text says."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pikepdf
import pytest
from builders import loose_run, operators, render, save, tagged_pdf, tagged_run
from pikepdf import Dictionary, Name

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes.artifacts_graphics import ArtifactsGraphicsPass

pytestmark = pytest.mark.needs_pdftoppm

LINES = "0 0 0 RG 2 w 50 600 m 550 600 l S 1 0 0 RG 0.5 w 50 580 m 550 580 l s"
RECTS = "0.5 g 50 560 500 1 re f 0.2 0.4 0.8 rg 50 540 1 100 re f"
CELL = "0.85 0.9 1 rg 40 680 200 30 re f"
BARS = "0 0 1 rg 100 100 30 80 re f 0.8 0 0 rg 150 100 30 120 re f"
CURVE = "0 0.6 0 rg 300 300 m 320 360 340 360 360 300 c f"


def pdftotext(path: Path) -> str:
    r = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, check=True)
    return r.stdout.decode("utf-8", "replace")


def check(src: Path, tmp_path: Path, *, changes: bool = True) -> Path:
    out = tmp_path / "out.pdf"
    res = run_pipeline([ArtifactsGraphicsPass()], src, out)
    assert res.changed is changes
    assert render(src) == render(out)
    assert pdftotext(src) == pdftotext(out)
    return out


def test_lines_rects_cells_and_everything_that_must_stay(tmp_path: Path) -> None:
    content = "\n".join(
        [
            tagged_run("Title", 50, 740),
            LINES,
            RECTS,
            CELL,
            tagged_run("Cell", 50, 690),
            BARS,
            CURVE,
            loose_run("loose", 50, 400),
            "q 2 0 0 2 0 0 cm 0.5 g 25 200 100 0.4 re f Q",
            "q 0 1 -1 0 612 0 cm 0 g 1 w 10 10 m 400 10 l S Q",
            "q 0.7071 0.7071 -0.7071 0.7071 300 0 cm 0 g 1 w 0 0 m 200 0 l S Q",
        ]
    )
    out = check(save(tagged_pdf([content]), tmp_path / "in.pdf"), tmp_path)
    ops = [op for op, _ in operators(out)]
    assert ops.count("BMC") == 3  # lines, rects and cell in one run; the scaled and turned ones
    # every curve, bar and loose string is still outside of any sequence
    inside = False
    for op in ops:
        inside = True if op == "BMC" else False if op == "EMC" else inside
        assert not (inside and op in ("c", "BT"))


def test_untagged_text_page_is_not_touched(tmp_path: Path) -> None:
    src = save(tagged_pdf([f"{LINES}\n{loose_run('a', 100, 100)}"]), tmp_path / "in.pdf")
    check(src, tmp_path)


def test_multiple_streams_and_shared_streams(tmp_path: Path) -> None:
    pdf = tagged_pdf([LINES, LINES, f"{CELL}\n{tagged_run('Cell', 50, 690)}"])
    first = pdf.pages[0]
    first.Contents = pikepdf.Array(
        [
            pdf.make_stream(b"q " + LINES.split("\n")[0].encode()),
            pdf.make_stream(b" Q " + RECTS.encode()),
        ]
    )
    pdf.pages[1].Contents = pdf.make_stream(LINES.encode())
    pdf.pages[1].Resources = pdf.pages[2].Resources
    shared = pdf.pages[2].obj.Contents
    pdf.add_blank_page()
    pdf.pages[3].Contents = shared
    pdf.pages[3].Resources = pdf.pages[2].Resources
    src = save(pdf, tmp_path / "in.pdf")
    out = check(src, tmp_path)
    with pikepdf.open(out) as p:
        assert p.pages[2].obj.Contents.objgen != p.pages[3].obj.Contents.objgen


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_rotated_pages_with_an_offset_media_box(tmp_path: Path, rotate: int) -> None:
    content = f"{LINES}\n{CELL}\n{tagged_run('Cell', 50, 690)}\n{BARS}\n{loose_run('x', 300, 500)}"
    pdf = tagged_pdf([content])
    page = pdf.pages[0]
    page.MediaBox = [20, 30, 632, 822]
    page.Rotate = rotate
    out = check(save(pdf, tmp_path / "in.pdf"), tmp_path)
    assert [op for op, _ in operators(out)].count("BMC") == 1  # lines, rects and cell in one run


def test_forms_are_not_touched(tmp_path: Path) -> None:
    pdf = tagged_pdf([f"{LINES}\n/Fm0 Do"])
    form = pdf.make_stream(
        f"{LINES}\n{RECTS}".encode(),
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 612, 792],
    )
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=form)
    check(save(pdf, tmp_path / "in.pdf"), tmp_path)

"""artifacts-graphics: the conservative limits of rules 1 and 2 (shape, line width, dense
patterns, lines through text)."""

from __future__ import annotations

from pathlib import Path

import pytest
from builders import operators, save, tagged_pdf, tagged_run
from pikepdf import Dictionary

from pdfremedy.core.model import PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes.artifacts_graphics import ArtifactsGraphicsPass

TEXT = tagged_run("Hello world", 50, 700)


def run(tmp_path: Path, content: str) -> tuple[PassResult, Path, Path]:
    src = save(tagged_pdf([content]), tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    res = run_pipeline([ArtifactsGraphicsPass()], src, out)
    return res.results["artifacts-graphics"], src, out


def artifacts(path: Path) -> int:
    return sum(1 for op, args in operators(path) if op == "BMC" and args == ("/Artifact",))


def untouched(tmp_path: Path, content: str) -> PassResult:
    res, src, out = run(tmp_path, content)
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    return res


def test_qr_like_grid_of_tiny_squares_is_left(tmp_path: Path) -> None:
    cells = " ".join(f"{100 + 2 * i} {100 + 2 * j} 1 1 re f" for i in range(10) for j in range(10))
    untouched(tmp_path, f"{TEXT}\n{cells}")


def test_short_thin_rectangle_is_left(tmp_path: Path) -> None:
    untouched(tmp_path, "100 100 5 1 re f 200 200 30 6 re f")


def test_barcode_of_parallel_thin_rectangles_is_left_and_counted(tmp_path: Path) -> None:
    bars = " ".join(f"{100 + 2 * i} 100 1 40 re f" for i in range(20))
    res = untouched(tmp_path, f"{TEXT}\n{bars}")
    assert "1 pattern of many parallel lines (they may be barcodes)" in res.pending[-1].message


def test_barcode_of_stroked_lines_is_left(tmp_path: Path) -> None:
    bars = " ".join(f"{100 + 2 * i} 100 m {100 + 2 * i} 140 l S" for i in range(12))
    untouched(tmp_path, f"{TEXT}\n{bars}")


def test_eleven_parallel_lines_are_still_marked(tmp_path: Path) -> None:
    bars = " ".join(f"{100 + 2 * i} 100 m {100 + 2 * i} 140 l S" for i in range(11))
    _, _, out = run(tmp_path, f"{TEXT}\n{bars}")
    assert artifacts(out) >= 1


def test_wide_stroked_line_is_left(tmp_path: Path) -> None:
    untouched(tmp_path, f"{TEXT}\n20 w 50 600 m 550 600 l S")


def test_line_width_from_graphics_state_and_matrix_counts(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/G0 gs 50 600 m 550 600 l S", "q 10 0 0 10 0 0 cm 5 60 m 55 60 l S Q"])
    pdf.pages[0].Resources.ExtGState = Dictionary(G0=Dictionary(LW=12))
    src = save(pdf, tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    res = run_pipeline([ArtifactsGraphicsPass()], src, out).results["artifacts-graphics"]
    assert res.changes == ()  # page 1 by /LW, page 2 by 1 pt x 10


def test_line_width_is_restored_by_q(tmp_path: Path) -> None:
    _, _, out = run(tmp_path, f"{TEXT}\nq 20 w Q 50 600 m 550 600 l S")
    assert artifacts(out) == 1


def test_short_line_is_left(tmp_path: Path) -> None:
    untouched(tmp_path, f"{TEXT}\n50 600 m 54 600 l S")


def test_strikethrough_is_left_and_counted(tmp_path: Path) -> None:
    res = untouched(tmp_path, f"{TEXT}\n0 0 0 RG 45 704 m 125 704 l S")
    assert "1 line through text (they may be strikethrough)" in res.pending[-1].message


def test_strikethrough_rectangle_is_left(tmp_path: Path) -> None:
    untouched(tmp_path, f"{TEXT}\n45 704 80 1 re f")


def test_underline_below_the_baseline_is_marked(tmp_path: Path) -> None:
    res, _, out = run(tmp_path, f"{TEXT}\n45 698 m 125 698 l S")
    assert res.changes and artifacts(out) == 1


def test_table_borders_are_marked(tmp_path: Path) -> None:
    rows = " ".join(f"50 {y} m 550 {y} l S" for y in (500, 520, 540))
    cols = " ".join(f"{x} 500 m {x} 540 l S" for x in (50, 200, 350, 550))
    cell = tagged_run("Cell", 60, 510)
    res, _, out = run(tmp_path, f"{cell}\n{rows} {cols}")
    assert res.changes[0].message == "Marked 7 decorative path(s) as artifacts."
    assert artifacts(out) >= 1


def test_double_rule_is_marked(tmp_path: Path) -> None:
    res, _, _ = run(tmp_path, f"{TEXT}\n50 600 m 550 600 l S 50 602 m 550 602 l S")
    assert res.changes[0].message == "Marked 2 decorative path(s) as artifacts."


def test_unreadable_text_leaves_a_page_with_horizontal_lines_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.fixes import artifacts_graphics

    monkeypatch.setattr(artifacts_graphics, "iter_chars", lambda *a, **k: iter(()))
    res, src, out = run(tmp_path, f"{TEXT}\n50 600 m 550 600 l S")
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    assert res.pending[0].page == 1


NEAR = "next to a graphic that was left alone"


def test_qr_modules_merged_into_runs_are_left_with_the_grid(tmp_path: Path) -> None:
    squares = " ".join(f"{100 + 2 * i} {100 + 2 * j} 1 1 re f" for i in range(6) for j in range(9))
    runs = " ".join(f"{100 + 3 * i} 118 1.1 8 re f" for i in range(3))
    res = untouched(tmp_path, f"{TEXT}\n{squares}\n{runs}")
    assert "3 lines or rectangles next to a graphic that was left alone" in res.pending[-1].message


def test_axis_touching_the_bars_of_a_chart_is_left(tmp_path: Path) -> None:
    bars = " ".join(f"{60 + 40 * i} 100 20 {30 + 10 * i} re f" for i in range(4))
    res = untouched(tmp_path, f"{TEXT}\n{bars}\n50 100 m 250 100 l S")
    assert "1 line or rectangle " + NEAR in res.pending[-1].message


def test_table_borders_and_cell_shading_next_to_tagged_text_are_marked(tmp_path: Path) -> None:
    rows = " ".join(f"50 {y} m 550 {y} l S" for y in (500, 520, 540))
    cell = tagged_run("Cell", 60, 510)
    res, _, out = run(tmp_path, f"{cell}\n{rows}\n55 505 200 14 re f")
    assert res.changes and artifacts(out) >= 1
    assert all(NEAR not in n.message for n in res.pending)


def test_page_rule_far_from_a_graphic_is_marked(tmp_path: Path) -> None:
    curves = " ".join(
        f"{100 + 30 * i} 400 m {105 + 30 * i} 420 {115 + 30 * i} 420 {120 + 30 * i} 400 c S"
        for i in range(4)
    )
    res, _, out = run(tmp_path, f"{TEXT}\n{curves}\n50 100 m 550 100 l S")
    assert res.changes and artifacts(out) == 1


def test_underline_next_to_one_icon_curve_is_marked(tmp_path: Path) -> None:
    res, _, out = run(
        tmp_path, f"{TEXT}\n45 698 m 125 698 l S\n100 690 m 105 695 110 695 115 690 c S"
    )
    assert res.changes and artifacts(out) == 1
    assert all(NEAR not in n.message for n in res.pending)

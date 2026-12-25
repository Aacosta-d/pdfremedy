"""artifacts-graphics: corners of borders, invisible white rectangles and frames."""

from __future__ import annotations

import shutil
import time
from pathlib import Path

import pikepdf
import pytest
from builders import add_parent_tree, loose_run, render, save, tagged_pdf, tagged_run
from pikepdf import Array, Dictionary, Name, Pdf
from test_fix_verapdf import failed_rules

from pdfremedy.core.model import PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import _artifact_scan, _artifact_shapes
from pdfremedy.fixes._artifact_scan import Budget
from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes.artifacts_graphics import ArtifactsGraphicsPass

TEXT = tagged_run("Hello world", 50, 700)
RULE = "101 600 200 1 re f"
CORNER = "100 600 1 1 re f"


def fix(tmp_path: Path, pdf: Pdf) -> tuple[PassResult, Path, Path]:
    src = save(pdf, tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    res = run_pipeline([ArtifactsGraphicsPass()], src, out)
    return res.results["artifacts-graphics"], src, out


def marked(tmp_path: Path, content: str) -> int:
    res, src, out = fix(tmp_path, tagged_pdf([content]))
    if not res.changes:
        assert out.read_bytes() == src.read_bytes()
        return 0
    if shutil.which("pdftoppm"):  # the Windows CI has none
        assert render(out) == render(src)
    return int(res.changes[0].message.split()[1])


# ---- corners ----------------------------------------------------------------------------


def test_corner_of_a_border_is_marked(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n{CORNER} {RULE}") == 2


def test_corner_touching_only_diagonally_and_through_another_is_marked(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n99 599 1 1 re f {CORNER} {RULE}") == 3


BASELINE = "100 100 300 0.5 re f"


def test_markers_along_the_middle_of_one_rule_are_left(tmp_path: Path) -> None:
    points = " ".join(f"{x} 99.25 2 2 re f" for x in (150, 300))
    assert marked(tmp_path, f"{TEXT}\n{BASELINE} {points}") == 1
    # four of them make a graphic of it, and the rule is left with them
    points = " ".join(f"{x} 99.25 2 2 re f" for x in (150, 200, 250, 300))
    assert marked(tmp_path, f"{TEXT}\n{BASELINE} {points}") == 0
    # also two squares touching each other there, and the same rule painted twice
    assert marked(tmp_path, f"{TEXT}\n{BASELINE} 150 99.25 2 2 re f 152 99.25 2 2 re f") == 1
    assert marked(tmp_path, f"{TEXT}\n{BASELINE} {BASELINE} 150 99.25 2 2 re f") == 2


@pytest.mark.parametrize(
    "square",
    [
        "99 99.25 2 2 re f",  # covers the left end
        "400 99.25 2 2 re f",  # adjoins the right end
        "200 100.5 2 2 re f 200 98 2 2 re f",  # one rule only: see below
    ],
)
def test_a_square_at_an_end_is_a_corner(tmp_path: Path, square: str) -> None:
    expected = 1 if square.startswith("200") else 2
    assert marked(tmp_path, f"{TEXT}\n{BASELINE} {square}") == expected


def test_a_square_where_two_rules_cross_is_a_corner(tmp_path: Path) -> None:
    cross = f"{BASELINE} 200 50 0.5 100 re f 199.5 99.5 1.5 1.5 re f"
    assert marked(tmp_path, f"{TEXT}\n{cross}") == 3


def test_corner_of_a_stroked_line_and_of_an_existing_artifact(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n{CORNER} 1 w 101 600.5 m 300 600.5 l S") == 2
    assert marked(tmp_path, f"{TEXT}\n/Artifact BMC {RULE} EMC {CORNER}") == 1


def test_lone_dot_is_left(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n{CORNER}") == 0
    assert marked(tmp_path, f"{TEXT}\n98 600 1 1 re f {RULE}") == 1  # 2 pt away from the rule


def test_dot_on_a_line_that_is_not_decoration_is_left(tmp_path: Path) -> None:
    # the line runs through the text, so it may be a strikethrough
    assert marked(tmp_path, f"{TEXT}\n44 704 1 1 re f 45 704 80 1 re f") == 0


def test_a_block_of_touching_squares_is_a_drawing(tmp_path: Path) -> None:
    squares = " ".join(f"{100 - i} 600 1 1 re f" for i in range(20))
    # too many to be corners, so they are left, and the rule next to them with them
    assert marked(tmp_path, f"{TEXT}\n{squares} {RULE}") == 0


# ---- invisible rectangles ---------------------------------------------------------------

WHITE = "1 g 40 750 300 30 re f"


@pytest.mark.parametrize(
    "colour",
    [
        "1 g",
        "1 1 1 rg",
        "0 0 0 0 k",
        "/DeviceGray cs 1 sc",
        "/DeviceRGB cs 1 1 1 scn",
        "/DeviceCMYK cs 0 0 0 0 sc",
    ],
)
def test_white_box_over_nothing_is_marked(tmp_path: Path, colour: str) -> None:
    assert marked(tmp_path, f"{colour} 40 750 300 30 re f\n{TEXT}") == 1


def test_white_box_with_text_drawn_later_needs_no_text_check(tmp_path: Path) -> None:
    assert marked(tmp_path, f"1 g 40 690 300 30 re f 0 g {loose_run('loose', 50, 700)}") == 1


def test_white_box_after_paint_elsewhere_is_marked(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n0 g 40 100 50 50 re f {WHITE}") == 1


@pytest.mark.parametrize(
    "before",
    [
        "0 g 60 760 50 5 re f",  # a fill
        "0 G 3 w 60 765 m 90 765 l S",  # a line too wide to be a rule
        "0.9 g /Artifact BMC 30 740 40 20 re f EMC",  # already an artifact
        "0.9 g /P <</MCID 0>> BDC 30 740 40 20 re f EMC",  # tagged
        "0 g 30 740 100 100 m 200 800 300 700 400 760 c f",  # a curve
    ],
)
def test_white_over_earlier_paint_is_left(tmp_path: Path, before: str) -> None:
    assert marked(tmp_path, f"{before} 1 g 40 750 300 30 re f") == 0


@pytest.mark.parametrize(("overlap", "count"), [(0.14, 1), (0.16, 0)])
def test_a_strip_of_at_most_0_15_pt_under_white_does_not_count(
    tmp_path: Path, overlap: float, count: int
) -> None:
    # the grey box holds no text, so only the white one can be marked
    assert marked(tmp_path, f"0.9 g 10 750 {30 + overlap} 30 re f {WHITE}") == count


def test_white_over_an_earlier_box_is_not_counted(tmp_path: Path) -> None:
    res, _, _ = fix(tmp_path, tagged_pdf([f"0.9 g 40 750 50 20 re f {WHITE}"]))
    assert not res.changes
    assert "2 rectangles with no text" in res.pending[-1].message


def test_white_over_earlier_text_is_left_and_elsewhere_marked(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n1 g 40 690 300 30 re f") == 1  # tagged text: rule 3
    loose = loose_run("loose", 50, 700)
    assert marked(tmp_path, f"{loose}\n1 g 40 690 300 30 re f") == 0
    assert marked(tmp_path, f"{loose}\n{WHITE}") == 1


@pytest.mark.parametrize(
    "state",
    [
        Dictionary(ca=0.5),
        Dictionary(BM=Name.Multiply),
        Dictionary(SMask=Dictionary(S=Name.Luminosity)),
        Dictionary(OP=True),
        Dictionary(TR=Name.Foo),
    ],
)
def test_white_under_a_graphics_state_that_could_show_it_is_left(
    tmp_path: Path, state: Dictionary
) -> None:
    pdf = tagged_pdf([f"/G0 gs {WHITE}"])
    pdf.pages[0].Resources.ExtGState = Dictionary(G0=state)
    res, _, _ = fix(tmp_path, pdf)
    assert not res.changes


def test_plain_or_restored_graphics_state_keeps_white_invisible(tmp_path: Path) -> None:
    pdf = tagged_pdf([f"q /G0 gs Q /G1 gs {WHITE}"])
    pdf.pages[0].Resources.ExtGState = Dictionary(
        G0=Dictionary(ca=0.5), G1=Dictionary(ca=1, BM=Name.Normal, SMask=Name("/None"), op=False)
    )
    res, _, _ = fix(tmp_path, pdf)
    assert res.changes


def test_white_of_other_colour_spaces_does_not_count(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/CS0 cs 1 1 1 sc 40 750 300 30 re f /CS1 cs 0 scn 40 650 300 30 re f"])
    pdf.pages[0].Resources.ColorSpace = Dictionary(
        CS0=Array([Name.ICCBased, pdf.make_stream(b"", N=3)]),
        CS1=Array([Name.Separation, Name.Black, Name.DeviceGray, Dictionary()]),
    )
    res, _, _ = fix(tmp_path, pdf)
    assert not res.changes


def test_remapped_device_space_is_not_trusted(tmp_path: Path) -> None:
    pdf = tagged_pdf([WHITE])
    pdf.pages[0].Resources.ColorSpace = Dictionary(DefaultGray=Name.DeviceGray)
    res, _, _ = fix(tmp_path, pdf)
    assert not res.changes


def test_white_outlined_or_off_white_box_is_left(tmp_path: Path) -> None:
    assert marked(tmp_path, "1 g 40 750 300 30 re B") == 0
    assert marked(tmp_path, "0.99 g 40 750 300 30 re f") == 0


def test_invisible_boxes_are_no_graphic_next_to_a_rule(tmp_path: Path) -> None:
    boxes = " ".join(f"1 g {50 + 40 * i} 601 20 20 re f" for i in range(4))
    assert marked(tmp_path, f"{boxes} 0 g 50 600 200 1 re f\n{TEXT}") == 5


# ---- frames -----------------------------------------------------------------------------


def test_frame_around_tagged_text_is_marked(tmp_path: Path) -> None:
    assert marked(tmp_path, f"{TEXT}\n40 680 300 40 re S") == 1


@pytest.mark.parametrize(
    "content",
    [
        f"{tagged_run('x', 50, 700)}\n40 680 300 40 re S",  # a checkbox with one character
        f"{tagged_run('a b', 50, 700)}\n40 680 300 40 re S",  # two that show
        f"{loose_run('loose', 50, 700)}\n40 680 300 40 re S",
        f"{TEXT}\n{loose_run('loose', 200, 700)}\n40 680 300 40 re S",
        f"{TEXT}\n40 697 300 12 re S",  # not more than 12 pt high
        f"{TEXT}\n40 680 300 40 re 40 600 300 40 re S",
        "40 680 300 40 re S",
    ],
)
def test_other_outlines_are_left(tmp_path: Path, content: str) -> None:
    assert marked(tmp_path, content) == 0


# ---- together ---------------------------------------------------------------------------

ALL = f"1 g 40 750 300 30 re f\n0 g {TEXT}\n40 680 300 40 re S\n{CORNER} {RULE}"


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    res, _, out = fix(tmp_path, tagged_pdf([ALL]))
    assert res.changes[0].message == "Marked 4 decorative path(s) as artifacts."
    again = tmp_path / "again.pdf"
    second = run_pipeline([ArtifactsGraphicsPass()], out, again)
    assert not second.results["artifacts-graphics"].changes


@pytest.mark.verapdf
def test_shapes_stop_failing_7_1_3(tmp_path: Path) -> None:
    pdf = tagged_pdf([ALL])
    add_parent_tree(pdf)
    src = save(pdf, tmp_path / "in.pdf")
    before = failed_rules(src)
    assert "7.1-3" in before
    out = tmp_path / "out.pdf"
    run_pipeline([ArtifactsGraphicsPass()], src, out)
    after = failed_rules(out)
    assert "7.1-3" not in after, after
    assert after <= before, after - before


@pytest.mark.parametrize(
    "content",
    [
        " ".join(["1 g 0 0 600 800 re f"] * 30_000),
        " ".join(["0 g 0 0 600 800 re f"] * 20_000 + ["1 g 0 0 600 800 re f"] * 20_000),
        " ".join(["100 600 1 1 re f"] * 30_000) + " " + " ".join([RULE] * 2_000),
        "1e38 0 0 1e38 0 0 cm " * 12 + CORNER + " 0 0 m 1 0 l S 1 g " + CORNER,
        "0 0 1 1 re 1e30 1e30 1 1 re f 1 g -1e30 -1e30 2e30 2e30 re f " + CORNER,
    ],
)
def test_hostile_pages_stay_bounded(tmp_path: Path, content: str) -> None:
    start = time.monotonic()
    fix(tmp_path, tagged_pdf([content]))
    assert time.monotonic() - start < 60


def test_invisible_boxes_do_not_make_a_pattern_with_a_rule(tmp_path: Path) -> None:
    cells = " ".join(f"1 g 100 {600 + 2 * i} 40 2.5 re f" for i in range(12))
    assert marked(tmp_path, f"{cells} 0 g 100 624.5 40 1 re f") == 13


def test_scanning_without_a_budget_tracks_no_paint(monkeypatch: pytest.MonkeyPatch) -> None:
    """tag-basic reads pages with scan_page and must not pay for this rule."""

    def refuse(*args: object) -> None:
        raise AssertionError("built an underlay")

    monkeypatch.setattr(_artifact_scan, "Underlay", refuse)
    pdf = tagged_pdf([f"0 g 0 0 10 10 re f {WHITE} 1 g BT ET /X Do"])
    instructions = pikepdf.parse_content_stream(pdf.pages[0])
    scan = _artifact_scan.scan_page(instructions, pdf.pages[0].Resources, Budget(), {})
    assert scan.white == []


def test_comparisons_are_bounded_for_the_whole_document(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = 20_000
    made = [0]
    over = _artifact_shapes.over

    def counting(a: Rect, b: Rect) -> bool:
        made[0] += 1
        return over(a, b)

    monkeypatch.setattr(_artifact_shapes, "over", counting)
    monkeypatch.setattr(_artifact_shapes, "MAX_DOCUMENT_PAIRS", allowed)
    big = " ".join(f"0 g {i % 7} {i % 11} 300 300 re f" for i in range(100))
    white = " ".join(
        f"1 g {400 + 12 * (i % 10)} {400 + 12 * (i // 10)} 10 10 re f" for i in range(100)
    )
    page = f"{big} {white} {CORNER} {RULE}"
    res, _, _ = fix(tmp_path, tagged_pdf([page] * 6))
    assert 0 < made[0] <= allowed
    counts = [int(n.message.split()[1]) for n in res.changes]
    assert counts[0] > 50  # the first page had its comparisons
    assert counts[-1] == 1  # the last one only its rule: no white box, no corner

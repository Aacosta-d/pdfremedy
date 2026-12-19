"""tag-basic: headings and lists."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, esc, new_pdf, render, save
from pdfminer.high_level import extract_text
from pikepdf import Dictionary, Name, String
from test_fix_tag_basic import outline

from bench.structure import inspect_pdf
from pdfremedy.core.model import Options
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.needs_pdftoppm

BODY = [
    "The committee reviews the annual report on transport.",
    "Every citizen may read the documents that concern them.",
    "A screen reader must know the language of the text.",
]
BULLET = "\x95"  # WinAnsi bullet


def put(x: float, y: float, text: str, size: float = 11, font: str = "F1") -> str:
    return f"BT /{font} {size} Tf {x} {y} Td ({esc(text)}) Tj ET\n"


def para(
    x: float, y: float, lines: list[str], size: float = 11, font: str = "F1", lead: float = 14
) -> str:
    out = [f"BT /{font} {size} Tf {lead} TL {x} {y} Td"]
    out += [f"({esc(ln)}) Tj T*" for ln in lines]
    return "\n".join(out) + "\nET\n"


def build(tmp_path: Path, pages: list[str]) -> Path:
    pdf = new_pdf()
    for content in pages:
        page = add_page(pdf, content)
        bold = pdf.make_indirect(
            Dictionary(
                Type=Name.Font,
                Subtype=Name.Type1,
                BaseFont=Name("/Helvetica-Bold"),
                Encoding=Name.WinAnsiEncoding,
            )
        )
        page.Resources.Font.F2 = bold
    pdf.Root.Lang = String("en")
    return save(pdf, tmp_path / "in.pdf")


def tag(src: Path, out: Path) -> PipelineResult:
    return run_pipeline([REGISTRY["tag-basic"]()], src, out, options=Options())


def tagged(tmp_path: Path, pages: list[str]) -> tuple[Path, Path, PipelineResult]:
    src = build(tmp_path, pages)
    out = tmp_path / "out.pdf"
    res = tag(src, out)
    assert res.changed
    return src, out, res


def tags(path: Path) -> list[str]:
    return [t for t, _ in outline(path)]


def test_sizes_give_the_levels(tmp_path: Path) -> None:
    page = (
        put(72, 740, "Annual report", 16)
        + para(72, 700, BODY)
        + put(72, 640, "Background", 13)
        + para(72, 610, BODY)
    )
    src, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H2", "/P"]
    assert render(out) == render(src)
    assert extract_text(str(out)) == extract_text(str(src))
    _, counts = inspect_pdf(out)
    assert (counts.orphans, counts.dangling) == (0, 0)


def test_a_bold_line_at_body_size_is_the_lowest_level(tmp_path: Path) -> None:
    page = (
        put(72, 740, "Annual report", 16)
        + para(72, 710, BODY)
        + put(72, 640, "Overview", 11, "F2")
        + para(72, 626, BODY)
    )
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H2", "/P"]


def test_a_bold_line_alone_is_h1(tmp_path: Path) -> None:
    page = put(72, 740, "Overview", 11, "F2") + para(72, 726, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P"]


def test_large_lines_with_no_body_after_them_stay_paragraphs(tmp_path: Path) -> None:
    page = para(72, 740, BODY) + put(72, 600, "First large line", 16) + put(72, 520, "Second", 16)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/P", "/P"]


def test_a_line_ending_with_a_colon_is_a_paragraph(tmp_path: Path) -> None:
    page = put(72, 740, "Contents:", 16) + para(72, 710, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/P"]


def test_a_heading_followed_by_a_page_break_uses_the_next_page(tmp_path: Path) -> None:
    pages = [para(72, 740, BODY) + put(72, 100, "Next steps", 16), para(72, 740, BODY)]
    _, out, _ = tagged(tmp_path, pages)
    assert tags(out) == ["/P", "/H1", "/P"]


def test_the_first_heading_is_h1_even_if_a_larger_size_comes_later(tmp_path: Path) -> None:
    page = (
        put(72, 740, "Details", 13)
        + para(72, 710, BODY)
        + put(72, 640, "Annual report", 16)
        + para(72, 610, BODY)
    )
    _, out, res = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H1", "/P"]
    notes = [n.message for n in res.results["tag-basic"].pending]
    assert any("lower level" in n for n in notes)


def test_only_the_three_largest_sizes_become_headings(tmp_path: Path) -> None:
    page = ""
    top = 760.0
    for size in (20, 17, 14, 12):
        page += put(72, top, f"Heading at {size}", size) + para(72, top - 28, BODY[:2])
        top -= 100
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H2", "/P", "/H3", "/P", "/P", "/P"]


def test_a_level_never_jumps_by_two(tmp_path: Path) -> None:
    page = (
        put(72, 740, "Title", 20)
        + para(72, 700, BODY)
        + put(72, 640, "Smallest", 14)
        + para(72, 610, BODY)
        + put(72, 550, "Middle", 17)
        + para(72, 520, BODY)
    )
    _, out, _ = tagged(tmp_path, [page])
    # 20 -> H1, 17 -> H2, 14 -> H3: the order H1, H2 (14 lowered), H2
    got = tags(out)
    levels = [int(t[2]) for t in got if t.startswith("/H")]
    assert levels[0] == 1
    assert all(b <= a + 1 for a, b in itertools.pairwise(levels))


def test_a_bulleted_list_with_wrapped_lines(tmp_path: Path) -> None:
    page = para(72, 740, BODY)
    top = 640.0
    for lines in (
        ["First item that wraps onto", "a second line of text"],
        ["Second item"],
        ["Third item wraps too", "once more here"],
    ):
        page += put(72, top, BULLET) + para(90, top, lines)
        top -= 40
    src, out, _ = tagged(tmp_path, [page])
    got = outline(out)
    assert [t for t, _ in got] == ["/P", "/L"]
    items = got[1][1]
    assert len(items) == 3
    assert all(t == "/LI" and [k for k, _ in kids] == ["/Lbl", "/LBody"] for t, kids in items)
    # the wrapped line is inside the body of its item: one or two sequences, no extra element
    assert render(out) == render(src)
    assert extract_text(str(out)) == extract_text(str(src))
    _, counts = inspect_pdf(out)
    assert (counts.orphans, counts.dangling) == (0, 0)


def test_items_in_one_block_are_cut_at_the_labels(tmp_path: Path) -> None:
    page = ""
    y = 700.0
    for text in ("one", "two", "three"):
        page += put(72, y, BULLET) + put(90, y, f"Item {text}")
        y -= 14
    src, out, _ = tagged(tmp_path, [page])
    got = outline(out)
    assert [t for t, _ in got] == ["/L"]
    assert len(got[0][1]) == 3
    assert render(out) == render(src)


def test_text_before_and_after_the_list_in_the_same_block(tmp_path: Path) -> None:
    page = put(72, 700, "Bring the following") + put(72, 686, "with you now")
    page += put(72, 672, BULLET) + put(90, 672, "A pen")
    page += put(72, 658, BULLET) + put(90, 658, "A ruler")
    page += put(72, 644, "Thank you")
    src, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/L", "/P"]
    assert render(out) == render(src)


def test_numbers_that_skip_are_not_a_list(tmp_path: Path) -> None:
    page = ""
    y = 700.0
    for n in (1, 2, 4):
        page += put(72, y, f"{n}.") + put(90, y, f"Item number {n}")
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    assert "/L" not in tags(out)


def test_numbered_list(tmp_path: Path) -> None:
    page = ""
    y = 700.0
    for n in (1, 2, 3):
        page += put(72, y, f"{n}.") + put(90, y, f"Item number {n}")
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/L"]


def test_a_single_item_is_not_a_list(tmp_path: Path) -> None:
    page = para(72, 740, BODY) + put(72, 600, BULLET) + put(90, 600, "Only one")
    _, out, _ = tagged(tmp_path, [page])
    assert "/L" not in tags(out)


def test_label_and_text_in_one_operator_leave_the_label_out(tmp_path: Path) -> None:
    page = ""
    y = 700.0
    for text in ("alpha", "beta"):
        page += put(72, y, f"{BULLET} Item {text}")
        y -= 14
    src, out, _ = tagged(tmp_path, [page])
    got = outline(out)
    assert [t for t, _ in got] == ["/L"]
    for _, kids in got[0][1]:
        assert [k for k, _ in kids] == ["/LBody"]
    assert render(out) == render(src)


def test_a_nested_list_stays_inside_its_parent_item(tmp_path: Path) -> None:
    page = ""
    rows = [(72, "Parent one"), (108, "child a"), (108, "child b"), (72, "Parent two")]
    y = 700.0
    for x, text in rows:
        page += put(x, y, BULLET) + put(x + 18, y, text)
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    got = outline(out)
    assert [t for t, _ in got] == ["/L"]
    assert len(got[0][1]) == 2  # two parents, the children are text inside the first


def test_a_heading_is_not_taken_from_a_list(tmp_path: Path) -> None:
    page = para(72, 740, BODY)
    y = 640.0
    for text in ("one", "two"):
        page += put(72, y, BULLET, 16) + put(100, y, f"Item {text}", 16)
        y -= 40
    _, out, _ = tagged(tmp_path, [page])
    assert not any(t.startswith("/H") for t in tags(out))


def test_parent_tree_points_at_the_innermost_element(tmp_path: Path) -> None:
    page = put(72, 740, "Annual report", 16) + para(72, 710, BODY)
    y = 640.0
    for text in ("one", "two"):
        page += put(72, y, BULLET) + put(90, y, f"Item {text}")
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    with pikepdf.open(out) as pdf:
        entries: Any = pdf.Root.StructTreeRoot.ParentTree.Nums[1]
        names = [str(e.S) for e in entries]
        assert "/H1" in names and "/Lbl" in names and "/LBody" in names
        assert "/L" not in names and "/LI" not in names


def test_a_title_wrapped_over_two_blocks_is_one_heading(tmp_path: Path) -> None:
    page = (
        put(72, 740, "A long title that wraps onto", 16)
        + put(72, 712, "a second line", 16)
        + para(72, 680, BODY)
    )
    src, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P"]
    assert render(out) == render(src)


def test_two_headings_with_different_alignment_stay_apart(tmp_path: Path) -> None:
    page = (
        put(250, 740, "CENTRED TITLE", 16)
        + put(72, 712, "Left aligned heading", 16)
        + para(72, 680, BODY)
    )
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/H1", "/P"]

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
        put(72, 670, "Annual report", 16)
        + para(72, 640, BODY)
        + put(72, 560, "Background", 13)
        + para(72, 530, BODY)
    )
    src, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H2", "/P"]
    assert render(out) == render(src)
    assert extract_text(str(out)) == extract_text(str(src))
    _, counts = inspect_pdf(out)
    assert (counts.orphans, counts.dangling) == (0, 0)


def test_a_bold_line_at_body_size_is_the_lowest_level(tmp_path: Path) -> None:
    page = (
        put(72, 670, "Annual report", 16)
        + para(72, 640, BODY)
        + put(72, 540, "Overview", 11, "F2")
        + para(72, 526, BODY)
    )
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H2", "/P"]


def test_a_bold_line_alone_is_h1(tmp_path: Path) -> None:
    page = put(72, 670, "Overview", 11, "F2") + para(72, 656, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P"]


def test_large_lines_with_no_body_after_them_stay_paragraphs(tmp_path: Path) -> None:
    page = para(72, 670, BODY) + put(72, 560, "First large line", 16) + put(72, 480, "Second", 16)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/P", "/P"]


def test_a_line_ending_with_a_colon_is_a_paragraph(tmp_path: Path) -> None:
    page = put(72, 670, "Contents:", 16) + para(72, 640, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/P"]


def test_a_heading_followed_by_a_page_break_uses_the_next_page(tmp_path: Path) -> None:
    pages = [para(72, 670, BODY) + put(72, 200, "Next steps", 16), para(72, 670, BODY)]
    _, out, _ = tagged(tmp_path, pages)
    assert tags(out) == ["/P", "/H1", "/P"]


def test_the_first_heading_is_h1_even_if_a_larger_size_comes_later(tmp_path: Path) -> None:
    page = (
        put(72, 670, "Details", 13)
        + para(72, 640, BODY)
        + put(72, 560, "Annual report", 16)
        + para(72, 530, BODY)
    )
    _, out, res = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H1", "/P"]
    notes = [n.message for n in res.results["tag-basic"].pending]
    assert any("lower level" in n for n in notes)


def test_only_the_three_largest_sizes_become_headings(tmp_path: Path) -> None:
    page = ""
    top = 680.0
    for size in (20, 17, 14, 12):
        page += put(72, top, f"Heading at {size}", size) + para(72, top - 28, BODY[:2])
        top -= 100
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P", "/H2", "/P", "/H3", "/P", "/P", "/P"]


def test_a_level_never_jumps_by_two(tmp_path: Path) -> None:
    page = (
        put(72, 670, "Title", 20)
        + para(72, 640, BODY)
        + put(72, 560, "Smallest", 14)
        + para(72, 530, BODY)
        + put(72, 450, "Middle", 17)
        + para(72, 420, BODY)
    )
    _, out, _ = tagged(tmp_path, [page])
    levels = [int(t[2]) for t in tags(out) if t.startswith("/H")]
    assert levels[0] == 1
    assert all(b <= a + 1 for a, b in itertools.pairwise(levels))


def test_a_bulleted_list_with_wrapped_lines(tmp_path: Path) -> None:
    page = para(72, 670, BODY)
    top = 560.0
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
    assert render(out) == render(src)
    assert extract_text(str(out)) == extract_text(str(src))
    _, counts = inspect_pdf(out)
    assert (counts.orphans, counts.dangling) == (0, 0)


def test_items_in_one_block_are_cut_at_the_labels(tmp_path: Path) -> None:
    page = ""
    y = 640.0
    for text in ("one", "two", "three"):
        page += put(72, y, BULLET) + put(90, y, f"Item {text}")
        y -= 14
    src, out, _ = tagged(tmp_path, [page])
    got = outline(out)
    assert [t for t, _ in got] == ["/L"]
    assert len(got[0][1]) == 3
    assert render(out) == render(src)


def test_text_before_and_after_the_list_in_the_same_block(tmp_path: Path) -> None:
    page = put(72, 640, "Bring the following") + put(72, 626, "with you now")
    page += put(72, 612, BULLET) + put(90, 612, "A pen")
    page += put(72, 598, BULLET) + put(90, 598, "A ruler")
    page += put(72, 584, "Thank you")
    src, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/L", "/P"]
    assert render(out) == render(src)


def test_numbers_that_skip_are_not_a_list(tmp_path: Path) -> None:
    page = ""
    y = 640.0
    for n in (1, 2, 4):
        page += put(72, y, f"{n}.") + put(90, y, f"Item number {n}")
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    assert "/L" not in tags(out)


def test_numbered_list(tmp_path: Path) -> None:
    page = ""
    y = 640.0
    for n in (1, 2, 3):
        page += put(72, y, f"{n}.") + put(90, y, f"Item number {n}")
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/L"]


def test_a_single_item_is_not_a_list(tmp_path: Path) -> None:
    page = para(72, 670, BODY) + put(72, 500, BULLET) + put(90, 500, "Only one")
    _, out, _ = tagged(tmp_path, [page])
    assert "/L" not in tags(out)


def test_label_and_text_in_one_operator_leave_the_label_out(tmp_path: Path) -> None:
    page = ""
    y = 640.0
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
    y = 640.0
    for x, text in rows:
        page += put(x, y, BULLET) + put(x + 18, y, text)
        y -= 14
    _, out, _ = tagged(tmp_path, [page])
    got = outline(out)
    assert [t for t, _ in got] == ["/L"]
    assert len(got[0][1]) == 2


def test_a_heading_is_not_taken_from_a_list(tmp_path: Path) -> None:
    page = para(72, 670, BODY)
    y = 540.0
    for text in ("one", "two"):
        page += put(72, y, BULLET, 16) + put(100, y, f"Item {text}", 16)
        y -= 40
    _, out, _ = tagged(tmp_path, [page])
    assert not any(t.startswith("/H") for t in tags(out))


def test_parent_tree_points_at_the_innermost_element(tmp_path: Path) -> None:
    page = put(72, 670, "Annual report", 16) + para(72, 640, BODY)
    y = 540.0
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
        put(72, 670, "A long title that wraps onto", 16)
        + put(72, 642, "a second line", 16)
        + para(72, 600, BODY)
    )
    src, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P"]
    assert render(out) == render(src)


def test_two_headings_with_different_alignment_stay_apart(tmp_path: Path) -> None:
    page = (
        put(250, 670, "CENTRED TITLE", 16)
        + put(72, 642, "Left aligned heading", 16)
        + para(72, 600, BODY)
    )
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/H1", "/P"]


def mixed(x: float, y: float, regular: str, bold: str) -> str:
    return f"BT /F1 11 Tf {x} {y} Td ({esc(regular)}) Tj /F2 11 Tf ({esc(bold)}) Tj ET\n"


def test_a_bold_line_inside_a_paragraph_does_not_split_it(tmp_path: Path) -> None:
    page = put(72, 640, BODY[0]) + put(72, 626, BODY[1])
    page += put(72, 612, "A whole line in bold inside the paragraph", 11, "F2")
    page += put(72, 598, BODY[2]) + put(72, 584, BODY[0])
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P"]


def test_a_bold_line_with_space_above_starts_a_block(tmp_path: Path) -> None:
    page = put(72, 640, BODY[0]) + put(72, 626, BODY[1]) + put(72, 606.5, "Overview", 11, "F2")
    page += put(72, 592.5, BODY[2]) + put(72, 578.5, BODY[0]) + put(72, 564.5, BODY[1])
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P", "/H1", "/P"]


def test_partly_bold_text_stays_one_block(tmp_path: Path) -> None:
    page = mixed(72, 640, "Some text with a ", "bold ending")
    page += put(72, 626, BODY[0]) + put(72, 612, BODY[1]) + put(72, 598, BODY[2])
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/P"]


def test_a_bold_table_header_is_not_a_heading(tmp_path: Path) -> None:
    page = para(72, 670, BODY)
    page += put(72, 500, "Name", 11, "F2") + put(250, 500, "Amount", 11, "F2")
    page += put(72, 470, "Ada Lovelace") + put(250, 470, "One hundred")
    page += put(72, 440, "Grace Hopper") + put(250, 440, "Two hundred")
    _, out, _ = tagged(tmp_path, [page])
    assert not any(t.startswith("/H") for t in tags(out))


def test_a_heading_followed_by_footnote_size_text_is_a_paragraph(tmp_path: Path) -> None:
    page = para(72, 670, BODY) + put(72, 520, "Notes", 16) + para(72, 495, BODY, 8, lead=10)
    _, out, _ = tagged(tmp_path, [page])
    assert not any(t.startswith("/H") for t in tags(out))


def test_a_large_title_in_the_top_band_can_be_a_heading(tmp_path: Path) -> None:
    page = put(72, 750, "Report", 16) + para(72, 640, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/P"]


def test_a_centred_bold_title_in_the_top_band_is_a_heading(tmp_path: Path) -> None:
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LTTextContainer

    body = para(72, 640, BODY)
    probe = build(tmp_path, [body])
    boxes = [e for pg in extract_pages(str(probe)) for e in pg if isinstance(e, LTTextContainer)]
    left, right = min(e.x0 for e in boxes), max(e.x1 for e in boxes)
    title_width = 41.6  # "Centred" in 11 pt Helvetica-Bold
    title = put((left + right) / 2 - title_width / 2, 750, "Centred", 11, "F2")
    (tmp_path / "t").mkdir()
    _, out, _ = tagged(tmp_path / "t", [title + body])
    assert tags(out) == ["/H1", "/P"]


def test_a_body_size_bold_line_in_a_band_is_not_a_heading(tmp_path: Path) -> None:
    page = put(72, 750, "Report", 11, "F2") + para(72, 640, BODY)
    page += put(72, 60, "Appendix", 11, "F2")
    _, out, _ = tagged(tmp_path, [page])
    assert not any(t.startswith("/H") for t in tags(out))


def test_three_heading_lines_join_at_most_two(tmp_path: Path) -> None:
    page = put(72, 670, "First line of the title", 16) + put(72, 642, "Second line", 16)
    page += put(72, 614, "Third line", 16) + para(72, 570, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/H1", "/P"]


def test_headings_that_would_be_too_long_together_stay_apart(tmp_path: Path) -> None:
    one = "Alpha " * 10 + "beta"
    page = put(72, 670, one, 16) + put(72, 642, one, 16) + para(72, 600, BODY)
    _, out, _ = tagged(tmp_path, [page])
    assert tags(out) == ["/H1", "/H1", "/P"]


def test_a_page_that_fails_with_structure_is_retried_with_paragraphs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.fixes import _tagwrite as tw
    from pdfremedy.fixes import tag_basic

    real = tw.sequences

    def refuse_structure(plan: Any, instructions: Any) -> Any:
        if plan.lists or any(b.role != "P" or b.absorbed for b in plan.blocks):
            return "forced"
        return real(plan, instructions)

    monkeypatch.setattr(tag_basic.tw, "sequences", refuse_structure)
    page = put(72, 670, "Annual report", 16) + para(72, 640, BODY)
    for n, y in enumerate((540, 526)):
        page += put(72, y, BULLET) + put(90, y, f"Item {n}")
    src, out, _ = tagged(tmp_path, [page])
    assert set(tags(out)) == {"/P"}
    assert render(out) == render(src)


def test_an_element_with_no_content_is_left_out() -> None:
    from pdfremedy.fixes import _tagwrite as tw
    from pdfremedy.fixes.tag_basic import _node  # pyright: ignore[reportPrivateUsage]

    pdf = pikepdf.new()
    pdf.add_blank_page()
    seen: dict[int, Any] = {}
    assert _node(pdf, tw.Element("P"), None, pdf.pages[0], seen) is None
    outer = tw.Element("L", kids=[tw.Element("LI", kids=[tw.Element("LBody")])])
    node = _node(pdf, outer, None, pdf.pages[0], seen)
    assert node is not None and len(node.K[0].K) == 0
    assert seen == {}


def dashes(count: int, y: float) -> str:
    out = ""
    for n in range(count):
        out += put(72, y, "-") + put(90, y, f"Item {n}")
        y -= 14
    return out


def test_dash_lists_need_three_items(tmp_path: Path) -> None:
    _, out, _ = tagged(tmp_path, [dashes(2, 640)])
    assert "/L" not in tags(out)
    (tmp_path / "again").mkdir()
    _, out, _ = tagged(tmp_path / "again", [dashes(3, 640)])
    assert tags(out) == ["/L"]


def test_dash_lists_never_sit_in_the_bottom_band(tmp_path: Path) -> None:
    _, out, _ = tagged(tmp_path, [para(72, 670, BODY) + dashes(3, 80)])
    assert "/L" not in tags(out)

"""The read-only plan for tagging untagged documents."""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pytest
from builders import add_page, esc, new_pdf, save, tagged_pdf, text_at
from pikepdf import Dictionary, Name

from pdfremedy.core.model import Context
from pdfremedy.fixes import _tagplan, _tagplan_paths
from pdfremedy.fixes._tagplan import DocumentPlan, plan_document
from pdfremedy.fixes._tagplan_read import PageRead

LINE = "The committee reviews the annual report on public transport and housing"


def para(x: float, top: float, lines: int = 3, size: float = 10, lead: float = 12) -> str:
    """A paragraph of ``lines`` lines about 170 pt wide, its first baseline at ``top``."""
    out = [f"BT /F1 {size} Tf {lead} TL {x} {top} Td"]
    out += [f"({esc(LINE[:34])}) Tj T*" for _ in range(lines)]
    out.append("ET\n")
    return "\n".join(out)


def plan_pages(tmp_path: Path, pages: list[str], name: str = "doc.pdf") -> DocumentPlan:
    pdf = new_pdf()
    for content in pages:
        add_page(pdf, content)
    return plan_saved(tmp_path, pdf, name)


def plan_saved(tmp_path: Path, pdf: pikepdf.Pdf, name: str = "doc.pdf") -> DocumentPlan:
    path = save(pdf, tmp_path / name)
    with pikepdf.open(path) as reopened:
        return plan_document(reopened, Context(source=path))


def test_one_column_in_order_is_accepted(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [para(72, 700) + para(72, 640) + para(72, 580, 2)])
    assert doc.accepted
    page = doc.pages[0]
    assert [b.order for b in page.blocks] == [0, 1, 2]
    assert [b.lines for b in page.blocks] == [3, 3, 2]
    tops = [b.bbox[3] for b in page.blocks]
    assert tops == sorted(tops, reverse=True)
    assert all(b.ops for b in page.blocks)


def test_text_written_bottom_up_is_refused(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [para(72, 200) + para(72, 640)])
    assert not doc.accepted
    assert doc.pages[0].refused == "jumps back up the page at block 1"
    assert doc.reason == "page 1: jumps back up the page at block 1"


def test_two_clean_columns_are_accepted(tmp_path: Path) -> None:
    content = para(40, 700) + para(40, 640) + para(330, 700) + para(330, 640)
    doc = plan_pages(tmp_path, [content])
    assert doc.accepted
    assert doc.pages[0].columns == 2
    assert len(doc.pages[0].blocks) == 4


def test_interleaved_columns_are_refused(tmp_path: Path) -> None:
    content = para(40, 700) + para(330, 700) + para(40, 640) + para(330, 640)
    doc = plan_pages(tmp_path, [content])
    assert doc.pages[0].refused == "interleaved columns"


def test_columns_of_very_different_width_are_refused(tmp_path: Path) -> None:
    narrow = "BT /F1 10 Tf 12 TL 330 500 Td (Short) Tj T* (Short) Tj T* (Short) Tj ET\n"
    doc = plan_pages(tmp_path, [para(40, 500) + narrow])
    assert doc.pages[0].refused == "columns of different width"


def test_label_and_value_on_one_row_are_accepted(tmp_path: Path) -> None:
    content = text_at(72, 700, "Name:") + text_at(200, 700, "Ada Lovelace")
    content += text_at(72, 660, "Date:") + text_at(200, 660, "2026-01-02")
    doc = plan_pages(tmp_path, [content])
    assert doc.accepted
    assert [b.text for b in doc.pages[0].blocks] == ["Name:", "Ada Lovelace", "Date:", "2026-01-02"]


def test_one_operator_over_two_blocks_merges_them(tmp_path: Path) -> None:
    content = "BT /F1 10 Tf 72 700 Td [(Hello) -30000 (World)] TJ ET"
    doc = plan_pages(tmp_path, [content])
    page = doc.pages[0]
    assert page.merges == 1
    assert len(page.blocks) == 1
    assert page.blocks[0].text == "Hello World"
    assert page.blocks[0].ops == (3,)


def add_form(pdf: pikepdf.Pdf, page: pikepdf.Page, name: str, content: str) -> pikepdf.Object:
    form = pdf.make_stream(content.encode("latin-1"))
    form.Type = Name.XObject
    form.Subtype = Name.Form
    form.BBox = [0, 0, 612, 792]
    form.Resources = Dictionary(Font=Dictionary(F1=page.Resources.Font.F1))
    if "/XObject" not in page.Resources:
        page.Resources.XObject = Dictionary()
    page.Resources.XObject[f"/{name}"] = form
    return form


def test_text_in_a_form_is_one_block_for_the_whole_do(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, para(72, 700) + "/Fm1 Do")
    add_form(pdf, page, "Fm1", "BT /F1 12 Tf 72 600 Td (Inside a form) Tj ET")
    doc = plan_saved(tmp_path, pdf)
    assert doc.accepted
    blocks = doc.pages[0].blocks
    assert [b.text for b in blocks][-1] == "Inside a form"
    assert blocks[-1].forms == blocks[-1].ops
    assert len(doc.pages[0].form_objs) == 1
    assert doc.pages[0].figures == []


def test_a_form_with_two_separate_paragraphs_is_refused(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, "/Fm1 Do")
    add_form(
        pdf,
        page,
        "Fm1",
        "BT /F1 12 Tf 72 700 Td (First) Tj ET BT /F1 12 Tf 72 400 Td (Second) Tj ET",
    )
    doc = plan_saved(tmp_path, pdf)
    assert doc.pages[0].refused == _tagplan.FORM_SPLIT


def test_a_form_that_draws_more_than_text_is_refused(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, "/Fm1 Do")
    add_form(pdf, page, "Fm1", "0 0 50 50 re f BT /F1 12 Tf 72 700 Td (Label) Tj ET")
    doc = plan_saved(tmp_path, pdf)
    assert doc.pages[0].refused == _tagplan.FORM_MORE


def test_a_form_footer_that_repeats_is_an_artifact(tmp_path: Path) -> None:
    pdf = new_pdf()
    for _ in range(3):
        page = add_page(pdf, para(72, 700) + "/Fm1 Do")
        add_form(pdf, page, "Fm1", "BT /F1 8 Tf 72 30 Td (Annual Report) Tj ET")
    doc = plan_saved(tmp_path, pdf)
    assert doc.accepted
    for p in doc.pages:
        assert [b.artifact for b in p.blocks] == [False, True]


def test_the_same_form_as_artifact_and_as_content_refuses_its_pages(tmp_path: Path) -> None:
    pdf = new_pdf()
    shared = None
    for n in range(4):
        page = add_page(pdf, para(72, 700) + "/Fm1 Do")
        if shared is None:
            shared = add_form(pdf, page, "Fm1", "BT /F1 8 Tf 72 30 Td (Annual Report) Tj ET")
        else:
            page.Resources.XObject = Dictionary(Fm1=shared)
        if n == 3:  # on the last page the form sits in the middle of the page
            page.Contents = pdf.make_stream(
                (para(72, 700) + "1 0 0 1 0 -300 cm /Fm1 Do").encode("latin-1")
            )
    doc = plan_saved(tmp_path, pdf)
    assert [p.refused for p in doc.pages] == [_tagplan.FORM_ROLE] * 4


def test_invisible_text_is_refused(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, ["BT /F1 10 Tf 3 Tr 72 700 Td (Hidden words) Tj ET"])
    assert doc.pages[0].refused == "invisible text"


def test_rotated_text_is_refused(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, ["BT /F1 10 Tf 0 1 -1 0 300 300 Tm (Sideways) Tj ET"])
    assert doc.pages[0].refused == "rotated text"


def test_an_already_tagged_document_is_not_planned(tmp_path: Path) -> None:
    pdf = tagged_pdf([para(72, 700)])
    doc = plan_saved(tmp_path, pdf)
    assert doc.already_tagged
    assert doc.reason == "already tagged"
    assert doc.pages == []


def test_a_document_without_text_needs_ocr(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, ["0 0 100 100 re f"])
    assert doc.reason == "no text, needs OCR"


def test_operators_that_do_not_match_refuse_the_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = _tagplan.read_pages

    def lying(path: Path, wanted: dict[int, int]):  # type: ignore[no-untyped-def]
        for index, got in real(path, wanted):
            if isinstance(got, PageRead):
                got.ops = [*got.ops, "Q"]
            yield index, got

    monkeypatch.setattr(_tagplan, "read_pages", lying)
    doc = plan_pages(tmp_path, [para(72, 700)])
    assert doc.pages[0].refused == "operators do not match"


def test_an_image_is_a_figure_candidate(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, para(72, 700) + "q 100 0 0 80 50 400 cm /Im1 Do Q")
    image = pdf.make_stream(b"\x80")
    image.Type = Name.XObject
    image.Subtype = Name.Image
    image.Width = 1
    image.Height = 1
    image.ColorSpace = Name.DeviceGray
    image.BitsPerComponent = 8
    page.Resources.XObject = Dictionary(Im1=image)
    doc = plan_saved(tmp_path, pdf)
    assert doc.accepted
    figures = doc.pages[0].figures
    assert [f.kind for f in figures] == ["image"]
    assert figures[0].bbox == (50, 400, 150, 480)


def test_a_rule_is_decorative_and_a_drawing_is_a_figure(tmp_path: Path) -> None:
    rule = "0.5 w 72 600 m 300 600 l S\n"
    chart = "10 w 100 300 m 200 300 l S 100 300 m 150 350 150 250 200 300 c S\n"
    doc = plan_pages(tmp_path, [para(72, 700) + rule + chart])
    page = doc.pages[0]
    assert len(page.decorative) == 1
    assert page.decorative[0].bbox[1] == pytest.approx(600, abs=1)
    assert page.decorative[0].spans == ((12, 14),)
    assert [f.kind for f in page.figures] == ["drawing"]


def test_a_running_footer_and_page_numbers_are_artifacts(tmp_path: Path) -> None:
    pages = [
        para(72, 700) + text_at(72, 30, "Annual Report 2024") + text_at(300, 16, str(n + 1))
        for n in range(4)
    ]
    doc = plan_pages(tmp_path, pages)
    assert doc.accepted
    assert doc.running == 8
    for page in doc.pages:
        assert [b.artifact for b in page.blocks] == [False, True, True]


def test_a_page_number_drawn_first_on_a_short_document_is_an_artifact(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [text_at(300, 36, "1") + para(72, 700)])
    assert doc.accepted
    assert [b.artifact for b in doc.pages[0].blocks] == [True, False]


def test_a_one_line_footer_drawn_first_is_placed_by_position(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [text_at(72, 30, "Contact: office@example.org") + para(72, 700)])
    page = doc.pages[0]
    assert doc.accepted
    assert page.placed == 1
    assert [b.placed for b in page.blocks] == [True, False]


def test_a_two_line_footer_drawn_first_is_still_refused(tmp_path: Path) -> None:
    footer = "BT /F1 10 Tf 12 TL 72 40 Td (Contact the office) Tj T* (office@example.org) Tj ET\n"
    doc = plan_pages(tmp_path, [footer + para(72, 700)])
    assert doc.pages[0].refused == _tagplan.MARGIN_ORDER


def test_body_text_is_never_placed_by_position(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [para(72, 300) + para(72, 640)])
    assert doc.pages[0].refused == "jumps back up the page at block 1"
    assert doc.pages[0].placed == 0


GRID = (
    "0.5 w 72 500 m 300 500 l S 72 460 m 300 460 l S 72 420 m 300 420 l S "
    "72 500 m 72 420 l S 186 500 m 186 420 l S 300 500 m 300 420 l S\n"
)
CELLS = text_at(80, 480, "Name") + text_at(194, 480, "Ada") + text_at(80, 440, "Date")


def test_the_borders_of_a_table_are_artifacts_with_their_ranges(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [CELLS + GRID])
    page = doc.pages[0]
    assert doc.accepted
    assert page.figures == []
    assert sum(len(m.spans) for m in page.decorative) == 6


def test_a_frame_around_text_is_an_artifact_and_an_empty_frame_a_figure(tmp_path: Path) -> None:
    text = text_at(90, 480, "Notice") + "70 450 200 50 re S\n"
    doc = plan_pages(tmp_path, [text + "350 450 100 50 re S\n"])
    page = doc.pages[0]
    assert [len(m.spans) for m in page.decorative] == [1]
    assert [f.kind for f in page.figures] == ["drawing"]
    assert page.figures[0].bbox == (350, 450, 450, 500)


def test_a_chart_with_labels_stays_a_figure(tmp_path: Path) -> None:
    bars = "0 g 100 300 20 60 re f 130 300 20 90 re f 160 300 20 40 re f\n"
    axes = "0.5 w 90 300 m 200 300 l S\n"
    labels = text_at(100, 285, "A") + text_at(130, 285, "B") + text_at(150, 340, "90")
    doc = plan_pages(tmp_path, [labels + bars + axes])
    page = doc.pages[0]
    assert [f.kind for f in page.figures] == ["drawing"]
    assert len(page.figures[0].spans) >= 3
    assert page.decorative == []


def test_images_and_figures_record_instruction_indexes(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, para(72, 700) + "q 100 0 0 80 50 400 cm /Im1 Do Q")
    image = pdf.make_stream(b"\x80")
    image.Type = Name.XObject
    image.Subtype = Name.Image
    image.Width = 1
    image.Height = 1
    image.ColorSpace = Name.DeviceGray
    image.BitsPerComponent = 8
    page.Resources.XObject = Dictionary(Im1=image)
    doc = plan_saved(tmp_path, pdf)
    assert doc.pages[0].figures[0].spans == ((13, 13),)


def test_text_on_top_of_text_is_refused(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [para(72, 700) + text_at(100, 688, "Written over the paragraph")])
    assert doc.pages[0].refused == "text overlaps other text"


def test_one_refused_page_refuses_the_document(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [para(72, 700), para(72, 200) + para(72, 640)])
    assert [p.refused is None for p in doc.pages] == [True, False]
    assert doc.reason == "page 2: jumps back up the page at block 1"
    assert [p.index for p in doc.refused_pages] == [1]


def test_lang_is_recorded(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, para(72, 700))
    pdf.Root.Lang = pikepdf.String("en-US")
    assert plan_saved(tmp_path, pdf).has_lang
    other = new_pdf()
    add_page(other, para(72, 700))
    assert not plan_saved(tmp_path, other, "other.pdf").has_lang


def test_the_plan_is_deterministic(tmp_path: Path) -> None:
    content = para(40, 700) + para(330, 700) + text_at(72, 30, "Footer") + "72 600 m 300 600 l S\n"
    pdf = new_pdf()
    for _ in range(3):
        add_page(pdf, content)
    path = save(pdf, tmp_path / "doc.pdf")
    runs: list[DocumentPlan] = []
    for _ in range(2):
        with pikepdf.open(path) as reopened:
            runs.append(plan_document(reopened, Context(source=path)))
    assert runs[0] == runs[1]


def test_a_rectangle_with_text_inside_is_an_artifact(tmp_path: Path) -> None:
    band = "0.3 0.5 0.7 rg 72 600 300 20 re f\n"
    doc = plan_pages(tmp_path, [band + text_at(80, 606, "FALL QUARTER") + para(72, 500)])
    page = doc.pages[0]
    assert [len(m.spans) for m in page.decorative] == [1]
    assert page.figures == []


def test_filled_strips_that_enclose_text_are_a_border(tmp_path: Path) -> None:
    border = "0 g 50 400 3 300 re f 400 400 3 300 re f 50 700 353 3 re f 50 400 353 3 re f\n"
    doc = plan_pages(tmp_path, [text_at(100, 500, "Inside the border") + border])
    page = doc.pages[0]
    assert page.figures == []
    assert sum(len(m.spans) for m in page.decorative) == 4


def test_filled_strips_around_nothing_stay_a_figure(tmp_path: Path) -> None:
    border = "0 g 50 400 3 300 re f 400 400 3 300 re f 50 700 353 3 re f 50 400 353 3 re f\n"
    doc = plan_pages(tmp_path, [para(72, 200) + border])
    page = doc.pages[0]
    assert page.decorative == []
    assert [f.kind for f in page.figures] == ["drawing"]


def test_a_thick_filled_bar_is_never_a_strip(tmp_path: Path) -> None:
    bars = "0 g 100 300 200 20 re f 100 330 120 20 re f\n"
    doc = plan_pages(tmp_path, [text_at(100, 360, "Label") + bars])
    assert doc.pages[0].decorative == []
    assert len(doc.pages[0].figures) >= 1


def test_a_rule_that_encloses_nothing_is_an_artifact(tmp_path: Path) -> None:
    doc = plan_pages(tmp_path, [para(72, 700) + "0.5 w 72 300 m 400 300 l S\n"])
    page = doc.pages[0]
    assert len(page.decorative) == 1
    assert page.figures == []


def test_an_axis_beside_three_figures_stays_a_figure(tmp_path: Path) -> None:
    curves = "".join(
        f"{x} 310 m {x + 10} 340 {x + 20} 340 {x + 30} 310 c S\n" for x in (100, 135, 170)
    )
    axis = "0.5 w 90 309 m 220 309 l S\n"
    doc = plan_pages(tmp_path, [para(72, 700) + curves + axis])
    page = doc.pages[0]
    assert page.decorative == []
    assert [f.kind for f in page.figures] == ["drawing"]


def test_form_pieces_on_one_row_are_one_block(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, para(72, 700) + "/Fm1 Do")
    add_form(
        pdf,
        page,
        "Fm1",
        "BT /F1 8 Tf 72 40 Td (Left side) Tj ET BT /F1 8 Tf 400 40 Td (Right side) Tj ET",
    )
    doc = plan_saved(tmp_path, pdf)
    assert doc.pages[0].refused is None
    assert doc.pages[0].blocks[-1].text == "Left side Right side"


def test_short_pieces_on_the_line_of_a_border_join_it(tmp_path: Path) -> None:
    # a border in two parts with a 0.5 pt gap, and a 2.6 pt piece that continues it
    border = "0 g 50 400 3 300 re f 400 400 3 300 re f 50 700 353 3 re f 50 400 353 3 re f\n"
    piece = "0 g 49.5 703.5 0.5 2.6 re f\n"
    far = "0 g 200 750 0.5 2.6 re f\n"
    doc = plan_pages(tmp_path, [text_at(100, 500, "Inside") + border + piece])
    assert doc.accepted
    assert sum(len(m.spans) for m in doc.pages[0].decorative) == 5
    assert doc.pages[0].figures == []
    # a piece that does not touch the border is too small to tell apart from one: refused
    doc = plan_pages(tmp_path, [text_at(100, 500, "Inside") + border + far], "far.pdf")
    assert doc.pages[0].refused == _tagplan.TINY_DRAWING


def test_a_code_next_to_a_border_does_not_join_it(tmp_path: Path) -> None:
    border = "0 g 50 400 3 300 re f 400 400 3 300 re f 50 700 353 3 re f 50 400 353 3 re f\n"
    cells = "".join(
        f"{x} {y} 1.5 1.5 re f\n"
        for x in range(403, 427, 3)
        for y in range(600, 624, 3)
        if (x + y) % 2
    )
    doc = plan_pages(tmp_path, [text_at(100, 500, "Inside") + border + cells])
    page = doc.pages[0]
    # the squares are not taken as a border; each is too small to tag, so the page is refused
    assert page.refused == _tagplan.TINY_DRAWING
    # nothing of the code is an artifact
    assert all(
        not (m.bbox[0] >= 403 and m.bbox[2] <= 430 and m.bbox[1] >= 600) for m in page.decorative
    )


def test_a_list_label_drawn_after_its_text_is_attached_before_the_line(tmp_path: Path) -> None:
    content = para(72, 700) + text_at(58, 700, "a.") + para(72, 640)
    doc = plan_pages(tmp_path, [content])
    page = doc.pages[0]
    assert doc.accepted
    assert page.fragments == 1
    label = next(b for b in page.blocks if b.text == "a.")
    assert label.attached_to == 0
    units = page.blocks[0].units
    assert [u.fragment for u in units] == [True, False]
    assert units[0].first > units[1].last  # drawn after the text, read before it


def test_a_closing_mark_drawn_late_goes_after_the_line(tmp_path: Path) -> None:
    content = para(72, 700, 1) + para(72, 640) + text_at(245, 700, ")")
    doc = plan_pages(tmp_path, [content])
    assert doc.accepted
    assert [u.fragment for u in doc.pages[0].blocks[0].units] == [False, True]


def test_a_fragment_on_other_glyphs_is_not_attached(tmp_path: Path) -> None:
    content = para(72, 700) + text_at(100, 700, "xx")
    doc = plan_pages(tmp_path, [content])
    assert doc.pages[0].refused == "text overlaps other text"
    assert doc.pages[0].fragments == 0


def test_a_fragment_inside_one_operator_refuses_the_page(tmp_path: Path) -> None:
    line = "BT /F1 10 Tf 72 700 Td [(Hello) -6000 (World)] TJ ET\n"
    doc = plan_pages(tmp_path, [line + text_at(110, 700, "x")])
    assert doc.pages[0].refused == "a text operator would have to be split between units"


def test_a_far_fragment_stays_a_block(tmp_path: Path) -> None:
    content = para(72, 700, 1) + text_at(400, 700, "Yes")
    doc = plan_pages(tmp_path, [content])
    page = doc.pages[0]
    assert page.fragments == 0
    assert [b.text for b in page.blocks][-1] == "Yes"


def test_units_never_cross_a_text_object(tmp_path: Path) -> None:
    content = (
        "BT /F1 10 Tf 72 700 Td (First line of the block) Tj ET\n"
        "BT /F1 10 Tf 72 688 Td (Second line of the block) Tj ET\n"
    )
    doc = plan_pages(tmp_path, [content])
    block = doc.pages[0].blocks[0]
    assert len(doc.pages[0].blocks) == 1
    assert len(block.units) == 2


def test_a_rotated_line_in_the_side_margin_is_placed_at_the_end(tmp_path: Path) -> None:
    side = "BT /F1 9 Tf 0 1 -1 0 30 300 Tm (Received 12 May) Tj ET\n"
    doc = plan_pages(tmp_path, [side + para(72, 700)])
    page = doc.pages[0]
    assert doc.accepted
    assert page.rotated_lines == 1
    assert page.blocks[-1].rotated and page.blocks[-1].placed
    assert page.blocks[-1].order == len(page.blocks) - 1


def test_rotated_text_inside_the_body_still_refuses_the_page(tmp_path: Path) -> None:
    middle = "BT /F1 9 Tf 0 1 -1 0 150 300 Tm (Sideways) Tj ET\n"
    doc = plan_pages(tmp_path, [para(72, 700) + middle + para(72, 200)])
    assert doc.pages[0].refused == "rotated text"


def test_two_rotated_lines_refuse_the_page(tmp_path: Path) -> None:
    side = (
        "BT /F1 9 Tf 0 1 -1 0 30 300 Tm (First) Tj ET\n"
        "BT /F1 9 Tf 0 1 -1 0 60 300 Tm (Second) Tj ET\n"
    )
    doc = plan_pages(tmp_path, [side + para(72, 700)])
    assert doc.pages[0].refused == "rotated text"


def test_a_footer_that_mirrors_on_odd_and_even_pages_is_an_artifact(tmp_path: Path) -> None:
    pages = []
    for n in range(1, 8):
        x = 60 if n % 2 else 400
        pages.append(
            para(72, 700, 2) + text_at(x, 40, "Annual report" if n % 2 else "report Annual")
        )
    doc = plan_pages(tmp_path, pages)
    assert doc.accepted
    for page in doc.pages:
        assert [b.artifact for b in page.blocks] == [False, True]


def test_a_tiny_isolated_path_refuses_the_page(tmp_path: Path) -> None:
    content = para(72, 700) + "0 g 300 400 0.5 2.6 re f\n"
    doc = plan_pages(tmp_path, [content])
    assert doc.pages[0].refused == _tagplan.TINY_DRAWING


def test_a_small_curve_figure_stays_a_figure(tmp_path: Path) -> None:
    curve = "0 0 1 rg 300 400 m 300 420 320 420 320 400 c f\n"
    doc = plan_pages(tmp_path, [para(72, 700) + curve])
    assert doc.accepted
    assert [f.kind for f in doc.pages[0].figures] == ["drawing"]


def _footers(tmp_path: Path, notes: list[str], pages: int = 3) -> list[bool]:
    docs = [para(72, 700) + text_at(72, 30, notes[i]) for i in range(pages)]
    doc = plan_pages(tmp_path, docs)
    assert doc.accepted
    return [doc.pages[i].blocks[-1].artifact for i in range(pages)]


def test_in_a_short_document_changing_digits_are_not_furniture(tmp_path: Path) -> None:
    assert _footers(tmp_path, ["Total: 120", "Total: 340", "Total: 560"]) == [False] * 3
    assert _footers(tmp_path, ["Fecha 12/03", "Fecha 13/03", "Fecha 14/03"]) == [False] * 3
    assert _footers(tmp_path, ["Annual Report", "Annual Report", "Annual Report"]) == [True] * 3


def test_a_number_on_a_line_with_other_text_is_not_a_page_number(tmp_path: Path) -> None:
    pages = [
        para(72, 700) + text_at(72, 30, "Section") + text_at(400, 30, str(n + 1)) for n in range(3)
    ]
    doc = plan_pages(tmp_path, pages)
    assert doc.pages[0].blocks[-1].text == "1"
    assert not doc.pages[0].blocks[-1].artifact


def test_too_many_figures_refuse_the_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_tagplan, "MAX_FIGURES_PER_PAGE", 2)
    curves = "".join(
        f"0 0 1 rg {x} 400 m {x} 420 {x + 20} 420 {x + 20} 400 c f\n" for x in (100, 200, 300)
    )
    doc = plan_pages(tmp_path, [para(72, 700) + curves])
    assert doc.pages[0].refused == _tagplan.TOO_MANY_FIGURES


def _line_block(order: int, bbox: tuple[float, float, float, float], text: str, op: int):  # type: ignore[no-untyped-def]
    from pdfremedy.fixes._tagplan_blocks import Block, LineData, Piece

    return Block(order, bbox, text, 10, 1, (op,), line_data=(LineData(bbox, (Piece(op, bbox),)),))


def test_a_fragment_attaches_only_to_a_line_in_its_own_column() -> None:
    from pdfremedy.fixes._tagplan_units import attach_fragments

    left = _line_block(0, (40, 400, 280, 410), "left column line", 1)
    right = _line_block(1, (300, 500, 540, 510), "right column line", 2)
    frag = _line_block(2, (284, 500, 292, 510), "a.", 3)
    frag.candidate = True
    columns = [(40.0, 282.0), (300.0, 540.0)]
    assert attach_fragments([left, right, frag], columns) == {}
    assert frag.attached_to is None  # nearest column is the left one, the line is in the right
    assert attach_fragments([left, right, frag])  # one column: the old behaviour
    assert frag.attached_to == 1


def test_a_margin_line_is_not_placed_on_a_page_with_two_columns(tmp_path: Path) -> None:
    footer = text_at(40, 40, "Bottom left") + text_at(330, 40, "Bottom right")
    content = footer + para(40, 700) + para(40, 640) + para(330, 700) + para(330, 640)
    doc = plan_pages(tmp_path, [content])
    page = doc.pages[0]
    assert page.placed == 0
    assert page.refused is not None


# Splinters of table rules (ADR 0007, "False refusals")

# two cells of a column: the vertical rules of each row, with a 2.6 pt gap where rows meet
RULES = "0 g 50 603 0.5 40 re f 50 560 0.5 40.4 re f 50 643 300 0.5 re f 50 560 300 0.5 re f\n"


def test_a_splinter_where_table_rules_meet_is_an_artifact(tmp_path: Path) -> None:
    piece = "0 g 50 600.4 0.5 2.6 re f\n"
    doc = plan_pages(tmp_path, [text_at(100, 620, "Inside") + RULES + piece])
    assert doc.accepted
    assert doc.pages[0].figures == []
    assert sum(len(m.spans) for m in doc.pages[0].decorative) == 5


@pytest.mark.parametrize(
    "drawing",
    [
        # a QR code beside the table, one of its columns on the line of a rule
        "".join(f"{x} {y} 1 1 re f\n" for x in (50, 53, 56, 59) for y in range(645, 669, 3)),
        # points of a chart and of a map
        "300 700 1 1 re f 330 712 1 1 re f 360 705 1 1 re f 390 730 1 1 re f\n",
        "120 420 1 1 re f 240 451 1 1 re f 310 433 1 1 re f\n",
        # a drawn ellipsis, level with a rule but not touching it
        "354 643 0.5 0.5 re f 357 643 0.5 0.5 re f 360 643 0.5 0.5 re f\n",
        # a drawn full stop and an accent, near the table but off its rules
        "160 620 1 1 re f\n",
        "150 629 1 2.5 re f\n",
    ],
    ids=["qr", "chart", "map", "ellipsis", "full-stop", "accent"],
)
def test_small_marks_are_not_taken_for_splinters(tmp_path: Path, drawing: str) -> None:
    content = text_at(100, 620, "Inside") + RULES + "0 g " + drawing
    doc = plan_pages(tmp_path, [content])
    assert doc.pages[0].refused == _tagplan.TINY_DRAWING


# the end of the rule at x 50-50.5, y 603-643 is (50.25, 603); the rule at y 560 is 0.5 thick
@pytest.mark.parametrize(
    ("piece", "joins"),
    [
        ("50 600.4 0.5 2.6 re f", True),
        ("50.4 600.4 0.5 2.6 re f", True),
        ("50.6 600.4 0.5 2.6 re f", False),  # centre 0.6 pt off the rule
        ("350.9 643 0.5 0.5 re f", True),
        ("351.1 643 0.5 0.5 re f", False),  # 1.1 pt past the end
        ("350 643 3 0.5 re f", True),
        ("350 643 3.1 0.5 re f", False),  # too long
        ("350 642.7 1.1 1.1 re f", False),  # too wide
        ("350 642 0.5 2.6 re f", False),  # runs across the end of the rule
        ("200 642.75 1 1 re f", False),  # a point in the middle of the rule
        ("200 643.5 2 1 re f", False),  # a small bar on an axis
        ("2 w 1 J 350 643.25 m 350 643.25 l S", False),  # a round dot, wider than its box
        ("1 w 350 642.8 m 352.5 643.7 l S", False),  # a slanted stroke
    ],
)
def test_limits_of_the_splinter_rule(tmp_path: Path, piece: str, joins: bool) -> None:
    content = text_at(100, 620, "Inside") + RULES + f"0 g 0 G {piece}\n"
    page = plan_pages(tmp_path, [content]).pages[0]
    assert (page.refused is None and page.figures == []) == joins


@pytest.mark.parametrize(("thick", "joins"), [(6, True), (6.5, False)])
def test_a_splinter_joins_borders_up_to_six_points_thick(thick: float, joins: bool) -> None:
    border = (50.0, 100.0, 350.0, 100.0 + thick)
    middle = 100 + thick / 2
    assert _tagplan_paths._at_an_end((350, middle - 0.25, 351, middle + 0.25), border) == joins

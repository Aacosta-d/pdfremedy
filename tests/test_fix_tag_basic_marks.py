"""tag-basic on pages that already have marked content without MCIDs."""

from __future__ import annotations

from pathlib import Path

import pytest
from builders import EN, esc, operators, paragraph, render, text_at, text_ops
from test_fix_tag_basic import build, column, outline, tag, text_of

pytestmark = pytest.mark.needs_pdftoppm

LINES = paragraph(EN, 300)[:3]
ADDED = ("BDC", "BMC", "EMC")


def body(*parts: str) -> str:
    """One text object: each part is a line, or a raw operator string when it starts with '@'."""
    out = ["BT /F1 10 Tf 12 TL 72 700 Td"]
    for part in parts:
        out.append(part[1:] if part.startswith("@") else f"({esc(part)}) Tj T*")
    out.append("ET")
    return "\n".join(out) + "\n"


def only_marks_added(src: Path, out: Path) -> None:
    """Every instruction of the source is in the output, in order, and what else the output
    has is marked-content operators."""
    old = operators(src)
    i = 0
    extra: list[str] = []
    for n, a in operators(out):
        if i < len(old) and (n, a) == old[i]:
            i += 1
        else:
            extra.append(n)
    assert i == len(old)
    assert extra and set(extra) <= set(ADDED)


def tag_ok(tmp_path: Path, page: str) -> tuple[Path, Path]:
    src = build(tmp_path, [page])
    out = tmp_path / "out.pdf"
    res = tag(src, out)
    assert res.changed, [n.message for n in res.results["tag-basic"].pending]
    # taking out what was added gives back the instructions, operand by operand, and the
    # marked content that was there is still there, in order
    only_marks_added(src, out)
    return src, out


def refused_for(tmp_path: Path, page: str) -> str:
    src = build(tmp_path, [page])
    out = tmp_path / "out.pdf"
    res = tag(src, out)
    assert not res.changed
    assert out.read_bytes() == src.read_bytes()
    return " | ".join(n.message for n in res.results["tag-basic"].pending)


def test_span_with_actualtext_inside_a_block_stays_inside_the_paragraph(tmp_path: Path) -> None:
    page = body(
        LINES[0],
        "@/Span <</ActualText (Hello)>> BDC",
        LINES[1],
        "@EMC",
        LINES[2],
    )
    src, out = tag_ok(tmp_path, page)
    assert [t for t, _ in outline(out)] == ["/P"]
    names = [(n, a) for n, a in operators(out) if n in ADDED]
    assert [n for n, _ in names] == ["BDC", "BDC", "EMC", "EMC"]
    assert names[0][1][0] == "/P" and names[1][1][0] == "/Span"
    assert "ActualText" in names[1][1][1]
    assert render(out) == render(src)
    assert text_of(out) == text_of(src)


def test_span_around_one_operator_is_taken_whole_into_the_paragraph(tmp_path: Path) -> None:
    page = (
        "BT /F1 10 Tf 72 700 Td /Span <</ActualText (Hi)>> BDC /F1 10 Tf (Hello there) Tj EMC ET\n"
    )
    src, out = tag_ok(tmp_path, page)
    names = [(n, a[0] if a else "") for n, a in operators(out) if n in ADDED]
    assert names == [("BDC", "/P"), ("BDC", "/Span"), ("EMC", ""), ("EMC", "")]
    assert render(out) == render(src)


def test_span_over_two_blocks_refuses_the_page(tmp_path: Path) -> None:
    page = body(
        LINES[0],
        "@/Span <</ActualText (x)>> BDC",
        LINES[1],
        "@0 -60 Td",
        LINES[2],
        "@EMC",
    )
    assert "more than one unit" in refused_for(tmp_path, page)


def test_span_over_a_heading_and_text_refuses_the_page(tmp_path: Path) -> None:
    page = (
        "BT /F1 10 Tf 72 700 Td /Span <</ActualText (x)>> BDC\n"
        "/F1 18 Tf (A big title) Tj 0 -60 Td /F1 10 Tf (Plain text under it) Tj EMC ET\n"
    )
    assert "more than one unit" in refused_for(tmp_path, page)


@pytest.mark.parametrize("mark", ["", "/P BMC\n", "/Span <</Lang (en)>> BDC\n"])
def test_a_mark_around_the_page_does_not_hide_a_wrong_reading_order(
    tmp_path: Path, mark: str
) -> None:
    # the lower text is drawn first
    page = mark + column(400) + column(700) + ("EMC\n" if mark else "")
    assert "jumps back" in refused_for(tmp_path, page)


def test_body_text_inside_an_artifact_refuses_the_page(tmp_path: Path) -> None:
    page = column(700) + "/Artifact BMC\n" + column(500) + "EMC\n"
    assert "outside the top and bottom margins" in refused_for(tmp_path, page)


@pytest.mark.parametrize("mark", ["/Capa#E9 BMC", "/Span /M#E9 BDC"])
def test_a_name_that_is_not_utf8_is_refused_cleanly(tmp_path: Path, mark: str) -> None:
    page = f"{mark}\n" + column(700) + "EMC\n"
    assert "cannot be read" in refused_for(tmp_path, page)


@pytest.mark.parametrize("mark", ["/OC BMC", "/OC /MC0 BDC"])
def test_optional_content_is_refused(tmp_path: Path, mark: str) -> None:
    assert "optional content" in refused_for(tmp_path, f"{mark}\n" + column(700) + "EMC\n")


@pytest.mark.parametrize("tag_name", ["Ruby", "Warichu", "BibEntry", "Annot"])
def test_every_structure_type_is_strict(tmp_path: Path, tag_name: str) -> None:
    page = f"/{tag_name} BMC\n" + column(700) + column(500) + "EMC\n"
    assert "more than one unit" in refused_for(tmp_path, page)


def test_artifact_with_text_in_the_footer_is_kept_and_not_tagged(tmp_path: Path) -> None:
    footer = (
        "/Artifact <</Type /Pagination /Subtype /Footer>> BDC\n"
        + text_at(300, 40, "Page 3")
        + "EMC\n"
    )
    src, out = tag_ok(tmp_path, column(700, 3) + footer)
    assert [t for t, _ in outline(out)] == ["/P"]
    ops = operators(out)
    names = [n for n, _ in ops]
    i = next(k for k, o in enumerate(ops) if o[0] == "Tj" and o[1] == ("Page 3",))
    # the footer is still inside its own, untouched artifact and in no marked unit of ours
    assert ops[i - 4][0] == "BDC" and ops[i - 4][1][0] == "/Artifact"
    assert names[i + 2] == "EMC"
    assert sum(1 for n in names if n == "BDC") == 2  # the new P and the old artifact
    assert render(out) == render(src)
    assert "Page 3" in text_of(out)


def test_artifact_with_a_drawing_and_text_in_the_page_is_kept(tmp_path: Path) -> None:
    rule = "/Artifact <</Type /Pagination>> BDC\n0 g 40 60 500 1 re f\nEMC\n"
    src, out = tag_ok(tmp_path, column(700, 3) + rule)
    assert [t for t, _ in outline(out)] == ["/P"]
    assert render(out) == render(src)


def test_an_artifact_inside_what_would_be_one_unit_refuses_the_page(tmp_path: Path) -> None:
    page = body(
        LINES[0],
        "@/Artifact BMC 1 0 0 1 300 40 Tm (Stray page number) Tj EMC",
        "@1 0 0 1 72 688 Tm",
        LINES[1],
    )
    assert "existing artifact" in refused_for(tmp_path, page)


def test_a_layer_around_all_the_content_holds_the_new_sequences(tmp_path: Path) -> None:
    page = "/Layer BMC\n" + column(700) + column(500) + "EMC\n"
    src, out = tag_ok(tmp_path, page)
    names = [n for n, _ in operators(out) if n in ADDED]
    assert names == ["BMC", "BDC", "EMC", "BDC", "EMC", "EMC"]
    assert [t for t, _ in outline(out)] == ["/P", "/P"]
    assert render(out) == render(src)


def test_other_programs_marks_nest_too(tmp_path: Path) -> None:
    page = "/PlacedPDF BMC\n" + column(700) + "EMC\n/CompositePaint BMC\n" + column(500) + "EMC\n"
    src, out = tag_ok(tmp_path, page)
    assert [t for t, _ in outline(out)] == ["/P", "/P"]
    assert render(out) == render(src)


def test_an_existing_mcid_is_still_refused(tmp_path: Path) -> None:
    page = "/P <</MCID 0>> BDC\n" + column(700) + "EMC\n"
    assert "MCID" in refused_for(tmp_path, page)


def test_an_unbalanced_sequence_is_refused(tmp_path: Path) -> None:
    assert "not balanced" in refused_for(tmp_path, "/Span BMC\n" + column(700))
    assert "not balanced" in refused_for(tmp_path, column(700) + "EMC\n")


@pytest.mark.parametrize(
    "page",
    [
        "/Span BMC\nBT /F1 10 Tf 72 700 Td (Opened before) Tj\nEMC ET\n",
        "q /Span BMC\n" + text_ops(["Text under it"], top=700) + "\nQ EMC\n",
    ],
)
def test_a_sequence_that_crosses_bt_or_q_is_left_as_it_was(tmp_path: Path, page: str) -> None:
    # the source does not nest its own marks with BT/ET or q/Q; the new sequence sits whole
    # inside it and nests with everything
    src, out = tag_ok(tmp_path, page)
    assert [t for t, _ in outline(out)] == ["/P"]
    marks = [(n, a[0] if a else "") for n, a in operators(out) if n in ADDED]
    assert marks == [("BMC", "/Span"), ("BDC", "/P"), ("EMC", ""), ("EMC", "")]
    assert render(out) == render(src)


def test_a_span_around_a_drawing_is_refused(tmp_path: Path) -> None:
    # a path inside marked content is not in the plan, so the page cannot be covered
    page = column(700) + "/Span BMC\n0 0 1 rg 100 300 50 50 re f\nEMC\n"
    assert "not part of the plan" in refused_for(tmp_path, page)


def test_a_span_around_an_image_is_refused(tmp_path: Path) -> None:
    image = (
        "/Span BMC\nq 40 0 0 40 100 300 cm BI /W 2 /H 2 /BPC 8 /CS /G ID \x00\x80\xc0\xff EI Q\n"
        "EMC\n"
    )
    assert "drawing or an image" in refused_for(tmp_path, column(700) + image)

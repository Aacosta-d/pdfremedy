"""The text inside a picture is offered as a description, never filled in."""

from __future__ import annotations

from pathlib import Path

from pikepdf import Dictionary, Name
from test_review import collect, figure_doc

from pdfremedy import review_html
from pdfremedy.questions import FigureQuestion


def words(mcid: int, what: str) -> str:
    return f"/Figure <</MCID {mcid}>> BDC BT /F1 12 Tf 60 300 Td {what} ET EMC\n"


def text_of(tmp_path: Path, drawn: str) -> str | None:
    (q,) = collect(figure_doc(1, content=drawn).save(tmp_path / "a.pdf")).figures
    assert q.has_text
    return q.text


def test_the_text_is_read_in_content_order(tmp_path: Path) -> None:
    drawn = words(1, "(Apply   now) Tj 0 -14 Td (by May 1) Tj")
    assert text_of(tmp_path, drawn) == "Apply now by May 1"


def test_a_gap_without_a_space_character_still_separates_words(tmp_path: Path) -> None:
    assert text_of(tmp_path, words(1, "[(Open) -600 (house)] TJ")) == "Open house"
    assert text_of(tmp_path, words(1, "[(Op) 20 (en)] TJ")) == "Open"


def test_text_drawn_by_a_form_is_read(tmp_path: Path) -> None:
    doc = figure_doc(1, content="/Figure <</MCID 1>> BDC /Fm0 Do EMC\n")
    resources = doc.page.obj.Resources
    form = doc.pdf.make_stream(
        b"BT /F1 12 Tf 60 300 Td (Inside a form) Tj ET",
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 612, 792],
        Resources=Dictionary(Font=resources.Font),
    )
    resources.XObject = Dictionary(Fm0=form)
    (q,) = collect(doc.save(tmp_path / "a.pdf")).figures
    assert q.text == "Inside a form"


def test_long_text_is_cut(tmp_path: Path) -> None:
    text = text_of(tmp_path, words(1, f"({'word ' * 200}) Tj"))
    assert text is not None and len(text) <= 303 and text.endswith("word...")


def test_text_with_glyphs_that_cannot_be_read_is_dropped(tmp_path: Path) -> None:
    doc = figure_doc(1, content=words(1, "(ab) Tj /F9 12 Tf <00410042> Tj"))
    doc.page.obj.Resources.Font.F9 = doc.pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type0,
            BaseFont=Name("/Unknown"),
            Encoding=Name("/Identity-H"),
            DescendantFonts=[
                Dictionary(
                    Type=Name.Font,
                    Subtype=Name.CIDFontType2,
                    BaseFont=Name("/Unknown"),
                    CIDSystemInfo=Dictionary(Registry="Adobe", Ordering="Identity", Supplement=0),
                )
            ],
        )
    )
    (q,) = collect(doc.save(tmp_path / "a.pdf")).figures
    assert q.has_text and q.text is None


def test_the_form_shows_the_text_with_a_button_and_leaves_the_field_empty() -> None:
    q = FigureQuestion(("a",), (1,), has_text=True, text='Call "911" <now>')
    html = review_html.render(
        [review_html.ReviewFile("a.pdf", "0" * 64, figures=(q,))], "a.pdf", False
    )
    assert "Text in this picture:" in html
    assert 'data-text="Call &quot;911&quot; &lt;now&gt;"' in html
    assert "></textarea>" in html

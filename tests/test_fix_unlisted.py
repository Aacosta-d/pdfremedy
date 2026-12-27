"""The unlisted pass: tagged content that no structure element lists."""

from __future__ import annotations

from pathlib import Path

import pikepdf
import pytest
from builders import save, tagged_pdf, tagged_text
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Note
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import unlisted
from pdfremedy.fixes.unlisted import UnlistedPass

LISTED = tagged_text(["listed text"])
BOX = "/Figure <</MCID 1>> BDC 0 0 50 50 re f EMC"


def _notes(pdf: pikepdf.Pdf, tmp_path: Path) -> tuple[Note, ...]:
    res = run_pipeline([UnlistedPass()], save(pdf, tmp_path / "a.pdf"), tmp_path / "out.pdf")
    assert not res.changed
    return res.results["unlisted"].pending


def _owner(pdf: pikepdf.Pdf, elem: pikepdf.Object) -> None:
    """Make the /ParentTree give MCID 1 of page 1 to ``elem``, which the tree does not list."""
    pdf.pages[0].obj.StructParents = 0
    first = pdf.Root.StructTreeRoot.K[0].K[0]
    owners = pdf.make_indirect(Array([first, pdf.make_indirect(elem)]))
    pdf.Root.StructTreeRoot.ParentTree = pdf.make_indirect(Dictionary(Nums=Array([0, owners])))


def test_says_nothing_when_all_is_listed(tmp_path: Path) -> None:
    assert _notes(tagged_pdf([LISTED]), tmp_path) == ()


def test_reports_text_with_its_page(tmp_path: Path) -> None:
    lost = LISTED + "\n" + tagged_text(["nobody hears this"], mcid=1, top=600)
    (note,) = _notes(tagged_pdf([LISTED, lost], [[0], [0]]), tmp_path)
    assert note.page == 2
    assert "1 piece of text is missing" in note.message
    assert "'nobody hears this'" in note.message


def test_shows_the_longest_text(tmp_path: Path) -> None:
    lost = "\n".join(
        [
            LISTED,
            tagged_text([":"], mcid=1, top=600),
            tagged_text(["a longer line"], mcid=2, top=500),
        ]
    )
    (note,) = _notes(tagged_pdf([lost]), tmp_path)
    assert "2 pieces of text are missing" in note.message
    assert "One of the texts is 'a longer line'" in note.message


def test_reports_a_drawing(tmp_path: Path) -> None:
    (note,) = _notes(tagged_pdf([LISTED + "\n" + BOX]), tmp_path)
    assert note.message.startswith("1 picture or drawing is missing")


@pytest.mark.parametrize(
    "content",
    [
        tagged_text(["   "], mcid=1, top=600),  # paints nothing
        "/P <</MCID 1>> BDC EMC",
        "/Artifact BMC " + BOX + " EMC",
        "/Artifact <</MCID 1>> BDC 0 0 50 50 re f EMC",
    ],
)
def test_ignores_what_a_reader_need_not_hear(tmp_path: Path, content: str) -> None:
    assert _notes(tagged_pdf([LISTED + "\n" + content]), tmp_path) == ()


@pytest.mark.parametrize(
    ("elem", "reported"),
    [
        (Dictionary(S=Name.Artifact), False),
        (Dictionary(S=Name.P, P=Dictionary(S=Name.Artifact)), False),
        (Dictionary(S=Name.Figure, Alt=String("")), False),
        (Dictionary(S=Name.Figure), True),
        (Dictionary(S=Name.Figure, Alt=String("A map")), True),
    ],
)
def test_a_drawing_its_author_called_decoration(
    tmp_path: Path, elem: pikepdf.Object, reported: bool
) -> None:
    pdf = tagged_pdf([LISTED + "\n" + BOX])
    _owner(pdf, elem)
    assert bool(_notes(pdf, tmp_path)) is reported


def test_office_maps_artifact_to_a_section(tmp_path: Path) -> None:
    pdf = tagged_pdf([LISTED + "\n" + BOX])
    _owner(pdf, Dictionary(S=Name.Artifact))
    pdf.Root.StructTreeRoot.RoleMap = Dictionary(Artifact=Name.Sect)
    assert _notes(pdf, tmp_path) == ()


def test_text_is_reported_even_under_an_artifact_element(tmp_path: Path) -> None:
    pdf = tagged_pdf([LISTED + "\n" + tagged_text(["119"], mcid=1, top=600)])
    _owner(pdf, Dictionary(S=Name.Artifact))
    assert "'119'" in _notes(pdf, tmp_path)[0].message


def test_mcid_from_the_properties_of_the_page(tmp_path: Path) -> None:
    pdf = tagged_pdf([LISTED + "\n/Figure /M BDC 0 0 50 50 re f EMC"])
    pdf.pages[0].Resources.Properties = Dictionary(M=Dictionary(MCID=7))
    assert len(_notes(pdf, tmp_path)) == 1


def test_inline_image(tmp_path: Path) -> None:
    image = "/Figure <</MCID 1>> BDC BI /W 1 /H 1 /CS /G /BPC 8 ID x EI EMC"
    assert len(_notes(tagged_pdf([LISTED + "\n" + image]), tmp_path)) == 1


def test_a_damaged_parent_tree_still_reports(tmp_path: Path) -> None:
    pdf = tagged_pdf([LISTED + "\n" + BOX])
    pdf.Root.StructTreeRoot.ParentTree = Dictionary(Nums=Array([Name.Odd]))
    assert len(_notes(pdf, tmp_path)) == 1


def test_untagged_document(tmp_path: Path) -> None:
    pdf = tagged_pdf([LISTED])
    del pdf.Root.StructTreeRoot
    assert _notes(pdf, tmp_path) == ()


@pytest.mark.parametrize("own_page", [True, False])
def test_marked_content_reference(tmp_path: Path, own_page: bool) -> None:
    """An /MCR with no /Pg takes the page of its element."""
    pdf = tagged_pdf([LISTED + "\n" + tagged_text(["second"], mcid=1, top=600)])
    ref = Dictionary(Type=Name.MCR, MCID=1)
    if own_page:
        ref.Pg = pdf.pages[0].obj
    doc = pdf.Root.StructTreeRoot.K[0]
    elem = Dictionary(S=Name.P, P=doc, Pg=pdf.pages[0].obj, K=Array([ref]))
    doc.K = Array([*doc.K, pdf.make_indirect(elem)])
    assert _notes(pdf, tmp_path) == ()


def test_negative_mcid(tmp_path: Path) -> None:
    pdf = tagged_pdf([LISTED + "\n/Figure <</MCID -9>> BDC 0 0 50 50 re f EMC"])
    _owner(pdf, Dictionary(S=Name.P))
    assert _notes(pdf, tmp_path) == ()


def _draw(content: bytes) -> pikepdf.Pdf:
    pdf = tagged_pdf([LISTED + "\n/P <</MCID 1>> BDC /Fm Do EMC"])
    form = pdf.make_stream(content, Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 99, 99])
    form.Resources = Dictionary(Font=pdf.pages[0].Resources.Font)
    pdf.pages[0].Resources.XObject = Dictionary(Fm=form)
    return pdf


def test_text_in_a_form_is_text_even_under_an_artifact_element(tmp_path: Path) -> None:
    pdf = _draw(b"BT /F1 9 Tf (hidden words) Tj ET")
    _owner(pdf, Dictionary(S=Name.Artifact))
    assert "1 piece of text is missing" in _notes(pdf, tmp_path)[0].message


def test_a_form_with_tags_of_its_own_is_not_looked_at(tmp_path: Path) -> None:
    pdf = _draw(b"/P <</MCID 0>> BDC BT /F1 9 Tf (own) Tj ET EMC")
    assert _notes(pdf, tmp_path) == ()


def test_a_drawing_in_a_form(tmp_path: Path) -> None:
    assert "1 picture or drawing" in _notes(_draw(b"0 0 9 9 re f"), tmp_path)[0].message


def test_a_form_that_draws_itself(tmp_path: Path) -> None:
    pdf = _draw(b"/Fm Do 0 0 9 9 re f")
    form = pdf.pages[0].Resources.XObject.Fm
    form.Resources.XObject = Dictionary(Fm=form)
    assert len(_notes(pdf, tmp_path)) == 1


def test_too_much_content_is_said_and_what_was_found_stays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = LISTED + "\n" + BOX
    monkeypatch.setattr(unlisted, "MAX_BYTES", len(lost) + 20)
    found = _notes(tagged_pdf([lost, lost], [[0], [0]]), tmp_path)
    assert "Not all pages were checked" in found[0].message
    assert [n.page for n in found] == [None, 1]


def test_pages_that_share_content_are_read_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost = LISTED + "\n" + BOX
    pdf = tagged_pdf([lost] * 5, [[0]] * 5)
    first = pdf.pages[0].obj
    first.Resources = pdf.make_indirect(first.Resources)
    for page in pdf.pages:
        page.obj.Contents = first.Contents
        page.obj.Resources = first.Resources
    monkeypatch.setattr(unlisted, "MAX_BYTES", len(lost) + 20)
    assert len(_notes(pdf, tmp_path)) == 5

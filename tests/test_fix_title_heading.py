"""A title written from the only main heading (docs/decisions/0005)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pikepdf
import pytest
from builders import EN, StructDoc, add_page, paragraph, save, set_info, text_ops
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, Options
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes import _heading, _title
from pdfremedy.fixes._util import MACHINE_TAGS
from pdfremedy.fixes.title import TitlePass
from pdfremedy.questions import CollectPass, Questions

TITLE = "Annual Report on Public Transport"
BODY = text_ops(paragraph(EN, 1500)[:12], size=10, top=600)


def _marked(mcid: int, text: str, size: float = 24, top: float = 740) -> str:
    return f"/H1 <</MCID {mcid}>> BDC\n{text_ops([text], size=size, top=top)}\nEMC"


def _doc(
    head: str = "",
    *,
    tags: Sequence[str] = ("H1", "P"),
    rolemap: dict[str, str] | None = None,
    style: str = "array",
    lang: str | None = "en",
) -> StructDoc:
    """MCID 0 is the big text at the top (or ``head``), MCID 1 the body."""
    content = f"{head or _marked(0, TITLE)}\n/P <</MCID 1>> BDC\n{BODY}\nEMC"
    doc = StructDoc(content, [0, 1], tags=tags, rolemap=rolemap, style=style)
    if lang is not None:
        doc.pdf.Root.Lang = String(lang)
    return doc


def _run(pdf: pikepdf.Pdf, tmp_path: Path, title: str | None = None) -> PipelineResult:
    return run_pipeline(
        [TitlePass()],
        save(pdf, tmp_path / "doc.pdf"),
        tmp_path / "out.pdf",
        options=Options(title=title),
    )


def _title_of(path: Path) -> str | None:
    with pikepdf.open(path) as pdf:
        return str(pdf.docinfo["/Title"]) if "/Title" in pdf.docinfo else None


def _written(res: PipelineResult) -> bool:
    return any("the only main heading" in n.message for n in res.results["title"].changes)


def _pending(res: PipelineResult) -> str:
    (note,) = res.results["title"].pending
    return note.message


def _suggested(pdf: pikepdf.Pdf, tmp_path: Path) -> str | None:
    """What the answers form is given."""
    source = save(pdf, tmp_path / "form.pdf")
    with pikepdf.open(source) as opened:
        data = CollectPass().apply(opened, Context(source, Options(pictures=False))).data
    assert isinstance(data, Questions)
    return data.suggestion


def test_the_only_main_heading_is_written_like_any_title(tmp_path: Path) -> None:
    res = _run(_doc().pdf, tmp_path)
    assert _written(res) and not res.results["title"].pending
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as m:
            assert m["dc:title"] == TITLE
        assert str(pdf.docinfo["/Title"]) == TITLE
        assert bool(pdf.Root.ViewerPreferences.DisplayDocTitle)


def test_case_and_punctuation_do_not_count() -> None:
    assert _title.same_words(
        "ANNUAL Report: on public-transport", "Annual report on Public Transport"
    )
    assert _title.same_words("O\ufb03ce Hours", "Office hours")
    assert not _title.same_words("Annual Report", "Annual Report 2026")
    assert not _title.same_words("...", "!!!")


def test_a_heading_with_no_text_is_not_enough(tmp_path: Path) -> None:
    head = f"{text_ops([TITLE], size=24, top=740)}\n/H1 <</MCID 0>> BDC\nEMC"
    assert not _run(_doc(head).pdf, tmp_path).changed


@pytest.mark.parametrize(
    "tags, rolemap",
    [(("Title", "P"), None), (("Heading", "P"), {"Heading": "H1"})],
)
def test_title_and_role_mapped_headings_count(
    tmp_path: Path, tags: Sequence[str], rolemap: dict[str, str] | None
) -> None:
    assert _written(_run(_doc(tags=tags, rolemap=rolemap).pdf, tmp_path))


def test_mcr_content_is_read(tmp_path: Path) -> None:
    assert _written(_run(_doc(style="mcr").pdf, tmp_path))


def test_the_page_is_inherited_from_the_element_above(tmp_path: Path) -> None:
    doc = _doc()
    del doc.elems[0].Pg
    doc.doc.Pg = doc.page.obj
    assert _written(_run(doc.pdf, tmp_path))


def test_a_heading_without_a_page_is_not_enough(tmp_path: Path) -> None:
    doc = _doc()
    del doc.elems[0].Pg
    assert not _written(_run(doc.pdf, tmp_path))


def test_content_of_a_form_is_not_enough(tmp_path: Path) -> None:
    doc = _doc(style="mcr")
    doc.elems[0].K[0].Stm = doc.pdf.make_stream(b"")
    assert not _written(_run(doc.pdf, tmp_path))


def test_content_that_does_not_say_what_it_is_is_not_enough(tmp_path: Path) -> None:
    doc = _doc()
    assert _written(_run(doc.pdf, tmp_path))
    doc.elems[0].K = Array([0, Dictionary(MCID=1)])  # no /Type /MCR
    assert not _written(_run(doc.pdf, tmp_path))


@pytest.mark.parametrize("second", ["H1", "Title"])
def test_two_main_headings_are_only_a_suggestion(tmp_path: Path, second: str) -> None:
    res = _run(_doc(tags=("H1", second)).pdf, tmp_path)
    assert not res.changed and TITLE in _pending(res)


def test_an_empty_second_heading_counts(tmp_path: Path) -> None:
    doc = _doc()
    doc.doc.K.append(Dictionary(Type=Name.StructElem, S=Name.H1, P=doc.doc))
    assert not _run(doc.pdf, tmp_path).changed


def test_a_heading_on_page_two_is_not_enough(tmp_path: Path) -> None:
    doc = _doc()
    page = add_page(doc.pdf, _marked(0, TITLE))
    doc.elems[0].Pg = page.obj
    res = _run(doc.pdf, tmp_path)
    assert not res.changed and TITLE in _pending(res)


def test_a_heading_with_other_text_is_not_enough(tmp_path: Path) -> None:
    head = f"{text_ops([TITLE], size=24, top=740)}\n{_marked(0, 'Introduction', 10, 660)}"
    res = _run(_doc(head).pdf, tmp_path)
    assert not res.changed and TITLE in _pending(res)


def test_a_heading_that_is_not_the_biggest_text_is_not_enough(tmp_path: Path) -> None:
    # bigger text in the bottom half: it is not the candidate, but it is bigger than the heading
    head = f"{_marked(0, TITLE)}\n{text_ops(['SALE'], size=40, top=100)}"
    res = _run(_doc(head).pdf, tmp_path)
    assert not res.changed and TITLE in _pending(res)


def test_tags_written_by_tag_basic_are_no_witness(tmp_path: Path) -> None:
    doc = _doc()
    doc.root[MACHINE_TAGS] = True
    assert not _run(doc.pdf, tmp_path).changed


def test_an_existing_title_wins(tmp_path: Path) -> None:
    doc = _doc()
    set_info(doc.pdf, "The Name the File Has")
    res = _run(doc.pdf, tmp_path)
    assert not _written(res)
    assert _title_of(tmp_path / "out.pdf") == "The Name the File Has"


def test_the_title_option_wins(tmp_path: Path) -> None:
    res = _run(_doc().pdf, tmp_path, title="Chosen by a Person")
    assert not _written(res)
    assert _title_of(tmp_path / "out.pdf") == "Chosen by a Person"


def test_without_a_language_nothing_is_written(tmp_path: Path) -> None:
    res = _run(_doc(lang=None).pdf, tmp_path)
    assert not res.changed and "--lang" in _pending(res)


def test_a_cycle_in_the_tree_ends_the_walk(tmp_path: Path) -> None:
    doc = _doc()
    doc.doc.K.append(doc.doc)
    res = _run(doc.pdf, tmp_path)
    assert not res.changed and TITLE in _pending(res)


def test_a_tree_over_the_limit_is_only_a_suggestion(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_heading, "MAX_TREE_ITEMS", 3)
    res = _run(_doc().pdf, tmp_path)
    assert not res.changed and TITLE in _pending(res)


def test_a_huge_array_is_not_listed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_heading, "MAX_TREE_ITEMS", 100)
    doc = _doc()
    doc.doc.K.extend(Array(range(200)))
    assert not _run(doc.pdf, tmp_path).changed


def test_a_heading_alone_on_page_one_is_suggested(tmp_path: Path) -> None:
    # as large as the body: nothing stands out
    res = _run(_doc(_marked(0, TITLE, 10, 660)).pdf, tmp_path)
    assert not res.changed
    assert f"--title '{TITLE}'" in _pending(res)
    assert _suggested(_doc(_marked(0, TITLE, 10, 660)).pdf, tmp_path) == TITLE


def test_a_heading_that_is_not_fit_to_be_a_title_is_not_suggested(tmp_path: Path) -> None:
    res = _run(_doc(_marked(0, "12", 10, 660)).pdf, tmp_path)
    assert "no text on page 1" in _pending(res)


def test_a_second_run_changes_nothing(tmp_path: Path) -> None:
    _run(_doc().pdf, tmp_path)
    again = run_pipeline([TitlePass()], tmp_path / "out.pdf", tmp_path / "again.pdf")
    assert not again.changed and not again.results["title"].pending

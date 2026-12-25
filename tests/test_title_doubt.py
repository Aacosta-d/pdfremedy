"""A title that passes the check but looks wrong: a warning, never a change."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import (
    add_page,
    new_pdf,
    save,
    set_info,
    set_xmp,
    text_ops,
    title_page,
)
from pikepdf import String
from test_review import invoke

from pdfremedy import engine, folder, html_report, report, review_html
from pdfremedy.core.model import Options
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes import _pdfminer, _title
from pdfremedy.fixes.title import TitlePass
from pdfremedy.questions import CollectPass, Questions

FILE_NAME = "It looks like a file name."
YEARS = "Its year is not the one on page 1."


def cover(*lines: str) -> list[_pdfminer.Line]:
    return [
        _pdfminer.Line(t, 30, 60, 700 - 40 * i, 400, 730 - 40 * i, len(t))
        for i, t in enumerate(lines)
    ]


@pytest.mark.parametrize(
    "title",
    [
        "namechange",
        "AnnualCal2026-27v2",
        "basic_parliamentary_procedure",
        "Complaint-Process",
        "AY26-27%20Senate%20Calendar",
        "Stadium_Map_2026_MECH_PRINT",
        "HR Org Chart_20261102",
    ],
)
def test_file_names_are_doubtful(title: str) -> None:
    assert _title.title_doubt(title) == FILE_NAME


@pytest.mark.parametrize(
    "title",
    [
        "Program",
        "Notarization",
        "Undergraduate",
        "Policies",
        "NC-SARA Policies",
        "Pass/Fail Option Request",
        "2026-2027 Catalog",
        "UNIVERSITY OF KENTUCKY",
        "COVID-19",
        "Self-Study",
        "eLearning",
    ],
)
def test_real_titles_are_not(title: str) -> None:
    assert _title.title_doubt(title, cover("2026-2027", "Catalog"), 792) is None


@pytest.mark.parametrize(
    ("title", "page", "doubtful"),
    [
        ("2025-2026 Registration Guide", "2026-2027", True),
        ("2026-27 Catalog", "Catalog 2026\u20132027", False),
        ("2026/2027 Catalog", "2026-27", False),
        ("Fall 2026 Schedule", "2026-2027", False),
        ("Fall 2025 Schedule", "Fall 2026", True),
        ("Fall 2025 Schedule", "Schedule of classes", False),
        ("Schedule of classes", "Fall 2026", False),
    ],
)
def test_years_that_differ_from_the_cover(title: str, page: str, doubtful: bool) -> None:
    assert _title.title_doubt(title, cover(page), 792) == (YEARS if doubtful else None)


def test_only_the_largest_text_of_the_top_half_counts() -> None:
    lines = [*cover("Guide"), _pdfminer.Line("Updated 2024", 10, 60, 600, 200, 610, 12)]
    assert _title.title_doubt("Guide 2026", lines, 792) is None


def doc(tmp_path: Path, title: str, *, lang: str | None = "en", page: str | None = None) -> Path:
    pdf = new_pdf()
    add_page(pdf, title_page() if page is None else page)
    if lang is not None:
        pdf.Root.Lang = String(lang)
    set_info(pdf, title)
    set_xmp(pdf, dc__title=title)
    return save(pdf, tmp_path / "doc.pdf")


def run(path: Path, **options: Any) -> PipelineResult:
    return run_pipeline([TitlePass(), CollectPass()], path, None, options=Options(**options))


@pytest.mark.parametrize("lang", ["en", None])
def test_a_doubtful_title_is_kept_and_nothing_is_pending(tmp_path: Path, lang: str | None) -> None:
    result = run(doc(tmp_path, "namechange", lang=lang)).results
    found = result["title"].data
    assert found == _title.Doubt("namechange", FILE_NAME)
    assert not result["title"].pending
    questions = result["review"].data
    assert isinstance(questions, Questions) and questions.title_doubt == found


def test_the_doubt_changes_nothing_that_is_written(tmp_path: Path) -> None:
    src = doc(tmp_path, "namechange")
    run_pipeline([TitlePass()], src, tmp_path / "out.pdf")
    with pikepdf.open(tmp_path / "out.pdf") as pdf:
        assert str(pdf.docinfo["/Title"]) == "namechange"


def test_the_year_of_page_one_is_read(tmp_path: Path) -> None:
    page = text_ops(["2026-2027"], size=30, top=740)
    path = doc(tmp_path, "2025-2026 Registration Guide", page=page)
    found = run(path).results["title"].data
    assert isinstance(found, _title.Doubt) and found.why == YEARS


def test_a_person_who_keeps_the_title_is_not_asked_again(tmp_path: Path) -> None:
    for lang in ("en", None):
        result = run(doc(tmp_path, "namechange", lang=lang), title="namechange").results["title"]
        assert result.data is None and not result.pending


def test_page_one_that_cannot_be_read_is_no_doubt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(path: Path) -> Any:
        raise RecursionError

    monkeypatch.setattr(_pdfminer, "first_page_lines", broken)
    assert run(doc(tmp_path, "Guide 2025")).results["title"].data is None


def outcome(path: Path) -> folder.FileOutcome:
    result = run_pipeline([TitlePass(), engine.AskPass()], path, None)
    return folder.FileOutcome("doc.pdf", 0, result, report.Verification(False))


def test_the_app_and_the_report_say_it(tmp_path: Path) -> None:
    o = outcome(doc(tmp_path, "name_change<b>"))
    assert engine._needs_answers(o)  # pyright: ignore[reportPrivateUsage]
    (line,) = engine._left(o)  # pyright: ignore[reportPrivateUsage]
    assert line == 'Check the title "name_change<b>". It looks like a file name.'
    assert not o.remains
    html = html_report._file(1, o)  # pyright: ignore[reportPrivateUsage]
    assert "name_change&lt;b&gt;" in html and FILE_NAME in html


def test_the_form_shows_the_title_and_offers_to_keep_it() -> None:
    file = review_html.ReviewFile(
        "a.pdf",
        "0" * 64,
        ask_title=True,
        suggestion="Name Change",
        title_doubt=_title.Doubt('name"change', FILE_NAME),
    )
    html = review_html.render([file], "a.pdf", False)
    assert "The title now is" in html and FILE_NAME in html
    assert 'data-title="name&quot;change">Keep this title</button>' in html
    assert 'data-title="Name Change">Use this title</button>' in html
    assert 'id="f1-title" maxlength="200" value=""' in html


@pytest.mark.xfail(reason="cli.py does not pass the doubt on to the form yet", strict=True)
def test_review_asks_about_a_doubtful_title(tmp_path: Path) -> None:
    out = tmp_path / "review.html"
    invoke("review", doc(tmp_path, "namechange"), "-o", out)
    assert "Keep this title" in out.read_text(encoding="utf-8")


def test_a_title_that_waits_for_a_language_is_judged_too(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, title_page())
    set_info(pdf, "AY26-27%20Senate%20Calendar")
    found = run(save(pdf, tmp_path / "doc.pdf")).results["title"]
    assert isinstance(found.data, _title.Doubt) and found.pending

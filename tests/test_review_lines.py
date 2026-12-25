"""Pictures that are only a line are asked together. Nothing is decided for the person."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_review import collect, draw, figure_doc

from pdfremedy import questions, review_html
from pdfremedy.questions import FigureQuestion


def figure(mcid: int, what: str) -> str:
    return f"/Figure <</MCID {mcid}>> BDC {what} EMC\n"


def line(mcid: int, width: float = 0.5, x1: int = 400, y: int = 300) -> str:
    return figure(mcid, f"{width} w 60 {y} m {x1} {y} l S")


def lines_of(tmp_path: Path, *drawn: str) -> list[bool]:
    content = "".join(drawn)
    path = figure_doc(len(drawn), content=content).save(tmp_path / "a.pdf")
    return [q.line for q in collect(path).figures]


@pytest.mark.parametrize(
    "drawn",
    [
        line(1),
        figure(1, "300 100 1 200 re f"),  # a vertical rule, filled
        figure(1, "2 w 60 300 m 400 300 l S"),
    ],
)
def test_a_thin_long_path_is_a_line(tmp_path: Path, drawn: str) -> None:
    assert lines_of(tmp_path, drawn) == [True]


@pytest.mark.parametrize(
    "drawn",
    [
        figure(1, "60 300 200 12 re f"),  # a bar
        figure(1, "60 300 12 12 re S"),  # a box to tick
        figure(1, "0.5 w 60 300 m 70 300 l S"),  # too short
        line(1, x1=101),  # long enough to strike out a word
        draw(1, 60, 200),  # an image
        figure(1, "q 300 0 0 2 60 300 cm /Im0 Do Q"),  # a thin image can hold words
        figure(1, "0.5 w 60 300 m 400 300 l S BT /F1 10 Tf 60 302 Td (Sign here) Tj ET"),
        figure(1, "0.5 w 60 300 m 400 300 l S 0.5 w 60 200 m 400 200 l S"),  # two lines far apart
    ],
)
def test_everything_else_is_not_a_line(tmp_path: Path, drawn: str) -> None:
    assert lines_of(tmp_path, drawn) == [False]


def test_a_line_that_cannot_be_shown_is_not_in_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(questions, "MAX_IMAGES", 1)
    path = figure_doc(2, content=line(1) + line(2, x1=300, y=200)).save(tmp_path / "a.pdf")
    found = [(q.png is not None, q.line) for q in collect(path).figures]
    assert found == [(True, True), (False, False)]


def file_with(*figures: FigureQuestion) -> str:
    file = review_html.ReviewFile("a.pdf", "0" * 64, figures=figures)
    return review_html.render([file], "a.pdf", False)


def test_the_form_asks_the_lines_last_in_one_group() -> None:
    lines = [FigureQuestion((f"l{i}",), (1,), line=True) for i in range(3)]
    html = file_with(lines[0], FigureQuestion(("pic",), (2,)), *lines[1:])
    assert html.count('<fieldset class="lines"') == 1
    assert html.index('data-ids="pic"') < html.index('class="lines"') < html.index('data-ids="l0"')
    assert "3 pictures are only lines" in html
    assert "Mark all 3 as decoration" in html
    assert html.count('data-type="figure"') == 4
    assert 'type="checkbox" checked' not in html
    assert "0 of 4 answered" in html


def test_one_line_is_named_as_one_and_no_line_means_no_group() -> None:
    assert "1 picture is only a line" in file_with(FigureQuestion(("a",), (1,), line=True))
    assert 'class="lines"' not in file_with(FigureQuestion(("a",), (1,)))

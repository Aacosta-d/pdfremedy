"""The same picture in several files of one form. Nothing is copied without a click."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
from builders import save
from pikepdf import Dictionary, Name
from test_review import collect, draw, figure_doc, image

from pdfremedy import review_html
from pdfremedy.questions import FigureQuestion


def patterned(pdf: pikepdf.Pdf, seed: int) -> Any:
    """An image of more than one colour, so its cut-outs can be merged."""
    pixels = b"".join(
        bytes(((seed * 40 + 60 * (x + y)) % 256, (seed * 90) % 256, 200 - 40 * x))
        for y in range(4)
        for x in range(4)
    )
    return pdf.make_stream(
        pixels,
        Type=Name.XObject,
        Subtype=Name.Image,
        Width=4,
        Height=4,
        ColorSpace=Name.DeviceRGB,
        BitsPerComponent=8,
    )


def with_pictures(path: Path, *seeds: int) -> Path:
    """A file whose n-th picture is the image of the n-th seed."""
    content = "".join(
        draw(n, 60 + 140 * (n - 1), 200).replace("Im0", f"Im{n}") for n in range(1, len(seeds) + 1)
    )
    doc = figure_doc(len(seeds), content=content)
    doc.page.obj.Resources.XObject = Dictionary(
        {f"/Im{n}": patterned(doc.pdf, seed) for n, seed in enumerate(seeds, 1)}
    )
    return save(doc.pdf, path)


def test_the_same_cut_out_has_the_same_key_in_two_files(tmp_path: Path) -> None:
    logo, other = collect(with_pictures(tmp_path / "a.pdf", 1, 2)).figures
    (again,) = collect(with_pictures(tmp_path / "b.pdf", 1)).figures
    assert logo.cutout is not None and len(logo.cutout) == 16
    assert logo.cutout == again.cutout != other.cutout


def test_a_picture_of_one_colour_has_no_key(tmp_path: Path) -> None:
    doc = figure_doc(1)
    doc.page.obj.Resources.XObject = Dictionary(Im0=image(doc.pdf, rgb=(255, 255, 255)))
    (only,) = collect(save(doc.pdf, tmp_path / "a.pdf")).figures
    assert only.png is not None and only.cutout is None


def form(*files: tuple[FigureQuestion, ...]) -> str:
    made = [
        review_html.ReviewFile(f"{n}.pdf", str(n) * 64, figures=figures)
        for n, figures in enumerate(files)
    ]
    return review_html.render(made, "in", True)


def asked(ident: str, key: str | None) -> FigureQuestion:
    return FigureQuestion((ident,), (1,), cutout=key)


def test_the_form_says_in_how_many_other_files_a_picture_is() -> None:
    html = form(*[(asked(f"l{n}", "abc"), asked(f"o{n}", f"o{n}")) for n in range(4)])
    assert html.count('data-same="abc"') == 4
    assert html.count("This picture is also in 3 other files.") == 4
    assert html.count("Use this answer in all of them") == 4
    assert 'data-same="o0"' not in html


def test_one_other_file_is_said_in_the_singular() -> None:
    html = form((asked("a", "abc"),), (asked("b", "abc"),))
    assert html.count("This picture is also in 1 other file.") == 2
    assert "Use this answer in that file too" in html


def test_two_questions_of_one_file_are_not_two_files() -> None:
    assert "data-same" not in form((asked("a", "abc"), asked("b", "abc")), (asked("c", None),))


def test_the_key_stays_when_the_picture_is_left_out() -> None:
    q = FigureQuestion(("a",), (1,), png=b"x" * 10, cutout="abc")
    (kept,), _ = review_html.within_budget([q], 5)
    assert kept.png is None and kept.cutout == "abc"


def test_next_unanswered_is_offered_when_there_is_more_than_one_question() -> None:
    assert 'id="next"' in form((asked("a", None), asked("b", None)))
    assert 'id="next"' not in form((asked("a", None),))

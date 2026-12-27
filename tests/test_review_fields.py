"""The questions about form fields: suggestions, the page, answers and ``fix``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, text_at
from forms import Form
from pikepdf import Array, Dictionary, Name, String
from test_fix_verapdf import failed_rules
from test_review import collect, entry, invoke, no_vera, write_answers  # noqa: F401

from pdfremedy import answers, questions
from pdfremedy.core.model import Context, FieldAnswer, Options
from pdfremedy.fixes import _fieldlabels as labels
from pdfremedy.render import Renderer

BOX = (300, 500, 312, 512)


def make() -> Form:
    form = Form()
    form.page.obj.Contents = form.pdf.make_stream(
        "\n".join(
            [
                "/Artifact BMC",
                form.label(100, 604, "First name:"),
                form.label(318, 502, "Send me the newsletter"),
                form.label(100, 420, "Comments"),
                "EMC",
            ]
        ).encode("latin-1")
    )
    form.field("Text1", (170, 600, 300, 618))
    form.field("Check Box3", BOX, FT=Name.Btn)
    form.field("Text2", (100, 360, 400, 414))
    form.field("undefined", (100, 200, 300, 218))
    button = form.field("Button1", (400, 100, 470, 120), FT=Name.Btn, Ff=1 << 16)
    button.MK = pikepdf.Dictionary(CA=String("Print form"))
    return form


@pytest.fixture
def src(tmp_path: Path) -> Path:
    form = make()
    form.pdf.save(tmp_path / "form.pdf")
    return tmp_path / "form.pdf"


def test_each_field_is_asked_with_a_picture_and_a_suggestion(src: Path) -> None:
    asked = collect(src).fields
    assert [(q.kind, q.suggestion) for q in asked] == [
        ("Text box", "First name"),
        ("Check box", "Send me the newsletter"),
        ("Text box", "Comments"),
        ("Text box", None),
        ("Button", "Print form"),
    ]
    assert all(q.png and len(q.boxes) == 1 and q.pages == (1,) for q in asked)
    assert all(0 <= v <= 1 for q in asked for v in q.boxes[0])


def test_invisible_text_is_not_suggested(tmp_path: Path) -> None:
    form = Form()
    form.page.obj.Contents = form.pdf.make_stream(
        b"BT /F1 10 Tf 3 Tr 100 604 Td (Secret:) Tj 0 Tr 1 g 0 -100 Td (White:) Tj ET"
    )
    form.field("a1", (150, 600, 300, 618))
    form.field("a2", (150, 500, 300, 518))
    form.pdf.save(tmp_path / "f.pdf")
    assert [q.suggestion for q in collect(tmp_path / "f.pdf").fields] == [None, None]


def phrase(text: str, x0: float, x1: float, y: float = 100) -> labels.Phrase:
    return labels.Phrase(text, (x0, y, x1, y + 10))


def test_suggestion_rules_prefer_no_guess() -> None:
    box = (100.0, 100.0, 110.0, 110.0)
    next_box = (190.0, 100.0, 200.0, 110.0)
    # "Male [x] Female [ ]": the text after the first box belongs to the second
    found = [phrase("Male", 70, 96), phrase("Female", 130, 186)]
    assert labels.beside_box(box, [next_box], found) == "Male"
    assert labels.beside_box(box, [], [phrase("Yes", 114, 130)]) is None
    field = (200.0, 100.0, 300.0, 112.0)
    other = (150.0, 100.0, 180.0, 112.0)
    assert labels.label(field, [other], [phrase("City", 120, 145)]) is None
    assert labels.label(field, [], [phrase("City:", 160, 195)]) == "City"
    captions = [phrase("Above", 200, 240, 88), phrase("Below", 200, 240, 114)]
    assert labels.label(field, [], captions) is None


@pytest.mark.parametrize(
    ("partial", "expected"),
    [
        ("Date of birth", "Date of birth"),
        ("Text1", None),
        ("undefined", None),
        ("Check Box3", None),
        ("form1.page.name", None),
        ("Yes", None),
        ("FirstName", None),
    ],
)
def test_a_name_is_offered_only_when_it_reads_as_words(partial: str, expected: str | None) -> None:
    assert labels.from_name(partial, []) == expected


def test_a_name_cut_from_a_longer_label_is_not_offered() -> None:
    found = [phrase("2. What accommodation(s) do you need?", 0, 200)]
    assert labels.from_name("What accommodations", found) is None


def answers_bytes(fields: Any) -> bytes:
    file = {"sha256": "a" * 64, "name": "x", "fields": fields}
    return json.dumps({"schema_version": 1, "files": [file]}).encode()


@pytest.mark.parametrize(
    "fields",
    [
        [{"id": "b" * 64, "name": " "}],
        [{"id": "b" * 64, "name": "x" * 301}],
        [{"id": "b" * 64, "name": "x"}] * 2,
        [{"id": "b" * 64}],
        [{"id": "B" * 64, "name": "x"}],
        [{"id": "b" * 64, "name": "x", "page": 1}],
        [{"id": f"{i:064x}", "name": "x"} for i in range(1001)],
    ],
)
def test_bad_field_answers_are_refused(fields: Any) -> None:
    with pytest.raises(answers.AnswersError):
        answers.parse(answers_bytes(fields))


def test_field_answers_are_read() -> None:
    read = answers.parse(answers_bytes([{"id": "b" * 64, "name": "City\x07"}]))
    assert read.by_sha["a" * 64].fields == (FieldAnswer("b" * 64, "City"),)


def fix(src: Path, tmp_path: Path, fields: list[dict[str, str]]) -> tuple[Any, Path]:
    saved = write_answers(tmp_path / "answers.json", entry(src, fields=fields))
    out = tmp_path / "out.pdf"
    return invoke("fix", src, "-o", out, "--answers", saved, "--force"), out


def names(path: Path) -> list[str | None]:
    with pikepdf.open(path) as pdf:
        return [str(a.TU) if "/TU" in a else None for a in pdf.pages[0].Annots]


def test_fix_names_only_what_was_answered(src: Path, tmp_path: Path) -> None:
    first = collect(src).fields[0]
    stale = {"id": "0" * 64, "name": "Nobody"}
    result, out = fix(src, tmp_path, [{"id": first.id, "name": "Given name"}, stale])
    assert names(out) == ["Given name", None, None, None, None]
    assert "4 form field(s) have no description." in result.output
    assert "match no field" in result.output and "5 form field(s)" not in result.output


def test_an_answer_for_a_named_field_is_not_used(tmp_path: Path) -> None:
    form = make()
    form.pdf.save(tmp_path / "plain.pdf")
    ident = collect(tmp_path / "plain.pdf").fields[0].id
    form.page.obj.Annots[0].TU = String("Already")
    form.pdf.save(tmp_path / "named.pdf")
    result, out = fix(tmp_path / "named.pdf", tmp_path, [{"id": ident, "name": "Other"}])
    assert names(out)[0] == "Already" and "already has a name" in result.output


def test_the_page_asks_and_does_not_fill_in(src: Path, tmp_path: Path) -> None:
    out = tmp_path / "review.html"
    invoke("review", src, "-o", out)
    page = out.read_text(encoding="utf-8")
    assert "What does each field ask for?" in page
    assert page.count('data-type="field"') == 5
    assert 'maxlength="300" value=""' in page and 'data-title="First name"' in page


@pytest.mark.verapdf
def test_review_answers_fix_leaves_no_field_without_a_name(src: Path, tmp_path: Path) -> None:
    assert "7.18.1-3" in failed_rules(src)
    out = tmp_path / "review.html"
    invoke("review", src, "-o", out)
    fields = [{"id": q.id, "name": f"Field {i}"} for i, q in enumerate(collect(src).fields)]
    _, fixed = fix(src, tmp_path, fields)
    after = failed_rules(fixed)
    assert "7.18.1-3" not in after and "7.2-25" not in after


@pytest.mark.verapdf
def test_field_names_moves_both_rules_to_pass(tmp_path: Path) -> None:
    form = Form()
    form.parent("a", [(100, 600, 300, 620)])[1][0].TU = String("First name")
    _, (yes, no) = form.parent(
        "pay", [(100, 500, 112, 512), (100, 450, 112, 462)], FT=Name.Btn, Ff=1 << 15
    )
    yes.TU, no.TU = String("Card"), String("Check")
    form.pdf.save(tmp_path / "in.pdf")
    before = failed_rules(tmp_path / "in.pdf")
    assert "7.18.1-3" in before
    result, out = fix(tmp_path / "in.pdf", tmp_path, [])
    after = failed_rules(out)
    assert "7.18.1-3" not in after, result.output
    assert after <= before


def on_every_page(pages: int, names: list[str]) -> pikepdf.Pdf:
    """Text fields that each have a widget on every page, or on one page each."""
    pdf = new_pdf()
    for _ in range(pages):
        add_page(pdf, text_at(40, 700, "Name:")).obj.Annots = Array()
    pdf.Root.AcroForm = Dictionary(Fields=Array())
    for n, name in enumerate(names):
        parent = pdf.make_indirect(Dictionary(T=String(name), FT=Name.Tx, Kids=Array()))
        for page in [pdf.pages[n]] if len(names) > 1 else pdf.pages:
            widget = pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Widget,
                    Parent=parent,
                    Rect=Array([90, 697, 200, 712]),
                )
            )
            page.obj.Annots.append(widget)
            parent.Kids.append(widget)
        pdf.Root.AcroForm.Fields.append(parent)
    return pdf


def drawn_pages(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    drawn: list[int] = []
    view = Renderer.view

    def counting(self: Renderer, index: int, scale: float = 1.6) -> Any:
        drawn.append(index)
        return view(self, index, scale)

    monkeypatch.setattr(Renderer, "view", counting)
    return drawn


def ask(pdf: pikepdf.Pdf, tmp_path: Path) -> list[Any]:
    path = tmp_path / "many.pdf"
    pdf.save(path)
    with pikepdf.open(path) as opened:
        return questions._field_questions(opened, Context(path, Options(pictures=True)))[0]


def test_a_field_on_many_pages_draws_only_a_few(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = drawn_pages(monkeypatch)
    (q,) = ask(on_every_page(12, ["header"]), tmp_path)
    assert drawn == [0, 1, 2]
    assert q.png is not None and q.suggestion == "Name" and len(q.pages) == 12


def test_beyond_the_page_limit_a_field_is_asked_without_a_picture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(questions, "MAX_FIELD_PAGES", 2)
    drawn = drawn_pages(monkeypatch)
    asked = ask(on_every_page(4, ["a", "b", "c", "d"]), tmp_path)
    assert drawn == [0, 1]
    assert [q.png is not None for q in asked] == [True, True, False, False]
    assert asked[3].missing == "Picture left out to keep this page small."

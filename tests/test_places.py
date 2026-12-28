"""Where a held form field is read: the question, the answer and what ``fix`` does with it."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import StructDoc, tagged_at
from forms import Form
from pikepdf import Array, Dictionary, Name, String
from test_fix_form_struct import (
    assert_entries_agree,
    caption_doc,
    helvetica_end,
    line,
    paragraphs,
    shape,
    widget,
    wrapped,
)
from test_fix_verapdf import failed_rules
from test_review import entry, invoke, no_vera, write_answers  # noqa: F401

from pdfremedy import answers, engine
from pdfremedy.core.model import Context, FileAnswers, Options, PlaceAnswer
from pdfremedy.fixes.answers import AnswersPass, Outcome
from pdfremedy.fixes.form_struct import FormStructPass
from pdfremedy.questions import CollectPass, PlaceQuestion, Questions

# text on either side of the field, one above and one below: either could be its caption
TWO = line(0, 40, "Name") + tagged_at(1, 40, 666, "Date")
FIELD = (40.0, 300.0, 678.0)
# nothing near the two fields of one line
FAR = tagged_at(0, 40, 760, "Heading") + tagged_at(1, 40, 500, "Footer")
PAIR = [(100.0, 150.0, 640.0), (300.0, 350.0, 640.0)]


def ambiguous() -> StructDoc:
    return caption_doc(TWO, [0, 1], FIELD)


def run(path: Path, *places: PlaceAnswer) -> tuple[pikepdf.Pdf, Context, Any]:
    """``form-struct`` alone, with these answers."""
    given = FileAnswers(places=places)
    ctx = Context(path, Options(answers=given if places else None, pictures=False))
    pdf = pikepdf.open(path)
    result = FormStructPass().apply(pdf, ctx)
    return pdf, ctx, result


def ask(path: Path) -> tuple[PlaceQuestion, ...]:
    pdf, ctx, _ = run(path)
    data = CollectPass().apply(pdf, ctx).data
    assert isinstance(data, Questions)
    return data.places


def saved(doc: StructDoc, tmp_path: Path) -> Path:
    return doc.save(tmp_path / "in.pdf")


def parsed(places: Any) -> FileAnswers:
    file = {"sha256": "a" * 64, "name": "x", "places": places}
    data = json.dumps({"schema_version": 1, "files": [file]}).encode()
    return answers.parse(data).by_sha["a" * 64]


def test_places_are_read() -> None:
    assert parsed([{"id": "b" * 64, "after": 0}]).places == (PlaceAnswer("b" * 64, 0),)


@pytest.mark.parametrize(
    "places",
    [
        {},
        [{"id": "b" * 64}],
        [{"after": 1}],
        [{"id": "b" * 64, "after": -1}],
        [{"id": "b" * 64, "after": True}],
        [{"id": "b" * 64, "after": 1.0}],
        [{"id": "b" * 64, "after": "1"}],
        [{"id": "b" * 64, "after": 100_001}],
        [{"id": "B" * 64, "after": 1}],
        [{"id": "b" * 64, "after": 1, "page": 1}],
        [{"id": "b" * 64, "after": 1}] * 2,
        [{"id": f"{i:064x}", "after": 1} for i in range(1001)],
    ],
)
def test_bad_places_are_refused(places: Any) -> None:
    with pytest.raises(answers.AnswersError):
        parsed(places)


def test_an_ambiguous_caption_is_asked_in_reading_order(tmp_path: Path) -> None:
    (q,) = ask(saved(ambiguous(), tmp_path))
    assert q.page == 1 and q.kind == "Text box"
    assert q.choices == ((0, "Name"), (1, "Date"))


def test_the_same_text_twice_says_where_it_is(tmp_path: Path) -> None:
    content = line(0, 40, "Date") + tagged_at(1, 40, 666, "Date")
    (q,) = ask(saved(caption_doc(content, [0, 1], FIELD), tmp_path))
    assert [t for _, t in q.choices] == ["Date (above the field)", "Date (below the field)"]


def test_a_clear_field_is_not_asked(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Name"), [0])
    widget(doc, [70, 695, 200, 712])
    assert ask(saved(doc, tmp_path)) == ()


def test_a_field_that_cannot_be_placed_is_not_asked(tmp_path: Path) -> None:
    doc = StructDoc(line(0, 40, "Name") + "BT /F1 10 Tf 100 640 Td (loose) Tj ET", [0])
    widget(doc, [95, 635, 140, 652])  # over untagged text
    pdf, ctx, result = run(saved(doc, tmp_path))
    assert "not tagged" in result.pending[0].message
    assert CollectPass().apply(pdf, ctx).data.places == ()  # pyright: ignore[reportAttributeAccessIssue]


def test_text_that_cannot_take_a_form_is_not_offered(tmp_path: Path) -> None:
    doc = ambiguous()
    doc.elems[0].ActualText = String("Name")
    (q,) = ask(saved(doc, tmp_path))
    assert q.choices == ((1, "Date"),)
    doc.elems[1].ActualText = String("Date")
    assert ask(saved(doc, tmp_path)) == ()


def test_no_forms_no_questions(tmp_path: Path) -> None:
    assert ask(saved(StructDoc(line(0, 40, "Name"), [0]), tmp_path)) == ()


def test_the_field_is_read_after_the_chosen_text(tmp_path: Path) -> None:
    src = saved(ambiguous(), tmp_path)
    (q,) = ask(src)
    pdf, ctx, result = run(src, PlaceAnswer(q.id, 1))
    assert [c.message for c in result.changes] == [
        "Added 1 form field(s) to the structure tree, beside their text on the page."
    ]
    assert not result.pending
    assert paragraphs(pdf) == [["P", 0], ["P", 1, ["Form", "@field0"]]]
    assert_entries_agree(pdf)
    outcome = AnswersPass().apply(pdf, ctx).data
    assert isinstance(outcome, Outcome) and outcome.all_applied
    out = tmp_path / "out.pdf"
    pdf.save(out)
    again, _, second = run(out, PlaceAnswer(q.id, 1))
    assert not second.changes and paragraphs(again) == paragraphs(pdf)


@pytest.mark.parametrize("wrong", ["mcid", "field"])
def test_an_answer_that_does_not_fit_is_reported(tmp_path: Path, wrong: str) -> None:
    src = saved(ambiguous(), tmp_path)
    (q,) = ask(src)
    answer = PlaceAnswer(q.id, 57) if wrong == "mcid" else PlaceAnswer("0" * 64, 1)
    pdf, ctx, result = run(src, answer)
    assert not result.changes
    if wrong == "mcid":
        assert "could not be applied" in result.pending[0].message
    done = AnswersPass().apply(pdf, ctx)
    assert isinstance(done.data, Outcome) and not done.data.all_applied
    assert any("where a form field is read" in n.message for n in done.pending)


def test_a_person_wins_over_the_order_of_a_line(tmp_path: Path) -> None:
    src = saved(caption_doc(FAR, [0, 1], *PAIR), tmp_path)
    left, right = ask(src)
    # backwards on purpose: the left field after the last text
    pdf, _, result = run(src, PlaceAnswer(left.id, 1), PlaceAnswer(right.id, 0))
    assert not result.pending
    assert paragraphs(pdf) == [["P", 0, ["Form", "@field1"]], ["P", 1, ["Form", "@field0"]]]


def test_two_fields_after_one_text_go_left_to_right(tmp_path: Path) -> None:
    src = saved(caption_doc(FAR, [0, 1], *PAIR), tmp_path)
    left, right = ask(src)
    pdf, _, _ = run(src, PlaceAnswer(right.id, 0), PlaceAnswer(left.id, 0))
    assert paragraphs(pdf)[0] == ["P", 0, ["Form", "@field0"], ["Form", "@field1"]]


def test_the_numbers_offered_are_those_after_a_cut(tmp_path: Path) -> None:
    x0 = helvetica_end("Name ")
    content = wrapped("(Name ____ Date) Tj") + "\n" + tagged_at(1, 40, 500, "Footer")
    doc = StructDoc(content, [0, 1])
    widget(doc, [x0, 695, x0 + 20, 712])  # inside the line: the line is cut
    widget(doc, [300, 600, 350, 612])  # nothing near it: asked
    src = saved(doc, tmp_path)
    (q,) = ask(src)
    assert (2, "Date") in q.choices
    pdf, _, result = run(src, PlaceAnswer(q.id, 2))
    assert not result.pending
    assert shape(pdf.Root.StructTreeRoot.K[0].K[0]) == [
        "P",
        0,
        ["Form", "@field0"],
        2,
        ["Form", "@field1"],
    ]
    assert_entries_agree(pdf)


def test_each_button_of_a_group_has_its_own_question(tmp_path: Path) -> None:
    doc = StructDoc(FAR, [0, 1])
    parent = doc.pdf.make_indirect(Dictionary(T=String("pay"), FT=Name.Btn, Kids=Array()))
    for x in (100, 300):
        annot = doc.pdf.make_indirect(
            Dictionary(
                Type=Name.Annot,
                Subtype=Name.Widget,
                Parent=parent,
                Rect=Array([x, 640, x + 12, 652]),
            )
        )
        parent.Kids.append(annot)
    doc.page.obj.Annots = Array(list(parent.Kids))
    doc.pdf.Root.AcroForm = Dictionary(Fields=Array([parent]))
    asked = ask(saved(doc, tmp_path))
    assert len(asked) == 2 and asked[0].id != asked[1].id


def review(src: Path, tmp_path: Path, *extra: Any) -> str:
    out = tmp_path / "review.html"
    invoke("review", src, "-o", out, "--force", *extra)
    return out.read_text(encoding="utf-8")


def test_review_answers_fix(tmp_path: Path) -> None:
    src = saved(ambiguous(), tmp_path)
    page = review(src, tmp_path)
    assert page.count('data-type="place"') == 1
    assert "Which text comes just before this field" in page and "I do not know" in page
    assert re.findall(r'type="radio" name="f1-w1" value="(\d*)"', page) == ["0", "1", ""]
    assert " checked" not in page.split('data-type="place"')[1].split("</fieldset>")[0]
    found = re.search(r'data-type="place" data-id="([0-9a-f]{64})"', page)
    assert found is not None
    places = [{"id": found[1], "after": 1}]
    file = write_answers(tmp_path / "answers.json", entry(src, places=places))
    second = review(src, tmp_path, "--answers", file)
    assert 'value="1" checked' in second
    out = tmp_path / "out.pdf"
    result = invoke("fix", src, "-o", out, "--answers", file)
    assert "not applied" not in result.output, result.output
    with pikepdf.open(out) as pdf:
        assert paragraphs(pdf)[1] == ["P", 1, ["Form", "@field0"]]


def test_the_app_is_told_there_is_something_to_answer(tmp_path: Path) -> None:
    pdf, ctx, _ = run(saved(ambiguous(), tmp_path))
    asked = engine.AskPass().apply(pdf, ctx).data
    assert isinstance(asked, Questions) and len(asked.places) == 1


@pytest.mark.verapdf
def test_an_answer_satisfies_the_form_rule(tmp_path: Path) -> None:
    form = Form()
    form.page.obj.StructParents = 1
    form.page.obj.Contents = form.pdf.make_stream(
        (line(0, 40, "Name") + tagged_at(1, 40, 666, "Date")).encode("latin-1")
    )
    owners: list[Any] = []
    for mcid in (0, 1):
        elem = form.pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name.P, P=form.doc, Pg=form.page.obj, K=mcid)
        )
        form.doc.K.append(elem)
        owners.append(elem)
    form.field("Text1", (40, 678, 300, 690), TU=String("Name"))
    form.doc.K = Array(list(form.doc.K)[:2])  # the field is not in the tree yet
    del form.page.obj.Annots[0]["/StructParent"]
    form.root.ParentTree.Nums = Array([1, Array(owners)])
    form.root.ParentTreeNextKey = 2
    src = tmp_path / "form.pdf"
    form.pdf.save(src)
    assert "7.18.4-1" in failed_rules(src)
    (q,) = ask(src)
    file = write_answers(tmp_path / "a.json", entry(src, places=[{"id": q.id, "after": 1}]))
    out = tmp_path / "out.pdf"
    invoke("fix", src, "-o", out, "--answers", file)
    after = failed_rules(out)
    assert "7.18.4-1" not in after and after <= failed_rules(src)

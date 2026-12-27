"""The field-names pass and the answers about form fields."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from forms import Form
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY, _fields

RECT = (100, 600, 300, 620)
LOW = (100, 500, 300, 520)


def run(form: Form, tmp_path: Path) -> tuple[Any, Path]:
    form.pdf.save(tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    result = run_pipeline([REGISTRY["field-names"]()], tmp_path / "in.pdf", out)
    return result.results["field-names"], out


def tu(path: Path) -> list[str | None]:
    with pikepdf.open(path) as pdf:
        return [
            None if "/TU" not in f.holder else str(f.holder.TU) for f in _fields.find_fields(pdf)
        ]


def test_the_text_of_a_pure_widget_goes_to_its_field(tmp_path: Path) -> None:
    form = Form()
    _, (kid,) = form.parent("first", [RECT])
    kid.TU = String("First name")
    result, out = run(form, tmp_path)
    assert result.changes and not result.pending
    assert tu(out) == ["First name"]
    with pikepdf.open(out) as pdf:
        assert str(pdf.pages[0].Annots[0].TU) == "First name"  # the widget keeps it
    again = run_pipeline([REGISTRY["field-names"]()], out, tmp_path / "again.pdf")
    assert not again.changed


def test_widgets_that_agree_name_the_field_once(tmp_path: Path) -> None:
    form = Form()
    _, (one, _) = form.parent("date", [RECT, LOW])
    one.TU = String("Date")
    result, out = run(form, tmp_path)
    assert result.changes and tu(out) == ["Date"]


def test_buttons_with_their_own_texts_describe_their_form_elements(tmp_path: Path) -> None:
    form = Form()
    _, (yes, no) = form.parent("pay", [RECT, LOW], FT=Name.Btn, Ff=1 << 15)
    yes.TU, no.TU = String("Pay by card"), String("Pay by check")
    result, out = run(form, tmp_path)
    assert result.changes and not result.pending and tu(out) == [None]
    with pikepdf.open(out) as pdf:
        alts = [str(e.Alt) for e in pdf.Root.StructTreeRoot.K.K]
    assert alts == ["Pay by card", "Pay by check"]
    assert not run_pipeline([REGISTRY["field-names"]()], out, tmp_path / "again.pdf").changed


@pytest.mark.parametrize("spoil", ["no text", "shared element", "has alt", "not a Form"])
def test_different_texts_are_held_unless_every_button_can_be_described(
    tmp_path: Path, spoil: str
) -> None:
    form = Form()
    _, (yes, no) = form.parent("pay", [RECT, LOW], FT=Name.Btn, Ff=1 << 15)
    yes.TU, no.TU = String("Pay by card"), String("Pay by check")
    second = form.doc.K[1]
    if spoil == "no text":
        _, (third,) = form.parent("x", [(10, 10, 20, 20)])
        third.Parent = yes.Parent
        yes.Parent.Kids.append(third)
    elif spoil == "shared element":
        second.K = Array([second.K, form.doc.K[0].K])
    elif spoil == "has alt":
        second.Alt = String("")
    else:
        second.S = Name.P
    result, out = run(form, tmp_path)
    assert not result.changes and result.pending
    with pikepdf.open(out) if out.exists() else pikepdf.open(tmp_path / "in.pdf") as pdf:
        assert "/Alt" not in pdf.Root.StructTreeRoot.K.K[0]


def test_blank_or_no_text_is_reported_per_page(tmp_path: Path) -> None:
    form = Form()
    form.field("a", RECT)
    form.parent("b", [LOW])[1][0].TU = String("  ")
    result, _ = run(form, tmp_path)
    assert [(n.message, n.page) for n in result.pending] == [
        ("2 form field(s) have no description.", 1)
    ]


def test_nothing_is_moved_without_a_language(tmp_path: Path) -> None:
    form = Form(lang=None)
    form.parent("a", [RECT])[1][0].TU = String("First name")
    result, _ = run(form, tmp_path)
    assert not result.changes and "language" in result.pending[0].message


def test_hidden_offpage_and_unfielded_widgets_are_left_alone(tmp_path: Path) -> None:
    form = Form()
    form.field("hidden", RECT).F = 2
    form.field("outside", (700, 600, 800, 620))
    form.widget(LOW)  # neither /T nor /Parent: not a field
    result, _ = run(form, tmp_path)
    assert not result.changes and not result.pending


def test_odd_and_hostile_values_do_not_crash(tmp_path: Path) -> None:
    form = Form()
    a, (kid,) = form.parent("loop", [RECT])
    a.Parent = a
    a.TU = 7
    kid.TU = Array([1])
    odd: list[Any] = [
        5,
        Dictionary(Subtype=Name.Widget, T=3, Rect=String("x")),
        kid,
        Dictionary(Subtype=Name.Widget, Parent=9),
    ]
    for item in odd:
        form.page.obj.Annots.append(item)
    result, _ = run(form, tmp_path)
    assert result.pending


def test_fingerprints_differ_for_alike_fields() -> None:
    form = Form()
    form.field("same", RECT)
    form.field("same", RECT)
    first, second = _fields.fingerprints(_fields.find_fields(form.pdf))
    assert first != second


@pytest.mark.parametrize(
    "texts", [("Yes", None), ("Yes", "Yes"), ("Choice of meal", None), (None, "No")]
)
def test_one_button_does_not_name_its_group(
    tmp_path: Path, texts: tuple[str | None, str | None]
) -> None:
    form = Form()
    _, kids = form.parent(
        "answer", [(40, 700, 52, 712), (100, 700, 112, 712)], FT=Name.Btn, Ff=1 << 15
    )
    for kid, text in zip(kids, texts, strict=True):
        if text:
            kid.TU = String(text)
    result, out = run(form, tmp_path)
    assert not result.changes and len(result.pending) == 1
    assert "have no description" in result.pending[0].message
    with pikepdf.open(out) as pdf:
        assert "/TU" not in pdf.pages[0].Annots[0].Parent


def test_a_text_that_every_button_shares_names_the_group(tmp_path: Path) -> None:
    form = Form()
    _, kids = form.parent("meal", [(40, 700, 52, 712), (100, 700, 112, 712)], FT=Name.Btn)
    for kid in kids:
        kid.TU = String("Choice of meal")
    result, out = run(form, tmp_path)
    assert result.changes and not result.pending
    with pikepdf.open(out) as pdf:
        assert str(pdf.pages[0].Annots[0].Parent.TU) == "Choice of meal"


def test_a_repeated_text_field_takes_the_text_that_one_widget_has(tmp_path: Path) -> None:
    form = Form()
    _, kids = form.parent("name", [(40, 700, 140, 712), (40, 600, 140, 612)])
    kids[0].TU = String("Name")
    result, _ = run(form, tmp_path)
    assert result.changes and not result.pending

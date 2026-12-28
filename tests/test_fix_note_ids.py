"""Identifiers for footnotes (7.9-1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.note_ids import NoteIdsPass


def doc(*notes: dict[str, Any], tag: str = "Note") -> tuple[pikepdf.Pdf, list[Any]]:
    pdf = new_pdf()
    page = add_page(pdf, "")
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    pdf.Root.StructTreeRoot = root
    para = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, P=root, Pg=page.obj))
    made = [
        pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name(f"/{tag}"), P=para, **extra))
        for extra in notes
    ]
    para.K = Array(made)
    root.K = para
    return pdf, made


def run(pdf: pikepdf.Pdf) -> PassResult:
    return NoteIdsPass().apply(pdf, Context(Path("x.pdf")))


def ids(pdf: pikepdf.Pdf) -> dict[str, Any]:
    return {str(k): v.objgen for k, v in pikepdf.NameTree(pdf.Root.StructTreeRoot.IDTree).items()}


def test_each_note_gets_its_own_identifier() -> None:
    pdf, notes = doc({}, {})
    result = run(pdf)
    assert result.changes and not result.pending
    assert [str(n.ID) for n in notes] == ["pdfremedy-note-1", "pdfremedy-note-2"]
    assert ids(pdf) == {str(n.ID): n.objgen for n in notes}
    assert run(pdf) == PassResult()


def test_a_type_that_the_role_map_calls_a_note() -> None:
    pdf, notes = doc({}, tag="Footnote")
    assert run(pdf) == PassResult()
    pdf.Root.StructTreeRoot.RoleMap = Dictionary(Footnote=Name.Note)
    assert run(pdf).changes and "/ID" in notes[0]


def test_identifiers_that_are_there_stay() -> None:
    pdf, notes = doc({"ID": String("pdfremedy-note-1")}, {}, {})
    tree = pikepdf.NameTree.new(pdf)
    tree["pdfremedy-note-2"] = notes[0]  # listed for something, whatever it is
    pdf.Root.StructTreeRoot.IDTree = tree.obj
    run(pdf)
    assert [str(n.ID) for n in notes] == [f"pdfremedy-note-{n}" for n in (1, 3, 4)]
    assert ids(pdf)["pdfremedy-note-2"] == notes[0].objgen


@pytest.mark.parametrize(
    "broken", [Dictionary(Kids=Array([7])), Dictionary(Names=Array([String("a")]))]
)
def test_a_damaged_list_is_left_alone(broken: Any) -> None:
    pdf, notes = doc({})
    pdf.Root.StructTreeRoot.IDTree = broken
    result = run(pdf)
    assert result.pending and not result.changes
    assert "/ID" not in notes[0]


def test_nothing_to_do_without_notes_or_tags() -> None:
    assert run(doc({}, tag="Span")[0]) == PassResult()
    assert run(new_pdf()) == PassResult()

"""On which pages the failed rules are."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf
from pikepdf import Array, Dictionary, Name

from pdfremedy import rules
from pdfremedy.core.model import Context, Options
from pdfremedy.fixes import where
from pdfremedy.fixes.where import WherePass
from pdfremedy.where import Places, asked, locate, places_of, sentence

ROOT = "root/document[0]/StructTreeRoot[0](19 0 obj PDStructTreeRoot)"
TABLE = f"{ROOT}/K[0](20 0 obj SEDocument Workbook)/K[1](61 0 obj SETable Table)"


def test_the_places_verapdf_gives() -> None:
    page = "root/document[0]/pages[2](535 0 obj PDPage)/annots[0](529 0 obj PDLinkAnnot)"
    assert places_of([page, TABLE], 2) == Places(frozenset({3}), frozenset({(61, 0)}))
    assert places_of([page], 5) == Places(frozenset({3}), more=True)


@pytest.mark.parametrize(
    "context",
    [
        "root",
        "root/document[0]/metadata[0](11 0 obj PDMetadata)/XMPPackage[0]",
        ROOT,
        f"{TABLE}/K[3](SETR TR)",  # an element with no number is not where its parent is
        None,
        7,
    ],
)
def test_a_check_with_no_place(context: object) -> None:
    assert places_of([context], 1) == Places(more=True)


@pytest.mark.parametrize(
    ("places", "said"),
    [
        ([], ""),
        ([Places(more=True)], ""),
        ([Places(frozenset({4}))], "Where: page 4."),
        ([Places(frozenset({4})), Places(frozenset({2}))], "Where: pages 2 and 4."),
        ([Places(frozenset({3, 1, 7}))], "Where: pages 1, 3 and 7."),
        ([Places(frozenset({4}), more=True)], "Where: pages 4 and others."),
        ([Places(frozenset({4})), None], "Where: pages 4 and others."),
        ([Places(frozenset(range(1, 9)))], "Where: pages 1, 2, 3, 4, 5 and 3 more."),
        ([Places(frozenset(range(1, 9)), more=True)], "Where: pages 1, 2, 3, 4, 5 and others."),
    ],
)
def test_the_sentence(places: list[Places | None], said: str) -> None:
    assert sentence(places) == said


def test_two_rules_with_the_same_words_are_one_problem() -> None:
    places = {"7.2-42": Places(frozenset({1})), "7.2-43": Places(frozenset({6}))}
    said = rules.explain({"7.2-42": 1, "7.2-43": 1}, {}, places)
    assert said == [f"{rules.PLAIN['7.2-42']} Where: pages 1 and 6."]
    assert rules.explain({"7.2-42": 1}, {}) == [rules.PLAIN["7.2-42"]]


def _elements() -> tuple[pikepdf.Pdf, dict[str, Any]]:
    pdf = new_pdf()
    pages = [add_page(pdf, "").obj for _ in range(3)]
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    pdf.Root.StructTreeRoot = root

    def elem(tag: str, parent: Any, **extra: Any) -> Any:
        return pdf.make_indirect(Dictionary(S=Name(f"/{tag}"), P=parent, **extra))

    made = {"own": elem("P", root, Pg=pages[2])}
    made["table"] = elem("Table", root)
    row = elem("TR", made["table"])
    row.K = Array([elem("TD", row, Pg=pages[1], K=0), elem("TD", row, Pg=pages[2], K=0)])
    made["table"].K = row
    section = elem("Sect", root, Pg=pages[1])
    made["empty"] = elem("P", section)
    made["lost"] = elem("P", root)
    made["loop"] = elem("P", root)
    made["loop"].K = Array([made["loop"], 4])
    made["mcr"] = elem("P", root, Pg=pages[0], K=Dictionary(Type=Name.MCR, Pg=pages[2], MCID=0))
    return pdf, made


def test_the_page_of_an_element() -> None:
    pdf, made = _elements()
    wanted = (*(e.objgen for e in made.values()), (9999, 0))
    result = WherePass().apply(pdf, Context(Path("x"), Options(elements=wanted)))
    names = {e.objgen: name for name, e in made.items()}
    assert not result.changes and isinstance(result.data, dict)
    found = {names[og]: page for og, page in result.data.items()}
    assert found == {"own": 3, "table": 2, "empty": 2, "mcr": 3}


def test_what_cannot_be_found_is_said_to_be_more() -> None:
    found = {"a": Places(frozenset({1}), frozenset({(5, 0), (6, 0)})), "b": Places(frozenset({2}))}
    assert asked(found) == ((5, 0), (6, 0))
    known = locate(found, lambda _: {(5, 0): 4})
    assert known == {"a": Places(frozenset({1, 4}), more=True), "b": found["b"]}

    def fails(_: object) -> object:
        raise RuntimeError("stopped")

    assert locate(found, fails)["a"] == Places(frozenset({1}), more=True)
    assert locate({"b": found["b"]}, fails) == {"b": found["b"]}  # not even asked


def test_elements_that_share_their_kids_do_not_fill_the_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pdf = new_pdf()
    add_page(pdf, "")
    kids = pdf.make_indirect(Array())
    elems = [pdf.make_indirect(Dictionary(S=Name.P, K=kids)) for _ in range(50)]
    for elem in elems:
        kids.append(elem)
    monkeypatch.setattr(where, "MAX_ELEMENTS", 120)
    looked = 0
    kids_of = where.kids_of

    def counted(elem: Any) -> Any:
        nonlocal looked
        looked += 1
        return kids_of(elem)

    monkeypatch.setattr(where, "kids_of", counted)
    options = Options(elements=tuple(e.objgen for e in elems[:10]))
    assert WherePass().apply(pdf, Context(Path("x"), options)).data == {}
    assert looked <= 3 + 10

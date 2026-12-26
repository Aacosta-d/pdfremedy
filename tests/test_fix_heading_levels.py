"""The heading-levels pass."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save, tagged_at
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes import REGISTRY, _mcidtext
from pdfremedy.fixes.heading_levels import HeadingLevelsPass

PDF2 = "http://iso.org/pdf2/ssn"


def doc(
    tmp_path: Path,
    types: list[str],
    roles: dict[str, str] | None = None,
    text: str | None = "Heading",
) -> pikepdf.Pdf:
    """A saved and reopened file whose Document element holds elements of these types. Each
    shows ``text`` and its number on the page; with None it has no content."""
    pdf = new_pdf()
    shown = [] if text is None else [f"{text} {i}" for i in range(len(types))]
    page = add_page(
        pdf, "\n".join(tagged_at(i, 72, 700 - 20 * i, words) for i, words in enumerate(shown))
    )
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    top = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))
    kids: list[Any] = []
    for i, kind in enumerate(types):
        elem = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name(f"/{kind}"), P=top))
        if text is not None:
            elem.Pg = page.obj
            elem.K = i
        kids.append(elem)
    top.K = Array(kids)
    root.K = Array([top])
    if roles is not None:
        root.RoleMap = Dictionary({f"/{k}": Name(f"/{v}") for k, v in roles.items()})
    pdf.Root.StructTreeRoot = root
    return pikepdf.open(save(pdf, tmp_path / "in.pdf"))


def run(pdf: pikepdf.Pdf) -> PassResult:
    return HeadingLevelsPass().apply(pdf, Context(Path(pdf.filename)))


def top(pdf: pikepdf.Pdf) -> Any:
    return pdf.Root.StructTreeRoot.K[0]


def types(pdf: pikepdf.Pdf) -> list[str]:
    return [str(e.S)[1:] for e in top(pdf).K]


def role_map(pdf: pikepdf.Pdf) -> dict[str, str]:
    found = pdf.Root.StructTreeRoot.get("/RoleMap", {})
    return {str(k)[1:]: str(found[k])[1:] for k in found.keys()}  # noqa: SIM118


@pytest.mark.parametrize(
    ("before", "after", "pairs", "count"),
    [
        (["H2", "P", "H3", "H3"], ["H1", "P", "H2", "H2"], "H2 to H1, H3 to H2", 3),
        (["H1", "H3", "H1", "H3"], ["H1", "H2", "H1", "H2"], "H3 to H2", 2),
        (["H2", "H4", "H6", "H2"], ["H1", "H2", "H3", "H1"], "H2 to H1, H4 to H2, H6 to H3", 4),
        (["H4"], ["H1"], "H4 to H1", 1),
    ],
)
def test_closes_the_gaps(
    tmp_path: Path, before: list[str], after: list[str], pairs: str, count: int
) -> None:
    pdf = doc(tmp_path, before)
    res = run(pdf)
    assert types(pdf) == after
    assert [n.message for n in res.changes] == [
        f"Renumbered {count} heading(s) ({pairs}): the document skipped a level."
    ]
    assert not res.pending
    assert run(pdf) == PassResult()


def test_custom_types_change_in_the_role_map(tmp_path: Path) -> None:
    roles = {"Big": "H2", "Small": "Mid", "Mid": "H3", "Unused": "H5", "H2": "H2"}
    pdf = doc(tmp_path, ["Big", "Small", "H2"], roles)
    res = run(pdf)
    assert res.changed
    assert types(pdf) == ["Big", "Small", "H1"]
    assert role_map(pdf) == roles | {"Big": "H1", "Mid": "H2"}
    assert run(pdf) == PassResult()


def test_the_first_standard_type_of_a_chain_counts(tmp_path: Path) -> None:
    # Note2 leads to P before it could reach a heading, so it is not one
    pdf = doc(tmp_path, ["H2", "Note2"], {"Note2": "P", "P": "P"})
    assert run(pdf).changed
    assert types(pdf) == ["H1", "Note2"]


def test_headings_are_read_in_structure_order_at_any_depth(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["Sect", "H3"])
    sect = top(pdf).K[0]
    # one kid, no /Type
    sect.K = pdf.make_indirect(Dictionary(S=Name.H2, P=sect, Pg=sect.Pg, K=0))
    assert run(pdf).changed
    assert str(sect.K.S) == "/H1"
    assert types(pdf) == ["Sect", "H2"]


@pytest.mark.parametrize(
    "found",
    [
        [],
        ["P"],
        ["H1", "H2", "H3"],
        ["H1", "H2", "H4", "H3"],  # a skip, but every level is used
        ["H3", "H2"],  # closing the gap leaves H2 first
        ["H2", "H3", "H4", "H6", "H1"],  # the map leaves a failure further on
        ["H2", "H"],
        ["H2", "H7"],
        ["H2", "H0"],
    ],
)
def test_left_alone(tmp_path: Path, found: list[str]) -> None:
    pdf = doc(tmp_path, found)
    assert run(pdf) == PassResult()
    assert types(pdf) == found


@pytest.mark.parametrize(
    "roles",
    [
        {"H2": "H3"},  # a standard type mapped to another
        {"P": "H2"},
        {"Loop": "Pool", "Pool": "Loop"},
        {"Loop": "H"},
        {"Loop": "H7"},
    ],
)
def test_role_maps_left_alone(tmp_path: Path, roles: dict[str, str]) -> None:
    pdf = doc(tmp_path, ["H2", "Loop"], roles)
    assert run(pdf) == PassResult()
    assert types(pdf) == ["H2", "Loop"]
    assert role_map(pdf) == roles


def namespace(pdf: pikepdf.Pdf, uri: str, **extra: Any) -> Any:
    return pdf.make_indirect(Dictionary(Type=Name.Namespace, NS=String(uri), **extra))


def test_standard_namespaces_change_nothing_about_the_levels(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["H2", "H3"])
    ns = namespace(pdf, PDF2)
    pdf.Root.StructTreeRoot.Namespaces = Array([ns])
    top(pdf).K[0].NS = ns
    assert run(pdf).changed
    assert types(pdf) == ["H1", "H2"]


def _other_namespace(pdf: pikepdf.Pdf) -> None:
    pdf.Root.StructTreeRoot.Namespaces = Array([namespace(pdf, "urn:other")])


def _own_role_map(pdf: pikepdf.Pdf) -> None:
    ns = namespace(pdf, PDF2, RoleMapNS=Dictionary(H2=Name.P))
    pdf.Root.StructTreeRoot.Namespaces = Array([ns])


def _mapped_type_in_a_namespace(pdf: pikepdf.Pdf) -> None:
    pdf.Root.StructTreeRoot.RoleMap = Dictionary(Custom=Name.H3)
    top(pdf).K[1].S = Name.Custom
    top(pdf).K[1].NS = namespace(pdf, PDF2)


def _element_twice(pdf: pikepdf.Pdf) -> None:
    top(pdf).K.append(top(pdf).K[0])


def _nested_array(pdf: pikepdf.Pdf) -> None:
    top(pdf).K.append(Array([top(pdf).K[0]]))


def _cycle(pdf: pikepdf.Pdf) -> None:
    top(pdf).K[1].K = top(pdf)


def _strange_type(pdf: pikepdf.Pdf) -> None:
    top(pdf).K[0].Type = Name.Font


def _strange_kid(pdf: pikepdf.Pdf) -> None:
    top(pdf).K.append(String("text"))


def _role_map_not_a_dictionary(pdf: pikepdf.Pdf) -> None:
    pdf.Root.StructTreeRoot.RoleMap = Array()


def _name_that_is_not_text(pdf: pikepdf.Pdf) -> None:
    top(pdf).K[1].S = pikepdf.Object.parse(b"/#ff#fe")


@pytest.mark.parametrize(
    "damage",
    [
        _other_namespace,
        _own_role_map,
        _mapped_type_in_a_namespace,
        _element_twice,
        _nested_array,
        _cycle,
        _strange_type,
        _strange_kid,
        _role_map_not_a_dictionary,
        _name_that_is_not_text,
    ],
)
def test_damaged_or_unproven_trees_are_left_alone(
    tmp_path: Path, damage: Callable[[pikepdf.Pdf], None]
) -> None:
    pdf = doc(tmp_path, ["H2", "H3"])
    damage(pdf)
    assert run(pdf) == PassResult()
    assert str(top(pdf).K[0].S) == "/H2"


def test_too_large_a_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pdfremedy.fixes.heading_levels.MAX_TREE_NODES", 2)
    assert run(doc(tmp_path, ["H2", "H3"])) == PassResult()


def test_untagged(tmp_path: Path) -> None:
    pdf = new_pdf()
    pdf.add_blank_page()
    assert HeadingLevelsPass().apply(pdf, Context(tmp_path / "in.pdf")) == PassResult()


def test_direct_elements_are_saved(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["H2", "H3"])
    page = pdf.pages[0].obj
    top(pdf).K = Array([Dictionary(S=Name.H2, Pg=page, K=0), Dictionary(S=Name.H3, Pg=page, K=1)])
    assert run(pdf).changed
    path = save(pdf, tmp_path / "out.pdf")
    with pikepdf.open(path) as saved:
        assert types(saved) == ["H1", "H2"]


@pytest.mark.parametrize(
    "text",
    [
        "Fees",
        "3.2 Overview",
        "See www.example.edu",
        "Section1.Introduction",
    ],
)
def test_a_first_heading_with_words(tmp_path: Path, text: str) -> None:
    assert run(doc(tmp_path, ["H2", "H3"], text=text)).changed


@pytest.mark.parametrize(
    "text",
    [
        None,  # no content
        " ",
        "2026",
        "www.registrar.example.edu",
        "https://example.org/forms",
        "registrar.example.edu/forms",
        "someone@example.edu",
        "(www.example.edu)",
    ],
)
def test_a_first_heading_that_says_nothing(tmp_path: Path, text: str | None) -> None:
    # a number follows the text of each element, so an address alone needs its own page
    pdf = doc(tmp_path, ["H2", "H3"], text=text)
    if text is not None and text.strip():
        page = pdf.pages[0]
        page.obj.Contents = pdf.make_stream(
            "\n".join([tagged_at(0, 72, 700, text), tagged_at(1, 72, 650, "Later")]).encode(
                "latin-1"
            )
        )
        pdf = pikepdf.open(save(pdf, tmp_path / "address.pdf"))
    assert run(pdf) == PassResult()
    assert types(pdf) == ["H2", "H3"]


def _in_a_form(pdf: pikepdf.Pdf) -> None:
    elem = top(pdf).K[0]
    elem.K = Dictionary(Type=Name.MCR, MCID=0, Stm=pdf.make_stream(b""))


def _no_page(pdf: pikepdf.Pdf) -> None:
    del top(pdf).K[0].Pg


def _page_not_in_the_document(pdf: pikepdf.Pdf) -> None:
    top(pdf).K[0].Pg = pdf.make_indirect(Dictionary(Type=Name.Page))


@pytest.mark.parametrize("damage", [_in_a_form, _no_page, _page_not_in_the_document])
def test_text_that_cannot_be_proven(tmp_path: Path, damage: Callable[[pikepdf.Pdf], None]) -> None:
    pdf = doc(tmp_path, ["H2", "H3"])
    damage(pdf)
    assert run(pdf) == PassResult()


def test_a_page_over_its_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "pdfremedy.fixes._bounds.Bounds.problem", lambda self, pages=None: "too much"
    )
    assert run(doc(tmp_path, ["H2", "H3"])) == PassResult()


def test_a_link_in_the_first_heading(tmp_path: Path) -> None:
    pdf = doc(tmp_path, ["H2", "H3"])
    elem = top(pdf).K[0]
    elem.K = Array([0, Dictionary(Type=Name.OBJR, Obj=Dictionary())])
    assert run(pdf).changed


def test_only_the_first_page_of_the_heading_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = new_pdf()
    pages = [add_page(pdf, tagged_at(0, 72, 700, f"Heading {i}")) for i in range(20)]
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    marks = [Dictionary(Type=Name.MCR, Pg=page.obj, MCID=0) for page in reversed(pages)]
    root.K = Array([pdf.make_indirect(Dictionary(S=Name.H2, P=root, K=Array(marks)))])
    pdf.Root.StructTreeRoot = root
    asked: list[list[int]] = []
    extract = _mcidtext.extract

    def spy(path: Path, wanted: dict[int, int]) -> dict[int, _mcidtext.PageGlyphs]:
        asked.append(list(wanted))
        return extract(path, wanted)

    monkeypatch.setattr(_mcidtext, "extract", spy)
    assert run(pikepdf.open(save(pdf, tmp_path / "in.pdf"))).changed
    assert asked == [[0]]


def test_runs_before_the_title_pass() -> None:
    assert list(REGISTRY).index("heading-levels") < list(REGISTRY).index("title")

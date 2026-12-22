"""tag-basic: what is written, and when it writes nothing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import (
    EN,
    add_page,
    esc,
    new_pdf,
    operators,
    paragraph,
    render,
    save,
    tagged_pdf,
    text_at,
    text_ops,
)
from pdfminer.high_level import extract_text
from pikepdf import Array, Dictionary, Name, String

from bench.structure import inspect_pdf
from pdfremedy.core.model import Options
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.needs_pdftoppm


def column(top: float, lines: int = 4) -> str:
    return text_ops(paragraph(EN, 1200)[:lines], top=top) + "\n"


def build(
    tmp_path: Path, pages: list[str], *, lang: str | None = "en", name: str = "in.pdf"
) -> Path:
    pdf = new_pdf()
    for content in pages:
        add_page(pdf, content)
    if lang is not None:
        pdf.Root.Lang = String(lang)
    return save(pdf, tmp_path / name)


def tag(src: Path, out: Path) -> PipelineResult:
    return run_pipeline([REGISTRY["tag-basic"]()], src, out, options=Options())


def tree_of(path: Path) -> tuple[list[Any], Any]:
    """Document kids as (tag, page index, mcids) and the open file for more checks."""
    pdf = pikepdf.open(path)
    pages = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
    doc = pdf.Root.StructTreeRoot.K[0]
    got: list[Any] = []
    for el in doc.K:
        k = el.K
        mcids = list(k) if isinstance(k, pikepdf.Array) else [int(k)]
        got.append((str(el.S), pages[el.Pg.objgen], [int(m) for m in mcids]))
    return got, pdf


def shape(el: Any) -> Any:
    """An element as (tag, mcids) when it holds content, else (tag, [shape of each kid])."""
    k = el.K
    if isinstance(k, pikepdf.Array) and len(k) and isinstance(k[0], pikepdf.Dictionary):
        return (str(el.S), [shape(kid) for kid in k])
    return (str(el.S), [int(m) for m in k] if isinstance(k, pikepdf.Array) else [int(k)])


def outline(path: Path) -> list[Any]:
    """The whole structure as nested (tag, mcids or kids)."""
    with pikepdf.open(path) as pdf:
        return [shape(el) for el in pdf.Root.StructTreeRoot.K[0].K]


def mcids_on_page(path: Path, page: int) -> list[int]:
    return [
        int(a[1].split("MCID")[1].split(":")[1].split("\n")[0].strip())
        for name, a in operators(path, page)
        if name == "BDC" and "MCID" in a[1]
    ]


def text_of(path: Path) -> str:
    return extract_text(str(path))


TWO_PAGES = [
    column(700) + column(500) + "0 0 1 rg 100 300 50 50 re f\n",
    column(700, 3) + column(500, 2),
]


def test_single_column_is_tagged_in_order(tmp_path: Path) -> None:
    src = build(tmp_path, TWO_PAGES)
    out = tmp_path / "out.pdf"
    res = tag(src, out)
    assert res.changed
    got, pdf = tree_of(out)
    with pdf:
        assert [(t, p) for t, p, _ in got] == [
            ("/P", 0),
            ("/P", 0),
            ("/Figure", 0),
            ("/P", 1),
            ("/P", 1),
        ]
        for page in (0, 1):
            ids = mcids_on_page(out, page)
            assert ids == list(range(len(ids)))
            assert sorted(m for _, p, ms in got if p == page for m in ms) == ids
        nums = pdf.Root.StructTreeRoot.ParentTree.Nums
        assert len(nums) == 4
        for key, page in ((0, 0), (1, 1)):
            assert int(pdf.pages[page].obj.StructParents) == key
            assert int(nums[2 * key]) == key
        assert str(pdf.Root.StructTreeRoot.ParentTreeNextKey) == "2"
        assert bool(pdf.Root.MarkInfo.Marked)
        for el in pdf.Root.StructTreeRoot.K[0].K:
            assert "/Alt" not in el
        for i, page in enumerate((0, 1)):
            arr = nums[2 * i + 1]
            mine = [
                el
                for el in pdf.Root.StructTreeRoot.K[0].K
                if el.Pg.objgen == pdf.pages[page].obj.objgen
            ]
            for n, owner in enumerate(arr):
                assert owner.objgen in {e.objgen for e in mine}, n
    pages, counts = inspect_pdf(out)
    assert pages == 2
    assert (counts.orphans, counts.dangling) == (0, 0)
    assert counts.tagged


def test_nothing_visible_changes(tmp_path: Path) -> None:
    src = build(tmp_path, TWO_PAGES)
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    assert render(out) == render(src)
    assert text_of(out) == text_of(src)


def test_the_original_instructions_are_untouched(tmp_path: Path) -> None:
    src = build(tmp_path, TWO_PAGES)
    out = tmp_path / "out.pdf"
    tag(src, out)
    for page in (0, 1):
        kept = [o for o in operators(out, page) if o[0] not in ("BDC", "BMC", "EMC")]
        assert kept == operators(src, page)


def test_a_refused_page_leaves_the_document_alone(tmp_path: Path) -> None:
    bottom_up = column(200) + column(640)
    src = build(tmp_path, [column(700), bottom_up])
    out = tmp_path / "out.pdf"
    res = tag(src, out)
    assert not res.changed
    assert out.read_bytes() == src.read_bytes()
    notes = res.results["tag-basic"].pending
    assert any(n.page == 2 and "jumps back" in n.message for n in notes)
    assert "1 of 2" in notes[0].message


def test_without_lang_nothing_changes(tmp_path: Path) -> None:
    src = build(tmp_path, TWO_PAGES, lang=None)
    out = tmp_path / "out.pdf"
    res = tag(src, out)
    assert not res.changed
    assert "/Lang" in res.results["tag-basic"].pending[0].message
    assert out.read_bytes() == src.read_bytes()


def test_a_tagged_document_is_left_alone(tmp_path: Path) -> None:
    pdf = tagged_pdf([text_ops(["Hello"], top=700)])
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    res = tag(src, tmp_path / "out.pdf")
    assert not res.changed
    assert res.results["tag-basic"].pending == ()


def test_a_page_that_repeats_is_refused(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, column(700))
    pdf.Root.Pages.Kids.append(pdf.pages[0].obj)
    pdf.Root.Pages.Count = 2
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    res = tag(src, tmp_path / "out.pdf")
    assert not res.changed
    assert res.results["tag-basic"].pending[0].message.startswith("Not tagged")


def test_second_run_changes_nothing_and_output_is_deterministic(tmp_path: Path) -> None:
    src = build(tmp_path, TWO_PAGES)
    a, b, c = tmp_path / "a.pdf", tmp_path / "b.pdf", tmp_path / "c.pdf"
    tag(src, a)
    tag(src, b)
    assert a.read_bytes() == b.read_bytes()
    assert not tag(a, c).changed


def test_a_list_label_drawn_after_its_item_comes_first_in_the_paragraph(tmp_path: Path) -> None:
    lines = ["The first item of the list reads like this", "The second item reads just the same"]
    body = "BT /F1 10 Tf 90 700 Td 60 TL\n"
    body += "".join(f"({esc(ln)}) Tj T*\n" for ln in lines) + "ET\n"
    labels = text_at(72, 700, "a.") + text_at(72, 640, "b.")
    src = build(tmp_path, [body + labels])
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    # the labels are drawn last, so they hold the highest MCIDs; each is the Lbl of its item
    assert outline(out) == [
        (
            "/L",
            [
                ("/LI", [("/Lbl", [2]), ("/LBody", [0])]),
                ("/LI", [("/Lbl", [3]), ("/LBody", [1])]),
            ],
        )
    ]
    assert render(out) == render(src)


def test_inline_image_and_forms_are_wrapped(tmp_path: Path) -> None:
    pdf = new_pdf()
    content = (
        column(700)
        + "q 40 0 0 40 100 300 cm BI /W 2 /H 2 /BPC 8 /CS /G ID \x00\x80\xc0\xff EI Q\n"
        + "/Fm1 Do\n/Fm2 Do\n"
    )
    page = add_page(pdf, content)
    plain = pdf.make_stream(b"0.5 g 300 300 40 40 re f")
    plain.Type, plain.Subtype, plain.BBox = Name.XObject, Name.Form, [0, 0, 612, 792]
    withtext = pdf.make_stream(b"BT /F1 12 Tf 72 100 Td (Footnote in a form) Tj ET")
    withtext.Type, withtext.Subtype, withtext.BBox = Name.XObject, Name.Form, [0, 0, 612, 792]
    withtext.Resources = Dictionary(Font=Dictionary(F1=page.Resources.Font.F1))
    page.Resources.XObject = Dictionary(Fm1=plain, Fm2=withtext)
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    ops = [o[0] for o in operators(out)]
    i = ops.index("BI")
    assert ops[i - 1] == "BDC" and ops[i + 1] == "EMC"
    for name in ("/Fm1", "/Fm2"):
        j = next(n for n, o in enumerate(operators(out)) if o[0] == "Do" and o[1] == (name,))
        assert ops[j - 1] == "BDC" and ops[j + 1] == "EMC"
    got, pdf2 = tree_of(out)
    pdf2.close()
    assert [t for t, _, _ in got] == ["/Figure", "/P", "/Figure", "/P"]
    assert render(out) == render(src)
    assert inspect_pdf(out)[1].orphans == 0


def test_a_clipped_drawing_is_not_cut(tmp_path: Path) -> None:
    drawing = "q 100 300 60 60 re W n 0 0 1 rg 90 290 100 100 re f Q\n"
    src = build(tmp_path, [column(700) + drawing + column(200, 2)])
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    names = [o[0] for o in operators(out)]
    building = {"m", "l", "c", "v", "y", "re", "h"}
    paint = {"f", "F", "f*", "B", "B*", "b", "b*", "S", "s", "n"}
    open_path = False
    for name in names:
        if name in building:
            open_path = True
        elif name in paint:
            open_path = False
        elif name in ("BDC", "BMC", "EMC"):
            assert not open_path
    assert render(out) == render(src)


def test_running_footer_is_an_artifact_and_untouched_text_stays(tmp_path: Path) -> None:
    pages = [column(700, 3) + text_at(300, 40, f"Page {n}") for n in range(1, 5)]
    src = build(tmp_path, pages)
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    got, pdf = tree_of(out)
    pdf.close()
    assert [t for t, _, _ in got] == ["/P"] * 4
    ops = operators(out, 0)
    assert any(n == "BDC" and a[0] == "/Artifact" and "Pagination" in a[1] for n, a in ops)
    assert inspect_pdf(out)[1].orphans == 0
    assert render(out) == render(src)


def test_annotations_are_counted_not_tagged(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, column(700))
    pdf.Root.Lang = String("en")
    page = pdf.pages[0]
    page.obj.Annots = Array(
        [
            pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Link,
                    Rect=[20, 140, 80, 160],
                    A=Dictionary(S=Name.URI, URI=String("https://example.com/")),
                )
            )
        ]
    )
    src = save(pdf, tmp_path / "in.pdf")
    res = tag(src, tmp_path / "out.pdf")
    assert res.changed
    assert any("1 annotation" in n.message for n in res.results["tag-basic"].pending)
    assert inspect_pdf(tmp_path / "out.pdf")[1].broken_annot_refs == 0


def test_a_figure_is_read_where_it_sits_not_where_it_is_drawn(tmp_path: Path) -> None:
    # the drawing at the top of the page is drawn last
    src = build(
        tmp_path, [column(600) + column(400) + "0 0 1 rg 100 740 50 40 re f\n"], name="fig.pdf"
    )
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    got, pdf = tree_of(out)
    pdf.close()
    assert [t for t, _, _ in got] == ["/Figure", "/P", "/P"]
    assert [m for _, _, m in got] == [[2], [0], [1]]
    assert render(out) == render(src)


def test_a_blank_text_operator_joins_the_block_before_it(tmp_path: Path) -> None:
    body = column(700) + "\nBT /F1 10 Tf 40 500 Td (   ) Tj ET\n" + column(400, 2)
    src = build(tmp_path, [body])
    out = tmp_path / "out.pdf"
    assert tag(src, out).changed
    ops = operators(out)
    names = [o[0] for o in ops]
    blank = next(i for i, o in enumerate(ops) if o[0] == "Tj" and o[1] == ("   ",))
    # inside a P sequence, not an artifact
    j = max(i for i in range(blank) if names[i] == "BDC")
    assert ops[j][1][0] == "/P"
    assert names[blank + 1] == "EMC"
    got, pdf = tree_of(out)
    pdf.close()
    assert [t for t, _, _ in got] == ["/P", "/P"]
    assert len(got[0][2]) == 2  # the paragraph and the blank piece
    assert render(out) == render(src)


def test_a_page_with_marked_content_is_refused(tmp_path: Path) -> None:
    body = "/OC /MC0 BDC\n" + column(700) + "EMC\n"
    src = build(tmp_path, [body])
    res = tag(src, tmp_path / "out.pdf")
    assert not res.changed
    assert any("optional content" in n.message for n in res.results["tag-basic"].pending)


def test_a_lossy_round_trip_is_detected() -> None:
    from pdfremedy.fixes import _tagwrite as tw

    pdf = pikepdf.new()
    a = list(pikepdf.parse_content_stream(pdf.make_stream(b"1 0 0 1 5 5 cm 0.1 g")))
    b = list(pikepdf.parse_content_stream(pdf.make_stream(b"1 0 0 1 5 6 cm 0.1 g")))
    assert tw.roundtrip_problem(a, a) is None
    assert tw.roundtrip_problem(a, b) is not None

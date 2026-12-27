"""artifacts-graphics: what is marked, what is left alone, and how the content is rewritten."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import (
    add_page,
    loose_run,
    new_pdf,
    operators,
    save,
    tag_pdf,
    tagged_pdf,
    tagged_run,
)
from pikepdf import Dictionary, Name

from pdfremedy.core.model import PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY
from pdfremedy.fixes.artifacts_graphics import ArtifactsGraphicsPass

LINE = "0 0 0 RG 1 w 50 600 m 550 600 l S"
THIN = "0.5 g 50 590 500 1 re f"
CELL = "0.9 g 40 680 200 30 re f"
CELL_TEXT = tagged_run("Cell", 50, 690)
BARS = "0 0 1 rg 100 100 30 80 re f 150 100 30 120 re f"
CURVE = "0 1 0 rg 300 300 m 320 340 340 340 360 300 c f"
LOOSE = loose_run("loose", 50, 400)


def make(tmp_path: Path, pages: list[str], *, tagged: bool = True, name: str = "in.pdf") -> Path:
    if tagged:
        pdf = tagged_pdf(pages, [[0]] * len(pages))
    else:
        pdf = new_pdf()
        for content in pages:
            add_page(pdf, content)
    return save(pdf, tmp_path / name)


def run(src: Path, out: Path | None = None) -> tuple[PassResult, Path]:
    out = out or src.with_name("out.pdf")
    res = run_pipeline([ArtifactsGraphicsPass()], src, out)
    return res.results["artifacts-graphics"], out


def artifacts(path: Path, page: int = 0) -> int:
    return sum(1 for op, args in operators(path, page) if op == "BMC" and args == ("/Artifact",))


def test_runs_after_the_other_content_passes() -> None:
    assert list(REGISTRY)[-2:] == ["artifacts-graphics", "fonts"]  # fonts changes no content


def test_untagged_document_is_untouched(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{LINE}\n{THIN}"], tagged=False)
    res, out = run(src)
    assert res == PassResult()
    assert out.read_bytes() == src.read_bytes()


def test_line_and_thin_rect_are_marked_and_merged(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{tagged_run('Hi', 50, 700)}\n{LINE}\n{THIN}"])
    res, out = run(src)
    assert [(n.message, n.page) for n in res.changes] == [
        ("Marked 2 decorative path(s) as artifacts.", 1)
    ]
    assert res.pending == ()
    assert artifacts(out) == 1  # both paths, only a color operator between them
    ops = [op for op, _ in operators(out)]
    i = ops.index("BMC", ops.index("EMC"))  # the second sequence is the artifact one
    # the sequence starts at the first construction operator, so RG and w stay outside it
    assert ops[i : i + 8] == ["BMC", "m", "l", "S", "g", "re", "f", "EMC"]


def test_rewrite_is_one_flate_stream(tmp_path: Path) -> None:
    src = make(tmp_path, [LINE])
    _, out = run(src)
    with pikepdf.open(out) as pdf:
        contents = pdf.pages[0].obj.Contents
        assert isinstance(contents, pikepdf.Stream)
        assert contents.get("/Filter") == Name.FlateDecode


def test_separate_sequences_when_something_sits_between(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{LINE}\n{tagged_run('Hi', 50, 700)}\n{THIN}"])
    res, out = run(src)
    assert res.changes[0].message == "Marked 2 decorative path(s) as artifacts."
    assert artifacts(out) == 2
    ops = [op for op, _ in operators(out)]
    assert ops.count("q") == ops.count("Q") == 0


def test_never_wraps_q_or_text(tmp_path: Path) -> None:
    src = make(tmp_path, [f"q {LINE} Q q {THIN} Q"])
    _, out = run(src)
    ops = [op for op, _ in operators(out)]
    assert artifacts(out) == 2
    depth_ok = True
    inside = False
    for op in ops:
        if op == "BMC":
            inside = True
        elif op == "EMC":
            inside = False
        elif inside and op in ("q", "Q", "BT", "ET", "Do", "BI", "BDC"):
            depth_ok = False
    assert depth_ok


def test_shaded_cell_behind_tagged_text(tmp_path: Path) -> None:
    pytest.importorskip("pdfminer")
    src = make(tmp_path, [f"{CELL}\n{CELL_TEXT}"])
    res, out = run(src)
    assert res.changes and artifacts(out) == 1
    assert res.pending == ()


def test_cell_behind_untagged_text_is_left_and_counted(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{CELL}\n{loose_run('Cell', 50, 690)}"])
    res, out = run(src)
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    assert "1 rectangle behind untagged text" in res.pending[-1].message
    assert "1 untagged text string" in res.pending[-1].message


def test_cell_with_a_mix_of_tagged_and_untagged_text_is_left(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{CELL}\n{CELL_TEXT}\n{loose_run('more', 120, 690)}"])
    res, _ = run(src)
    assert res.changes == ()


def _row(y: int, *empty: str, text: bool = True) -> str:
    """A shaded cell 200 pt wide with tagged text at height ``y``, and what follows it."""
    run_ = tagged_run("Cell", 50, y + 10) if text else ""
    return "\n".join(["q 0.9 g", f"40 {y} 200 30 re f", *empty, "Q", run_])


TWIN = _row(500, "240 500 40 30 re f")  # another row that ends at 280


@pytest.mark.parametrize(
    ("empty", "marked"),
    [
        ("240 680 40 30 re f", True),
        ("240 680 20 30 re f 260 680 20 30 re f", True),  # two empty cells
        ("240.05 680 40 30 re f", True),
        ("0.9 g 240 680 40 30 re f", True),
        ("240.5 680 39.5 30 re f", False),  # a gap
        ("240 680 40 29 re f", False),  # another height
        ("240 650 40 30 re f", False),  # another row
        ("240 680 60 30 re f", False),  # no other row ends there: a bar
        ("0.8 g 240 680 40 30 re f", False),  # another colour
        ("0.9 0.9 0.9 rg 240 680 40 30 re f", False),  # cannot tell that it is the same
        ("/GS0 gs 240 680 40 30 re f", False),  # maybe transparent
        ("240 680 40 30 re B", False),  # outlined: a box to fill in
        ("0.8 g 240 680 20 30 re f 0.9 g 260 680 20 30 re f", False),  # a break in the row
    ],
)
def test_empty_cells_of_a_shaded_row(tmp_path: Path, empty: str, marked: bool) -> None:
    pytest.importorskip("pdfminer")
    res, _ = run(make(tmp_path, [f"{_row(680, empty)}\n{TWIN}"]))
    assert ("Left untagged" in " ".join(n.message for n in res.pending)) != marked


def test_a_shaded_row_with_no_twin_is_left(tmp_path: Path) -> None:
    pytest.importorskip("pdfminer")
    res, _ = run(make(tmp_path, [_row(680, "240 680 40 30 re f")]))
    assert "1 rectangle with no text" in res.pending[-1].message


def test_labelled_bars_of_a_schedule_are_left(tmp_path: Path) -> None:
    pytest.importorskip("pdfminer")
    bars = [_row(680 - 50 * i, f"240 {680 - 50 * i} {40 + 30 * i} 30 re f") for i in range(3)]
    res, _ = run(make(tmp_path, ["\n".join(bars)]))
    assert "3 rectangles with no text" in res.pending[-1].message


@pytest.mark.parametrize(("states", "same"), [("/L gs", True), ("/A gs /L gs", False)])
def test_every_graphics_state_counts_for_the_colour(
    tmp_path: Path, states: str, same: bool
) -> None:
    """/L comes last in both, but what /A set before it stays."""
    pytest.importorskip("pdfminer")
    rows = [
        f"0.9 g q /L gs 40 {y} 200 30 re f Q q {states} 240 {y} 40 30 re f Q\n"
        + tagged_run("Cell", 50, y + 10)
        for y in (680, 500)
    ]
    res, _ = run(make(tmp_path, ["\n".join(rows)]))
    assert bool(res.pending) != same


def test_empty_cells_go_with_the_cell_that_has_text(tmp_path: Path) -> None:
    """Beside a graphic the cell with text is left alone, so the rest of its row is too."""
    pytest.importorskip("pdfminer")
    icon = "0 0 1 rg " + " ".join(f"{x} 712 8 8 re f" for x in (50, 60, 70, 80))
    row = _row(680, "240 680 40 30 re f")
    res, _ = run(make(tmp_path, [f"{row}\n{TWIN}\n{icon}"]))
    assert "5 rectangles with no text" in res.pending[-1].message


def test_an_empty_cell_beside_untagged_text_is_left(tmp_path: Path) -> None:
    pytest.importorskip("pdfminer")
    text = loose_run("Cell", 50, 690)
    assert run(make(tmp_path, [f"{CELL}\n240 680 40 30 re f\n{text}"]))[0].changes == ()


def test_bars_curves_and_loose_text_are_left_and_counted(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{BARS}\n{CURVE}\n{LOOSE}\n{tagged_run('Hi', 50, 700)}"])
    res, out = run(src)
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    (note,) = res.pending
    assert note.page is None
    assert note.message.startswith("Left untagged: 2 rectangles with no text, 1 curve")
    assert "1 untagged text string" in note.message
    assert "loose" not in note.message  # never document text


def test_second_run_finds_nothing(tmp_path: Path) -> None:
    src = make(tmp_path, [f"{LINE}\n{THIN}\n{CELL}\n{CELL_TEXT}\n{BARS}"])
    first, out1 = run(src, tmp_path / "o1.pdf")
    assert first.changes
    second, out2 = run(out1, tmp_path / "o2.pdf")
    assert second.changes == ()
    assert out2.read_bytes() == out1.read_bytes()
    assert second.pending == first.pending


def test_clip_and_unpainted_paths_are_not_content(tmp_path: Path) -> None:
    src = make(tmp_path, ["0 0 612 792 re W n 10 10 m 500 10 l n 0 0 100 1 re W n"])
    res, out = run(src)
    assert res == PassResult()
    assert out.read_bytes() == src.read_bytes()


def test_a_path_that_clips_and_paints_is_not_marked(tmp_path: Path) -> None:
    src = make(tmp_path, ["0 0 100 1 re W f"])
    res, _ = run(src)
    assert res.changes == ()


def test_multi_subpath_and_diagonal_and_thick_are_left(tmp_path: Path) -> None:
    content = "10 10 m 100 10 l 10 20 m 100 20 l S 10 10 m 300 300 l S 10 10 100 10 re f"
    res, _ = run(make(tmp_path, [content]))
    assert res.changes == ()
    assert "3 other paths" not in res.pending[-1].message  # one is a rectangle without text
    assert "2 other paths" in res.pending[-1].message


def test_four_segment_rectangle_counts_as_a_rectangle(tmp_path: Path) -> None:
    src = make(tmp_path, ["10 10 m 400 10 l 400 11 l 10 11 l h f"])
    res, out = run(src)
    assert res.changes and artifacts(out) == 1


def test_fill_and_stroke_thin_rect(tmp_path: Path) -> None:
    res, out = run(make(tmp_path, ["10 10 400 1 re B"]))
    assert res.changes and artifacts(out) == 1


def test_thickness_is_measured_after_the_matrix(tmp_path: Path) -> None:
    # 1 x 500 in user space, scaled by 4 across: 4 pt thick -> left alone
    thick = "q 4 0 0 1 0 0 cm 100 100 1 500 re f Q"
    # 100 x 1000 scaled by 0.001 across: thin
    thin = "q 0.001 0 0 1 0 0 cm 100000 100 100 500 re f Q"
    # a horizontal line turned 90 degrees stays thin; turned 45 degrees it is not
    turned = "q 0 1 -1 0 300 0 cm 0 0 m 400 0 l S Q"
    skew = "q 0.7071 0.7071 -0.7071 0.7071 300 0 cm 0 0 m 400 0 l S Q"
    res, out = run(make(tmp_path, [f"{thick} {thin} {turned} {skew}"]))
    assert res.changes[0].message == "Marked 2 decorative path(s) as artifacts."
    assert artifacts(out) == 2


def test_q_restores_the_matrix(tmp_path: Path) -> None:
    content = "q 10 0 0 10 0 0 cm Q 100 100 400 1 re f"
    res, _ = run(make(tmp_path, [content]))
    assert res.changes


def test_marked_content_and_forms_are_left_alone(tmp_path: Path) -> None:
    pdf = tagged_pdf([f"/P <</MCID 0>> BDC {LINE} EMC /Artifact BMC {THIN} EMC /Fm0 Do"])
    form = pdf.make_stream(
        f"{LINE} {BARS}".encode(),
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 612, 792],
    )
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=form)
    src = save(pdf, tmp_path / "in.pdf")
    res, out = run(src)
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    assert "3 items in forms" in res.pending[-1].message


def test_images_and_shadings_are_counted(tmp_path: Path) -> None:
    pdf = tagged_pdf(["BI /W 1 /H 1 /BPC 8 /CS /G ID \x00 EI /Sh0 sh " + THIN])
    pdf.pages[0].Resources.Shading = Dictionary(
        Sh0=Dictionary(ShadingType=2, ColorSpace=Name.DeviceGray, Coords=[0, 0, 1, 0])
    )
    res, _ = run(save(pdf, tmp_path / "in.pdf"))
    assert res.changes
    assert "1 image, 1 shading" in res.pending[-1].message


def test_shared_content_stream_changes_only_the_page_that_needs_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.fixes._bounds import Bounds

    real = Bounds.page_problem
    monkeypatch.setattr(
        Bounds, "page_problem", lambda self, i: "too big" if i == 1 else real(self, i)
    )
    pdf = tagged_pdf([LINE, LINE])
    pdf.pages[1].Contents = pdf.pages[0].obj.Contents  # one stream, two pages
    src = save(pdf, tmp_path / "in.pdf")
    res, out = run(src)
    assert [n.page for n in res.changes] == [1]
    assert artifacts(out, 0) == 1 and artifacts(out, 1) == 0
    assert operators(out, 1) == operators(src, 1)


def test_shared_content_stream_gives_each_page_its_own_new_stream(tmp_path: Path) -> None:
    pdf = tagged_pdf([LINE, LINE])
    pdf.pages[1].Contents = pdf.pages[0].obj.Contents
    res, out = run(save(pdf, tmp_path / "in.pdf"))
    assert [n.page for n in res.changes] == [1, 2]
    with pikepdf.open(out) as p:
        assert p.pages[0].obj.Contents.objgen != p.pages[1].obj.Contents.objgen


def test_content_in_several_streams_becomes_one(tmp_path: Path) -> None:
    pdf = tagged_pdf(["q"])
    pdf.pages[0].Contents = pikepdf.Array(
        [pdf.make_stream(b"q 1 w"), pdf.make_stream(b"10 10 m 500 10 l S"), pdf.make_stream(b"Q")]
    )
    res, out = run(save(pdf, tmp_path / "in.pdf"))
    assert res.changes
    with pikepdf.open(out) as p:
        assert isinstance(p.pages[0].obj.Contents, pikepdf.Stream)
    assert [op for op, _ in operators(out)] == ["q", "w", "BMC", "m", "l", "S", "EMC", "Q"]


def test_unbalanced_marked_content_leaves_the_page_alone(tmp_path: Path) -> None:
    src = make(tmp_path, [f"EMC {LINE}", f"/P <</MCID 0>> BDC {LINE}"])
    res, out = run(src)
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    assert {n.page for n in res.pending} == {1, 2}


def test_unparsable_page_is_left_and_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pikepdf.parse_content_stream

    def parse(page: pikepdf.Page, *a: object, **k: object) -> object:
        if page.index == 1:
            raise pikepdf.PdfError("broken")
        return real(page, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(pikepdf, "parse_content_stream", parse)
    pdf = tagged_pdf([LINE, LINE])
    res, out = run(save(pdf, tmp_path / "in.pdf"))
    assert [n.page for n in res.changes] == [1]
    assert artifacts(out, 0) == 1
    assert any(n.page == 2 for n in res.pending)


def test_page_over_the_bounds_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.fixes import _bounds

    monkeypatch.setattr(_bounds, "MAX_PAGE_BYTES", 10)
    src = make(tmp_path, [LINE])
    res, out = run(src)
    assert res.changes == ()
    assert out.read_bytes() == src.read_bytes()
    assert res.pending and res.pending[0].page == 1


def test_rotated_page_with_media_box_origin(tmp_path: Path) -> None:
    pytest.importorskip("pdfminer")
    pdf = tagged_pdf([f"{CELL}\n{CELL_TEXT}\n{BARS}", f"{CELL}\n{loose_run('Cell', 50, 690)}"])
    for page in pdf.pages:
        page.MediaBox = [20, 30, 632, 822]
        page.Rotate = 90
    res, out = run(save(pdf, tmp_path / "in.pdf"))
    assert [n.page for n in res.changes] == [1]
    assert artifacts(out, 0) == 1 and artifacts(out, 1) == 0


def test_text_in_a_form_inside_the_cell(tmp_path: Path) -> None:
    pdf = tagged_pdf([f"{CELL}\n/P <</MCID 0>> BDC /Fm0 Do EMC"])
    form = pdf.make_stream(
        b"BT /F1 12 Tf 50 690 Td (In form) Tj ET",
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 612, 792],
        Resources=pdf.pages[0].Resources,
    )
    pdf.pages[0].Resources.XObject = Dictionary(Fm0=form)
    res, out = run(save(pdf, tmp_path / "in.pdf"))
    assert res.changes and artifacts(out) == 1


def test_named_property_list_counts_as_tagged(tmp_path: Path) -> None:
    pdf = tagged_pdf(
        [f"{CELL}\n/P /MC0 BDC BT /F1 12 Tf 50 690 Td (Cell) Tj ET EMC"],
    )
    pdf.pages[0].Resources.Properties = Dictionary(MC0=Dictionary(MCID=0))
    res, _ = run(save(pdf, tmp_path / "in.pdf"))
    assert res.changes


def test_optional_content_is_not_tagged_text(tmp_path: Path) -> None:
    pdf = tagged_pdf([f"{CELL}\n/OC /MC0 BDC BT /F1 12 Tf 50 690 Td (Cell) Tj ET EMC"])
    pdf.pages[0].Resources.Properties = Dictionary(MC0=Dictionary(Type=Name.OCG))
    res, _ = run(save(pdf, tmp_path / "in.pdf"))
    assert res.changes == ()


def test_untagged_document_with_empty_tree_root_is_tagged(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, LINE)
    tag_pdf(pdf, [[]])
    res, _ = run(save(pdf, tmp_path / "in.pdf"))
    assert res.changes


def test_operator_budget_is_per_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # page 1 has more operators than one page may read; page 2 is still read and fixed
    import pdfremedy.fixes.artifacts_graphics as ag

    monkeypatch.setattr(ag, "MAX_OPERATORS", 30)
    heavy = "\n".join(["q Q"] * 40) + f"\n{LINE}"
    src = make(tmp_path, [heavy, LINE])
    res, out = run(src)
    assert [n.page for n in res.pending if "too much content" in n.message] == [1]
    assert artifacts(out, 0) == 0
    assert artifacts(out, 1) == 1


def test_document_budget_stops_later_pages(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # once the whole document has read its share, the remaining pages are left alone
    import pdfremedy.fixes.artifacts_graphics as ag

    monkeypatch.setattr(ag, "MAX_DOCUMENT_OPERATORS", 25)
    page = "\n".join(["q Q"] * 5) + f"\n{LINE}"  # 13 operators
    src = make(tmp_path, [page, page, page])
    res, out = run(src)
    assert [n.page for n in res.pending if "too much content" in n.message] == [2, 3]
    assert artifacts(out, 0) == 1
    assert artifacts(out, 1) == 0


def test_character_cap_per_document_stops_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # a page cut short by the document's cap still counts, and later pages are not read
    import pdfremedy.fixes._artifact_chars as ac

    pdf = new_pdf()
    for _ in range(3):
        add_page(pdf, loose_run("abcdefghij", 50, 700))
    src = save(pdf, tmp_path / "in.pdf")
    with pikepdf.open(src) as opened:
        ids = {i: opened.pages[i].obj.objgen[0] for i in range(3)}
    started: list[int] = []
    begin = ac._Recorder.begin_page  # pyright: ignore[reportPrivateUsage]

    def spy(self: Any, page: Any, ctm: Any) -> None:
        started.append(1)
        begin(self, page, ctm)

    monkeypatch.setattr(ac._Recorder, "begin_page", spy)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(ac, "MAX_CHARS_PER_DOCUMENT", 15)
    assert [i for i, _ in ac.iter_chars(src, ids)] == [0]
    assert len(started) == 2  # page 2 stopped at the cap; page 3 was never started
    monkeypatch.setattr(ac, "MAX_CHARS_PER_DOCUMENT", 1000)
    assert [i for i, _ in ac.iter_chars(src, ids)] == [0, 1, 2]


@pytest.mark.parametrize(
    "mark", ["/ClipSpan BMC", "/Span BMC", "/OC /oc BDC", "/Span <</Lang (en)>> BDC"]
)
def test_a_mark_with_no_mcid_that_says_nothing_is_not_there(tmp_path: Path, mark: str) -> None:
    src = make(tmp_path, [f"{tagged_run('Hi', 50, 700)}\n{mark} q {LINE} Q EMC"])
    res, out = run(src)
    assert [n.message for n in res.changes] == ["Marked 1 decorative path(s) as artifacts."]
    assert res.pending == ()
    assert artifacts(out) == 1
    again, _ = run(out, tmp_path / "twice.pdf")
    assert again == PassResult()


@pytest.mark.parametrize(
    "mark", ["/Figure BMC", "/Form BMC", "/Span <</Alt (chart)>> BDC", "/ADBE_FillSign BMC"]
)
def test_a_mark_that_says_it_is_content_is_reported(tmp_path: Path, mark: str) -> None:
    src = make(tmp_path, [f"{mark} /Span BMC {LINE} EMC EMC"])
    res, out = run(src)
    assert res.changes == ()
    assert "1 path in a Figure or Form mark that has no tag" in res.pending[0].message
    assert artifacts(out) == 0


def test_a_path_that_crosses_a_mark_is_left(tmp_path: Path) -> None:
    src = make(tmp_path, ["/ClipSpan BMC 0 0 m EMC 100 0 l S"])
    res, out = run(src)
    assert res.changes == () and res.pending
    assert artifacts(out) == 0

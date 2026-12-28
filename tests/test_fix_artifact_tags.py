"""Content that is marked as decoration and as real content at once."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, render, save, tagged_at
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes.artifact_tags import ArtifactTagsPass

LINE = "72 600 300 2 re f"
TEXT = "BT /F1 10 Tf 72 500 Td (Not a drawing) Tj ET"
SPACES = "BT /F1 10 Tf 72 500 Td (   ) Tj ET"


def doc(tmp_path: Path, content: str, *, kids: Any = 1, **extra: Any) -> pikepdf.Pdf:
    """A P with text (MCID 0) and an element ``Artifact`` with ``kids`` in a section. Forms
    ``Lines``, ``Words`` and ``Tagged`` and the image ``Im`` can be drawn."""
    pdf = new_pdf()
    page = add_page(pdf, f"{tagged_at(0, 72, 700, 'Real text', 'P')}\n{content}")
    fonts = page.obj.Resources.Font

    def form(data: str) -> Any:
        stream = pdf.make_stream(data.encode())
        stream.update(
            Dictionary(
                Type=Name.XObject,
                Subtype=Name.Form,
                BBox=[0, 0, 612, 792],
                Resources=Dictionary(Font=fonts),
            )
        )
        return stream

    image = pdf.make_stream(b"\x00")
    image.update(
        Dictionary(
            Subtype=Name.Image, Width=1, Height=1, BitsPerComponent=8, ColorSpace=Name.DeviceGray
        )
    )
    page.obj.Resources.XObject = Dictionary(
        Lines=form(LINE), Words=form(TEXT), Tagged=form(f"/P <</MCID 0>> BDC {LINE} EMC"), Im=image
    )
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    pdf.Root.StructTreeRoot = root

    def elem(tag: str, parent: Any, **more: Any) -> Any:
        return pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name(f"/{tag}"), P=parent, **more)
        )

    section = elem("Sect", root)
    para = elem("P", section, Pg=page.obj, K=0)
    decoration = elem("Artifact", section, Pg=page.obj, K=kids, **extra)
    section.K = Array([para, decoration])
    root.K = section
    slots = pdf.make_indirect(Array([para, decoration, decoration]))
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array([0, slots])))
    page.obj.StructParents = 0
    return pikepdf.open(save(pdf, tmp_path / "in.pdf"))


def run(pdf: pikepdf.Pdf) -> PassResult:
    return ArtifactTagsPass().apply(pdf, Context(Path(pdf.filename)))


def types(pdf: pikepdf.Pdf) -> list[str]:
    return [str(k.S) for k in pdf.Root.StructTreeRoot.K.K]


def marks(stream: Any) -> list[tuple[str, str]]:
    return [
        (str(i.operator), str(i.operands[0]))
        for i in pikepdf.parse_content_stream(stream)
        if str(i.operator) in ("BMC", "BDC")
    ]


@pytest.mark.parametrize(
    "content",
    [
        f"/Artifact <</MCID 1>> BDC {LINE} EMC",
        f"/Figure <</MCID 1>> BDC {LINE} EMC",
        "/Figure <</MCID 1>> BDC /Lines Do /Im Do EMC",
        f"/Artifact <</MCID 1>> BDC {SPACES} EMC",
        f"/Span <</Lang (en)>> BDC /Artifact <</MCID 1>> BDC {LINE} EMC EMC",
    ],
)
def test_decoration_becomes_an_artifact(tmp_path: Path, content: str) -> None:
    pdf = doc(tmp_path, content)
    result = run(pdf)
    assert result.changes and not result.pending
    assert types(pdf) == ["/P"]
    assert pdf.Root.StructTreeRoot.ParentTree.Nums[1][1] is None
    found = marks(pdf.pages[0])
    assert found[0] == ("BDC", "/P") and found[-1] == ("BMC", "/Artifact")
    pdf.save(tmp_path / "out.pdf")
    if shutil.which("pdftoppm"):  # the Windows CI has none
        assert render(tmp_path / "out.pdf") == render(tmp_path / "in.pdf")
    assert run(pdf) == PassResult()


def test_all_the_pieces_with_the_same_number_change(tmp_path: Path) -> None:
    piece = f"/Artifact <</MCID 1>> BDC {LINE} EMC"
    pdf = doc(tmp_path, f"{piece} {piece}")
    assert run(pdf).changes
    assert marks(pdf.pages[0])[1:] == [("BMC", "/Artifact")] * 2


def test_an_element_with_content_the_page_does_not_have(tmp_path: Path) -> None:
    pdf = doc(tmp_path, LINE)
    assert run(pdf).changes and types(pdf) == ["/P"]


@pytest.mark.parametrize(
    ("content", "extra", "why"),
    [
        (f"/Artifact <</MCID 1>> BDC {TEXT} EMC", {}, "holds text"),
        (f"/Artifact <</MCID 1>> BDC {LINE} {TEXT} {SPACES} EMC", {}, "holds text"),
        ("/Artifact <</MCID 1>> BDC /Words Do EMC", {}, "may hold text"),
        ("/Artifact <</MCID 1>> BDC /Tagged Do EMC", {}, "may hold text"),
        ("/Artifact <</MCID 1>> BDC /Missing Do EMC", {}, "may hold text"),
        (f"/Artifact <</MCID 1>> BDC {LINE} EMC", {"Alt": pikepdf.String("A logo")}, "descr"),
        (f"/P <</MCID 7>> BDC /Artifact <</MCID 1>> BDC {LINE} EMC EMC", {}, "mixed"),
        (f"/Artifact <</MCID 1>> BDC /P <</MCID 7>> BDC {LINE} EMC EMC", {}, "mixed"),
        (f"/Artifact <</MCID 1>> BDC {LINE}", {}, "could not be read"),
        (f"/Artifact <</MCID 1>> BDC {LINE} EMC", {"kids": 0}, "more than once"),
        (f"/Artifact <</MCID 1>> BDC {LINE} EMC", {"kids": 5}, "ParentTree"),
    ],
)
def test_left_alone(tmp_path: Path, content: str, extra: dict[str, Any], why: str) -> None:
    pdf = doc(tmp_path, content, **extra)
    before = pdf.pages[0].obj.Contents.read_bytes()
    result = run(pdf)
    assert not result.changes
    assert len(result.pending) == 1 and why in result.pending[0].message
    assert types(pdf) == ["/P", "/Artifact"]
    assert pdf.pages[0].obj.Contents.read_bytes() == before


def background(tmp_path: Path, inside: str, content: str, key: int = 0) -> pikepdf.Pdf:
    """The document with a form ``Bg`` that has a key in the /ParentTree."""
    pdf = doc(tmp_path, content, kids=Array([]))
    del pdf.Root.StructTreeRoot.K.K[1]
    page = pdf.pages[0].obj
    form = pdf.make_stream(inside.encode())
    form.update(
        Dictionary(
            Type=Name.XObject,
            Subtype=Name.Form,
            BBox=[0, 0, 612, 792],
            StructParents=key,
            Resources=Dictionary(Font=page.Resources.Font),
        )
    )
    page.Resources.XObject.Bg = form
    pdf.save(tmp_path / "bg.pdf")
    return pikepdf.open(tmp_path / "bg.pdf")


DRAWN = "/Artifact <</Type /Background>> BDC q /Bg Do Q EMC"


def bg(pdf: pikepdf.Pdf) -> Any:
    return pdf.pages[0].obj.Resources.XObject.Bg


@pytest.mark.parametrize("key", [0, 3])
def test_leftover_tags_in_a_background_go(tmp_path: Path, key: int) -> None:
    pdf = background(tmp_path, f"/Figure <</MCID 0>> BDC {LINE} EMC", DRAWN, key)
    result = run(pdf)
    assert result.changes and not result.pending
    assert marks(bg(pdf)) == [("BMC", "/Figure")] and "/StructParents" not in bg(pdf)
    assert marks(pdf.pages[0])[1] == ("BDC", "/Artifact")
    pdf.save(tmp_path / "out.pdf")
    if shutil.which("pdftoppm"):  # the Windows CI has none
        assert render(tmp_path / "out.pdf") == render(tmp_path / "bg.pdf")
    assert run(pdf) == PassResult()


def test_text_that_nobody_hears_is_reported(tmp_path: Path) -> None:
    result = run(background(tmp_path, f"/P <</MCID 0>> BDC {TEXT} EMC", DRAWN))
    assert result.changes and [n.page for n in result.pending] == [1]
    assert "does not read it" in result.pending[0].message


@pytest.mark.parametrize("content", [f"{DRAWN} /Bg Do", "/P <</MCID 9>> BDC /Bg Do EMC", ""])
def test_a_form_that_is_not_only_decoration_stays(tmp_path: Path, content: str) -> None:
    pdf = background(tmp_path, f"/Figure <</MCID 0>> BDC {LINE} EMC", content)
    assert run(pdf) == PassResult()
    assert marks(bg(pdf)) == [("BDC", "/Figure")]


def test_a_form_that_the_tree_lists_stays(tmp_path: Path) -> None:
    pdf = background(tmp_path, f"/Figure <</MCID 0>> BDC {LINE} EMC", DRAWN, 3)
    page = pdf.pages[0].obj
    section = pdf.Root.StructTreeRoot.K
    mark = Dictionary(Type=Name.MCR, Pg=page, Stm=bg(pdf), MCID=0)
    section.K.append(
        pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Figure, P=section, K=mark))
    )
    assert run(pdf) == PassResult()


def test_a_form_with_its_own_place_in_the_parent_tree_stays(tmp_path: Path) -> None:
    pdf = background(tmp_path, f"/Figure <</MCID 0>> BDC {LINE} EMC", DRAWN, 3)
    nums = pdf.Root.StructTreeRoot.ParentTree.Nums
    nums.append(3)
    nums.append(Array([pdf.Root.StructTreeRoot.K.K[0]]))
    assert run(pdf) == PassResult()


@pytest.mark.parametrize("meaning", ["Figure", "Formula", "Form"])
def test_an_artifact_that_is_mapped_to_something_else_stays(tmp_path: Path, meaning: str) -> None:
    pdf = doc(tmp_path, f"/Artifact <</MCID 1>> BDC {LINE} EMC")
    pdf.Root.StructTreeRoot.RoleMap = Dictionary(Artifact=Name(f"/{meaning}"))
    result = run(pdf)
    assert not result.changes and "picture" in result.pending[0].message
    pdf.Root.StructTreeRoot.RoleMap = Dictionary(Artifact=Name.P)  # as Acrobat does
    assert run(pdf).changes


def test_a_picture_inside_an_artifact_stays(tmp_path: Path) -> None:
    pdf = doc(tmp_path, f"/Artifact <</MCID 1>> BDC {LINE} EMC")
    outer = pdf.Root.StructTreeRoot.K.K[1]
    inner = pdf.make_indirect(
        Dictionary(Type=Name.StructElem, S=Name.Figure, P=outer, Pg=outer.Pg, K=1)
    )
    outer.K = inner
    pdf.Root.StructTreeRoot.ParentTree.Nums[1][1] = inner
    result = run(pdf)
    assert not result.changes and result.pending


def test_text_in_a_form_inside_the_background_is_reported(tmp_path: Path) -> None:
    pdf = background(tmp_path, "/P <</MCID 0>> BDC /Words Do EMC", DRAWN)
    objects = pdf.pages[0].obj.Resources.XObject
    objects.Bg.Resources.XObject = Dictionary(Words=objects.Words)
    result = run(pdf)
    assert result.changes and result.pending


def test_the_text_is_read_once_for_all_pages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = new_pdf()
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    pdf.Root.StructTreeRoot = root
    kids: list[Any] = []
    nums: list[Any] = []
    for number in range(5):
        page = add_page(pdf, f"/Artifact <</MCID 0>> BDC {SPACES if number else TEXT} EMC")
        page.obj.StructParents = number
        kids.append(
            pdf.make_indirect(
                Dictionary(Type=Name.StructElem, S=Name.Artifact, P=root, Pg=page.obj, K=0)
            )
        )
        nums += [number, Array([kids[-1]])]
    root.K = Array(kids)
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array(nums)))
    asked: list[int] = []
    extract = _mcidtext.extract

    def counted(source: Any, pages: dict[int, int]) -> Any:
        asked.append(len(pages))
        return extract(source, pages)

    monkeypatch.setattr(_mcidtext, "extract", counted)
    result = run(pikepdf.open(save(pdf, tmp_path / "many.pdf")))
    assert asked == [5]
    assert "4 part(s)" in result.changes[0].message and "1 part(s)" in result.pending[0].message

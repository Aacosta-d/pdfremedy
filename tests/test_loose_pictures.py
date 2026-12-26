"""Pictures of a tagged document that have no tag: asked, then tagged or made decoration."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import EN, StructDoc, paragraph, render, save, set_info, set_xmp, text_ops
from pikepdf import Array, Dictionary, Name, String
from test_fix_verapdf import failed_rules
from test_review import (  # noqa: F401
    apply,
    collect,
    entry,
    ids_of,
    image,
    invoke,
    no_vera,
    write_answers,
)

from pdfremedy.core.model import Context, FigureAnswer, Options
from pdfremedy.fixes import _loose
from pdfremedy.fixes._bounds import bounds_of

TOP = text_ops(paragraph(EN, 1500)[:4], top=700)
LOW = text_ops(paragraph(EN, 1500)[4:8], top=200)
DRAW = "q 100 0 0 80 {x} {y} cm /Im0 Do Q"
MIDDLE = DRAW.format(x=100, y=400)


def para(mcid: int, ops: str = TOP) -> str:
    return f"/P <</MCID {mcid}>> BDC\n{ops}\nEMC"


def make(
    *pages: str, lang: bool = True, owners: list[list[int]] | None = None
) -> tuple[pikepdf.Pdf, StructDoc]:
    """A tagged document with one paragraph (MCID 0) per page unless ``owners`` says more.
    Each page draws what is given after its paragraph; all pages have the image /Im0."""
    bodies = pages or (MIDDLE,)
    first = StructDoc(f"{para(0)}\n{bodies[0]}", [0] if owners is None else owners[0])
    pdf = first.pdf
    first.page.obj.Resources.XObject = Dictionary(Im0=pdf.make_indirect(image(pdf)))
    nums = list(first.nums)
    for key, body in enumerate(bodies[1:], start=1):
        pdf.add_blank_page(page_size=(612, 792))
        page = pdf.pages[-1]
        page.obj.Resources = first.page.obj.Resources
        page.obj.Contents = pdf.make_stream(f"{para(0)}\n{body}".encode("latin-1"))
        page.obj.StructParents = key
        elem = pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name.P, P=first.doc, Pg=page.obj, K=0)
        )
        first.doc.K.append(elem)
        nums += [key, Array([elem])]
    first.nums = nums
    first.next_key = len(bodies)
    first.flush()
    if lang:
        pdf.Root.Lang = String("en")
    pdf.Root.MarkInfo = Dictionary(Marked=True)
    set_info(pdf, "Annual Report on Transport")
    set_xmp(pdf, dc__title="Annual Report on Transport")
    return pdf, first


def built(tmp_path: Path, *pages: str, **kw: Any) -> Path:
    return save(make(*pages, **kw)[0], tmp_path / "in.pdf")


def answer(path: Path, alt: str | None, out: Path | None = None) -> tuple[Any, pikepdf.Pdf]:
    """Answer every question about an untagged picture the same way."""
    asked = [q for q in collect(path).figures if q.untagged]
    pdf = pikepdf.open(path)
    result = apply(pdf, path, *(FigureAnswer(i, alt) for q in asked for i in q.ids))
    if out is not None:
        save(pdf, out)
    return result, pdf


def content(pdf: pikepdf.Pdf, page: int = 0) -> str:
    out = pdf.pages[page].obj.Contents.read_bytes()
    return " ".join(out.decode("latin-1").split())


def kids(pdf: pikepdf.Pdf) -> list[str]:
    return [str(k.S)[1:] for k in pdf.Root.StructTreeRoot.K[0].K]


def state(pdf: pikepdf.Pdf) -> Any:
    """What a refused answer must not change."""
    root = pdf.Root.StructTreeRoot
    nums = root.ParentTree.Nums
    return (
        [content(pdf, i) for i in range(len(pdf.pages))],
        [p.obj.get("/StructParents") for p in pdf.pages],
        kids(pdf),
        [len(v) for v in list(nums)[1::2] if isinstance(v, Array)],
        root.get("/ParentTreeNextKey"),
    )


def pending(result: Any) -> str:
    return " ".join(n.message for n in result.pending)


def refused(path: Path, alt: str | None, why: str) -> None:
    before = pikepdf.open(path)
    result, pdf = answer(path, alt)
    assert why in pending(result)
    assert not result.data.all_applied
    assert state(pdf) == state(before)


# what is asked ------------------------------------------------------------------------


def test_an_untagged_image_is_asked(tmp_path: Path) -> None:
    (q,) = collect(built(tmp_path)).figures
    assert q.untagged == 1 and q.pages == (1,) and q.png and q.once_on is None


@pytest.mark.parametrize(
    "body",
    [
        f"/Artifact BMC {MIDDLE} EMC",
        f"/P <</MCID 1>> BDC {MIDDLE} EMC",
        "",
    ],
)
def test_marked_images_are_not_asked(tmp_path: Path, body: str) -> None:
    assert collect(built(tmp_path, body, owners=[[0, 0]])).figures == ()


def test_a_form_with_text_is_not_asked(tmp_path: Path) -> None:
    pdf, doc = make("q /Fm0 Do Q")
    form = pdf.make_stream(
        b"BT /F1 10 Tf 100 400 Td (Total) Tj ET 0 0 10 10 re f",
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 612, 792],
        Resources=Dictionary(Font=doc.page.obj.Resources.Font),
    )
    doc.page.obj.Resources.XObject.Fm0 = form
    got = collect(save(pdf, tmp_path / "in.pdf"))
    assert got.figures == ()
    assert any("hold text as well as drawing" in n for n in got.notes)


def test_an_inline_image_and_a_shading(tmp_path: Path) -> None:
    inline = "q 60 0 0 60 100 400 cm BI /W 1 /H 1 /CS /RGB /BPC 8 ID \xff\x00\x00 EI Q"
    shade = "q 300 350 80 80 re W n /Sh0 sh Q"
    pdf, doc = make(f"{inline}\n{shade}")
    doc.page.obj.Resources.Shading = Dictionary(
        Sh0=Dictionary(
            ShadingType=2,
            ColorSpace=Name.DeviceGray,
            Coords=[300, 350, 380, 430],
            Function=Dictionary(FunctionType=2, Domain=[0, 1], N=1, C0=[0], C1=[1]),
        )
    )
    src = save(pdf, tmp_path / "in.pdf")
    assert [q.untagged for q in collect(src).figures] == [1, 1]
    result, done = answer(src, "A shape")
    assert result.data.all_applied, pending(result)
    assert kids(done) == ["P", "Figure", "Figure"]
    assert content(done).count("/Figure") == 2


# answers ------------------------------------------------------------------------------


def test_decorative_goes_inside_an_artifact(tmp_path: Path) -> None:
    result, pdf = answer(built(tmp_path), None)
    assert result.data.all_applied
    assert "/Artifact BMC q" not in content(pdf)
    assert "/Artifact BMC /Im0 Do EMC" in content(pdf)
    assert kids(pdf) == ["P"]


def test_a_description_makes_a_figure(tmp_path: Path) -> None:
    result, pdf = answer(built(tmp_path), "A chart")
    assert result.data.all_applied, pending(result)
    assert kids(pdf) == ["P", "Figure"]
    figure = pdf.Root.StructTreeRoot.K[0].K[1]
    assert str(figure.Alt) == "A chart"
    assert [float(v) for v in figure.A.BBox] == [100, 400, 200, 480]
    assert figure.Pg.objgen == pdf.pages[0].obj.objgen
    assert figure.P.objgen == pdf.Root.StructTreeRoot.K[0].objgen
    assert pdf.Root.StructTreeRoot.ParentTree.Nums[1][int(figure.K)].objgen == figure.objgen
    assert f"/Figure << /MCID {int(figure.K)} >> BDC /Im0 Do EMC" in content(pdf)


def test_a_picture_above_the_text_goes_before_it(tmp_path: Path) -> None:
    _, pdf = answer(built(tmp_path, DRAW.format(x=100, y=710)), "Logo")
    assert kids(pdf) == ["Figure", "P"]


def test_a_picture_between_two_paragraphs(tmp_path: Path) -> None:
    src = built(tmp_path, f"{para(1, LOW)}\n{MIDDLE}", owners=[[0, 1]])
    _, pdf = answer(src, "A chart")
    assert kids(pdf) == ["P", "Figure", "P"]


def test_text_not_read_top_to_bottom_is_refused(tmp_path: Path) -> None:
    # the tree reads the lower paragraph (the first element) before the upper one
    pdf, _ = make(f"{para(1, LOW)}\n{MIDDLE}", owners=[[1, 0]])
    refused(save(pdf, tmp_path / "in.pdf"), "A chart", "not read from top to bottom")


def test_a_page_without_a_marked_content_list_gets_one(tmp_path: Path) -> None:
    pdf, _ = make("")
    pdf.add_blank_page(page_size=(612, 792))
    page = pdf.pages[-1]
    page.obj.Resources = pdf.pages[0].obj.Resources
    page.obj.Contents = pdf.make_stream(MIDDLE.encode())
    page.obj.StructParents = 7  # no entry in the /ParentTree
    result, done = answer(save(pdf, tmp_path / "in.pdf"), "A photo")
    assert result.data.all_applied, pending(result)
    assert kids(done) == ["P", "Figure"]


def test_the_same_place_on_every_page_is_described_once(tmp_path: Path) -> None:
    src = built(tmp_path, MIDDLE, MIDDLE, MIDDLE)
    (q,) = collect(src).figures
    assert q.untagged == 3 and q.once_on == 1
    result, pdf = answer(src, "Logo")
    assert result.data.all_applied, pending(result)
    assert kids(pdf) == ["P", "Figure", "P", "P"]
    assert "/Figure" in content(pdf, 0)
    assert all("/Artifact BMC /Im0 Do EMC" in content(pdf, i) for i in (1, 2))


def test_different_places_are_all_described(tmp_path: Path) -> None:
    src = built(tmp_path, MIDDLE, DRAW.format(x=300, y=300))
    (q,) = collect(src).figures
    assert q.untagged == 2 and q.once_on is None
    result, pdf = answer(src, "Logo")
    assert result.data.all_applied, pending(result)
    assert kids(pdf) == ["P", "Figure", "P", "Figure"]


# what looks different is not one picture ----------------------------------------------


def clipped(clip: str, before: str = "") -> str:
    return f"q {before} {clip} W n 100 0 0 80 100 400 cm /Im0 Do Q"


def items(path: Path) -> list[tuple[int, bool]]:
    """(how often, at the same place) of what is compared as one. Questions can join items
    that render the same."""
    with pikepdf.open(path) as pdf:
        found = _loose.find_loose(pdf, bounds_of(pdf, Context(path, Options())))
    return [(len(i.spots), i.same_place) for i in found.items]


def asked(tmp_path: Path, *pages: str) -> list[tuple[int, bool]]:
    return items(built(tmp_path, *pages))


ONCE = [(2, True)]
APART = [(1, False), (1, False)]


def test_a_sprite_is_not_a_repeat(tmp_path: Path) -> None:
    src = built(tmp_path, clipped("100 400 50 80 re"), clipped("150 400 50 80 re"))
    first, second = collect(src).figures
    assert first.once_on is None and second.once_on is None
    result, pdf = answer(src, "Half a photo")
    assert result.data.all_applied, pending(result)
    assert all("/Figure" in content(pdf, i) for i in (0, 1))


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("0 0 612 792 re", "0 0 612 792 re"),
        ("0 0 612 792 re", "50 50 500 700 re"),  # neither cuts it
        ("0 0 m 612 0 l 612 792 l 0 792 l h", "0 0 612 792 re"),
        ("100 400 50 80 re", "100 400 50 80 re"),  # cut the same way
    ],
)
def test_a_clip_that_cuts_no_differently_still_groups(
    tmp_path: Path, first: str, second: str
) -> None:
    assert asked(tmp_path, clipped(first), clipped(second)) == ONCE


@pytest.mark.parametrize(
    "look",
    [
        clipped("100 400 m 200 400 l 150 480 l h"),  # not a rectangle
        clipped("90 390 m 210 390 210 500 90 490 c h"),  # a curve
        clipped("0 0 612 792 re", "BT 7 Tr /F1 90 Tf 100 400 Td (A) Tj ET"),
        f"/OC /x BDC {MIDDLE} EMC",
    ],
)
def test_what_cannot_be_compared_is_asked_apart(tmp_path: Path, look: str) -> None:
    assert asked(tmp_path, look, look) == APART


def test_alpha_and_direction_change_the_look(tmp_path: Path) -> None:
    flipped = "q -100 0 0 80 200 400 cm /Im0 Do Q"
    assert asked(tmp_path, MIDDLE, flipped) == APART
    for ca, expected in ((0.3, APART), (1, ONCE)):
        pdf, doc = make(MIDDLE, f"q /G0 gs {MIDDLE} Q")
        doc.page.obj.Resources.ExtGState = Dictionary(G0=Dictionary(ca=ca))
        assert items(save(pdf, tmp_path / "gs.pdf")) == expected


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ({"/D": [[8, 8], 0]}, APART),
        ({"/D": [[], 0], "/LC": 0, "/RI": Name.RelativeColorimetric, "/SA": True}, ONCE),
        ({"/Unknown": 1}, APART),
    ],
    ids=["dashes", "defaults", "unknown"],
)
def test_line_style_set_by_the_graphics_state(
    tmp_path: Path, entries: dict[str, Any], expected: list[tuple[int, bool]]
) -> None:
    pdf, doc = make("q /G0 gs /Fm0 Do Q", "q /Fm0 Do Q")
    form = pdf.make_stream(b"100 400 m 200 480 l S")
    form.update({"/Type": Name.XObject, "/Subtype": Name.Form, "/BBox": [0, 0, 612, 792]})
    form.Resources = Dictionary()
    for page in pdf.pages:
        page.obj.Resources.XObject = Dictionary(Fm0=form)
    doc.page.obj.Resources.ExtGState = Dictionary(G0=Dictionary(entries))
    assert items(save(pdf, tmp_path / "line.pdf")) == expected


@pytest.mark.parametrize("odd", ["/a w", "gs", "cs", "BT Tr ET", "(x) J", "[/a] 0 d"])
def test_an_odd_operand_does_not_lose_the_picture(tmp_path: Path, odd: str) -> None:
    assert asked(tmp_path, f"{odd} {MIDDLE}") == [(1, False)]


def test_a_page_that_cannot_be_searched_is_reported(tmp_path: Path) -> None:
    src = built(tmp_path, f"/a 0 0 1 0 0 cm {MIDDLE}")
    assert any("1 page(s) could not be searched" in n for n in collect(src).notes)


def test_a_stencil_takes_the_fill_colour(tmp_path: Path) -> None:
    for second, expected in (("1 0 0 rg", ONCE), ("0 0 1 rg", APART), ("/P0 scn", APART)):
        pdf, doc = make(f"1 0 0 rg {MIDDLE}", f"{second} {MIDDLE}")
        stencil = pdf.make_stream(
            b"\x00", Type=Name.XObject, Subtype=Name.Image, Width=8, Height=1, ImageMask=True
        )
        doc.page.obj.Resources.XObject.Im0 = stencil
        assert items(save(pdf, tmp_path / "in.pdf")) == expected


@pytest.mark.parametrize("nested", [False, True])
def test_a_form_that_takes_the_page_resources(tmp_path: Path, nested: bool) -> None:
    for shades, expected in (((10, 200), APART), ((10, 10), ONCE)):
        pdf, doc = make("q /Fm0 Do Q", "q /Fm0 Do Q")
        form = {"Type": Name.XObject, "Subtype": Name.Form, "BBox": [0, 0, 612, 792]}
        for page, shade in zip(pdf.pages, shades, strict=True):
            picture = pdf.make_stream(
                bytes([shade]) * 12,
                Type=Name.XObject,
                Subtype=Name.Image,
                Width=2,
                Height=2,
                ColorSpace=Name.DeviceRGB,
                BitsPerComponent=8,
            )
            objects = Dictionary(Im0=picture)
            objects.Fm0 = pdf.make_stream(MIDDLE.encode(), **form)
            if nested:
                objects.Fm1 = objects.Fm0
                objects.Fm0 = pdf.make_stream(b"/Fm1 Do", **form)
            page.obj.Resources = Dictionary(Font=doc.page.obj.Resources.Font, XObject=objects)
        assert items(save(pdf, tmp_path / "in.pdf")) == expected


def test_a_repeated_item_is_not_merged_with_another(tmp_path: Path) -> None:
    pdf, doc = make(MIDDLE, MIDDLE, DRAW.format(x=300, y=300).replace("Im0", "Im1"))
    copy = image(pdf)
    copy.Name = Name.Other  # another object that looks the same
    doc.page.obj.Resources.XObject.Im1 = pdf.make_indirect(copy)
    got = collect(save(pdf, tmp_path / "in.pdf")).figures
    assert [(len(q.ids), q.untagged, q.once_on) for q in got] == [(1, 2, 1), (1, 1, None)]


# large files ------------------------------------------------------------------------


def test_an_object_too_large_to_compare_is_skipped_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_loose, "MAX_DIGEST_NODES", 20)
    pdf, doc = make(f"{MIDDLE}\nq /Fm0 Do Q")
    deep = Dictionary({f"/F{i}": Dictionary(A=Name.B) for i in range(30)})
    doc.page.obj.Resources.XObject.Fm0 = pdf.make_stream(
        b"0 0 10 10 re f",
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 20, 20],
        Resources=Dictionary(Font=deep),
    )
    got = collect(save(pdf, tmp_path / "in.pdf"))
    assert [q.untagged for q in got.figures] == [1]
    assert any("too large to compare" in n for n in got.notes)


def test_plain_numbers_do_not_count_against_an_object(tmp_path: Path) -> None:
    pdf, doc = make("q /Fm0 Do Q")
    doc.page.obj.Resources.XObject.Fm0 = pdf.make_stream(
        b"0 0 10 10 re f",
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 20, 20],
        Resources=Dictionary(Widths=Array([500] * 20_000)),
    )
    got = collect(save(pdf, tmp_path / "in.pdf"))
    assert [q.untagged for q in got.figures] == [1] and got.notes == ()


def test_a_page_is_read_once_for_all_its_pictures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    icons = "\n".join(f"q 5 0 0 5 {20 + i * 6} 400 cm /Im0 Do Q" for i in range(80))
    src = built(tmp_path, icons)
    reads: list[int] = []
    real = _loose.read_page

    def counted(page: pikepdf.Page) -> Any:
        reads.append(1)
        return real(page)

    monkeypatch.setattr(_loose, "read_page", counted)
    result, pdf = answer(src, "Bullet")
    assert result.data.all_applied and kids(pdf).count("Figure") == 80
    assert len(reads) == 1


# refusals -----------------------------------------------------------------------------


def test_no_language_refuses_a_description(tmp_path: Path) -> None:
    refused(built(tmp_path, lang=False), "A chart", "no language")


def test_shared_content_is_refused(tmp_path: Path) -> None:
    pdf, _ = make(MIDDLE, MIDDLE)
    pdf.pages[1].obj.Contents = pdf.pages[0].obj.Contents
    src = save(pdf, tmp_path / "in.pdf")
    refused(src, None, "shares its content")
    refused(src, "Logo", "shares its content")


def test_a_huge_marked_content_number_is_refused(tmp_path: Path) -> None:
    src = built(tmp_path, f"/P <</MCID {10**9}>> BDC {LOW} EMC\n{MIDDLE}")
    refused(src, "A chart", "too far apart")


def test_a_number_the_tree_names_is_not_used_again(tmp_path: Path) -> None:
    pdf, doc = make()
    ghost = pdf.make_indirect(
        Dictionary(Type=Name.StructElem, S=Name.P, P=doc.doc, Pg=doc.page.obj, K=1)
    )
    doc.doc.K.append(ghost)  # MCID 1 is neither in the content nor in the /ParentTree
    result, done = answer(save(pdf, tmp_path / "in.pdf"), "A chart")
    assert result.data.all_applied, pending(result)
    assert int(done.Root.StructTreeRoot.K[0].K[1].K) == 2
    ghost.K = 10**9
    refused(save(pdf, tmp_path / "far.pdf"), "A chart", "too far apart")


def test_an_unmatched_answer_is_reported(tmp_path: Path) -> None:
    src = built(tmp_path)
    before = pikepdf.open(src)
    pdf = pikepdf.open(src)
    result = apply(pdf, src, FigureAnswer("0" * 64, "A chart"))
    assert "match no picture" in pending(result)
    assert state(pdf) == state(before)


# the command line ---------------------------------------------------------------------


def test_review_then_fix(tmp_path: Path) -> None:
    other = DRAW.format(x=300, y=300).replace("100 0 0 80", "40 0 0 40")
    src = built(tmp_path, f"{MIDDLE}\n{other}")
    page = tmp_path / "r.html"
    assert invoke("review", src, "-o", page).exit_code == 1  # there are questions
    asked = ids_of(page.read_text(encoding="utf-8"))
    assert len(asked) == 2 and "(no tag)" in page.read_text(encoding="utf-8")

    def fix(*figures: dict[str, Any]) -> str:
        files = entry(src, figures=list(figures))
        path = write_answers(tmp_path / "answers.json", files)
        out = tmp_path / "out.pdf"
        done = invoke("fix", src, "-o", out, "--answers", path, "--force", "--json")
        return json.dumps(json.loads(done.output))

    assert "2 images" in fix()
    one = fix({"ids": asked[0], "alt": "A chart"})
    assert "1 image" in one and "2 images" not in one
    both = fix({"ids": asked[0], "alt": "A chart"}, {"ids": asked[1], "decorative": True})
    assert "Left untagged" not in both


@pytest.mark.needs_pdftoppm
@pytest.mark.parametrize("alt", ["A chart", None])
def test_the_page_looks_the_same(tmp_path: Path, alt: str | None) -> None:
    src = built(tmp_path, f"{MIDDLE}\n{DRAW.format(x=300, y=300)}")
    result, _ = answer(src, alt, tmp_path / "out.pdf")
    assert result.data.all_applied
    assert render(src) == render(tmp_path / "out.pdf")


@pytest.mark.verapdf
def test_verapdf_7_1_3(tmp_path: Path) -> None:
    src = built(tmp_path)
    assert "7.1-3" in failed_rules(src)
    for alt in ("A chart", None):
        answer(src, alt, tmp_path / "out.pdf")
        after = failed_rules(tmp_path / "out.pdf")
        assert "7.1-3" not in after and after <= failed_rules(src), after

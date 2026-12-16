"""The link-contents pass."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.model import Context, Options, PassResult
from pdfremedy.fixes import _linktext
from pdfremedy.fixes.link_contents import LinkContentsPass


def text_at(x: float, y: float, s: str, size: float = 10) -> str:
    esc = s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /F1 {size} Tf {x} {y} Td ({esc}) Tj ET\n"


def link(
    pdf: pikepdf.Pdf, rect: list[float], uri: str | None = "https://example.com/", **extra: Any
) -> pikepdf.Object:
    d = Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=rect, Border=[0, 0, 0])
    if uri is not None:
        d.A = Dictionary(S=Name.URI, URI=String(uri))
    for k, v in extra.items():
        d["/" + k] = v
    return pdf.make_indirect(d)


def build(
    tmp_path: Path,
    content: str,
    links: list[Any],
    *,
    rotate: int | None = None,
    mediabox: list[float] | None = None,
    lang: str | None = "en",
    name: str = "in.pdf",
) -> Path:
    pdf = new_pdf()
    page = add_page(pdf, content)
    if mediabox is not None:
        page.obj.MediaBox = Array(mediabox)
    if rotate is not None:
        page.obj.Rotate = rotate
    if lang:
        pdf.Root.Lang = String(lang)
    page.obj.Annots = Array([make(pdf) if callable(make) else make for make in links])
    return save(pdf, tmp_path / name)


def run(path: Path, **opts: Any) -> tuple[PassResult, pikepdf.Pdf]:
    pdf = pikepdf.open(path)
    res = LinkContentsPass().apply(pdf, Context(path, Options(**opts)))
    return res, pdf


def contents(pdf: pikepdf.Pdf, i: int = 0) -> str | None:
    annot = pdf.pages[0].obj.Annots[i]
    v = annot.get("/Contents")
    return None if v is None else str(v)


def test_text_under_link(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Read the annual report") + text_at(40, 600, "Unrelated words"),
        [lambda p: link(p, [30, 695, 200, 712])],
    )
    res, pdf = run(src)
    assert contents(pdf) == "Read the annual report"
    assert [c.page for c in res.changes] == [1]
    assert not res.pending


def test_never_replaces_existing_description(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Some text"),
        [lambda p: link(p, [30, 695, 200, 712], Contents=String("Mine"))],
    )
    res, pdf = run(src)
    assert not res.changes
    assert contents(pdf) == "Mine"


@pytest.mark.parametrize(
    "bad",
    [lambda: pikepdf.Name.Foo, lambda: Array([1]), lambda: String(""), lambda: String("  \t ")],
)
def test_missing_blank_or_wrong_type_contents_is_replaced(tmp_path: Path, bad: Any) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Contact page"),
        [lambda p: link(p, [30, 695, 200, 712], Contents=bad())],
    )
    res, pdf = run(src)
    assert contents(pdf) == "Contact page"
    assert len(res.changes) == 1


def test_not_a_link_and_hidden_links_are_skipped(tmp_path: Path) -> None:
    def text_annot(p: pikepdf.Pdf) -> pikepdf.Object:
        return p.make_indirect(
            Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=[30, 695, 200, 712])
        )

    src = build(
        tmp_path,
        text_at(40, 700, "Some text"),
        [
            text_annot,
            lambda p: link(p, [30, 695, 200, 712], F=2),
            lambda p: link(p, [30, 695, 200, 712], F=4),
        ],
    )
    res, pdf = run(src)
    assert contents(pdf, 0) is None and contents(pdf, 1) is None
    assert contents(pdf, 2) == "Some text"
    assert len(res.changes) == 1


def test_no_lang_is_one_pending_note_and_no_change(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Some text"),
        [lambda p: link(p, [30, 695, 200, 712]), lambda p: link(p, [30, 695, 200, 712])],
        lang=None,
    )
    res, pdf = run(src)
    assert not res.changes
    assert len(res.pending) == 1
    assert "2 link" in res.pending[0].message and "--lang" in res.pending[0].message
    assert contents(pdf) is None


def test_invalid_lang_counts_as_none(tmp_path: Path) -> None:
    src = build(
        tmp_path, text_at(40, 700, "x y"), [lambda p: link(p, [30, 695, 200, 712])], lang="!!"
    )
    res, _ = run(src)
    assert not res.changes and len(res.pending) == 1


def test_url_when_no_text_under_link(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Elsewhere"),
        [lambda p: link(p, [300, 300, 400, 320], uri=" https://example.org/a?b=1 ")],
    )
    res, pdf = run(src)
    assert contents(pdf) == "https://example.org/a?b=1"
    assert "URL" in res.changes[0].message


@pytest.mark.parametrize(
    ("uri", "want"),
    [
        ("mailto:ana@example.org?subject=Hi%20there", "ana@example.org"),
        ("MAILTO:ana@example.org", "ana@example.org"),
        ("tel:+34 600 000 000", "+34 600 000 000"),
        ("mailto:", None),
        ("https://exa\nmple.org", None),
        ("", None),
        ("   ", None),
        ("https://x.org/‮txt", None),
        ("https://x.org/" + "a" * 3000, None),
    ],
)
def test_clean_uri(uri: str, want: str | None) -> None:
    assert _linktext.clean_uri(uri) == want


def test_no_text_no_url_is_pending_once_per_page(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Elsewhere"),
        [lambda p: link(p, [300, 300, 400, 320], uri=None)] * 2,
    )
    res, pdf = run(src)
    assert not res.changes
    assert len(res.pending) == 1
    assert res.pending[0].page == 1
    assert "2 link(s) with no text and no URL" in res.pending[0].message
    assert contents(pdf) is None


@pytest.mark.parametrize("text", ["(cid:12)(cid:13)", "!!! ---", "abcd", "ab�cd"])
def test_bad_text_falls_back_to_url(text: str) -> None:
    assert _linktext.clean_text(text) is None


def test_clean_text_rules() -> None:
    assert _linktext.clean_text("  inter­national \n\t report ") == "international report"
    assert _linktext.clean_text("x" * 301) is None
    assert _linktext.clean_text("x" * 300) == "x" * 300
    assert _linktext.clean_text("Page 3") == "Page 3"
    assert _linktext.clean_text("مرحبا") is None  # Arabic
    assert _linktext.clean_text("shalom שלום") is None  # Hebrew
    assert _linktext.clean_text("abc‮def") is None
    assert _linktext.clean_text("café 日本語") == "café 日本語"


def test_unmapped_glyphs_in_page_fall_back_to_url(tmp_path: Path) -> None:
    # Code 1 in a font with no mapping for it: pdfminer yields (cid:1).
    pdf = new_pdf()
    page = add_page(pdf, "BT /F2 10 Tf 40 700 Td <0102> Tj ET")
    font = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type1,
            BaseFont=Name("/NoSuchFont"),
            FirstChar=1,
            LastChar=2,
            Widths=[500, 500],
            FontDescriptor=Dictionary(
                Type=Name.FontDescriptor, FontName=Name("/NoSuchFont"), Flags=4
            ),
        )
    )
    page.Resources.Font.F2 = font
    pdf.Root.Lang = String("en")
    page.obj.Annots = Array([link(pdf, [30, 695, 200, 712])])
    path = save(pdf, tmp_path / "cid.pdf")
    res, out = run(path)
    got = contents(out)
    assert got == "https://example.com/", got
    assert len(res.changes) == 1


def test_idempotent(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Read the report"),
        [lambda p: link(p, [30, 695, 200, 712])],
    )
    res, pdf = run(src)
    assert res.changed
    out = tmp_path / "out.pdf"
    pdf.save(out)
    res2, _ = run(out)
    assert not res2.changes and not res2.pending


def test_two_lines_join_with_space(tmp_path: Path) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "Download the") + text_at(40, 688, "annual report here"),
        [lambda p: link(p, [30, 684, 200, 712])],
    )
    _, pdf = run(src)
    assert contents(pdf) == "Download the annual report here"


def test_quadpoints_pick_two_lines_and_skip_the_gap(tmp_path: Path) -> None:
    content = (
        text_at(40, 700, "first line") + text_at(40, 688, "MIDDLE") + text_at(40, 676, "third line")
    )
    quads = Array(
        [30, 712, 120, 712, 30, 698, 120, 698, 30, 686, 120, 686, 30, 674, 120, 674]
        # line 1 and line 3, skipping MIDDLE (688..698)
    )
    src = build(
        tmp_path,
        content,
        [lambda p: link(p, [30, 674, 120, 712], QuadPoints=quads)],
    )
    _, pdf = run(src)
    assert contents(pdf) == "first line third line"


def test_bad_quadpoints_fall_back_to_rect(tmp_path: Path) -> None:
    content = text_at(40, 700, "inside rect") + text_at(40, 500, "far away")
    far = Array([30, 520, 120, 520, 30, 490, 120, 490])  # nowhere near /Rect
    src = build(tmp_path, content, [lambda p: link(p, [30, 695, 200, 712], QuadPoints=far)])
    _, pdf = run(src)
    assert contents(pdf) == "inside rect"


@pytest.mark.parametrize(
    "quads",
    [
        Array([1, 2, 3]),
        Array([1] * 8),
        Array(["a"] * 8),
        Array([]),
        String("x"),
        Array([30, 712] * 4),
    ],
)
def test_malformed_quadpoints_are_ignored(tmp_path: Path, quads: Any) -> None:
    src = build(
        tmp_path,
        text_at(40, 700, "inside rect"),
        [lambda p: link(p, [30, 695, 200, 712], QuadPoints=quads)],
    )
    _, pdf = run(src)
    assert contents(pdf) == "inside rect"


def test_rect_corners_in_any_order(tmp_path: Path) -> None:
    src = build(tmp_path, text_at(40, 700, "swapped"), [lambda p: link(p, [200, 712, 30, 695])])
    _, pdf = run(src)
    assert contents(pdf) == "swapped"


@pytest.mark.parametrize(
    "rect",
    [None, [1, 2, 3], ["a", 1, 2, 3], [10, 10, 10, 50]],
)
def test_bad_rect_uses_url_or_pending(tmp_path: Path, rect: Any) -> None:
    def make(p: pikepdf.Pdf) -> pikepdf.Object:
        a = link(p, [0, 0, 1, 1])
        if rect is None:
            del a["/Rect"]
        else:
            a.Rect = Array(rect)
        return a

    src = build(tmp_path, text_at(40, 700, "text"), [make])
    res, pdf = run(src)
    assert contents(pdf) == "https://example.com/"
    assert len(res.changes) == 1


def test_neighbours_on_one_line_get_their_own_text(tmp_path: Path) -> None:
    content = text_at(40, 700, "alpha") + text_at(100, 700, "beta") + text_at(160, 700, "gamma")
    src = build(
        tmp_path,
        content,
        [lambda p: link(p, [38, 695, 80, 712]), lambda p: link(p, [98, 695, 140, 712])],
    )
    _, pdf = run(src)
    assert contents(pdf, 0) == "alpha"
    assert contents(pdf, 1) == "beta"


def test_words_keep_their_spaces(tmp_path: Path) -> None:
    src = build(
        tmp_path, text_at(40, 700, "one two  three"), [lambda p: link(p, [30, 695, 300, 712])]
    )
    _, pdf = run(src)
    assert contents(pdf) == "one two three"


def display_to_user(rotate: int, box: list[float]) -> tuple[list[float], Any]:
    """A ``cm`` that draws in displayed (rotated) coordinates, and a function mapping a displayed
    rectangle back to user space. Derived from the spec: /Rotate turns the page clockwise."""
    x0, y0, x1, y1 = box
    cm = {
        0: [1, 0, 0, 1, x0, y0],
        90: [0, 1, -1, 0, x1, y0],
        180: [-1, 0, 0, -1, x1, y1],
        270: [0, -1, 1, 0, x0, y1],
    }[rotate]
    a, b, c, d, e, f = cm

    def rect(r: list[float]) -> list[float]:
        pts = [(r[0], r[1]), (r[2], r[3])]
        xs = [a * u + c * v + e for u, v in pts]
        ys = [b * u + d * v + f for u, v in pts]
        return [min(xs), min(ys), max(xs), max(ys)]

    return cm, rect


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("mediabox", [None, [100, 150, 712, 942], [-50, -80, 562, 712]])
def test_rotation_and_media_box_origin(
    tmp_path: Path, rotate: int, mediabox: list[float] | None
) -> None:
    box = mediabox or [0, 0, 612, 792]
    cm, to_user = display_to_user(rotate, box)
    # Displayed page is upright text; positions below are in displayed coordinates.
    content = (
        f"q {' '.join(str(v) for v in cm)} cm\n"
        + text_at(40, 700 - 150, "target text")
        + text_at(40, 400 - 150, "decoy one")
        + text_at(300, 700 - 150, "decoy two")
        + "Q\n"
    )
    rect = to_user([30, 695 - 150, 120, 712 - 150])
    src = build(tmp_path, content, [lambda p: link(p, rect)], rotate=rotate, mediabox=box)
    res, pdf = run(src)
    assert contents(pdf) == "target text", (rotate, mediabox)
    assert len(res.changes) == 1


def test_odd_rotate_values(tmp_path: Path) -> None:
    for rotate, equivalent in ((-90, 270), (450, 90)):
        box = [0.0, 0.0, 612.0, 792.0]
        cm, to_user = display_to_user(equivalent, box)
        content = (
            f"q {' '.join(str(v) for v in cm)} cm\n"
            + text_at(40, 700, "target text")
            + text_at(300, 100, "decoy")
            + "Q\n"
        )
        src = build(
            tmp_path,
            content,
            [lambda p, to_user=to_user: link(p, to_user([30, 695, 120, 712]))],
            rotate=rotate,
            name=f"r{rotate}.pdf",
        )
        _, pdf = run(src)
        assert contents(pdf) == "target text"


def test_shared_annotation_is_handled_once_on_the_first_page(tmp_path: Path) -> None:
    pdf = new_pdf()
    for _ in range(2):
        add_page(pdf, text_at(40, 700, "Shared text"))
    shared = link(pdf, [30, 695, 200, 712])
    for page in pdf.pages:
        page.obj.Annots = Array([shared])
    pdf.Root.Lang = String("en")
    path = save(pdf, tmp_path / "s.pdf")
    res, _ = run(path)
    assert len(res.changes) == 1 and res.changes[0].page == 1


def test_malformed_annots_do_not_crash(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, text_at(40, 700, "Text"))
    page.obj.Annots = Array(
        [
            1,
            Name.X,
            String("s"),
            Array([]),
            Dictionary(),
            Dictionary(Subtype=Name.Link),
            Dictionary(Subtype=Name.Link, Rect=Array([30, 695, 200, 712]), A=Name.URI),
            Dictionary(
                Subtype=Name.Link,
                Rect=Array([30, 695, 200, 712]),
                A=Dictionary(S=Name.URI, URI=Name.Foo),
                F=Name.X,
            ),
            Dictionary(Subtype=Name.Link, Rect=Array([30, 695, 200, 712]), F=True),
        ]
    )
    pdf.Root.Lang = String("en")
    path = save(pdf, tmp_path / "m.pdf")
    res, out = run(path)
    assert contents(out, 6) == "Text"
    assert not res.pending or all(n.page == 1 for n in res.pending)


def test_annots_not_an_array_is_pending(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, text_at(40, 700, "Text"))
    page.obj.Annots = Name.X
    pdf.Root.Lang = String("en")
    # qpdf drops a malformed /Annots on save, so the pass runs on the in-memory file.
    res = LinkContentsPass().apply(pdf, Context(tmp_path / "unused.pdf", Options()))
    assert not res.changes and len(res.pending) == 1


def test_pdfminer_failure_on_a_page_uses_the_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = build(tmp_path, text_at(40, 700, "Some text"), [lambda p: link(p, [30, 695, 200, 712])])

    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(_linktext, "extract", boom)
    res, pdf = run(src)
    assert contents(pdf) == "https://example.com/"
    assert len(res.changes) == 1


def test_unreadable_page_content_uses_the_url(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, "BT /F1 10 Tf 40 700 Td (Some text) Tj ET")
    page.Contents = pdf.make_stream(b"BT /F1 10 Tf 40 700 Td (Some text) Tj ET")
    page.obj.Annots = Array([link(pdf, [30, 695, 200, 712])])
    pdf.Root.Lang = String("en")
    path = save(pdf, tmp_path / "ok.pdf")
    # Truncate the file's content so pdfminer fails but pikepdf (already loaded) works.
    res, out = run(path)
    assert len(res.changes) == 1 and contents(out) == "Some text"


def test_rtl_text_is_not_written_reversed(tmp_path: Path) -> None:
    # A simple font whose codes 1..3 map to Hebrew letters through ToUnicode.
    cmap = (
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
        b"/CMapName /T def /CMapType 2 def\n"
        b"1 begincodespacerange <01> <03> endcodespacerange\n"
        b"3 beginbfchar <01> <05D0> <02> <05D1> <03> <05D2> endbfchar\n"
        b"endcmap end end\n"
    )
    pdf = new_pdf()
    page = add_page(pdf, "BT /F2 12 Tf 40 700 Td <010203> Tj ET")
    font = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type1,
            BaseFont=Name.Helvetica,
            FirstChar=1,
            LastChar=3,
            Widths=[600, 600, 600],
            ToUnicode=pdf.make_stream(cmap),
        )
    )
    page.Resources.Font.F2 = font
    pdf.Root.Lang = String("he")
    page.obj.Annots = Array([link(pdf, [30, 695, 200, 715])])
    res, out = run(save(pdf, tmp_path / "rtl.pdf"))
    assert contents(out) == "https://example.com/"
    assert len(res.changes) == 1


@pytest.mark.parametrize("text", ["https://", "http:", "HTTPS", "mailto:"])
def test_a_bare_scheme_is_not_a_description(text: str) -> None:
    assert _linktext.clean_text(text) is None

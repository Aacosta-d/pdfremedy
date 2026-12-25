"""The fonts pass."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY, _fontuse
from pdfremedy.fixes._fontuse import used_codes
from pdfremedy.fixes.fonts import FontsPass


def font(
    pdf: pikepdf.Pdf, base: str = "Helvetica", subtype: str = "Type1", **extra: Any
) -> pikepdf.Object:
    d = Dictionary(Type=Name.Font, Subtype=Name("/" + subtype), BaseFont=Name("/" + base))
    for key, value in extra.items():
        d["/" + key] = value
    return pdf.make_indirect(d)


def show(*codes: int) -> str:
    return f"BT /F1 12 Tf 20 700 Td <{bytes(codes).hex()}> Tj ET"


def one_page(make: Any, content: str = show(65, 66)) -> pikepdf.Pdf:
    """A page whose /F1 is ``make(pdf)``."""
    pdf = new_pdf()
    page = add_page(pdf, content)
    page.Resources.Font.F1 = make(pdf)
    return pdf


def run(pdf: pikepdf.Pdf, tmp_path: Path) -> tuple[PassResult, pikepdf.Pdf]:
    folder = Path(tempfile.mkdtemp(dir=tmp_path))  # Windows cannot replace a file that is open
    out = folder / "out.pdf"
    res = run_pipeline([FontsPass()], save(pdf, folder / "in.pdf"), out)
    return res.results["fonts"], pikepdf.open(out)


def f1(pdf: pikepdf.Pdf) -> Any:
    return pdf.pages[0].Resources.Font.F1


def key_of(f: Any) -> str | None:
    d = f.get("/FontDescriptor")
    return None if d is None else next((k for k in ("/FontFile2", "/FontFile3") if k in d), None)


def widths(first: int, *values: float) -> dict[str, Any]:
    return {"FirstChar": first, "LastChar": first + len(values) - 1, "Widths": Array(list(values))}


# Arial and Helvetica widths of space, A and B
AB = (667, 667)


@pytest.mark.parametrize(
    "base",
    [
        "Helvetica",
        "Helvetica-Bold",
        "Helvetica-Oblique",
        "Helvetica-BoldOblique",
        "Times-Roman",
        "Times-Bold",
        "Times-Italic",
        "Times-BoldItalic",
        "Courier",
        "Courier-Bold",
        "Courier-Oblique",
        "Courier-BoldOblique",
        "ZapfDingbats",
    ],
)
def test_standard_font_without_widths(tmp_path: Path, base: str) -> None:
    res, out = run(one_page(lambda p: font(p, base)), tmp_path)
    assert not res.pending
    assert res.changes[0].message == (
        f"Embedded a free font with the same letter widths in place of {base}, "
        "which the file did not include."
    )
    f = f1(out)
    assert f.BaseFont == Name("/" + base)
    assert key_of(f) == "/FontFile3"
    assert f.FontDescriptor.FontFile3.Subtype == Name.Type1C
    assert f.FontDescriptor.FontName == Name("/" + base)
    assert len(f.Widths) == f.LastChar - f.FirstChar + 1


@pytest.mark.parametrize(
    ("base", "a_width"),
    [
        ("ArialMT", 667),
        ("Arial", 667),
        ("Arial,Bold", 722),
        ("Arial-BoldItalicMT", 722),
        ("Arial-ItalicMT", 667),
        ("TimesNewRomanPSMT", 722),
        ("TimesNewRomanPS-BoldItalicMT", 667),
        ("Times New Roman", 722),
        ("Times New Roman,Italic", 611),
        ("CourierNewPSMT", 600),
        ("CourierNewPS-BoldMT", 600),
    ],
)
def test_truetype_names(tmp_path: Path, base: str, a_width: int) -> None:
    res, out = run(
        one_page(
            lambda p: font(
                p, base, "TrueType", Encoding=Name.WinAnsiEncoding, **widths(65, a_width)
            ),
            show(65),
        ),
        tmp_path,
    )
    assert not res.pending, res.pending
    f = f1(out)
    assert key_of(f) == "/FontFile2"
    stream = f.FontDescriptor.FontFile2
    assert stream.Length1 == len(stream.read_bytes())
    assert list(f.Widths) == [a_width]  # the declared values stay


def test_no_encoding_is_standard(tmp_path: Path) -> None:
    res, out = run(one_page(lambda p: font(p), show(39, 65)), tmp_path)
    assert not res.pending
    f = f1(out)
    assert "/Encoding" not in f
    # StandardEncoding: 39 is quoteright (222), 65 is A
    assert f.Widths[39 - f.FirstChar] == 222
    assert f.Widths[65 - f.FirstChar] == 667


def test_winansi_bullet_for_unused_code(tmp_path: Path) -> None:
    res, out = run(one_page(lambda p: font(p, Encoding=Name.WinAnsiEncoding), show(0x81)), tmp_path)
    assert not res.pending
    f = f1(out)
    assert f.Widths[0x81 - f.FirstChar] == 350


def test_differences(tmp_path: Path) -> None:
    enc = Dictionary(Type=Name.Encoding, Differences=Array([65, Name.Euro, Name("/lslash")]))
    res, out = run(one_page(lambda p: font(p, Encoding=enc), show(65, 66)), tmp_path)
    assert not res.pending
    f = f1(out)
    assert f.Widths[65 - f.FirstChar] == 556
    assert f.Encoding.Differences[1] == Name.Euro


def test_unknown_name_in_differences(tmp_path: Path) -> None:
    def make(code: int) -> Any:
        enc = Dictionary(Differences=Array([code, Name("/g23")]))
        return lambda p: font(p, Encoding=enc)

    res, out = run(one_page(make(200), show(65)), tmp_path)  # defined, never shown
    assert not res.pending
    assert key_of(f1(out)) == "/FontFile3"
    res, out = run(one_page(make(65), show(65)), tmp_path)  # shown
    assert "does not have" in res.pending[0].message
    assert key_of(f1(out)) is None


def test_shown_code_without_a_glyph(tmp_path: Path) -> None:
    res, _ = run(one_page(lambda p: font(p), show(10)), tmp_path)
    assert "does not have" in res.pending[0].message


def test_wrong_width(tmp_path: Path) -> None:
    def make(p: pikepdf.Pdf) -> Any:
        return font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 500, 667))

    res, out = run(one_page(make, show(65)), tmp_path)
    assert res.pending[0].message == (
        "The font Helvetica is not in the file and was not replaced: "
        "the free font has other letter widths, so text would move."
    )
    assert not res.changes and key_of(f1(out)) is None
    res, out = run(one_page(make, show(66)), tmp_path)  # the wrong one is never shown
    assert not res.pending
    assert key_of(f1(out)) == "/FontFile3"


def test_width_within_one_unit(tmp_path: Path) -> None:
    res, _ = run(
        one_page(lambda p: font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 667.9)), show(65)),
        tmp_path,
    )
    assert not res.pending


def test_shown_code_outside_the_widths(tmp_path: Path) -> None:
    res, _ = run(
        one_page(lambda p: font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 667)), show(66)),
        tmp_path,
    )
    assert "other letter widths" in res.pending[0].message


def test_unreadable_content_means_every_code(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 667, 0)), "(x) Tj")
    res, _ = run(pdf, tmp_path)
    assert "other letter widths" in res.pending[0].message


def test_widths_used_inside_a_form(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 667, 0)), "/X Do")
    res_dict = pdf.pages[0].Resources
    form = pdf.make_stream(show(66).encode(), Type=Name.XObject, Subtype=Name.Form)
    res_dict.XObject = Dictionary(X=form)
    res, _ = run(pdf, tmp_path)
    assert "other letter widths" in res.pending[0].message


@pytest.mark.parametrize("base", ["TrebuchetMS", "Verdana", "Arial-Black", "Symbol"])
def test_not_on_the_list(tmp_path: Path, base: str) -> None:
    res, out = run(one_page(lambda p: font(p, base)), tmp_path)
    assert not res.changes
    assert "no free font" in res.pending[0].message
    assert key_of(f1(out)) is None


def test_type3_type0_and_embedded_untouched(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p))
    fonts = pdf.pages[0].Resources.Font
    program = pdf.make_stream(b"x")
    desc = pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, Flags=32, FontFile2=program))
    fonts.E = font(pdf, "ArialMT", "TrueType", FontDescriptor=desc)
    cid = pdf.make_indirect(
        Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2, FontDescriptor=desc)
    )
    fonts.Z = font(pdf, "Arial", "Type0", DescendantFonts=Array([cid]))
    fonts.T = pdf.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.Type3))
    res, out = run(pdf, tmp_path)
    assert len(res.changes) == 1 and not res.pending
    got = out.pages[0].Resources.Font
    assert "/FontDescriptor" not in got.Z and "/FontDescriptor" not in got.T
    assert got.E.FontDescriptor.FontFile2.read_bytes() == b"x"


def test_composite_font_not_embedded_is_reported(tmp_path: Path) -> None:
    def make(p: pikepdf.Pdf) -> Any:
        cid = p.make_indirect(Dictionary(Type=Name.Font, Subtype=Name.CIDFontType2))
        return font(p, "Arial", "Type0", DescendantFonts=Array([cid]))

    res, _ = run(one_page(make), tmp_path)
    assert not res.changes
    assert "does not replace" in res.pending[0].message


def test_existing_descriptor_values_are_kept_and_damaged_ones_replaced(tmp_path: Path) -> None:
    def make(p: pikepdf.Pdf) -> Any:
        desc = p.make_indirect(
            Dictionary(
                Type=Name.FontDescriptor,
                FontName=Name.ArialMT,
                Flags=32,
                Ascent=905,
                Descent=50,  # must not be positive
                CapHeight=pikepdf.String("x"),
                FontBBox=Array([1, 2]),
                CharSet=pikepdf.String("/A"),
            )
        )
        return font(
            p,
            "ArialMT",
            "TrueType",
            Encoding=Name.WinAnsiEncoding,
            FontDescriptor=desc,
            **widths(65, 667),
        )

    res, out = run(one_page(make, show(65)), tmp_path)
    assert not res.pending
    d = f1(out).FontDescriptor
    assert d.Flags == 32
    # what readers used while the font was not embedded: they keep reading lines in that order
    assert (d.Ascent, d.Descent) == (718, -207)
    assert d.Descent < 0 and d.CapHeight > 0 and d.StemV > 0 and len(d.FontBBox) == 4
    assert "/CharSet" not in d


def test_descriptor_that_is_not_a_dictionary(tmp_path: Path) -> None:
    res, out = run(one_page(lambda p: font(p, FontDescriptor=Array([1]))), tmp_path)
    assert not res.pending
    assert key_of(f1(out)) == "/FontFile3"


def test_symbolic_flag(tmp_path: Path) -> None:
    res, _ = run(
        one_page(lambda p: font(p, FontDescriptor=Dictionary(Flags=4))),
        tmp_path,
    )
    assert "symbol font" in res.pending[0].message


@pytest.mark.parametrize(
    "extra",
    [
        {},  # TrueType without /Encoding
        {"Encoding": Name.MacExpertEncoding},
        {
            "Encoding": Dictionary(
                Differences=Array([65, Name("/g23")]), BaseEncoding=Name.WinAnsiEncoding
            )
        },
    ],
)
def test_truetype_encodings_left_alone(tmp_path: Path, extra: dict[str, Any]) -> None:
    res, _ = run(
        one_page(lambda p: font(p, "ArialMT", "TrueType", **extra, **widths(65, 667))), tmp_path
    )
    assert "which character" in res.pending[0].message


def test_truetype_without_widths(tmp_path: Path) -> None:
    res, _ = run(
        one_page(lambda p: font(p, "ArialMT", "TrueType", Encoding=Name.WinAnsiEncoding)), tmp_path
    )
    assert "how wide" in res.pending[0].message


def test_dingbats_get_to_unicode_and_keep_an_existing_one(tmp_path: Path) -> None:
    res, out = run(one_page(lambda p: font(p, "ZapfDingbats"), show(0x34)), tmp_path)
    assert not res.pending
    f = f1(out)
    assert f.FontDescriptor.Flags == 4
    assert b"<34> <2714>" in f.ToUnicode.read_bytes()

    def make(p: pikepdf.Pdf) -> Any:
        return font(p, "ZapfDingbats", ToUnicode=p.make_stream(b"mine"))

    res, out = run(one_page(make, show(0x34)), tmp_path)
    assert f1(out).ToUnicode.read_bytes() == b"mine"


def test_shared_font_and_one_copy_per_document(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p))
    shared = f1(pdf)
    second = add_page(pdf, show(65))
    second.Resources.Font.F1 = shared
    second.Resources.Font.F2 = font(pdf, Encoding=Name.WinAnsiEncoding)
    third = add_page(pdf, show(65))
    third.Resources.Font.F1 = font(
        pdf, "ArialMT", "Type1", Encoding=Name.WinAnsiEncoding, **widths(65, 667)
    )
    res, out = run(pdf, tmp_path)
    assert not res.pending
    programs = {
        out.pages[i].Resources.Font[name].FontDescriptor.FontFile3.objgen
        for i, name in ((0, "/F1"), (1, "/F1"), (1, "/F2"), (2, "/F1"))
    }
    assert len(programs) == 1
    assert len(res.changes) == 2  # Helvetica once, ArialMT once


def test_shared_descriptor_is_not_changed_for_the_other_font(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, show(65))
    desc = pdf.make_indirect(Dictionary(Type=Name.FontDescriptor, Flags=32))
    page.Resources.Font.F1 = font(pdf, FontDescriptor=desc)
    page.Resources.Font.F2 = font(pdf, "Verdana", "TrueType", FontDescriptor=desc)
    res, out = run(pdf, tmp_path)
    assert len(res.changes) == 1
    assert key_of(out.pages[0].Resources.Font.F2) is None


def test_form_default_resources_and_appearance(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p))
    dr = font(pdf, "ZapfDingbats")
    pdf.Root.AcroForm = Dictionary(Fields=Array(), DR=Dictionary(Font=Dictionary(ZaDb=dr)))
    ap_font = Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Courier)  # direct
    stream = pdf.make_stream(
        b"BT /C 9 Tf (a) Tj ET",
        Type=Name.XObject,
        Subtype=Name.Form,
        Resources=Dictionary(Font=Dictionary(C=ap_font)),
    )
    annot = Dictionary(Subtype=Name.Widget, AP=Dictionary(N=Dictionary(Yes=stream)))
    pdf.pages[0].obj.Annots = Array([pdf.make_indirect(annot)])
    res, out = run(pdf, tmp_path)
    assert not res.pending
    assert key_of(out.Root.AcroForm.DR.Font.ZaDb) == "/FontFile3"
    made = out.pages[0].Annots[0].AP.N.Yes.Resources.Font.C
    assert key_of(made) == "/FontFile3"


def test_idempotent_and_deterministic(tmp_path: Path) -> None:
    src = save(one_page(lambda p: font(p)), tmp_path / "in.pdf")
    a, b, c = (tmp_path / n for n in ("a.pdf", "b.pdf", "c.pdf"))
    run_pipeline([FontsPass()], src, a)
    run_pipeline([FontsPass()], src, b)
    assert a.read_bytes() == b.read_bytes()
    again = run_pipeline([FontsPass()], a, c)
    assert not again.changed and c.read_bytes() == a.read_bytes()


@pytest.mark.parametrize(
    "extra",
    [
        {"FirstChar": -5, "Widths": Array([667]), "LastChar": 0},
        {"FirstChar": 65, "Widths": Array([667] * 100_000), "LastChar": 99},
        {"FirstChar": 65, "Widths": Array([Name.x]), "LastChar": 65},
        {"Widths": pikepdf.String("x")},
        {"Encoding": Dictionary(Differences=Array([Name.A]))},
        {"Encoding": Dictionary(Differences=Array([10**9, Name.A]))},
        {"Encoding": Dictionary(Differences=Array([0] + [Name.A] * 10_000))},
        {"Encoding": pikepdf.String("x")},
    ],
)
def test_hostile_values(tmp_path: Path, extra: dict[str, Any]) -> None:
    res, out = run(one_page(lambda p: font(p, **extra)), tmp_path)
    assert not res.changes and len(res.pending) == 1
    assert key_of(f1(out)) is None


def test_cyclic_encoding(tmp_path: Path) -> None:
    def make(p: pikepdf.Pdf) -> Any:
        enc = p.make_indirect(Dictionary(Type=Name.Encoding))
        enc.BaseEncoding = enc
        return font(p, Encoding=enc)

    res, _ = run(one_page(make), tmp_path)
    assert not res.changes and res.pending


def test_runs_last() -> None:
    assert list(REGISTRY)[-1] == "fonts"


def test_names_that_are_not_text(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p))
    f1(pdf).BaseFont = pikepdf.Object.parse(b"/A#ff#fe")
    pdf.pages[0].Resources.Font.F2 = font(pdf, Encoding=pikepdf.Object.parse(b"/#ff"))
    res, _ = run(pdf, tmp_path)
    assert not res.changes


def test_appearance_without_resources(tmp_path: Path) -> None:
    pdf = one_page(lambda p: font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 667, 0)), show(65))
    stream = pdf.make_stream(b"BT /F9 12 Tf ET", Type=Name.XObject, Subtype=Name.Form)
    annot = Dictionary(Subtype=Name.Widget, AP=Dictionary(N=stream))
    pdf.pages[0].obj.Annots = Array([pdf.make_indirect(annot)])
    res, _ = run(pdf, tmp_path)
    assert not res.pending  # nothing is shown there, so 66 is still known to be unused


def test_a_missing_font_that_shows_nothing_is_not_reported(tmp_path: Path) -> None:
    def make(p: pikepdf.Pdf) -> Any:
        return font(p, "Tahoma", "TrueType", Encoding=Name.WinAnsiEncoding, **widths(65, 600))

    res, _ = run(one_page(make, ""), tmp_path)
    assert not res.pending and not res.changes
    res, _ = run(one_page(make, show(65)), tmp_path)
    assert res.pending


def delta(pdf: pikepdf.Pdf, base: str = "Helvetica-Bold") -> pikepdf.Object:
    """A font whose code 129 has no glyph in the free font."""
    names = Dictionary(BaseEncoding=Name.WinAnsiEncoding, Differences=Array([129, Name("/Delta1")]))
    return font(pdf, base, Encoding=names)


def test_form_without_resources_is_read_for_each_page(tmp_path: Path) -> None:
    pdf = new_pdf()
    form = pdf.make_stream(show(129).encode(), Type=Name.XObject, Subtype=Name.Form)
    for make in (lambda: font(pdf, Encoding=Name.WinAnsiEncoding), lambda: delta(pdf)):
        page = add_page(pdf, "/X Do")
        page.Resources.Font.F1 = make()
        page.Resources.XObject = Dictionary(X=form)
    assert all(p.Resources.objgen == (0, 0) for p in pdf.pages)
    res, out = run(pdf, tmp_path)
    assert key_of(out.pages[0].Resources.Font.F1) == "/FontFile3"
    assert key_of(out.pages[1].Resources.Font.F1) is None
    assert "Helvetica-Bold" in res.pending[0].message


@pytest.mark.parametrize("shown", [False, True])
def test_form_font_must_fit_what_a_person_can_type(tmp_path: Path, shown: bool) -> None:
    pdf = one_page(delta if shown else font)
    typed = f1(pdf) if shown else delta(pdf)
    pdf.Root.AcroForm = Dictionary(Fields=Array(), DR=Dictionary(Font=Dictionary(Helv=typed)))
    res, out = run(pdf, tmp_path)
    assert key_of(out.Root.AcroForm.DR.Font.Helv) is None
    assert len(res.pending) == int(shown)  # one that shows nothing is no news


def test_unused_font_with_other_widths_is_left_alone(tmp_path: Path) -> None:
    pdf = one_page(font)
    odd = widths(65, 100, 100)
    pdf.pages[0].Resources.Font.F2 = font(
        pdf, "Arial", "TrueType", Encoding=Name.WinAnsiEncoding, **odd
    )
    res, out = run(pdf, tmp_path)
    assert key_of(out.pages[0].Resources.Font.F2) is None
    assert not res.pending


def type3(pdf: pikepdf.Pdf, glyphs: int) -> pikepdf.Object:
    glyph = pdf.make_stream(b"0 0 d0")
    procs = Dictionary({f"/g{i}": glyph for i in range(glyphs)})
    return pdf.make_indirect(
        Dictionary(Type=Name.Font, Subtype=Name.Type3, CharProcs=procs, Resources=Dictionary())
    )


def test_type3_glyphs_are_listed_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_fontuse, "MAX_ENTRIES", 1000)
    pdf = one_page(font)
    shared = type3(pdf, 200)
    forms = Dictionary()
    for i in range(50):
        own = Dictionary(Font=Dictionary(T=shared))
        forms[f"/X{i}"] = pdf.make_stream(b"", Subtype=Name.Form, Resources=own)
    pdf.pages[0].Resources.XObject = forms
    assert used_codes(pdf) == {f1(pdf).objgen: {65, 66}}


def test_too_many_names_means_not_known(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_fontuse, "MAX_ENTRIES", 100)
    pdf = one_page(font)
    pdf.pages[0].Resources.Font.T = type3(pdf, 200)
    assert used_codes(pdf) is None


def test_form_that_draws_itself_ends() -> None:
    pdf = one_page(font, "/X Do")
    form = pdf.make_stream(show(67).encode() + b" /X Do", Subtype=Name.Form)
    pdf.pages[0].Resources.XObject = Dictionary(X=form)
    assert used_codes(pdf) == {f1(pdf).objgen: {67}}


def test_form_font_must_also_fit_what_is_shown(tmp_path: Path) -> None:
    def make(p: pikepdf.Pdf) -> Any:
        return font(p, Encoding=Name.WinAnsiEncoding, **widths(65, 667))

    pdf = one_page(make, show(66))  # outside the widths
    pdf.Root.AcroForm = Dictionary(Fields=Array(), DR=Dictionary(Font=Dictionary(Helv=f1(pdf))))
    res, _ = run(pdf, tmp_path)
    assert "other letter widths" in res.pending[0].message

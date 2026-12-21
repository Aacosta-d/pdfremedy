from __future__ import annotations

import zlib
from pathlib import Path
from typing import Any, ClassVar

import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from pdfremedy.core.guards import Limits, check_allowed
from pdfremedy.core.model import Context, PassResult, Rejected


def _base(path: Path, pages: int = 1) -> pikepdf.Pdf:
    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(200, 200))
    return pdf


def _sig_field(pdf: pikepdf.Pdf, *, ft: bool = True, value: object = True) -> pikepdf.Object:
    d = Dictionary(T=String("s"))
    if ft:
        d.FT = Name.Sig
    if value is True:
        d.V = Dictionary(Type=Name.Sig, Filter=Name.Adobe_PPKLite)
    elif value is not None:
        d.V = value  # type: ignore[assignment]
    return pdf.make_indirect(d)


def _check(pdf: pikepdf.Pdf, tmp_path: Path, limits: Limits | None = None) -> None:
    p = tmp_path / "x.pdf"
    pdf.save(p, preserve_pdfa=False, fix_metadata_version=False)  # keep test metadata as made
    with pikepdf.open(p) as again:
        check_allowed(p, again, limits or Limits())


def test_plain_file_is_allowed(tmp_path: Path) -> None:
    _check(_base(tmp_path), tmp_path)


def test_signed_field_is_rejected(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    pdf.Root.AcroForm = Dictionary(Fields=Array([_sig_field(pdf)]), SigFlags=3)
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_signed_field_nested_in_kids_and_inherited_ft(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    child = pdf.make_indirect(Dictionary(T=String("c"), V=Dictionary(Type=Name.Sig)))
    parent = pdf.make_indirect(Dictionary(FT=Name.Sig, Kids=Array([child])))
    pdf.Root.AcroForm = Dictionary(Fields=Array([parent]))
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_sigflags_alone_or_empty_signature_field_is_allowed(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    empty = _sig_field(pdf, value=None)
    pdf.Root.AcroForm = Dictionary(Fields=Array([empty]), SigFlags=3)
    _check(pdf, tmp_path)


def test_text_field_with_v_dict_is_not_a_signature(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    f = pdf.make_indirect(Dictionary(FT=Name.Tx, V=Dictionary()))
    pdf.Root.AcroForm = Dictionary(Fields=Array([f]))
    _check(pdf, tmp_path)


def _widget(pdf: pikepdf.Pdf, **kw: object) -> pikepdf.Object:
    d = Dictionary(Type=Name.Annot, Subtype=Name.Widget, Rect=[0, 0, 10, 10])
    for k, v in kw.items():
        d[f"/{k}"] = v  # type: ignore[assignment]
    return pdf.make_indirect(d)


def _on_page(pdf: pikepdf.Pdf, annot: object) -> None:
    pdf.pages[0].obj.Annots = Array([annot])


def test_signed_widget_only_in_page_annots_is_rejected(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    _on_page(pdf, _widget(pdf, FT=Name.Sig, V=Dictionary(Type=Name.Sig)))
    pdf.Root.AcroForm = Dictionary(Fields=Array([]))
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_signed_widget_with_acroform_without_fields_is_rejected(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    _on_page(pdf, _widget(pdf, FT=Name.Sig, V=Dictionary(Type=Name.Sig)))
    pdf.Root.AcroForm = Dictionary(SigFlags=3)
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_signed_widget_with_no_acroform_is_rejected(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    _on_page(pdf, _widget(pdf, FT=Name.Sig, V=Dictionary(Type=Name.Sig)))
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_widget_inherits_signature_from_parent(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    parent = pdf.make_indirect(Dictionary(FT=Name.Sig, V=Dictionary(Type=Name.Sig)))
    _on_page(pdf, _widget(pdf, Parent=parent))
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_unsigned_widget_on_page_is_allowed(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    _on_page(pdf, _widget(pdf, FT=Name.Sig))
    _check(pdf, tmp_path)


@pytest.mark.parametrize("marker", [{"Type": Name.Sig}, {"ByteRange": Array([0, 1, 2, 3])}])
def test_field_value_that_is_a_signature_without_ft(tmp_path: Path, marker: dict) -> None:  # type: ignore[type-arg]
    pdf = _base(tmp_path)
    f = pdf.make_indirect(Dictionary(T=String("x"), V=Dictionary(**marker)))
    pdf.Root.AcroForm = Dictionary(Fields=Array([f]))
    with pytest.raises(Rejected, match="signed"):
        _check(pdf, tmp_path)


def test_form_too_deep_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfremedy.core import guards

    monkeypatch.setattr(guards, "MAX_FIELD_DEPTH", 3)
    pdf = _base(tmp_path)
    node = Dictionary(T=String("leaf"))
    for _ in range(6):
        node = Dictionary(Kids=Array([node]))
    pdf.Root.AcroForm = Dictionary(Fields=Array([node]))
    with pytest.raises(Rejected, match="form too deep to check for signatures"):
        _check(pdf, tmp_path)


def test_too_many_fields_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfremedy.core import guards

    monkeypatch.setattr(guards, "MAX_FIELDS", 5)
    pdf = _base(tmp_path)
    pdf.Root.AcroForm = Dictionary(
        Fields=Array([pdf.make_indirect(Dictionary(T=String(str(i)))) for i in range(10)])
    )
    with pytest.raises(Rejected, match="form too deep to check for signatures"):
        _check(pdf, tmp_path)


@pytest.mark.parametrize("key", ["/DocMDP", "/UR3"])
def test_perms_is_rejected(tmp_path: Path, key: str) -> None:
    pdf = _base(tmp_path)
    pdf.Root.Perms = Dictionary({key: Dictionary()})
    with pytest.raises(Rejected, match="Perms"):
        _check(pdf, tmp_path)


def test_cyclic_kids_terminate(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    a = pdf.make_indirect(Dictionary(T=String("a")))
    a.Kids = Array([a])
    pdf.Root.AcroForm = Dictionary(Fields=Array([a]))
    _check(pdf, tmp_path)


def test_wrong_types_do_not_crash(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    pdf.Root.AcroForm = Dictionary(Fields=Array([1, "x", Name.Foo, Dictionary(Kids=7)]))
    pdf.Root.Perms = 5
    _check(pdf, tmp_path)
    pdf.Root.AcroForm = 3
    _check(pdf, tmp_path)


def test_page_limit(tmp_path: Path) -> None:
    pdf = _base(tmp_path, pages=3)
    with pytest.raises(Rejected, match="pages"):
        _check(pdf, tmp_path, Limits(max_pages=2))
    _check(pdf, tmp_path, Limits(max_pages=None))


def test_size_limit_checked_before_opening(tmp_path: Path) -> None:
    from pdfremedy.core.pipeline import run_pipeline

    junk = tmp_path / "junk.pdf"
    junk.write_bytes(b"x" * 100)
    with pytest.raises(Rejected, match="bytes"):
        run_pipeline([_Noop()], junk, tmp_path / "o.pdf", limits=Limits(max_bytes=10))


def test_password_needed(tmp_path: Path) -> None:
    from pdfremedy.core.pipeline import run_pipeline

    pdf = _base(tmp_path)
    src = tmp_path / "pw.pdf"
    pdf.save(src, encryption=pikepdf.Encryption(owner="o", user="u", R=6))
    with pytest.raises(Rejected, match="password"):
        run_pipeline([_Noop()], src, tmp_path / "o.pdf")


class _Noop:
    name: ClassVar[str] = "noop"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        raise AssertionError("must not run")


def _stream(pdf: pikepdf.Pdf, size: int, flate: bool = True, **keys: Any) -> pikepdf.Stream:
    """A stream that inflates to ``size`` bytes. Flate-compressed by default, like a real bomb."""
    data = b" " * size
    if flate:
        s = pdf.make_stream(zlib.compress(data, 9), Filter=Name.FlateDecode)
    else:
        s = pdf.make_stream(data)
    for k, v in keys.items():
        s[f"/{k}"] = v
    return s


def _font(pdf: pikepdf.Pdf, **keys: Any) -> None:
    """A font on page 1 with the given keys; FontFile* keys go in its descriptor."""
    font = Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name.X)
    desc = Dictionary(Type=Name.FontDescriptor, FontName=Name.X)
    for k, v in keys.items():
        (desc if k.startswith("FontFile") else font)[f"/{k}"] = v
    font.FontDescriptor = pdf.make_indirect(desc)
    pdf.pages[0].obj.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))


@pytest.fixture
def small_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfremedy.core import guards

    monkeypatch.setattr(guards, "MAX_STREAM_BYTES", 10_000)
    monkeypatch.setattr(guards, "MAX_STREAMS_BYTES", 15_000)


@pytest.mark.usefixtures("small_limits")
@pytest.mark.parametrize("key", ["FontFile2", "ToUnicode", "Encoding"])
def test_font_stream_that_inflates_too_much_is_rejected(tmp_path: Path, key: str) -> None:
    pdf = _base(tmp_path)
    _font(pdf, **{key: _stream(pdf, 50_000)})
    with pytest.raises(Rejected, match="inflates"):
        _check(pdf, tmp_path)
    pdf = _base(tmp_path)
    _font(pdf, **{key: _stream(pdf, 9_000)})
    _check(pdf, tmp_path)


@pytest.mark.usefixtures("small_limits")
@pytest.mark.parametrize(
    "disguise",
    [{}, {"Subtype": Name.Form}, {"Subtype": Name.Image}, {"Type": Name.EmbeddedFile}],
)
def test_metadata_bomb_is_rejected_whatever_it_says_it_is(
    tmp_path: Path, disguise: dict[str, Any]
) -> None:
    pdf = _base(tmp_path)
    pdf.Root.Metadata = _stream(pdf, 50_000, Type=Name.Metadata, Subtype=Name.XML)
    for k, v in disguise.items():
        pdf.Root.Metadata[f"/{k}"] = v
    with pytest.raises(Rejected, match="inflates"):
        _check(pdf, tmp_path)


@pytest.mark.usefixtures("small_limits")
def test_metadata_bomb_that_is_also_page_content_is_rejected(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    bomb = _stream(pdf, 50_000)
    pdf.pages[0].obj.Contents = bomb
    pdf.pages[0].obj.Metadata = bomb
    with pytest.raises(Rejected, match="inflates"):
        _check(pdf, tmp_path)


@pytest.mark.usefixtures("small_limits")
def test_font_streams_together_over_the_document_limit_are_rejected(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    _font(pdf, FontFile2=_stream(pdf, 9_000), ToUnicode=_stream(pdf, 9_000))
    with pytest.raises(Rejected, match="inflate"):
        _check(pdf, tmp_path)


@pytest.mark.usefixtures("small_limits")
def test_streams_nothing_reads_whole_are_not_counted(tmp_path: Path) -> None:
    """Page content and forms have per-page limits that skip the page; images, ICC profiles
    and attachments are never read whole."""
    pdf = _base(tmp_path)
    page = pdf.pages[0].obj
    page.Contents = _stream(pdf, 50_000)
    icc = _stream(pdf, 50_000, N=3)
    img = _stream(pdf, 50_000, Type=Name.XObject, Subtype=Name.Image, Width=1, Height=50_000)
    img.ColorSpace, img.BitsPerComponent = Array([Name.ICCBased, icc]), 8
    form = _stream(pdf, 50_000, Type=Name.XObject, Subtype=Name.Form, BBox=Array([0, 0, 1, 1]))
    page.Resources = Dictionary(XObject=Dictionary(Im=img, Fm=form))
    _check(pdf, tmp_path)


@pytest.mark.usefixtures("small_limits")
def test_metadata_with_an_identity_crypt_filter_is_measured_not_refused(tmp_path: Path) -> None:
    """Encrypted files that leave XMP in clear mark it with /Crypt /Identity."""
    pdf = _base(tmp_path)
    xmp = _stream(pdf, 2_000, Type=Name.Metadata, Subtype=Name.XML)
    xmp.Filter = Array([Name.Crypt, Name.FlateDecode])
    xmp.DecodeParms = Array([Dictionary(Name=Name.Identity), Dictionary()])
    pdf.Root.Metadata = xmp
    _check(pdf, tmp_path)


@pytest.mark.usefixtures("small_limits")
def test_unreadable_filter_on_a_font_stream_is_refused(tmp_path: Path) -> None:
    pdf = _base(tmp_path)
    _font(pdf, FontFile2=pdf.make_stream(b"x" * 100, Filter=Name.DCTDecode))
    with pytest.raises(Rejected, match="inflates"):
        _check(pdf, tmp_path)

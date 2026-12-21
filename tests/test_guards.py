from __future__ import annotations

from pathlib import Path
from typing import ClassVar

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


def _with_streams(pdf: pikepdf.Pdf, **kinds: int) -> pikepdf.Pdf:
    """Add streams of the given decoded sizes: font file, ToUnicode, metadata, image, form,
    page content, attachment."""
    page = pdf.pages[0].obj
    blob = {k: pdf.make_stream(b" " * n) for k, n in kinds.items()}
    if "fontfile" in blob or "tounicode" in blob:
        font = Dictionary(Type=Name.Font, Subtype=Name.TrueType, BaseFont=Name.X)
        if "fontfile" in blob:
            font.FontDescriptor = Dictionary(Type=Name.FontDescriptor, FontFile2=blob["fontfile"])
        if "tounicode" in blob:
            font.ToUnicode = blob["tounicode"]
        page.Resources = Dictionary(Font=Dictionary(F1=pdf.make_indirect(font)))
    if "metadata" in blob:
        blob["metadata"].Type = Name.Metadata
        blob["metadata"].Subtype = Name.XML
        pdf.Root.Metadata = blob["metadata"]
    if "image" in blob:
        img = blob["image"]
        img.Type, img.Subtype, img.Width, img.Height = Name.XObject, Name.Image, 1, kinds["image"]
        img.ColorSpace, img.BitsPerComponent = Name.DeviceGray, 8
        page.Resources = Dictionary(XObject=Dictionary(Im=img))
    if "form" in blob:
        blob["form"].Type, blob["form"].Subtype = Name.XObject, Name.Form
        blob["form"].BBox = Array([0, 0, 1, 1])
        page.Resources = Dictionary(XObject=Dictionary(Fm=blob["form"]))
    if "content" in blob:
        page.Contents = blob["content"]
    if "attachment" in blob:
        blob["attachment"].Type = Name.EmbeddedFile
        pdf.Root.Names = Dictionary(
            EmbeddedFiles=Dictionary(
                Names=Array(
                    [
                        String("a"),
                        Dictionary(Type=Name.Filespec, EF=Dictionary(F=blob["attachment"])),
                    ]
                )
            )
        )
    return pdf


@pytest.mark.parametrize("kind", ["fontfile", "tounicode", "metadata"])
def test_stream_that_inflates_too_much_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from pdfremedy.core import guards

    monkeypatch.setattr(guards, "MAX_STREAM_BYTES", 1000)
    with pytest.raises(Rejected, match="inflates"):
        _check(_with_streams(_base(tmp_path), **{kind: 5000}), tmp_path)
    _check(_with_streams(_base(tmp_path), **{kind: 900}), tmp_path)


def test_streams_together_over_the_document_limit_are_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.core import guards

    monkeypatch.setattr(guards, "MAX_STREAM_BYTES", 1000)
    monkeypatch.setattr(guards, "MAX_STREAMS_BYTES", 1500)
    with pytest.raises(Rejected, match="inflate"):
        _check(_with_streams(_base(tmp_path), fontfile=900, tounicode=900), tmp_path)
    _check(_with_streams(_base(tmp_path), fontfile=700, tounicode=700), tmp_path)


@pytest.mark.parametrize("kind", ["image", "form", "content", "attachment"])
def test_large_images_pages_and_attachments_are_not_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Page content and forms have their own per-page limits (pages are skipped, not the file),
    images are never decoded and attachments are never read."""
    from pdfremedy.core import guards

    monkeypatch.setattr(guards, "MAX_STREAM_BYTES", 1000)
    monkeypatch.setattr(guards, "MAX_STREAMS_BYTES", 1000)
    _check(_with_streams(_base(tmp_path), **{kind: 5000}), tmp_path)

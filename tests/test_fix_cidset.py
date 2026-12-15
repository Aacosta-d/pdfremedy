from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
from builders import add_page, new_pdf, save
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes.cidset import CidSetPass


def descriptor(pdf: pikepdf.Pdf, cidset: Any = True, **extra: Any) -> pikepdf.Dictionary:
    d = Dictionary(Type=Name.FontDescriptor, FontName=Name.ABCDEF_Test, Flags=4, **extra)
    if cidset is True:
        d.CIDSet = pdf.make_stream(b"\xff\x00")
    elif cidset is not None:
        d.CIDSet = cidset
    return d


def type0(pdf: pikepdf.Pdf, desc: Any, *, direct_font: bool = False) -> pikepdf.Object:
    cid = Dictionary(
        Type=Name.Font,
        Subtype=Name.CIDFontType2,
        BaseFont=Name.ABCDEF_Test,
        FontDescriptor=desc,
    )
    cid = cid if direct_font else pdf.make_indirect(cid)
    return pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type0,
            BaseFont=Name.ABCDEF_Test,
            Encoding=Name.Identity_H,
            DescendantFonts=Array([cid]),
        )
    )


def doc(*fonts: Any) -> pikepdf.Pdf:
    pdf = new_pdf()
    page = add_page(pdf, "BT /F1 9 Tf (a) Tj ET")
    for i, f in enumerate(fonts):
        page.Resources.Font[f"C{i}"] = f
    return pdf


def _run(pdf: pikepdf.Pdf, tmp_path: Path) -> PipelineResult:
    return run_pipeline([CidSetPass()], save(pdf, tmp_path / "a.pdf"), tmp_path / "out.pdf")


def _count_cidsets(path: Path) -> int:
    n = 0
    with pikepdf.open(path) as pdf:
        for obj in pdf.objects:
            if isinstance(obj, pikepdf.Dictionary | pikepdf.Stream) and "/CIDSet" in obj:
                n += 1
    return n


def test_removes_cidset_from_indirect_descriptor(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, pdf.make_indirect(descriptor(pdf)))
    res = _run(pdf, tmp_path)
    assert res.changed
    assert _count_cidsets(tmp_path / "out.pdf") == 0


def test_removes_cidset_from_direct_descriptor_in_direct_font(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, descriptor(pdf), direct_font=True)
    assert _run(pdf, tmp_path).changed
    assert _count_cidsets(tmp_path / "out.pdf") == 0


def test_shared_descriptor_counted_once(tmp_path: Path) -> None:
    pdf = doc()
    desc = pdf.make_indirect(descriptor(pdf))
    pdf.pages[0].Resources.Font.C0 = type0(pdf, desc)
    pdf.pages[0].Resources.Font.C1 = type0(pdf, desc)
    res = _run(pdf, tmp_path)
    assert "1 font descriptor" in res.results["cidset"].changes[0].message


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, pdf.make_indirect(descriptor(pdf)))
    _run(pdf, tmp_path)
    assert not run_pipeline([CidSetPass()], tmp_path / "out.pdf", None).changed


def test_wrong_typed_cidset_is_removed_too(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, pdf.make_indirect(descriptor(pdf, cidset=42)))
    assert _run(pdf, tmp_path).changed
    assert _count_cidsets(tmp_path / "out.pdf") == 0


def test_descriptor_without_cidset_is_a_no_op(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, pdf.make_indirect(descriptor(pdf, cidset=None)))
    assert not _run(pdf, tmp_path).changed


def test_other_dictionaries_with_a_cidset_key_are_not_touched(tmp_path: Path) -> None:
    pdf = doc()
    pdf.Root.Custom = Dictionary(CIDSet=pdf.make_stream(b"x"), Note="not a font")
    pdf.Root.Other = Dictionary(Type=Name.Pattern, CIDSet=1)
    res = _run(pdf, tmp_path)
    assert not res.changed
    with pikepdf.open(tmp_path / "out.pdf") as out:
        assert "/CIDSet" in out.Root.Custom
        assert "/CIDSet" in out.Root.Other


def test_pdfa1_claim_skips_and_reports(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, pdf.make_indirect(descriptor(pdf)))
    xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/'
        b'22-rdf-syntax-ns#"><rdf:Description xmlns:pdfaid="http://www.aiim.org/pdfa/ns/id/" '
        b'pdfaid:part="1" pdfaid:conformance="B"/></rdf:RDF></x:xmpmeta>'
    )
    pdf.Root.Metadata = pdf.make_stream(xmp, Type=Name.Metadata, Subtype=Name.XML)
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "PDF/A-1" in res.results["cidset"].pending[0].message
    assert _count_cidsets(tmp_path / "out.pdf") == 1


def test_pdfa2_claim_does_not_skip(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = type0(pdf, pdf.make_indirect(descriptor(pdf)))
    xmp = b"<pdfaid:part>2</pdfaid:part>"
    pdf.Root.Metadata = pdf.make_stream(xmp, Type=Name.Metadata, Subtype=Name.XML)
    assert _run(pdf, tmp_path).changed


def test_cycles_terminate(tmp_path: Path) -> None:
    pdf = doc()
    desc = pdf.make_indirect(descriptor(pdf))
    desc.Self = desc
    font = type0(pdf, desc)
    font.Parent = font
    pdf.pages[0].Resources.Font.C0 = font
    assert _run(pdf, tmp_path).changed


def test_wrong_types_around_fonts(tmp_path: Path) -> None:
    pdf = doc()
    pdf.pages[0].Resources.Font.C0 = Dictionary(
        Type=Name.Font, Subtype=Name.Type0, DescendantFonts=7, FontDescriptor="x"
    )
    pdf.pages[0].Resources.Font.C1 = 3
    assert not _run(pdf, tmp_path).changed

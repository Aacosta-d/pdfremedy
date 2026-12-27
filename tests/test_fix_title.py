from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import (
    EN,
    add_page,
    new_pdf,
    paragraph,
    save,
    set_info,
    set_xmp,
    text_ops,
    title_page,
)
from hypothesis import given
from hypothesis import strategies as st
from pikepdf import Dictionary, Name

from pdfremedy.core.model import Context, Options
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes import _title
from pdfremedy.fixes.title import TitlePass

TITLE = "Annual Report on Public Transport"


def _doc(content: str | None = None, lang: str | None = "en") -> pikepdf.Pdf:
    pdf = new_pdf()
    add_page(pdf, title_page() if content is None else content)
    if lang is not None:
        pdf.Root.Lang = pikepdf.String(lang)
    return pdf


def _run(
    pdf: pikepdf.Pdf, tmp_path: Path, name: str = "doc.pdf", title: str | None = None
) -> PipelineResult:
    return run_pipeline(
        [TitlePass()],
        save(pdf, tmp_path / name),
        tmp_path / "out.pdf",
        options=Options(title=title),
    )


def _state(path: Path) -> dict[str, Any]:
    with pikepdf.open(path) as pdf:
        out: dict[str, Any] = {}
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as m:
            out["dc"] = m.get("dc:title")
            out["xmp"] = dict(m)
        info = pdf.trailer.get("/Info")
        out["info"] = None if info is None or "/Title" not in info else str(info.Title)
        out["info_keys"] = [] if info is None else sorted(info.keys())
        vp = pdf.Root.get("/ViewerPreferences")
        out["ddt"] = None if vp is None else vp.get("/DisplayDocTitle")
        return out


def test_page_one_is_only_suggested_never_written(tmp_path: Path) -> None:
    res = _run(_doc(), tmp_path)
    assert not res.changed
    note = res.results["title"].pending[0].message
    assert note == (
        f"No usable title. Page 1 suggests '{TITLE}'; to use it, run again with --title '{TITLE}'."
    )


def test_title_option_writes_xmp_info_and_display_flag(tmp_path: Path) -> None:
    res = _run(_doc(), tmp_path, title=TITLE)
    assert res.changed
    st_ = _state(tmp_path / "out.pdf")
    assert st_["dc"] == TITLE
    assert st_["info"] == TITLE
    assert st_["ddt"] is True


def test_title_option_overrides_a_good_title(tmp_path: Path) -> None:
    pdf = _doc()
    set_info(pdf, "An older good title")
    set_xmp(pdf, dc__title="An older good title")
    _run(pdf, tmp_path, title="The one I want")
    st_ = _state(tmp_path / "out.pdf")
    assert st_["dc"] == st_["info"] == "The one I want"


def test_title_option_is_normalized_and_idempotent(tmp_path: Path) -> None:
    _run(_doc(), tmp_path, title="  Spaced   title ")
    assert _state(tmp_path / "out.pdf")["dc"] == "Spaced title"
    again = run_pipeline(
        [TitlePass()],
        tmp_path / "out.pdf",
        tmp_path / "again.pdf",
        options=Options(title="Spaced title"),
    )
    assert not again.changed


def test_title_option_needs_a_language(tmp_path: Path) -> None:
    res = _run(_doc(lang=None), tmp_path, title=TITLE)
    assert not res.changed
    assert "--lang" in res.results["title"].pending[0].message


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201, "a\x07b", "a\nb"])
def test_invalid_title_option_is_refused(tmp_path: Path, bad: str) -> None:
    with pytest.raises(ValueError, match="--title"):
        _run(_doc(), tmp_path, title=bad)


def _alt_xmp(pdf: pikepdf.Pdf, entries: dict[str, str]) -> None:
    lis = "".join(f'<rdf:li xml:lang="{k}">{v}</rdf:li>' for k, v in entries.items())
    xml = (
        '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f"<dc:title><rdf:Alt>{lis}</rdf:Alt></dc:title></rdf:Description></rdf:RDF></x:xmpmeta>"
        '<?xpacket end="w"?>'
    )
    pdf.Root.Metadata = pdf.make_stream(xml.encode(), Type=Name.Metadata, Subtype=Name.XML)


def _alts_of(path: Path) -> dict[str, str]:
    with pikepdf.open(path) as pdf:
        return _title.alt_titles(pdf.Root.Metadata.read_bytes())


def test_language_entry_replaces_a_placeholder_default_and_others_are_kept(
    tmp_path: Path,
) -> None:
    pdf = _doc(lang="es-MX")
    _alt_xmp(pdf, {"x-default": "untitled", "es": "Informe anual", "fr": "Rapport annuel"})
    res = _run(pdf, tmp_path)
    assert res.changed
    assert _alts_of(tmp_path / "out.pdf") == {
        "x-default": "Informe anual",
        "es": "Informe anual",
        "fr": "Rapport annuel",
    }
    assert _state(tmp_path / "out.pdf")["info"] == "Informe anual"


def test_missing_default_uses_the_entry_for_the_language(tmp_path: Path) -> None:
    pdf = _doc(lang="es")
    _alt_xmp(pdf, {"es": "Informe anual", "de": "Jahresbericht"})
    _run(pdf, tmp_path)
    alts = _alts_of(tmp_path / "out.pdf")
    assert alts["x-default"] == "Informe anual"
    assert alts["de"] == "Jahresbericht"


def test_good_entries_only_in_other_languages_are_left_alone_and_reported(
    tmp_path: Path,
) -> None:
    pdf = _doc(lang="en")
    _alt_xmp(pdf, {"x-default": "untitled", "fr": "Rapport annuel"})
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "other languages" in res.results["title"].pending[0].message


def test_title_option_keeps_other_alt_entries(tmp_path: Path) -> None:
    pdf = _doc(lang="en")
    _alt_xmp(pdf, {"x-default": "untitled", "fr": "Rapport annuel"})
    _run(pdf, tmp_path, title="Annual report")
    assert _alts_of(tmp_path / "out.pdf") == {"x-default": "Annual report", "fr": "Rapport annuel"}


def test_entities_in_xmp_are_not_expanded() -> None:
    xml = (
        b'<?xml version="1.0"?><!DOCTYPE r [<!ENTITY e SYSTEM "file:///etc/passwd">]>'
        b'<r xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#" '
        b'xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title><rdf:Alt>'
        b"<rdf:li>&e;</rdf:li></rdf:Alt></dc:title></r>"
    )
    assert "root:" not in "".join(_title.alt_titles(xml).values())


@pytest.mark.parametrize("encoding", ["utf-8", "utf-16-le", "utf-16-be"])
def test_xmp_with_a_dtd_is_left_alone(tmp_path: Path, encoding: str) -> None:
    """XMP forbids DTDs. An unexpanded entity must not end up in /Info/Title as "&e;"."""
    pdf = _doc(lang="en")
    _alt_xmp(pdf, {"x-default": "Annual &e; report"})
    xml = pdf.Root.Metadata.read_bytes().replace(
        b"<x:xmpmeta", b'<!DOCTYPE r [<!ENTITY e SYSTEM "file:///etc/passwd">]><x:xmpmeta', 1
    )
    xml = xml.decode("utf-8").encode(encoding)
    pdf.Root.Metadata = pdf.make_stream(xml, Type=Name.Metadata, Subtype=Name.XML)
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert any("DTD" in n.message for n in res.results["title"].pending)
    with pikepdf.open(tmp_path / "out.pdf") as out:
        assert "/Title" not in out.docinfo


def test_does_not_stamp_producer_or_dates(tmp_path: Path) -> None:
    _run(_doc(), tmp_path, title=TITLE)
    st_ = _state(tmp_path / "out.pdf")
    assert st_["info_keys"] == ["/Title"]
    assert not any("Producer" in k or "MetadataDate" in k or "ModifyDate" in k for k in st_["xmp"])


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    _run(_doc(), tmp_path, title=TITLE)
    again = run_pipeline([TitlePass()], tmp_path / "out.pdf", tmp_path / "again.pdf")
    assert not again.changed


def test_merges_consecutive_lines_of_the_same_size(tmp_path: Path) -> None:
    content = (
        text_ops(["Public Transport", "in the Northern Region"], size=24, top=740)
        + "\n"
        + text_ops(paragraph(EN, 1500)[:10], size=10, top=600)
    )
    res = _run(_doc(content), tmp_path)
    assert "Public Transport in the Northern Region" in res.results["title"].pending[0].message


@pytest.mark.parametrize(
    "placeholder",
    [
        "Microsoft Word - report.docx",
        "Microsoft PowerPoint - slides",
        "untitled",
        "Untitled Document 3",
        "Document1",
        "PowerPoint Presentation",
        "Slide 1",
        "report_final.doc",
        "budget.xlsx",
        "scan.PDF",
        "brochure.indd",
        "doc",
        "   ",
        "12345",
        "doc",
    ],
)
def test_placeholder_titles_are_replaced(tmp_path: Path, placeholder: str) -> None:
    pdf = _doc()
    set_info(pdf, placeholder)
    set_xmp(pdf, dc__title=placeholder)
    assert _run(pdf, tmp_path, title=TITLE).changed
    assert _state(tmp_path / "out.pdf")["dc"] == TITLE


def test_file_name_as_title_is_a_placeholder(tmp_path: Path) -> None:
    pdf = _doc()
    set_info(pdf, "my_report-2021")
    assert _run(pdf, tmp_path, name="my_report-2021.pdf", title=TITLE).changed
    assert _state(tmp_path / "out.pdf")["dc"] == TITLE


def test_good_info_title_is_kept_and_copied_to_xmp(tmp_path: Path) -> None:
    pdf = _doc()
    set_info(pdf, "A Real Title")
    _run(pdf, tmp_path)
    st_ = _state(tmp_path / "out.pdf")
    assert st_["dc"] == st_["info"] == "A Real Title"
    assert st_["ddt"] is True


def test_dc_title_wins_over_info_and_info_is_synced(tmp_path: Path) -> None:
    pdf = _doc()
    set_info(pdf, "Old Info Title")
    set_xmp(pdf, dc__title="XMP Title")
    _run(pdf, tmp_path)
    st_ = _state(tmp_path / "out.pdf")
    assert st_["dc"] == st_["info"] == "XMP Title"


def test_good_title_everywhere_only_needs_the_display_flag(tmp_path: Path) -> None:
    pdf = _doc()
    set_info(pdf, "A Real Title")
    set_xmp(pdf, dc__title="A Real Title")
    res = _run(pdf, tmp_path)
    assert [n.message for n in res.results["title"].changes] == ["Set DisplayDocTitle to true."]


def test_control_characters_and_newlines_are_collapsed(tmp_path: Path) -> None:
    pdf = _doc()
    set_info(pdf, "Line one\nline\ttwo\x00 end")
    _run(pdf, tmp_path)
    st_ = _state(tmp_path / "out.pdf")
    assert st_["dc"] == st_["info"] == "Line one line two end"


@pytest.mark.parametrize("bad", ["﻿Title here", "Ã©xito en la vida", "þÿTitle", "-- 12 --", "��"])
def test_bom_mojibake_and_non_letters_are_not_good(bad: str) -> None:
    assert not _title.is_good_title(bad)


def test_other_xmp_content_is_preserved(tmp_path: Path) -> None:
    pdf = _doc()
    set_xmp(pdf, xmp__CreatorTool="Writer", dc__creator=["Ana"], dc__description="About")
    _run(pdf, tmp_path, title=TITLE)
    xmp = _state(tmp_path / "out.pdf")["xmp"]
    assert xmp["{http://ns.adobe.com/xap/1.0/}CreatorTool"] == "Writer"
    assert xmp["{http://purl.org/dc/elements/1.1/}creator"] == ["Ana"]
    assert xmp["{http://purl.org/dc/elements/1.1/}description"] == "About"
    assert xmp["{http://purl.org/dc/elements/1.1/}title"] == TITLE


def test_other_viewer_preferences_are_preserved(tmp_path: Path) -> None:
    pdf = _doc()
    pdf.Root.ViewerPreferences = Dictionary(HideToolbar=True, DisplayDocTitle=False)
    _run(pdf, tmp_path, title=TITLE)
    with pikepdf.open(tmp_path / "out.pdf") as out:
        assert out.Root.ViewerPreferences.HideToolbar is True
        assert out.Root.ViewerPreferences.DisplayDocTitle is True


def test_without_lang_a_good_title_only_gets_the_display_flag(tmp_path: Path) -> None:
    pdf = _doc(lang=None)
    set_xmp(pdf, dc__title="A Real Title")
    res = _run(pdf, tmp_path)
    st_ = _state(tmp_path / "out.pdf")
    assert st_["ddt"] is True
    assert st_["info"] is None
    assert any("--lang" in n.message for n in res.results["title"].pending)


def test_without_lang_nothing_else_changes(tmp_path: Path) -> None:
    res = _run(_doc(lang=None), tmp_path)
    assert not res.changed
    assert "--lang" in res.results["title"].pending[0].message
    assert (tmp_path / "out.pdf").read_bytes() == (tmp_path / "doc.pdf").read_bytes()


def test_info_title_alone_without_lang_is_not_enough(tmp_path: Path) -> None:
    pdf = _doc(lang=None)
    set_info(pdf, "A Real Title")
    assert not _run(pdf, tmp_path).changed


def test_malformed_xmp_is_left_alone(tmp_path: Path) -> None:
    pdf = _doc()
    pdf.Root.Metadata = pdf.make_stream(b"<x:xmpmeta><broken", Type=Name.Metadata, Subtype=Name.XML)
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "XMP" in res.results["title"].pending[0].message


def test_metadata_of_the_wrong_type_is_left_alone(tmp_path: Path) -> None:
    pdf = _doc()
    pdf.Root.Metadata = pikepdf.Array([1])
    res = TitlePass().apply(pdf, Context(source=tmp_path / "x.pdf"))
    assert not res.changed
    assert res.pending


def test_viewer_preferences_of_the_wrong_type(tmp_path: Path) -> None:
    pdf = _doc()
    pdf.Root.ViewerPreferences = pikepdf.Array([1])
    res = TitlePass().apply(pdf, Context(source=tmp_path / "x.pdf"))
    assert any("ViewerPreferences" in n.message for n in res.pending)
    assert pdf.Root.ViewerPreferences == pikepdf.Array([1])


def test_info_of_the_wrong_type_is_left_alone(tmp_path: Path) -> None:
    pdf = _doc()
    pdf.trailer.Info = 5
    res = TitlePass().apply(pdf, Context(source=tmp_path / "x.pdf"))
    assert not res.changed
    assert res.pending


def test_empty_metadata_stream_counts_as_absent(tmp_path: Path) -> None:
    pdf = _doc()
    pdf.Root.Metadata = pdf.make_stream(b"", Type=Name.Metadata, Subtype=Name.XML)
    assert _run(pdf, tmp_path, title=TITLE).changed
    assert _state(tmp_path / "out.pdf")["dc"] == TITLE


@pytest.mark.parametrize(
    "content",
    [
        text_ops(paragraph(EN, 1500)[:12], size=10),  # no stand-out text
        text_ops(["Hi"], size=24, top=740) + "\n" + text_ops(paragraph(EN, 800)[:8], top=600),
        text_ops(["Quite big text"], size=11.5, top=740)
        + "\n"
        + text_ops(paragraph(EN, 800)[:8], top=600),
        text_ops(["First Heading"], size=24, top=740)
        + "\n"
        + text_ops(paragraph(EN, 400)[:3], size=10, top=700)
        + "\n"
        + text_ops(["Second Heading"], size=24, top=500),
        text_ops(["Title in lower half"], size=24, top=200)
        + "\n"
        + text_ops(paragraph(EN, 800)[:8], top=700),
        "",
    ],
    ids=["flat", "too-short", "not-larger-enough", "two-blocks", "lower-half", "empty"],
)
def test_ambiguous_page_one_is_reported(tmp_path: Path, content: str) -> None:
    res = _run(_doc(content), tmp_path)
    assert not res.changed
    assert res.results["title"].pending[0].page == 1


def test_unmapped_glyph_candidate_is_rejected(tmp_path: Path) -> None:
    content = title_page("(cid:12)(cid:13) Report")
    assert not _run(_doc(content), tmp_path).changed


def test_unreadable_page_one_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfremedy.fixes import title as title_mod

    def boom(path: Path) -> Any:
        raise RuntimeError("x")

    monkeypatch.setattr(title_mod._pdfminer, "first_page_lines", boom)  # pyright: ignore[reportPrivateUsage]
    res = _run(_doc(), tmp_path)
    assert not res.changed
    assert "RuntimeError" in res.results["title"].pending[0].message


def test_page_without_contents(tmp_path: Path) -> None:
    pdf = new_pdf()
    pdf.add_blank_page()
    pdf.Root.Lang = pikepdf.String("en")
    del pdf.pages[0].obj["/Contents"]
    assert not _run(pdf, tmp_path).changed


@given(st.text(max_size=60))
def test_title_helpers_never_raise_and_are_consistent(s: str) -> None:
    n = _title.normalize_title(s)
    assert _title.normalize_title(n) == n
    if _title.is_good_title(s):
        assert any(c.isalpha() for c in n)
        assert "\n" not in n


def test_title_matching_the_file_name_is_kept_when_it_reads_as_a_title() -> None:
    assert _title.is_good_title("Academic Calendar", "academic-calendar")
    assert _title.is_good_title("Academic Calendar", "Academic Calendar")
    assert not _title.is_good_title("fall_2026-final", "fall_2026-final")


def _raw_xmp(pdf: pikepdf.Pdf, attrs: str, body: str) -> None:
    packet = (
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/"'
        f"{attrs}>{body}<dc:format>application/pdf</dc:format></rdf:Description>"
        "</rdf:RDF></x:xmpmeta>"
    )
    pdf.Root.Metadata = pdf.make_stream(packet.encode(), Type=Name.Metadata, Subtype=Name.XML)


BAG = f"<dc:title><rdf:Bag><rdf:li>{TITLE}</rdf:li></rdf:Bag></dc:title>"

NO_LANG = f"<dc:title><rdf:Alt><rdf:li>{TITLE}</rdf:li></rdf:Alt></dc:title>"


@pytest.mark.parametrize(
    ("attrs", "body"),
    [("", f"<dc:title>{TITLE}</dc:title>"), (f' dc:title="{TITLE}"', ""), ("", BAG), ("", NO_LANG)],
    ids=["text", "attribute", "bag", "alt-without-language"],
)
def test_a_good_title_in_the_wrong_form_is_rewritten(tmp_path: Path, attrs: str, body: str) -> None:
    """7.1-9: dc:title must be a list of alternatives by language."""
    pdf = _doc()
    _raw_xmp(pdf, attrs, body)
    set_info(pdf, TITLE)
    res = _run(pdf, tmp_path)
    assert res.changed
    assert not res.results["title"].pending
    out = tmp_path / "out.pdf"
    assert _alts_of(out) == {"x-default": TITLE}
    with pikepdf.open(out) as fixed:
        xmp = fixed.Root.Metadata.read_bytes()
        assert _title.title_form(xmp) == "ok"
        assert xmp.count(TITLE.encode()) == 1
        assert b"application/pdf" in xmp
        assert not TitlePass().apply(fixed, Context(out)).changed


def test_a_placeholder_in_the_wrong_form_is_not_kept(tmp_path: Path) -> None:
    pdf = _doc()
    _raw_xmp(pdf, "", "<dc:title>untitled</dc:title>")
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert res.results["title"].pending


def test_a_title_in_the_wrong_form_waits_for_a_language(tmp_path: Path) -> None:
    pdf = _doc(lang=None)
    _raw_xmp(pdf, "", f"<dc:title>{TITLE}</dc:title>")
    set_info(pdf, TITLE)
    assert "needs a valid /Lang" in _run(pdf, tmp_path).results["title"].pending[0].message


@pytest.mark.parametrize(
    "body",
    [
        '<dc:title><rdf:Seq><rdf:li xml:lang="es">Informe anual</rdf:li>'
        f'<rdf:li xml:lang="x-default">{TITLE}</rdf:li></rdf:Seq></dc:title>',
        f"<dc:title><rdf:Bag><rdf:li>{TITLE}</rdf:li><rdf:li>Informe anual</rdf:li></rdf:Bag>"
        "</dc:title>",
        f"<dc:title>{TITLE}</dc:title><dc:title>Informe anual</dc:title>",
        f"<dc:title>{TITLE} <b>2026</b></dc:title>",
        f'<dc:title rdf:parseType="Resource"><rdf:value>{TITLE}</rdf:value></dc:title>',
    ],
    ids=["seq", "bag", "two-titles", "markup", "resource"],
)
def test_nothing_is_rewritten_when_a_text_could_be_lost(tmp_path: Path, body: str) -> None:
    pdf = _doc()
    _raw_xmp(pdf, "", body)
    set_info(pdf, TITLE)
    res = _run(pdf, tmp_path)
    assert not res.changed
    assert "left alone. Use --title" in res.results["title"].pending[0].message
    assert not _run(pdf, tmp_path, title="Report 2026").results["title"].pending
    assert _alts_of(tmp_path / "out.pdf") == {"x-default": "Report 2026"}


def test_titles_of_other_things_in_the_packet_are_ignored(tmp_path: Path) -> None:
    pdf = _doc()
    nested = (
        '<x:h xmlns:x="urn:x"><rdf:Bag><rdf:li rdf:parseType="Resource">'
        "<dc:title>Other file</dc:title></rdf:li></rdf:Bag></x:h>"
    )
    good = f'<dc:title><rdf:Alt><rdf:li xml:lang="x-default">{TITLE}</rdf:li></rdf:Alt></dc:title>'
    _raw_xmp(pdf, "", good + nested)
    set_info(pdf, TITLE)
    messages = [n.message for n in _run(pdf, tmp_path).results["title"].changes]
    assert messages == ["Set DisplayDocTitle to true."]


def _bare(*texts: str, extra: str = "") -> bytes:
    """A packet with ``<title>`` elements in no namespace, as Equidox 7 writes them."""
    blocks = "".join(
        f'<rdf:Description rdf:about=""><title><rdf:Alt><rdf:li xml:lang="x-default">{t}'
        f"</rdf:li>\n </rdf:Alt></title><pdf:Keywords>{i}</pdf:Keywords></rdf:Description>"
        for i, t in enumerate(texts)
    )
    return (
        '<?xpacket begin="" id="W5M0MpCehiHzreSzNTczkc9d"?>'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/" xmlns:pdf="http://ns.adobe.com/pdf/1.3/">'
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        f'{blocks}{extra}</rdf:RDF></x:xmpmeta><?xpacket end="w"?>'
    ).encode()


def _bare_doc(packet: bytes) -> pikepdf.Pdf:
    pdf = _doc()
    set_info(pdf, TITLE)
    pdf.Root.Metadata = pdf.make_stream(packet, Type=Name.Metadata, Subtype=Name.XML)
    return pdf


def _packet(path: Path) -> bytes:
    with pikepdf.open(path) as pdf:
        return pdf.Root.Metadata.read_bytes()


def test_copies_of_the_title_with_no_namespace_are_removed(tmp_path: Path) -> None:
    res = _run(_bare_doc(_bare(TITLE, TITLE)), tmp_path)
    packet = _packet(tmp_path / "out.pdf")
    assert b"<title" not in packet
    assert packet.count(b"Keywords>") == 4  # the other properties stay
    assert _state(tmp_path / "out.pdf")["dc"] == TITLE
    assert res.results["title"].pending == ()
    again = run_pipeline([TitlePass()], tmp_path / "out.pdf", tmp_path / "again.pdf")
    assert not again.changed


def test_a_different_title_with_no_namespace_is_kept_and_reported(tmp_path: Path) -> None:
    res = _run(_bare_doc(_bare(TITLE, "Another text")), tmp_path)
    packet = _packet(tmp_path / "out.pdf")
    assert packet.count(b"<title") == 1
    assert b"Another text" in packet
    assert "no namespace" in res.results["title"].pending[0].message


def test_title_option_replaces_every_title_with_no_namespace(tmp_path: Path) -> None:
    res = _run(_bare_doc(_bare(TITLE, "Another text")), tmp_path, title="The new title")
    assert b"<title" not in _packet(tmp_path / "out.pdf")
    assert _state(tmp_path / "out.pdf")["dc"] == "The new title"
    assert res.results["title"].pending == ()


def test_other_properties_with_no_namespace_are_kept_and_reported(tmp_path: Path) -> None:
    extra = '<rdf:Description rdf:about=""><author>Someone</author></rdf:Description>'
    res = _run(_bare_doc(_bare(TITLE, extra=extra)), tmp_path)
    packet = _packet(tmp_path / "out.pdf")
    assert b"<title" not in packet
    assert b"<author>Someone</author>" in packet
    assert "no namespace" in res.results["title"].pending[0].message


def test_text_next_to_the_entries_is_not_a_copy(tmp_path: Path) -> None:
    odd = _bare(TITLE).replace(b"<title>", b"<title>more ")
    _run(_bare_doc(odd), tmp_path)
    assert b"<title>more " in _packet(tmp_path / "out.pdf")


@pytest.mark.parametrize(
    "extra",
    [
        "<title>Zed</title>",
        '<rdf:Description rdf:about="" title="Zed"/>',
        '<rdf:Description rdf:about=""><pdf:Parts><rdf:Description><title>Photo of the dam'
        "</title></rdf:Description></pdf:Parts></rdf:Description>",
    ],
)
def test_what_is_not_a_title_of_the_document_stays_even_with_title_option(
    tmp_path: Path, extra: str
) -> None:
    res = _run(_bare_doc(_bare(TITLE, extra=extra)), tmp_path, title="The new title")
    packet = _packet(tmp_path / "out.pdf")
    assert TITLE.encode() not in packet
    assert b"Zed" in packet or b"Photo of the dam" in packet
    assert "no namespace" in res.results["title"].pending[-1].message


def test_without_lang_the_invalid_metadata_is_reported(tmp_path: Path) -> None:
    pdf = _bare_doc(_bare(TITLE))
    del pdf.Root.Lang
    res = _run(pdf, tmp_path)
    assert "no namespace" in res.results["title"].pending[-1].message


def test_utf16_packet_with_titles_with_no_namespace(tmp_path: Path) -> None:
    packet = _bare(TITLE).decode().replace('begin=""', 'begin="\ufeff"').encode("utf-16")
    _run(_bare_doc(packet), tmp_path)
    assert b"<title" not in _packet(tmp_path / "out.pdf")
    assert _state(tmp_path / "out.pdf")["dc"] == TITLE


def test_old_rdf_attributes_are_not_properties() -> None:
    packet = _bare(TITLE).replace(b"rdf:about", b"about")
    assert _title.drop_bare_titles(packet, TITLE)[1] is False

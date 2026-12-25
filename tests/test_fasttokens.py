"""The fast content parser gives what pdfminer's ``PDFContentParser`` gives: the same objects,
in the same order and of the same types, and the same exception. A pdfminer release that reads
a content stream differently fails here."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st
from pdfminer import settings
from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LTChar, LTContainer
from pdfminer.pdfinterp import PDFContentParser, PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import PDFStream
from pdfminer.psexceptions import PSEOF
from pdfminer.psparser import PSKeyword, PSLiteral

from pdfremedy.fixes import _fasttokens
from pdfremedy.fixes._fasttokens import FastInterpreter, iter_objects


def _streams(*data: bytes) -> list[PDFStream]:
    return [PDFStream({}, d) for d in data]


def _theirs(streams: Sequence[object]) -> Iterator[Any]:
    try:
        parser = PDFContentParser(streams)
        while True:
            yield parser.nextobject()[1]
    except PSEOF:
        return


def _key(obj: Any) -> Any:
    """What must be equal: exact types, interned names and keywords by identity."""
    kind = type(obj)
    if kind in (PSKeyword, PSLiteral):
        return kind, id(obj)
    if kind is list:
        return kind, [_key(x) for x in obj]
    if kind is dict:
        return kind, [(k, _key(v)) for k, v in obj.items()]
    if kind is PDFStream:
        return kind, _key(obj.attrs), obj.rawdata, obj.data
    if kind is float:
        return kind, repr(obj)
    return kind, obj


def _read(objects: Iterator[Any]) -> list[Any]:
    out: list[Any] = []
    try:
        for obj in objects:
            out.append(_key(obj))
    except Exception as error:
        out.append(("raised", type(error), str(error)))
    return out


def _same(*data: bytes) -> list[Any]:
    expected = _read(_theirs(_streams(*data)))
    assert _read(iter_objects(_streams(*data))) == expected
    return expected


CASES = [
    b"BT /F1 12 Tf 72 700.5 Td (Hello) Tj [(a) -250 <4142> 3.5] TJ ET",
    b"q 1 0 0 -1 0 792 cm /P <</MCID 0 /Lang (es)>> BDC (x) ' 1 2 (y) \" EMC Q f* T* B* b*",
    b"+5 -5 5. .5 -.5 - + . -. --5 ++1 1.2.3 007 1e5 " + b"9" * 5000,
    b"/A /A#20B /#41 /# /A#4 /A#zz /#4g /A##41 / /\xc3\xa9 /\xff#00 /a\x00b",
    rb"(a(b)c) () (\n\r\t\b\f\(\)\\) (\101\0\7a\1234) (\x\9) " + b"(a\\\nb\\\r\nc\\\rd\ne)",
    rb"(deep((er)still)) (a(b\)c)d)",
    rb"(\777) 1",
    b"(never closed 1 2",
    b"<> <41 42> <4> <414> <4x> < < <41>> <41>>> <<<41>>> > >> } ] )",
    b"<</K [1 [2 <</L /M>>]] /N true /O false /P null>> {1 {2}} true false null",
    b"% comment (\n1 %another\r2 %unterminated",
    b"\x00 1 \x002\x00 \x0b\x0c3 a\x00b * ' \" # ` \x80\xff",
    b"[ 1 2",
    b"<< /A 1 /B",
    b"<< /A >> 1",
    b"<< 1 2 >> 3",
    b"[ >> 1 << ] 2 } {",
    b"1 2 ] 3",
    b"q BI /W 1 /H 1 /BPC 8 /CS /G ID \x00 EI Q",
    b"q BI /W 1 /F /A85 ID abc~> EI Q",
    b"q BI /W ID x EI Q",
    b"1 ID 2 EI",
    b"(a)Tj[(b)]TJ/F1 1Tf",
    b"truex false/ true",
]


@pytest.mark.parametrize("data", CASES, ids=range(len(CASES)))
def test_same_objects(data: bytes) -> None:
    _same(data)


@pytest.mark.parametrize("data", CASES, ids=range(len(CASES)))
def test_same_objects_split_anywhere(data: bytes) -> None:
    for at in range(min(len(data), 80) + 1):
        _same(data[:at], data[at:])
        _same(data[:at], b"", data[at:], b"")


def test_no_streams_and_empty_streams() -> None:
    assert _same() == []
    assert _same(b"", b"") == []


def test_backslash_cr_lf_across_pdfminers_buffer() -> None:
    for pad in range(PDFContentParser.BUFSIZ - 8, PDFContentParser.BUFSIZ + 2):
        _same(b" " * pad + b"(abc\\\r\ndef) Tj")


class _Broken(PDFStream):
    def get_data(self) -> bytes:
        raise ValueError("cannot be decoded")


@pytest.mark.parametrize("first", [b"1 2 3", b"[1 2", b"(a)", b""])
def test_a_later_stream_that_cannot_be_read(first: bytes) -> None:
    def streams() -> list[PDFStream]:
        return [*_streams(b"q", first), _Broken({}, b"x")]

    assert _read(iter_objects(streams())) == _read(_theirs(streams()))


def test_strict_mode_is_pdfminers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "STRICT", True)
    for data in (b"1 ] 2", b"<< 1 2 >> 3", b"q 1 0 0 1 0 0 cm Q"):
        _same(data)


def test_ordinary_content_takes_the_fast_path(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(streams: Sequence[object], skip: int) -> Iterator[Any]:
        raise AssertionError("fell back to pdfminer")

    monkeypatch.setattr(_fasttokens, "_with_pdfminer", slow)
    content = b"/P <</MCID 0>> BDC BT /F1 12 Tf [(a\\)) -2 <41>] TJ ET EMC %c\n"
    assert len(list(iter_objects(_streams(content, b"q 1.5 w Q"))))


_PIECES = [
    *(bytes((c,)) for c in b" \n\r\t\x0c\x0b\x00()<>[]{}/%#\\+-.*'\"019afAFzBDIE\x80\xc3\xa9"),
    *[b"<<", b">>", b"BI ", b"ID ", b"EI", b"~>", b"true", b"false", b"null", b"Tj", b"TJ"],
    *[b" 12.5 ", b"/F1 ", b"(ab)", b"<41>", b"\\\r\n", b"\\101", b"\\7", b"#4", b"/F /A85 "],
]


@hyp_settings(max_examples=1500, deadline=None)
@given(
    streams=st.lists(
        st.lists(st.sampled_from(_PIECES), max_size=30).map(b"".join), min_size=1, max_size=4
    )
)
def test_token_soup(streams: list[bytes]) -> None:
    _same(*streams)


@hyp_settings(max_examples=300, deadline=None)
@given(streams=st.lists(st.binary(max_size=60), min_size=1, max_size=3))
def test_random_bytes(streams: list[bytes]) -> None:
    _same(*streams)


def _glyphs(item: Any) -> Iterator[tuple[str, tuple[float, ...]]]:
    if isinstance(item, LTChar):
        yield item.get_text(), item.bbox
    elif isinstance(item, LTContainer):
        for child in item:
            yield from _glyphs(child)


def test_the_interpreter_renders_what_pdfminers_does(tmp_path: Path) -> None:
    pdf = pikepdf.new()
    font = pdf.make_indirect(
        pikepdf.Dictionary(
            Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1, BaseFont=pikepdf.Name.Helvetica
        )
    )
    form = pikepdf.Stream(pdf, b"BT /F 9 Tf 10 10 Td (in a form) Tj ET")
    form.Type, form.Subtype = pikepdf.Name.XObject, pikepdf.Name.Form
    form.BBox = [0, 0, 100, 100]
    form.Resources = pikepdf.Dictionary(Font=pikepdf.Dictionary(F=font))
    page = pdf.add_blank_page(page_size=(200, 200))
    page.Resources = pikepdf.Dictionary(
        Font=pikepdf.Dictionary(F=font), XObject=pikepdf.Dictionary(X=form)
    )
    page.Contents = pikepdf.Array(
        [
            pikepdf.Stream(pdf, b"BT /F 12 Tf 20 100 Td [(spread ) -120"),
            pikepdf.Stream(pdf, b"(over two)] TJ ET q /X Do Q"),
        ]
    )
    path = tmp_path / "forms.pdf"
    pdf.save(path)

    def render(kind: type[PDFPageInterpreter]) -> list[tuple[str, tuple[float, ...]]]:
        rsrc = PDFResourceManager()
        device = PDFPageAggregator(rsrc, laparams=None)
        with path.open("rb") as fh:
            for found in PDFPage.get_pages(fh, check_extractable=False):
                kind(rsrc, device).process_page(found)
        return list(_glyphs(device.get_result()))

    expected = render(PDFPageInterpreter)
    assert "".join(t for t, _ in expected) == "spread over twoin a form"
    assert render(FastInterpreter) == expected

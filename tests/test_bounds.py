from __future__ import annotations

import zlib
from pathlib import Path

import pikepdf
from builders import add_page, bomb, forms_exp, new_pdf, save, text_ops
from pikepdf import Name

from pdfremedy.core.model import Context
from pdfremedy.fixes import _bounds


def _bounds_of(pdf: pikepdf.Pdf) -> _bounds.Bounds:
    return _bounds.bounds_of(pdf, Context(source=Path("x.pdf")))


def test_decoded_size_of_plain_and_flate_streams() -> None:
    pdf = new_pdf()
    plain = pdf.make_stream(b"x" * 100)
    flate = pdf.make_stream(zlib.compress(b"y" * 5000), Filter=Name.FlateDecode)
    assert _bounds.decoded_size(plain, 1000) == 100
    assert _bounds.decoded_size(flate, 10_000) == 5000


def test_decoded_size_stops_past_the_cap() -> None:
    pdf = new_pdf()
    flate = pdf.make_stream(zlib.compress(b" " * 50_000_000), Filter=Name.FlateDecode)
    size = _bounds.decoded_size(flate, 1000)
    assert 1000 < size < 5_000_000


def test_decoded_size_behind_ascii85() -> None:
    import base64

    pdf = new_pdf()
    data = base64.a85encode(zlib.compress(b"z" * 7000), adobe=True)
    s = pdf.make_stream(data, Filter=pikepdf.Array([Name.ASCII85Decode, Name.FlateDecode]))
    assert _bounds.decoded_size(s, 100_000) == 7000


def test_exotic_filter_is_assumed_to_expand() -> None:
    pdf = new_pdf()
    s = pdf.make_stream(b"\x00" * 1000, Filter=Name.RunLengthDecode)
    assert _bounds.decoded_size(s, 10_000) == 64_000


def test_ordinary_page_is_within_bounds() -> None:
    pdf = new_pdf()
    add_page(pdf, text_ops(["hello"]))
    assert _bounds_of(pdf).problem() is None


def test_exponential_forms_are_over_the_draw_cap() -> None:
    reason = _bounds_of(forms_exp(22)).problem()
    assert reason is not None
    assert "draws forms" in reason


def test_a_few_repeated_forms_are_fine() -> None:
    assert _bounds_of(forms_exp(8)).problem() is None


def test_bomb_is_over_the_size_cap(tmp_path: Path) -> None:
    path = bomb(tmp_path / "bomb.pdf", 100)
    with pikepdf.open(path) as pdf:
        reason = _bounds_of(pdf).problem()
    assert reason is not None
    assert "MB of content" in reason


def test_document_total_is_capped(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(_bounds, "MAX_DOCUMENT_BYTES", 5000)
    pdf = new_pdf()
    for _ in range(3):
        add_page(pdf, b" " * 2000)
    path = save(pdf, tmp_path / "d.pdf")
    with pikepdf.open(path) as again:
        reason = _bounds_of(again).problem()
    assert reason is not None
    assert "document" in reason


def test_read_stream_refuses_an_inflation_bomb() -> None:
    from pdfremedy.fixes._util import read_stream

    pdf = new_pdf()
    s = pdf.make_stream(zlib.compress(b" " * 30_000_000), Filter=Name.FlateDecode)
    assert read_stream(s, limit=1000) is None
    ok = pdf.make_stream(zlib.compress(b"abc"), Filter=Name.FlateDecode)
    assert read_stream(ok) == b"abc"


def test_a_comment_cannot_hide_a_form_draw() -> None:
    assert _bounds._DO.findall(b"/F1 Do /F2 % x\n Do /F3%y\r\rDo /F4 Dot") == [b"F1", b"F2", b"F3"]


def test_filter_chains_that_cannot_be_measured_are_over_the_cap() -> None:
    pdf = new_pdf()
    for filters in (["/FlateDecode", "/FlateDecode"], ["/LZWDecode", "/FlateDecode"]):
        s = pdf.make_stream(b"x" * 100)
        s.Filter = pikepdf.Array([Name(f) for f in filters])
        assert _bounds.decoded_size(s, 10_000_000) > 10_000_000
    s = pdf.make_stream(b"x" * 100)
    s.Filter = Name.LZWDecode
    assert _bounds.decoded_size(s, 10_000_000) == 100 * _bounds.LZW_RATIO

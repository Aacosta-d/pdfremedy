from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bench.compare import compare_hashes, sha256_hex
from bench.fixtures.make import make_gradient_pdf, make_rect_pdf, make_text_pdf
from bench.render import compare_renders, read_ppm
from bench.text import (
    compare_texts,
    normalize,
    pdfminer_page_texts,
    pdftotext_page_texts,
)


def test_compare_hashes_identical_and_different() -> None:
    same = compare_hashes(["a", "b"], ["a", "b"])
    assert not same.regression
    assert same.pages_compared == 2
    diff = compare_hashes(["a", "b"], ["a", "x"])
    assert diff.differing == [2]
    assert diff.out_diff == {2: "x"}


def test_compare_hashes_page_count_mismatch() -> None:
    c = compare_hashes(["a", "b", "c"], ["a"])
    assert c.count_mismatch
    assert c.regression
    assert c.differing == [2, 3]


@given(st.lists(st.text(alphabet="abc", min_size=1, max_size=3), max_size=12))
def test_compare_hashes_reflexive(hashes: list[str]) -> None:
    c = compare_hashes(hashes, list(hashes))
    assert not c.regression
    assert c.pages_compared == len(hashes)


def test_normalize_only_changes_line_endings() -> None:
    assert normalize("a\r\nb\rc\nd ") == "a\nb\nc\nd "


def test_read_ppm_parses_header_with_comment(tmp_path: Path) -> None:
    p = tmp_path / "x.ppm"
    p.write_bytes(b"P6\n# comment\n2 1\n255\n" + bytes(range(6)))
    assert read_ppm(p) == (2, 1, bytes(range(6)))


@pytest.mark.needs_pdftoppm
def test_render_is_deterministic(tmp_path: Path) -> None:
    pdf = make_gradient_pdf(tmp_path / "g.pdf")
    a, _ = compare_renders(pdf, pdf, 1, 1, 72)
    b, _ = compare_renders(pdf, pdf, 1, 1, 72)
    assert a.in_sha256 == b.in_sha256
    assert a.pages_compared == 1
    assert not a.regression


@pytest.mark.needs_pdftoppm
def test_render_detects_one_pixel_difference(tmp_path: Path) -> None:
    a = make_rect_pdf(tmp_path / "a.pdf", [(10, 10, 50, 50)])
    b = make_rect_pdf(tmp_path / "b.pdf", [(10, 10, 50, 50), (100, 100, 1, 1)])
    diffs = tmp_path / "diffs"
    comp, counters = compare_renders(a, b, 1, 1, 72, diffs_dir=diffs)
    assert comp.differing == [1]
    assert comp.regression
    assert counters["size_mismatch"] == 0
    assert {p.name for p in diffs.iterdir()} == {
        "page0001-before.png",
        "page0001-after.png",
        "page0001-diff.png",
    }


@pytest.mark.needs_pdftoppm
def test_render_detects_page_count_difference(tmp_path: Path) -> None:
    a = make_text_pdf(tmp_path / "a.pdf", ["x", "y"])
    b = make_text_pdf(tmp_path / "b.pdf", ["x"])
    comp, _ = compare_renders(a, b, 2, 1, 72)
    assert comp.count_mismatch
    assert comp.differing == [2]


@pytest.mark.needs_pdftoppm
def test_render_spans_multiple_chunks(tmp_path: Path) -> None:
    pdf = make_text_pdf(tmp_path / "a.pdf", [f"p{i}" for i in range(7)])
    comp, _ = compare_renders(pdf, pdf, 7, 7, 72, chunk=3)
    assert comp.pages_compared == 7
    assert len(set(comp.in_sha256)) == 7  # every page has different text


@pytest.mark.needs_pdftoppm
def test_text_one_character_change_detected_by_both_extractors(tmp_path: Path) -> None:
    a = make_text_pdf(tmp_path / "a.pdf", ["hello world", "same"])
    b = make_text_pdf(tmp_path / "b.pdf", ["hello worle", "same"])
    for extract in (pdfminer_page_texts, pdftotext_page_texts):
        ta, tb = extract(a), extract(b)
        assert "hello world" in ta[0]
        comp = compare_texts(ta, tb)
        assert comp.differing == [1], extract.__name__
        assert comp.pages_compared == 2
    # and identical files compare equal
    assert not compare_texts(pdfminer_page_texts(a), pdfminer_page_texts(a)).regression


def test_pdfminer_on_garbage_returns_marker(tmp_path: Path) -> None:
    p = tmp_path / "bad.pdf"
    p.write_bytes(b"not a pdf")
    texts = pdfminer_page_texts(p)
    assert len(texts) == 1
    assert texts[0].startswith("\x00pdfminer-doc-error")
    assert sha256_hex(texts[0].encode()) == sha256_hex(pdfminer_page_texts(p)[0].encode())

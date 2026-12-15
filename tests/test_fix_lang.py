from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import DE, EN, ES, add_page, lang_of, new_pdf, paragraph, save, text_ops
from hypothesis import given
from hypothesis import strategies as st

from bench.fixtures.make import make_text_pdf
from pdfremedy.core.model import Options
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import _langdetect, _pdfminer
from pdfremedy.fixes.lang import LangPass, is_valid_lang


def _doc(path: Path, sentences: list[str], lang: Any = None, letters: int = 1800) -> Path:
    pdf = new_pdf()
    for s in sentences:
        add_page(pdf, text_ops(paragraph(s, letters)))
    if lang is not None:
        pdf.Root.Lang = lang
    return save(pdf, path)


def _run(src: Path, tmp_path: Path, **opts: Any) -> Any:
    return run_pipeline([LangPass()], src, tmp_path / "out.pdf", options=Options(**opts))


@pytest.mark.parametrize("tag", ["en", "en-US", "es-419", "zh-Hant-TW", "de-CH-1996", "x-private"])
def test_valid_tags(tag: str) -> None:
    assert is_valid_lang(tag)


@pytest.mark.parametrize(
    "tag",
    [
        "",
        "e",
        "en_US",
        "en US",
        "english",
        "en-",
        "-en",
        "en--US",
        "123",
        "en-" + chr(0x212A),
        5,
        None,
    ],
)
def test_invalid_tags(tag: object) -> None:
    assert not is_valid_lang(tag)


@given(st.text(max_size=40))
def test_validation_never_raises(s: str) -> None:
    assert isinstance(is_valid_lang(s), bool)


@given(st.from_regex(r"[a-z]{2,3}(-[A-Z][a-z]{3})?(-[A-Z]{2})?", fullmatch=True))
def test_generated_tags_are_valid(tag: str) -> None:
    assert is_valid_lang(tag)


@pytest.mark.parametrize(("sentence", "expected"), [(EN, "en"), (ES, "es"), (DE, "de")])
def test_detects_the_language(tmp_path: Path, sentence: str, expected: str) -> None:
    src = _doc(tmp_path / "a.pdf", [sentence, sentence])
    res = _run(src, tmp_path)
    assert res.changed
    assert lang_of(tmp_path / "out.pdf") == expected


def test_second_run_changes_nothing(tmp_path: Path) -> None:
    src = _doc(tmp_path / "a.pdf", [EN])
    _run(src, tmp_path)
    again = run_pipeline([LangPass()], tmp_path / "out.pdf", tmp_path / "out2.pdf")
    assert not again.changed
    assert (tmp_path / "out2.pdf").read_bytes() == (tmp_path / "out.pdf").read_bytes()


def test_existing_valid_lang_is_kept_even_if_text_disagrees(tmp_path: Path) -> None:
    src = _doc(tmp_path / "a.pdf", [ES], lang=pikepdf.String("en-GB"))
    res = _run(src, tmp_path)
    assert not res.changed
    assert lang_of(tmp_path / "out.pdf") == "en-GB"


@pytest.mark.parametrize("bad", [pikepdf.String(""), pikepdf.String("en US"), 7, pikepdf.Name.en])
def test_invalid_existing_lang_counts_as_missing(tmp_path: Path, bad: Any) -> None:
    src = _doc(tmp_path / "a.pdf", [EN], lang=bad)
    res = _run(src, tmp_path)
    assert res.changed
    assert lang_of(tmp_path / "out.pdf") == "en"


def test_short_text_is_reported_not_guessed(tmp_path: Path) -> None:
    src = _doc(tmp_path / "a.pdf", [EN], letters=200)
    res = _run(src, tmp_path)
    assert not res.changed
    (note,) = res.results["lang"].pending
    assert "--lang" in note.message
    assert "letters" in note.message


def test_mixed_languages_are_reported(tmp_path: Path) -> None:
    src = _doc(tmp_path / "a.pdf", [EN, ES])
    res = _run(src, tmp_path)
    assert not res.changed
    assert res.results["lang"].pending


def test_unmapped_glyphs_are_not_text(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, text_ops(["(cid:12)(cid:7) " * 5] * 60))
    add_page(pdf, text_ops(paragraph(EN, 300)))
    res = _run(save(pdf, tmp_path / "a.pdf"), tmp_path)
    assert not res.changed
    assert res.results["lang"].pending


def test_blank_document_is_reported(tmp_path: Path) -> None:
    pdf = new_pdf()
    pdf.add_blank_page()
    res = _run(save(pdf, tmp_path / "a.pdf"), tmp_path)
    assert not res.changed
    assert res.results["lang"].pending


def test_option_overrides_existing_lang(tmp_path: Path) -> None:
    src = _doc(tmp_path / "a.pdf", [EN], lang=pikepdf.String("en"))
    res = _run(src, tmp_path, lang="fr-CA")
    assert res.changed
    assert lang_of(tmp_path / "out.pdf") == "fr-CA"


def test_option_equal_to_existing_changes_nothing(tmp_path: Path) -> None:
    src = _doc(tmp_path / "a.pdf", [EN], lang=pikepdf.String("fr"))
    assert not _run(src, tmp_path, lang="fr").changed


def test_option_needs_no_text(tmp_path: Path) -> None:
    pdf = new_pdf()
    pdf.add_blank_page()
    res = _run(save(pdf, tmp_path / "a.pdf"), tmp_path, lang="ja")
    assert res.changed
    assert lang_of(tmp_path / "out.pdf") == "ja"


@pytest.mark.parametrize("bad", ["", "english", "en US", "e"])
def test_invalid_option_raises(tmp_path: Path, bad: str) -> None:
    src = _doc(tmp_path / "a.pdf", [EN])
    with pytest.raises(ValueError, match="BCP 47"):
        _run(src, tmp_path, lang=bad)
    assert not (tmp_path / "out.pdf").exists()


def test_unreadable_text_goes_to_pending(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(path: Path, pages: int) -> Any:
        raise RuntimeError("pdfminer broke")

    monkeypatch.setattr(_langdetect, "detect", boom)
    src = _doc(tmp_path / "a.pdf", [EN])
    res = _run(src, tmp_path)
    assert not res.changed
    assert "RuntimeError" in res.results["lang"].pending[0].message


def test_garbage_content_stream_does_not_crash(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, b"BT /F1 12 Tf (unterminated Tj ET << >> ]] [[ q Q Q Q")
    res = _run(save(pdf, tmp_path / "a.pdf"), tmp_path)
    assert not res.changed


def test_page_without_contents(tmp_path: Path) -> None:
    pdf = new_pdf()
    pdf.add_blank_page()
    del pdf.pages[0].obj["/Contents"]
    res = _run(save(pdf, tmp_path / "a.pdf"), tmp_path)
    assert not res.changed


def test_chunking_and_cleaning() -> None:
    assert _langdetect.clean_text("(cid:1)(cid:2) " + chr(0xE000) * 2) is None
    mixed = "hello   world " * 10 + "(cid:5)" + chr(0xE000)
    assert _langdetect.clean_text(mixed) == " ".join(["hello world"] * 10)
    text = " ".join(["word"] * 1000)
    parts = _langdetect.chunks(text)
    assert all(len(p) >= 500 for p in parts)
    assert " ".join(parts).split() == text.split()


def test_long_first_pages_do_not_use_up_the_sample(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Half English, half Spanish: the later pages must weigh as much as the first ones.
    monkeypatch.setattr(_pdfminer, "MAX_PAGE_CHARS", 40)
    path = make_text_pdf(tmp_path / "two.pdf", ["first " * 60, "second " * 60])
    text = _pdfminer.sample_text(path, 2)
    assert "first" in text
    assert "second" in text
    assert len(text) <= 2 * 40 + 1

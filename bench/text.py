"""Per-page text extraction (pdfminer.six and pdftotext) and comparison."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams, LTFigure, LTPage, LTTextContainer
from pdfminer.pdfdocument import PDFDocument
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdfparser import PDFParser

from bench.compare import PageComparison, compare_hashes, sha256_hex
from bench.tools import EXTERNAL_TOOL_AS, run, which

PDFTOTEXT_TIMEOUT = 600.0
# boxes_flow=None turns off pdfminer's hierarchical box grouping. That grouping breaks
# distance ties by id() (memory address), so identical bytes could yield a different text
# order between runs. The bench only needs equality, not a good reading order.
LAPARAMS = LAParams(
    line_overlap=0.5,
    char_margin=2.0,
    line_margin=0.5,
    word_margin=0.1,
    boxes_flow=None,
    detect_vertical=False,
    all_texts=False,
)


def laparams_dict() -> dict[str, Any]:
    return {
        "line_overlap": LAPARAMS.line_overlap,
        "char_margin": LAPARAMS.char_margin,
        "line_margin": LAPARAMS.line_margin,
        "word_margin": LAPARAMS.word_margin,
        "boxes_flow": LAPARAMS.boxes_flow,
        "detect_vertical": LAPARAMS.detect_vertical,
        "all_texts": LAPARAMS.all_texts,
    }


def normalize(text: str) -> str:
    """The only normalization applied: line endings to ``\\n``."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _layout_text(items: Any) -> str:
    parts: list[str] = []
    for el in items:
        if isinstance(el, LTTextContainer):
            parts.append(el.get_text())
        elif isinstance(el, LTFigure):
            parts.append(_layout_text(el))
    return "".join(parts)


def pdfminer_page_texts(path: Path) -> list[str]:
    """Text of each page via pdfminer.six. Failures become deterministic marker strings."""
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    texts: list[str] = []
    try:
        with path.open("rb") as f:
            doc = PDFDocument(PDFParser(f))
            rsrc = PDFResourceManager()
            device = PDFPageAggregator(rsrc, laparams=LAPARAMS)
            interp = PDFPageInterpreter(rsrc, device)
            for page in PDFPage.create_pages(doc):
                try:
                    interp.process_page(page)
                    layout: LTPage = device.get_result()
                    texts.append(normalize(_layout_text(layout)))
                except Exception as exc:
                    texts.append(f"\x00pdfminer-page-error:{type(exc).__name__}")
    except Exception as exc:
        texts.append(f"\x00pdfminer-doc-error:{type(exc).__name__}")
    return texts


def pdftotext_page_texts(path: Path) -> list[str]:
    """Text of each page via ``pdftotext -raw`` (pages split on form feed)."""
    r = run(
        [which("pdftotext"), "-raw", "-enc", "UTF-8", str(path), "-"],
        timeout=PDFTOTEXT_TIMEOUT,
        limit_as=EXTERNAL_TOOL_AS,
    )
    if r.returncode != 0:
        return [f"\x00pdftotext-error:exit{r.returncode}"]
    text = normalize(r.stdout.decode("utf-8", "replace"))
    pages = text.split("\f")
    if pages and pages[-1] == "":
        pages.pop()
    return pages


def compare_texts(in_texts: list[str], out_texts: list[str]) -> PageComparison:
    return compare_hashes(
        [sha256_hex(t.encode("utf-8")) for t in in_texts],
        [sha256_hex(t.encode("utf-8")) for t in out_texts],
    )


def error_pages(texts: list[str]) -> list[int]:
    """1-based pages whose extraction failed (they hold an error marker, not text)."""
    return [i + 1 for i, t in enumerate(texts) if t.startswith("\x00")]

"""Dry run of the link-contents pass over a folder of PDFs, to read the descriptions it writes.

    uv run python tools/review_links.py DIR [--sample 60] [--seed 1] [--max-mb 3]
    uv run python tools/review_links.py DIR --ids d4c472c7,da63a67b

Prints ``doc id, page, description`` for every link the pass would describe from the text under
it (not the ones that fall back to a URL), then how many of those descriptions begin or end
inside a word of the page. The measure only needs the description and the page's characters, so
it can be run against another version of the code (``PYTHONPATH=/path/to/old/src``). Nothing is
written; files are opened read-only and the language is set in memory only.
"""

from __future__ import annotations

import argparse
import random
import re
import signal
import sys
from pathlib import Path
from typing import Any

import pikepdf
from pdfminer.layout import LAParams, LTChar, LTTextLine
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pikepdf import String

from pdfremedy.core.model import Context, Options
from pdfremedy.fixes import _linktext
from pdfremedy.fixes.link_contents import LinkContentsPass

PER_DOC_SECONDS = 120


class _Timeout(Exception):
    pass


def _alarm(_signum: int, _frame: Any) -> None:
    raise _Timeout


def page_text(path: Path, index: int) -> str:
    """The text of one page, line by line top to bottom, as one string with single spaces."""
    from pdfminer.converter import PDFPageAggregator

    rsrc = PDFResourceManager()
    device = PDFPageAggregator(rsrc, laparams=LAParams(boxes_flow=None, all_texts=True))
    interp = PDFPageInterpreter(rsrc, device)
    with path.open("rb") as fh:
        for i, page in enumerate(PDFPage.get_pages(fh, check_extractable=False)):
            if i != index:
                continue
            interp.process_page(page)
            lines: list[tuple[float, float, str]] = []
            stack: list[Any] = [device.get_result()]
            while stack:
                node = stack.pop()
                if isinstance(node, LTTextLine):
                    lines.append((-node.y1, node.x0, node.get_text()))
                elif hasattr(node, "__iter__") and not isinstance(node, LTChar):
                    stack.extend(node)
            lines.sort()
            return re.sub(r"\s+", " ", " ".join(t for _, _, t in lines))
    return ""


def _is_word_char(ch: str) -> bool:
    return ch.isalnum()


def _find_edges(text: str, words: list[str], *, front: bool) -> bool | None:
    """Whether the front (or back) of ``words`` sits inside a word of ``text``, using the longest
    run of words from that end that occurs in ``text``. None if not even one word occurs."""
    for k in range(len(words), 0, -1):
        needle = " ".join(words[:k] if front else words[-k:])
        at = text.find(needle)
        if at < 0:
            continue
        if front:
            before = text[at - 1] if at > 0 else " "
            return _is_word_char(before) and _is_word_char(needle[0])
        end = at + len(needle)
        after = text[end] if end < len(text) else " "
        return _is_word_char(after) and _is_word_char(needle[-1])
    return None


def cut_inside_word(text: str, description: str) -> tuple[bool, bool] | None:
    """(begins inside a word, ends inside a word) for ``description`` against the page text.

    The description may span lines that the page text does not keep together, so each end is
    judged on the longest run of its words found in the page text. None if an end cannot be
    located at all.
    """
    words = description.split()
    if not words:
        return None
    begins = _find_edges(text, words, front=True)
    ends = _find_edges(text, words, front=False)
    if begins is None or ends is None:
        return None
    return begins, ends


def review(path: Path) -> list[tuple[int, str, tuple[bool, bool] | None]]:
    """(page, description, cut) for each link the pass describes from page text."""
    out: list[tuple[int, str, tuple[bool, bool] | None]] = []
    with pikepdf.open(path) as pdf:
        if "/Lang" not in pdf.Root:
            pdf.Root.Lang = String("en")
        before = {a.objgen: a for page in pdf.pages for a in _annots(page) if "/Contents" not in a}
        res = LinkContentsPass().apply(pdf, Context(path, Options()))
        texts: dict[int, str] = {}
        for number, page in enumerate(pdf.pages, start=1):
            for annot in _annots(page):
                if annot.objgen not in before or "/Contents" not in annot:
                    continue
                desc = str(annot.Contents)
                if number not in texts:
                    try:
                        texts[number] = page_text(path, number - 1)
                    except Exception:
                        texts[number] = ""
                cut = cut_inside_word(texts[number], desc)
                if desc == _linktext.uri_of(annot) and (
                    cut is None or texts[number].find(desc) < 0
                ):
                    continue  # the URL fallback: not text from the page
                out.append((number, desc, cut))
        del res
    return out


def _annots(page: Any) -> list[Any]:
    annots = page.obj.get("/Annots")
    if not isinstance(annots, pikepdf.Array):
        return []
    return [
        a
        for a in annots
        if isinstance(a, pikepdf.Dictionary) and a.get("/Subtype") == pikepdf.Name.Link
    ]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("directory", type=Path)
    ap.add_argument("--sample", type=int, default=60, help="documents to sample")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max-mb", type=float, default=3.0, help="skip bigger files")
    ap.add_argument("--ids", help="comma-separated file name prefixes to review instead")
    ap.add_argument("--per-doc", type=int, default=12, help="descriptions printed per document")
    args = ap.parse_args()

    files = sorted(
        p for p in args.directory.rglob("*.pdf") if p.stat().st_size <= args.max_mb * 1024 * 1024
    )
    if args.ids:
        wanted = args.ids.split(",")
        files = [
            p for p in sorted(args.directory.rglob("*.pdf")) if p.name.startswith(tuple(wanted))
        ]
    else:
        random.Random(args.seed).shuffle(files)  # noqa: S311 (a reproducible sample)
        files = files[: args.sample]
    signal.signal(signal.SIGALRM, _alarm)
    total = begins = ends = unmatched = 0
    for path in files:
        signal.alarm(PER_DOC_SECONDS)
        try:
            rows = review(path)
        except _Timeout:
            print(f"{path.name[:8]}  TIMEOUT")
            continue
        except Exception as e:
            print(f"{path.name[:8]}  ERROR {type(e).__name__}")
            continue
        finally:
            signal.alarm(0)
        for n, (page, desc, cut) in enumerate(rows):
            total += 1
            if cut is None:
                unmatched += 1
            else:
                begins += cut[0]
                ends += cut[1]
            flag = "" if cut is None or not any(cut) else "  <-- cut inside a word"
            if n < args.per_doc or flag:
                print(f"{path.name[:8]}  p{page}  {desc!r}{flag}")
    print(
        f"\n{len(files)} documents, {total} descriptions from page text: "
        f"{begins} begin inside a word, {ends} end inside a word, "
        f"{unmatched} not found verbatim in the page text (not measured)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

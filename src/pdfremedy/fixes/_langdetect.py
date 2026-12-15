"""Detect the language of a document from its text, or abstain.

A wrong language makes a screen reader mispronounce the whole document, so this errs
towards abstaining: it needs enough text, and nearly all chunks must agree with high
confidence.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from pdfremedy.fixes._pdfminer import sample_text

MIN_LETTERS = 500  # total letters needed in the sample
CHUNK_CHARS = 1000  # about this many characters per classified chunk
MIN_CHUNK_LETTERS = 200  # a chunk with fewer letters (tables, numbers) does not vote
AGREEMENT = 0.9  # share of voting chunks that must agree on one language
MIN_PROBABILITY = 0.9  # normalized probability a chunk needs to count as agreeing
MAX_GARBAGE_SHARE = 0.2  # share of "(cid:n)" / private-use characters above which there is no text

_CID = re.compile(r"\(cid:\d+\)")
_NOT_A_LANGUAGE = frozenset({"zxx"})


class Classifier(Protocol):
    def classify(self, text: str) -> tuple[str, float]: ...


@dataclass(frozen=True)
class Detection:
    """``lang`` is None when detection abstained; ``reason`` then says why."""

    lang: str | None
    reason: str = ""


@lru_cache(maxsize=1)
def _classifier() -> Classifier:
    from py3langid.langid import (  # pyright: ignore[reportMissingTypeStubs]
        MODEL_FILE,
        LanguageIdentifier,
    )

    return LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)  # type: ignore[no-any-return]


def _is_junk(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat in {"Co", "Cs", "Cn", "Cc", "Cf"} or ch == "�"


def clean_text(raw: str) -> str | None:
    """Drop garbage and normalize spaces. None if too much of the text is garbage."""
    visible = sum(1 for c in raw if not c.isspace())
    if visible == 0:
        return None
    cid_chars = sum(len(m) for m in _CID.findall(raw))
    stripped = _CID.sub(" ", raw)
    junk = sum(1 for c in stripped if not c.isspace() and _is_junk(c))
    if (cid_chars + junk) / visible > MAX_GARBAGE_SHARE:
        return None
    kept = "".join(" " if _is_junk(c) else c for c in stripped)
    return " ".join(kept.split())


def chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Split on spaces into pieces of about ``size`` characters; a short tail joins the last."""
    out: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        if end < n:
            space = text.find(" ", end)
            end = n if space == -1 else space
        out.append(text[start:end].strip())
        start = end
    if len(out) > 1 and len(out[-1]) < size // 2:
        tail = out.pop()
        out[-1] = f"{out[-1]} {tail}"
    return [c for c in out if c]


def letters(text: str) -> int:
    return sum(1 for c in text if c.isalpha())


def detect_text(raw: str, classifier: Classifier | None = None) -> Detection:
    cleaned = clean_text(raw)
    if cleaned is None:
        return Detection(None, "the text is mostly unmapped glyphs")
    total = letters(cleaned)
    if total < MIN_LETTERS:
        return Detection(None, f"only {total} letters of text (need {MIN_LETTERS})")
    clf = classifier or _classifier()
    votes: dict[str, int] = {}
    agreeing: dict[str, int] = {}
    counted = 0
    for chunk in chunks(cleaned):
        if letters(chunk) < MIN_CHUNK_LETTERS:
            continue
        lang, prob = clf.classify(chunk)
        counted += 1
        votes[lang] = votes.get(lang, 0) + 1
        if prob >= MIN_PROBABILITY:
            agreeing[lang] = agreeing.get(lang, 0) + 1
    if counted == 0:
        return Detection(None, "no chunk has enough text to classify")
    best = max(agreeing, key=lambda k: (agreeing[k], k), default=None)
    if best is None or agreeing[best] / counted < AGREEMENT or best in _NOT_A_LANGUAGE:
        return Detection(None, "the text is mixed or the classifier is not confident")
    return Detection(best)


def detect(path: Path, page_count: int) -> Detection:
    """Detect the language of ``path``. May raise if pdfminer cannot read the file."""
    return detect_text(sample_text(path, page_count))

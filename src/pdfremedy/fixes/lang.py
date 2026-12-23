"""Set the document language (/Lang on the catalog)."""

from __future__ import annotations

import re
from typing import ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _langdetect
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._pdfminer import sample_page_indexes
from pdfremedy.fixes._util import get

_ALNUM = "[a-z0-9]"
_LANGTAG = (
    r"(?:[a-z]{2,3}(?:-[a-z]{3}){0,3})"  # language, extlang (no 5-8 letter languages exist)
    r"(?:-[a-z]{4})?"  # script
    r"(?:-(?:[a-z]{2}|[0-9]{3}))?"  # region
    rf"(?:-(?:{_ALNUM}{{5,8}}|[0-9]{_ALNUM}{{3}}))*"  # variants
    rf"(?:-[0-9a-wy-z](?:-{_ALNUM}{{2,8}})+)*"  # extensions
    rf"(?:-x(?:-{_ALNUM}{{1,8}})+)?"  # private use
)
_PRIVATE = rf"x(?:-{_ALNUM}{{1,8}})+"
LANG_PATTERN = rf"(?:{_LANGTAG}|{_PRIVATE})"
_BCP47 = re.compile(LANG_PATTERN, re.IGNORECASE | re.ASCII)
MAX_TAG_LENGTH = 100


def is_valid_lang(tag: object) -> bool:
    """Syntactic check of a BCP 47 language tag (RFC 5646). Does not look up the registry."""
    return isinstance(tag, str) and len(tag) <= MAX_TAG_LENGTH and _BCP47.fullmatch(tag) is not None


def existing_lang(pdf: pikepdf.Pdf) -> str | None:
    """The catalog /Lang if it is a string holding a valid tag, else None."""
    value = get(pdf.Root, "/Lang")
    if not isinstance(value, pikepdf.String):
        return None
    try:
        tag = str(value)
    except Exception:
        return None
    return tag if is_valid_lang(tag) else None


class LangPass:
    """Set /Lang so a screen reader knows which language to speak.

    Order of preference: ``--lang``, then a valid existing /Lang, then detection from the
    text. Detection writes only the primary subtag and abstains unless there is enough text
    and nearly all of it agrees, because a wrong language is worse than a missing one.
    """

    name: ClassVar[str] = "lang"
    rules: ClassVar[tuple[str, ...]] = ("7.2-34",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        requested = ctx.options.lang
        if requested is not None and not is_valid_lang(requested):
            raise ValueError(f"--lang {requested!r} is not a valid BCP 47 language tag")
        current = existing_lang(pdf)
        if requested is not None:
            if current == requested:
                return PassResult()
            pdf.Root.Lang = pikepdf.String(requested)
            return PassResult(changes=(Note(f"Set the document language to {requested!r}."),))
        if current is not None:
            return PassResult()
        too_much = bounds_of(pdf, ctx).problem(sample_page_indexes(len(pdf.pages)))
        if too_much is not None:
            return PassResult(
                pending=(
                    Note(
                        f"The document language is missing and there is too much content to "
                        f"read safely ({too_much}). Use --lang."
                    ),
                )
            )
        try:
            found = _langdetect.detect(ctx.source, len(pdf.pages))
        except Exception as e:
            return PassResult(
                pending=(
                    Note(
                        f"The document language is missing and the text could not be read "
                        f"({type(e).__name__}). Use --lang."
                    ),
                )
            )
        if found.lang is None:
            return PassResult(
                pending=(
                    Note(
                        f"The document language is missing and was not detected: {found.reason}. "
                        "Use --lang."
                    ),
                )
            )
        pdf.Root.Lang = pikepdf.String(found.lang)
        return PassResult(
            changes=(Note(f"Set the document language to {found.lang!r} (detected)."),)
        )

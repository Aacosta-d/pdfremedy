"""Give link annotations a /Contents description."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _linktext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._util import get, is_dict
from pdfremedy.fixes.lang import existing_lang

MAX_ANNOTS = 200_000  # per document
HIDDEN = 2  # annotation flag bit 2
_SHOWN = 80  # characters of a description repeated in a report line


@dataclass
class _Link:
    annot: Any
    page: int  # 1-based
    objid: int
    regions: list[_linktext.Rect] | None


def _is_blank(contents: Any) -> bool:
    """True if /Contents is absent, not a string, or only whitespace."""
    if not isinstance(contents, pikepdf.String):
        return True
    try:
        return not str(contents).strip()
    except Exception:
        return True


def _hidden(annot: Any) -> bool:
    flags = get(annot, "/F")
    return isinstance(flags, int) and not isinstance(flags, bool) and bool(flags & HIDDEN)


def _shown(text: str) -> str:
    return text if len(text) <= _SHOWN else text[: _SHOWN - 3] + "..."


class LinkContentsPass:
    """Describe links that have no ``/Contents``, so a screen reader can name them.

    Existing descriptions are never replaced. The text is what is printed under the link, if
    that is clean; otherwise the link's URL (``mailto:`` and ``tel:`` without the scheme).
    Nothing is written when the document has no valid ``/Lang``, since annotation text needs a
    language (7.2). Links with neither usable text nor a URL are reported. URLs are only
    copied, never opened.
    """

    name: ClassVar[str] = "link-contents"
    rules: ClassVar[tuple[str, ...]] = ("7.18.5-2", "7.18.1-2")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        links: list[_Link] = []
        pending: list[Note] = []
        seen: set[tuple[int, int]] = set()
        total = 0
        for number, page in enumerate(pdf.pages, start=1):
            annots = get(page.obj, "/Annots")
            if annots is None:
                continue
            if not isinstance(annots, pikepdf.Array):
                pending.append(
                    Note("/Annots is not an array; links on this page left alone.", number)
                )
                continue
            for annot in annots:
                total += 1
                if total > MAX_ANNOTS:
                    break
                if not is_dict(annot) or get(annot, "/Subtype") != pikepdf.Name.Link:
                    continue
                if _hidden(annot) or not _is_blank(get(annot, "/Contents")):
                    continue
                og = annot.objgen
                if og != (0, 0):
                    if og in seen:
                        continue
                    seen.add(og)
                regions = _linktext.link_regions(annot)
                links.append(_Link(annot, number, page.obj.objgen[0], regions))
        if not links:
            return PassResult(pending=tuple(pending))
        if existing_lang(pdf) is None:
            note = Note(
                f"{len(links)} link(s) have no description, but the document has no valid "
                "language, so none was added. Use --lang."
            )
            return PassResult(pending=(*pending, note))

        texts = self._texts(pdf, ctx, links)
        too_much = bounds_of(pdf, ctx).problem(sorted({link.page - 1 for link in links}))
        if too_much is not None:
            pending.append(
                Note(f"Too much content to read ({too_much}); links there use their URL.")
            )
        changes: list[Note] = []
        lost: dict[int, int] = {}
        for link, text in zip(links, texts, strict=True):
            if text is not None:
                source = "link text"
            else:
                text = _linktext.uri_of(link.annot)
                source = "URL"
            if text is None:
                lost[link.page] = lost.get(link.page, 0) + 1
                continue
            link.annot["/Contents"] = pikepdf.String(text)
            changes.append(
                Note(f"Set /Contents to {_shown(text)!r} (from the {source}).", link.page)
            )
        for page_no, count in lost.items():
            pending.append(
                Note(f"{count} link(s) with no text and no URL need a description.", page_no)
            )
        return PassResult(tuple(changes), tuple(pending))

    @staticmethod
    def _texts(pdf: pikepdf.Pdf, ctx: Context, links: list[_Link]) -> list[str | None]:
        """Text under each link, or None. One pdfminer pass over the pages that need it. Pages
        over the work bounds are not read; their links fall back to the URL."""
        by_page: dict[int, list[int]] = {}
        for i, link in enumerate(links):
            if link.regions is not None and link.objid > 0:
                by_page.setdefault(link.page - 1, []).append(i)
        bounds = bounds_of(pdf, ctx)
        if by_page and bounds.document_problem() is not None:
            return [None] * len(links)
        by_page = {p: idx for p, idx in by_page.items() if bounds.page_problem(p) is None}
        requests = [
            _linktext.Request(
                page_index=p,
                page_objid=links[idx[0]].objid,
                regions=[links[i].regions or [] for i in idx],
            )
            for p, idx in by_page.items()
        ]
        try:
            found = _linktext.extract(ctx.source, requests)
        except Exception:
            found = {}
        out: list[str | None] = [None] * len(links)
        for p, idx in by_page.items():
            for k, i in enumerate(idx):
                out[i] = found.get((p, k))
        return out

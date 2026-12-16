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
    target: Any = None
    rows: list[_linktext.Row] | None = None  # None: no text could be read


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

    Existing descriptions are never replaced, and a link that already has one is never grouped
    with its neighbours. The text is what is printed under the link, if that is clean;
    otherwise the link's URL (``mailto:`` and ``tel:`` without the scheme). Words are taken
    whole: a word belongs to the link if at least half of its characters are inside the link
    area (scripts written without spaces, such as Han or Thai, are taken character by
    character). A link that wraps is often stored as several annotations with the same target;
    consecutive pieces that touch or continue on the next line get one shared description,
    joined with a space, or with none when the pieces are one web address. Leader dots from
    tables of contents are dropped, Latin ligatures become letters, and stray punctuation at
    the ends is trimmed. Nothing is written when the document has no valid ``/Lang``, since
    annotation text needs a language (7.2). Links with neither usable text nor a URL are
    reported. Pages over the work bounds are not read. URLs are only copied, never opened.
    """

    name: ClassVar[str] = "link-contents"
    rules: ClassVar[tuple[str, ...]] = ("7.18.5-2", "7.18.1-2")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        links: list[_Link] = []
        # per page, in /Annots order: index into ``links``, or None for a link that already
        # has a description (it ends a run of pieces)
        order: dict[int, list[int | None]] = {}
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
                if _hidden(annot):
                    continue
                if not _is_blank(get(annot, "/Contents")):
                    order.setdefault(number, []).append(None)
                    continue
                og = annot.objgen
                if og != (0, 0):
                    if og in seen:
                        continue
                    seen.add(og)
                regions = _linktext.link_regions(annot)
                order.setdefault(number, []).append(len(links))
                links.append(
                    _Link(annot, number, page.obj.objgen[0], regions, _linktext.target_key(annot))
                )
        if not links:
            return PassResult(pending=tuple(pending))
        if existing_lang(pdf) is None:
            note = Note(
                f"{len(links)} link(s) have no description, but the document has no valid "
                "language, so none was added. Use --lang."
            )
            return PassResult(pending=(*pending, note))

        self._read(pdf, ctx, links)
        too_much = bounds_of(pdf, ctx).problem(sorted({link.page - 1 for link in links}))
        if too_much is not None:
            pending.append(
                Note(f"Too much content to read ({too_much}); links there use their URL.")
            )
        texts = self._describe(links, order)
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
    def _describe(links: list[_Link], order: dict[int, list[int | None]]) -> list[str | None]:
        """A description per link. Consecutive links with the same target that sit next to each
        other are the pieces of one link that wrapped; they share one description."""
        out: list[str | None] = [None] * len(links)
        for sequence in order.values():
            groups: list[list[int]] = []
            for idx in sequence:
                if idx is None:
                    groups.append([])  # a described link ends the run
                    continue
                link = links[idx]
                last = groups[-1][-1] if groups and groups[-1] else None
                before = links[last].rows if last is not None else None
                if (
                    last is not None
                    and before
                    and link.rows
                    and link.target is not None
                    and link.target == links[last].target
                    and _linktext.continues(before[-1], link.rows[0])
                ) or (groups and not groups[-1]):
                    groups[-1].append(idx)
                else:
                    groups.append([idx])
            for group in groups:
                if not group:
                    continue
                rows = [r for i in group for r in links[i].rows or []]
                text = _linktext.compose(rows, _linktext.uri_of(links[group[0]].annot))
                for i in group:
                    out[i] = text
        return out

    @staticmethod
    def _read(pdf: pikepdf.Pdf, ctx: Context, links: list[_Link]) -> None:
        """Fill in ``rows``: the text lines under each link. One pdfminer pass over the pages
        that need it. Pages over the work bounds are not read; their links fall back to the
        URL."""
        by_page: dict[int, list[int]] = {}
        for i, link in enumerate(links):
            if link.regions is not None and link.objid > 0:
                by_page.setdefault(link.page - 1, []).append(i)
        bounds = bounds_of(pdf, ctx)
        if by_page and bounds.document_problem() is not None:
            return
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
        for p, idx in by_page.items():
            for k, i in enumerate(idx):
                links[i].rows = found.get((p, k))

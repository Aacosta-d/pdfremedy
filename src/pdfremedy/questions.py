"""What is left for a person in one file, collected from the document the passes produced.

:class:`CollectPass` runs last, in the isolated child, and changes nothing. Its questions go
back in the ``data`` of its result.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import ClassVar

import pikepdf

from pdfremedy.answers import MAX_FIGURES
from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes import _figtext, _heading, _pdfminer, _title
from pdfremedy.fixes._bounds import Bounds, bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._figures import Figure, Tree, find_figures
from pdfremedy.fixes._tagplan_ask import OrderQuestion
from pdfremedy.fixes.lang import existing_lang
from pdfremedy.fixes.tag_basic import ORDER_QUESTIONS
from pdfremedy.fixes.title import DOUBT
from pdfremedy.render import Rect, Renderer

MAX_IMAGES = 100  # pictures per file
MAX_IMAGE_BYTES = 12 * 1024 * 1024  # of PNG per file
ORDER_SIDE = 1100  # pixels of the page picture of a reading-order question
# A picture that is only a line, in points as pdfium measures it (a stroke counts twice).
# Chosen on the corpus: a raster logo 6 pt high was
# the thinnest wide thing that was not a line.
LINE_THICKNESS = 5.0
LINE_RATIO = 20.0  # times longer than thick
LINE_LENGTH = 72.0  # points: a shorter one can strike out or underline a word


@dataclass(frozen=True)
class FigureQuestion:
    ids: tuple[str, ...]
    """Fingerprints: more than one when identical cut-outs are asked once."""
    pages: tuple[int, ...]
    """1-based."""
    png: bytes | None = None
    whole_page: bool = False
    missing: str | None = None
    """Why there is no picture."""
    has_text: bool = False
    line: bool = False
    """It draws only a thin, long line. Asked together with the others like it."""
    text: str | None = None
    """The words the picture draws, to offer as its description."""
    cutout: str | None = None
    """A short hash of the picture, for one that may be merged with equal ones. The page uses
    it to offer an answer to other files, also when the picture itself is left out."""


@dataclass(frozen=True)
class Questions:
    has_lang: bool
    suggestion: str | None
    figures: tuple[FigureQuestion, ...] = ()
    notes: tuple[str, ...] = field(default=())
    orders: tuple[OrderQuestion, ...] = ()
    title_doubt: _title.Doubt | None = None


def _suggestion(pdf: pikepdf.Pdf, ctx: Context) -> str | None:
    try:
        if bounds_of(pdf, ctx).problem([0]) is not None:
            return None
        lines, height = _pdfminer.first_page_lines(ctx.source)
        candidate = _title.pick_candidate(lines, height, ctx.source.stem)
        return _heading.suggestion(pdf, ctx, candidate)
    except Exception:
        return None


def _union(rects: list[Rect]) -> Rect:
    return (
        min(r[0] for r in rects),
        min(r[1] for r in rects),
        max(r[2] for r in rects),
        max(r[3] for r in rects),
    )


def _area(renderer: Renderer, figure: Figure, page: int) -> Rect | None:
    """The figure's rectangle on ``page``: what its marked content and annotations draw there,
    or else the /BBox it declares. None if neither says."""
    rects = [box for p, box in figure.objects if p == page]
    if not figure.unplaced:
        drawn = renderer.boxes(page)
        rects += [r for p, mcid in figure.content if p == page for r in drawn.get(mcid, [])]
    if rects:
        return _union(rects)
    return figure.bbox if len(figure.pages) == 1 else None


def _is_line(renderer: Renderer, figure: Figure) -> bool:
    """True only if everything the figure draws is paths that together make one thin, long
    rectangle. Images are never lines: a thin strip of an image can hold words."""
    if figure.unplaced or figure.objects or len(figure.pages) != 1 or not figure.content:
        return False
    page = figure.pages[0]
    if not renderer.safe(page):
        return False
    if not all(p == page and renderer.only_paths(p, mcid) for p, mcid in figure.content):
        return False
    x0, y0, x1, y1 = _union([r for p, mcid in figure.content for r in renderer.boxes(p)[mcid]])
    thick, long = sorted((x1 - x0, y1 - y0))
    return thick <= LINE_THICKNESS and long >= max(LINE_LENGTH, LINE_RATIO * thick)


def _shows_text(tree: Tree, figure: Figure) -> bool:
    return any(
        (read := tree.pages.get(page)) is not None
        and mcid in read.marks
        and read.marks[mcid].has_text
        for page, mcid in figure.content
    )


def _texts(renderer: Renderer, bounds: Bounds, figures: list[Figure]) -> dict[str, str]:
    """The words of the figures that show text, by fingerprint."""
    safe = [f for f in figures if bounds.problem(sorted(f.pages)) is None]
    try:
        found = _figtext.figure_texts(renderer.data, [f.content for f in safe])
    except Exception:  # a suggestion only
        return {}
    return {f.fingerprint: text for f, text in zip(safe, found, strict=True) if text}


def _picture(renderer: Renderer, figure: Figure, ident: str) -> tuple[FigureQuestion, bool]:
    """The question for one figure, and whether its picture may be merged with equal ones."""
    pages = tuple(p + 1 for p in figure.pages)
    none = FigureQuestion((ident,), pages)
    if not figure.pages:
        return replace(none, missing="The document does not say which page this picture is on."), (
            False
        )
    page = figure.pages[0]
    if not renderer.safe(page):
        return replace(none, missing="This page is too large to draw here."), False
    try:
        shot = renderer.shot(page, _area(renderer, figure, page))
    except Exception:
        return replace(none, missing="The page could not be drawn."), False
    # only the first page is drawn: two longer figures can look the same there
    mergeable = len(figure.pages) == 1 and not shot.whole_page and not shot.uniform
    key = hashlib.sha256(shot.png).hexdigest()[:16] if mergeable else None
    return replace(none, png=shot.png, whole_page=shot.whole_page, cutout=key), mergeable


def _figure_questions(pdf: pikepdf.Pdf, ctx: Context) -> tuple[list[FigureQuestion], list[str]]:
    try:
        tree = find_figures(pdf, bounds_of(pdf, ctx))
    except ScanLimit:
        return [], [
            "The structure of this document is too large to read, so its pictures are not "
            "listed here."
        ]
    lacking = [f for f in tree.figures if not f.described]
    if not lacking:
        return [], []
    notes: list[str] = []
    ids: dict[str, int] = {}
    for f in lacking:
        ids[f.fingerprint] = ids.get(f.fingerprint, 0) + 1
    lacking = [f for f in lacking if ids[f.fingerprint] == 1]
    if len(lacking) < sum(ids.values()):
        notes.append(
            f"{sum(ids.values()) - len(lacking)} picture(s) cannot be told apart from each other, "
            "so they cannot be answered here."
        )
    if len(lacking) > MAX_FIGURES:
        notes.append(
            f"This document has {len(lacking)} pictures without a description. Only the first "
            f"{MAX_FIGURES} are listed."
        )
        lacking = lacking[:MAX_FIGURES]
    try:
        renderer = Renderer(pdf, bounds_of(pdf, ctx)) if ctx.options.pictures else None
    except Exception:
        renderer = None
    with_text = {f.fingerprint for f in lacking if _shows_text(tree, f)}
    words: dict[str, str] = {}
    if renderer is not None and with_text:
        shown_text = [f for f in lacking if f.fingerprint in with_text]
        words = _texts(renderer, bounds_of(pdf, ctx), shown_text)
    questions: list[FigureQuestion] = []
    same: dict[bytes, int] = {}
    shown = size = 0
    try:
        for figure in lacking:
            ident = figure.fingerprint
            pages = tuple(p + 1 for p in figure.pages)
            text = ident in with_text
            if renderer is None:
                why = "The page could not be drawn."
                questions.append(FigureQuestion((ident,), pages, missing=why, has_text=text))
                continue
            full = shown >= MAX_IMAGES or size >= MAX_IMAGE_BYTES
            made, mergeable = _picture(renderer, figure, ident)
            # one that cannot be seen here is not in the group that is marked with one click
            line = not text and made.png is not None and _is_line(renderer, figure)
            made = replace(made, has_text=text, line=line, text=words.get(ident))
            if mergeable and made.png is not None and made.png in same:
                at = same[made.png]
                old = questions[at]
                questions[at] = replace(
                    old,
                    ids=(*old.ids, ident),
                    pages=tuple(sorted({*old.pages, *made.pages})),
                    has_text=old.has_text or text,
                    line=old.line and made.line,
                    text=old.text if old.text == made.text else None,
                )
                continue
            if made.png is not None:
                if full:
                    made = replace(
                        made,
                        png=None,
                        line=False,
                        missing="Picture left out to keep this page small. Open the PDF to see it.",
                    )
                else:
                    shown += 1
                    size += len(made.png)
                    if mergeable:
                        same[made.png] = len(questions)
            questions.append(made)
    finally:
        if renderer is not None:
            renderer.close()
    return questions, notes


def _order_questions(pdf: pikepdf.Pdf, ctx: Context) -> tuple[OrderQuestion, ...]:
    """The reading-order questions ``tag-basic`` left, each with a picture of its page."""
    asked = ctx.cache.get(ORDER_QUESTIONS)
    if not isinstance(asked, tuple) or not asked:
        return ()
    questions = [q for q in asked if isinstance(q, OrderQuestion)]
    try:
        renderer = Renderer(pdf, bounds_of(pdf, ctx)) if ctx.options.pictures else None
    except Exception:
        renderer = None
    out: list[OrderQuestion] = []
    try:
        for q in questions:
            made = replace(q, missing="The page could not be drawn.")
            if renderer is not None and renderer.safe(q.page - 1):
                try:
                    shot = renderer.shot(q.page - 1, None, ORDER_SIDE)
                    made = replace(q, png=shot.png)
                except Exception:
                    made = replace(q, missing="The page could not be drawn.")
            out.append(made)
    finally:
        if renderer is not None:
            renderer.close()
    return tuple(out)


class CollectPass:
    """Collect the questions for a person. Changes nothing."""

    name: ClassVar[str] = "review"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        figures, notes = _figure_questions(pdf, ctx)
        doubt = ctx.cache.get(DOUBT)
        return PassResult(
            data=Questions(
                existing_lang(pdf) is not None,
                _suggestion(pdf, ctx),
                tuple(figures),
                tuple(notes),
                _order_questions(pdf, ctx),
                doubt if isinstance(doubt, _title.Doubt) else None,
            )
        )

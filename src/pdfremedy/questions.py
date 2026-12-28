"""What is left for a person in one file, collected from the document the passes produced.

:class:`CollectPass` runs last, in the isolated child, and changes nothing. Its questions go
back in the ``data`` of its result.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import ClassVar

import pikepdf

from pdfremedy.answers import MAX_FIELDS, MAX_FIGURES
from pdfremedy.core.model import MAX_PLACES, Context, PassResult
from pdfremedy.fixes import _fieldlabels, _fields, _figtext, _heading, _loose, _pdfminer, _title
from pdfremedy.fixes._bounds import Bounds, bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._figures import Figure, Tree, find_figures
from pdfremedy.fixes._linktext import annotation_rect, to_layout_space
from pdfremedy.fixes._tagplan_ask import OrderQuestion
from pdfremedy.fixes._util import get, inherited
from pdfremedy.fixes.field_names import plan
from pdfremedy.fixes.form_struct import PLACE_ASKS, Ask
from pdfremedy.fixes.lang import existing_lang
from pdfremedy.fixes.tag_basic import ORDER_QUESTIONS
from pdfremedy.fixes.title import DOUBT
from pdfremedy.render import Rect, Renderer, View

MAX_IMAGES = 100  # pictures per file
MAX_IMAGE_BYTES = 12 * 1024 * 1024  # of PNG per file
MAX_FIELD_IMAGES = 200
MAX_FIELD_PAGES = 200  # pages drawn for the field questions of one file
SUGGEST_PAGES = 3  # of the pages of one field, also the pages kept in memory
# around a field, in points: its label above or beside it, a caption below
CROP_ABOVE, CROP_BELOW, CROP_SIDE, CROP_WIDTH = 48.0, 30.0, 10.0, 300.0
KINDS = {
    "text": "Text box",
    "checkbox": "Check box",
    "radio": "Group of radio buttons",
    "button": "Button",
    "list": "List",
    "signature": "Signature",
    "field": "Form field",
}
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
    untagged: int = 0
    """How often a picture with no tag is painted; 0 for a tagged figure."""
    once_on: int | None = None
    """For one painted at the same place on several pages: a description is written on this
    page only, and the repeats are decoration."""


@dataclass(frozen=True)
class FieldQuestion:
    id: str
    pages: tuple[int, ...]
    """1-based, the one in the picture first."""
    kind: str
    where: str
    """Where on its page the field is, in words."""
    png: bytes | None = None
    boxes: tuple[Rect, ...] = ()
    """The field's widgets in the picture, as fractions of it, y down."""
    suggestion: str | None = None
    missing: str | None = None


@dataclass(frozen=True)
class PlaceQuestion:
    """Which text a field is read after, when the page does not show it."""

    id: str
    page: int
    kind: str
    where: str
    choices: tuple[tuple[str, str], ...]
    """(value of the answer, text) in reading order."""
    png: bytes | None = None
    boxes: tuple[Rect, ...] = ()
    """The widget in the picture, as fractions of it, y down."""
    missing: str | None = None


@dataclass(frozen=True)
class Questions:
    has_lang: bool
    suggestion: str | None
    figures: tuple[FigureQuestion, ...] = ()
    notes: tuple[str, ...] = field(default=())
    orders: tuple[OrderQuestion, ...] = ()
    title_doubt: _title.Doubt | None = None
    fields: tuple[FieldQuestion, ...] = ()
    places: tuple[PlaceQuestion, ...] = ()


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
    # an untagged picture on several pages is one object, so its first page stands for it
    mergeable = (
        (len(figure.pages) == 1 or figure.elem is None) and not shot.whole_page and not shot.uniform
    )
    key = hashlib.sha256(shot.png).hexdigest()[:16] if mergeable else None
    return replace(none, png=shot.png, whole_page=shot.whole_page, cutout=key), mergeable


def _untagged(item: _loose.Item) -> Figure:
    """An untagged picture in the shape the figure questions take."""
    first = item.spots[0]
    return Figure(
        None,
        None,
        (),
        False,
        objects=[] if first.box is None else [(first.page, first.box)],
        pages=item.pages,
        plain=False,
        unplaced=True,
        fingerprint=item.id,
    )


def _figure_questions(pdf: pikepdf.Pdf, ctx: Context) -> tuple[list[FigureQuestion], list[str]]:
    notes: list[str] = []
    try:
        tree = find_figures(pdf, bounds_of(pdf, ctx))
    except ScanLimit:
        tree = None
        notes.append(
            "The structure of this document is too large to read, so its pictures are not "
            "listed here."
        )
    loose: dict[str, _loose.Item] = {}
    if tree is not None:
        try:
            found = _loose.find_loose(pdf, bounds_of(pdf, ctx))
        except ScanLimit:
            notes.append("This document has too much content to look for pictures with no tag.")
        else:
            loose = {i.id: i for i in found.items}
            if found.unread:
                notes.append(
                    f"{found.unread} page(s) could not be searched for pictures with no tag."
                )
            if found.too_large:
                notes.append(
                    f"{found.too_large} item(s) with no tag are too large to compare, "
                    "so they are not asked here."
                )
            if found.with_text:
                notes.append(
                    f"{found.with_text} item(s) with no tag hold text as well as drawing, "
                    "so they are not asked here."
                )
    lacking = [] if tree is None else [f for f in tree.figures if not f.described]
    lacking += [_untagged(i) for i in loose.values()]
    if tree is None or not lacking:
        return [], notes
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
                made = FigureQuestion((ident,), pages, missing=why, has_text=text)
                if ident in loose:
                    item = loose[ident]
                    once = item.spots[0].page + 1 if item.same_place else None
                    made = replace(made, untagged=len(item.spots), once_on=once)
                questions.append(made)
                continue
            full = shown >= MAX_IMAGES or size >= MAX_IMAGE_BYTES
            made, mergeable = _picture(renderer, figure, ident)
            # one that cannot be seen here is not in the group that is marked with one click
            line = not text and made.png is not None and _is_line(renderer, figure)
            made = replace(made, has_text=text, line=line, text=words.get(ident))
            if ident in loose:
                item = loose[ident]
                once = item.spots[0].page + 1 if item.same_place else None
                made = replace(made, untagged=len(item.spots), once_on=once)
                # what its hint says is true of this item only
                mergeable = mergeable and once is None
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
                    untagged=old.untagged + made.untagged,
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


def _where(page: pikepdf.Page, rect: Rect | None) -> str:
    """Words for the place of a field, for when there is no picture."""
    box = None
    for key in ("/CropBox", "/MediaBox"):
        box = box or annotation_rect({"/Rect": inherited(page.obj, key)})
    if rect is None or box is None:
        return "somewhere on the page"
    turn = inherited(page.obj, "/Rotate")
    turn = turn % 360 if isinstance(turn, int) else 0
    x0, y0, x1, y1 = to_layout_space(rect, box, turn)
    width, height = box[2] - box[0], box[3] - box[1]
    if turn in (90, 270):
        width, height = height, width
    if width <= 0 or height <= 0:
        return "somewhere on the page"
    down = ("bottom", "middle", "top")[max(0, min(2, int((y0 + y1) / 2 / height * 3)))]
    across = ("left", "centre", "right")[max(0, min(2, int((x0 + x1) / 2 / width * 3)))]
    return f"in the {down} {across} part of the page"


@dataclass
class _Shown:
    """A page as it is shown, with its text and the fields on it."""

    view: View
    phrases: list[_fieldlabels.Phrase]
    fields: list[Rect]
    boxes: list[Rect]
    """Those of the fields that are check boxes and radio buttons."""


def _shown(renderer: Renderer, page: int, fields: list[_fields.Field]) -> _Shown:
    view = renderer.view(page)
    widgets = [w for f in fields for w in f.widgets if w.page == page and w.counted]
    rects = [view.place(w.rect) for w in widgets if w.rect is not None]

    def inside(box: Rect) -> bool:  # text under a field is not its label
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        return any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rects)

    chars = [_fieldlabels.Char(t, box) for t, box in view.chars if not inside(box)]
    found = [p for p in _fieldlabels.phrases(chars) if view.inked(p.box)]
    boxes = [
        view.place(w.rect)
        for f in fields
        if _fields.field_type(f.holder) in ("checkbox", "radio")
        for w in f.widgets
        if w.page == page and w.counted and w.rect is not None
    ]
    return _Shown(view, found, rects, boxes)


class _Pages:
    """The pages drawn for the field questions: a few in memory, a limited number in all."""

    def __init__(self, renderer: Renderer | None, fields: list[_fields.Field]) -> None:
        self.renderer = renderer
        self.fields = fields
        self.kept: dict[int, _Shown | None] = {}
        self.drawn = 0

    def get(self, page: int) -> _Shown | None:
        if page in self.kept:
            self.kept[page] = self.kept.pop(page)  # the last used goes to the end
            return self.kept[page]
        if self.renderer is None or self.drawn >= MAX_FIELD_PAGES or not self.renderer.safe(page):
            return None
        while len(self.kept) >= SUGGEST_PAGES:
            del self.kept[next(iter(self.kept))]
        self.drawn += 1
        try:
            self.kept[page] = _shown(self.renderer, page, self.fields)
        except Exception:  # the question is asked without it
            self.kept[page] = None
        return self.kept[page]

    def why_not(self, page: int) -> str:
        if self.renderer is not None:
            if not self.renderer.safe(page):
                return "This page is too large to draw here."
            if page not in self.kept and self.drawn >= MAX_FIELD_PAGES:
                return "Picture left out to keep this page small."
        return "The page could not be drawn."


def _near(item: _fields.Field, kind: str, pages: dict[int, _Shown]) -> str | None:
    """The text around the widgets of a field, when they all say the same."""
    if kind in ("radio", "checkbox") and len(item.counted) > 1:
        return None  # the text of one button does not name the group
    found: set[str] = set()
    for widget in item.counted:
        shown = pages.get(widget.page)
        if shown is None or widget.rect is None:
            continue
        box = shown.view.place(widget.rect)
        if kind in ("checkbox", "radio"):
            others = [r for r in shown.boxes if r != box]
            text = _fieldlabels.beside_box(box, others, shown.phrases)
        else:
            others = [r for r in shown.fields if r != box]
            text = _fieldlabels.label(box, others, shown.phrases)
        if text is not None:
            found.add(text)
    return found.pop() if len(found) == 1 else None


def _caption(item: _fields.Field) -> str | None:
    for widget in item.counted:
        value = _fields.readable(get(get(widget.annot, "/MK"), "/CA"))
        if value is not None:
            return _fieldlabels.clean(value, _fieldlabels.MAX_LABEL)
    return None


def _crop(shown: _Shown, rects: list[Rect]) -> tuple[bytes, tuple[Rect, ...]] | None:
    view = shown.view
    x0, y0, x1, y1 = _union(rects)
    top, bottom = max(0.0, y0 - CROP_ABOVE), min(view.height, y1 + CROP_BELOW)
    # whole lines of text and whole fields, not halves of them
    things = [p.box for p in shown.phrases] + shown.fields
    for _, b, _, d in [t for t in things if t[1] < bottom and t[3] > top]:
        top, bottom = max(0.0, min(top, b - 2)), min(view.height, max(bottom, d + 2))
    for a, b, c, d in things:
        if b < bottom and d > top:
            x0, x1 = min(x0, a), max(x1, c)
    x0, x1 = x0 - CROP_SIDE, x1 + CROP_SIDE
    more = max(0.0, CROP_WIDTH - (x1 - x0)) / 2
    x0, x1 = max(0.0, x0 - more), min(view.width, x1 + more)
    made = view.cut((x0, top, x1, bottom))
    if made is None:
        return None
    data, (left, up, right, down) = made
    wide, high = right - left, down - up
    boxes = tuple(
        ((a - left) / wide, (b - up) / high, (c - left) / wide, (d - up) / high)
        for a, b, c, d in rects
    )
    return data, boxes


class _Pictures:
    """The cut-outs with a field outlined, within the limits on pages, pictures and bytes."""

    def __init__(self, pdf: pikepdf.Pdf, ctx: Context, fields: list[_fields.Field]) -> None:
        try:
            self.renderer = (
                Renderer(pdf, bounds_of(pdf, ctx), forms=True) if ctx.options.pictures else None
            )
        except Exception:
            self.renderer = None
        self.pages = _Pages(self.renderer, fields)
        self.drawn = self.size = 0

    def cut(
        self, shown: _Shown | None, page: int, widgets: list[_fields.Widget]
    ) -> tuple[bytes | None, tuple[Rect, ...], str | None]:
        """The picture of ``widgets`` on ``page``, their boxes in it, and why there is none."""
        if shown is None:
            return None, (), self.pages.why_not(page)
        if self.drawn >= MAX_FIELD_IMAGES or self.size >= MAX_IMAGE_BYTES:
            return None, (), "Picture left out to keep this page small."
        rects = [shown.view.place(w.rect) for w in widgets if w.page == page and w.rect is not None]
        made = _crop(shown, rects) if rects else None
        if made is None:
            return None, (), "The field is not on the visible page."
        self.drawn += 1
        self.size += len(made[0])
        return made[0], made[1], None

    def close(self) -> None:
        if self.renderer is not None:
            self.renderer.close()


def _place_questions(pdf: pikepdf.Pdf, ctx: Context) -> tuple[list[PlaceQuestion], list[str]]:
    """A question for each field that ``form-struct`` held and a person can place."""
    asks = ctx.cache.get(PLACE_ASKS)
    if not isinstance(asks, tuple) or not asks:
        return [], []
    notes: list[str] = []
    if len(asks) > MAX_PLACES:
        notes.append(
            f"More than {MAX_PLACES} form fields have no clear place to be read. Only the first "
            f"{MAX_PLACES} are listed."
        )
    fields = _fields.find_fields(pdf)
    found = {w.annot.objgen: (item, w) for item in fields for w in item.widgets}
    wanted = [a for a in asks[:MAX_PLACES] if isinstance(a, Ask) and a.annot in found]

    def order(ask: Ask) -> tuple[int, float, float]:
        widget = found[ask.annot][1]
        rect = widget.rect or (0.0, 0.0, 0.0, 0.0)
        return widget.page, -rect[3], rect[0]

    pictures = _Pictures(pdf, ctx, fields)
    out: list[PlaceQuestion] = []
    try:
        for ask in sorted(wanted, key=order):
            item, widget = found[ask.annot]
            kind = KINDS[_fields.field_type(item.holder)]
            where = _where(pdf.pages[widget.page], widget.rect)
            shown = pictures.pages.get(widget.page)
            png, boxes, missing = pictures.cut(shown, widget.page, [widget])
            out.append(
                PlaceQuestion(
                    ask.id, widget.page + 1, kind, where, ask.choices, png, boxes, missing
                )
            )
    finally:
        pictures.close()
    return out, notes


def _field_questions(pdf: pikepdf.Pdf, ctx: Context) -> tuple[list[FieldQuestion], list[str]]:
    """A question for each field that ``field-names`` cannot name by itself."""
    fields = _fields.find_fields(pdf)
    if not fields:
        return [], []
    elements = _fields.Elements(pdf)

    def open_(item: _fields.Field) -> bool:
        if not item.counted or _fields.is_named(item, elements):
            return False
        found = plan(item, elements)
        return found.copy is None and not found.alts

    def place(pair: tuple[_fields.Field, str]) -> tuple[int, float, float]:
        widget = pair[0].counted[0]
        rect = widget.rect or (0.0, 0.0, 0.0, 0.0)
        return widget.page, -rect[3], rect[0]

    ids = _fields.fingerprints(fields)
    asked = sorted(((f, i) for f, i in zip(fields, ids, strict=True) if open_(f)), key=place)
    notes: list[str] = []
    if len(asked) > MAX_FIELDS:
        notes.append(
            f"This document has {len(asked)} form fields without a name. Only the first "
            f"{MAX_FIELDS} are listed."
        )
        asked = asked[:MAX_FIELDS]
    if not asked:
        return [], notes
    pictures = _Pictures(pdf, ctx, fields)
    pages = pictures.pages
    questions: list[FieldQuestion] = []
    try:
        for item, ident in asked:
            kind = _fields.field_type(item.holder)
            first = item.counted[0]
            numbers = tuple(dict.fromkeys(w.page + 1 for w in item.counted))
            made = FieldQuestion(
                ident, numbers, KINDS[kind], _where(pdf.pages[first.page], first.rect)
            )
            some = list(dict.fromkeys(w.page for w in item.counted))[:SUGGEST_PAGES]
            near = {p: found for p in some if (found := pages.get(p)) is not None}
            suggestion = _caption(item) if kind == "button" else _near(item, kind, near)
            shown = near.get(first.page)
            if suggestion is None and shown is not None:
                name = _fields.partial_name(item.holder)
                suggestion = _fieldlabels.from_name(name, shown.phrases)
            made = replace(made, suggestion=suggestion)
            png, boxes, missing = pictures.cut(shown, first.page, item.counted)
            questions.append(replace(made, png=png, boxes=boxes, missing=missing))
    finally:
        pictures.close()
    return questions, notes


class CollectPass:
    """Collect the questions for a person. Changes nothing."""

    name: ClassVar[str] = "review"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        figures, notes = _figure_questions(pdf, ctx)
        try:
            fields, more = _field_questions(pdf, ctx)
        except Exception:  # the other questions are still asked
            fields, more = [], ["The form fields of this document could not be listed."]
        notes += more
        try:
            places, more = _place_questions(pdf, ctx)
        except Exception:  # the other questions are still asked
            places, more = [], ["The form fields to place could not be listed."]
        notes += more
        doubt = ctx.cache.get(DOUBT)
        return PassResult(
            data=Questions(
                existing_lang(pdf) is not None,
                _suggestion(pdf, ctx),
                tuple(figures),
                tuple(notes),
                _order_questions(pdf, ctx),
                doubt if isinstance(doubt, _title.Doubt) else None,
                tuple(fields),
                tuple(places),
            )
        )

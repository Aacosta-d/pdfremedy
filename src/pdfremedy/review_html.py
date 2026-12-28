"""The page ``review`` writes: the questions only a person can answer.

One self-contained file that works from disk. Its Content-Security-Policy allows no network
request and only the stylesheet and script written into it, by hash. Everything that comes from
a PDF or a path is cleaned with :func:`report.clean` and then HTML-escaped.
"""

from __future__ import annotations

import base64
import hashlib
import html
import os
import shlex
import struct
import unicodedata
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from importlib import resources
from typing import TypeVar

from pdfremedy import html_report, report
from pdfremedy.answers import MAX_ALT, MAX_FIELD_NAME, MAX_NAME
from pdfremedy.core.model import FileAnswers
from pdfremedy.fixes._tagplan_ask import OrderQuestion
from pdfremedy.fixes._title import MAX_LENGTH as MAX_TITLE
from pdfremedy.fixes._title import Doubt
from pdfremedy.fixes.lang import LANG_PATTERN
from pdfremedy.questions import FieldQuestion, FigureQuestion, PlaceQuestion

MAX_HTML_IMAGE_BYTES = 40 * 1024 * 1024  # of PNG in the whole page
SHOWN_PAGES = 30
JUMP_FROM = 7  # blocks: a list this long also gets a "move to" field

LANGUAGES = (
    ("en", "English"),
    ("es", "Spanish"),
    ("fr", "French"),
    ("de", "German"),
    ("pt", "Portuguese"),
    ("it", "Italian"),
    ("zh", "Chinese"),
    ("ja", "Japanese"),
    ("ko", "Korean"),
    ("vi", "Vietnamese"),
    ("ar", "Arabic"),
    ("ru", "Russian"),
)


@dataclass
class ReviewFile:
    name: str
    sha: str = ""
    ask_title: bool = False
    suggestion: str | None = None
    ask_lang: bool = False
    figures: tuple[FigureQuestion, ...] = ()
    orders: tuple[OrderQuestion, ...] = ()
    fields: tuple[FieldQuestion, ...] = ()
    places: tuple[PlaceQuestion, ...] = ()
    notes: tuple[str, ...] = ()
    previous: FileAnswers = field(default_factory=FileAnswers)
    error: str | None = None
    same_as: str | None = None
    title_doubt: Doubt | None = None
    """The title the file has now, when it looks wrong."""

    @property
    def questions(self) -> int:
        asked = len(self.figures) + len(self.orders) + len(self.fields) + len(self.places)
        return self.ask_title + self.ask_lang + asked


def _e(text: object, limit: int = report.MAX_LINE, keep: str = "") -> str:
    return html.escape(report.clean(text, limit, keep), quote=True)


def stylesheet() -> str:
    """What the page adds to the report's stylesheet."""
    return _asset("review.css")


def shell_quote(word: str, *, windows: bool) -> str:
    """``word`` for the shell of the reader. ``cmd.exe`` only knows double quotes; PowerShell
    expands ``$`` and backticks inside them, so a word with those gets single ones."""
    quoted = shlex.quote(word)
    if windows and quoted != word and not set('$`"') & set(word):
        return f'"{word}"'
    return quoted


def _command(words: Sequence[str]) -> str:
    """A shell command, HTML-escaped. Spaces inside a path stay as they are."""
    safe: list[str] = []
    for word in words:
        kept = "".join(
            ch
            for ch in word
            if ch in report.JOINERS
            or unicodedata.category(ch) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
        )
        safe.append(shell_quote(kept, windows=os.name == "nt"))
    return html.escape(" ".join(safe))


def _asset(name: str) -> str:
    return (resources.files("pdfremedy") / name).read_text(encoding="utf-8")


def _hash(text: str) -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()


def _pages(pages: Sequence[int]) -> str:
    if not pages:
        return "page unknown"
    shown = ", ".join(str(p) for p in pages[:SHOWN_PAGES])
    more = f" and {len(pages) - SHOWN_PAGES} more" if len(pages) > SHOWN_PAGES else ""
    return f"{'page' if len(pages) == 1 else 'pages'} {shown}{more}"


def _title_question(i: int, f: ReviewFile) -> str:
    field_id = f"f{i}-title"
    value = _e(f.previous.title or "", MAX_TITLE, report.JOINERS)
    hint = ""
    if f.ask_lang:
        hint = (
            '<p class="hint">The title can only be saved if the document also has a language, '
            "so answer that question too.</p>"
        )
    now = ""
    doubt = f.title_doubt
    if doubt is not None:
        title = _e(doubt.title, MAX_TITLE, report.JOINERS)
        keep = ""
        if len(doubt.title) <= MAX_TITLE:
            keep = (
                f'<button type="button" class="use" data-title="{title}">Keep this title</button>'
            )
        now = (
            f'<div class="suggestion"><p>The title now is <strong>{title}</strong>. '
            f"{_e(doubt.why)} Keep it, or write a better one.</p>{keep}</div>"
        )
    suggestion = ""
    if f.suggestion and (doubt is None or f.suggestion != doubt.title):
        text = _e(f.suggestion, MAX_TITLE)
        suggestion = (
            f'<div class="suggestion"><p>Text on page 1 that may be the title: '
            f"<strong>{text}</strong></p>"
            f'<button type="button" class="use" data-title="{text}">Use this title</button></div>'
        )
    return (
        '<fieldset class="question" data-type="title"><legend>Document title</legend>'
        f"{now}"
        f'<label for="{field_id}">A short name that says what the document is</label>'
        f'<input type="text" id="{field_id}" maxlength="{MAX_TITLE}" value="{value}" '
        f'autocomplete="off" aria-describedby="{field_id}-error">'
        f'<p class="error" id="{field_id}-error" hidden>This title is too long. The limit is '
        f"{MAX_TITLE} characters.</p>"
        f"{suggestion}{hint}</fieldset>"
    )


def _lang_question(i: int, f: ReviewFile) -> str:
    chosen = f.previous.lang or ""
    known = chosen in dict(LANGUAGES)
    other = bool(chosen) and not known
    options = '<option value="">Choose a language</option>' + "".join(
        f'<option value="{code}"{" selected" if code == chosen else ""}>{name}</option>'
        for code, name in LANGUAGES
    )
    options += f'<option value="other"{" selected" if other else ""}>Another language</option>'
    return (
        '<fieldset class="question" data-type="lang"><legend>Document language</legend>'
        f'<label for="f{i}-lang">The main language of the text</label>'
        f'<select id="f{i}-lang">{options}</select>'
        f'<div class="other"{"" if other else " hidden"}>'
        f'<label for="f{i}-other">Language code, for example nl (Dutch) or haw (Hawaiian)</label>'
        f'<input type="text" id="f{i}-other" data-pattern="{html.escape(LANG_PATTERN)}" '
        f'aria-describedby="f{i}-error" value="{_e(chosen if other else "", 100)}" '
        'autocomplete="off">'
        f'<p class="error" id="f{i}-error" hidden>That is not a language code. '
        "It looks like nl, haw or es-MX.</p></div></fieldset>"
    )


def _figures(i: int, f: ReviewFile, files_with: Mapping[str, int]) -> str:
    """The questions about pictures. Those that are only a line go together at the end."""
    plain = [q for q in f.figures if not q.line]
    lines = [q for q in f.figures if q.line]

    def others(q: FigureQuestion) -> int:
        return files_with[q.cutout] - 1 if q.cutout else 0

    out = [_figure_question(i, n, f, q, others(q)) for n, q in enumerate(plain, 1)]
    if lines:
        total = len(lines)
        head, button = (
            ("1 picture is only a line", "Mark it as decoration")
            if total == 1
            else (f"{total} pictures are only lines", f"Mark all {total} as decoration")
        )
        items = "".join(
            _figure_question(i, n, f, q, others(q)) for n, q in enumerate(lines, len(plain) + 1)
        )
        out.append(
            f'<fieldset class="lines"><legend>{head}</legend>'
            '<p class="hint">Lines like these are often decoration. Mark them all at once, or '
            "answer each one.</p>"
            f'<button type="button" class="all-lines" aria-pressed="false">{button}</button>'
            f"{items}</fieldset>"
        )
    return "".join(out)


def _figure_question(i: int, n: int, f: ReviewFile, q: FigureQuestion, others: int) -> str:
    """``others`` is in how many other files of the page the same picture is asked."""
    where = _pages(q.pages)
    previous = {a.id: a for a in f.previous.figures}
    before = next((previous[x] for x in q.ids if x in previous), None)
    checked = " checked" if before is not None and before.alt is None else ""
    text = _e(before.alt if before is not None and before.alt else "", MAX_ALT, report.JOINERS)
    if q.png is not None:
        kind = "The whole of" if q.whole_page else "Part of"
        data = base64.b64encode(q.png).decode()
        picture = (
            f'<div class="picture"><img src="data:image/png;base64,{data}" '
            f'alt="{kind} page {q.pages[0]}, with the picture this question is about" '
            'loading="lazy"></div>'
        )
        if q.whole_page:
            picture += (
                '<p class="hint">The exact area of this picture could not be worked out, so '
                "the whole page is shown.</p>"
            )
    else:
        why = q.missing or "Open the PDF to see it."
        picture = f'<p class="hint">No picture here. {_e(why)}</p>'
    again = ""
    if q.has_text:
        again += (
            '<p class="hint"><strong>This picture contains text.</strong> If the text says '
            "something the reader needs, put it in the description.</p>"
        )
    if q.text:
        words = _e(q.text, 400, report.JOINERS)
        again += (
            f'<div class="suggestion"><p>Text in this picture: <q>{words}</q></p>'
            f'<button type="button" class="take" data-text="{words}">Use as description</button>'
            "</div>"
        )
    if q.untagged:
        again = (
            '<p class="hint">This picture has no tag, so a screen reader does not know it is '
            "there. Describe it, or mark it as decoration.</p>"
        ) + again
    if q.once_on is not None:
        again += (
            f'<p class="hint">It is in the same place on {len(q.pages)} pages. A description '
            f"is read once, on page {q.once_on}; the other pages are marked as decoration.</p>"
        )
    elif q.untagged > 1 and len(q.ids) == 1:
        again += (
            f'<p class="hint">This picture appears {q.untagged} times. One answer covers all '
            "of them.</p>"
        )
    if len(q.ids) == 1 and len(q.pages) > 1 and not q.untagged:
        again += (
            f'<p class="hint">This picture runs over several pages; only the part on page '
            f"{q.pages[0]} is shown.</p>"
        )
    if len(q.ids) > 1 and q.once_on is None:
        times = "more than once" if q.untagged else f"{len(q.ids)} times"
        again += (
            f'<p class="hint">The same picture appears {times}. One answer covers all of them.</p>'
        )
    ids = _e(" ".join(q.ids), 1_000_000)
    same = everywhere = ""
    if others and q.cutout:
        same = f' data-same="{_e(q.cutout, 64)}"'
        files, button = (
            ("1 other file", "Use this answer in that file too")
            if others == 1
            else (f"{others} other files", "Use this answer in all of them")
        )
        everywhere = (
            f'<div class="suggestion"><p id="f{i}-p{n}-same">This picture is also in {files}.</p>'
            '<button type="button" class="everywhere" aria-disabled="true" '
            f'aria-describedby="f{i}-p{n}-same">{button}</button></div>'
        )
    return (
        f'<fieldset class="question" data-type="figure" data-ids="{ids}"{same}>'
        f"<legend>Picture {n}, {where}{' (no tag)' if q.untagged else ''}</legend>{picture}{again}"
        f'<label for="f{i}-p{n}">Describe what the image tells the reader</label>'
        f'<textarea id="f{i}-p{n}" maxlength="{MAX_ALT}" aria-describedby="f{i}-p{n}-error">'
        f"{text}</textarea>"
        f'<p class="error" id="f{i}-p{n}-error" hidden>This description is too long. The limit '
        f"is {MAX_ALT} characters.</p>"
        f'<label class="check"><input type="checkbox"{checked}> Decorative, skip it</label>'
        f"{everywhere}</fieldset>"
    )


def _field_picture(q: FieldQuestion | PlaceQuestion, page: int) -> str:
    """A cut-out of the page with the field outlined: a heavy line with a white rim, which is
    seen without its colour."""
    if q.png is None:
        why = q.missing or "Open the PDF to see it."
        return (
            f'<p class="hint">No picture here. {_e(why)} The field is {_e(q.where)} on page '
            f"{page}.</p>"
        )
    data = base64.b64encode(q.png).decode()
    width, height = struct.unpack(">II", q.png[16:24])
    shapes: list[str] = []
    for x0, y0, x1, y1 in q.boxes:
        box = (
            f'x="{x0 * width - 6:.1f}" y="{y0 * height - 6:.1f}" '
            f'width="{(x1 - x0) * width + 12:.1f}" height="{(y1 - y0) * height + 12:.1f}" rx="3"'
        )
        shapes.append(f'<rect class="halo" {box}/><rect class="mark" {box}/>')
    return (
        '<button type="button" class="zoom" aria-pressed="false">Larger picture</button>'
        f'<div class="sheet crop" tabindex="0" role="group" aria-label="Picture of the field">'
        '<div class="page">'
        f'<img src="data:image/png;base64,{data}" alt="Part of page {page}, with the '
        'field this question is about outlined" loading="lazy">'
        f'<svg viewBox="0 0 {width} {height}" aria-hidden="true">{"".join(shapes)}</svg>'
        "</div></div>"
    )


def _field_question(i: int, n: int, f: ReviewFile, q: FieldQuestion) -> str:
    before = next((a.name for a in f.previous.fields if a.id == q.id), "")
    field_id = f"f{i}-x{n}"
    page = q.pages[0]
    suggestion = ""
    if q.suggestion:
        text = _e(q.suggestion, MAX_FIELD_NAME, report.JOINERS)
        suggestion = (
            f'<div class="suggestion"><p id="{field_id}-near">Suggestion: <q>{text}</q></p>'
            f'<button type="button" class="use" data-title="{text}" '
            f'aria-describedby="{field_id}-near">Use</button></div>'
        )
    several = ""
    if len(q.pages) > 1:
        several = (
            f'<p class="hint">This field appears on {_pages(q.pages)}. One answer covers all '
            "of them.</p>"
        )
    return (
        f'<fieldset class="question" data-type="field" data-id="{_e(q.id, 64)}">'
        f"<legend>Field {n}, page {page}: {_e(q.kind.lower())}</legend>"
        f"{_field_picture(q, page)}{several}"
        f'<label for="{field_id}">Name of this field</label>'
        f'<input type="text" id="{field_id}" maxlength="{MAX_FIELD_NAME}" '
        f'value="{_e(before, MAX_FIELD_NAME, report.JOINERS)}" autocomplete="off" '
        f'aria-describedby="{field_id}-error">'
        f'<p class="error" id="{field_id}-error" hidden>This name is too long. The limit is '
        f"{MAX_FIELD_NAME} characters.</p>"
        f"{suggestion}</fieldset>"
    )


def _field_questions(i: int, f: ReviewFile) -> str:
    if not f.fields:
        return ""
    hint = ""
    if f.ask_lang:
        hint = (
            " A name can only be saved if the document also has a language, so answer that "
            "question too."
        )
    items = "".join(_field_question(i, n, f, q) for n, q in enumerate(f.fields, 1))
    return (
        "<h3>Form fields</h3>"
        '<p class="note">What does each field ask for? A screen reader says this when someone '
        f"reaches the field.{hint}</p>{items}"
    )


def _place_question(i: int, n: int, number: int, f: ReviewFile, q: PlaceQuestion) -> str:
    """``n`` makes its ids unique; ``number`` is the one in its legend."""
    before = next((a.after for a in f.previous.places if a.id == q.id), None)
    ident = f"f{i}-w{n}"
    choices = "".join(
        f'<label class="check"><input type="radio" name="{ident}" value="{value}"'
        f"{' checked' if value == before else ''}> <span>{_e(text, 200, report.JOINERS)}</span>"
        "</label>"
        for value, text in q.choices
    )
    return (
        f'<fieldset class="question" data-type="place" data-id="{_e(q.id, 64)}">'
        f"<legend>Field {number}, page {q.page}: {_e(q.kind.lower())}</legend>"
        f"{_field_picture(q, q.page)}"
        f'<p class="ask" id="{ident}-ask">Which text comes just before this field when the '
        "page is read aloud?</p>"
        f'<div class="choices" role="radiogroup" aria-labelledby="{ident}-ask">{choices}'
        f'<label class="check"><input type="radio" name="{ident}" value=""> '
        "<span>I do not know</span></label></div></fieldset>"
    )


def _place_questions(i: int, f: ReviewFile) -> str:
    if not f.places:
        return ""
    # a field that is also asked for a name keeps its number
    named = {q.id: n for n, q in enumerate(f.fields, 1)}
    number = len(f.fields)
    items: list[str] = []
    for n, q in enumerate(f.places, 1):
        if q.id not in named:
            number += 1
        items.append(_place_question(i, n, named.get(q.id, number), f, q))
    return (
        "<h3>Where form fields are read</h3>"
        '<p class="note">A screen reader reads a page in order. The page does not show which '
        "text goes with these fields. The field is outlined in each picture.</p>"
        f"{''.join(items)}"
    )


_Pictured = TypeVar("_Pictured", FieldQuestion, PlaceQuestion)


def within_budget_fields(
    fields: Sequence[_Pictured], left: int
) -> tuple[tuple[_Pictured, ...], int]:
    """Like :func:`within_budget`, for the pictures of the form fields."""
    out: list[_Pictured] = []
    for q in fields:
        if q.png is not None:
            if len(q.png) > left:
                q = replace(q, png=None, missing="Picture left out to keep this page small.")
            else:
                left -= len(q.png)
        out.append(q)
    return tuple(out), left


Area = tuple[float, float, float, float]


def _overlap(a: Area, b: Area) -> float:
    """The area two rectangles share."""
    wide, high = min(a[2], b[2]) - max(a[0], b[0]), min(a[3], b[3]) - max(a[1], b[1])
    return wide * high if wide > 0 and high > 0 else 0.0


def _badge_places(
    blocks: Sequence[Sequence[Area]], size: tuple[float, float], page: tuple[int, int]
) -> list[tuple[float, float]]:
    """Where the number of each block goes: left of it, else above, right or below, off its
    own text and where it hides least of the other blocks and numbers."""
    (wide, high), (width, height) = size, page
    every = [r for rects in blocks for r in rects]
    taken: list[Area] = []
    out: list[tuple[float, float]] = []
    for rects in blocks:
        x0, y0, x1, y1 = rects[0]
        places = [(x0 - wide - 2, y0), (x0, y0 - high - 2), (x1 + 2, y0), (x0, y1 + 2)]
        places = [
            (x, y) for x, y in places if 0 <= x <= width - wide and 0 <= y <= height - high
        ] or [(max(0.0, x0 - wide - 2), max(0.0, y0 - high - 2))]

        def hidden(
            at: tuple[float, float], own_rects: Sequence[Area] = rects
        ) -> tuple[float, float]:
            area = (at[0], at[1], at[0] + wide, at[1] + high)
            own = sum(_overlap(area, r) for r in own_rects)
            return own, sum(_overlap(area, r) for r in [*every, *taken])

        best = min(places, key=hidden)  # the first of equals
        taken.append((best[0], best[1], best[0] + wide, best[1] + high))
        out.append(best)
    return out


def _order_picture(q: OrderQuestion) -> str:
    """The page with each block outlined and numbered. The script rewrites the numbers when
    the person moves a block; the list beside it says the same in text."""
    if q.png is None:
        why = q.missing or "Open the PDF to see it."
        return f'<p class="hint">No picture here. {_e(why)} Check the order against the PDF.</p>'
    data = base64.b64encode(q.png).decode()
    width, height = struct.unpack(">II", q.png[16:24])
    size = max(width, height) / 45
    areas = [
        [(x0 * width, y0 * height, x1 * width, y1 * height) for x0, y0, x1, y1 in rects]
        for rects in q.boxes
    ]
    wide, high = size * 1.7, size * 1.25
    shapes: list[str] = []
    labels: list[str] = []
    places = _badge_places(areas, (wide, high), (width, height))
    for n, (rects, (at_x, at_y)) in enumerate(zip(areas, places, strict=True), 1):
        shapes += [
            f'<rect class="box" data-n="{n}" x="{x0:.1f}" y="{y0:.1f}" '
            f'width="{x1 - x0:.1f}" height="{y1 - y0:.1f}"/>'
            for x0, y0, x1, y1 in rects
        ]
        labels.append(
            f'<g class="badge" data-n="{n}"><rect x="{at_x:.1f}" y="{at_y:.1f}" '
            f'width="{wide:.1f}" height="{high:.1f}" rx="{size / 5:.1f}"/>'
            f'<text x="{at_x + wide / 2:.1f}" y="{at_y + size * 0.97:.1f}" '
            f'font-size="{size:.1f}" text-anchor="middle">{n}</text></g>'
        )
    return (
        '<button type="button" class="zoom" aria-pressed="false">Larger picture</button>'
        f'<div class="sheet" tabindex="0" role="group" aria-label="Picture of page {q.page}">'
        '<div class="page">'
        f'<img src="data:image/png;base64,{data}" alt="Page {q.page} with each block of text '
        'outlined and numbered" loading="lazy">'
        f'<svg viewBox="0 0 {width} {height}" aria-hidden="true">'
        f"{''.join(shapes)}{''.join(labels)}</svg></div></div>"
    )


def _order_item(i: int, page: int, n: int, at: int, total: int, text: str) -> str:
    """One block of the list. ``n`` is its number in the question, ``at`` its position now,
    which is also in the name of each control, so that equal texts stay apart."""
    name = _e(text, 60)
    jump = ""
    if total >= JUMP_FROM:
        field_id = f"f{i}-o{page}-{n}"
        jump = (
            f'<span class="jump"><label for="{field_id}">Move to position</label>'
            f'<input type="number" id="{field_id}" class="to" min="1" max="{total}" '
            f'inputmode="numeric" aria-label="Move to position, block {at}: {name}">'
            f'<button type="button" class="go" aria-label="Move block {at}: {name}">Move'
            "</button></span>"
        )
    return (
        f'<li data-n="{n}"><p class="what"><span class="pos">{at}.</span> '
        f'<span class="text">{_e(text, 200)}</span></p><div class="moves" data-name="{name}">'
        f'<button type="button" class="up" aria-label="Move up, block {at}: {name}">Move up'
        "</button>"
        f'<button type="button" class="down" aria-label="Move down, block {at}: {name}">'
        f"Move down</button>{jump}</div></li>"
    )


def _order_question(i: int, f: ReviewFile, q: OrderQuestion) -> str:
    total = len(q.texts)
    order = list(range(1, total + 1))
    checked = ""
    before = next((a for a in f.previous.orders if a.page == q.page), None)
    hint = ""
    if before is not None:
        if before.id == q.id and sorted(before.order) == order:
            order, checked = list(before.order), " checked"
        else:
            hint = (
                '<p class="hint">This page changed since you answered, so your earlier order '
                "is not shown.</p>"
            )
    items = "".join(
        _order_item(i, q.page, n, at, total, q.texts[n - 1]) for at, n in enumerate(order, 1)
    )
    return (
        f'<fieldset class="question" data-type="order" data-page="{q.page}" '
        f'data-id="{_e(q.id, 64)}"><legend>Reading order, page {q.page}</legend>'
        f"{_order_picture(q)}{hint}"
        f'<ol class="order" role="list" aria-label="Blocks of page {q.page} in reading order">'
        f"{items}</ol>"
        f'<label class="check"><input type="checkbox" class="confirm"{checked}> '
        "I checked this order against the page</label></fieldset>"
    )


def _order_intro(f: ReviewFile) -> str:
    if not f.orders:
        return ""
    pages = _pages([q.page for q in f.orders])
    every = (
        f"all {len(f.orders)} of its order questions ({pages})"
        if len(f.orders) > 1
        else f"the order question for {pages}"
    )
    return (
        '<p class="note">Reading order is the order in which a screen reader reads out the '
        "blocks of text on a page. pdfremedy could not tell whether the order in this file is "
        "right. Put each list in the order you would read the page aloud, then tick the box. "
        f"The document is only tagged if you confirm {every}.</p>"
    )


def within_budget_orders(
    orders: Sequence[OrderQuestion], left: int
) -> tuple[tuple[OrderQuestion, ...], int]:
    """Like :func:`within_budget`, for the page pictures of the order questions."""
    out: list[OrderQuestion] = []
    for q in orders:
        if q.png is not None:
            if len(q.png) > left:
                q = replace(q, png=None, missing="Picture left out to keep this page small.")
            else:
                left -= len(q.png)
        out.append(q)
    return tuple(out), left


def within_budget(
    figures: Sequence[FigureQuestion], left: int
) -> tuple[tuple[FigureQuestion, ...], int]:
    """The same questions, without the pictures that no longer fit in ``left`` bytes, and what
    is left after them. Every question stays."""
    out: list[FigureQuestion] = []
    for q in figures:
        if q.png is not None:
            if len(q.png) > left:
                q = replace(
                    q,
                    png=None,
                    missing="Picture left out to keep this page small. Open the PDF to see it.",
                )
            else:
                left -= len(q.png)
        out.append(q)
    return tuple(out), left


def _sections(files: Sequence[ReviewFile]) -> str:
    out: list[str] = []
    # in how many files each picture is asked
    files_with = Counter(key for f in files for key in {q.cutout for q in f.figures if q.cutout})
    for i, f in enumerate(files, 1):
        if not f.questions and not f.notes:
            continue
        body = [f"<h2>{_e(f.name, 300)}</h2>"]
        body += [f'<p class="note">{_e(n, 300)}</p>' for n in f.notes]
        if f.ask_title:
            body.append(_title_question(i, f))
        if f.ask_lang:
            body.append(_lang_question(i, f))
        body.append(_order_intro(f))
        body += [_order_question(i, f, q) for q in f.orders]
        body.append(_figures(i, f, files_with))
        body.append(_field_questions(i, f))
        body.append(_place_questions(i, f))
        out.append(
            f'<section class="file" data-sha="{_e(f.sha, 64)}" '
            f'data-name="{_e(f.name, MAX_NAME)}">{"".join(body)}</section>'
        )
    return "".join(out)


def _listed(title: str, items: Sequence[str]) -> str:
    if not items:
        return ""
    return f"<h2>{title}</h2><ul>{''.join(f'<li>{x}</li>' for x in items)}</ul>"


def render(
    files: Sequence[ReviewFile],
    source: str,
    folder: bool,
    *,
    recursive: bool = False,
    lang: str | None = None,
    second: bool = False,
    embedded: bool = False,
) -> str:
    """The review page for ``files``. ``source`` is the input as the person typed it;
    ``recursive`` and ``lang`` go back into the commands it shows. ``second`` says the page was
    made with answers, so the fixed copies of the first round are there to be replaced.
    ``embedded`` is the page inside the desktop app: it hands the answers to the window around
    it, so it has no files to load or save and no commands to show."""
    css = html_report.CSS + stylesheet()
    js = _asset("review.js")
    policy = (
        f"default-src 'none'; img-src data:; font-src data:; style-src '{_hash(css)}'; "
        f"script-src '{_hash(js)}'; base-uri 'none'; form-action 'none'"
    )
    total = sum(f.questions for f in files)
    ids = "".join(
        f"{f.sha}:{f.ask_title}{f.ask_lang}{[q.ids for q in f.figures]}"
        f"{[q.id for q in f.orders]}{[q.id for q in f.fields]}"
        f"{[(q.id, q.choices) for q in f.places]}{f.previous};"
        for f in files
    )
    key = hashlib.sha256(ids.encode()).hexdigest()[:32]
    path = f"./{source}" if source.startswith("-") else source
    flags = ["--recursive"] if recursive else []
    flags += ["--lang", lang] if lang else []
    out = "fixed" if folder else "fixed.pdf"
    replacing = ["--force"] if second else []
    command = _command(
        ["pdfremedy", "fix", path, "-o", out, "--answers", "answers.json", *flags, *replacing]
    )
    again = _command(
        ["pdfremedy", "review", path, "--answers", "answers.json", "-o", "review2.html", *flags]
    )
    forced = " --force replaces the copies from the first round." if second else ""
    quiet = [
        _e(f.name, 300)
        for f in files
        if not f.questions and not f.notes and f.error is None and f.same_as is None
    ]
    failed = [f"{_e(f.name, 300)}: {_e(f.error, 400)}" for f in files if f.error is not None]
    copies = [
        f"{_e(f.name, 300)} is the same file as {_e(f.same_as, 300)}. One answer covers both."
        for f in files
        if f.same_as is not None
    ]
    load = (
        '<label class="filebutton">Load answers'
        '<input type="file" id="load" accept=".json,application/json"></label>'
    )
    progress = f'<div class="progress"><p class="count" id="count">0 of {total} answered</p>'
    if total > 1:
        progress += '<button type="button" id="next">Next unanswered</button>'
    progress += "</div>"
    if total and embedded:
        intro = (
            "<p>Answer the questions you can and leave the rest empty.</p>"
            f'<div class="toolbar">{progress}'
            '<button type="button" class="primary" id="save">Apply answers</button>'
            '<p id="status" role="status"></p></div>'
        )
        after = ""
    elif total:
        intro = (
            "<p>pdfremedy can fix a lot on its own. The questions below need a person. "
            "Answer the ones you can and leave the rest empty. This page does not change your "
            "PDF files and sends nothing over the internet.</p>"
            f'<div class="toolbar">{progress}'
            f"{load}"
            '<button type="button" class="primary" id="save">Save answers</button>'
            '<p id="status" role="status"></p></div>'
        )
        after = (
            "<h2>After you save</h2>"
            '<ol class="steps"><li>Save answers downloads a file named answers.json, usually '
            "into your Downloads folder. Move it to the folder where you run pdfremedy.</li>"
            "<li>Run this command, or send the file to the person who runs pdfremedy for you."
            f"{forced}<pre>{command}</pre></li>"
            "<li>If a document had no language or no tags, new pictures can appear once it "
            "does. pdfremedy will say so. To answer them, run:"
            f"<pre>{again}</pre></li></ol>"
        )
    else:
        intro = "<p>There is nothing to answer in these files.</p>"
        after = ""
    body = (
        f"<h1>Questions about your documents</h1>"
        '<noscript><p class="warn">Turn on JavaScript to save your answers.</p></noscript>'
        f"{intro}{_sections(files)}"
        f"{_listed('Files with no questions', quiet)}"
        f"{_listed('Repeated files', copies)}"
        f"{_listed('Files that could not be processed', failed)}"
        f"{after}"
    )
    script = f"<script>{js}</script>" if total else ""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>pdfremedy: questions about your documents</title>
<style>{css}</style>
</head>
<body data-key="{key}"{" data-embedded" if embedded else ""}>
<main>
{body}
</main>
{script}
</body>
</html>
"""

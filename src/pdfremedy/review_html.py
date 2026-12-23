"""The page ``review`` writes: the questions only a person can answer.

One self-contained file that works from disk. Its Content-Security-Policy allows no network
request and only the stylesheet and script written into it, by hash. Everything that comes from
a PDF or a path is cleaned with :func:`report.clean` and then HTML-escaped.
"""

from __future__ import annotations

import base64
import hashlib
import html
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from importlib import resources

from pdfremedy import html_report, report
from pdfremedy.answers import MAX_ALT, MAX_NAME
from pdfremedy.core.model import FileAnswers
from pdfremedy.fixes._title import MAX_LENGTH as MAX_TITLE
from pdfremedy.fixes.lang import LANG_PATTERN
from pdfremedy.questions import FigureQuestion

MAX_HTML_IMAGE_BYTES = 40 * 1024 * 1024  # of PNG in the whole page
SHOWN_PAGES = 30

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
    notes: tuple[str, ...] = ()
    previous: FileAnswers = field(default_factory=FileAnswers)
    error: str | None = None
    same_as: str | None = None

    @property
    def questions(self) -> int:
        return self.ask_title + self.ask_lang + len(self.figures)


def _e(text: object, limit: int = report.MAX_LINE) -> str:
    return html.escape(report.clean(text, limit), quote=True)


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
    value = _e(f.previous.title or "", MAX_TITLE)
    hint = ""
    if f.ask_lang:
        hint = (
            '<p class="hint">The title can only be saved if the document also has a language, '
            "so answer that question too.</p>"
        )
    suggestion = ""
    if f.suggestion:
        text = _e(f.suggestion, MAX_TITLE)
        suggestion = (
            f'<div class="suggestion"><p>Text on page 1 that may be the title: '
            f"<strong>{text}</strong></p>"
            f'<button type="button" class="use" data-title="{text}">Use this title</button></div>'
        )
    return (
        '<fieldset class="question" data-type="title"><legend>Document title</legend>'
        f'<label for="{field_id}">A short name that says what the document is</label>'
        f'<input type="text" id="{field_id}" maxlength="{MAX_TITLE}" value="{value}" '
        'autocomplete="off">'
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


def _figure_question(i: int, n: int, f: ReviewFile, q: FigureQuestion) -> str:
    where = _pages(q.pages)
    previous = {a.id: a for a in f.previous.figures}
    before = next((previous[x] for x in q.ids if x in previous), None)
    checked = " checked" if before is not None and before.alt is None else ""
    text = _e(before.alt if before is not None and before.alt else "", MAX_ALT)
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
    if len(q.ids) > 1:
        again = (
            f'<p class="hint">The same picture appears {len(q.ids)} times. '
            "One answer covers all of them.</p>"
        )
    ids = _e(" ".join(q.ids), 1_000_000)
    return (
        f'<fieldset class="question" data-type="figure" data-ids="{ids}">'
        f"<legend>Picture {n}, {where}</legend>{picture}{again}"
        f'<label for="f{i}-p{n}">Describe what the image tells the reader</label>'
        f'<textarea id="f{i}-p{n}" maxlength="{MAX_ALT}">{text}</textarea>'
        f'<label class="check"><input type="checkbox"{checked}> Decorative, skip it</label>'
        "</fieldset>"
    )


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
    for i, f in enumerate(files, 1):
        if not f.questions and not f.notes:
            continue
        body = [f"<h2>{_e(f.name, 300)}</h2>"]
        body += [f'<p class="note">{_e(n, 300)}</p>' for n in f.notes]
        if f.ask_title:
            body.append(_title_question(i, f))
        if f.ask_lang:
            body.append(_lang_question(i, f))
        body += [_figure_question(i, n, f, q) for n, q in enumerate(f.figures, 1)]
        out.append(
            f'<section class="file" data-sha="{_e(f.sha, 64)}" '
            f'data-name="{_e(f.name, MAX_NAME)}">{"".join(body)}</section>'
        )
    return "".join(out)


def _listed(title: str, items: Sequence[str]) -> str:
    if not items:
        return ""
    return f"<h2>{title}</h2><ul>{''.join(f'<li>{x}</li>' for x in items)}</ul>"


def render(files: Sequence[ReviewFile], source: str, folder: bool) -> str:
    """The review page for ``files``. ``source`` is the input as the person typed it."""
    css = html_report.CSS + _asset("review.css")
    js = _asset("review.js")
    policy = (
        f"default-src 'none'; img-src data:; style-src '{_hash(css)}'; "
        f"script-src '{_hash(js)}'; base-uri 'none'; form-action 'none'"
    )
    total = sum(f.questions for f in files)
    ids = "".join(f"{f.sha}:{f.ask_title}{f.ask_lang}{[q.ids for q in f.figures]};" for f in files)
    key = hashlib.sha256(ids.encode()).hexdigest()[:32]
    quoted = shlex.quote(report.clean(source, 1000))
    out = "fixed" if folder else "fixed.pdf"
    command = f"pdfremedy fix {quoted} -o {out} --answers answers.json"
    again = f"pdfremedy review {quoted} --answers answers.json -o review2.html"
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
    if total:
        intro = (
            "<p>pdfremedy can fix a lot on its own. The questions below need a person. "
            "Answer the ones you can and leave the rest empty. This page does not change your "
            "PDF files and sends nothing over the internet.</p>"
            '<div class="toolbar"><p class="count" id="count">'
            f"0 of {total} answered</p>"
            '<label class="filebutton">Load answers'
            '<input type="file" id="load" accept=".json,application/json"></label>'
            '<button type="button" class="primary" id="save">Save answers</button>'
            '<p id="status" role="status"></p></div>'
        )
        after = (
            "<h2>After you save</h2>"
            '<ol class="steps"><li>Save answers downloads a file named answers.json, usually '
            "into your Downloads folder. Move it to the folder where you run pdfremedy.</li>"
            "<li>Run this command, or send the file to the person who runs pdfremedy for you."
            f"<pre>{_e(command, 1200)}</pre></li>"
            "<li>If a document had no language or no tags, new pictures can appear once it "
            "does. pdfremedy will say so. To answer them, run:"
            f"<pre>{_e(again, 1200)}</pre></li></ol>"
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
<body data-key="{key}">
<main>
{body}
</main>
{script}
</body>
</html>
"""

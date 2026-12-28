"""The HTML report for a folder run, written for people who are not technical.

One self-contained file: inline CSS with its font, no scripts, nothing external. Everything that
comes from a PDF or a path is cleaned with :func:`report.clean` and then HTML-escaped, because
the PDFs are untrusted.
"""

from __future__ import annotations

import base64
import html
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from importlib import resources
from typing import Literal

from pdfremedy import __version__, declare, report, rules
from pdfremedy.core.model import Note, PassResult
from pdfremedy.fixes._title import Doubt
from pdfremedy.folder import FileOutcome

VeraMode = Literal["ran", "off", "missing", "none"]

SHOWN_GROUPS = 8  # distinct notes per pass and file; the JSON output has all of them
SHOWN_PAGES = 12
SHOWN_RULES = 25
MAX_SHOWN_TITLE = 200

# Plain-language names for what each pass does. Unknown passes fall back to their own name.
FIXED = {
    "lang": "Set the document language",
    "heading-levels": "Renumbered headings so that no level is skipped",
    "heading-sections": "Put headings without a level in sections of their own",
    "title": "Fixed the document title",
    "marked": "Marked the document as tagged",
    "tabs-order": "Set the tab order on pages with links or form fields",
    "cidset": "Removed a font list that did not match the fonts",
    "link-contents": "Added descriptions to links",
    "link-struct": "Placed links in the document structure",
    "field-names": "Gave form fields the description their widgets carried",
    "list-items": "Put list item content inside the body of the item",
    "note-ids": "Gave footnotes the identifier the standard asks for",
    "artifact-tags": "Settled content that was marked as decoration and as content at once",
    "row-graphics": "Marked table lines and shading inside rows as decoration",
    "form-struct": "Placed form fields in the document structure",
    "artifacts-graphics": "Marked lines and shapes as decoration",
    "tag-basic": "Added basic tags (headings, paragraphs, lists) to an untagged document",
    "table-span": "Widened table cells that fill a whole row",
    "table-scope": "Said which table headers are for columns and which for rows",
    "layer-names": "Named the layer settings",
    "fonts": "Embedded free fonts in place of missing ones",
    declare.NAME: declare.MESSAGE,
    "answers": "Applied your answers about pictures and form fields",
}
PERSON = {
    "lang": "Document language",
    "heading-levels": "Heading levels",
    "heading-sections": "Headings without a level",
    "title": "Document title",
    "marked": "Tagging",
    "unlisted": "Content missing from the document structure",
    "tabs-order": "Tab order",
    "cidset": "Fonts",
    "link-contents": "Links without a description",
    "link-struct": "Links outside the document structure",
    "field-names": "Form fields without a description",
    "list-items": "List items",
    "note-ids": "Footnotes",
    "artifact-tags": "Content marked as decoration",
    "row-graphics": "Extra parts of table rows",
    "form-struct": "Form fields that are not tagged",
    "artifacts-graphics": "Graphics that were left alone",
    "tag-basic": "Tags that still need checking",
    "table-span": "Table rows",
    "table-scope": "Table headers",
    "layer-names": "Layer settings",
    "fonts": "Fonts that are not in the file",
    "answers": "Pictures, form fields and answers",
}


@dataclass(frozen=True)
class RunInfo:
    input_dir: str
    output_dir: str
    vera: VeraMode
    vera_version: str | None
    generated: datetime
    unused_answers: tuple[str, ...] = ()
    """Files named in answers.json that are not in this run."""


@dataclass(frozen=True)
class Status:
    key: str
    label: str


PASSES = Status("passes", "Passes the automatic PDF/UA-1 check (veraPDF)")
IMPROVED_PERSON = Status("improved", "Improved, still needs a person")
IMPROVED_UNCHECKED = Status("improved", "Improved, not checked by veraPDF")
UNCHANGED_PERSON = Status("unchanged", "Not changed, still needs a person")
UNCHANGED = Status("unchanged", "Not changed")
FAILED = Status("failed", "Could not be processed")


def status_of(o: FileOutcome) -> Status:
    if o.result is None:
        return FAILED
    v = o.verification
    if v.after is not None and v.error is None and not o.remains:
        return PASSES
    if o.changed:
        return IMPROVED_PERSON if o.remains else IMPROVED_UNCHECKED
    return UNCHANGED_PERSON if o.remains else UNCHANGED


def _e(text: object, limit: int = report.MAX_LINE) -> str:
    return html.escape(report.clean(text, limit), quote=True)


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def _pages(notes: Sequence[Note]) -> str:
    pages = sorted({n.page for n in notes if n.page is not None})
    if not pages:
        return ""
    shown = ", ".join(str(p) for p in pages[:SHOWN_PAGES])
    more = f" and {len(pages) - SHOWN_PAGES} more" if len(pages) > SHOWN_PAGES else ""
    return f"{'page' if len(pages) == 1 else 'pages'} {shown}{more}"


def _fixed(results: Mapping[str, PassResult]) -> str:
    items = []
    for name, res in results.items():
        if not res.changes:
            continue
        label = FIXED.get(name, name)
        count = _plural(len(res.changes), "change", "changes")
        where = _pages(res.changes)
        detail = f"{count}, {where}" if where else count
        items.append(f'<li>{_e(label)} <span class="muted">({_e(detail)})</span></li>')
    if not items:
        return "<p>Nothing was changed.</p>"
    return "<ul>" + "".join(items) + "</ul>"


WORSE = (
    "After the fix, some veraPDF rules fail more often than before. "
    "Check the new file before you use it."
)


def grouped(notes: Sequence[Note]) -> list[tuple[str, str]]:
    """Each different message once, with the pages it is about ("Page 2", or "")."""
    by_message: dict[str, list[int]] = {}
    for n in notes:
        pages = by_message.setdefault(report.clean(n.message, 300), [])
        if n.page is not None:
            pages.append(n.page)
    out: list[tuple[str, str]] = []
    for message, pages in by_message.items():
        where = _pages([Note("", p) for p in pages])
        out.append((where[:1].upper() + where[1:], message))
    return out


def _person(results: Mapping[str, PassResult], v: report.Verification) -> str:
    groups = []
    for name, res in results.items():
        if not res.pending:
            continue
        messages = grouped(res.pending)
        lines = []
        for where, message in messages[:SHOWN_GROUPS]:
            prefix = f"<strong>{_e(where)}:</strong> " if where else ""
            lines.append(f"<li>{prefix}{_e(message, 300)}</li>")
        hidden = len(messages) - SHOWN_GROUPS
        if hidden > 0:
            lines.append(f"<li>and {hidden} more.</li>")
        groups.append(
            f"<li><strong>{_e(PERSON.get(name, name))}</strong> "
            f'<span class="muted">({_e(_plural(len(res.pending), "item", "items"))})</span>'
            f"<ul>{''.join(lines)}</ul></li>"
        )
    parts = []
    if groups:
        parts.append("<ul>" + "".join(groups) + "</ul>")
    if v.worse:
        parts.append(f'<p class="warn">{WORSE}</p>')
    if v.error is not None:
        parts.append(f"<p>veraPDF could not check this file: {_e(v.error)}</p>")
    elif v.after is not None and v.after.rules:
        said = rules.explain(v.after.rules, v.after.descriptions, v.after.places)
        items = "".join(f"<li>{_e(line, 300)}</li>" for line in said[:SHOWN_RULES])
        more = len(said) - SHOWN_RULES
        if more > 0:
            items += f"<li>and {more} more.</li>"
        parts.append(f"<p>veraPDF still finds:</p><ul>{items}</ul>")
    if not parts and declare.NAME in results:
        return (
            "<p>Nothing else was flagged, but a person still has to review alt text and "
            "reading order.</p>"
        )
    if not parts:
        return "<p>Nothing was found that needs a person.</p>"
    return "".join(parts)


def title_warning(results: Mapping[str, PassResult]) -> str | None:
    """The sentence about a title that was kept and looks wrong, or None."""
    res = results.get("title")
    doubt = None if res is None else res.data
    if not isinstance(doubt, Doubt):
        return None
    return f'Check the title "{report.clean(doubt.title, MAX_SHOWN_TITLE)}". {doubt.why}'


def _warning(results: Mapping[str, PassResult]) -> str:
    said = title_warning(results)
    return "" if said is None else f"<h4>Title to check</h4><p>{_e(said, 400)}</p>"


def _rules(o: FileOutcome) -> str:
    v = o.verification
    if v.error is not None or v.before is None:
        return ""
    after = v.after or v.before
    head = (
        f"veraPDF {_e(v.version or '')}: failed checks {v.before.failed_checks} before, "
        f"{after.failed_checks} after."
    )
    listed: list[str] = []
    for rule, count in sorted(after.rules.items())[:SHOWN_RULES]:
        desc = _e(after.descriptions.get(rule, ""), 110)
        listed.append(f"<li><code>{_e(rule)}</code> x{count} {desc}</li>")
    if len(after.rules) > SHOWN_RULES:
        listed.append(f"<li>and {len(after.rules) - SHOWN_RULES} more.</li>")
    body = f"<ul>{''.join(listed)}</ul>" if listed else ""
    return (
        f'<div class="tech"><p><small>Technical details for experts. {head}'
        f"{' Rules still failing:' if listed else ''}</small></p>"
        f"<small>{body}</small></div>"
    )


def _file(i: int, o: FileOutcome) -> str:
    st = status_of(o)
    head = (
        f'<article class="file" id="file-{i}" aria-labelledby="file-{i}-h">'
        f'<h3 id="file-{i}-h">{_e(o.relative, 300)}</h3>'
        f'<p class="status">Status: '
        f'<strong class="badge status-{st.key}">{_e(st.label)}</strong></p>'
    )
    if o.result is None:
        return (
            head + f"<p>{_e(o.error or 'Unknown error.', 400)}</p>"
            "<p>No new file was written for this one.</p></article>"
        )
    return (
        head
        + "<h4>What pdfremedy fixed</h4>"
        + _fixed(o.result.results)
        + "<h4>What still needs a person</h4>"
        + _person(o.result.results, o.verification)
        + _warning(o.result.results)
        + _rules(o)
        + "</article>"
    )


def _vera_sentence(info: RunInfo) -> str:
    if info.vera == "ran":
        return f"Files were checked with veraPDF {_e(info.vera_version or '')}."
    if info.vera == "off":
        return (
            "veraPDF checks were turned off (--no-verify). This report does not say "
            "whether any file passes."
        )
    if info.vera == "none":
        return (
            "veraPDF could not check any file, so this report does not say whether any file passes."
        )
    return (
        "veraPDF was not found on this computer. This report does not say whether any "
        "file passes. To get that check, run: pdfremedy setup-verapdf"
    )


def _unused(names: Sequence[str]) -> str:
    if not names:
        return ""
    items = "".join(f"<li>{_e(n, 300)}</li>" for n in names)
    return (
        '<p class="warn">The answers file has answers for files that are not here or have '
        f"changed. They were not applied:</p><ul>{items}</ul>"
    )


def render(outcomes: Sequence[FileOutcome], info: RunInfo) -> str:
    statuses = [status_of(o) for o in outcomes]
    n = len(outcomes)
    passes = sum(s is PASSES for s in statuses)
    improved = sum(o.changed for o in outcomes)
    person = sum(o.remains for o in outcomes)
    failed = sum(s is FAILED for s in statuses)
    rows = [("Files processed", str(n))]
    if info.vera == "ran":
        rows.append(("Pass the automatic PDF/UA-1 check (veraPDF)", str(passes)))
    else:
        rows.append(("Pass the automatic PDF/UA-1 check (veraPDF)", "Not checked"))
    rows += [
        ("Improved by pdfremedy", str(improved)),
        ("Still need a person", str(person)),
        ("Could not be processed", str(failed)),
    ]
    summary = "".join(f'<tr><th scope="row">{_e(k)}</th><td>{_e(v)}</td></tr>' for k, v in rows)
    index = "".join(
        f'<tr><th scope="row"><a href="#file-{i}">{_e(o.relative, 300)}</a></th>'
        f'<td><span class="badge status-{s.key}">{_e(s.label)}</span></td></tr>'
        for i, (o, s) in enumerate(zip(outcomes, statuses, strict=True), 1)
    )
    sections = "".join(_file(i, o) for i, o in enumerate(outcomes, 1))
    stamp = info.generated.strftime("%Y-%m-%d %H:%M")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>pdfremedy report</title>
<style>{CSS}</style>
</head>
<body>
<main>
<h1>pdfremedy report</h1>
<dl class="meta">
<div><dt>Date</dt><dd class="date">{_e(stamp)}</dd></div>
<div><dt>Tool version</dt><dd>pdfremedy {_e(__version__)}</dd></div>
<div><dt>Original files</dt><dd>{_e(info.input_dir, 400)}</dd></div>
<div><dt>Fixed copies</dt><dd>{_e(info.output_dir, 400)}</dd></div>
</dl>
<p class="note">The original files were not changed. pdfremedy wrote fixed copies to the folder
above. It only makes changes that need no judgment. A person still has to check the reading
order and the alternative text of images, and decide whether each file is usable.</p>
{_unused(info.unused_answers)}<h2>Summary</h2>
<p>{_vera_sentence(info)}</p>
<table class="summary"><caption class="visually-hidden">Totals for this run</caption>
<tbody>{summary}</tbody></table>
<h2>Files</h2>
<table class="index"><caption class="visually-hidden">Status of each file</caption>
<thead><tr><th scope="col">File</th><th scope="col">Status</th></tr></thead>
<tbody>{index}</tbody></table>
<h2>Details for each file</h2>
{sections}
</main>
</body>
</html>
"""


def _font_face() -> str:
    """Atkinson Hyperlegible Next (fonts/LICENSE-Atkinson.txt), inside the page. What the
    subset has no glyph for takes a system font."""
    data = (resources.files("pdfremedy") / "fonts" / "atkinson-latin.woff2").read_bytes()
    return (
        "\n@font-face{font-family:Atkinson;font-weight:400 700;font-display:swap;\n"
        f"src:url(data:font/woff2;base64,{base64.b64encode(data).decode()}) format('woff2')}}"
    )


CSS = (
    _font_face()
    + """
:root{color-scheme:light dark;--fg:#1b1f24;--muted:#4b5563;--bg:#fff;--page:#f6f8fa;
--line:#d0d7de;--control:#6b7280;--link:#0b4fb3;--on-link:#fff;--soft:#f3f4f6;--head:#eef1f4;
--row:#fafbfc;--passes:#0f5132;--passes-bg:#e3f6ea;--improved:#5c3d00;--improved-bg:#fff3cd;
--unchanged:#374151;--unchanged-bg:#eef1f4;--failed:#8a1c1c;--failed-bg:#fde8e8}
/* the dark colours of the desktop app (desktop/ui/app.css) */
@media screen and (prefers-color-scheme:dark){:root{--fg:#e6eaf0;--muted:#a9b4c2;
--bg:#1c2128;--page:#14171c;--line:#39414c;--control:#828d9b;--link:#8db8ff;--on-link:#0c1a31;
--soft:#2a313b;--head:#2a313b;--row:#1f2d45;--passes:#8fe0b1;--passes-bg:#12301f;
--improved:#f2cf7a;--improved-bg:#332700;--unchanged:#c5ccd6;--unchanged-bg:#2a313b;
--failed:#ffb1ab;--failed-bg:#3d1919}}
*{box-sizing:border-box}
body{margin:0;background:var(--page);color:var(--fg);
font:1rem/1.55 Atkinson,system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
main{max-width:56rem;margin:0 auto;padding:1.5rem 1rem 3rem;background:var(--bg);
min-height:100vh;overflow-wrap:anywhere}
h1{font-size:1.75rem;line-height:1.2;margin:0 0 1rem}
h2{font-size:1.3rem;margin:2rem 0 .75rem;padding-top:1rem;border-top:1px solid var(--line)}
h3{font-size:1.1rem;margin:0 0 .5rem}
h4{font-size:1rem;margin:1rem 0 .25rem}
a{color:var(--link)}
a:focus-visible{outline:3px solid var(--link);outline-offset:2px}
.meta{display:grid;gap:.25rem;margin:0 0 1rem}
.meta div{display:flex;flex-wrap:wrap;gap:.25rem .75rem}
.meta dt{font-weight:600;min-width:8rem}
.meta dd{margin:0}
.note{border-left:4px solid var(--control);background:var(--soft);padding:.75rem 1rem;
margin:0 0 1rem}
table{border-collapse:collapse;width:100%;margin:.5rem 0 1rem}
th,td{text-align:left;vertical-align:top;padding:.5rem .6rem;border:1px solid var(--line)}
thead th{background:var(--head)}
tbody th{font-weight:600;background:var(--row)}
table.summary td{width:9rem;font-variant-numeric:tabular-nums}
.badge{display:inline-block;padding:.05rem .6rem;border:1px solid;
border-radius:.9rem;font-weight:600}
.status-passes{color:var(--passes);background:var(--passes-bg);border-color:var(--passes)}
.status-improved{color:var(--improved);background:var(--improved-bg);border-color:var(--improved)}
.status-unchanged{color:var(--unchanged);background:var(--unchanged-bg);border-color:var(--unchanged)}
.status-failed{color:var(--failed);background:var(--failed-bg);border-color:var(--failed)}
p.status{margin:0 0 .5rem}
.file{border:1px solid var(--line);border-radius:10px;padding:1rem;margin:0 0 1rem}
.file ul{margin:.25rem 0 .5rem;padding-left:1.25rem}
.muted{color:var(--muted)}
.warn{font-weight:600;color:var(--failed)}
.tech{margin-top:1rem;padding-top:.5rem;border-top:1px dashed var(--line);color:var(--muted)}
.tech p{margin:0 0 .25rem}
code{font-family:ui-monospace,Menlo,Consolas,monospace}
.visually-hidden{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);
white-space:nowrap}
@media (max-width:30rem){main{padding:1rem .75rem 2rem}.meta dt{min-width:0}
th,td{padding:.4rem .45rem}table.summary td{width:6rem}}
@media print{body{background:#fff}main{padding:0;max-width:none}
.file{break-inside:avoid;border-color:#999}a{color:inherit}
h2{break-after:avoid}h3,h4{break-after:avoid}}
"""
)

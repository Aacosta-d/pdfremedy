"""Defects an independent review found in ``review`` and ``--answers``."""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import StructDoc, add_page, new_pdf, save, set_info
from pikepdf import Array, Dictionary, Name, String
from test_review import (
    BODY,
    apply,
    collect,
    draw,
    entry,
    figure_doc,
    ids_of,
    image,
    invoke,
    write_answers,
)

from pdfremedy import answers, isolated, review_html, verapdf
from pdfremedy.core.model import FigureAnswer, Options


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def decorated(path: Path, ident: str) -> Any:
    with pikepdf.open(path) as pdf:
        return apply(pdf, path, FigureAnswer(ident))


# 1. a figure that is all a link holds ------------------------------------------------


@pytest.mark.parametrize("role", ["Link", "Reference", "Annot", "MyLink"])
@pytest.mark.parametrize("deeper", [False, True])
def test_a_figure_inside_a_link_is_not_made_decorative(
    tmp_path: Path, role: str, deeper: bool
) -> None:
    doc = figure_doc()
    figure = doc.elems[1]
    annot = doc.add_annot([60, 200, 160, 280])
    link = doc.pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name(f"/{role}"), P=doc.doc))
    inner: Any = figure
    if deeper:
        inner = doc.pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name.Span, P=link, K=figure)
        )
        figure.P = inner
    else:
        figure.P = link
    link.K = Array([inner, doc.objr(annot)])
    doc.doc.K[1] = link
    doc.root.RoleMap = Dictionary({"/MyLink": Name.Link})
    src = doc.save(tmp_path / "in.pdf")
    res = decorated(src, collect(src).figures[0].ids[0])
    assert not res.changes
    assert "link" in res.pending[0].message


# 2. forms drawn by the figure's content ----------------------------------------------


def form_doc(*, inner: str, nested: bool = False, loop: bool = False) -> StructDoc:
    """The figure (MCID 1) draws a form whose content is ``inner``."""
    content = "/Figure <</MCID 1>> BDC /Fm0 Do EMC\n"
    doc = figure_doc(content=content)
    make = lambda data: doc.pdf.make_stream(  # noqa: E731
        data.encode("latin-1"), Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 200, 200]
    )
    font = doc.page.obj.Resources.Font
    form = make(inner)
    form.Resources = Dictionary(Font=font)
    if nested:
        outer = make("/Fm1 Do")
        outer.Resources = Dictionary(XObject=Dictionary(Fm1=form))
        form = outer
    if loop:
        form.Resources.XObject = Dictionary(Fm0=form)
    doc.page.obj.Resources.XObject.Fm0 = form
    return doc


TAGGED = "/P <</MCID 0>> BDC BT /F1 12 Tf 10 10 Td (hidden) Tj ET EMC"


@pytest.mark.parametrize("nested", [False, True])
def test_a_figure_that_draws_tagged_form_content_is_refused(tmp_path: Path, nested: bool) -> None:
    doc = form_doc(inner=TAGGED, nested=nested)
    src = doc.save(tmp_path / "in.pdf")
    res = decorated(src, collect(src).figures[0].ids[0])
    assert not res.changes and "tagged" in res.pending[0].message


def test_a_form_that_cannot_be_read_is_refused(tmp_path: Path) -> None:
    doc = form_doc(inner="q Q")
    doc.page.obj.Resources.XObject.Fm0.write(b"junk", filter=Name.FlateDecode)
    src = doc.save(tmp_path / "in.pdf")
    res = decorated(src, collect(src).figures[0].ids[0])
    assert not res.changes and res.pending


def test_a_form_that_draws_itself_and_holds_nothing_tagged_is_fine(tmp_path: Path) -> None:
    src = form_doc(inner="0 0 10 10 re f /Fm0 Do", loop=True).save(tmp_path / "in.pdf")
    q = collect(src).figures[0]
    assert not q.has_text
    assert decorated(src, q.ids[0]).changes


@pytest.mark.parametrize("in_form", [False, True])
def test_the_question_says_when_a_picture_holds_text(tmp_path: Path, in_form: bool) -> None:
    text = "BT /F1 12 Tf 70 220 Td (Opening hours) Tj ET"
    doc = (
        form_doc(inner=text)
        if in_form
        else figure_doc(content=f"/Figure <</MCID 1>> BDC {text} EMC")
    )
    src = doc.save(tmp_path / "in.pdf")
    assert collect(src).figures[0].has_text
    invoke("review", src, "-o", tmp_path / "r.html")
    assert "This picture contains text" in (tmp_path / "r.html").read_text(encoding="utf-8")


# 3. figures over several pages --------------------------------------------------------


def test_figures_over_several_pages_are_not_merged(tmp_path: Path) -> None:
    pdf = new_pdf()
    shared = image(pdf)
    for _ in range(4):
        page = add_page(pdf, draw(0, 60, 200))
        page.Resources.XObject = Dictionary(Im0=shared)
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    kids = []
    for a, b in ((0, 1), (2, 3)):
        mcrs = Array([Dictionary(Type=Name.MCR, Pg=pdf.pages[i].obj, MCID=0) for i in (a, b)])
        kids.append(
            pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Figure, P=root, K=mcrs))
        )
    root.K = Array(kids)
    pdf.Root.StructTreeRoot = root
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    got = collect(src)
    assert [q.pages for q in got.figures] == [(1, 2), (3, 4)]
    invoke("review", src, "-o", tmp_path / "r.html")
    page_text = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert "only the part on page 1 is shown" in page_text
    assert "only the part on page 3 is shown" in page_text


# 4. the commands on the page ------------------------------------------------------------


def commands(page: str) -> list[list[str]]:
    import html

    return [shlex.split(html.unescape(x)) for x in re.findall(r"<pre>(.*?)</pre>", page, re.S)]


@pytest.mark.parametrize(
    ("word", "windows", "expected"),
    [
        (r"C:\Users\Ana\My reports", True, r'"C:\Users\Ana\My reports"'),
        ("reports", True, "reports"),
        ("a $(x)", True, "'a $(x)'"),
        ("my reports", False, "'my reports'"),
    ],
)
def test_quotes_for_the_shell_of_the_reader(word: str, windows: bool, expected: str) -> None:
    assert review_html.shell_quote(word, windows=windows) == expected


def test_the_commands_keep_recursive_and_lang(tmp_path: Path) -> None:
    folder = tmp_path / "my  files; $(x)"
    folder.mkdir()
    figure_doc().save(folder / "a.pdf")
    invoke("review", folder, "-o", tmp_path / "r.html", "--recursive", "--lang", "es-MX")
    fix, again = commands((tmp_path / "r.html").read_text(encoding="utf-8"))
    assert fix[:3] == ["pdfremedy", "fix", str(folder)]
    assert again[:3] == ["pdfremedy", "review", str(folder)]
    for command in (fix, again):
        assert "--recursive" in command and command[command.index("--lang") + 1] == "es-MX"


# 6. joiners in answers --------------------------------------------------------------------


def test_answers_keep_joiners_and_drop_bidi_controls(tmp_path: Path) -> None:
    alt = "می‌خواهم क्‍ष \U0001f469‍\U0001f4bb‮⁦﻿\x07"
    given = write_answers(
        tmp_path / "a.json",
        {
            "sha256": "a" * 64,
            "name": "a",
            "title": alt[:-1],
            "figures": [{"ids": ["b" * 64], "alt": alt}],
        },
    )
    got = answers.load(given).by_sha["a" * 64]
    want = "می‌خواهم क्‍ष \U0001f469‍\U0001f4bb"
    assert got.title == want and got.figures[0].alt == want


def test_joiners_survive_into_the_pdf_and_the_second_round(tmp_path: Path) -> None:
    doc = figure_doc()
    del doc.pdf.docinfo["/Title"]
    del doc.pdf.Root.Metadata
    src = doc.save(tmp_path / "in.pdf")
    ident = collect(src).figures[0].ids[0]
    text = "می‌خواهم"
    given = write_answers(
        tmp_path / "a.json", entry(src, title=text, figures=[{"ids": [ident], "alt": text}])
    )
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--answers", given)
    assert "was not applied" not in r.output, r.output
    with pikepdf.open(tmp_path / "o.pdf") as out:
        assert str(out.docinfo["/Title"]) == text
        assert str(out.Root.StructTreeRoot.K[0].K[1].Alt) == text
    invoke("review", src, "-o", tmp_path / "r.html", "--answers", given)
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert f'value="{text}"' in page and f">{text}</textarea>" in page


def test_a_description_of_only_joiners_is_empty(tmp_path: Path) -> None:
    with pytest.raises(answers.AnswersError, match="empty"):
        answers.load(
            write_answers(
                tmp_path / "a.json",
                {"sha256": "a" * 64, "name": "a", "figures": [{"ids": ["b" * 64], "alt": "‌‍"}]},
            )
        )


# 7. pictures that are too large, and a renderer that crashes ------------------------------


def big(pdf: pikepdf.Pdf, width: object = 40000.5, height: object = 40000.5) -> Any:
    made = image(pdf)
    made.Width, made.Height = width, height
    return made


def _real(doc: StructDoc) -> None:
    doc.page.obj.Resources.XObject.Im0 = big(doc.pdf)


def _appearance(doc: StructDoc) -> None:
    annot = doc.add_annot([0, 0, 50, 50])
    form = doc.pdf.make_stream(b"/Big Do", Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 1, 1])
    form.Resources = Dictionary(XObject=Dictionary(Big=big(doc.pdf)))
    annot.AP = Dictionary(N=Dictionary(On=form))


def _pattern(doc: StructDoc) -> None:
    tile = doc.pdf.make_stream(
        b"/Big Do", Type=Name.Pattern, PatternType=1, BBox=[0, 0, 1, 1], XStep=1, YStep=1
    )
    tile.Resources = Dictionary(XObject=Dictionary(Big=big(doc.pdf)))
    doc.page.obj.Resources.Pattern = Dictionary(P0=tile)


def _inline(doc: StructDoc) -> None:
    data = doc.page.obj.Contents.read_bytes()
    doc.page.obj.Contents = doc.pdf.make_stream(
        data + b"\nq BI /W 40000.5 /H 40000 /CS /G /BPC 8 ID abc EI Q"
    )


def _many(doc: StructDoc) -> None:
    _unused(doc)
    data = doc.page.obj.Contents.read_bytes()
    drawn = b"\nq /X0 Do /X1 Do /X2 Do /X3 Do Q"
    doc.page.obj.Contents = doc.pdf.make_stream(data + drawn)


def _escaped(doc: StructDoc) -> None:
    _unused(doc)
    data = doc.page.obj.Contents.read_bytes()
    drawn = b"\nq /#580 Do /#581 Do /#582 Do /#583 Do Q"
    doc.page.obj.Contents = doc.pdf.make_stream(data + drawn)


def _unused(doc: StructDoc) -> None:
    for i in range(4):
        doc.page.obj.Resources.XObject[f"/X{i}"] = big(doc.pdf, 9000, 9000)


def _not_a_number(doc: StructDoc) -> None:
    doc.page.obj.Resources.XObject.Im0 = big(doc.pdf, Name.Wide, 10)


def test_images_the_page_never_draws_do_not_count(tmp_path: Path) -> None:
    doc = figure_doc()
    _unused(doc)
    assert collect(doc.save(tmp_path / "in.pdf")).figures[0].png is not None


def test_the_picture_comes_from_the_page_of_the_content(tmp_path: Path) -> None:
    """The element's /Pg names another page than its content."""
    doc = figure_doc()
    other = add_page(doc.pdf, "")
    doc.elems[1].K = Dictionary(Type=Name.MCR, Pg=doc.page.obj, MCID=1)
    doc.elems[1].Pg = other.obj
    q = collect(doc.save(tmp_path / "in.pdf")).figures[0]
    assert q.pages == (1,)
    assert q.png is not None and not q.whole_page


MAKERS = [_real, _appearance, _pattern, _inline, _many, _escaped, _not_a_number]


@pytest.mark.parametrize("make", MAKERS)
def test_a_page_with_too_many_image_pixels_is_not_drawn(tmp_path: Path, make: Any) -> None:
    doc = figure_doc()
    make(doc)
    q = collect(doc.save(tmp_path / "in.pdf")).figures[0]
    assert q.png is None and q.missing and "too large" in q.missing


def test_no_pictures_on_request(tmp_path: Path) -> None:
    got = collect(figure_doc().save(tmp_path / "in.pdf"), Options(pictures=False))
    assert got.figures[0].png is None and got.figures[0].missing


def test_a_renderer_crash_costs_the_pictures_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = isolated.Worker.run

    def run(self: isolated.Worker, src: Path, dst: Path | None, **kw: Any) -> Any:
        if kw["options"].pictures:
            raise isolated.WorkerStopped("the worker process stopped (exit -11)")
        return real(self, src, dst, **kw)

    monkeypatch.setattr(isolated.Worker, "run", run)
    src = figure_doc().save(tmp_path / "in.pdf")
    r = invoke("review", src, "-o", tmp_path / "r.html")
    assert r.exit_code == 1, r.output
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert len(ids_of(page)) == 1 and "data:image" not in page
    assert "Pictures could not be drawn" in page


# 9. lone surrogates ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field",
    [
        '"name": "\\ud800"',
        '"name": "a", "title": "x\\udfff"',
        '"name": "a", "figures": [{"ids": ["' + "b" * 64 + '"], "alt": "\\ud834"}]',
    ],
)
def test_lone_surrogates_are_refused(tmp_path: Path, field: str) -> None:
    given = tmp_path / "a.json"
    given.write_text(f'{{"schema_version": 1, "files": [{{"sha256": "{"a" * 64}", {field}}}]}}')
    src = figure_doc().save(tmp_path / "in.pdf")
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--answers", given)
    assert r.exit_code == 2 and "surrogate" in r.output, r.output


# 10. one entry for a group of identical pictures ----------------------------------------------


def test_a_group_is_one_entry_with_its_ids(tmp_path: Path) -> None:
    ids = [f"{i:064x}" for i in range(4000)]
    data = json.dumps(
        {
            "schema_version": 1,
            "files": [
                {"sha256": "a" * 64, "name": "a", "figures": [{"ids": ids, "alt": "x" * 2000}]}
            ],
        }
    ).encode()
    assert len(data) < 400_000
    got = answers.parse(data).by_sha["a" * 64].figures
    assert [f.id for f in got] == ids and {f.alt for f in got} == {"x" * 2000}


@pytest.mark.parametrize("ids", [[], "b" * 64, ["b" * 64, "b" * 64], [1]])
def test_bad_id_lists_are_refused(ids: object) -> None:
    data = {
        "schema_version": 1,
        "files": [{"sha256": "a" * 64, "name": "a", "figures": [{"ids": ids, "alt": "x"}]}],
    }
    with pytest.raises(answers.AnswersError):
        answers.parse(json.dumps(data).encode())


# tag-basic's note after its figure was described ------------------------------------------------


def test_the_tagging_note_goes_once_its_figure_is_described(tmp_path: Path) -> None:
    pdf = new_pdf()
    page = add_page(pdf, f"{BODY}\nq 100 0 0 80 100 200 cm /Im0 Do Q")
    page.Resources.XObject = Dictionary(Im0=image(pdf))
    pdf.Root.Lang = String("en")
    set_info(pdf, "Annual Report on Transport")
    src = save(pdf, tmp_path / "in.pdf")
    invoke("review", src, "-o", tmp_path / "r.html")
    (ids,) = ids_of((tmp_path / "r.html").read_text(encoding="utf-8"))
    given = write_answers(tmp_path / "a.json", entry(src, figures=[{"ids": ids, "alt": "Red"}]))
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--answers", given, "--json")
    passes = json.loads(r.stdout)["passes"]
    messages = [n["message"] for n in passes["tag-basic"]["pending"]]
    assert passes["tag-basic"]["changes"] and messages
    assert not any("alternative text" in m for m in messages)
    assert not passes["answers"]["pending"]
    folder = tmp_path / "in"
    folder.mkdir()
    (folder / "in.pdf").write_bytes(src.read_bytes())
    r = invoke("fix", folder, "-o", tmp_path / "out", "--answers", given, "--json")
    notes = json.loads(r.stdout)["files"][0]["passes"]["tag-basic"]["pending"]
    assert not any("alternative text" in n["message"] for n in notes)


# contrast (WCAG AA) -------------------------------------------------------------------------


def luminance(colour: str) -> float:
    c = colour.lstrip("#")
    if len(c) == 3:
        c = "".join(x * 2 for x in c)
    parts = [int(c[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
    return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]


def ratio(a: str, b: str) -> float:
    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def css_colour(css: str, selector: str, prop: str, theme: str = "light") -> str:
    light, dark = (
        dict(re.findall(r"--([\w-]+):(#\w+)", r)) for r in re.findall(r":root\{[^}]*", css)
    )
    assert light.keys() == dark.keys()
    root = light if theme == "light" else dark
    for found, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
        if selector in [s.strip() for s in found.split(",")]:
            got = re.search(rf"(?:^|;|\s){prop}:\s*([^;]+)", body)
            if got:
                value = got[1].strip().split()[-1]
                var = re.fullmatch(r"var\(--([\w-]+)\)", value)
                return root[var[1]] if var else value
    raise AssertionError(f"no {prop} for {selector}")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_colours_meet_aa(theme: str) -> None:
    from pdfremedy import html_report

    css = html_report.CSS + review_html.stylesheet()
    c = lambda s, p: css_colour(css, s, p, theme)  # noqa: E731
    surface = c("main", "background")
    text = [
        (c("body", "color"), surface),
        (c("body", "color"), c(".note", "background")),
        (c("body", "color"), c("textarea:disabled", "background")),
        (c("#status", "color"), surface),
        (c(".hint", "color"), surface),
        (c(".error", "color"), surface),
        (c("button", "color"), surface),
        (c("button.primary", "color"), c("button.primary", "background")),
        (c(".warn", "color"), surface),
    ]
    for fg, bg in text:
        assert ratio(fg, bg) >= 4.5, (fg, bg, ratio(fg, bg))
    edges = [
        c("textarea", "border"),
        c("button", "border"),
        c("button:focus-visible", "outline"),
        c("fieldset.done", "border-color"),
    ]
    for edge in edges:
        assert ratio(edge, surface) >= 3, (edge, ratio(edge, surface))

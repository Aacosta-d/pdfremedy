"""``review`` and ``--answers``: the questions for a person and what is done with the answers."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import (
    EN,
    StructDoc,
    add_page,
    new_pdf,
    paragraph,
    render,
    save,
    set_info,
    set_xmp,
    text_ops,
    title_page,
)
from pikepdf import Array, Dictionary, Name, String
from typer.testing import CliRunner

from pdfremedy import answers, review_html, verapdf
from pdfremedy.cli import app
from pdfremedy.core.model import Context, FigureAnswer, FileAnswers, Options, PassResult
from pdfremedy.fixes.answers import AnswersPass
from pdfremedy.questions import CollectPass, FigureQuestion, Questions

runner = CliRunner()
BODY = text_ops(paragraph(EN, 1500)[:8], top=700)


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> None:
    if "verapdf" not in request.keywords:
        monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def invoke(*args: str | Path) -> Any:
    return runner.invoke(app, [str(a) for a in args])


def image(pdf: pikepdf.Pdf, size: int = 2, rgb: tuple[int, int, int] = (200, 30, 30)) -> Any:
    return pdf.make_stream(
        bytes(rgb) * size * size,
        Type=Name.XObject,
        Subtype=Name.Image,
        Width=size,
        Height=size,
        ColorSpace=Name.DeviceRGB,
        BitsPerComponent=8,
    )


def draw(mcid: int, x: int, y: int) -> str:
    return f"/Figure <</MCID {mcid}>> BDC q 100 0 0 80 {x} {y} cm /Im0 Do Q EMC\n"


def figure_doc(figures: int = 1, *, content: str | None = None) -> StructDoc:
    """English, titled, tagged: a paragraph (MCID 0) and ``figures`` pictures below it."""
    drawn = content or "".join(draw(i + 1, 60 + 140 * i, 200) for i in range(figures))
    body = f"/P <</MCID 0>> BDC\n{BODY}\nEMC\n{drawn}"
    doc = StructDoc(body, range(figures + 1), tags=["P"] + ["Figure"] * figures)
    doc.page.obj.Resources.XObject = Dictionary(Im0=image(doc.pdf))
    doc.pdf.Root.Lang = String("en")
    doc.pdf.Root.MarkInfo = Dictionary(Marked=True)
    set_info(doc.pdf, "Annual Report on Transport")
    set_xmp(doc.pdf, dc__title="Annual Report on Transport")
    return doc


def collect(path: Path, options: Options | None = None) -> Questions:
    with pikepdf.open(path) as pdf:
        data = CollectPass().apply(pdf, Context(path, options or Options())).data
    assert isinstance(data, Questions)
    return data


def apply(pdf: pikepdf.Pdf, path: Path, *figures: FigureAnswer) -> Any:
    options = Options(answers=FileAnswers(figures=figures))
    return AnswersPass().apply(pdf, Context(path, options))


def write_answers(path: Path, *files: dict[str, Any]) -> Path:
    path.write_text(json.dumps({"schema_version": 1, "files": list(files)}), encoding="utf-8")
    return path


def entry(src: Path, **rest: Any) -> dict[str, Any]:
    return {"sha256": answers.sha256_of(src), "name": src.name, **rest}


def ids_of(page: str) -> list[list[str]]:
    return [x.split() for x in re.findall(r'data-ids="([^"]*)"', page)]


# answers.json ------------------------------------------------------------------------

SHA = "a" * 64
GOOD: dict[str, Any] = {
    "schema_version": 1,
    "files": [
        {
            "sha256": SHA,
            "name": "a.pdf",
            "title": "A title",
            "lang": "es-MX",
            "figures": [
                {"ids": ["b" * 64], "alt": "A\nchart‮"},
                {"ids": ["c" * 64], "decorative": True},
            ],
        }
    ],
}


def test_good_answers_are_read_and_cleaned() -> None:
    got = answers.parse(json.dumps(GOOD).encode()).by_sha[SHA]
    assert got.title == "A title" and got.lang == "es-MX"
    assert got.figures == (FigureAnswer("b" * 64, "A chart"), FigureAnswer("c" * 64, None))


def bad(change: Any) -> bytes:
    data = json.loads(json.dumps(GOOD))
    change(data)
    return json.dumps(data).encode()


def first(d: dict[str, Any]) -> dict[str, Any]:
    return d["files"][0]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff\xfe\x00",
        b"[" * 100_000,
        b"[]",
        b'{"schema_version": 1, "schema_version": 1, "files": []}',
        bad(lambda d: d.update(schema_version=2)),
        bad(lambda d: d.update(schema_version=True)),
        bad(lambda d: d.update(extra=1)),
        bad(lambda d: d.pop("files")),
        bad(lambda d: d.update(files={})),
        bad(lambda d: first(d).update(path="/etc/passwd")),
        bad(lambda d: first(d).update(sha256="A" * 64)),
        bad(lambda d: first(d).update(sha256=1)),
        bad(lambda d: first(d).update(name=None)),
        bad(lambda d: first(d).update(title="x" * 201)),
        bad(lambda d: first(d).update(title="two\nlines")),
        bad(lambda d: first(d).update(title="")),
        bad(lambda d: first(d).update(lang="not a tag")),
        bad(lambda d: first(d)["figures"][0].update(alt="x" * 2001)),
        bad(lambda d: first(d)["figures"][0].update(alt=" ‮ ")),
        bad(lambda d: first(d)["figures"][0].update(alt=3)),
        bad(lambda d: first(d)["figures"][0].update(decorative=True)),
        bad(lambda d: first(d)["figures"][1].update(decorative=False)),
        bad(lambda d: first(d)["figures"][0].update(page=1)),
        bad(lambda d: first(d)["figures"].append(first(d)["figures"][0])),
        bad(lambda d: d["files"].append(first(d))),
    ],
)
def test_bad_answers_are_refused(data: bytes) -> None:
    with pytest.raises(answers.AnswersError):
        answers.parse(data)


def test_answers_over_the_size_cap_are_refused(tmp_path: Path) -> None:
    big = tmp_path / "a.json"
    big.write_bytes(b" " * (answers.MAX_BYTES + 1))
    with pytest.raises(answers.AnswersError, match="larger"):
        answers.load(big)


@pytest.mark.parametrize("command", ["fix", "review"])
def test_cli_refuses_bad_answers_with_exit_2(tmp_path: Path, command: str) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    bad_file = tmp_path / "a.json"
    bad_file.write_text('{"schema_version": 1, "files": [], "surprise": 1}')
    r = invoke(command, src, "-o", tmp_path / "out", "--answers", bad_file)
    assert r.exit_code == 2 and "unknown key 'surprise'" in r.output
    assert not (tmp_path / "out").exists()


# collecting questions ---------------------------------------------------------------


def test_collects_figures_without_text_and_crops_them(tmp_path: Path) -> None:
    doc = figure_doc(3)
    doc.elems[1].Alt = String("Has one")
    doc.elems[2].ActualText = String("Has text")
    doc.elems[3].Alt = String("")
    got = collect(doc.save(tmp_path / "in.pdf"))
    assert got.has_lang and len(got.figures) == 1
    q = got.figures[0]
    assert q.pages == (1,) and not q.whole_page and q.png is not None
    width, height = int.from_bytes(q.png[16:20]), int.from_bytes(q.png[20:24])
    assert 200 <= width <= 240 and 170 <= height <= 200  # 112 x 92 points at scale 2


def test_role_mapped_figures_count(tmp_path: Path) -> None:
    doc = figure_doc()
    doc.elems[1].S = Name("/Chart")
    doc.root.RoleMap = Dictionary({"/Chart": Name.Figure})
    assert len(collect(doc.save(tmp_path / "in.pdf")).figures) == 1


def test_identical_cut_outs_are_asked_once(tmp_path: Path) -> None:
    pdf = new_pdf()
    shared = image(pdf)
    for _ in range(3):
        page = add_page(pdf, draw(0, 60, 200))
        page.Resources.XObject = Dictionary(Im0=shared)
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    root.K = Array(
        [
            pdf.make_indirect(
                Dictionary(Type=Name.StructElem, S=Name.Figure, P=root, Pg=p.obj, K=0)
            )
            for p in pdf.pages
        ]
    )
    pdf.Root.StructTreeRoot = root
    got = collect(save(pdf, tmp_path / "in.pdf"))
    assert len(got.figures) == 1
    assert got.figures[0].pages == (1, 2, 3) and len(got.figures[0].ids) == 3


def test_bbox_then_whole_page_when_the_area_is_unknown(tmp_path: Path) -> None:
    doc = figure_doc()
    doc.elems[1].K = Array([])
    doc.elems[1].A = Dictionary(O=Name.Layout, BBox=Array([60, 200, 160, 280]))
    assert not collect(doc.save(tmp_path / "a.pdf")).figures[0].whole_page
    del doc.elems[1].A
    q = collect(doc.save(tmp_path / "b.pdf")).figures[0]
    assert q.whole_page and q.png is not None


def test_no_picture_for_a_huge_image_or_an_unknown_page(tmp_path: Path) -> None:
    doc = figure_doc()
    huge = image(doc.pdf)
    huge.Width = huge.Height = 40_000
    doc.page.obj.Resources.XObject.Im0 = huge
    q = collect(doc.save(tmp_path / "a.pdf")).figures[0]
    assert q.png is None and q.missing and "too large" in q.missing

    doc = figure_doc()
    del doc.elems[1].Pg
    q = collect(doc.save(tmp_path / "b.pdf")).figures[0]
    assert q.png is None and q.missing and "which page" in q.missing


def test_pictures_over_the_page_budget_are_left_out_but_asked() -> None:
    qs = [FigureQuestion(("a",), (1,), png=b"x" * 10) for _ in range(3)]
    kept, left = review_html.within_budget(qs, 25)
    assert [q.png is not None for q in kept] == [True, True, False] and left == 5
    assert kept[2].missing


# the review command -------------------------------------------------------------------


def test_review_writes_a_locked_down_page_and_no_pdf(tmp_path: Path) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    before = src.read_bytes()
    r = invoke("review", src, "-o", tmp_path / "r.html")
    assert r.exit_code == 1, r.output
    assert src.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.pdf", "r.html"]
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    policy = re.search(r'Content-Security-Policy" content="([^"]*)"', page)
    assert policy and "default-src 'none'" in policy[1] and "unsafe" not in policy[1]
    for tag, kind in (("style", "style-src"), ("script", "script-src")):
        body = page.split(f"<{tag}>")[1].split(f"</{tag}>")[0]
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"{kind} 'sha256-{digest}'" in policy[1]
    assert not re.search(r'(src|href)="(https?:|//)', page)
    assert "style=" not in page
    assert len(ids_of(page)) == 1 and "data:image/png;base64," in page
    assert 'data-type="title"' not in page and 'data-type="lang"' not in page
    assert answers.sha256_of(src) in page


def test_review_escapes_what_comes_from_the_pdf(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, title_page('<img src=x onerror=1> "Report"'))
    pdf.Root.Lang = String("en")
    # Windows does not allow < and > in a file name
    src = save(pdf, tmp_path / ("&amp.pdf" if os.name == "nt" else "<b>&.pdf"))
    previous = write_answers(tmp_path / "a.json", entry(src, title='"><script>alert(1)</script>‮'))
    r = invoke("review", src, "-o", tmp_path / "r.html", "--answers", previous)
    assert r.exit_code == 1, r.output
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert "<script>alert" not in page and "<img src=x" not in page and "<b>&" not in page
    assert "&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "‮" not in page
    assert 'data-title="&lt;img src=x onerror=1&gt; &quot;Report&quot;"' in page


def test_review_of_a_folder_lists_bad_and_finished_files(tmp_path: Path) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    done = figure_doc(1)
    done.elems[1].Alt = String("A red square")
    done.save(folder / "done.pdf")
    figure_doc().save(folder / "ask.pdf")
    shutil.copy(folder / "ask.pdf", folder / "copy.pdf")
    (folder / "broken.pdf").write_bytes(b"not a pdf")
    r = invoke("review", folder, "-o", tmp_path / "r.html")
    assert r.exit_code == 2, r.output
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert "Files with no questions</h2><ul><li>done.pdf" in page
    assert "Files that could not be processed" in page and "broken.pdf" in page
    assert "copy.pdf is the same file as ask.pdf" in page
    assert len(ids_of(page)) == 1
    again = invoke("review", folder, "-o", tmp_path / "r.html")
    assert again.exit_code == 2 and "--force" in again.output


def test_review_will_not_overwrite_the_input(tmp_path: Path) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    before = src.read_bytes()
    r = invoke("review", src, "-o", src, "--force")
    assert r.exit_code == 2 and src.read_bytes() == before


def test_second_round_after_a_language_shows_new_figures_and_keeps_answers(
    tmp_path: Path,
) -> None:
    pdf = new_pdf()
    page = add_page(pdf, f"{BODY}\nq 100 0 0 80 100 200 cm /Im0 Do Q")
    page.Resources.XObject = Dictionary(Im0=image(pdf))
    set_info(pdf, "Annual Report on Transport")
    # a language nobody can detect: too little text
    page.Contents = pdf.make_stream(
        b"BT /F1 12 Tf 40 700 Td (Hi) Tj ET\n" + b"q 100 0 0 80 100 200 cm /Im0 Do Q"
    )
    src = save(pdf, tmp_path / "in.pdf")
    invoke("review", src, "-o", tmp_path / "1.html")
    one = (tmp_path / "1.html").read_text(encoding="utf-8")
    assert 'data-type="lang"' in one and not ids_of(one)

    given = write_answers(tmp_path / "a.json", entry(src, lang="en"))
    r = invoke("fix", src, "-o", tmp_path / "out.pdf", "--answers", given)
    assert r.exit_code == 1 and "still have no description" in r.output, r.output

    invoke("review", src, "-o", tmp_path / "2.html", "--answers", given)
    two = (tmp_path / "2.html").read_text(encoding="utf-8")
    assert '<option value="en" selected>' in two
    (ids,) = ids_of(two)

    final = write_answers(
        tmp_path / "b.json",
        entry(src, lang="en", figures=[{"ids": [ids[0]], "alt": "A red square"}]),
    )
    r = invoke("fix", src, "-o", tmp_path / "out2.pdf", "--answers", final)
    assert "still have no description" not in r.output and "match no picture" not in r.output
    with pikepdf.open(tmp_path / "out2.pdf") as out:
        figures = [o for o in out.objects if isinstance(o, Dictionary) and o.get("/S") == "/Figure"]
        assert [str(f.Alt) for f in figures] == ["A red square"]


# applying answers ----------------------------------------------------------------------


def test_fix_applies_alt_and_title_and_is_reproducible(tmp_path: Path) -> None:
    doc = figure_doc()
    del doc.pdf.docinfo["/Title"]
    del doc.pdf.Root.Metadata
    src = doc.save(tmp_path / "in.pdf")
    q = collect(src)
    given = write_answers(
        tmp_path / "a.json",
        entry(
            src, title="Buses in 2026", figures=[{"ids": [q.figures[0].ids[0]], "alt": "Niño ☂"}]
        ),
    )
    for name in ("one.pdf", "two.pdf"):
        r = invoke("fix", src, "-o", tmp_path / name, "--answers", given)
        assert r.exit_code == 0, r.output
    assert (tmp_path / "one.pdf").read_bytes() == (tmp_path / "two.pdf").read_bytes()
    with pikepdf.open(tmp_path / "one.pdf") as out:
        assert str(out.docinfo["/Title"]) == "Buses in 2026"
        assert str(out.Root.StructTreeRoot.K[0].K[1].Alt) == "Niño ☂"


def test_flags_win_over_the_answers(tmp_path: Path) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    given = write_answers(tmp_path / "a.json", entry(src, title="From the file", lang="es"))
    r = invoke(
        "fix", src, "-o", tmp_path / "o.pdf", "--answers", given, "--title", "Flag", "--lang", "fr"
    )
    assert "was not applied" not in r.output
    with pikepdf.open(tmp_path / "o.pdf") as out:
        assert str(out.docinfo["/Title"]) == "Flag" and str(out.Root.Lang) == "fr"


def test_a_title_that_cannot_be_written_is_pending(tmp_path: Path) -> None:
    doc = figure_doc()
    del doc.pdf.Root.Lang
    del doc.pdf.docinfo["/Title"]
    del doc.pdf.Root.Metadata
    doc.page.obj.Contents = doc.pdf.make_stream(b"q Q")  # no text to detect a language from
    src = doc.save(tmp_path / "in.pdf")
    given = write_answers(tmp_path / "a.json", entry(src, title="Buses"))
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--answers", given)
    assert r.exit_code == 1 and "title in answers.json was not applied" in r.output


def test_a_changed_file_gets_nothing(tmp_path: Path) -> None:
    doc = figure_doc()
    src = doc.save(tmp_path / "in.pdf")
    ident = collect(src).figures[0].ids[0]
    given = write_answers(tmp_path / "a.json", entry(src, figures=[{"ids": [ident], "alt": "x"}]))
    set_info(doc.pdf, "Another title now")
    doc.save(src)
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--answers", given)
    assert r.exit_code == 1 and "no answers for this exact file" in r.output
    with pikepdf.open(tmp_path / "o.pdf") as out:
        assert "/Alt" not in out.Root.StructTreeRoot.K[0].K[1]


def test_folder_reports_stale_and_unused_entries(tmp_path: Path) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    src = figure_doc().save(folder / "a.pdf")
    other = figure_doc(2).save(folder / "b.pdf")
    ident = collect(src).figures[0].ids[0]
    given = write_answers(
        tmp_path / "a.json",
        entry(src, figures=[{"ids": [ident], "alt": "x"}]),
        {"sha256": "0" * 64, "name": "b.pdf", "title": "Old"},
        {"sha256": "1" * 64, "name": "../../gone.pdf", "title": "Gone"},
    )
    assert other.exists()
    r = invoke("fix", folder, "-o", tmp_path / "out", "--answers", given, "--json")
    data = json.loads(r.stdout)
    assert r.exit_code == 1 and data["unused_answers"] == ["../../gone.pdf"]
    by_name = {f["relative"]: f["passes"]["answers"] for f in data["files"]}
    assert len(by_name["a.pdf"]["changes"]) == 1 and not by_name["a.pdf"]["pending"]
    assert "no answers for this exact file" in by_name["b.pdf"]["pending"][0]["message"]
    report = (tmp_path / "out" / "pdfremedy-report.html").read_text(encoding="utf-8")
    assert "gone.pdf" in report and not (tmp_path / "gone.pdf").exists()


def test_an_unknown_or_ambiguous_fingerprint_changes_nothing(tmp_path: Path) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    with pikepdf.open(src) as pdf:
        res = apply(pdf, src, FigureAnswer("0" * 64, "x"), FigureAnswer("1" * 64))
    assert not res.changes and "2 answer(s)" in res.pending[0].message


def test_an_existing_description_is_not_replaced(tmp_path: Path) -> None:
    doc = figure_doc()
    src = doc.save(tmp_path / "in.pdf")
    ident = collect(src).figures[0].ids[0]
    with pikepdf.open(src) as pdf:
        assert apply(pdf, src, FigureAnswer(ident, "new")).changes
        again = apply(pdf, src, FigureAnswer(ident, "new"))
        assert not again.changes and not again.pending
        other = apply(pdf, src, FigureAnswer(ident, "different"))
        assert not other.changes and "already has a description" in other.pending[0].message
        assert str(pdf.Root.StructTreeRoot.K[0].K[1].Alt) == "new"


def test_a_structure_too_large_to_read_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    monkeypatch.setattr("pdfremedy.fixes._figures.MAX_TREE_NODES", 1)
    got = collect(src)
    assert not got.figures and "too large" in got.notes[0]
    with pikepdf.open(src) as pdf:
        res = apply(pdf, src, FigureAnswer("0" * 64, "x"))
    assert not res.changes and "too large" in res.pending[0].message


# decorative ---------------------------------------------------------------------------


def decorate(tmp_path: Path, doc: StructDoc) -> tuple[Path, Path, Any]:
    src = doc.save(tmp_path / "in.pdf")
    ident = collect(src).figures[0].ids[0]
    out = tmp_path / "out.pdf"
    with pikepdf.open(src) as pdf:
        res = apply(pdf, src, FigureAnswer(ident))
        pdf.save(out, preserve_pdfa=False, fix_metadata_version=False)
    return src, out, res


def test_decorative_becomes_an_artifact(tmp_path: Path) -> None:
    src, out, res = decorate(tmp_path, figure_doc(2))
    assert len(res.changes) == 1
    with pikepdf.open(out) as pdf:
        root = pdf.Root.StructTreeRoot
        assert [str(e.S) for e in root.K[0].K] == ["/P", "/Figure"]
        entries = root.ParentTree.Nums[1]
        assert entries[1] is None and str(entries[2].S) == "/Figure"
        ops = pikepdf.unparse_content_stream(pikepdf.parse_content_stream(pdf.pages[0]))
        assert b"/Artifact BMC" in ops and b"/MCID 1" not in ops and b"/MCID 2" in ops
        # applying it again finds nothing and changes nothing
        ident = collect(src).figures[0].ids[0]
        assert not apply(pdf, out, FigureAnswer(ident)).changes


@pytest.mark.needs_pdftoppm
def test_decorative_keeps_pixels_and_text(tmp_path: Path) -> None:
    src, out, _ = decorate(tmp_path, figure_doc())
    assert render(src) == render(out)
    texts = [
        subprocess.run(["pdftotext", str(p), "-"], capture_output=True, check=True).stdout
        for p in (src, out)
    ]
    assert texts[0] == texts[1]


def _child(doc: StructDoc) -> None:
    kid = doc.pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Caption, P=doc.elems[1]))
    doc.elems[1].K = Array([1, kid])


def _objr(doc: StructDoc) -> None:
    annot = doc.add_annot([0, 0, 10, 10])
    doc.elems[1].K = Array([1, doc.objr(annot)])


def _shared(doc: StructDoc) -> None:
    doc.elems[0].K = Array([0, 1])


def _named(doc: StructDoc) -> None:
    doc.elems[1].ID = String("fig1")


def _other_owner(doc: StructDoc) -> None:
    doc.nums[1][1] = doc.elems[0]  # pyright: ignore[reportIndexIssue]
    doc.flush()


def _nested(doc: StructDoc) -> None:
    body = f"/P <</MCID 0>> BDC\n{BODY}\nEMC\n/Figure <</MCID 1>> BDC /Span <</MCID 5>> BDC "
    doc.page.obj.Contents = doc.pdf.make_stream(
        f"{body}q 100 0 0 80 60 200 cm /Im0 Do Q EMC EMC".encode("latin-1")
    )


@pytest.mark.parametrize("break_it", [_child, _objr, _shared, _named, _other_owner, _nested])
def test_decorative_is_refused_when_not_safe(tmp_path: Path, break_it: Any) -> None:
    doc = figure_doc()
    break_it(doc)
    src, out, res = decorate(tmp_path, doc)
    assert not res.changes, res
    assert any(n.message.startswith("Not marked as decorative") for n in res.pending)
    with pikepdf.open(out) as pdf, pikepdf.open(src) as before:
        assert len(pdf.Root.StructTreeRoot.K[0].K) == 2
        assert pdf.pages[0].Contents.read_bytes() == before.pages[0].Contents.read_bytes()


# the identifier -----------------------------------------------------------------------


@pytest.mark.verapdf
def test_identifier_is_added_once_a_person_answered_everything(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, "q Q")
    doc = figure_doc()
    # fonts are not embedded in the test pages, so only a picture is drawn
    doc.page.obj.Contents = doc.pdf.make_stream(draw(0, 60, 200).encode())
    doc.elems[1].K = 0
    doc.elems[0].K = Array([])
    doc.nums[1] = Array([doc.elems[1]])
    doc.flush()
    del doc.pdf.docinfo["/Title"]
    del doc.pdf.Root.Metadata
    src = doc.save(tmp_path / "in.pdf")
    q = collect(src)
    given = write_answers(
        tmp_path / "a.json",
        entry(src, title="Buses", figures=[{"ids": [q.figures[0].ids[0]], "alt": "A square"}]),
    )
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--answers", given, "--json")
    data = json.loads(r.stdout)
    assert r.exit_code == 0, data["verapdf"]
    assert "pdfua-id" in data["passes"] and not data["verapdf"]["after"]["rules"]


# Pickled into the child, so it lives at module level.
class NeverDraws(CollectPass):
    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        if ctx.options.pictures:
            time.sleep(120)
        return super().apply(pdf, ctx)


def test_drawing_that_never_ends_still_gives_the_questions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pdfremedy.cli.CollectPass", NeverDraws)
    src = figure_doc().save(tmp_path / "in.pdf")
    r = invoke("review", src, "-o", tmp_path / "r.html", "--timeout", "15")
    assert r.exit_code == 1, r.output
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    assert len(ids_of(page)) == 1 and "data:image/png" not in page
    assert "Pictures could not be drawn for this file." in page

"""Folder mode of ``fix`` and the HTML report."""

from __future__ import annotations

import html
import json
import re
import sys
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import EN, add_page, new_pdf, paragraph, save, text_ops
from test_cli import fake_vera, invoke, posix_only

from pdfremedy import folder, html_report, report, verapdf
from pdfremedy.core.model import Note, PassResult
from pdfremedy.core.pipeline import PipelineResult

HOSTILE_NAME = "<script>alert(1)<!script>.pdf"  # a real name cannot hold a slash
# Windows also refuses < and > in file names on disk
HOSTILE_FILE = HOSTILE_NAME if sys.platform != "win32" else "&amp;'x'.pdf"
HOSTILE_TITLE = '"><img src=x onerror=alert(2)>'


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def make(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    pdf = new_pdf()
    add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    return save(pdf, path)


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    src = tmp_path / "in"
    make(src / "b.pdf")
    make(src / "a.PDF")
    make(src / "sub" / "c.pdf")
    (src / "notes.txt").write_text("not a pdf")
    return src


def test_find_pdfs_sorted_and_case_insensitive(tree: Path) -> None:
    assert folder.find_pdfs(tree, False) == (["a.PDF", "b.pdf"], 0)
    assert folder.find_pdfs(tree, True)[0] == ["a.PDF", "b.pdf", "sub/c.pdf"]


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_symlinks_are_not_followed(tree: Path, tmp_path: Path) -> None:
    other = tmp_path / "other"
    make(other / "x.pdf")
    (tree / "link.pdf").symlink_to(other / "x.pdf")
    (tree / "dirlink").symlink_to(other, target_is_directory=True)
    names, skipped = folder.find_pdfs(tree, True)
    assert "link.pdf" not in names and not any("x.pdf" in n for n in names)
    assert skipped == 2


def test_folder_fix_writes_relative_paths_and_report(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    before = {p: p.read_bytes() for p in tree.rglob("*.*")}
    res = invoke("fix", tree, "-o", out, "--recursive")
    assert res.exit_code in (0, 1), res.output
    assert sorted(p.relative_to(out).as_posix() for p in out.rglob("*.*")) == [
        "a.PDF",
        "b.pdf",
        "pdfremedy-report.html",
        "sub/c.pdf",
    ]
    assert {p: p.read_bytes() for p in tree.rglob("*.*")} == before
    lines = [ln for ln in res.stderr.splitlines() if ln.startswith("[")]
    assert [ln.split(":")[0] for ln in lines] == ["[1/3] a.PDF", "[2/3] b.pdf", "[3/3] sub/c.pdf"]


def test_not_recursive_by_default(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    invoke("fix", tree, "-o", out)
    assert not (out / "sub").exists()


def test_custom_report_path(tree: Path, tmp_path: Path) -> None:
    out, page = tmp_path / "out", tmp_path / "r.html"
    invoke("fix", tree, "-o", out, "--report", page)
    assert page.is_file() and not (out / "pdfremedy-report.html").exists()
    res = invoke("fix", tree, "-o", out, "--report", page, "--force")
    assert res.exit_code in (0, 1)


def test_output_inside_or_equal_to_input_is_refused(tree: Path) -> None:
    for out in (tree, tree / "sub" / "o"):
        res = invoke("fix", tree, "-o", out, "--recursive")
        assert res.exit_code == 2
        assert "inside" in res.stderr or "input folder" in res.stderr
    assert not (tree / "sub" / "o").exists()


def test_input_inside_output_is_refused(tree: Path) -> None:
    res = invoke("fix", tree, "-o", tree.parent)
    assert res.exit_code == 2 and "inside the output" in res.stderr


def test_title_and_dry_run_refused_with_a_folder(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert invoke("fix", tree, "-o", out, "--title", "X").exit_code == 2
    assert invoke("fix", tree, "-o", out, "--dry-run").exit_code == 2
    assert not out.exists()


def test_output_is_required_and_parent_must_exist(tree: Path, tmp_path: Path) -> None:
    assert invoke("fix", tree).exit_code == 2
    assert invoke("fix", tree, "-o", tmp_path / "no" / "out").exit_code == 2


def test_existing_outputs_need_force(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "b.pdf").write_bytes(b"old")
    res = invoke("fix", tree, "-o", out)
    assert res.exit_code == 2 and "--force" in res.stderr
    assert (out / "b.pdf").read_bytes() == b"old"
    assert not (out / "a.PDF").exists()  # nothing was done
    assert invoke("fix", tree, "-o", out, "--force").exit_code in (0, 1)
    assert (out / "b.pdf").read_bytes() != b"old"


def test_a_broken_pdf_does_not_stop_the_run(tree: Path, tmp_path: Path) -> None:
    (tree / "a.PDF").write_bytes(b"this is not a PDF")
    out = tmp_path / "out"
    res = invoke("fix", tree, "-o", out, "--json")
    assert res.exit_code == 2
    data = json.loads(res.stdout)
    assert data["exit_code"] == 2
    by = {f["relative"]: f for f in data["files"]}
    assert by["a.PDF"]["error"] and by["a.PDF"]["output"] is None
    assert by["b.pdf"]["error"] is None and (out / "b.pdf").exists()
    assert not (out / "a.PDF").exists()
    assert "Could not be processed" in (out / "pdfremedy-report.html").read_text()


def test_rejected_file_gives_exit_3(tree: Path, tmp_path: Path) -> None:
    res = invoke("fix", tree, "-o", tmp_path / "out", "--max-pages", "1")
    assert res.exit_code in (0, 1)
    pdf = new_pdf()
    add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    save(pdf, tree / "two.pdf")
    res = invoke("fix", tree, "-o", tmp_path / "out2", "--max-pages", "1")
    assert res.exit_code == 3
    assert not (tmp_path / "out2" / "two.pdf").exists()


def test_json_shape_and_stdout_is_only_json(tree: Path, tmp_path: Path) -> None:
    res = invoke("fix", tree, "-o", tmp_path / "out", "--json")
    data = json.loads(res.stdout)
    assert data["schema_version"] == 1 and data["command"] == "fix"
    assert [f["relative"] for f in data["files"]] == ["a.PDF", "b.pdf"]
    one = data["files"][0]
    assert {"passes", "verapdf", "changed", "input", "output", "exit_code"} <= set(one)
    assert data["html_report"].endswith("pdfremedy-report.html")


def test_single_file_options_not_allowed(tree: Path, tmp_path: Path) -> None:
    assert invoke("fix", tree / "b.pdf", "-o", tmp_path / "o.pdf", "--recursive").exit_code == 2


# --- the HTML report ---------------------------------------------------------------------


def outcome(rel: str, results: dict[str, PassResult], v: report.Verification | None = None) -> Any:
    changed = any(r.changes for r in results.values())
    res = PipelineResult(Path(rel), Path("o") / rel, changed, results)
    return folder.FileOutcome(rel, 0, res, v or report.Verification(False))


def info(vera: html_report.VeraMode = "missing") -> html_report.RunInfo:
    from datetime import datetime

    return html_report.RunInfo("/in", "/out", vera, None, datetime(2026, 1, 2, 3, 4))


def test_html_escapes_everything_from_the_pdf() -> None:
    note = Note(f"Title looks like {HOSTILE_TITLE}", 3)
    o = outcome(HOSTILE_NAME, {"title": PassResult(pending=(note,), changes=(note,))})
    bad = folder.FileOutcome("<b>x</b>.pdf", 2, error=HOSTILE_TITLE)
    page = html_report.render([o, bad], info())
    assert "<script" not in page and "<img" not in page and "<b>" not in page
    assert "&lt;script&gt;" in page and "&quot;&gt;&lt;img" in page
    assert page.count("<h1") == 1 and '<html lang="en">' in page
    assert "http" not in re.sub(r"<[^>]*>", "", page).replace("http://", "")  # no remote parts
    assert "src=" not in page.replace("src=x", "")  # no external resources


def test_hostile_pdf_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "in"
    pdf = new_pdf()
    add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    pdf.docinfo["/Title"] = pikepdf.String(HOSTILE_TITLE)
    src.mkdir()
    pdf.save(src / HOSTILE_FILE)
    res = invoke("fix", src, "-o", tmp_path / "out")
    assert res.exit_code in (0, 1)
    page = (tmp_path / "out" / "pdfremedy-report.html").read_text()
    assert "<script" not in page and "<img" not in page
    assert html.escape(HOSTILE_FILE, quote=True) in page


def test_report_without_vera_says_so_and_claims_nothing() -> None:
    o = outcome("a.pdf", {"lang": PassResult(changes=(Note("Set language", None),))})
    page = html_report.render([o], info("missing"))
    assert "veraPDF was not found" in page and "Not checked" in page
    assert "Passes the automatic PDF/UA-1 check (veraPDF)" not in page.split("<h2>Files")[1]
    off = html_report.render([o], info("off"))
    assert (
        "turned off" in off
        and "Passes the automatic PDF/UA-1 check (veraPDF)" not in off.split("<h2>Files")[1]
    )
    assert "accessible" not in page.lower().replace("accessibility", "")


def test_status_words() -> None:
    clean_v = report.Verification(
        True, "1", verapdf.VeraResult(True, {}), verapdf.VeraResult(True, {})
    )
    changes = PassResult(changes=(Note("x", 1),))
    pending = PassResult(pending=(Note("y", 2),))
    assert html_report.status_of(outcome("a", {"p": changes}, clean_v)) is html_report.PASSES
    assert html_report.status_of(outcome("a", {"p": changes, "q": pending})).label == (
        "Improved, still needs a person"
    )
    assert html_report.status_of(outcome("a", {"p": pending})).label == (
        "Not changed, still needs a person"
    )
    assert html_report.status_of(outcome("a", {})).label == "Not changed"
    assert html_report.status_of(folder.FileOutcome("a", 3, error="x")).label == (
        "Could not be processed"
    )


def test_report_is_deterministic_except_the_date(tree: Path, tmp_path: Path) -> None:
    pages = []
    for name in ("o1", "o2"):
        out = tmp_path / name
        invoke("fix", tree, "-o", out, "--report", tmp_path / f"{name}.html")
        text = (tmp_path / f"{name}.html").read_text()
        text = re.sub(r'<dd class="date">[^<]*</dd>', "", text).replace(str(out), "OUT")
        pages.append(text)
    assert pages[0] == pages[1]


@posix_only
def test_report_with_fake_vera_shows_rules_and_pass_count(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, fake_vera(tmp_path, {"7.1-3": 2}))
    out = tmp_path / "out"
    res = invoke("fix", tree, "-o", out)
    assert res.exit_code == 1
    page = (out / "pdfremedy-report.html").read_text()
    assert "<code>7.1-3</code>" in page and "veraPDF 9.9.9" in page
    assert "Files were checked with veraPDF 9.9.9." in page


def test_no_scripts_or_external_resources_in_a_real_report(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    invoke("fix", tree, "-o", out)
    page = (out / "pdfremedy-report.html").read_text()
    # the only url() is the font, which is inside the page
    page = re.sub(r"url\(data:font/woff2;base64,[A-Za-z0-9+/=]+\)", "", page).lower()
    for bad in ("<script", "<link", "<img", "@import", "url(", "http"):
        assert bad not in page


# --- paths the run must never write to -----------------------------------------------------


def test_report_cannot_replace_an_input_pdf(tree: Path, tmp_path: Path) -> None:
    before = (tree / "a.PDF").read_bytes()
    out = tmp_path / "out"
    res = invoke("fix", tree, "-o", out, "--report", tree / "a.PDF", "--force")
    assert res.exit_code == 2
    assert (tree / "a.PDF").read_bytes() == before and not out.exists()


def test_report_cannot_be_inside_the_input_folder(tree: Path, tmp_path: Path) -> None:
    res = invoke("fix", tree, "-o", tmp_path / "out", "--report", tree / "r.html")
    assert res.exit_code == 2 and not (tree / "r.html").exists()


def test_report_cannot_replace_a_planned_output(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = invoke("fix", tree, "-o", out, "--report", out / "b.pdf")
    assert res.exit_code == 2 and not out.exists()


def test_default_report_needs_force(tree: Path, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "pdfremedy-report.html").write_text("old")
    res = invoke("fix", tree, "-o", out)
    assert res.exit_code == 2 and "--force" in res.stderr
    assert (out / "pdfremedy-report.html").read_text() == "old"
    assert not (out / "b.pdf").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_a_symlinked_subfolder_is_never_written_through(tree: Path, tmp_path: Path) -> None:
    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    out.mkdir()
    elsewhere.mkdir()
    (out / "sub").symlink_to(elsewhere, target_is_directory=True)
    res = invoke("fix", tree, "-o", out, "--recursive", "--json")
    data = json.loads(res.stdout)
    by = {f["relative"]: f for f in data["files"]}
    assert by["sub/c.pdf"]["error"].startswith("not written")
    assert list(elsewhere.iterdir()) == []
    assert (out / "b.pdf").exists() and res.exit_code == 2


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_a_symlink_at_the_report_path_is_replaced_not_followed(tree: Path, tmp_path: Path) -> None:
    out, target = tmp_path / "out", tmp_path / "target.txt"
    out.mkdir()
    target.write_text("keep")
    (out / "pdfremedy-report.html").symlink_to(target)
    res = invoke("fix", tree, "-o", out, "--force")
    assert res.exit_code in (0, 1)
    assert target.read_text() == "keep"
    assert not (out / "pdfremedy-report.html").is_symlink()


def test_no_empty_folder_is_left_for_a_failed_file(tree: Path, tmp_path: Path) -> None:
    (tree / "sub" / "c.pdf").write_bytes(b"garbage")
    out = tmp_path / "out"
    res = invoke("fix", tree, "-o", out, "--recursive")
    assert res.exit_code == 2 and not (out / "sub").exists()


def test_an_unwritable_report_path_exits_2_without_a_traceback(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pdfremedy.cli as cli

    def boom(page: Path, text: str) -> None:
        raise PermissionError(13, "Permission denied", str(page))

    monkeypatch.setattr(cli, "_write_report", boom)
    res = invoke("fix", tree, "-o", tmp_path / "out")
    assert res.exit_code == 2 and "cannot write the report" in res.stderr
    assert "Traceback" not in res.output


@posix_only
def test_report_does_not_claim_a_check_when_no_file_was_checked(
    tree: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    exe = tmp_path / "verapdf"
    exe.write_text('#!/bin/sh\nif [ "$1" = "--version" ]; then echo v; exit 0; fi\nexit 3\n')
    exe.chmod(0o755)
    monkeypatch.setenv(verapdf.ENV_VAR, str(exe))
    out = tmp_path / "out"
    invoke("fix", tree, "-o", out)
    page = (out / "pdfremedy-report.html").read_text()
    assert "checked with veraPDF" not in page and "could not check any file" in page

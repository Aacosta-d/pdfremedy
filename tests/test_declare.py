"""The PDF/UA identifier (rule 5-1) is written only when nothing else is left."""

from __future__ import annotations

import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import new_pdf, save
from test_cli import invoke, posix_only
from test_fix_tag_basic import build, column

from bench import runner
from bench import verapdf as bench_verapdf
from pdfremedy import declare, verapdf
from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes._util import has_machine_tags
from pdfremedy.fixes.pdfua_id import PdfUaIdPass
from pdfremedy.verapdf import VeraResult

PART = b"pdfuaid:part"
U = 'xmlns:u="http://www.aiim.org/pdfua/ns/id/"'
XMP = (
    '<x:xmpmeta xmlns:x="adobe:ns:meta/">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description rdf:about="" xmlns:dc="http://purl.org/dc/elements/1.1/" '
    "{attr}>"
    "<dc:format>application/pdf</dc:format>{body}"
    "</rdf:Description></rdf:RDF></x:xmpmeta>"
)


def pdf_with(path: Path, *, attr: str = "", body: str = "", raw: str | None = None) -> Path:
    pdf = new_pdf()
    pdf.add_blank_page(page_size=(200, 200))
    data = raw if raw is not None else XMP.format(attr=attr, body=body)
    pdf.Root.Metadata = pdf.make_stream(data.encode(), Type=pikepdf.Name.Metadata)
    return save(pdf, path)


def xmp_of(path: Path) -> bytes:
    with pikepdf.open(path) as pdf:
        return pdf.Root.Metadata.read_bytes()


def smart_vera(tmp_path: Path, *, extra: str = "", declared_rules: str = "") -> str:
    """A launcher that fails 5-1 without the identifier. ``extra`` is a second failed rule
    without it, ``declared_rules`` one that fails once it is there."""
    script = tmp_path / "vera.py"
    script.write_text(
        f"""
import json, sys, pikepdf
if sys.argv[1:] == ["--version"]:
    print("veraPDF 9.9.9"); sys.exit()
path = sys.argv[-1]
with pikepdf.open(path) as pdf:
    has = b"pdfuaid:part" in pdf.Root.Metadata.read_bytes()
failed = [{declared_rules!r}] if has else ["5-1", {extra!r}]
rules = [{{"clause": r.rsplit("-", 1)[0], "testNumber": int(r.rsplit("-", 1)[1]),
          "status": "failed", "failedChecks": 1}} for r in failed if r]
print(json.dumps({{"report": {{"jobs": [{{"itemDetails": {{"name": path}},
    "validationResult": [{{"compliant": not rules,
                          "details": {{"ruleSummaries": rules}}}}]}}]}}}}))
"""
    )
    launcher = tmp_path / "verapdf-smart"
    launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
    launcher.chmod(0o755)
    return str(launcher)


@pytest.fixture
def vera(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, smart_vera(tmp_path))


@pytest.fixture
def no_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only pdfua-id is under test: the others would change or flag these blank files."""
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {})


def fix(src: Path, out: Path, *args: str) -> None:
    r = invoke("fix", src, "-o", out, *args)
    assert r.exit_code in (0, 1), r.output


def leftovers(folder: Path) -> list[str]:
    return [p.name for p in folder.rglob(".pdfremedy-*")]


def test_eligible_rules() -> None:
    assert declare.eligible({"5-1": 1}, pending=False, tagged=False)
    assert not declare.eligible({"5-1": 1, "7.1-3": 1}, pending=False, tagged=False)
    assert not declare.eligible({}, pending=False, tagged=False)
    assert not declare.eligible({"5-1": 1}, pending=True, tagged=False)
    assert not declare.eligible({"5-1": 1}, pending=False, tagged=True)
    ok = {"5-1": 1}
    assert declare.eligible_results(ok, {"cidset": PassResult((Note("x"),))})
    assert not declare.eligible_results(ok, {"title": PassResult(pending=(Note("x"),))})
    assert not declare.eligible_results(ok, {"tag-basic": PassResult((Note("x"),))})


def test_pass_writes_part_and_keeps_the_rest(tmp_path: Path) -> None:
    src = pdf_with(tmp_path / "in.pdf")
    out = tmp_path / "out.pdf"
    assert run_pipeline([PdfUaIdPass()], src, out).changed
    assert PART in xmp_of(out) and b"application/pdf" in xmp_of(out)
    assert not run_pipeline([PdfUaIdPass()], out, tmp_path / "again.pdf").changed


@pytest.mark.parametrize(
    "kwargs",
    [
        {"attr": U + ' u:part="2"'},
        {"attr": U, "body": "<u:part>1</u:part>"},
        {"attr": 'xmlns:a="http://www.aiim.org/pdfa/ns/id/" a:part="2"'},
        {"raw": '<!DOCTYPE x [<!ENTITY e "v">]>' + XMP.format(attr="", body="")},
        {"raw": "<not xml"},
    ],
)
def test_existing_identifier_dtd_or_bad_xmp_is_left_alone(
    tmp_path: Path, kwargs: dict[str, str]
) -> None:
    out = pdf_with(tmp_path / "out.pdf", **kwargs)
    before = out.read_bytes()

    def run(a: Path, b: Path) -> object:
        return run_pipeline([PdfUaIdPass()], a, b)

    assert declare.write_copy(out, run) is None  # type: ignore[arg-type]
    assert out.read_bytes() == before and leftovers(tmp_path) == []


@posix_only
def test_declares_says_so_and_keeps_permissions(
    tmp_path: Path, vera: None, no_passes: None
) -> None:
    src, out = pdf_with(tmp_path / "in.pdf"), tmp_path / "out.pdf"
    out.write_bytes(b"old")
    out.chmod(0o640)
    r = invoke("fix", src, "-o", out, "--force")
    assert r.exit_code == 0, r.output
    assert PART in xmp_of(out)
    assert stat.S_IMODE(out.stat().st_mode) == 0o640
    assert "Added the PDF/UA identifier" in r.output
    assert "passes the automated PDF/UA-1 checks" in r.output
    assert "review alt text and reading order" in r.output
    assert "byte-for-byte" not in r.output
    assert leftovers(tmp_path) == []


@posix_only
def test_json_and_idempotent(tmp_path: Path, vera: None, no_passes: None) -> None:
    src, out, again = pdf_with(tmp_path / "in.pdf"), tmp_path / "out.pdf", tmp_path / "2.pdf"
    data = json.loads(invoke("fix", src, "-o", out, "--json").stdout)
    assert data["changed"] is True
    assert "Added the PDF/UA identifier" in data["passes"]["pdfua-id"]["changes"][0]["message"]
    assert data["verapdf"]["after"]["rules"] == {}
    second = json.loads(invoke("fix", out, "-o", again, "--json").stdout)
    assert second["changed"] is False and "pdfua-id" not in second["passes"]
    assert again.read_bytes() == out.read_bytes()


@posix_only
@pytest.mark.parametrize(
    ("fake", "args"),
    [
        ({"extra": "7.1-3"}, ()),
        ({"declared_rules": "5-2"}, ()),  # the second validation fails
        ({}, ("--skip", "pdfua-id")),
        ({}, ("--no-verify",)),
        (None, ()),  # veraPDF absent
    ],
)
def test_not_declared(
    tmp_path: Path,
    no_passes: None,
    monkeypatch: pytest.MonkeyPatch,
    fake: dict[str, str] | None,
    args: tuple[str, ...],
) -> None:
    launcher = "/nonexistent/verapdf" if fake is None else smart_vera(tmp_path, **fake)
    monkeypatch.setenv(verapdf.ENV_VAR, launcher)
    src, out = pdf_with(tmp_path / "in.pdf"), tmp_path / "out.pdf"
    fix(src, out, *args)
    assert out.read_bytes() == src.read_bytes()
    assert leftovers(tmp_path) == []


@posix_only
def test_pending_and_tag_basic_are_not_declared(tmp_path: Path, vera: None) -> None:
    src, out = pdf_with(tmp_path / "in.pdf"), tmp_path / "out.pdf"
    r = invoke("fix", src, "-o", out)  # all passes: a blank page leaves notes pending
    assert "Left for a person" in r.output
    assert PART not in xmp_of(out)
    # the tag-basic condition is covered by test_eligible_rules


@posix_only
def test_dry_run_and_check_write_nothing(tmp_path: Path, vera: None) -> None:
    src = pdf_with(tmp_path / "in.pdf")
    before = src.read_bytes()
    invoke("fix", src, "--dry-run")
    invoke("check", src)
    assert src.read_bytes() == before and sorted(p.name for p in tmp_path.glob("*.pdf")) == [
        "in.pdf"
    ]


@posix_only
def test_folder(tmp_path: Path, vera: None, no_passes: None) -> None:
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    pdf_with(src / "a.pdf")
    shutil.copy(src / "a.pdf", src / "b.pdf")
    r = invoke("fix", src, "-o", out, "--json")
    assert r.exit_code == 0, r.output
    files = json.loads(r.stdout)["files"]
    assert [f["verapdf"]["after"]["rules"] for f in files] == [{}, {}]
    assert PART in xmp_of(out / "a.pdf") and PART in xmp_of(out / "b.pdf")
    page = (out / "pdfremedy-report.html").read_text()
    assert "Added the PDF/UA identifier" in page
    assert "person still has to review alt text and reading order" in page
    assert leftovers(tmp_path) == []


def test_bench_declares_only_eligible_outputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out_dir = tmp_path / "out"
    out_dir.mkdir()

    def entry(only: str, pending: int = 0, tagged: int = 0) -> dict[str, Any]:
        rules = {"before": {"rules": {}}, "after": {"rules": {only: 1}}}
        passes = {
            "title": {"n_changes": 0, "n_pending": pending},
            "tag-basic": {"n_changes": tagged, "n_pending": 0},
        }
        return {"category": "unchanged", "vera": rules, "pipeline": {"passes": passes}}

    files = {
        "ok": entry("5-1"),
        "other": entry("7.1-3"),
        "pending": entry("5-1", pending=1),
        "tagged": entry("5-1", tagged=1),
        "stillfails": entry("5-1"),
    }
    for name in files:
        pdf_with(out_dir / f"{name}.pdf", body=f"<dc:subject>{name}</dc:subject>")

    def validate_many(todo: dict[str, Path], cache: object, jobs: int) -> dict[str, VeraResult]:
        del cache, jobs
        return {
            sha: VeraResult(False, {"5-2": 1})
            if b"stillfails" in xmp_of(p)
            else VeraResult(True, {})
            for sha, p in todo.items()
        }

    monkeypatch.setattr(bench_verapdf, "validate_many", validate_many)
    monkeypatch.setattr(runner, "finalize_file", lambda f, b, a: {**f, "after": a})
    got = runner._declare_outputs(  # pyright: ignore[reportPrivateUsage]
        {n: n for n in files},  # type: ignore[arg-type]
        files,
        out_dir,
        None,  # type: ignore[arg-type]
        lambda e: {"id": e},
        runner.RunConfig(declare=True),
    )
    assert got == {"eligible": 2, "declared": 1}
    assert files["ok"]["declared"] and files["ok"]["after"]["compliant"]
    assert [n for n in files if PART in xmp_of(out_dir / f"{n}.pdf")] == ["ok"]
    assert leftovers(out_dir) == []


def test_machine_tags_are_never_declared_not_even_in_a_second_run(
    tmp_path: Path, vera: None
) -> None:
    src = build(tmp_path, [column(700, 3)])
    first, second = tmp_path / "first.pdf", tmp_path / "second.pdf"
    r = invoke("fix", src, "-o", first, "--lang", "en", "--title", "A real title")
    assert "tag-basic" in r.stdout and PART not in xmp_of(first)
    invoke("fix", first, "-o", second, "--title", "Another title")
    assert second.exists() and PART not in xmp_of(second)
    # a person who tags the file again replaces the tree, and the key goes with it
    with pikepdf.open(second) as pdf:
        assert has_machine_tags(pdf)
        old = pdf.Root.StructTreeRoot
        pdf.Root.StructTreeRoot = pdf.make_indirect(pikepdf.Dictionary(Type=old.Type, K=old.K))
        assert PdfUaIdPass().apply(pdf, Context(source=second)).changed


@posix_only
def test_a_skipped_pass_is_never_declared(tmp_path: Path, vera: None) -> None:
    from pdfremedy import fixes

    src, out = pdf_with(tmp_path / "in.pdf"), tmp_path / "out.pdf"
    invoke("fix", src, "-o", out, *[a for n in fixes.REGISTRY for a in ("--skip", n)])
    assert out.exists() and PART not in xmp_of(out)


@posix_only
def test_sigterm_during_the_second_validation_leaves_no_copy(tmp_path: Path) -> None:
    """The launcher hangs when it sees a file that already has the identifier."""
    vera = Path(smart_vera(tmp_path))
    script = tmp_path / "vera.py"
    seen = tmp_path / "seen"
    script.write_text(
        script.read_text().replace(
            "failed = ",
            f"import time, pathlib\nif has: pathlib.Path({str(seen)!r}).touch(); time.sleep(60)\n"
            "failed = ",
            1,
        )
    )
    src, folder = pdf_with(tmp_path / "in.pdf"), tmp_path / "o"
    folder.mkdir()
    code = (
        "import sys\n"
        "if __name__ == '__main__':\n"
        "    from pdfremedy import cli, fixes\n"
        "    fixes.REGISTRY.clear()\n"
        "    cli.app(sys.argv[1:])\n"
    )
    run = tmp_path / "run.py"
    run.write_text(code)
    proc = subprocess.Popen(
        [sys.executable, str(run), "fix", str(src), "-o", str(folder / "out.pdf")],
        env={**os.environ, verapdf.ENV_VAR: str(vera)},
    )
    end = time.monotonic() + 60
    while not seen.exists() and time.monotonic() < end:
        time.sleep(0.1)
    assert seen.exists()
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(30) == 128 + signal.SIGTERM
    assert [p.name for p in folder.iterdir()] == ["out.pdf"]
    assert PART not in xmp_of(folder / "out.pdf")

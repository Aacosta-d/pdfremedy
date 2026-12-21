"""The command line: exit codes, output, safety checks."""

from __future__ import annotations

import json
import os
import socket
import stat
import sys
from pathlib import Path
from typing import Any, ClassVar

import pikepdf
import pytest
from builders import EN, add_page, new_pdf, paragraph, save, text_ops
from pikepdf import String
from typer.testing import CliRunner

from pdfremedy import __version__, verapdf
from pdfremedy.cli import app
from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import REGISTRY
from pdfremedy.report import clean

runner = CliRunner()
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="fake veraPDF is a shell script")


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests do not depend on a veraPDF installed on the machine."""
    monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def english_pdf(tmp_path: Path, name: str = "in.pdf", pages: int = 1) -> Path:
    pdf = new_pdf()
    for _ in range(pages):
        add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    return save(pdf, tmp_path / name)


def invoke(*args: str | Path) -> Any:
    return runner.invoke(app, [str(a) for a in args])


def fake_vera(tmp_path: Path, before: dict[str, int], after: dict[str, int] | None = None) -> str:
    """A launcher that reports ``before`` for in.pdf and ``after`` for any other file."""

    def report(rules: dict[str, int]) -> str:
        summaries = [
            {
                "clause": r.rsplit("-", 1)[0],
                "testNumber": int(r.rsplit("-", 1)[1]),
                "status": "failed",
                "failedChecks": n,
                "description": f"description of {r}",
            }
            for r, n in rules.items()
        ]
        return json.dumps(
            {
                "report": {
                    "jobs": [
                        {
                            "itemDetails": {"name": "NAME"},
                            "validationResult": [
                                {"compliant": not rules, "details": {"ruleSummaries": summaries}}
                            ],
                        }
                    ]
                }
            }
        )

    exe = tmp_path / "verapdf"
    after = before if after is None else after
    exe.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "veraPDF 9.9.9"; exit 0; fi\n'
        "for last; do :; done\n"
        'case "$last" in\n'
        f"  */in.pdf) cat <<'EOF'\n{report(before).replace('NAME', '$last')}\nEOF\n;;\n"
        f"  *) cat <<'EOF'\n{report(after).replace('NAME', '$last')}\nEOF\n;;\n"
        "esac\n",
        encoding="utf-8",
    )
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return str(exe)


def test_version() -> None:
    r = invoke("--version")
    assert r.exit_code == 0 and __version__ in r.output


def test_help_is_short() -> None:
    for args in (["--help"], ["check", "--help"], ["fix", "--help"]):
        r = invoke(*args)
        assert r.exit_code == 0
        assert len(r.output.splitlines()) < 40


# check -------------------------------------------------------------------------------


def test_check_never_writes_and_exits_1_when_there_is_work(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    before = src.read_bytes()
    r = invoke("check", src)
    assert r.exit_code == 1
    assert "Would change" in r.output and "lang" in r.output
    assert "veraPDF was not found" in r.output and "only pdfremedy's own checks" in r.output
    assert src.read_bytes() == before
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.pdf"]


def test_check_json_is_only_json_on_stdout(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    r = invoke("check", src, "--json")
    data = json.loads(r.stdout)
    assert data["schema_version"] == 1 and data["version"] == __version__
    assert data["changed"] is True and data["output"] is None
    assert data["passes"]["lang"]["changes"][0]["message"].startswith("Set the document language")
    assert data["verapdf"]["available"] is False


@posix_only
def test_check_groups_rules_into_fixable_and_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = english_pdf(tmp_path)
    monkeypatch.setenv(verapdf.ENV_VAR, fake_vera(tmp_path, {"7.2-34": 3, "7.4.2-1": 5}))
    r = invoke("check", src)
    out = r.output
    assert "veraPDF 9.9.9: 8 failed checks in 2 rules" in out
    assert out.index("pdfremedy can fix") < out.index("7.2-34") < out.index("needs a person")
    assert out.index("needs a person") < out.index("7.4.2-1")
    assert "description of 7.2-34" in out
    data = json.loads(invoke("check", src, "--json").stdout)
    assert data["verapdf"]["fixable_rules"] == ["7.2-34"]
    assert data["verapdf"]["other_rules"] == ["7.4.2-1"]


class DonePass:
    name: ClassVar[str] = "done"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del pdf, ctx
        return PassResult()


# Passes run in a child process, so a test pass must be importable: no classes inside tests.
class Touch(DonePass):
    name: ClassVar[str] = "touch"

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        pdf.docinfo["/Author"] = String("x")
        return PassResult(changes=(Note("touched"),))


@pytest.fixture
def only_done(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {"done": DonePass})


def test_check_exit_0_when_nothing_to_do(tmp_path: Path, only_done: None) -> None:
    r = invoke("check", english_pdf(tmp_path))
    assert r.exit_code == 0
    assert "compliant" not in r.output.lower() and "accessible" not in r.output.lower()
    assert "Alt text" in r.output  # the manual-checks reminder


@posix_only
def test_check_exit_1_when_vera_still_fails(
    tmp_path: Path, only_done: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, fake_vera(tmp_path, {"7.1-3": 1}))
    assert invoke("check", english_pdf(tmp_path)).exit_code == 1


@posix_only
def test_check_says_passes_the_automated_checks(
    tmp_path: Path, only_done: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, fake_vera(tmp_path, {}))
    r = invoke("check", english_pdf(tmp_path))
    assert r.exit_code == 0
    assert "passes the automated PDF/UA-1 checks" in r.output


# fix ---------------------------------------------------------------------------------


def test_fix_writes_output_and_reports(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    out = tmp_path / "out.pdf"
    before = src.read_bytes()
    r = invoke("fix", src, "-o", out)
    assert "Changed:" in r.output and "'en'" in r.output
    assert out.exists() and src.read_bytes() == before
    with pikepdf.open(out) as pdf:
        assert str(pdf.Root.Lang) == "en"
    assert r.exit_code == 1  # the title needs a person here


def test_fix_requires_output_unless_dry_run(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    r = invoke("fix", src)
    assert r.exit_code == 2 and "-o" in r.stderr
    assert not (tmp_path / "out.pdf").exists()


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    r = invoke("fix", src, "--dry-run")
    assert "Would change" in r.output
    assert sorted(p.name for p in tmp_path.iterdir()) == ["in.pdf"]
    r = invoke("fix", src, "--dry-run", "-o", tmp_path / "out.pdf")
    assert not (tmp_path / "out.pdf").exists()


def test_refuses_to_overwrite_without_force(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    out = tmp_path / "out.pdf"
    out.write_bytes(b"precious")
    r = invoke("fix", src, "-o", out)
    assert r.exit_code == 2 and "--force" in r.stderr
    assert out.read_bytes() == b"precious"
    r = invoke("fix", src, "-o", out, "--force")
    assert r.exit_code in (0, 1)
    assert out.read_bytes() != b"precious"


def test_output_never_equals_input(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    before = src.read_bytes()
    for extra in ([], ["--force"]):
        r = invoke("fix", src, "-o", src, *extra)
        assert r.exit_code == 2 and "same file" in r.stderr
    r = invoke("fix", src, "-o", tmp_path / "." / "in.pdf", "--force")
    assert r.exit_code == 2
    assert src.read_bytes() == before


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need privileges on Windows")
def test_output_symlink_to_input_is_refused(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    link = tmp_path / "link.pdf"
    link.symlink_to(src)
    before = src.read_bytes()
    r = invoke("fix", src, "-o", link, "--force")
    assert r.exit_code == 2 and "same file" in r.stderr
    assert src.read_bytes() == before and link.is_symlink()


def test_output_hardlink_to_input_is_refused(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    hard = tmp_path / "hard.pdf"
    try:
        os.link(src, hard)
    except OSError:
        pytest.skip("hard links not supported here")
    before = src.read_bytes()
    r = invoke("fix", src, "-o", hard, "--force")
    assert r.exit_code == 2 and "same file" in r.stderr
    assert src.read_bytes() == before


def test_unknown_skip_lists_the_names(tmp_path: Path) -> None:
    r = invoke("fix", english_pdf(tmp_path), "-o", tmp_path / "o.pdf", "--skip", "nope")
    assert r.exit_code == 2
    for name in REGISTRY:
        assert name in r.stderr


def test_skip_leaves_a_pass_out(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    r = invoke("fix", src, "--dry-run", "--json", "--skip", "lang", "--skip", "title")
    data = json.loads(r.stdout)
    assert "lang" not in data["passes"] and "title" not in data["passes"]
    assert "marked" in data["passes"]


def test_directory_and_missing_file_exit_2(tmp_path: Path) -> None:
    r = invoke("check", tmp_path)
    assert r.exit_code == 2 and "directory" in r.stderr
    r = invoke("fix", tmp_path, "--dry-run")
    assert r.exit_code == 2 and "folder" in r.stderr
    assert invoke("check", tmp_path / "nope.pdf").exit_code == 2


def test_not_a_pdf_exit_2(tmp_path: Path) -> None:
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"this is not a pdf")
    r = invoke("check", bad)
    assert r.exit_code == 2 and "cannot read" in r.stderr


def test_bad_lang_exit_2(tmp_path: Path) -> None:
    r = invoke("fix", english_pdf(tmp_path), "--dry-run", "--lang", "not a tag")
    assert r.exit_code == 2


def test_lang_option_is_used(tmp_path: Path) -> None:
    out = tmp_path / "o.pdf"
    invoke("fix", english_pdf(tmp_path), "-o", out, "--lang", "es")
    with pikepdf.open(out) as pdf:
        assert str(pdf.Root.Lang) == "es"


def test_limits_reject_with_exit_3(tmp_path: Path) -> None:
    src = english_pdf(tmp_path, pages=2)
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--max-pages", "1")
    assert r.exit_code == 3 and "rejected" in r.stderr
    assert not (tmp_path / "o.pdf").exists()
    r = invoke("check", src, "--max-mb", "0.0001")
    assert r.exit_code == 3
    assert invoke("check", src, "--max-pages", "0", "--max-mb", "0").exit_code == 1
    assert invoke("check", src, "--max-pages", "-1").exit_code == 2


def test_signed_file_exit_3(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, text_ops(["x"]))
    sig = pdf.make_indirect(
        pikepdf.Dictionary(FT=pikepdf.Name.Sig, V=pikepdf.Dictionary(Type=pikepdf.Name.Sig))
    )
    pdf.Root.AcroForm = pikepdf.Dictionary(Fields=pikepdf.Array([sig]))
    src = save(pdf, tmp_path / "signed.pdf")
    assert invoke("check", src).exit_code == 3


def test_fix_exit_0_when_nothing_is_left(tmp_path: Path, only_done: None) -> None:
    src = english_pdf(tmp_path)
    out = tmp_path / "o.pdf"
    r = invoke("fix", src, "-o", out)
    assert r.exit_code == 0
    assert "No changes" in r.output
    assert out.read_bytes() == src.read_bytes()


@posix_only
def test_verification_compares_before_and_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = english_pdf(tmp_path)
    monkeypatch.setenv(
        verapdf.ENV_VAR, fake_vera(tmp_path, {"7.2-34": 3, "7.1-3": 5}, {"7.1-3": 5})
    )
    r = invoke("fix", src, "-o", tmp_path / "o.pdf")
    assert "failed checks 8 -> 5" in r.output
    assert r.exit_code == 1
    data = json.loads(invoke("fix", src, "-o", tmp_path / "o.pdf", "--force", "--json").stdout)
    assert data["verapdf"]["before"]["failed_checks"] == 8
    assert data["verapdf"]["after"]["failed_checks"] == 5
    assert data["verapdf"]["worse"] == []
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--force", "--no-verify")
    assert "veraPDF 9.9.9" not in r.output


@posix_only
def test_a_rule_that_gets_worse_warns_and_exits_1(
    tmp_path: Path, only_done: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {"touch": Touch})
    monkeypatch.setenv(verapdf.ENV_VAR, fake_vera(tmp_path, {"7.1-3": 1}, {"7.1-3": 2, "5-1": 1}))
    r = invoke("fix", english_pdf(tmp_path), "-o", tmp_path / "o.pdf")
    assert r.exit_code == 1
    assert "WARNING" in r.output and "7.1-3: 1 -> 2" in r.output and "5-1: 0 -> 1" in r.output
    assert "WARNING" in r.stderr


@posix_only
def test_an_unmasked_rule_is_not_called_worse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = english_pdf(tmp_path)
    monkeypatch.setenv(
        verapdf.ENV_VAR, fake_vera(tmp_path, {"7.1-8": 1, "7.1-3": 1}, {"5-1": 1, "7.1-3": 1})
    )
    r = invoke("fix", src, "-o", tmp_path / "o.pdf")
    assert "WARNING" not in r.output
    assert "Tested for the first time, not caused by the fix: 5-1" in r.output
    data = json.loads(invoke("fix", src, "-o", tmp_path / "p.pdf", "--json").stdout)
    assert data["verapdf"]["worse"] == []
    assert data["verapdf"]["unmasked"] == ["5-1"]


def test_fix_json_stdout_is_only_json(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--json")
    data = json.loads(r.stdout)
    assert data["output"] == str(tmp_path / "o.pdf") and data["changed"] is True
    assert set(data) >= {"schema_version", "version", "input", "output", "changed", "passes"}
    assert set(data["verapdf"]) >= {"available", "before", "after"}
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--json")  # exists: error on stderr only
    assert r.exit_code == 2 and r.stdout == "" and "--force" in r.stderr


# terminal safety ----------------------------------------------------------------------

HOSTILE = "evil\x1b]0;pwned\x07\x1b[31m red ‮txt⁦ \x00end\r\nnext"


class Hostile(DonePass):
    name: ClassVar[str] = "hostile"

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        return PassResult(changes=(Note(HOSTILE, 1),), pending=(Note(HOSTILE),))


def test_clean_strips_escapes_and_bidi() -> None:
    out = clean(HOSTILE)
    assert "\x1b" not in out and "\x07" not in out and "‮" not in out and "\x00" not in out
    assert "\n" not in out and "\r" not in out
    assert out.startswith("evil") and out.endswith("next")
    assert len(clean("a" * 1000)) == 200


def test_hostile_text_never_reaches_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {"hostile": Hostile})
    # Windows does not allow control characters in file names.
    src = english_pdf(tmp_path, name="ab.pdf" if sys.platform == "win32" else "a\x1b[2Jb.pdf")
    for args in (["check", src], ["fix", src, "--dry-run"]):
        r = invoke(*args)
        assert "\x1b" not in r.output + r.stderr
        assert "‮" not in r.output
        assert "evil" in r.output
    r = invoke("check", src, "--json")
    assert "\x1b" not in r.stdout and "‮" not in r.stdout  # JSON escapes them
    assert json.loads(r.stdout)["passes"]["hostile"]["changes"][0]["message"] == HOSTILE


def test_a_hostile_title_in_a_real_file(tmp_path: Path) -> None:
    pdf = new_pdf()
    add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    pdf.docinfo["/Title"] = String("T\x1b[2J‮evil")
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "t.pdf")
    r = invoke("fix", src, "--dry-run")
    assert "\x1b" not in r.output and "‮" not in r.output


# no network ----------------------------------------------------------------------------


def test_no_network_is_touched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*a: object, **k: object) -> None:
        raise AssertionError("network access attempted")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    src = english_pdf(tmp_path)
    assert invoke("check", src).exit_code == 1
    assert invoke("fix", src, "-o", tmp_path / "o.pdf").exit_code in (0, 1)
    assert (tmp_path / "o.pdf").exists()


@pytest.mark.parametrize("bad", ["inf", "nan", "-1", "-inf"])
def test_max_mb_must_be_a_finite_non_negative_number(tmp_path: Path, bad: str) -> None:
    src = english_pdf(tmp_path)
    for cmd in ("check", "fix"):
        args = [cmd, src, "--max-mb", bad]
        if cmd == "fix":
            args.append("--dry-run")
        assert invoke(*args).exit_code == 2


def test_title_option_is_written(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    out = tmp_path / "out.pdf"
    r = invoke("fix", src, "-o", out, "--title", "My Report", "--no-verify")
    assert r.exit_code in (0, 1)
    with pikepdf.open(out) as pdf:
        assert str(pdf.docinfo["/Title"]) == "My Report"


def test_title_option_is_used_by_check(tmp_path: Path) -> None:
    r = invoke("check", english_pdf(tmp_path), "--title", "My Report", "--json")
    data = json.loads(r.stdout)
    assert any("My Report" in c["message"] for c in data["passes"]["title"]["changes"])


@pytest.mark.parametrize("bad", ["", "   ", "x" * 201, "a\x07b"])
def test_invalid_title_exits_2(tmp_path: Path, bad: str) -> None:
    src = english_pdf(tmp_path)
    assert invoke("check", src, "--title", bad).exit_code == 2
    assert invoke("fix", src, "--dry-run", "--title", bad).exit_code == 2


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_new_output_gets_the_umask_mode_and_force_keeps_the_old_mode(tmp_path: Path) -> None:
    src = english_pdf(tmp_path)
    old = os.umask(0o022)
    try:
        out = tmp_path / "new.pdf"
        assert invoke("fix", src, "-o", out, "--no-verify").exit_code in (0, 1)
        assert stat.S_IMODE(out.stat().st_mode) == 0o644
        out.chmod(0o640)
        assert invoke("fix", src, "-o", out, "--force", "--no-verify").exit_code in (0, 1)
        assert stat.S_IMODE(out.stat().st_mode) == 0o640
    finally:
        os.umask(old)

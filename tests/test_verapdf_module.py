"""pdfremedy.verapdf with a fake launcher: no Java needed."""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path

import pytest

from pdfremedy import verapdf

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the fake launcher is a script")


def report(name: str, rules: list[tuple[str, int, int, str]]) -> str:
    summaries = [
        {
            "clause": c,
            "testNumber": t,
            "status": "failed",
            "failedChecks": n,
            "description": d,
        }
        for c, t, n, d in rules
    ]
    return json.dumps(
        {
            "report": {
                "jobs": [
                    {
                        "itemDetails": {"name": name},
                        "validationResult": [
                            {"compliant": not rules, "details": {"ruleSummaries": summaries}}
                        ],
                    }
                ]
            }
        }
    )


def fake(tmp_path: Path, body: str) -> str:
    p = tmp_path / "fakevera"
    p.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    p.chmod(p.stat().st_mode | stat.S_IXUSR)
    return str(p)


def test_parse_keeps_descriptions() -> None:
    got = verapdf.parse_report(report("/a.pdf", [("7.2", 34, 3, "Lang is missing")]))
    res = got["/a.pdf"]
    assert isinstance(res, verapdf.VeraResult)
    assert res.rules == {"7.2-34": 3}
    assert res.descriptions == {"7.2-34": "Lang is missing"}
    assert res == verapdf.VeraResult(False, {"7.2-34": 3})


def test_find_uses_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    exe = fake(tmp_path, "exit 0\n")
    monkeypatch.setenv(verapdf.ENV_VAR, exe)
    assert verapdf.find() == exe
    monkeypatch.setenv(verapdf.ENV_VAR, str(tmp_path / "nothing"))
    assert verapdf.find() is None


def test_find_none_without_tool(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(verapdf.ENV_VAR, raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert verapdf.find() is None


def test_validate_passes_arguments_after_dashes(tmp_path: Path) -> None:
    out = report("-odd.pdf", [("7.1", 8, 1, "x")])
    exe = fake(tmp_path, f"echo \"$@\" > {tmp_path}/args\ncat <<'EOF'\n{out}\nEOF\n")
    res = verapdf.validate("-odd.pdf", launcher=exe)
    assert res.rules == {"7.1-8": 1}
    args = (tmp_path / "args").read_text().split()
    assert args[-2:] == ["--", "-odd.pdf"]


def test_out_of_memory_retries_with_4g(tmp_path: Path) -> None:
    out = report("a.pdf", [])
    body = (
        f'echo "$JAVA_OPTS" >> {tmp_path}/opts\n'
        "case \"$JAVA_OPTS\" in *4g) cat <<'EOF'\n" + out + "\nEOF\n;;\n"
        "*) echo 'java.lang.OutOfMemoryError' >&2; exit 1;; esac\n"
    )
    res = verapdf.validate("a.pdf", launcher=fake(tmp_path, body))
    assert res.compliant
    assert (tmp_path / "opts").read_text().split() == ["-Xmx2g", "-Xmx4g"]


def test_garbage_output_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(verapdf.VeraError):
        verapdf.validate("a.pdf", launcher=fake(tmp_path, "echo nope\n"))


def test_timeout_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(verapdf.VeraError, match="timed out"):
        verapdf.validate("a.pdf", launcher=fake(tmp_path, "sleep 5\n"), timeout=0.3)


@pytest.mark.parametrize("name", ["a&calc.pdf", "a%PATH%.pdf", "a|b.pdf", "a^b.pdf"])
def test_batch_launcher_never_gets_a_path_cmd_would_parse(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*a: object, **k: object) -> None:
        raise AssertionError("must not run")

    monkeypatch.setattr("pdfremedy.verapdf.subprocess.run", fail)
    with pytest.raises(verapdf.VeraError, match="not safe"):
        verapdf.validate(name, launcher="C:/verapdf/verapdf.BAT")

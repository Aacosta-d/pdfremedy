"""--timeout: a file that takes too long is rejected, and nothing is left behind."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, ClassVar

import pikepdf
import pytest
from builders import EN, add_page, new_pdf, paragraph, save, text_ops
from typer.testing import CliRunner

from pdfremedy import isolated, verapdf
from pdfremedy.cli import app
from pdfremedy.core.model import Context, PassResult

runner = CliRunner()


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def invoke(*args: str | Path) -> Any:
    return runner.invoke(app, [str(a) for a in args])


def pdf_with(tmp_path: Path, name: str, pages: int = 1) -> Path:
    pdf = new_pdf()
    for _ in range(pages):
        add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    return save(pdf, tmp_path / name)


# Passes are pickled into the child, so they live at module level.
class SlowPass:
    name: ClassVar[str] = "slow"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        if "slow" in ctx.source.name:
            time.sleep(120)
        return PassResult()


class CrashPass(SlowPass):
    name: ClassVar[str] = "crash"

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        os._exit(7)


@pytest.fixture
def slow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {"slow": SlowPass})


def leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*") if p.name.startswith(".pdfremedy"))


def test_auto_is_120_plus_5_per_page(tmp_path: Path) -> None:
    assert isolated.auto_timeout(pdf_with(tmp_path, "a.pdf", pages=3)) == 135
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert isolated.auto_timeout(bad) == 120
    assert isolated.auto_timeout(tmp_path / "missing.pdf") == 120


@pytest.mark.parametrize("value", ["-1", "inf", "-inf", "nan", "abc", ""])
def test_bad_timeout_values_exit_2(tmp_path: Path, value: str) -> None:
    src = pdf_with(tmp_path, "a.pdf")
    for args in (["check", src], ["fix", src, "-o", tmp_path / "o.pdf"]):
        r = invoke(*args, "--timeout", value)
        assert r.exit_code == 2 and "--timeout" in r.stderr
    assert not (tmp_path / "o.pdf").exists()


def test_timeout_rejects_and_writes_nothing(tmp_path: Path, slow: None) -> None:
    src = pdf_with(tmp_path, "slow.pdf")
    out = tmp_path / "out"
    out.mkdir()
    r = invoke("fix", src, "-o", out / "o.pdf", "--timeout", "4")
    assert r.exit_code == 3
    assert "file rejected, nothing written: processing took longer than 4 s (--timeout)" in (
        r.stderr
    )
    assert list(out.iterdir()) == []


def test_check_and_dry_run_time_out_too(tmp_path: Path, slow: None) -> None:
    src = pdf_with(tmp_path, "slow.pdf")
    assert invoke("check", src, "--timeout", "4").exit_code == 3
    assert invoke("fix", src, "--dry-run", "--timeout", "4").exit_code == 3
    assert leftovers(tmp_path) == []


def test_a_folder_goes_on_after_a_timeout(tmp_path: Path, slow: None) -> None:
    src = tmp_path / "in"
    src.mkdir()
    pdf_with(src, "a.pdf")
    pdf_with(src, "slow.pdf")
    pdf_with(src, "z.pdf")
    out = tmp_path / "out"
    r = invoke("fix", src, "-o", out, "--timeout", "4", "--no-verify")
    assert r.exit_code == 3
    assert "processing took longer than 4 s" in r.stderr
    assert (out / "a.pdf").exists() and (out / "z.pdf").exists()
    assert not (out / "slow.pdf").exists()
    assert leftovers(out) == []


def test_zero_means_no_limit_and_a_normal_file_is_written(tmp_path: Path) -> None:
    src = pdf_with(tmp_path, "a.pdf")
    r = invoke("fix", src, "-o", tmp_path / "o.pdf", "--timeout", "0")
    assert r.exit_code in (0, 1) and (tmp_path / "o.pdf").exists()
    assert leftovers(tmp_path) == []


def test_a_dead_worker_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {"crash": CrashPass})
    src = pdf_with(tmp_path, "a.pdf")
    r = invoke("fix", src, "-o", tmp_path / "o.pdf")
    assert r.exit_code == 2
    assert "unexpected: the worker process stopped (exit 7)" in r.stderr
    assert not (tmp_path / "o.pdf").exists() and leftovers(tmp_path) == []


def test_force_keeps_the_mode_of_the_replaced_file(tmp_path: Path) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permissions")
    src = pdf_with(tmp_path, "a.pdf")
    out = tmp_path / "o.pdf"
    out.write_bytes(b"old")
    out.chmod(0o640)
    assert invoke("fix", src, "-o", out, "--force").exit_code in (0, 1)
    assert out.stat().st_mode & 0o777 == 0o640
    assert pikepdf.open(out).pages


class SlowOpenPass(SlowPass):
    name: ClassVar[str] = "slowopen"

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        time.sleep(7)
        return PassResult()


def test_auto_limit_grows_with_the_pages_the_child_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a 6 s base and 6 s per page, a 4-page file gets 30 s and a 7 s pass finishes. The
    base leaves room for the child to start on a busy machine."""
    from pdfremedy.core.guards import Limits
    from pdfremedy.core.model import Options

    monkeypatch.setattr(isolated, "BASE_SECONDS", 6.0)
    monkeypatch.setattr(isolated, "SECONDS_PER_PAGE", 6.0)
    src = pdf_with(tmp_path, "a.pdf", pages=4)
    with pytest.raises(Exception, match="longer than"):
        isolated.run_isolated(
            [SlowOpenPass()], src, None, options=Options(), limits=Limits(), timeout=1.0
        )
    res = isolated.run_isolated(
        [SlowOpenPass()], src, None, options=Options(), limits=Limits(), timeout=isolated.AUTO
    )
    assert not res.changed


def test_same_input_and_output_is_refused(tmp_path: Path) -> None:
    from pdfremedy.core.guards import Limits
    from pdfremedy.core.model import Options

    src = pdf_with(tmp_path, "a.pdf")
    with pytest.raises(ValueError, match="differ"):
        isolated.run_isolated([], src, src, options=Options(), limits=Limits(), timeout=None)


def test_page_count_does_not_open_a_file_over_the_size_limit(tmp_path: Path) -> None:
    from pdfremedy.core.guards import Limits

    src = pdf_with(tmp_path, "a.pdf", pages=2)
    assert isolated._page_count(src, Limits()) == 2  # pyright: ignore[reportPrivateUsage]
    assert isolated._page_count(src, Limits(max_bytes=10)) is None  # pyright: ignore[reportPrivateUsage]


@pytest.mark.skipif(os.name != "posix", reason="SIGTERM to the parent is a POSIX test")
def test_killing_the_parent_stops_the_child_and_cleans_up(tmp_path: Path) -> None:
    """The parent turns SIGTERM into a normal exit and removes its temp folder; a child whose
    parent is gone ends too."""
    import signal
    import subprocess
    import sys
    import textwrap

    src = pdf_with(tmp_path, "slow.pdf")
    out = tmp_path / "out"
    out.mkdir()
    script = tmp_path / "run.py"
    script.write_text(
        textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(Path(__file__).parent)!r})
        from pathlib import Path
        from test_timeout import SlowPass
        from pdfremedy import isolated
        from pdfremedy.core.guards import Limits
        from pdfremedy.core.model import Options
        if __name__ == "__main__":
            isolated.run_isolated([SlowPass()], Path({str(src)!r}), Path({str(out / "o.pdf")!r}),
                                  options=Options(), limits=Limits(), timeout=None)
        """),
        encoding="utf-8",
    )
    proc = subprocess.Popen([sys.executable, str(script)])
    deadline = time.monotonic() + 60
    while not any(out.iterdir()) and time.monotonic() < deadline:
        time.sleep(0.2)
    time.sleep(3)  # let the child start
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(30) == 128 + signal.SIGTERM
    assert list(out.iterdir()) == []
    hung = subprocess.run(["pgrep", "-f", str(src)], capture_output=True, text=True).stdout
    assert hung.strip() == ""


# One child for a whole folder.
class PidPass(SlowPass):
    """Records the pid of the process that ran it, and misbehaves on request by file name."""

    name: ClassVar[str] = "pid"

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        with Path(os.environ["PDFREMEDY_TEST_PIDS"]).open("a", encoding="utf-8") as f:
            f.write(f"{ctx.source.name} {os.getpid()}\n")
        if "slow" in ctx.source.name:
            time.sleep(120)
        if "die" in ctx.source.name:
            os._exit(9)
        if "memory" in ctx.source.name:
            raise MemoryError
        return PassResult()


def pids(path: Path) -> dict[str, int]:
    return {
        line.split()[0]: int(line.split()[1])
        for line in path.read_text(encoding="utf-8").splitlines()
    }


@pytest.fixture
def pid_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    log = tmp_path / "pids.txt"
    monkeypatch.setenv("PDFREMEDY_TEST_PIDS", str(log))
    monkeypatch.setattr("pdfremedy.fixes.REGISTRY", {"pid": PidPass})
    return log


def folder_in(tmp_path: Path, *names: str) -> Path:
    src = tmp_path / "in"
    src.mkdir()
    for n in names:
        pdf_with(src, n)
    return src


def test_a_folder_shares_one_child(tmp_path: Path, pid_log: Path) -> None:
    src = folder_in(tmp_path, "a.pdf", "b.pdf", "c.pdf")
    out = tmp_path / "out"
    r = invoke("fix", src, "-o", out, "--no-verify")
    assert r.exit_code in (0, 1), r.stderr
    assert len(set(pids(pid_log).values())) == 1
    assert os.getpid() not in pids(pid_log).values()
    assert leftovers(out) == []


def test_a_timeout_in_the_middle_gives_the_next_file_a_new_child(
    tmp_path: Path, pid_log: Path
) -> None:
    src = folder_in(tmp_path, "a.pdf", "b_slow.pdf", "c.pdf", "d.pdf")
    out = tmp_path / "out"
    r = invoke("fix", src, "-o", out, "--timeout", "4", "--no-verify")
    assert r.exit_code == 3
    assert "processing took longer than 4 s" in r.stderr
    p = pids(pid_log)
    assert p["a.pdf"] != p["c.pdf"] and p["c.pdf"] == p["d.pdf"]
    assert (out / "a.pdf").exists() and (out / "c.pdf").exists() and (out / "d.pdf").exists()
    assert not (out / "b_slow.pdf").exists()
    assert leftovers(out) == []


def test_a_dead_child_in_the_middle_gives_the_next_file_a_new_child(
    tmp_path: Path, pid_log: Path
) -> None:
    src = folder_in(tmp_path, "a.pdf", "b_die.pdf", "c.pdf", "d.pdf")
    out = tmp_path / "out"
    r = invoke("fix", src, "-o", out, "--no-verify")
    assert r.exit_code == 2
    assert "the worker process stopped (exit 9)" in r.stderr
    p = pids(pid_log)
    assert p["a.pdf"] != p["c.pdf"] and p["c.pdf"] == p["d.pdf"]
    assert (out / "c.pdf").exists() and (out / "d.pdf").exists()
    assert not (out / "b_die.pdf").exists()
    assert leftovers(out) == []


def test_the_child_is_replaced_every_n_files(
    tmp_path: Path, pid_log: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(isolated, "RECYCLE_EVERY", 2)
    src = folder_in(tmp_path, "a.pdf", "b.pdf", "c.pdf", "d.pdf", "e.pdf")
    r = invoke("fix", src, "-o", tmp_path / "out", "--no-verify")
    assert r.exit_code in (0, 1), r.stderr
    p = pids(pid_log)
    assert p["a.pdf"] == p["b.pdf"] != p["c.pdf"] == p["d.pdf"] != p["e.pdf"]


def test_worker_counts_its_starts(tmp_path: Path, pid_log: Path) -> None:
    from pdfremedy.core.guards import Limits
    from pdfremedy.core.model import Options

    src = pdf_with(tmp_path, "a.pdf")
    with isolated.Worker([PidPass()]) as w:
        assert w.starts == 0 and w.pid is None
        for _ in range(3):
            w.run(src, None, options=Options(), limits=Limits(), timeout=None)
        assert w.starts == 1 and w.pid is not None
        pid = w.pid
    assert w.pid is None
    if os.name == "posix":
        with pytest.raises(OSError):
            os.kill(pid, 0)  # the child is gone


def test_a_child_killed_while_idle_does_not_fail_the_next_file(
    tmp_path: Path, pid_log: Path
) -> None:
    import multiprocessing

    from pdfremedy.core.guards import Limits
    from pdfremedy.core.model import Options

    src = pdf_with(tmp_path, "a.pdf")
    with isolated.Worker([PidPass()]) as w:
        w.run(src, None, options=Options(), limits=Limits(), timeout=None)
        child = next(c for c in multiprocessing.active_children() if c.pid == w.pid)
        child.kill()
        child.join(30)
        w.run(src, None, options=Options(), limits=Limits(), timeout=None)
        assert w.starts == 2


def test_running_out_of_memory_gives_the_next_file_a_new_child(
    tmp_path: Path, pid_log: Path
) -> None:
    src = folder_in(tmp_path, "a.pdf", "b_memory.pdf", "c.pdf")
    out = tmp_path / "out"
    r = invoke("fix", src, "-o", out, "--no-verify")
    assert r.exit_code == 2
    p = pids(pid_log)
    assert p["a.pdf"] == p["b_memory.pdf"] != p["c.pdf"]
    assert (out / "c.pdf").exists() and not (out / "b_memory.pdf").exists()


def test_a_rejected_file_keeps_the_child(tmp_path: Path, pid_log: Path) -> None:
    src = folder_in(tmp_path, "a.pdf", "c.pdf")
    (src / "b.pdf").write_bytes(b"not a pdf")
    invoke("fix", src, "-o", tmp_path / "out", "--no-verify")
    p = pids(pid_log)
    assert p["a.pdf"] == p["c.pdf"]

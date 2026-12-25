"""The input and the output are checked at the same time, and give the same answers."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from pdfremedy import cancel, cli, verapdf
from pdfremedy.verapdf import VeraError, VeraResult

BEFORE = VeraResult(False, {"7.1-3": 2})
AFTER = VeraResult(False, {"7.1-3": 1})


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    monkeypatch.setattr(verapdf, "find", lambda: "vera")
    monkeypatch.setattr(verapdf, "version", lambda exe: "1.0")
    src, dst = tmp_path / "in.pdf", tmp_path / "out.pdf"
    src.write_bytes(b"in")
    dst.write_bytes(b"out")
    return src, dst


def answer(path: Path) -> VeraResult:
    return BEFORE if path.name == "in.pdf" else AFTER


def test_small_files_are_checked_at_once(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    both = threading.Barrier(2, timeout=10)  # broken if one waits for the other to end

    def validate(path: Path, *, launcher: str) -> VeraResult:
        both.wait()
        return answer(path)

    monkeypatch.setattr(verapdf, "validate", validate)
    v = cli._verify(*files, True)
    assert (v.before, v.after, v.error, v.version) == (BEFORE, AFTER, None, "1.0")


@pytest.mark.parametrize("changed", [True, False])
def test_large_files_one_after_the_other(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, changed: bool
) -> None:
    monkeypatch.setattr(cli, "_SMALL", 4)
    seen: list[str] = []

    def validate(path: Path, *, launcher: str) -> VeraResult:
        assert threading.current_thread() is threading.main_thread()
        seen.append(path.name)
        return answer(path)

    monkeypatch.setattr(verapdf, "validate", validate)
    v = cli._verify(*files, changed)
    assert seen == (["in.pdf", "out.pdf"] if changed else ["in.pdf"])
    assert (v.before, v.after) == (BEFORE, AFTER if changed else BEFORE)


@pytest.mark.parametrize("small", [True, False])
@pytest.mark.parametrize("bad", ["in.pdf", "out.pdf"])
def test_an_error_on_either_side(
    files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, small: bool, bad: str
) -> None:
    if not small:
        monkeypatch.setattr(cli, "_SMALL", 4)

    def validate(path: Path, *, launcher: str) -> VeraResult:
        if path.name == bad:
            raise VeraError(f"no {path.name}")
        return answer(path)

    monkeypatch.setattr(verapdf, "validate", validate)
    v = cli._verify(*files, True)
    assert v.error == f"no {bad}" and v.after is None
    assert v.before == (None if bad == "in.pdf" else BEFORE)


def test_only_one_retry_with_much_memory_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    running = most = 0

    def run(exe: str, path: Path, xmx: str, timeout: float) -> VeraResult:
        nonlocal running, most
        if xmx == verapdf.DEFAULT_XMX:
            raise verapdf._OutOfMemory
        running += 1
        most = max(most, running)
        time.sleep(0.1)
        running -= 1
        return BEFORE

    monkeypatch.setattr(verapdf, "_run", run)
    threads = [
        threading.Thread(target=verapdf.validate, args=("a.pdf",), kwargs={"launcher": "x"})
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most == 1


def test_cancelling_ends_both(files: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    killed: list[str] = []

    def validate(path: Path, *, launcher: str) -> VeraResult:
        stop = threading.Event()

        def kill() -> None:
            killed.append(path.name)
            stop.set()

        with cancel.killing(kill):
            stop.wait(20)
        raise AssertionError("not reached")

    monkeypatch.setattr(verapdf, "validate", validate)
    cancel.arm()
    timer = threading.Timer(0.3, cancel.cancel)
    timer.start()
    try:
        with pytest.raises(cancel.Cancelled):
            cli._verify(*files, True)
    finally:
        timer.join()
        cancel.disarm()
    assert sorted(killed) == ["in.pdf", "out.pdf"]

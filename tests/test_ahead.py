"""Work in a second thread, and stopping it alone."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from test_cli import english_pdf, fake_vera, invoke, posix_only

from pdfremedy import ahead, cancel, verapdf


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ahead, "roomy", lambda: True)
    monkeypatch.setattr(ahead, "GRACE", 0.0)


def test_the_machine_says_how_much_memory_it_has() -> None:
    assert ahead.memory() > 256 * 1024**2


def test_the_result_and_the_error_come_back() -> None:
    main = threading.get_ident()
    with ahead.Ahead(threading.get_ident) as one:
        assert one.result() != main

    def fails() -> None:
        raise ValueError("no")

    with ahead.Ahead(fails) as two, pytest.raises(ValueError, match="no"):
        two.result()


def test_a_small_machine_waits_for_its_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ahead, "roomy", lambda: False)
    did: list[int] = []
    with ahead.Ahead(lambda: did.append(threading.get_ident())) as one:
        assert not did
        one.result()
    assert did == [threading.get_ident()]
    with ahead.Ahead(lambda: did.append(0)):
        pass
    assert len(did) == 1


def test_unwanted_work_is_stopped_and_nothing_else() -> None:
    started = threading.Event()
    ended: list[BaseException] = []

    def work() -> None:
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as proc:
            try:
                with cancel.killing(proc.kill):
                    started.set()
                    proc.wait()
            except cancel.Cancelled as e:
                ended.append(e)
                raise

    began = time.monotonic()
    with ahead.Ahead(work):
        assert started.wait(10)
    assert time.monotonic() - began < 20
    assert len(ended) == 1
    cancel.check()  # this thread goes on
    assert not cancel.cancelled()


@posix_only
def test_a_file_that_cannot_be_fixed_does_not_wait_for_its_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = tmp_path / "vera"
    slow.write_text("#!/bin/sh\nsleep 60\n")
    slow.chmod(0o755)
    monkeypatch.setenv(verapdf.ENV_VAR, str(slow))
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.7 nothing here")
    began = time.monotonic()
    result = invoke("fix", bad, "-o", tmp_path / "out.pdf")
    assert result.exit_code not in (0, 1) and time.monotonic() - began < 30


@posix_only
@pytest.mark.parametrize("room", [True, False])
def test_the_result_is_the_same_either_way(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, room: bool
) -> None:
    monkeypatch.setattr(ahead, "roomy", lambda: room)
    monkeypatch.setenv(verapdf.ENV_VAR, fake_vera(tmp_path, {"7.1-3": 2}, {"7.1-3": 1}))
    result = invoke("fix", english_pdf(tmp_path), "-o", tmp_path / "out.pdf")
    assert "failed checks 2 -> 1" in result.output, result.output

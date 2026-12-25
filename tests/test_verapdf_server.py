"""One veraPDF is kept open for many files. Anything odd goes back to one start per file."""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from pathlib import Path

import pytest
from test_cli import posix_only

from pdfremedy import cancel, verapdf, verapdf_server
from pdfremedy.verapdf import VeraError

# Stands in for Java. Writes to "starts" how it was started, and to "pids" who it is. What it
# does with a file depends on the file's name.
FAKE = """#!{python}
import json, os, sys, time
home = {home!r}
args = sys.argv[1:]
files = args[args.index("--") + 1:]
server = "--servermode" in args
with open(home + "/starts", "a", errors="surrogateescape") as f:
    f.write(("server " if server else "alone ") + " ".join(map(os.path.basename, files)) + "\\n")
with open(home + "/pids", "a") as f:
    f.write(str(os.getpid()) + "\\n")
folder = next((a.split("=", 1)[1] for a in args if a.startswith("-Djava.io.tmpdir=")), None)

def report(path):
    # the real one gives the absolute path
    name = os.path.abspath(path) if "wrongname" not in path else "/other.pdf"
    rule = dict(clause="7.1", testNumber=3, status="failed", failedChecks=len(path))
    result = dict(compliant=False, details=dict(ruleSummaries=[rule]))
    job = dict(itemDetails=dict(name=name), validationResult=[result])
    if "broken" in path:
        del job["validationResult"]
    return json.dumps(dict(report=dict(jobs=[job])))

if not server:
    print(report(files[0]))
    sys.exit()
n = 0
def answer(path):
    global n
    n += 1
    if "crash" in path:
        os._exit(1)
    if "hang" in path:
        time.sleep(60)
    made = os.path.join(folder, "tempReport%d.xml" % n)
    with open(made, "w") as f:
        f.write("" if "empty" in path else report(path))
    if "elsewhere" in path:
        made = {home!r} + "/precious"
    print(made, flush=True)
answer(files[0])
for line in sys.stdin:
    answer(line.rstrip("\\n"))
"""


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "vera"
    java = verapdf.java_in(home)
    java.parent.mkdir(parents=True)
    java.write_text(FAKE.format(python=sys.executable, home=str(home)), encoding="utf-8")
    java.chmod(0o755)
    (home / verapdf.JAR).write_bytes(b"")
    (home / "precious").write_text("{}")
    return home


def starts(home: Path) -> list[str]:
    return (home / "starts").read_text("utf-8", "surrogateescape").splitlines()


def check(home: Path, name: str, timeout: float = 20) -> int:
    found = verapdf.validate(f"/x/{name}", launcher=str(home), timeout=timeout)
    return found.rules["7.1-3"]


def gone(home: Path) -> bool:
    """True when no process that was started is running."""
    for pid in (home / "pids").read_text().split():
        try:
            os.kill(int(pid), 0)
        except ProcessLookupError:
            continue
        return False
    return True


@posix_only
def test_one_start_for_many_files(home: Path) -> None:
    with verapdf.kept_open():
        for name in ("a.pdf", "-b.pdf", "a space é.pdf"):
            assert check(home, name) == len(f"/x/{name}")
        with verapdf.kept_open():  # inside another it changes nothing
            check(home, "c.pdf")
        check(home, "d.pdf")
        assert starts(home) == ["server a.pdf"]
    assert gone(home)
    check(home, "e.pdf")
    assert starts(home)[1:] == ["alone e.pdf"]


@posix_only
def test_a_relative_path_uses_the_same_one(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(home)
    with verapdf.kept_open():
        for name in ("a.pdf", "./b.pdf", "sub/c é.pdf"):
            verapdf.validate(name, launcher=str(home))
    assert starts(home) == ["server a.pdf"]


@posix_only
@pytest.mark.parametrize("odd", ["crash", "empty", "wrongname", "elsewhere"])
def test_without_a_result_the_file_is_checked_alone(home: Path, odd: str) -> None:
    with verapdf.kept_open():
        check(home, "a.pdf")
        assert check(home, f"{odd}.pdf") == len(f"/x/{odd}.pdf")
        assert check(home, "b.pdf") == len("/x/b.pdf")
    assert f"alone {odd}.pdf" in starts(home) and "alone b.pdf" not in starts(home)
    assert (home / "precious").exists()


@posix_only
def test_a_damaged_file_says_what_veraPDF_says(home: Path) -> None:
    with verapdf.kept_open(), pytest.raises(VeraError, match="no validation result"):
        check(home, "broken.pdf")


@posix_only
@pytest.mark.parametrize("name", ["two\nlines.pdf", "a\u2028b.pdf", "end.pdf ", "bad\udcff.pdf"])
def test_a_name_that_does_not_fit_in_a_line(home: Path, name: str) -> None:
    with verapdf.kept_open():
        check(home, "a.pdf")
        # what happens alone is not the subject
        with contextlib.suppress(VeraError, UnicodeError):
            check(home, name)
    assert sum(s.startswith("server") for s in starts(home)) == 1
    assert any(s.startswith("alone") for s in starts(home))


@posix_only
def test_it_gives_up_after_some_crashes(home: Path) -> None:
    with verapdf.kept_open():
        for i in range(5):
            check(home, f"crash{i}.pdf")
        check(home, "a.pdf")
    assert sum(s.startswith("server") for s in starts(home)) == verapdf_server.MAX_CRASHES
    assert starts(home)[-1] == "alone a.pdf"


@posix_only
def test_a_timeout_is_an_error_and_the_next_file_works(home: Path) -> None:
    with verapdf.kept_open():
        check(home, "a.pdf")
        with pytest.raises(VeraError, match="timed out"):
            check(home, "hang.pdf", timeout=0.3)
        assert gone(home)
        check(home, "b.pdf")
    assert starts(home) == ["server a.pdf", "server b.pdf"]


@posix_only
def test_a_new_process_after_many_files(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verapdf_server, "MAX_FILES", 2)
    with verapdf.kept_open():
        for i in range(5):
            check(home, f"{i}.pdf")
    assert starts(home) == ["server 0.pdf", "server 2.pdf", "server 4.pdf"]


@posix_only
def test_cancelling_stops_it(home: Path) -> None:
    cancel.arm()
    timer = threading.Timer(0.5, cancel.cancel)
    began = time.monotonic()
    try:
        with pytest.raises(cancel.Cancelled), verapdf.kept_open():
            check(home, "a.pdf")
            timer.start()
            check(home, "hang.pdf")
    finally:
        timer.join()
        cancel.disarm()
    assert time.monotonic() - began < 15 and gone(home)


@posix_only
def test_a_launcher_is_started_for_each_file(tmp_path: Path) -> None:
    count = tmp_path / "count"
    exe = tmp_path / "verapdf"
    exe.write_text(f"#!/bin/sh\necho x >> '{count}'\n", encoding="utf-8")
    exe.chmod(0o755)
    with verapdf.kept_open():
        for _ in range(2):
            with pytest.raises(VeraError):
                verapdf.validate("a.pdf", launcher=str(exe))
    assert count.read_text().split() == ["x", "x"]

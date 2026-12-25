"""``pdfremedy engine``: the jobs and events of ADR 0012."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, ClassVar

import pikepdf
import pytest
from builders import (
    EN,
    add_page,
    new_pdf,
    paragraph,
    save,
    set_info,
    set_xmp,
    text_ops,
)
from pikepdf import String
from test_review import figure_doc, ids_of

from pdfremedy import answers, cli, engine, verapdf
from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes.answers import STALE

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="fake veraPDF is a shell script")
RUN = [sys.executable, "-c", "from pdfremedy.cli import app; app()", "engine"]


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def english_pdf(path: Path) -> Path:
    pdf = new_pdf()
    add_page(pdf, text_ops(paragraph(EN, 2400)[:40]))
    return save(pdf, path)


def fix_job(*files: tuple[str, Path, Path], **rest: Any) -> dict[str, Any]:
    listed = [{"id": i, "input": str(a), "output": str(b)} for i, a, b in files]
    job = {"protocol": 1, "action": "fix", "files": listed}
    return {**job, "lang": None, "answers": None, "report": None, **rest}


def review_job(page: Path, *files: tuple[str, Path], **rest: Any) -> dict[str, Any]:
    listed = [{"id": i, "input": str(a)} for i, a in files]
    job = {"protocol": 1, "action": "review", "files": listed, "page": str(page)}
    return {**job, "lang": None, "answers": None, **rest}


def start(line: bytes) -> subprocess.Popen[bytes]:
    pipe = subprocess.PIPE
    proc = subprocess.Popen(RUN, stdin=pipe, stdout=pipe, stderr=subprocess.DEVNULL)
    assert proc.stdin is not None
    proc.stdin.write(line)
    proc.stdin.flush()
    return proc


def run(job: dict[str, Any] | bytes) -> tuple[list[dict[str, Any]], int]:
    """The events and the exit code. Standard input stays open until the job is over."""
    line = job if isinstance(job, bytes) else json.dumps(job).encode() + b"\n"
    events: list[dict[str, Any]] = []
    with start(line) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        for raw in proc.stdout:
            assert raw.isascii()
            events.append(json.loads(raw))  # nothing but events may be written
        proc.stdin.close()
        code = proc.wait(timeout=60)
    return events, code


def test_fix_writes_copies_a_report_and_events(tmp_path: Path) -> None:
    one = english_pdf(tmp_path / "ñ.pdf")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    out = tmp_path / "out"
    before = one.read_bytes()
    job = fix_job(
        ("a", one, out / "ñ.pdf"), ("b", bad, out / "bad.pdf"), report=str(out / "report.html")
    )
    events, code = run(job)
    assert code == 0
    assert [e["event"] for e in events] == ["hello", "start", "file", "start", "file", "done"]
    assert events[0]["protocol"] == 1 and events[0]["verapdf"] is None
    assert events[1] == {"event": "start", "id": "a", "index": 1, "total": 2}
    good, failed = events[2], events[4]
    assert good["status"] == "unchecked" and good["changed"] and good["error"] is None
    assert good["failed_before"] is None and good["failed_after"] is None
    assert any("document language to 'en'" in s for s in good["fixed"])
    assert good["needs_answers"] is True  # no title stands out on the page
    assert failed["status"] == "failed" and failed["error"] and not failed["needs_answers"]
    assert events[5] == {"event": "done", "cancelled": False, "report": True}
    assert one.read_bytes() == before
    assert sorted(p.name for p in out.iterdir()) == ["report.html", "ñ.pdf"]
    assert "veraPDF was not found" in (out / "report.html").read_text(encoding="utf-8")


def test_review_then_fix_with_the_answers(tmp_path: Path) -> None:
    src = figure_doc().save(tmp_path / "in.pdf")
    page = tmp_path / "x" / "review.html"
    events, code = run(review_job(page, ("1", src), ("2", tmp_path / "missing.pdf")))
    assert code == 0
    assert [e["event"] for e in events] == ["hello", "start", "file", "start", "file", "done"]
    assert events[2] == {"event": "file", "id": "1", "status": "ok", "error": None, "questions": 1}
    assert events[4]["status"] == "failed" and events[4]["error"]
    assert events[5] == {"event": "done", "cancelled": False, "questions": 1}
    html = page.read_text(encoding="utf-8")
    assert "data-embedded" in html and "Load answers" not in html

    unanswered, _ = run(fix_job(("1", src, tmp_path / "first.pdf")))
    assert unanswered[2]["needs_answers"] is True

    answered = tmp_path / "answers.json"
    figure = {"ids": ids_of(html)[0], "alt": "A red square"}
    entry = {"sha256": answers.sha256_of(src), "name": "in.pdf", "figures": [figure]}
    answered.write_text(json.dumps({"schema_version": 1, "files": [entry]}), encoding="utf-8")
    events, code = run(fix_job(("1", src, tmp_path / "second.pdf"), answers=str(answered)))
    assert code == 0 and events[2]["needs_answers"] is False
    assert "Added your description to a picture." in " ".join(events[2]["fixed"])
    assert "answers_left" not in events[2]


@pytest.mark.parametrize("figures", [[], [{"ids": ["0" * 64], "alt": "Another file's picture"}]])
def test_an_answer_that_is_not_in_the_copy_is_reported(
    tmp_path: Path, figures: list[dict[str, Any]]
) -> None:
    src = tmp_path / "in.pdf"
    with pikepdf.new() as pdf:  # no text, so no language: a title cannot be written
        pdf.add_blank_page()
        pdf.save(src)
    entry = {"sha256": answers.sha256_of(src), "name": "in.pdf", "title": "A title"}
    given = tmp_path / "answers.json"
    files = [{**entry, "figures": figures}]
    given.write_text(json.dumps({"schema_version": 1, "files": files}), encoding="utf-8")
    events, _ = run(fix_job(("1", src, tmp_path / "out.pdf"), answers=str(given)))
    assert events[2]["status"] != "failed" and events[2]["answers_left"] is True


def assert_refused(job: dict[str, Any] | bytes, words: str) -> None:
    """Runs in this process: a refused job starts nothing."""
    line = job if isinstance(job, bytes) else json.dumps(job).encode() + b"\n"
    code, events = run_here(line)
    assert code == 2 and len(events) == 1, events
    assert events[0]["event"] == "error" and words in events[0]["message"], events


def run_here(line: bytes, close_after: float | None = None) -> tuple[int, list[dict[str, Any]]]:
    """``engine.run`` in this process. The job's input stays open, or closes after
    ``close_after`` seconds."""
    job_read, job_write = os.pipe()
    out_read, out_write = os.pipe()
    got: list[bytes] = []

    def drain() -> None:
        while chunk := os.read(out_read, 65536):
            got.append(chunk)

    def feed() -> None:
        os.write(job_write, line[:65536])
        for at in range(65536, len(line), 65536):
            os.write(job_write, line[at : at + 65536])
        if close_after is not None:
            time.sleep(close_after)
            os.close(job_write)

    reader = threading.Thread(target=drain)
    writer = threading.Thread(target=feed, daemon=True)
    reader.start()
    writer.start()
    try:
        code = engine.run(job_read, out_write)
    finally:
        os.close(out_write)
        reader.join(30)
        os.close(out_read)
        if close_after is None:
            os.close(job_write)  # also ends the thread that waits for the end of the input
    return code, [json.loads(x) for x in b"".join(got).splitlines()]


def test_wrong_jobs_give_one_error_and_exit_2(tmp_path: Path) -> None:
    a = english_pdf(tmp_path / "a.pdf")
    b = english_pdf(tmp_path / "b.pdf")
    ok = fix_job(("1", a, tmp_path / "o.pdf"))
    assert_refused(b"{nonsense\n", "not valid JSON")
    assert_refused(b"[]\n", "object")
    assert_refused({**ok, "protocol": 2}, "protocol")
    assert_refused({**ok, "protocol": True}, "protocol")
    assert_refused({**ok, "action": "delete"}, "unknown action")
    assert_refused({**ok, "lang": "not a tag"}, "lang")
    assert_refused({**ok, "files": []}, "at least one")
    assert_refused(fix_job(("1", a, Path("o.pdf"))), "absolute")
    assert_refused(fix_job(("1", a, a)), "over a file it reads")
    assert_refused(fix_job(("1", a, b), ("2", b, tmp_path / "o.pdf")), "over a file it reads")
    assert_refused(fix_job(("1", a, tmp_path / "o.pdf"), ("2", b, tmp_path / "o.pdf")), "twice")
    assert_refused(fix_job(("1", a, tmp_path / "o.pdf"), ("1", b, tmp_path / "p.pdf")), "same id")
    assert_refused({**ok, "report": str(a)}, "over a file it reads")
    assert_refused(review_job(a, ("1", a)), "over a file it reads")
    assert_refused({**ok, "answers": str(tmp_path / "none.json")}, "answers file")
    assert not (tmp_path / "o.pdf").exists()


def test_links_to_the_input_are_refused(tmp_path: Path) -> None:
    a = english_pdf(tmp_path / "a.pdf")
    hard = tmp_path / "hard.pdf"
    os.link(a, hard)
    assert_refused(fix_job(("1", a, hard)), "over a file it reads")
    soft = tmp_path / "soft.pdf"
    try:
        soft.symlink_to(a)
    except OSError:
        return  # Windows without the right to make symbolic links
    assert_refused(fix_job(("1", a, soft)), "over a file it reads")


def test_a_job_line_has_a_size_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "MAX_JOB_BYTES", 100)
    assert_refused(b" " * 200 + b"\n", "larger than")


# cancelling -----------------------------------------------------------------------------


class SleepPass:
    name: ClassVar[str] = "title"  # the engine reads what the title pass leaves
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        time.sleep(120)
        return PassResult()


def test_cancel_stops_a_busy_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_passes", lambda skip: [SleepPass()])  # pyright: ignore
    src = english_pdf(tmp_path / "a.pdf")
    out = tmp_path / "out"
    job = fix_job(("1", src, out / "a.pdf"), report=str(out / "r.html"))
    began = time.monotonic()
    code, events = run_here(json.dumps(job).encode() + b"\n", close_after=4.0)
    assert time.monotonic() - began < 4.0 + 3.0
    assert code == 0 and events[-1] == {"event": "done", "cancelled": True}
    assert [e["event"] for e in events] == ["hello", "start", "done"]
    assert not list(out.glob("*")) and not list(out.glob(".*"))


@posix_only
def test_cancel_kills_verapdf_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # a launcher that starts a child and waits for it, as the real script does with Java
    pid_file = tmp_path / "pid"
    exe = tmp_path / "verapdf"
    exe.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "--version" ]; then echo "veraPDF 9.9.9"; exit 0; fi\n'
        f"sleep 60 & echo $! > {pid_file}\nwait\n"
    )
    exe.chmod(0o755)
    monkeypatch.setenv(verapdf.ENV_VAR, str(exe))
    src = english_pdf(tmp_path / "a.pdf")
    out = tmp_path / "out"
    with start(json.dumps(fix_job(("1", src, out / "a.pdf"))).encode() + b"\n") as proc:
        assert proc.stdin is not None and proc.stdout is not None
        for _ in range(600):
            if pid_file.exists() and pid_file.read_text().strip():
                break
            time.sleep(0.05)
        began = time.monotonic()
        proc.stdin.close()
        events = [json.loads(x) for x in proc.stdout]
        assert proc.wait(timeout=10) == 0
    assert time.monotonic() - began < 3.0
    assert events[-1] == {"event": "done", "cancelled": True}
    assert not list(out.glob("*"))  # no temporary files, and no copy nobody was told about
    time.sleep(0.2)
    status = Path(f"/proc/{pid_file.read_text().strip()}/status")
    if status.parent.parent.exists():  # Linux: gone, or a zombie nobody has collected yet
        assert not status.exists() or "State:\tZ" in status.read_text()


def test_what_is_left_is_said_in_plain_words() -> None:
    from pdfremedy import engine, rules

    told = {"9.9-1": "A rule we have no words for"}
    after = {"5-1": 1, "7.2-42": 3, "7.2-43": 1, "7.21.4.1-1": 2, "9.9-1": 1}
    said = rules.explain(after, told)
    assert len(said) == 3  # both table rules say the same, and 5-1 follows from the others
    assert any("font is not embedded" in line for line in said)
    assert "A rule we have no words for (9.9-1)" in said
    assert len(rules.explain({"5-1": 1}, {})) == 1
    assert rules.explain({}, {}) == []
    for note in ("No language was detected. Use --lang.", "x (use --lang or the lang pass)."):
        assert "--" not in engine._no_options(note)


class DiesAsking:
    """Stands in for AskPass: the child dies while it looks for questions."""

    name: ClassVar[str] = "ask"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        os._exit(9)


def test_a_crash_while_looking_for_questions_does_not_lose_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy import engine

    monkeypatch.setattr(engine, "AskPass", DiesAsking)
    src = english_pdf(tmp_path / "a.pdf")
    dst = tmp_path / "out" / "a.pdf"
    _, events = run_here(json.dumps(fix_job(("1", src, dst))).encode() + b"\n")
    file = next(e for e in events if e["event"] == "file")
    assert file["status"] != "failed" and file["needs_answers"] is True
    assert dst.is_file()


# never over a file the job did not write ----------------------------------------------


NAME_TAKEN = (
    "A file with this name appeared in the folder. Fix it again to save it under another name."
)


def test_an_output_is_not_replaced_unless_the_job_says_so(tmp_path: Path) -> None:
    src = english_pdf(tmp_path / "a.pdf")
    out = tmp_path / "out"
    out.mkdir()
    (out / "a.pdf").write_bytes(b"theirs")
    (out / "r.html").write_bytes(b"their report")
    job = fix_job(("1", src, out / "a.pdf"), report=str(out / "r.html"))
    events, code = run(job)
    file = next(e for e in events if e["event"] == "file")
    assert file["status"] == "failed" and file["name_taken"] is True
    assert file["error"] == NAME_TAKEN
    assert events[-1] == {"event": "done", "cancelled": False, "report": False}
    assert code == 0
    assert (out / "a.pdf").read_bytes() == b"theirs"
    assert (out / "r.html").read_bytes() == b"their report"
    assert sorted(p.name for p in out.iterdir()) == ["a.pdf", "r.html"]


def stamp_of(path: Path) -> dict[str, int]:
    info = path.stat()
    return {"size": info.st_size, "modified_ns": info.st_mtime_ns}


def test_the_copy_the_app_made_is_replaced_unless_it_changed(tmp_path: Path) -> None:
    src = english_pdf(tmp_path / "a.pdf")
    dst = tmp_path / "out" / "a.pdf"
    dst.parent.mkdir()
    dst.write_bytes(b"ours, from before")
    job = fix_job(("1", src, dst), report=str(dst.parent / "r.html"))
    job["files"][0]["replace"] = stamp_of(dst)
    events, _ = run(job)
    assert next(e for e in events if e["event"] == "file")["status"] != "failed"
    assert events[-1]["report"] is True
    assert dst.read_bytes().startswith(b"%PDF")

    dst.write_bytes(b"notes the person added")
    job["report"] = None
    events, _ = run(job)  # the stamp is of the copy before the notes
    file = next(e for e in events if e["event"] == "file")
    assert file["status"] == "failed" and file["name_taken"] is True
    assert dst.read_bytes() == b"notes the person added"
    for wrong in ("yes", True, {"size": 1}, {"size": "1", "modified_ns": 2}):
        job["files"][0]["replace"] = wrong
        assert_refused(job, "replace")


@pytest.mark.parametrize("edited", [False, True])
def test_a_copy_edited_while_the_job_runs_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edited: bool
) -> None:
    from pdfremedy import cancel, isolated

    src = english_pdf(tmp_path / "a.pdf")
    dst = tmp_path / "out" / "a.pdf"
    dst.parent.mkdir()
    dst.write_bytes(b"ours, from before")
    job = fix_job(("1", src, dst))
    job["files"][0]["replace"] = stamp_of(dst)
    ensure = isolated.Worker._ensure

    def meanwhile(self: Any) -> Any:
        if edited:
            dst.write_bytes(b"notes the person added")
        return ensure(self)

    def stop(*args: object) -> Any:
        raise cancel.Cancelled

    monkeypatch.setattr(isolated.Worker, "_ensure", meanwhile)
    monkeypatch.setattr(cli, "_verify", stop)
    _, events = run_here(json.dumps(job).encode() + b"\n")
    if edited:
        assert next(e for e in events if e["event"] == "file")["name_taken"] is True
        assert dst.read_bytes() == b"notes the person added"
    else:  # cancelled after the copy was replaced: the new one is complete and stays
        assert events[-1] == {"event": "done", "cancelled": True}
        assert dst.read_bytes().startswith(b"%PDF")


def test_a_file_that_takes_the_name_during_the_declaration_is_not_ours(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dst = tmp_path / "out" / "a.pdf"

    def intrude(result: Any, v: Any, target: Path, run: Any, still_ours: Any) -> Any:
        other = target.with_name("other")
        other.write_bytes(b"theirs")
        other.replace(target)
        return result, v  # what _declare gives when it wrote nothing

    monkeypatch.setattr(cli, "_declare", intrude)
    src = english_pdf(tmp_path / "a.pdf")
    _, events = run_here(json.dumps(fix_job(("1", src, dst))).encode() + b"\n")
    file = next(e for e in events if e["event"] == "file")
    assert file["status"] == "failed" and file["name_taken"] is True
    assert dst.read_bytes() == b"theirs"


@pytest.mark.parametrize("hard_links", [True, False])
def test_publishing_a_new_file_never_clobbers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, hard_links: bool
) -> None:
    from pdfremedy import isolated

    def no_links(*args: object) -> None:
        raise PermissionError("no hard links here")

    if not hard_links:
        monkeypatch.setattr(os, "link", no_links)
    tmp, dst = tmp_path / "tmp", tmp_path / "dst"
    tmp.write_text("new")
    isolated.publish_new(tmp, dst)
    assert dst.read_text() == "new" and not tmp.exists() and dst.stat().st_nlink == 1
    tmp.write_text("newer")
    with pytest.raises(isolated.NameTaken):
        isolated.publish_new(tmp, dst)
    assert dst.read_text() == "new"


class Intrudes:
    """A veraPDF stand-in during whose run someone else's file takes the output's name."""

    def __init__(self, dst: Path, then: BaseException | None = None) -> None:
        self.dst, self.then = dst, then

    def __call__(self, file: Path, target: Path, changed: bool) -> Any:
        from pdfremedy import report

        other = self.dst.with_name("other")
        other.write_bytes(b"theirs")
        other.replace(self.dst)
        if self.then is not None:
            raise self.then
        return report.Verification(False)


@pytest.mark.parametrize("cancelled", [False, True])
def test_a_file_that_takes_the_name_during_the_job_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cancelled: bool
) -> None:
    from pdfremedy import cancel

    dst = tmp_path / "out" / "a.pdf"
    then = cancel.Cancelled() if cancelled else None
    monkeypatch.setattr(cli, "_verify", Intrudes(dst, then))
    src = english_pdf(tmp_path / "a.pdf")
    _, events = run_here(json.dumps(fix_job(("1", src, dst))).encode() + b"\n")
    assert dst.read_bytes() == b"theirs"
    if not cancelled:
        file = next(e for e in events if e["event"] == "file")
        assert file["status"] == "failed" and file["error"] == NAME_TAKEN


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_names_differ_as_the_file_system_and_the_app_see_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, platform: str
) -> None:
    from pdfremedy import engine

    monkeypatch.setattr(engine.sys, "platform", platform)
    name = engine._identity
    assert not name(tmp_path / "Stra\u00dfe.pdf") & name(tmp_path / "Strasse.pdf")
    assert name(tmp_path / "A.pdf") & name(tmp_path / "a.pdf")
    assert name(tmp_path / "\u00e9.pdf") & name(tmp_path / "e\u0301.pdf")


# reading orders through the engine -----------------------------------------------------


def backwards_pdf(path: Path) -> Path:
    """Untagged English with a title, the lower paragraph drawn first: only a person can say
    in what order it reads."""
    pdf = new_pdf()
    lines = paragraph(EN, 2400)
    add_page(pdf, text_ops(lines[4:8], top=400) + "\n" + text_ops(lines[:4], top=700))
    pdf.Root.Lang = String("en")
    set_info(pdf, "Annual Report on Transport")
    set_xmp(pdf, dc__title="Annual Report on Transport")
    return save(pdf, path)


def test_an_order_question_goes_through_review_and_fix(tmp_path: Path) -> None:
    src = backwards_pdf(tmp_path / "in.pdf")
    events, _ = run(fix_job(("a", src, tmp_path / "1.pdf")))
    (first,) = [e for e in events if e["event"] == "file"]
    assert first["needs_answers"] is True
    text = " ".join(first["left"])
    assert "reading order" in text and "`" not in text and "--" not in text, text

    page = tmp_path / "review.html"
    events, _ = run(review_job(page, ("a", src)))
    assert events[-1]["questions"] == 1
    html = page.read_text(encoding="utf-8")
    ident = html.split('data-type="order" data-page="1" data-id="')[1][:64]
    given = tmp_path / "answers.json"
    order = {"page": 1, "id": ident, "order": [2, 1]}
    entry = {"sha256": answers.sha256_of(src), "name": src.name, "orders": [order]}
    given.write_text(json.dumps({"schema_version": 1, "files": [entry]}))

    out = tmp_path / "2.pdf"
    events, _ = run(fix_job(("a", src, out), answers=str(given)))
    (second,) = [e for e in events if e["event"] == "file"]
    assert second["needs_answers"] is False and second["changed"], second
    with pikepdf.open(out) as pdf:
        assert "/StructTreeRoot" in pdf.Root

    # the form of the second round still holds the earlier order
    events, _ = run(review_job(page, ("a", src), answers=str(given)))
    assert 'class="confirm" checked' in page.read_text(encoding="utf-8")

    entry["orders"] = [{**order, "id": "0" * 64}]
    given.write_text(json.dumps({"schema_version": 1, "files": [entry]}))
    events, _ = run(fix_job(("a", src, tmp_path / "3.pdf"), answers=str(given)))
    (stale,) = [e for e in events if e["event"] == "file"]
    text = " ".join(stale["left"])
    assert stale["needs_answers"] is True
    assert "answers.json" not in text and "`" not in text and "--" not in text, text


def test_no_note_shown_in_the_app_names_a_terminal_option() -> None:
    notes = [
        STALE,
        "A title needs a valid /Lang first; use --lang.",
        "The reading order in answers.json does not match this page as it is now; it was not "
        "applied. Run review again.",
        "A person can settle the reading order of 2 page(s): run `pdfremedy review`, confirm "
        "every one of them, then fix with --answers.",
        "Run `pdfremedy review` on the original with --answers to describe them.",
    ]
    for note in notes:
        shown = engine._no_options(note)
        assert not any(w in shown for w in ("--", "`", "answers.json", "review")), shown

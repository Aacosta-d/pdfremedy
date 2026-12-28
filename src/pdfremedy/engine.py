"""``pdfremedy engine``: one job from the desktop app (docs/decisions/0012-desktop-app.md).

The job is one line of JSON on standard input. The answer is one JSON object per line on
standard output, and nothing else is ever written there. Closing standard input cancels the job.
The work on each file is done by the same functions as ``fix`` and ``review`` (cli.py).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
import threading
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, cast

import pikepdf

from pdfremedy import (
    __version__,
    answers,
    cancel,
    cli,
    folder,
    html_report,
    isolated,
    report,
    review_html,
    rules,
    verapdf,
)
from pdfremedy.core.model import Context, FileAnswers, Note, Pass, PassResult
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.fixes.answers import STALE, AnswersPass, Outcome
from pdfremedy.fixes.lang import is_valid_lang
from pdfremedy.fixes.pdfua_id import PdfUaIdPass
from pdfremedy.fixes.where import WherePass
from pdfremedy.questions import CollectPass, Questions

PROTOCOL = 1
MAX_JOB_BYTES = 16 * 1024 * 1024
MAX_LISTED = 50  # sentences in "fixed" and in "left"
EXIT_DONE, EXIT_JOB_ERROR = 0, 2
_MAX_PAGES, _MAX_MB = 5000, 100.0  # the defaults of fix and review


class JobError(Exception):
    """The job cannot be run."""


@dataclass(frozen=True)
class JobFile:
    id: str
    input: Path
    output: Path | None = None
    replace: isolated.Stamp | None = None
    """The copy the app wrote at ``output`` before: it may be replaced if it still fits."""


@dataclass(frozen=True)
class Job:
    action: str
    files: tuple[JobFile, ...]
    lang: str | None
    answers: answers.Answers | None
    report: Path | None = None
    page: Path | None = None


class AskPass:
    """Says whether something is left that a person can answer in the form. Changes nothing.
    It runs last and uses what ``review`` uses to collect its questions, without pictures."""

    name: ClassVar[str] = "ask"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        quiet = replace(ctx, options=replace(ctx.options, pictures=False))
        try:
            return PassResult(data=CollectPass().apply(pdf, quiet).data)
        except Exception:  # a hint for the screen must not fail a file that was fixed
            return PassResult()


# the job ------------------------------------------------------------------------------


def _path(value: object, what: str) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise JobError(f"{what} must be a path")
    path = Path(value)
    if not path.is_absolute():
        raise JobError(f"{what} must be an absolute path")
    return path


def _identity(path: Path) -> set[object]:
    """Two paths name the same file if these sets meet: the resolved path (symbolic links) and
    the device and inode (hard links)."""
    try:
        text = str(path.resolve())
    except (OSError, RuntimeError, ValueError):
        raise JobError("a path cannot be resolved") from None
    if sys.platform in ("win32", "darwin"):  # their file systems ignore case by default
        text = unicodedata.normalize("NFC", text).lower()
    found: set[object] = {text}
    with contextlib.suppress(OSError):
        info = path.stat()
        if info.st_ino:
            found.add((info.st_dev, info.st_ino))
    return found


def _stamp(value: object) -> isolated.Stamp | None:
    if value is None:
        return None
    data = cast("dict[str, object]", value) if isinstance(value, dict) else {}
    size, modified = data.get("size"), data.get("modified_ns")
    if type(size) is not int or type(modified) is not int:
        raise JobError("replace must be null or have a size and a modified_ns")
    return isolated.Stamp(size, modified)


def _files(value: object, action: str) -> tuple[JobFile, ...]:
    if not isinstance(value, list) or not value:
        raise JobError("files must be a list with at least one file")
    files: list[JobFile] = []
    ids: set[str] = set()
    for item in cast("list[object]", value):
        if not isinstance(item, dict):
            raise JobError("each file must be an object")
        entry = cast("dict[str, object]", item)
        ident = entry.get("id")
        if not isinstance(ident, str) or not ident:
            raise JobError("each file needs an id")
        if ident in ids:
            raise JobError("two files have the same id")
        ids.add(ident)
        output = _path(entry.get("output"), "output") if action == "fix" else None
        earlier = _stamp(entry.get("replace"))
        files.append(JobFile(ident, _path(entry.get("input"), "input"), output, earlier))
    return tuple(files)


def parse(line: bytes) -> Job:
    """Read and check the job line. Raises :class:`JobError`."""
    try:
        value: object = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        raise JobError("the job is not valid JSON") from None
    if not isinstance(value, dict):
        raise JobError("the job must be a JSON object")
    data = cast("dict[str, Any]", value)
    if type(data.get("protocol")) is not int or data["protocol"] != PROTOCOL:
        raise JobError(f"unknown protocol; this engine speaks protocol {PROTOCOL}")
    action = data.get("action")
    if action not in ("fix", "review"):
        raise JobError("unknown action")
    lang = data.get("lang")
    if lang is not None and not (isinstance(lang, str) and is_valid_lang(lang)):
        raise JobError("lang is not a valid BCP 47 language tag")
    files = _files(data.get("files"), action)
    answers_path = None if data.get("answers") is None else _path(data["answers"], "answers")
    report_path = page = None
    if action == "fix":
        if data.get("report") is not None:
            report_path = _path(data["report"], "report")
    else:
        page = _path(data.get("page"), "page")

    # nothing this job writes may be a file it reads, and nothing may be written twice
    read: set[object] = set()
    for f in files:
        read |= _identity(f.input)
    if answers_path is not None:
        read |= _identity(answers_path)
    written: set[object] = set()
    for target in [*(f.output for f in files), report_path, page]:
        if target is None:
            continue
        found = _identity(target)
        if found & read:
            raise JobError("the job would write over a file it reads")
        if found & written:
            raise JobError("the job would write the same file twice")
        if target.is_dir():
            raise JobError("a path the job would write is a folder")
        written |= found

    answered = None
    if answers_path is not None:
        try:
            answered = answers.load(answers_path)
        except answers.AnswersError as e:
            raise JobError(str(e)) from None
    return Job(action, files, lang, answered, report_path, page)


# input and output ---------------------------------------------------------------------


def _read_line(fd: int) -> bytes:
    """The job line. Read from the descriptor itself, so that the thread that later waits for
    the end of the input holds no lock of ``sys.stdin``."""
    parts: list[bytes] = []
    size = 0
    while True:
        chunk = os.read(fd, 65536)
        if not chunk:
            raise JobError("the job line is not complete")
        end = chunk.find(b"\n")
        parts.append(chunk if end < 0 else chunk[:end])
        size += len(parts[-1])
        if size > MAX_JOB_BYTES:
            raise JobError(f"the job line is larger than {MAX_JOB_BYTES >> 20} MB")
        if end >= 0:
            return b"".join(parts)


def _wait_for_end(fd: int) -> None:
    with contextlib.suppress(OSError):
        while os.read(fd, 65536):
            pass
    cancel.cancel()


class _Events:
    def __init__(self, fd: int) -> None:
        self._fd = fd

    def send(self, event: str, **fields: object) -> None:
        line = json.dumps({"event": event, **fields}) + "\n"  # ensure_ascii: ASCII only
        data = line.encode("ascii")
        try:
            while data:
                data = data[os.write(self._fd, data) :]
        except OSError:  # the app is gone
            cancel.cancel()


# the work -----------------------------------------------------------------------------


def _names(files: Sequence[JobFile]) -> list[str]:
    """What each file is called in the report, the form and answers.json: its file name, with
    a number when two files of the job have the same one."""
    out: list[str] = []
    for f in files:
        name, n = f.input.name, 1
        while name in out:
            n += 1
            name = f"{f.input.stem} ({n}){f.input.suffix}"
        out.append(name)
    return out


def _common_folder(paths: Sequence[Path]) -> str:
    try:
        return os.path.commonpath([str(p.parent) for p in paths])
    except ValueError:  # different drives
        return "several folders"


def _capped(sentences: list[str]) -> list[str]:
    if len(sentences) <= MAX_LISTED:
        return sentences
    return [*sentences[: MAX_LISTED - 1], f"and {len(sentences) - MAX_LISTED + 1} more."]


def _sentences(notes: Sequence[Note]) -> list[str]:
    return [f"{where}: {text}" if where else text for where, text in html_report.grouped(notes)]


# The notes are written for the terminal; in the app the language is a field and the answers
# come from its form.
_APP_WORDS = (
    ("(use --lang or the lang pass)", "(choose the document language)"),
    ("Use --lang.", "Choose the document language."),
    ("use --lang.", "choose the document language."),
    (
        "run `pdfremedy review`, confirm every one of them, then fix with --answers.",
        "answer its questions and confirm every one of them.",
    ),
    (
        "Run `pdfremedy review` on the original with --answers to describe them.",
        "Answer the questions to describe them.",
    ),
    (
        "tag-basic did not plan this file (it is already tagged, has no language, or the pass "
        "was skipped).",
        "the file is already tagged or has no language.",
    ),
    (
        STALE,
        "These answers do not match the file as it is now; nothing from them was applied. "
        "Answer the questions again.",
    ),
    ("Run review again.", "Answer the questions again."),
    ("in answers.json", "you gave"),
)


def _no_options(line: str) -> str:
    for terminal, app in _APP_WORDS:
        line = line.replace(terminal, app)
    return line


def _left(o: folder.FileOutcome) -> list[str]:
    if o.result is None:
        return []
    v = o.verification
    left = [
        _no_options(line)
        for line in _sentences([n for r in o.result.results.values() for n in r.pending])
    ]
    extra: list[str] = []
    if v.worse:
        extra.append(html_report.WORSE)
    if v.error is not None:
        extra.append(f"veraPDF could not check this file: {report.clean(v.error, 300)}")
    elif v.after is not None:
        found = rules.explain(v.after.rules, v.after.descriptions, v.after.places)
        extra += [report.clean(line, 300) for line in found]
    warning = html_report.title_warning(o.result.results)
    if warning is not None:
        extra.append(warning)
    return _capped([*extra, *left])


def _status(o: folder.FileOutcome) -> str:
    if o.result is None:
        return "failed"
    if o.verification.after is None or o.verification.error is not None:
        return "unchecked"
    if html_report.status_of(o) is html_report.PASSES:
        return "passes"
    return "improved" if o.changed else "unchanged"


def _needs_answers(o: folder.FileOutcome) -> bool:
    """True if ``review`` would ask something about this file."""
    if o.result is None:
        return False
    results = o.result.results
    if results["title"].pending or html_report.title_warning(results) is not None:
        return True
    if AskPass.name not in results:  # not known: the form will tell
        return True
    asked = results[AskPass.name].data
    if not isinstance(asked, Questions):
        return False
    # a file tagged in this run has the order it was given; its questions are not open
    tags = results.get("tag-basic")
    orders = bool(asked.orders) and (tags is None or not tags.changed)
    about_fields = bool(asked.fields) or bool(asked.places)
    return orders or not asked.has_lang or bool(asked.figures) or about_fields


def _answers_left(o: folder.FileOutcome, found: FileAnswers | None) -> bool:
    """True if the person answered something that is not in the copy."""
    if o.result is None or found is None:
        return False
    applied = o.result.results.get(AnswersPass.name)
    return not (
        applied is not None and isinstance(applied.data, Outcome) and applied.data.all_applied
    )


class _TwoTries(isolated.Worker):
    """A worker with :class:`AskPass`. If the child is stopped, the file is tried once more
    without it: looking for questions must not cost anyone a file that can be fixed."""

    def __init__(self, passes: Sequence[Pass]) -> None:
        super().__init__([*passes, AskPass()])
        self._plain = isolated.Worker(passes)

    def run(self, *args: Any, **kwargs: Any) -> PipelineResult:
        try:
            return super().run(*args, **kwargs)
        except (isolated.WorkerStopped, isolated.TimedOut, MemoryError):
            return self._plain.run(*args, **kwargs)

    def __exit__(self, *exc: object) -> None:
        try:
            self._plain.stop()
        finally:
            super().__exit__(*exc)


def _fix(job: Job, events: _Events) -> None:
    limits, timeout = cli._limits(_MAX_PAGES, _MAX_MB), isolated.AUTO
    passes = cli._passes([])
    if job.answers is not None:
        passes.append(AnswersPass())
    names = _names(job.files)
    shas: dict[str, str | None] = {}
    outcomes: list[folder.FileOutcome] = []
    with (
        verapdf.kept_open(),
        _TwoTries(passes) as worker,
        isolated.Worker([PdfUaIdPass()]) as declarer,
        isolated.Worker([WherePass()]) as finder,
    ):
        for index, (f, name) in enumerate(zip(job.files, names, strict=True), 1):
            cancel.check()
            events.send("start", id=f.id, index=index, total=len(job.files))
            assert f.output is not None  # noqa: S101  (parse checked it)
            found = None
            if job.answers is not None:
                try:
                    shas[name] = cli._sha(f.input, limits)
                except OSError:
                    shas[name] = None  # the file is reported when it is processed
                found = job.answers.for_file(shas[name], name)
            o = cli._fix_one(
                f.input,
                f.output,
                f.output.parent,
                name,
                worker,
                job.lang,
                found,
                limits,
                timeout,
                True,
                declarer,
                finder,
                clobber=False,
                earlier=f.replace,
            )
            outcomes.append(o)
            v = o.verification
            changes = [] if o.result is None else o.result.results.values()
            events.send(
                "file",
                id=f.id,
                status=_status(o),
                changed=o.changed,
                error=None if o.error is None else report.clean(o.error, 400),
                failed_before=None if v.before is None else len(v.before.rules),
                failed_after=None if v.after is None else len(v.after.rules),
                fixed=_capped(_sentences([n for r in changes for n in r.changes])),
                left=_left(o),
                needs_answers=_needs_answers(o),
                **({"answers_left": True} if _answers_left(o, found) else {}),
                **({"name_taken": True} if o.error == cli.NAME_TAKEN else {}),
            )
    cancel.check()
    written = False
    if job.report is not None:
        mode, version = cli._vera_mode(outcomes, True)
        unused: list[str] = []
        if job.answers is not None:
            unused = job.answers.unused((s for s in shas.values() if s), names)
        outputs = [f.output for f in job.files if f.output is not None]
        info = html_report.RunInfo(
            _common_folder([f.input for f in job.files]),
            _common_folder(outputs),
            mode,
            version,
            datetime.now(),
            tuple(unused),
        )
        job.report.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(isolated.NameTaken):  # someone else's file stays
            cli._write_report(job.report, html_report.render(outcomes, info), clobber=False)
            written = True
    events.send("done", cancelled=False, report=written)


def _review(job: Job, events: _Events) -> None:
    limits, timeout = cli._limits(_MAX_PAGES, _MAX_MB), isolated.AUTO
    assert job.page is not None  # noqa: S101  (parse checked it)
    files: list[review_html.ReviewFile] = []
    seen: dict[str, str] = {}
    left = review_html.MAX_HTML_IMAGE_BYTES
    with isolated.Worker([*cli._passes([]), CollectPass()]) as worker:
        for index, (f, name) in enumerate(zip(job.files, _names(job.files), strict=True), 1):
            cancel.check()
            events.send("start", id=f.id, index=index, total=len(job.files))
            try:
                made = cli._review_entry(
                    f.input, name, name, job.answers, seen, worker, job.lang, limits, timeout
                )
            except Exception as e:
                made = review_html.ReviewFile(name, error=cli._classify(e, Path(name))[0])
            made.orders, left = review_html.within_budget_orders(made.orders, left)
            made.figures, left = review_html.within_budget(made.figures, left)
            made.fields, left = review_html.within_budget_fields(made.fields, left)
            made.places, left = review_html.within_budget_fields(made.places, left)
            files.append(made)
            events.send(
                "file",
                id=f.id,
                status="ok" if made.error is None else "failed",
                error=None if made.error is None else report.clean(made.error, 400),
                questions=made.questions,
            )
    cancel.check()
    page = review_html.render(
        files, "", True, lang=job.lang, second=job.answers is not None, embedded=True
    )
    job.page.parent.mkdir(parents=True, exist_ok=True)
    cli._write_report(job.page, page)
    events.send("done", cancelled=False, questions=sum(f.questions for f in files))


def run(job_fd: int, out_fd: int) -> int:
    """Read one job from ``job_fd``, run it and write its events to ``out_fd``."""
    events = _Events(out_fd)
    try:
        job = parse(_read_line(job_fd))
    except (JobError, OSError) as e:
        events.send("error", message=report.clean(e, 400))
        return EXIT_JOB_ERROR
    cancel.arm()
    threading.Thread(target=_wait_for_end, args=(job_fd,), daemon=True).start()
    try:
        exe = verapdf.find()
        version = None if exe is None else verapdf.version(exe)
        events.send("hello", protocol=PROTOCOL, version=__version__, verapdf=version)
        (_fix if job.action == "fix" else _review)(job, events)
    except cancel.Cancelled:
        events.send("done", cancelled=True)
    except Exception as e:
        message = (
            f"cannot write {e.filename}: {e.strerror}."
            if isinstance(e, OSError)
            else f"unexpected {type(e).__name__}."
        )
        events.send("error", message=report.clean(message, 400))
        return EXIT_JOB_ERROR
    finally:
        cancel.disarm()
    return EXIT_DONE


def main() -> int:
    """Take standard input and output for the protocol, then run one job.

    Descriptor 0 becomes the null device and descriptor 1 the error output, so that nothing
    else (a library, a child process) can read the job or write between the events. On Windows
    this also keeps child processes away from a pipe that another thread is reading.
    """
    job_fd, out_fd = os.dup(0), os.dup(1)
    if sys.platform == "win32":
        import msvcrt

        msvcrt.setmode(job_fd, os.O_BINARY)
        msvcrt.setmode(out_fd, os.O_BINARY)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    try:
        os.dup2(2, 1)
    except OSError:  # no error output
        os.dup2(null, 1)
    if null > 2:
        os.close(null)
    return run(job_fd, out_fd)

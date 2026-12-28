"""Command line interface.

Exit codes, the same for every command: 0 nothing left to do or failing, 1 failures or items
for a person remain, 2 the command could not run (bad arguments, unreadable file, output
exists), 3 the file was rejected (signed, locked, over a limit).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import stat
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import NoReturn

import pikepdf
import typer

from pdfremedy import (
    __version__,
    answers,
    cancel,
    declare,
    fixes,
    folder,
    html_report,
    isolated,
    report,
    review_html,
    setup_verapdf,
    verapdf,
    where,
)
from pdfremedy.ahead import Ahead
from pdfremedy.core.guards import Limits, check_size
from pdfremedy.core.model import FileAnswers, Note, Options, Pass, PassResult, Rejected
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.fixes._title import validate_title
from pdfremedy.fixes.answers import AnswersPass, settle
from pdfremedy.fixes.lang import is_valid_lang
from pdfremedy.fixes.pdfua_id import PdfUaIdPass
from pdfremedy.fixes.where import WherePass
from pdfremedy.questions import CollectPass, Questions

app = typer.Typer(add_completion=False, no_args_is_help=True)

EXIT_OK, EXIT_REMAINS, EXIT_ERROR, EXIT_REJECTED = 0, 1, 2, 3

_ANSWERS = typer.Option(
    None, "--answers", help="answers.json saved from the page that review wrote."
)
_JSON = typer.Option(False, "--json", help="Print a JSON report to stdout, nothing else.")
_MAX_PAGES = typer.Option(5000, "--max-pages", help="Reject files with more pages. 0 = no limit.")
_MAX_MB = typer.Option(100.0, "--max-mb", help="Reject files larger than this. 0 = no limit.")
_TIMEOUT = typer.Option(
    "auto",
    "--timeout",
    help="Seconds allowed per file. auto = 120 + 5 per page. 0 = no limit.",
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(__version__)
        raise typer.Exit


@app.callback()
def main(
    version: bool = typer.Option(
        False, "--version", callback=_version_callback, is_eager=True, help="Show version and exit."
    ),
) -> None:
    """Fix PDF/UA-1 failures that need no human judgment."""
    del version
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]


def _fail(message: str, code: int = EXIT_ERROR) -> NoReturn:
    typer.echo(f"pdfremedy: {report.clean(message, 400)}", err=True)
    raise typer.Exit(code)


def _check_input(file: Path) -> None:
    if file.is_dir():
        _fail(f"{file} is a directory. Pass one PDF file; only fix takes a folder.")
    if not file.exists():
        _fail(f"{file} does not exist.")
    if not file.is_file():
        _fail(f"{file} is not a regular file.")
    try:
        with file.open("rb"):
            pass
    except OSError as e:
        _fail(f"cannot read {file}: {e.strerror or e}.")


def _limits(max_pages: int, max_mb: float) -> Limits:
    if not math.isfinite(max_mb):
        _fail("--max-mb must be a finite number.")
    if max_pages < 0 or max_mb < 0:
        _fail("--max-pages and --max-mb cannot be negative.")
    return Limits(
        max_bytes=int(max_mb * 1024 * 1024) if max_mb else None,
        max_pages=max_pages or None,
    )


def _timeout(value: str) -> float | None:
    """The --timeout value: seconds, None for no limit, or ``isolated.AUTO``."""
    if value.strip().lower() == "auto":
        return isolated.AUTO
    try:
        seconds = float(value)
    except ValueError:
        _fail(f"--timeout must be auto or a number of seconds, not {value!r}.")
    if not math.isfinite(seconds) or seconds < 0:
        _fail("--timeout must be auto, 0, or a positive, finite number of seconds.")
    return seconds or None


def _title_option(title: str | None) -> str | None:
    if title is None:
        return None
    try:
        return validate_title(title)
    except ValueError as e:
        _fail(str(e))


def _answers(path: Path | None) -> answers.Answers | None:
    if path is None:
        return None
    try:
        return answers.load(path)
    except answers.AnswersError as e:
        _fail(str(e))


def _sha(file: Path, limits: Limits) -> str | None:
    """The file's SHA-256, or None for a file the pipeline will reject for its size."""
    try:
        check_size(file, limits)
    except Rejected:
        return None
    return answers.sha256_of(file)


def _options(lang: str | None, title: str | None, found: FileAnswers | None) -> Options:
    """The flags, and where there is none, what the answers file says."""
    if found is None:
        return Options(lang=lang, title=title)
    return Options(lang=lang or found.lang, title=title or found.title, answers=found)


def _same_file(a: Path, b: Path) -> bool:
    try:
        if b.exists():
            return a.samefile(b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def _passes(skip: list[str]) -> list[Pass]:
    registry = fixes.REGISTRY
    names = [*registry, declare.NAME]
    unknown = [s for s in skip if s not in names]
    if unknown:
        _fail(f"unknown pass {', '.join(repr(u) for u in unknown)}. Available: {', '.join(names)}.")
    return [make() for name, make in registry.items() if name not in skip]


NAME_TAKEN = (
    "A file with this name appeared in the folder. Fix it again to save it under another name."
)


def _file_id(path: Path) -> tuple[int, int, int, int] | None:
    """Changes when another file takes the name, or the file is written to."""
    try:
        s = path.lstat()
    except OSError:
        return None
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def _classify(e: Exception, file: Path) -> tuple[str, int]:
    """A message and an exit code for an error raised while processing ``file``."""
    if isinstance(e, Rejected):
        return f"file rejected, nothing written: {e}", EXIT_REJECTED
    if isinstance(e, pikepdf.PdfError):
        return (
            f"cannot read {file} as a PDF: {str(e).splitlines()[0] if str(e) else 'invalid'}",
            EXIT_ERROR,
        )
    if isinstance(e, isolated.NameTaken):
        return NAME_TAKEN, EXIT_ERROR
    if isinstance(e, OSError):
        return f"{e.strerror or 'I/O error'}: {e.filename or ''}".strip(), EXIT_ERROR
    if isinstance(e, ValueError):
        return str(e), EXIT_ERROR
    if isinstance(e, isolated.WorkerStopped):
        return f"unexpected: {e}", EXIT_ERROR
    if isinstance(e, isolated.WorkerError):
        return f"unexpected {e.type_name} while processing {file}.", EXIT_ERROR
    return f"unexpected {type(e).__name__} while processing {file}.", EXIT_ERROR


def _run(
    passes: list[Pass],
    file: Path,
    out: Path | None,
    options: Options,
    limits: Limits,
    timeout: float | None,
) -> PipelineResult:
    try:
        return isolated.run_isolated(
            passes,
            file,
            out,
            options=options,
            limits=limits,
            timeout=timeout,
        )
    except Exception as e:
        message, code = _classify(e, file)
        _fail(message, code)


_Checked = tuple[str | None, str | None, verapdf.VeraResult | None, str | None]


def _vera(path: Path) -> _Checked:
    """(launcher, version, result, error)."""
    exe = verapdf.find()
    if exe is None:
        return None, None, None, None
    ver = verapdf.version(exe)
    try:
        return exe, ver, verapdf.validate(path, launcher=exe), None
    except verapdf.VeraError as e:
        return exe, ver, None, str(e)


def _verify(first: Callable[[], _Checked], target: Path, changed: bool) -> report.Verification:
    """Run veraPDF on the output if it changed. ``first`` gives its result for the input."""
    exe, ver, before, err = first()
    if exe is None:
        return report.Verification(False)
    if before is None:
        return report.Verification(True, ver, error=err)
    after: verapdf.VeraResult | None = before
    if changed:
        _, _, after, err = _vera(target)
    return report.Verification(True, ver, before, after, err)


def _declare(
    result: PipelineResult,
    v: report.Verification,
    target: Path,
    run: declare.Run,
    still_ours: Callable[[], bool] = lambda: True,
) -> tuple[PipelineResult, report.Verification]:
    """Add the PDF/UA identifier to ``target`` if nothing else fails and nothing is pending."""
    if v.after is None or v.error is not None:
        return result, v
    if not declare.eligible_results(v.after.rules, result.results):
        return result, v

    def validate(path: Path) -> verapdf.VeraResult | None:
        after = _vera(path)[2]
        return after if still_ours() else None  # never written over someone else's file

    after = declare.declare(target, run, validate)
    if after is None:
        return result, v
    note = PassResult((Note(declare.MESSAGE),))
    results = {**result.results, declare.NAME: note}
    return replace(result, changed=True, results=results), replace(v, after=after)


def _located(
    v: report.Verification,
    file: Path,
    finder: isolated.Worker,
    limits: Limits,
    timeout: float | None,
) -> report.Verification:
    """``v`` with the pages of what still fails in ``file``. ``finder`` runs ``WherePass``."""

    def find(elements: tuple[tuple[int, int], ...]) -> object:
        options = Options(elements=elements)
        got = finder.run(file, None, options=options, limits=limits, timeout=timeout)
        return got.results[WherePass.name].data

    def pages(r: verapdf.VeraResult) -> verapdf.VeraResult:
        return replace(r, places=where.locate(r.places, find))

    if v.after is not None:
        return replace(v, after=pages(v.after))
    return v if v.before is None else replace(v, before=pages(v.before))


def _emit(data: dict[str, object]) -> None:
    typer.echo(json.dumps(data, indent=2))  # ensure_ascii: non-ASCII text is escaped


def _pending(result: PipelineResult) -> bool:
    return any(r.pending for r in result.results.values())


def _remains(result: PipelineResult, v: report.Verification) -> bool:
    return (
        _pending(result)
        or bool(v.worse)
        or v.error is not None
        or (v.after is not None and bool(v.after.rules))
    )


@app.command()
def check(
    file: Path = typer.Argument(..., help="PDF file to inspect. It is never written."),
    lang: str | None = typer.Option(None, "--lang", help="Assume this document language."),
    title: str | None = typer.Option(None, "--title", help="Use this document title."),
    json_out: bool = _JSON,
    max_pages: int = _MAX_PAGES,
    max_mb: float = _MAX_MB,
    timeout: str = _TIMEOUT,
) -> None:
    """Show what fix would change, and which PDF/UA-1 rules fail (needs veraPDF)."""
    _check_input(file)
    limits = _limits(max_pages, max_mb)
    limit = _timeout(timeout)
    if lang is not None and not is_valid_lang(lang):
        _fail(f"--lang {lang!r} is not a valid BCP 47 language tag.")
    result = _run(
        _passes([]), file, None, Options(lang=lang, title=_title_option(title)), limits, limit
    )
    exe, ver, before, err = _vera(file)
    v = report.Verification(exe is not None, ver, before, None, err)
    with isolated.Worker([WherePass()]) as finder:
        v = _located(v, file, finder, limits, limit)
    fixable = {r for make in fixes.REGISTRY.values() for r in make().rules}
    if json_out:
        _emit(
            report.to_json(
                command="check",
                input_path=str(file),
                output_path=None,
                changed=result.changed,
                results=result.results,
                verification=v,
                fixable=fixable,
            )
        )
    else:
        lines = [f"{report.clean(file)}", *report.render_passes(result.results, dry=True)]
        lines += report.render_check_rules(v, fixable)
        if exe is not None and before is not None and not before.rules:
            lines.append(
                "veraPDF finds no failed checks: this passes the automated PDF/UA-1 checks."
            )
        lines.append(report.FOOTER)
        typer.echo("\n".join(lines))
    failing = before is not None and bool(before.rules)
    err_vera = err is not None
    raise typer.Exit(
        EXIT_REMAINS if result.changed or _pending(result) or failing or err_vera else EXIT_OK
    )


@app.command()
def fix(
    file: Path = typer.Argument(
        ..., help="PDF file or folder of PDFs to fix. Nothing in it is modified."
    ),
    output: Path | None = typer.Option(
        None, "-o", "--output", help="Where to write the result: a file, or a folder for a folder."
    ),
    lang: str | None = typer.Option(None, "--lang", help="Document language, e.g. en or es-MX."),
    title: str | None = typer.Option(None, "--title", help="Document title (max 200 characters)."),
    skip: list[str] = typer.Option([], "--skip", help="Pass to skip. Can be repeated."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the changes; write nothing."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing output file."),
    no_verify: bool = typer.Option(False, "--no-verify", help="Do not run veraPDF on the result."),
    recursive: bool = typer.Option(False, "--recursive", help="Folder: include subfolders."),
    report_path: Path | None = typer.Option(
        None, "--report", help="Folder: where to write the HTML report."
    ),
    answers_path: Path | None = _ANSWERS,
    json_out: bool = _JSON,
    max_pages: int = _MAX_PAGES,
    max_mb: float = _MAX_MB,
    timeout: str = _TIMEOUT,
) -> None:
    """Fix what needs no human judgment and write a new file, or a folder of them."""
    passes = _passes(skip)
    answered = _answers(answers_path)
    if answered is not None:
        passes.append(AnswersPass())
    # a skipped pass cannot say what it would have left for a person
    declaring = not skip and not no_verify
    if file.is_dir():
        if title is not None:
            _fail("--title cannot be used with a folder.")
        if dry_run:
            _fail("--dry-run cannot be used with a folder.")
        _fix_folder(
            file,
            output,
            passes=passes,
            lang=lang,
            force=force,
            no_verify=no_verify,
            declaring=declaring,
            recursive=recursive,
            report_path=report_path,
            json_out=json_out,
            answered=answered,
            limits=_limits(max_pages, max_mb),
            timeout=_timeout(timeout),
        )
    if recursive or report_path is not None:
        _fail("--recursive and --report only work when the input is a folder.")
    _check_input(file)
    limits = _limits(max_pages, max_mb)
    limit = _timeout(timeout)
    if lang is not None and not is_valid_lang(lang):
        _fail(f"--lang {lang!r} is not a valid BCP 47 language tag.")
    if output is None and not dry_run:
        _fail("-o OUTPUT is required unless --dry-run is given.")
    if output is not None:
        if _same_file(file, output):
            _fail("the output is the same file as the input; choose another path.")
        if output.is_dir():
            _fail(f"{output} is a directory.")
        if not output.parent.is_dir():
            _fail(f"the folder {output.parent} does not exist.")
        if answers_path is not None and _same_file(answers_path, output):
            _fail("the output is the answers file; choose another path.")
        if output.exists() and not force and not dry_run:
            _fail(f"{output} exists. Use --force to overwrite it.")
    target = None if dry_run else output
    found = None
    if answered is not None:
        try:
            found = answered.for_file(_sha(file, limits), None)
        except OSError as e:
            _fail(f"cannot read {file}: {e.strerror or e}.")
    options = _options(lang, _title_option(title), found)
    v = report.Verification(False)
    if target is None or no_verify:
        result = settle(_run(passes, file, target, options, limits, limit))
    else:
        with (
            verapdf.kept_open(),
            isolated.Worker([PdfUaIdPass()]) as declarer,
            isolated.Worker([WherePass()]) as finder,
        ):
            with Ahead(lambda: _vera(file)) as first:
                result = settle(_run(passes, file, target, options, limits, limit))
                v = _verify(first.result, target, result.changed)
            # inside the Worker a SIGTERM raises, so the undeclared copy is removed
            if declaring:

                def run(src: Path, dst: Path) -> PipelineResult:
                    return declarer.run(src, dst, options=Options(), limits=limits, timeout=limit)

                result, v = _declare(result, v, target, run)
            v = _located(v, target, finder, limits, limit)

    if json_out:
        _emit(
            report.to_json(
                command="fix",
                input_path=str(file),
                output_path=None if target is None else str(target),
                changed=result.changed,
                results=result.results,
                verification=v,
            )
        )
    else:
        lines = [f"{report.clean(file)}", *report.render_passes(result.results, dry=dry_run)]
        if target is not None:
            lines.append(
                f"Wrote {report.clean(target)}."
                if result.changed
                else f"No changes. {report.clean(target)} is a byte-for-byte copy of the input."
            )
            if not no_verify:
                lines += report.render_verification(v)
        passed = v.after is not None and not v.after.rules and not v.worse and not _pending(result)
        if passed:
            lines.append(
                "veraPDF finds no failed checks: this passes the automated PDF/UA-1 checks."
            )
        lines.append(report.FOOTER)
        typer.echo("\n".join(lines))
        if v.worse:
            typer.echo(
                "pdfremedy: WARNING: the fix made some rules worse. Check the output before use.",
                err=True,
            )
    raise typer.Exit(EXIT_REMAINS if _remains(result, v) else EXIT_OK)


def _unsafe_destination(out_dir: Path, dst: Path) -> str | None:
    """Why ``dst`` must not be written, or None. It has to stay inside ``out_dir`` and no
    folder between the two may be a symbolic link."""
    root = out_dir.resolve()
    try:
        parent = dst.parent.resolve()
    except (OSError, RuntimeError):
        return "its folder cannot be resolved"
    if parent != root and not parent.is_relative_to(root):
        return "it would be written outside the output folder"
    try:
        rel_parent = dst.parent.relative_to(out_dir)
    except ValueError:
        return "it would be written outside the output folder"
    here = out_dir
    for part in rel_parent.parts:
        here = here / part
        if here.is_symlink():
            return f"{here.name} in the output folder is a symbolic link"
    return None


def _fix_one(
    src: Path,
    dst: Path,
    out_dir: Path,
    rel: str,
    worker: isolated.Worker,
    lang: str | None,
    found: FileAnswers | None,
    limits: Limits,
    timeout: float | None,
    verify: bool,
    declarer: isolated.Worker | None,
    finder: isolated.Worker,
    *,
    clobber: bool = True,
    earlier: isolated.Stamp | None = None,
) -> folder.FileOutcome:
    """Fix one file of a folder. An error is recorded, not raised. Without ``clobber`` no
    file that this call did not write is replaced or removed, except an unchanged ``earlier``
    copy, which is replaced."""
    why = _unsafe_destination(out_dir, dst)
    if why is not None:
        return folder.FileOutcome(rel, EXIT_ERROR, error=f"not written, {why}.")
    with Ahead(lambda: _vera(src), wanted=verify) as first:
        made: list[Path] = []
        try:
            missing = dst.parent
            while not missing.exists() and missing != out_dir:
                made.append(missing)
                missing = missing.parent
            dst.parent.mkdir(parents=True, exist_ok=True)
            options = _options(lang, None, found)
            new = not os.path.lexists(dst)
            result = settle(
                worker.run(
                    src,
                    dst,
                    options=options,
                    limits=limits,
                    timeout=timeout,
                    clobber=clobber,
                    earlier=earlier,
                )
            )
        except BaseException as e:
            for d in made:  # deepest first; leave no empty folders behind
                with contextlib.suppress(OSError):
                    d.rmdir()
            if not isinstance(e, Exception):
                raise
            message, code = _classify(e, Path(rel))
            return folder.FileOutcome(rel, code, error=message)
        mine = None if clobber else _file_id(dst)

        def still_ours() -> bool:
            return mine is None or _file_id(dst) == mine

        try:
            v = _verify(first.result, dst, result.changed) if verify else report.Verification(False)
            if not still_ours():
                return folder.FileOutcome(rel, EXIT_ERROR, error=NAME_TAKEN)
            if declarer is not None:

                def run(a: Path, b: Path) -> PipelineResult:
                    return declarer.run(a, b, options=Options(), limits=limits, timeout=timeout)

                result, v = _declare(result, v, dst, run, still_ours)
                # once declared, the file is a new one, written while the old one was still ours
                if declare.NAME not in result.results and not still_ours():
                    return folder.FileOutcome(rel, EXIT_ERROR, error=NAME_TAKEN)
            v = _located(v, dst, finder, limits, timeout)
        except cancel.Cancelled:
            # a new copy that nobody will be told about does not stay; one that replaced an
            # earlier copy does, and it is complete
            if new and mine is not None and still_ours():
                with contextlib.suppress(OSError):
                    dst.unlink()
            raise
        code = EXIT_REMAINS if _remains(result, v) else EXIT_OK
        return folder.FileOutcome(rel, code, result, v)


def _write_report(page: Path, text: str, clobber: bool = True) -> None:
    """Write the report to a temp file next to ``page`` and move it into place, so a symbolic
    link at ``page`` is replaced, not followed. Without ``clobber`` anything at ``page`` stays
    and :class:`isolated.NameTaken` is raised."""
    fd, name = tempfile.mkstemp(dir=page.parent, prefix=".pdfremedy-", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        if os.name == "posix":
            umask = os.umask(0)
            os.umask(umask)
            tmp.chmod(stat.S_IMODE(0o666 & ~umask))
        if clobber:
            tmp.replace(page)
        else:
            isolated.publish_new(tmp, page)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _vera_mode(
    outcomes: list[folder.FileOutcome], verify: bool
) -> tuple[html_report.VeraMode, str | None]:
    """What the report says about veraPDF, and its version."""
    if not verify:
        return "off", None
    checked = [o for o in outcomes if o.verification.after is not None]
    version = next((o.verification.version for o in checked), None)
    if checked:
        return "ran", version
    return ("none" if verapdf.find() is not None else "missing"), version


def _check_folders(src: Path, output: Path | None) -> Path:
    if output is None:
        _fail("-o OUTPUT_FOLDER is required when the input is a folder.")
    a, b = src.resolve(), output.resolve()
    if a == b or b.is_relative_to(a):
        _fail("the output folder cannot be the input folder or inside it.")
    if a.is_relative_to(b):
        _fail("the input folder cannot be inside the output folder.")
    if output.exists() and not output.is_dir():
        _fail(f"{output} exists and is not a folder.")
    if not output.exists() and not output.parent.is_dir():
        _fail(f"the folder {output.parent} does not exist.")
    return output


def _fix_folder(
    src: Path,
    output: Path | None,
    *,
    passes: list[Pass],
    lang: str | None,
    force: bool,
    no_verify: bool,
    declaring: bool,
    recursive: bool,
    report_path: Path | None,
    json_out: bool,
    answered: answers.Answers | None,
    limits: Limits,
    timeout: float | None,
) -> NoReturn:
    if lang is not None and not is_valid_lang(lang):
        _fail(f"--lang {lang!r} is not a valid BCP 47 language tag.")
    out_dir = _check_folders(src, output)
    names, skipped = folder.find_pdfs(src, recursive)
    if not names:
        where = "or its subfolders" if recursive else "(use --recursive to include subfolders)"
        _fail(f"no PDF files found in {src} {where}.")
    taken = [n for n in names if (out_dir / n).exists() or (out_dir / n).is_symlink()]
    if taken and not force:
        _fail(
            f"{len(taken)} output file(s) already exist, for example {out_dir / taken[0]}. "
            "Use --force to overwrite them."
        )
    if any((out_dir / n).is_dir() for n in taken):
        _fail("an output path is a folder where a PDF should go.")
    page = report_path or out_dir / "pdfremedy-report.html"
    if page.is_dir():
        _fail(f"{page} is a folder.")
    if not page.parent.is_dir() and report_path is not None:
        _fail(f"the folder {page.parent} does not exist.")
    if page.exists() and not force:
        _fail(f"{page} exists. Use --force to overwrite it.")
    page_r = page.resolve()
    if page_r.is_relative_to(src.resolve()):
        _fail("the report cannot be written inside the input folder.")
    planned = {(src / n).resolve() for n in names} | {(out_dir / n).resolve() for n in names}
    if page_r in planned:
        _fail(f"{page} is one of the PDF files; choose another report path.")
    if report_path is None:
        why = _unsafe_destination(out_dir, page)
        if why is not None:
            _fail(f"cannot write the report, {why}.")
    if skipped:
        typer.echo(f"pdfremedy: skipped {skipped} symbolic link(s).", err=True)

    shas: dict[str, str | None] = {}
    if answered is not None:
        for name in names:
            try:
                shas[name] = _sha(src / name, limits)
            except OSError:
                shas[name] = None  # the file is reported when it is processed

    out_dir.mkdir(exist_ok=True)
    outcomes: list[folder.FileOutcome] = []
    # a Worker starts its child on first use, so this costs nothing until a file is declared
    with (
        verapdf.kept_open(),
        isolated.Worker(passes) as worker,
        isolated.Worker([PdfUaIdPass()]) as declarer,
        isolated.Worker([WherePass()]) as finder,
    ):
        for i, name in enumerate(names, 1):
            o = _fix_one(
                src / name,
                out_dir / name,
                out_dir,
                name,
                worker,
                lang,
                None if answered is None else answered.for_file(shas.get(name), name),
                limits,
                timeout,
                not no_verify,
                declarer if declaring else None,
                finder,
            )
            outcomes.append(o)
            status = html_report.status_of(o).label
            why = f": {report.clean(o.error, 200)}" if o.error else ""
            typer.echo(f"[{i}/{len(names)}] {report.clean(name)}: {status}{why}", err=True)

    mode, version = _vera_mode(outcomes, not no_verify)
    unused: list[str] = []
    if answered is not None:
        unused = answered.unused((s for s in shas.values() if s), names)
    if unused:
        typer.echo(
            f"pdfremedy: {len(unused)} file(s) in the answers file are not here or have changed; "
            "their answers were not applied.",
            err=True,
        )
    info = html_report.RunInfo(str(src), str(out_dir), mode, version, datetime.now(), tuple(unused))
    try:
        _write_report(page, html_report.render(outcomes, info))
    except OSError as e:
        _fail(f"cannot write the report {page}: {e.strerror or e}.")
    code = max(o.exit_code for o in outcomes)
    if unused:
        code = max(code, EXIT_REMAINS)
    if json_out:
        files = []
        for o in outcomes:
            if o.result is None:
                entry: dict[str, object] = {"input": str(src / o.relative), "output": None}
            else:
                entry = report.to_json(
                    command="fix",
                    input_path=str(src / o.relative),
                    output_path=str(out_dir / o.relative),
                    changed=o.result.changed,
                    results=o.result.results,
                    verification=o.verification,
                )
            files.append(
                {**entry, "relative": o.relative, "exit_code": o.exit_code, "error": o.error}
            )
        _emit(
            {
                "schema_version": report.SCHEMA_VERSION,
                "version": __version__,
                "command": "fix",
                "input_dir": str(src),
                "output_dir": str(out_dir),
                "html_report": str(page),
                "exit_code": code,
                **({} if answered is None else {"unused_answers": unused}),
                "files": files,
            }
        )
    else:
        typer.echo(f"Fixed {len(outcomes)} file(s) into {report.clean(out_dir)}.")
        typer.echo(f"Report: {report.clean(page)}")
    raise typer.Exit(code)


def _review_one(
    path: Path,
    name: str,
    sha: str,
    previous: FileAnswers,
    worker: isolated.Worker,
    lang: str | None,
    limits: Limits,
    timeout: float | None,
) -> review_html.ReviewFile:
    """The questions for one file, after the passes. Nothing is written."""
    options = Options(
        lang=lang or previous.lang,
        title=previous.title,
        # so that tag-basic follows the orders; places are asked again, so none is applied
        answers=replace(previous, places=()) if previous.orders else None,
        ask_order=True,
    )
    crashed = False
    try:
        result = worker.run(path, None, options=options, limits=limits, timeout=timeout)
    except (isolated.WorkerStopped, isolated.TimedOut, MemoryError):
        # drawing is the part that can take a process down or never end: ask again without
        # pictures
        crashed = True
        options = replace(options, pictures=False)
        result = worker.run(path, None, options=options, limits=limits, timeout=timeout)
    found = result.results[CollectPass.name].data
    if not isinstance(found, Questions):
        raise isolated.WorkerError("missing questions")
    ask_title = (
        bool(result.results["title"].pending)
        or previous.title is not None
        or found.title_doubt is not None
    )
    notes = found.notes
    if crashed:
        notes = ("Pictures could not be drawn for this file. Open the PDF to see them.", *notes)
    if previous.stale:
        notes = (
            "The answers file was saved for an earlier version of this file, so its answers "
            "are not shown.",
            *notes,
        )
    return review_html.ReviewFile(
        name,
        sha,
        ask_title=ask_title,
        suggestion=found.suggestion,
        title_doubt=found.title_doubt,
        ask_lang=not found.has_lang or previous.lang is not None,
        figures=found.figures,
        orders=found.orders,
        fields=found.fields,
        places=found.places,
        notes=notes,
        previous=previous,
    )


def _review_entry(
    path: Path,
    name: str,
    match_name: str | None,
    answered: answers.Answers | None,
    seen: dict[str, str],
    worker: isolated.Worker,
    lang: str | None,
    limits: Limits,
    timeout: float | None,
) -> review_html.ReviewFile:
    """One file of a review. ``seen`` maps the hash of the files done so far to their names, so
    the same file is asked about once. ``match_name`` is for :meth:`answers.Answers.for_file`."""
    check_size(path, limits)
    sha = answers.sha256_of(path)
    if sha in seen:
        return review_html.ReviewFile(name, sha, same_as=seen[sha])
    previous = FileAnswers()
    if answered is not None:
        previous = answered.for_file(sha, match_name) or previous
    made = _review_one(path, name, sha, previous, worker, lang, limits, timeout)
    seen[sha] = name
    return made


def _mb(size: int) -> str:
    return f"{size / 1_000_000:.1f} MB"


@app.command("setup-verapdf")
def setup_verapdf_command(
    yes: bool = typer.Option(False, "--yes", help="Do not ask before downloading."),
    remove: bool = typer.Option(False, "--remove", help="Delete what this command installed."),
) -> None:
    """Download veraPDF and the Java it needs into your own data folder."""
    try:
        target = verapdf.installed_home()
        if remove:
            if setup_verapdf.remove(target):
                typer.echo(f"Removed {target}.")
            else:
                typer.echo(f"There is nothing to remove: {target} does not exist.")
            return
        items = setup_verapdf.downloads()
        typer.echo(
            f"This installs veraPDF {setup_verapdf.VERAPDF_VERSION}, which checks PDF/UA, and "
            f"the Java runtime it needs (Eclipse Temurin {setup_verapdf.JAVA_VERSION}).\n"
            "It downloads:"
        )
        for item in items:
            typer.echo(f"  {_mb(item.size):>9}  {item.url}")
        typer.echo(
            f"Total download: {_mb(sum(i.size for i in items))}. It uses about 200 MB on disk.\n"
            f"Target folder: {target}\n"
            "No administrator rights are needed. veraPDF is used under the Mozilla Public "
            "License 2.0, Java under the GPL 2.0 with the Classpath Exception."
        )
        if not yes and not typer.confirm("Download and install?"):
            _fail("nothing was downloaded.")
        setup_verapdf.install(target, typer.echo)
    except setup_verapdf.SetupError as e:
        _fail(f"{e}.")
    except OSError as e:
        _fail(f"{e.strerror or e}: {e.filename or ''}")
    typer.echo(f"veraPDF is installed in {target}. pdfremedy now uses it.")
    for name in (verapdf.ENV_VAR, verapdf.HOME_ENV_VAR):
        if os.environ.get(name):
            typer.echo(f"Note: {name} is set, so pdfremedy uses that veraPDF instead.")


@app.command(hidden=True)
def engine() -> None:
    """For the desktop app: run the job given as one line of JSON on standard input."""
    from pdfremedy import engine as jobs  # it imports this module

    raise typer.Exit(jobs.main())


@app.command()
def review(
    file: Path = typer.Argument(..., help="PDF file or folder of PDFs. Nothing in it is modified."),
    output: Path = typer.Option(..., "-o", "--output", help="Where to write the HTML page."),
    recursive: bool = typer.Option(False, "--recursive", help="Folder: include subfolders."),
    lang: str | None = typer.Option(None, "--lang", help="Document language, e.g. en or es-MX."),
    answers_path: Path | None = _ANSWERS,
    force: bool = typer.Option(False, "--force", help="Overwrite an existing page."),
    max_pages: int = _MAX_PAGES,
    max_mb: float = _MAX_MB,
    timeout: str = _TIMEOUT,
) -> None:
    """Write one HTML page with the questions only a person can answer. No PDF is written."""
    limits = _limits(max_pages, max_mb)
    limit = _timeout(timeout)
    if lang is not None and not is_valid_lang(lang):
        _fail(f"--lang {lang!r} is not a valid BCP 47 language tag.")
    answered = _answers(answers_path)
    folder_run = file.is_dir()
    if folder_run:
        names, skipped = folder.find_pdfs(file, recursive)
        if not names:
            _fail(f"no PDF files found in {file}.")
        inputs = [(n, file / n) for n in names]
        if skipped:
            typer.echo(f"pdfremedy: skipped {skipped} symbolic link(s).", err=True)
    else:
        if recursive:
            _fail("--recursive only works when the input is a folder.")
        _check_input(file)
        inputs = [(file.name, file)]
    if output.is_dir():
        _fail(f"{output} is a directory.")
    if not output.parent.is_dir():
        _fail(f"the folder {output.parent} does not exist.")
    if any(_same_file(path, output) for _, path in inputs):
        _fail("the page cannot replace one of the PDF files.")
    if answers_path is not None and _same_file(answers_path, output):
        _fail("the page cannot replace the answers file.")
    if output.exists() and not force:
        _fail(f"{output} exists. Use --force to overwrite it.")

    files: list[review_html.ReviewFile] = []
    seen: dict[str, str] = {}
    left = review_html.MAX_HTML_IMAGE_BYTES
    code = EXIT_OK
    with isolated.Worker([*_passes([]), CollectPass()]) as worker:
        for i, (name, path) in enumerate(inputs, 1):
            try:
                made = _review_entry(
                    path,
                    name,
                    name if folder_run else None,
                    answered,
                    seen,
                    worker,
                    lang,
                    limits,
                    limit,
                )
            except Exception as e:
                message, error_code = _classify(e, Path(name))
                if not folder_run:
                    _fail(message, error_code)
                made = review_html.ReviewFile(name, error=message)
                code = max(code, error_code)
            made.orders, left = review_html.within_budget_orders(made.orders, left)
            made.figures, left = review_html.within_budget(made.figures, left)
            made.fields, left = review_html.within_budget_fields(made.fields, left)
            made.places, left = review_html.within_budget_fields(made.places, left)
            files.append(made)
            if made.questions or made.notes:
                code = max(code, EXIT_REMAINS)
            status = made.error or (
                "same as another file" if made.same_as else f"{made.questions} question(s)"
            )
            typer.echo(
                f"[{i}/{len(inputs)}] {report.clean(name)}: {report.clean(status, 200)}", err=True
            )
    try:
        page = review_html.render(
            files,
            str(file),
            folder_run,
            recursive=recursive,
            lang=lang,
            second=answers_path is not None,
        )
        _write_report(output, page)
    except OSError as e:
        _fail(f"cannot write {output}: {e.strerror or e}.")
    total = sum(f.questions for f in files)
    if total:
        typer.echo(
            f"Wrote {report.clean(output)} with {total} question(s). Open it in a web browser."
        )
    else:
        typer.echo(f"Wrote {report.clean(output)}. There is nothing to answer.")
    raise typer.Exit(code)

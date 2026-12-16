"""Command line interface.

Exit codes, the same for every command: 0 nothing left to do or failing, 1 failures or items
for a person remain, 2 the command could not run (bad arguments, unreadable file, output
exists), 3 the file was rejected (signed, locked, over a limit).
"""

from __future__ import annotations

import contextlib
import json
import math
import sys
from pathlib import Path
from typing import NoReturn

import pikepdf
import typer

from pdfremedy import __version__, fixes, report, verapdf
from pdfremedy.core.guards import Limits
from pdfremedy.core.model import Options, Pass, Rejected
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes._title import validate_title
from pdfremedy.fixes.lang import is_valid_lang

app = typer.Typer(add_completion=False, no_args_is_help=True)

EXIT_OK, EXIT_REMAINS, EXIT_ERROR, EXIT_REJECTED = 0, 1, 2, 3

_JSON = typer.Option(False, "--json", help="Print a JSON report to stdout, nothing else.")
_MAX_PAGES = typer.Option(5000, "--max-pages", help="Reject files with more pages. 0 = no limit.")
_MAX_MB = typer.Option(100.0, "--max-mb", help="Reject files larger than this. 0 = no limit.")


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
        _fail(f"{file} is a directory. Pass one PDF file; directories are not supported yet.")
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


def _title_option(title: str | None) -> str | None:
    if title is None:
        return None
    try:
        return validate_title(title)
    except ValueError as e:
        _fail(str(e))


def _same_file(a: Path, b: Path) -> bool:
    try:
        if b.exists():
            return a.samefile(b)
    except OSError:
        pass
    return a.resolve() == b.resolve()


def _passes(skip: list[str]) -> list[Pass]:
    registry = fixes.REGISTRY
    unknown = [s for s in skip if s not in registry]
    if unknown:
        _fail(
            f"unknown pass {', '.join(repr(u) for u in unknown)}. Available: {', '.join(registry)}."
        )
    return [make() for name, make in registry.items() if name not in skip]


def _run(
    passes: list[Pass], file: Path, out: Path | None, options: Options, limits: Limits
) -> PipelineResult:
    try:
        return run_pipeline(passes, file, out, options=options, limits=limits)
    except Rejected as e:
        _fail(f"file rejected, nothing written: {e}", EXIT_REJECTED)
    except pikepdf.PdfError as e:
        _fail(f"cannot read {file} as a PDF: {str(e).splitlines()[0] if str(e) else 'invalid'}")
    except OSError as e:
        _fail(f"{e.strerror or 'I/O error'}: {e.filename or ''}".strip())
    except ValueError as e:
        _fail(str(e))
    except Exception as e:
        _fail(f"unexpected {type(e).__name__} while processing {file}.")


def _vera(path: Path) -> tuple[str | None, str | None, verapdf.VeraResult | None, str | None]:
    """(launcher, version, result, error)."""
    exe = verapdf.find()
    if exe is None:
        return None, None, None, None
    ver = verapdf.version(exe)
    try:
        return exe, ver, verapdf.validate(path, launcher=exe), None
    except verapdf.VeraError as e:
        return exe, ver, None, str(e)


def _emit(data: dict[str, object]) -> None:
    typer.echo(json.dumps(data, indent=2))  # ensure_ascii: non-ASCII text is escaped


def _pending(result: PipelineResult) -> bool:
    return any(r.pending for r in result.results.values())


@app.command()
def check(
    file: Path = typer.Argument(..., help="PDF file to inspect. It is never written."),
    lang: str | None = typer.Option(None, "--lang", help="Assume this document language."),
    title: str | None = typer.Option(None, "--title", help="Use this document title."),
    json_out: bool = _JSON,
    max_pages: int = _MAX_PAGES,
    max_mb: float = _MAX_MB,
) -> None:
    """Show what fix would change, and which PDF/UA-1 rules fail (needs veraPDF)."""
    _check_input(file)
    limits = _limits(max_pages, max_mb)
    if lang is not None and not is_valid_lang(lang):
        _fail(f"--lang {lang!r} is not a valid BCP 47 language tag.")
    result = _run(_passes([]), file, None, Options(lang=lang, title=_title_option(title)), limits)
    exe, ver, before, err = _vera(file)
    v = report.Verification(exe is not None, ver, before, None, err)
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
    file: Path = typer.Argument(..., help="PDF file to fix. It is never modified."),
    output: Path | None = typer.Option(None, "-o", "--output", help="Where to write the result."),
    lang: str | None = typer.Option(None, "--lang", help="Document language, e.g. en or es-MX."),
    title: str | None = typer.Option(None, "--title", help="Document title (max 200 characters)."),
    skip: list[str] = typer.Option([], "--skip", help="Pass to skip. Can be repeated."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the changes; write nothing."),
    force: bool = typer.Option(False, "--force", help="Overwrite an existing output file."),
    no_verify: bool = typer.Option(False, "--no-verify", help="Do not run veraPDF on the result."),
    json_out: bool = _JSON,
    max_pages: int = _MAX_PAGES,
    max_mb: float = _MAX_MB,
) -> None:
    """Fix what needs no human judgment and write a new file."""
    passes = _passes(skip)
    _check_input(file)
    limits = _limits(max_pages, max_mb)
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
        if output.exists() and not force and not dry_run:
            _fail(f"{output} exists. Use --force to overwrite it.")
    target = None if dry_run else output
    result = _run(passes, file, target, Options(lang=lang, title=_title_option(title)), limits)

    v = report.Verification(False)
    if target is not None and not no_verify:
        exe, ver, before, err = _vera(file)
        if exe is not None and before is None:
            v = report.Verification(True, ver, error=err)
        elif exe is not None:
            after: verapdf.VeraResult | None = before
            if result.changed:
                _, _, after, err = _vera(target)
            v = report.Verification(True, ver, before, after, err)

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
    remains = (
        _pending(result)
        or bool(v.worse)
        or v.error is not None
        or (v.after is not None and bool(v.after.rules))
    )
    raise typer.Exit(EXIT_REMAINS if remains else EXIT_OK)

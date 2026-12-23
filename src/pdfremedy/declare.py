"""Add the PDF/UA identifier to an output that fails nothing else.

The identifier says the document conforms to PDF/UA-1, so it is written only when veraPDF's one
remaining failure is its absence (rule 5-1), nothing was left for a person and the tags were not
made by a machine in this run. The declared copy is written next to the output, validated, and
moved over the output only if it passes everything.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

from pdfremedy.core.model import PassResult
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.fixes.pdfua_id import PdfUaIdPass
from pdfremedy.verapdf import VeraResult

NAME = PdfUaIdPass.name
MESSAGE = (
    "Added the PDF/UA identifier: the file passes the automated PDF/UA-1 checks. "
    "A person still has to review alt text and reading order."
)

Run = Callable[[Path, Path], PipelineResult]
"""Runs :class:`PdfUaIdPass` from the first path into the second, in the isolated child."""


def eligible(rules: Mapping[str, int], *, pending: bool, tagged: bool) -> bool:
    """``rules`` are the failed veraPDF rules of the output; ``pending`` is true if any pass
    left something for a person; ``tagged`` if tag-basic tagged the file in this run."""
    return set(rules) == {"5-1"} and not pending and not tagged


def eligible_results(rules: Mapping[str, int], results: Mapping[str, PassResult]) -> bool:
    tags = results.get("tag-basic")
    return eligible(
        rules,
        pending=any(r.pending for r in results.values()),
        tagged=tags is not None and tags.changed,
    )


def write_copy(output: Path, run: Run) -> Path | None:
    """A declared copy of ``output`` in a temp file next to it, with the same permissions.
    None if it could not or should not be written; the caller removes the file."""
    try:
        fd, name = tempfile.mkstemp(dir=output.parent, prefix=".pdfremedy-", suffix=".pdf")
    except OSError:
        return None
    os.close(fd)
    copy = Path(name)
    done = False
    try:
        if os.name == "posix":
            copy.chmod(stat.S_IMODE(output.stat().st_mode))  # the child keeps this mode
        done = run(output, copy).changed
    except Exception:  # noqa: S110  (rejected, too slow, bad XMP: the output stays as it is)
        pass
    finally:
        if not done:
            copy.unlink(missing_ok=True)
    return copy if done else None


def declare(
    output: Path, run: Run, validate: Callable[[Path], VeraResult | None]
) -> VeraResult | None:
    """Declare ``output``. Returns veraPDF's result for it, or None if it was left as it was."""
    copy = write_copy(output, run)
    if copy is None:
        return None
    try:
        result = validate(copy)
        if result is None or not result.compliant or result.rules:
            return None
        copy.replace(output)  # atomic
        return result
    except OSError:
        return None
    finally:
        copy.unlink(missing_ok=True)

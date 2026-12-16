"""Pass pipeline.

Rules:
- The input file is never written to.
- With zero passes the output is a byte-for-byte copy of the input; the file is not even
  opened, so the guards do not run.
- If no pass changes anything, the output is a byte-for-byte copy of the input.
- Output is written to a temp file in the output directory, then moved into place with
  ``os.replace`` so it appears atomically.
- ``output_path=None`` is a dry run: passes are applied in memory and nothing is written.
- Unencrypted output is saved with ``deterministic_id``: same input and options, same bytes.
  Encrypted files that allow modification keep their encryption (``encryption=True``).
  qpdf cannot make a deterministic ID for an encrypted file, and AES uses random IVs, so
  their output is not byte-reproducible.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pikepdf

from pdfremedy.core.guards import Limits, open_checked
from pdfremedy.core.model import Context, Options, Pass, PassResult, Rejected

__all__ = [
    "Context",
    "Limits",
    "Options",
    "Pass",
    "PassResult",
    "PipelineResult",
    "Rejected",
    "run_pipeline",
]


@dataclass(frozen=True)
class PipelineResult:
    """Outcome of a pipeline run. ``output_path`` is None for a dry run."""

    input_path: Path
    output_path: Path | None
    changed: bool
    results: dict[str, PassResult]


def _temp_path(output_path: Path) -> Path:
    fd, name = tempfile.mkstemp(dir=output_path.parent, prefix=".pdfremedy-", suffix=".tmp")
    os.close(fd)
    # mkstemp makes a 0600 file. A new output gets the permissions any new file would get; an
    # output that is being replaced keeps the mode of the file it replaces.
    if os.name == "posix":
        try:
            mode = stat.S_IMODE(output_path.stat().st_mode)
        except OSError:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        with contextlib.suppress(OSError):
            Path(name).chmod(mode)
    return Path(name)


def _save(pdf: pikepdf.Pdf, tmp: Path) -> None:
    # pikepdf's defaults (preserve_pdfa, fix_metadata_version) re-serialize the XMP stream, even
    # when it is valid, and replace a malformed one with an empty packet. Turn both off so
    # only the passes decide what metadata changes.
    if pdf.is_encrypted:
        pdf.save(tmp, encryption=True, preserve_pdfa=False, fix_metadata_version=False)
    else:
        pdf.save(tmp, deterministic_id=True, preserve_pdfa=False, fix_metadata_version=False)


def run_pipeline(
    passes: Sequence[Pass],
    input_path: Path | str,
    output_path: Path | str | None,
    *,
    options: Options = Options(),  # noqa: B008  (frozen dataclass)
    limits: Limits = Limits(),  # noqa: B008  (frozen dataclass)
) -> PipelineResult:
    """Run ``passes`` over ``input_path`` and write the result to ``output_path``.

    Raises :class:`Rejected` (nothing written) for files the guards refuse.
    """
    src = Path(input_path)
    dst = Path(output_path) if output_path is not None else None
    if dst is not None and dst.resolve() == src.resolve():
        raise ValueError("output path must differ from input path")

    results: dict[str, PassResult] = {}
    changed = False
    tmp: Path | None = None
    try:
        if passes:
            ctx = Context(source=src, options=options)
            with open_checked(src, limits) as pdf:
                for p in passes:
                    res = p.apply(pdf, ctx)
                    results[p.name] = res
                    changed = changed or res.changed
                if changed and dst is not None:
                    tmp = _temp_path(dst)
                    _save(pdf, tmp)
        if dst is not None:
            if tmp is None:
                tmp = _temp_path(dst)
                shutil.copyfile(src, tmp)
            tmp.replace(dst)  # atomic (os.replace)
            tmp = None
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
    return PipelineResult(src, dst, changed, results)

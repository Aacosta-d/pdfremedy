"""Pass pipeline skeleton.

Rules:
- The input file is never written to.
- If no pass changes anything (including zero passes), the output is a byte-for-byte copy
  of the input.
- Output is always written to a temp file in the output directory, then moved into place
  with ``os.replace`` so it appears atomically.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import pikepdf


@dataclass(frozen=True)
class PassResult:
    """Outcome of one pass."""

    changed: bool
    notes: list[str] = field(default_factory=lambda: [])


class Pass(Protocol):
    """A deterministic transformation applied to an open PDF."""

    name: str

    def apply(self, pdf: pikepdf.Pdf) -> PassResult: ...


@dataclass(frozen=True)
class PipelineResult:
    """Outcome of a pipeline run."""

    input_path: Path
    output_path: Path
    changed: bool
    results: dict[str, PassResult]


def _temp_path(output_path: Path) -> Path:
    fd, name = tempfile.mkstemp(dir=output_path.parent, prefix=".pdfremedy-", suffix=".tmp")
    os.close(fd)
    return Path(name)


def run_pipeline(
    passes: Sequence[Pass], input_path: Path | str, output_path: Path | str
) -> PipelineResult:
    """Run ``passes`` over ``input_path`` and write the result to ``output_path``."""
    src = Path(input_path)
    dst = Path(output_path)
    if dst.resolve() == src.resolve():
        raise ValueError("output path must differ from input path")

    results: dict[str, PassResult] = {}
    changed = False
    tmp: Path | None = None
    try:
        if passes:
            with pikepdf.open(src) as pdf:
                for p in passes:
                    res = p.apply(pdf)
                    results[p.name] = res
                    changed = changed or res.changed
                if changed:
                    tmp = _temp_path(dst)
                    pdf.save(tmp)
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

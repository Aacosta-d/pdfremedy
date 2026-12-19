"""Finding the PDFs in a folder and keeping what happened to each one."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from pdfremedy import report
from pdfremedy.core.pipeline import PipelineResult


@dataclass(frozen=True)
class FileOutcome:
    """What happened to one file of a folder run.

    ``result`` is None when the file could not be processed; ``error`` then says why.
    """

    relative: str  # path inside the input folder, with "/" as separator
    exit_code: int
    result: PipelineResult | None = None
    verification: report.Verification = report.Verification(False)  # noqa: RUF009
    error: str | None = None

    @property
    def changed(self) -> bool:
        return self.result is not None and self.result.changed

    @property
    def pending(self) -> bool:
        return self.result is not None and any(r.pending for r in self.result.results.values())

    @property
    def remains(self) -> bool:
        """Something is left for a person, or veraPDF still fails or could not check."""
        if self.result is None:
            return False
        v = self.verification
        return (
            self.pending
            or bool(v.worse)
            or v.error is not None
            or (v.after is not None and bool(v.after.rules))
        )


def find_pdfs(folder: Path, recursive: bool) -> tuple[list[str], int]:
    """Relative paths of the ``*.pdf`` files in ``folder``, sorted, and how many symlinks were
    skipped. Symlinked files and folders are never followed."""
    found: list[str] = []
    skipped = 0
    for root, dirs, names in os.walk(folder, followlinks=False):
        base = Path(root)
        if recursive:
            skipped += sum(1 for d in dirs if (base / d).is_symlink())
        for name in names:
            if not name.lower().endswith(".pdf"):
                continue
            path = base / name
            if path.is_symlink() or not path.is_file():
                skipped += 1
                continue
            found.append(path.relative_to(folder).as_posix())
        if not recursive:
            break
    return sorted(found), skipped

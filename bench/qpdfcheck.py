"""``qpdf --check`` wrapper."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from bench.tools import EXTERNAL_TOOL_AS, run, which

TIMEOUT = 300.0
RANK = {"ok": 0, "warnings": 1, "error": 2}


@dataclass(frozen=True)
class QpdfCheck:
    exit_code: int
    status: str  # "ok" | "warnings" | "error"
    warnings: int

    def to_json(self) -> dict[str, object]:
        return {"exit_code": self.exit_code, "status": self.status, "warnings": self.warnings}


def parse_check(returncode: int, stdout: str, stderr: str) -> QpdfCheck:
    """Exit 0 is clean, 3 means warnings only, anything else (2 = errors) is a failure."""
    warnings = sum(
        1 for line in (stdout + "\n" + stderr).splitlines() if line.startswith("WARNING")
    )
    if returncode == 0:
        return QpdfCheck(0, "ok", warnings)
    if returncode == 3:
        return QpdfCheck(3, "warnings", warnings)
    return QpdfCheck(returncode, "error", warnings)


def qpdf_check(path: Path) -> QpdfCheck:
    r = run([which("qpdf"), "--check", "--", str(path)], timeout=TIMEOUT, limit_as=EXTERNAL_TOOL_AS)
    return parse_check(
        r.returncode, r.stdout.decode("utf-8", "replace"), r.stderr.decode("utf-8", "replace")
    )


def is_regression(before: QpdfCheck, after: QpdfCheck) -> bool:
    return RANK[after.status] > RANK[before.status] or after.warnings > before.warnings

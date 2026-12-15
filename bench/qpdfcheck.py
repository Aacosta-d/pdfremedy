"""``qpdf --check`` wrapper."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from bench.tools import EXTERNAL_TOOL_AS, run, which

TIMEOUT = 300.0
RANK = {"ok": 0, "warnings": 1, "error": 2}
# qpdf prints ``WARNING: <file> (offset N): <message>``. The file and the offset differ between an
# input and its rewritten output, so they are removed before warnings are compared.
_WARNING_HEAD = re.compile(r"^WARNING:\s*\S+?(?=\s\(|:\s|$)")
_LOCATION = re.compile(r"\s*\([^()]*offset \d+\)")
# Saving renumbers objects, so an object number says nothing about the problem. Only references
# to an object are removed: ``object 6 0``, ``object 6/0``, ``entry for 6 0`` and
# ``shared object 8``. Page numbers and the values in hint-table messages keep their digits,
# and the count of each kind of warning still matters (messages are compared as a multiset).
_OBJECT_REF = re.compile(r"\b(object|entry for) \d+[ /]\d+\b")
_SHARED_OBJECT = re.compile(r"\bshared object \d+\b")


@dataclass(frozen=True)
class QpdfCheck:
    exit_code: int
    status: str  # "ok" | "warnings" | "error"
    warnings: int
    messages: tuple[str, ...] = ()  # normalized warning texts, sorted (a multiset)

    def to_json(self) -> dict[str, object]:
        return {
            "exit_code": self.exit_code,
            "status": self.status,
            "warnings": self.warnings,
            "messages": list(self.messages),
        }


def _normalize_warning(line: str, path: str | None) -> str:
    line = line.replace(path, "") if path else _WARNING_HEAD.sub("WARNING:", line)
    line = _LOCATION.sub("", line)
    line = _OBJECT_REF.sub(r"\1", line)
    line = _SHARED_OBJECT.sub("shared object", line)
    return " ".join(line.split())


def parse_check(returncode: int, stdout: str, stderr: str, path: str | None = None) -> QpdfCheck:
    """Exit 0 is clean, 3 means warnings only, anything else (2 = errors) is a failure."""
    lines = [line for line in (stdout + "\n" + stderr).splitlines() if line.startswith("WARNING")]
    warnings = len(lines)
    messages = tuple(sorted(_normalize_warning(line, path) for line in lines))
    if returncode == 0:
        return QpdfCheck(0, "ok", warnings, messages)
    if returncode == 3:
        return QpdfCheck(3, "warnings", warnings, messages)
    return QpdfCheck(returncode, "error", warnings, messages)


def qpdf_check(path: Path) -> QpdfCheck:
    r = run([which("qpdf"), "--check", "--", str(path)], timeout=TIMEOUT, limit_as=EXTERNAL_TOOL_AS)
    return parse_check(
        r.returncode,
        r.stdout.decode("utf-8", "replace"),
        r.stderr.decode("utf-8", "replace"),
        str(path),
    )


def is_regression(before: QpdfCheck, after: QpdfCheck) -> bool:
    if RANK[after.status] > RANK[before.status] or after.warnings > before.warnings:
        return True
    # Same or lower count can still hide a new warning: compare the messages as multisets.
    return bool(Counter(after.messages) - Counter(before.messages))

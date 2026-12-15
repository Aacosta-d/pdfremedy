"""Run veraPDF as an external program and read its JSON report.

veraPDF is optional: it needs Java and is installed separately. It is found through the
``PDFREMEDY_VERAPDF`` environment variable (a path to the launcher) or on ``PATH``. The file
is passed after ``--`` so a name that starts with a dash is not read as an option.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

FLAVOUR = "ua1"
DEFAULT_XMX = "2g"
RETRY_XMX = "4g"
DEFAULT_TIMEOUT = 600.0
ENV_VAR = "PDFREMEDY_VERAPDF"
# Windows runs .bat and .cmd launchers through cmd.exe, which parses these characters again even
# when the program is started with an argument list. A file name could then run a command.
_CMD_SPECIAL = frozenset('&|<>^%!"\r\n')


class VeraError(Exception):
    """veraPDF ran but gave no usable answer (timeout, crash, unreadable output)."""


@dataclass(frozen=True)
class VeraResult:
    """Validation outcome for one file: failed rules as ``<clause>-<test>`` -> failedChecks.

    ``descriptions`` maps the same rule ids to veraPDF's wording. It is not part of equality
    or of the JSON form.
    """

    compliant: bool
    rules: dict[str, int]
    descriptions: dict[str, str] = field(default_factory=lambda: {}, compare=False)

    @property
    def failed_checks(self) -> int:
        return sum(self.rules.values())

    def to_json(self) -> dict[str, Any]:
        return {"compliant": self.compliant, "rules": self.rules}

    @staticmethod
    def from_json(d: dict[str, Any]) -> VeraResult:
        return VeraResult(bool(d["compliant"]), {str(k): int(v) for k, v in d["rules"].items()})


def parse_report(text: str) -> dict[str, VeraResult | str]:
    """Parse veraPDF JSON output. Maps the item name to a result, or to an error string."""
    jobs = cast("list[dict[str, Any]]", json.loads(text)["report"]["jobs"])
    out: dict[str, VeraResult | str] = {}
    for job in jobs:
        name = str(job["itemDetails"]["name"])
        results = cast("list[dict[str, Any]]", job.get("validationResult") or [])
        if not results:
            task = cast("dict[str, Any]", job.get("taskException") or job.get("taskResult") or {})
            out[name] = f"no validation result ({task.get('exceptionMessage', 'unknown')})"
            continue
        vr = results[0]
        rules: dict[str, int] = {}
        descriptions: dict[str, str] = {}
        for rs in vr.get("details", {}).get("ruleSummaries", []):
            if rs.get("status") == "failed":
                rule = f"{rs['clause']}-{rs['testNumber']}"
                rules[rule] = int(rs["failedChecks"])
                if isinstance(rs.get("description"), str):
                    descriptions[rule] = rs["description"]
        out[name] = VeraResult(bool(vr["compliant"]), rules, descriptions)
    return out


def find() -> str | None:
    """Path of the veraPDF launcher, or None.

    ``shutil.which`` honours PATHEXT, so on Windows it finds ``verapdf.bat``.
    """
    override = os.environ.get(ENV_VAR)
    if override:
        return shutil.which(override)
    return shutil.which("verapdf")


def _run(launcher: str, path: Path, xmx: str, timeout: float) -> VeraResult:
    if launcher.lower().endswith((".bat", ".cmd")) and _CMD_SPECIAL & set(str(path)):
        raise VeraError("the file path has characters that are not safe to pass to veraPDF here")
    env = dict(os.environ)
    env["JAVA_OPTS"] = f"-Xmx{xmx}"  # the launcher script passes $JAVA_OPTS to java
    args = [launcher, "--flavour", FLAVOUR, "--format", "json", "--", str(path)]
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, check=False, env=env)  # noqa: S603
    except subprocess.TimeoutExpired as e:
        raise VeraError(f"veraPDF timed out after {timeout:.0f} s") from e
    except OSError as e:
        raise VeraError(f"could not run veraPDF: {e.strerror or e}") from e
    stdout = r.stdout.decode("utf-8", "replace")
    stderr = r.stderr.decode("utf-8", "replace")
    try:
        parsed = parse_report(stdout)
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        if "OutOfMemory" in stdout or "OutOfMemory" in stderr:
            raise _OutOfMemory from e
        raise VeraError(f"unreadable veraPDF output (exit {r.returncode})") from e
    got = parsed.get(str(path))
    if got is None and len(parsed) == 1:
        got = next(iter(parsed.values()))
    if got is None:
        raise VeraError("the file is missing from veraPDF's report")
    if isinstance(got, str):
        if "OutOfMemory" in got:
            raise _OutOfMemory
        raise VeraError(got)
    return got


class _OutOfMemory(Exception):
    pass


def validate(
    path: Path | str, *, launcher: str | None = None, timeout: float = DEFAULT_TIMEOUT
) -> VeraResult:
    """Validate one file against PDF/UA-1. Retries once with a 4 GB heap on OutOfMemory.

    Raises :class:`VeraError` if veraPDF is missing or gives no usable answer.
    """
    exe = launcher or find()
    if exe is None:
        raise VeraError("veraPDF was not found")
    p = Path(path)
    try:
        return _run(exe, p, DEFAULT_XMX, timeout)
    except _OutOfMemory:
        pass
    try:
        return _run(exe, p, RETRY_XMX, timeout)
    except _OutOfMemory as e:
        raise VeraError("veraPDF ran out of memory") from e


def version(launcher: str | None = None) -> str | None:
    """veraPDF's version string, or None if it cannot be read."""
    exe = launcher or find()
    if exe is None:
        return None
    try:
        r = subprocess.run([exe, "--version"], capture_output=True, timeout=60, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("veraPDF"):
            return line.split(None, 1)[1].strip() if " " in line else None
    return None

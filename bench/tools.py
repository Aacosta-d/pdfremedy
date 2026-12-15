"""External tool discovery, versions and a safe subprocess helper."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

# Address-space limit for poppler and qpdf child processes. The bench worker itself is capped at
# 2 GiB (bench.runner.RLIMIT_AS); children get their own, larger explicit limit so a cap hit is
# a visible tool failure (which makes the file an `error`) and not an accident of inheritance.
EXTERNAL_TOOL_AS = 4 * 1024**3
# macOS rejects RLIMIT_AS values below what the process already maps, and Windows has no rlimits.
# On both, only the timeouts protect the bench.
MEMORY_LIMITS = sys.platform == "linux"


def _limit_as(limit: int) -> Callable[[], None]:
    def apply() -> None:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))

    return apply


def run(
    args: list[str],
    timeout: float,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
    limit_as: int | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run an external program: argument list, never a shell, always a timeout.

    ``limit_as`` sets RLIMIT_AS (bytes) in the child, on Linux only. Never use it for the JVM.
    """
    preexec = _limit_as(limit_as) if limit_as is not None and MEMORY_LIMITS else None
    return subprocess.run(
        args,
        capture_output=True,
        timeout=timeout,
        check=False,
        env=env,
        cwd=cwd,
        preexec_fn=preexec,
    )


def which(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise FileNotFoundError(f"{name} not found on PATH")
    return found


def _first_line(args: list[str]) -> str:
    try:
        r = run(args, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"
    text = (r.stdout or r.stderr).decode("utf-8", "replace").strip()
    return text.splitlines()[0] if text else "unknown"


def tool_versions() -> dict[str, str]:
    import pikepdf

    return {
        "verapdf": _first_line([which("verapdf"), "--version"]),
        "pdftoppm": _first_line([which("pdftoppm"), "-v"]),
        "pdftotext": _first_line([which("pdftotext"), "-v"]),
        "pdfinfo": _first_line([which("pdfinfo"), "-v"]),
        "qpdf": _first_line([which("qpdf"), "--version"]),
        "pdfminer.six": importlib.metadata.version("pdfminer.six"),
        "pikepdf": pikepdf.__version__,
        "pillow": importlib.metadata.version("pillow"),
        "python": platform.python_version(),
    }


def poppler_page_count(path: Path) -> int | None:
    """Page count according to poppler (``pdfinfo``), or None if it cannot tell."""
    r = run([which("pdfinfo"), str(path)], timeout=120, limit_as=EXTERNAL_TOOL_AS)
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split(":", 1)[1])
            except ValueError:
                return None
    return None

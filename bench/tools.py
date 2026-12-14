"""External tool discovery, versions and a safe subprocess helper."""

from __future__ import annotations

import importlib.metadata
import platform
import shutil
import subprocess
from pathlib import Path


def run(
    args: list[str],
    timeout: float,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run an external program: argument list, never a shell, always a timeout."""
    return subprocess.run(args, capture_output=True, timeout=timeout, check=False, env=env, cwd=cwd)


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
        "qpdf": _first_line([which("qpdf"), "--version"]),
        "pdfminer.six": importlib.metadata.version("pdfminer.six"),
        "pikepdf": pikepdf.__version__,
        "pillow": importlib.metadata.version("pillow"),
        "python": platform.python_version(),
    }

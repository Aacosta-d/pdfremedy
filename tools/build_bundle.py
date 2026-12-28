"""Build what the desktop app carries inside: the engine as a standalone program, and veraPDF
with a trimmed Java runtime (ADR 0012). Run it on the system the app is for:

    uv run --group bundle python tools/build_bundle.py [engine] [verapdf]

It needs a JDK 21 with jlink (JAVA_HOME or PATH). The result goes to desktop/bundle/.
"""

from __future__ import annotations

import importlib.metadata as md
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parent.parent
BUNDLE = ROOT / "desktop" / "bundle"

# veraPDF fails without some of these, and jdeps cannot read its jar. The list was checked by
# comparing results with the full JDK (ADR 0012).
JAVA_MODULES = (
    "java.base,java.desktop,java.logging,java.management,java.naming,java.sql,java.xml,"
    "java.xml.crypto,jdk.charsets,jdk.crypto.ec,jdk.localedata,jdk.unsupported,jdk.zipfs"
)

ENTRY = """\
import multiprocessing
import warnings

if __name__ == "__main__":
    # freeze_support runs Python's resource tracker here; see isolated._start_tracker
    warnings.filterwarnings("ignore", message="resource_tracker")
    multiprocessing.freeze_support()
    from pdfremedy.cli import app

    app(prog_name="pdfremedy")
"""


def run(*args: str | Path) -> None:
    subprocess.run([str(a) for a in args], check=True)  # noqa: S603


def fresh(folder: Path) -> Path:
    if folder.exists():
        shutil.rmtree(folder)
    folder.parent.mkdir(parents=True, exist_ok=True)
    return folder


def dependencies(name: str, seen: set[str]) -> set[str]:
    """``name`` and every installed package it needs."""
    key = name.lower().replace("_", "-")
    if key in seen:
        return seen
    seen.add(key)
    for line in md.requires(name) or []:
        req = Requirement(line)
        if req.marker is None or req.marker.evaluate({"extra": ""}):
            dependencies(req.name, seen)
    return seen


def licences(target: Path) -> None:
    """The licence texts of the packages inside the engine. A package without one stops the
    build: nothing is shipped without its notices."""
    for name in sorted(dependencies("pdfremedy", set())):
        dist = md.distribution(name)
        found = [
            f
            for f in dist.files or []
            if ".dist-info" in f.parts[0]
            and any(w in f.name.lower() for w in ("licen", "copying", "notice", "authors"))
        ]
        folder = target / f"{name}-{dist.version}"
        folder.mkdir(parents=True)
        for f in found:
            shutil.copy(str(dist.locate_file(f)), folder / f.name)
        if not found:
            fields = dist.metadata.json
            text = fields.get("license_expression") or fields.get("license")
            if not text:
                sys.exit(f"no licence found for {name}")
            (folder / "LICENSE.txt").write_text(f"{name} {dist.version}: {text}\n", "utf-8")
    # the fonts the engine puts into PDFs (ADR 0015) and the one of the screen and its pages
    (target / "fonts").mkdir()
    for text in (ROOT / "src" / "pdfremedy" / "fonts").glob("LICENSE-*"):
        shutil.copy(text, target / "fonts" / text.name)
    python = Path(sys.base_prefix)
    texts = [*python.glob("LICENSE*"), *python.glob("lib/python3*/LICENSE.txt")]
    if not texts:
        sys.exit("the licence of Python was not found")
    (target / "python").mkdir()
    shutil.copy(texts[0], target / "python" / "LICENSE.txt")


def engine() -> None:
    out = fresh(BUNDLE / "engine")
    with tempfile.TemporaryDirectory() as tmp:
        entry = Path(tmp) / "entry.py"
        entry.write_text(ENTRY, "utf-8")
        run(
            *(sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--console"),
            *("--name", "pdfremedy", "--exclude-module", "tkinter"),
            *("--collect-data", "pdfremedy", "--collect-data", "pdfminer"),
            *("--collect-data", "py3langid"),
            *("--collect-all", "pypdfium2", "--collect-all", "pypdfium2_raw"),
            *("--copy-metadata", "pdfremedy"),
            *("--distpath", Path(tmp) / "dist", "--workpath", Path(tmp) / "work"),
            *("--specpath", tmp, entry),
        )
        shutil.move(Path(tmp) / "dist" / "pdfremedy", out)
    # PyInstaller links each library of a *.libs folder once more at the top. Installers turn
    # those links into copies, and the packages find their libraries without them.
    inside = out / "_internal"
    for link in inside.iterdir():
        if link.is_symlink() and link.resolve().parent.name.endswith(".libs"):
            link.unlink()
    licences(out / "licenses")


def jlink() -> str:
    home = os.environ.get("JAVA_HOME")
    found = shutil.which("jlink", path=str(Path(home) / "bin")) if home else shutil.which("jlink")
    return found or sys.exit("jlink was not found: install a JDK 21 and set JAVA_HOME")


def verapdf() -> None:
    from pdfremedy import setup_verapdf, verapdf

    out = fresh(BUNDLE / "verapdf")
    tool = Path(jlink())
    java = verapdf.java_in(out)
    run(
        *(tool, "--add-modules", JAVA_MODULES, "--include-locales", "en"),
        *("--strip-debug", "--no-header-files", "--no-man-pages", "--compress", "zip-9"),
        *("--output", out / "java"),
    )
    # jlink makes the licences read-only, and Tauri could not copy over them in a second build
    for path in (out / "java").rglob("*"):
        if path.is_file() and not path.is_symlink():
            path.chmod(path.stat().st_mode | stat.S_IWUSR)
    full = tool.with_name(java.name)  # the installer needs more modules than veraPDF does
    setup_verapdf.put_verapdf(full, out, print)
    with (out / "SOURCE.txt").open("a", encoding="utf-8") as f:
        f.write(
            "\njava/ is a runtime made with jlink from the JDK described in java/release. Its "
            "licences are in java/legal.\nSource: https://github.com/adoptium/jdk21u\n"
        )
    found = verapdf.version(str(out))
    if found != setup_verapdf.VERAPDF_VERSION:
        sys.exit(f"the bundled veraPDF does not run (got {found})")


def main(parts: list[str]) -> None:
    if not parts or "engine" in parts:
        engine()
    if not parts or "verapdf" in parts:
        verapdf()


if __name__ == "__main__":
    main(sys.argv[1:])

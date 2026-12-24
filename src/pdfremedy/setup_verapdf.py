"""``pdfremedy setup-verapdf``: put veraPDF and the Java it needs in the user's data folder.

Everything downloaded is pinned by size and SHA-256 and checked before it is opened. The work
happens in a temporary folder next to the target, which is renamed into place at the end, so a
run that stops half-way leaves nothing usable or half-made behind.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path, PurePosixPath
from xml.sax.saxutils import escape

from pdfremedy import verapdf

VERAPDF_VERSION = "1.30.4"
JAVA_VERSION = "21.0.13.1+2"
MARKER = ".pdfremedy-verapdf"
"""Written into the folder, so that only a folder made here is ever replaced or removed."""
_USER_AGENT = "pdfremedy"
_SOCKET_TIMEOUT = 60.0
_DOWNLOAD_SECONDS = 30 * 60.0
_INSTALL_SECONDS = 10 * 60.0
_STALE_SECONDS = 24 * 3600.0
_MAX_UNPACKED = 1024 * 1024 * 1024


class SetupError(Exception):
    """veraPDF could not be installed or removed."""


@dataclass(frozen=True)
class Download:
    url: str
    size: int
    sha256: str

    @property
    def name(self) -> str:
        return self.url.rsplit("/", 1)[1]


def _java(build: str, kind: str, size: int, sha256: str) -> Download:
    tag = JAVA_VERSION.replace("+", "%2B")
    name = f"OpenJDK21U-jre_{build}_hotspot_{JAVA_VERSION.replace('+', '_')}.{kind}"
    base = "https://github.com/adoptium/temurin21-binaries/releases/download"
    return Download(f"{base}/jdk-{tag}/{name}", size, sha256)


# Eclipse Temurin JRE. The SHA-256 values are those of the .sha256.txt file that Adoptium
# publishes next to each archive on that GitHub release.
JAVA: dict[tuple[str, str], Download] = {
    ("linux", "x64"): _java(
        "x64_linux",
        "tar.gz",
        52_190_567,
        "18f44fab9065217f3ba61d0eef8a7b5f3c3713aa7293001b0d4ac10ede3850f0",
    ),
    ("linux", "aarch64"): _java(
        "aarch64_linux",
        "tar.gz",
        51_283_573,
        "52bc58323d9266538a6361a3cf8365fc1186dd9510d7f33f623681c4aabb7e72",
    ),
    ("darwin", "x64"): _java(
        "x64_mac",
        "tar.gz",
        41_907_486,
        "10cee6ba4cd83fd4613a3f0bb3ef9dddd68c68d5f3ccfcc7e456707c9e1eafe0",
    ),
    ("darwin", "aarch64"): _java(
        "aarch64_mac",
        "tar.gz",
        47_946_379,
        "848feb1906c7de79de4f8391636042193fbd46eff86e26299506c4656f62c260",
    ),
    ("win32", "x64"): _java(
        "x64_windows",
        "zip",
        49_108_427,
        "e15ee1e54a5a3b38027a09cedfa87bc3348d7dd3ce50866dd3d9671d7fffc6c1",
    ),
}
# veraPDF publishes no checksum file. The same value pins the installer in CI
# (.github/actions/setup-verapdf).
INSTALLER = Download(
    f"https://software.verapdf.org/releases/1.30/verapdf-greenfield-{VERAPDF_VERSION}-installer.zip",
    32_971_924,
    "04415ef3f149526a3048b9889723e81320ddf013bd891bcc7f0f297f3eadcc23",
)
# The installer brings no licence file, so the text is taken from the tagged source.
LICENSE = Download(
    f"https://raw.githubusercontent.com/veraPDF/veraPDF-apps/v{VERAPDF_VERSION}/LICENSE.MPL",
    15_921,
    "af175b9d96ee93c21a036152e1b905b0b95304d4ae8c2c921c7609100ba8df7e",
)
_SOURCE = f"""veraPDF {VERAPDF_VERSION} command line, used under the Mozilla Public License 2.0
(LICENSE.MPL). It is also offered under the GNU General Public License 3 or later.
Source: https://github.com/veraPDF/veraPDF-apps/tree/v{VERAPDF_VERSION}
Installer it was taken from: {INSTALLER.url}
"""
_JAVA_SOURCE = f"""
java/ is the Eclipse Temurin {JAVA_VERSION} runtime from Adoptium. Its licences are in
java/legal and its notices in java/NOTICE.
Source: https://github.com/adoptium/jdk21u
"""


def java_download() -> Download:
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "amd64": "x64", "aarch64": "aarch64", "arm64": "aarch64"}.get(machine)
    system = "linux" if sys.platform.startswith("linux") else sys.platform
    found = JAVA.get((system, arch or ""))
    if found is None:
        raise SetupError(
            f"there is no download for this computer ({system}, {machine}). Install Java and "
            "veraPDF yourself; see https://docs.verapdf.org/install/"
        )
    return found


def verapdf_downloads() -> list[Download]:
    return [INSTALLER, LICENSE]


def downloads() -> list[Download]:
    return [java_download(), *verapdf_downloads()]


def fetch(item: Download, folder: Path) -> Path:
    """Download ``item`` into ``folder`` and check its size and SHA-256."""
    request = urllib.request.Request(item.url, headers={"User-Agent": _USER_AGENT})  # noqa: S310
    out = folder / item.name
    digest = hashlib.sha256()
    size = 0
    deadline = time.monotonic() + _DOWNLOAD_SECONDS
    try:
        with (
            urllib.request.urlopen(request, timeout=_SOCKET_TIMEOUT) as response,  # noqa: S310
            out.open("wb") as f,
        ):
            if not response.geturl().startswith("https://"):
                raise SetupError(f"{item.name}: the download left HTTPS")
            while chunk := response.read(1 << 16):
                size += len(chunk)
                if size > item.size:
                    raise SetupError(f"{item.name} is larger than expected")
                if time.monotonic() > deadline:
                    raise SetupError(f"{item.name} took too long to download")
                digest.update(chunk)
                f.write(chunk)
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        raise SetupError(f"could not download {item.url}: {getattr(e, 'reason', e)}") from e
    if size != item.size or digest.hexdigest() != item.sha256:
        raise SetupError(
            f"{item.name} is not the file this version of pdfremedy expects (wrong size or "
            "SHA-256). Nothing was installed."
        )
    return out


def _check_name(name: str) -> None:
    parts = PurePosixPath(name.replace("\\", "/")).parts
    if not parts or parts[0] == "/" or ".." in parts or ":" in parts[0]:
        raise SetupError(f"the archive has an unsafe path: {name!r}")


def _check_inside(path: Path, root: Path) -> None:
    """``path``, with every link followed, is ``root`` or under it."""
    found = path.resolve()
    if found != root and not found.is_relative_to(root):
        raise SetupError("the archive has a link that leaves its folder")


def extract(archive: Path, into: Path) -> None:
    """Unpack a .zip or .tar.gz into the new folder ``into``, refusing absolute paths, ``..``,
    links that leave the folder and anything that is not a file, folder or link."""
    into.mkdir()
    root = into.resolve()
    total = 0
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                _check_name(info.filename)
                if stat.S_ISLNK(info.external_attr >> 16):
                    raise SetupError("the archive has a link")
                total += info.file_size
                if total > _MAX_UNPACKED:
                    raise SetupError("the archive is too large when unpacked")
                z.extract(info, root)
        return
    with tarfile.open(archive) as t:
        for member in t:
            _check_name(member.name)
            if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
                raise SetupError("the archive has a special file")
            total += member.size
            if total > _MAX_UNPACKED:
                raise SetupError("the archive is too large when unpacked")
            dest = root / member.name
            if dest.is_symlink():
                raise SetupError("the archive writes over a link")
            _check_inside(dest.parent, root)
            if member.issym():
                if PurePosixPath(member.linkname).is_absolute():
                    raise SetupError("the archive has a link that leaves its folder")
                _check_inside(dest.parent / member.linkname, root)
            elif member.islnk():
                _check_name(member.linkname)
                _check_inside(root / member.linkname, root)
            if hasattr(tarfile, "data_filter"):  # Python 3.11.4 and later
                t.extract(member, root, filter="data")
            else:
                t.extract(member, root)  # checked above


def _java_home(unpacked: Path) -> Path:
    """The folder with bin/java in a Temurin archive (macOS nests it under Contents/Home)."""
    for top in unpacked.iterdir():
        for home in (top, top / "Contents" / "Home"):
            if (home / "bin" / ("java.exe" if os.name == "nt" else "java")).is_file():
                return home
    raise SetupError("the Java archive does not contain Java")


def _install_verapdf(java: Path, installer: Path, work: Path) -> Path:
    """Run veraPDF's installer without questions and return the command-line jar."""
    extract(installer, work / "installer")
    jars = list((work / "installer").glob("*/verapdf-izpack-installer-*.jar"))
    if len(jars) != 1:
        raise SetupError("the veraPDF installer is not where it was expected")
    target = work / "izpack"
    template = resources.files("pdfremedy") / "verapdf-auto-install.xml"
    answers = work / "auto-install.xml"
    answers.write_text(
        template.read_text(encoding="utf-8").replace("INSTALL_DIR", escape(str(target))),
        encoding="utf-8",
    )
    try:
        done = subprocess.run(  # noqa: S603
            [str(java), "-Djava.awt.headless=true", "-jar", str(jars[0]), str(answers)],
            cwd=work,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=_INSTALL_SECONDS,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SetupError(f"the veraPDF installer did not run: {e}") from e
    jar = target / "bin" / f"cli-{VERAPDF_VERSION}.jar"
    if done.returncode != 0 or not jar.is_file():
        said = (done.stderr or done.stdout).decode("utf-8", "replace").strip()
        raise SetupError(f"the veraPDF installer failed: {said[-500:] or done.returncode}")
    return jar


def put_verapdf(java: Path, target: Path, say: Callable[[str], None] = lambda _: None) -> None:
    """Put ``verapdf-cli.jar``, ``LICENSE.MPL`` and ``SOURCE.txt`` into ``target``.

    ``java`` is the program that runs veraPDF's installer; it is not copied. ``target`` is
    created if needed. ``setup-verapdf`` uses this, and so can a build that brings its own Java
    (the desktop bundle). Downloads are checked like all others. Raises :class:`SetupError`.
    """
    target = target.absolute()
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".verapdf-") as tmp:
        work = Path(tmp)
        got: list[Path] = []
        for item in verapdf_downloads():
            say(f"Downloading {item.name}")
            got.append(fetch(item, work))
        installer, licence = got
        say("Installing veraPDF")
        jar = _install_verapdf(java.absolute(), installer, work)
        shutil.copyfile(jar, target / verapdf.JAR)
        shutil.copyfile(licence, target / "LICENSE.MPL")
        (target / "SOURCE.txt").write_text(_SOURCE, encoding="utf-8")


def _ours(folder: Path) -> bool:
    return not folder.is_symlink() and folder.is_dir() and (folder / MARKER).is_file()


def _check_target(target: Path) -> None:
    if (target.exists() or target.is_symlink()) and not _ours(target):
        raise SetupError(f"{target} exists and was not made by pdfremedy; it is left alone")


def _sweep(parent: Path) -> None:
    """Delete the temporary folders of runs that were killed. A recent one can be in use."""
    for old in parent.glob(".verapdf-*"):
        with contextlib.suppress(OSError):
            if not old.is_symlink() and time.time() - old.stat().st_mtime > _STALE_SECONDS:
                shutil.rmtree(old, ignore_errors=True)


def install(target: Path, say: Callable[[str], None]) -> None:
    """Download, check and install into ``target``, replacing an earlier install."""
    java = java_download()
    _check_target(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    _sweep(target.parent)
    work = Path(tempfile.mkdtemp(dir=target.parent, prefix=".verapdf-"))
    try:
        new = work / "new"
        new.mkdir()
        say(f"Downloading {java.name}")
        archive = fetch(java, work)
        say("Unpacking Java")
        extract(archive, work / "jre")
        _java_home(work / "jre").rename(new / "java")
        put_verapdf(verapdf.java_in(new), new, say)
        with (new / "SOURCE.txt").open("a", encoding="utf-8") as f:
            f.write(_JAVA_SOURCE)
        (new / MARKER).write_text("made by pdfremedy setup-verapdf\n", encoding="utf-8")
        if verapdf.version(str(new)) is None:
            raise SetupError("the installed veraPDF does not run on this computer")
        _check_target(target)
        if target.exists():
            target.rename(work / "old")
        try:
            new.rename(target)
        except OSError:
            with contextlib.suppress(OSError):
                (work / "old").rename(target)
            raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


def remove(target: Path) -> bool:
    """Delete an install made here. False if there is none."""
    if target.parent.is_dir():
        _sweep(target.parent)
    if not target.exists() and not target.is_symlink():
        return False
    _check_target(target)
    # moved aside first: a deletion that stops half-way must not leave a broken install in place
    aside = Path(tempfile.mkdtemp(dir=target.parent, prefix=".verapdf-"))
    try:
        target.rename(aside / "old")
    except OSError as e:
        raise SetupError(f"{target} cannot be removed; it may be in use ({e.strerror})") from e
    finally:
        shutil.rmtree(aside, ignore_errors=True)
    return True

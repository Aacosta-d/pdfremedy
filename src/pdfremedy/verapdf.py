"""Run veraPDF as an external program and read its JSON report.

veraPDF is optional: it needs Java. It is found, in this order (docs/decisions/0012):

1. ``PDFREMEDY_VERAPDF``, a path to a launcher.
2. ``PDFREMEDY_VERAPDF_HOME``, a folder with ``java/`` and ``verapdf-cli.jar``.
3. The same kind of folder in the user's data folder, filled by ``pdfremedy setup-verapdf``.
4. ``verapdf`` on ``PATH``.

For a folder, Java is started directly, with no shell script or ``.bat`` file in between. The
file is passed after ``--`` so a name that starts with a dash is not read as an option.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from pdfremedy import cancel
from pdfremedy.verapdf_server import Server, ServerTimeout
from pdfremedy.where import Places, places_of

FLAVOUR = "ua1"
DEFAULT_XMX = "2g"
RETRY_XMX = "4g"
DEFAULT_TIMEOUT = 600.0
ENV_VAR = "PDFREMEDY_VERAPDF"
HOME_ENV_VAR = "PDFREMEDY_VERAPDF_HOME"
JAR = "verapdf-cli.jar"
_JAVA_FLAGS = (
    "-Dfile.encoding=UTF8",
    "-XX:+IgnoreUnrecognizedVMOptions",
    "-XX:+UseParallelGC",  # a fifth faster on files with many failed checks
    "--add-exports=java.base/sun.security.pkcs=ALL-UNNAMED",
)
_MAIN_CLASS = "org.verapdf.apps.GreenfieldCliWrapper"
# Windows: no console window flashes up when the desktop app runs veraPDF
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Windows runs .bat and .cmd launchers through cmd.exe, which parses these characters again even
# when the program is started with an argument list. A file name could then run a command.
_CMD_SPECIAL = frozenset('&|<>^%!"\r\n')


class VeraError(Exception):
    """veraPDF ran but gave no usable answer (timeout, crash, unreadable output)."""


@dataclass(frozen=True)
class VeraResult:
    """Validation outcome for one file: failed rules as ``<clause>-<test>`` -> failedChecks.

    ``descriptions`` maps the same rule ids to veraPDF's wording, and ``places`` to where the
    failed checks are. They are not part of equality or of the JSON form.
    """

    compliant: bool
    rules: dict[str, int]
    descriptions: dict[str, str] = field(default_factory=lambda: {}, compare=False)
    places: dict[str, Places] = field(default_factory=lambda: {}, compare=False)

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
        places: dict[str, Places] = {}
        for rs in vr.get("details", {}).get("ruleSummaries", []):
            if rs.get("status") == "failed":
                rule = f"{rs['clause']}-{rs['testNumber']}"
                rules[rule] = int(rs["failedChecks"])
                if isinstance(rs.get("description"), str):
                    descriptions[rule] = rs["description"]
                checks = cast("list[dict[str, Any]]", rs.get("checks") or [])
                places[rule] = places_of([c.get("context") for c in checks], rules[rule])
        out[name] = VeraResult(bool(vr["compliant"]), rules, descriptions, places)
    return out


def data_dir() -> Path:
    """The user's data folder of pdfremedy. It needs no administrator rights."""
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME", "")
        if not Path(base).is_absolute():  # the XDG rules say to ignore a relative value
            base = str(Path.home() / ".local" / "share")
    return Path(base) / "pdfremedy"


def installed_home() -> Path:
    """The folder ``setup-verapdf`` fills."""
    return data_dir() / "verapdf"


def java_in(home: Path) -> Path:
    return home / "java" / "bin" / ("java.exe" if os.name == "nt" else "java")


def is_home(folder: Path) -> bool:
    return java_in(folder).is_file() and (folder / JAR).is_file()


def find() -> str | None:
    """Path of the veraPDF launcher, or of a veraPDF home folder, or None.

    ``shutil.which`` honours PATHEXT, so on Windows it finds ``verapdf.bat``. A variable that
    is set and points to nothing usable means no veraPDF: nothing else is tried.
    """
    override = os.environ.get(ENV_VAR)
    if override:
        return shutil.which(override)
    home = os.environ.get(HOME_ENV_VAR)
    if home:
        folder = Path(home).resolve()
        return str(folder) if is_home(folder) else None
    if getattr(sys, "frozen", False):  # inside the desktop app, veraPDF is next to the engine
        folder = Path(sys.executable).resolve().parent.parent / "verapdf"
        if is_home(folder):
            return str(folder)
    with contextlib.suppress(RuntimeError, OSError):  # no home folder for this user
        folder = installed_home()
        if is_home(folder):
            return str(folder)
    return shutil.which("verapdf")


def _command(exe: str, xmx: str | None) -> tuple[list[str], dict[str, str] | None]:
    """The arguments that start veraPDF (``exe`` is a launcher or a home folder) and the
    environment for them."""
    home = Path(exe)
    if home.is_dir():
        heap = [f"-Xmx{xmx}"] if xmx else []
        java = [str(java_in(home)), *heap, *_JAVA_FLAGS, "-cp", str(home / JAR), _MAIN_CLASS]
        return java, None
    env = None
    if xmx:
        env = dict(os.environ)
        env["JAVA_OPTS"] = f"-Xmx{xmx}"  # the launcher script passes $JAVA_OPTS to java
    return [exe], env


def _kill(proc: subprocess.Popen[bytes], group: bool) -> None:
    """Stop veraPDF. ``group``: it leads its own process group, so the Java that a launcher
    script started goes with it."""
    if group and sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    elif group and proc.args and str(proc.args[0]).lower().endswith((".bat", ".cmd")):  # type: ignore[index]
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(  # noqa: S603
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],  # noqa: S607
                capture_output=True,
                timeout=10,
                check=False,
                creationflags=_NO_WINDOW,
            )
    with contextlib.suppress(OSError):
        proc.kill()


def _execute(
    args: list[str], timeout: float, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[bytes]:
    """Like ``subprocess.run`` with captured output, and the program can be cancelled."""
    cancel.check()
    group = cancel.can_stop()  # only work that can be stopped changes how signals reach it
    with (
        subprocess.Popen(  # noqa: S603
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            creationflags=_NO_WINDOW,
            start_new_session=group and os.name == "posix",
        ) as proc,
        cancel.killing(lambda: _kill(proc, group)),
    ):
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except BaseException:
            _kill(proc, group)
            raise
    return subprocess.CompletedProcess(args, proc.returncode, stdout, stderr)


_servers: dict[str, Server] | None = None


@contextlib.contextmanager
def kept_open() -> Iterator[None]:
    """Inside, :func:`validate` keeps one veraPDF open instead of starting it for each file.
    Only for a home folder: a launcher can be of any version. One thread at a time."""
    global _servers
    if _servers is not None:
        yield
        return
    _servers = {}
    try:
        yield
    finally:
        servers, _servers = _servers, None
        for server in servers.values():
            server.stop()


def _from_server(exe: str, path: Path, timeout: float) -> VeraResult | None:
    """The result for ``path``, or None if veraPDF has to be started for it alone."""
    if _servers is None or not Path(exe).is_dir():
        return None
    path = path.absolute()  # what veraPDF calls it in the report
    if exe not in _servers:

        def command(folder: Path) -> list[str]:
            java, *rest = _command(exe, DEFAULT_XMX)[0]
            options = ("--servermode", "--flavour", FLAVOUR, "--format", "json", "--")
            # the paths it writes back are otherwise in the code page of Windows
            settings = (f"-Djava.io.tmpdir={folder}", "-Dstdout.encoding=UTF-8")
            return [java, *settings, *rest, *options]

        _servers[exe] = Server(command, _NO_WINDOW)
    try:
        text = _servers[exe].report(path, timeout)
        report = {} if text is None else parse_report(text)
    except ServerTimeout as e:
        raise VeraError(f"veraPDF timed out after {timeout:.0f} s") from e
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    found = [result for name, result in report.items() if Path(name) == path]
    return found[0] if len(found) == 1 and isinstance(found[0], VeraResult) else None


def _run(launcher: str, path: Path, xmx: str, timeout: float) -> VeraResult:
    if launcher.lower().endswith((".bat", ".cmd")) and _CMD_SPECIAL & set(str(path)):
        raise VeraError("the file path has characters that are not safe to pass to veraPDF here")
    args, env = _command(launcher, xmx)
    args += ["--flavour", FLAVOUR, "--format", "json", "--", str(path)]
    try:
        r = _execute(args, timeout, env)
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
        raise VeraError("veraPDF was not found; run: pdfremedy setup-verapdf")
    p = Path(path)
    known = _from_server(exe, p, timeout)
    if known is not None:
        return known
    try:
        return _run(exe, p, DEFAULT_XMX, timeout)
    except _OutOfMemory:
        pass
    try:
        return _run(exe, p, RETRY_XMX, timeout)
    except _OutOfMemory as e:
        raise VeraError("veraPDF ran out of memory") from e


_versions: dict[str, str] = {}


def version(launcher: str | None = None) -> str | None:
    """veraPDF's version string, or None if it cannot be read. Asking starts Java, so an answer
    is kept for the rest of the run."""
    exe = launcher or find()
    if exe is None:
        return None
    if exe not in _versions:
        found = _read_version(exe)
        if found is None:
            return None
        _versions[exe] = found
    return _versions[exe]


def _read_version(exe: str) -> str | None:
    try:
        r = _execute([*_command(exe, None)[0], "--version"], 60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for line in r.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith("veraPDF"):
            return line.split(None, 1)[1].strip() if " " in line else None
    return None

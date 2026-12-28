"""Keep one veraPDF open for many files (docs/decisions/0014).

Starting Java takes about three seconds and checking a small file a few tenths of one. veraPDF
has a mode for its own ``--processes`` option, ``--servermode``: after the files named on the
command line it reads one path per line, and for each it writes the path of a report file.

Nothing here decides what an error means. Whatever is not a plain result (a crash, no memory, a
damaged file, a name that does not fit in a line) is None, and the caller then starts veraPDF
for that file alone, as it does without a server.
"""

from __future__ import annotations

import contextlib
import os
import queue
import subprocess
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from pdfremedy import cancel

MAX_FILES = 200
"""Files one process checks before a new one takes its place, so its memory cannot only grow."""
MAX_CRASHES = 3
"""After this many the server is not started again in this run."""


class ServerTimeout(Exception):
    pass


class Server:
    """``command`` gives the arguments that start veraPDF in server mode, up to the first file,
    for a folder it can use for its reports."""

    def __init__(self, command: Callable[[Path], list[str]], flags: int = 0) -> None:
        self._command = command
        self._flags = flags
        self._proc: subprocess.Popen[bytes] | None = None
        self._lines: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
        self._folder: tempfile.TemporaryDirectory[str] | None = None
        self._count = 0
        self._crashes = 0

    def report(self, path: Path, timeout: float) -> str | None:
        """veraPDF's report for ``path``, or None if there is none. Raises
        :class:`ServerTimeout`."""
        name = str(path)
        if self._crashes >= MAX_CRASHES or name.splitlines() != [name] or name != name.strip():
            return None
        try:
            line = name.encode()
        except UnicodeEncodeError:  # a name that is not text
            return None
        cancel.check()
        if self._count >= MAX_FILES:
            self.stop()
        try:
            return self._ask(line, name, timeout)
        except OSError:
            self._crashed()
            return None
        except BaseException:
            self.stop()
            raise

    def _ask(self, line: bytes, name: str, timeout: float) -> str | None:
        if self._proc is None:
            proc = self._start(name)
        else:
            proc = self._proc
            assert proc.stdin is not None  # noqa: S101  (it is a pipe)
            proc.stdin.write(line + b"\n")
            proc.stdin.flush()
        self._count += 1
        with cancel.killing(proc.kill):
            try:
                answer = self._lines.get(timeout=timeout)
            except queue.Empty:
                raise ServerTimeout from None
        if answer is None:
            self._crashed()
            return None
        assert self._folder is not None  # noqa: S101  (made by _start)
        # only the name is taken from the answer: the report is in our folder
        made = Path(self._folder.name, Path(answer.decode("utf-8", "replace").strip()).name)
        text = made.read_text("utf-8", "replace")
        made.unlink()
        return text

    def _start(self, first: str) -> subprocess.Popen[bytes]:
        self._folder = tempfile.TemporaryDirectory(
            prefix="pdfremedy-vera-", ignore_cleanup_errors=True
        )
        self._lines = lines = queue.SimpleQueue()
        self._count = 0
        proc = self._proc = subprocess.Popen(  # noqa: S603
            [*self._command(Path(self._folder.name)), first],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=self._flags,
            start_new_session=cancel.can_stop() and os.name == "posix",
        )

        def read() -> None:
            assert proc.stdout is not None  # noqa: S101  (it is a pipe)
            with contextlib.suppress(OSError, ValueError):
                for line in proc.stdout:
                    lines.put(line)
            lines.put(None)

        threading.Thread(target=read, daemon=True).start()
        return proc

    def _crashed(self) -> None:
        self._crashes += 1
        self.stop()

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.kill()
            proc.wait()
            if proc.stdin is not None:
                with contextlib.suppress(OSError):  # what it did not read is not sent
                    proc.stdin.close()
        folder, self._folder = self._folder, None
        if folder is not None:
            folder.cleanup()

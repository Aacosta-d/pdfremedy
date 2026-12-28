"""Run the pipeline in a child process with a time limit.

A hostile file can keep a pass busy for minutes or hours. The child writes only inside a private
temp folder next to the output. The parent moves the result into place when the child finished
well, and removes the folder in every case, so a timeout or a crash leaves nothing behind.
The "spawn" start method behaves the same on Linux, macOS and Windows.

One child can serve many files (:class:`Worker`), so the start-up cost is paid once and not for
every file. A child that times out or dies is replaced; a healthy one is replaced every
``RECYCLE_EVERY`` files so that leaks in native libraries cannot add up.
"""

from __future__ import annotations

import contextlib
import math
import multiprocessing
import os
import pickle
import shutil
import signal
import stat
import sys
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from multiprocessing import resource_tracker
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any

import pikepdf

from pdfremedy import cancel
from pdfremedy.core.guards import Limits, check_size
from pdfremedy.core.model import Options, Pass, Rejected
from pdfremedy.core.pipeline import PipelineResult, run_pipeline
from pdfremedy.fixes import _pages

BASE_SECONDS = 120.0
SECONDS_PER_PAGE = 5.0
_GRACE = 5.0  # seconds to wait after terminate() before kill()
RECYCLE_EVERY = 200  # files one child serves before a new one takes over
AUTO = math.nan  # timeout value meaning "120 s plus 5 s per page"


class WorkerStopped(RuntimeError):
    """The child ended without an answer (for example, killed for lack of memory)."""


class NameTaken(FileExistsError):
    """Something is already where a new file had to go."""


@dataclass(frozen=True)
class Stamp:
    """What a file looked like when it was written, to see later whether someone changed it."""

    size: int
    modified_ns: int

    def fits(self, path: Path) -> bool:
        try:
            s = path.lstat()
        except OSError:
            return False
        now = (s.st_size, s.st_mtime_ns)
        return stat.S_ISREG(s.st_mode) and now == (self.size, self.modified_ns)


def publish_new(tmp: Path, dst: Path) -> None:
    """Move ``tmp`` to ``dst`` only if nothing is there; otherwise raise :class:`NameTaken`."""
    try:
        if os.name == "nt":
            tmp.rename(dst)  # fails if dst exists
            return
        try:
            os.link(tmp, dst)  # fails if dst exists
        except FileExistsError:
            raise
        except OSError:  # no hard links on this file system: take the name, then move onto it
            os.close(os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
            try:
                tmp.replace(dst)
            except BaseException:
                with contextlib.suppress(OSError):
                    dst.unlink()
                raise
        else:
            tmp.unlink()
    except FileExistsError as e:
        raise NameTaken(e.errno, e.strerror, str(dst)) from None


class TimedOut(Rejected):
    """The child took longer than the time allowed for one file, and was stopped."""


class WorkerError(Exception):
    """An error from the child that could not be sent as itself."""

    def __init__(self, type_name: str) -> None:
        super().__init__(type_name)
        self.type_name = type_name


def _page_count(file: Path, limits: Limits | None = None) -> int | None:
    try:
        check_size(file, limits or Limits())  # a file over --max-mb is not opened twice
        with pikepdf.open(file) as pdf:
            return len(pdf.pages)
    except Exception:
        return None


def auto_timeout(file: Path) -> float:
    """120 s plus 5 s per page. If the page count cannot be read, 120 s. The child counts the
    pages, so opening a hostile file is inside the limit too."""
    pages = _page_count(file)
    return BASE_SECONDS + SECONDS_PER_PAGE * (pages or 0)


def _child(tasks: Connection, conn: Connection, passes: Sequence[Pass]) -> None:
    """The child's loop: take a task, send the page count if asked, send the answer, repeat."""
    _exit_with_parent()
    while True:
        try:
            task = tasks.recv()
        except (EOFError, OSError):
            return
        if task is None:
            return
        src, out, options, limits, count_pages = task
        if count_pages:
            with contextlib.suppress(Exception):
                conn.send(("pages", _page_count(src, limits)))
        try:
            reply: tuple[str, object] = (
                "ok",
                _run_with_helpers(passes, src, out, options, limits),
            )
        except BaseException as e:
            try:
                pickle.dumps(e)
                reply = ("error", e)
            except Exception:
                reply = ("unsendable", type(e).__name__)
        try:
            conn.send(reply)
        except Exception:
            try:
                conn.send(("unsendable", "unsendable result"))
            except Exception:
                return
        # an error holds its traceback, and that holds the whole file: free it before the next
        del reply


def _run_with_helpers(
    passes: Sequence[Pass], src: Path, out: Path | None, options: Options, limits: Limits
) -> PipelineResult:
    with _pages.helpers():
        return run_pipeline(passes, src, out, options=options, limits=limits)


def _exit_with_parent() -> None:
    """End the child as soon as its parent is gone (killed, or the terminal closed), so no
    worker keeps using CPU and memory for nobody."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def watch() -> None:
        parent.join()
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


@contextlib.contextmanager
def _signals_exit() -> Iterator[None]:
    """In the main thread, turn SIGTERM and SIGHUP into SystemExit while a child runs, so the
    parent stops the child and removes its temp folder on the way out."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    names = ("SIGTERM", "SIGHUP")
    old: dict[int, Any] = {}

    def leave(signum: int, frame: object) -> None:
        raise SystemExit(128 + signum)

    for name in names:
        num = getattr(signal, name, None)
        if num is not None:
            with contextlib.suppress(ValueError, OSError):
                old[num] = signal.signal(num, leave)
    try:
        yield
    finally:
        for num, handler in old.items():
            with contextlib.suppress(ValueError, OSError):
                signal.signal(num, handler)


def _start_tracker() -> None:
    """Start Python's resource tracker without its warning. It frees what the helpers of a
    child that was stopped leave behind (``fixes._pages``), and says so on stderr."""
    if os.name != "posix":
        return  # there is none
    if getattr(sys, "frozen", False):
        # the desktop engine only knows the tracker by the options it always has, and is quiet
        # by itself (tools/build_bundle.py)
        resource_tracker.ensure_running()
        return
    quiet = "ignore:resource_tracker"
    sys.warnoptions.append(quiet)  # it gets the options of this process when it starts
    try:
        resource_tracker.ensure_running()
    finally:
        sys.warnoptions.remove(quiet)


def _stop(proc: BaseProcess) -> None:
    if proc.is_alive():
        proc.terminate()
        proc.join(_GRACE)
    if proc.is_alive():
        proc.kill()
    proc.join()


def _seconds(value: float) -> str:
    return f"{value:g}"


def _mode_for(dst: Path) -> int:
    try:
        return stat.S_IMODE(dst.stat().st_mode)
    except OSError:
        umask = os.umask(0)
        os.umask(umask)
        return 0o666 & ~umask


class Worker:
    """A child process that runs the pipeline for one file after another.

    Use it as a context manager. The child starts with the first file. After a timeout, a death
    or an unexpected error it is stopped and the next file gets a new one. :attr:`starts` counts
    the children started and :attr:`pid` is the pid of the current one."""

    def __init__(self, passes: Sequence[Pass]) -> None:
        self._passes = passes
        self._proc: BaseProcess | None = None
        self._conn: Connection | None = None  # replies from the child
        self._tasks_out: Connection | None = None  # tasks to the child
        self._tasks = 0
        self._stack = contextlib.ExitStack()
        self.starts = 0

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    def __enter__(self) -> Worker:
        self._stack.enter_context(_signals_exit())
        return self

    def __exit__(self, *exc: object) -> None:
        try:
            self._discard()
        finally:
            self._stack.close()

    def stop(self) -> None:
        """Stop the child. The next file would start a new one."""
        self._discard()

    def _ensure(self) -> tuple[Connection, Connection]:
        if self._proc is not None and (
            self._tasks >= RECYCLE_EVERY or not self._proc.is_alive()  # killed while idle
        ):
            self._discard()
        if self._proc is None or self._conn is None or self._tasks_out is None:
            ctx = multiprocessing.get_context("spawn")
            _start_tracker()
            # Two one-way pipes (a duplex one is a socket on Linux and macOS).
            task_recv, task_send = ctx.Pipe(duplex=False)
            reply_recv, reply_send = ctx.Pipe(duplex=False)
            proc = ctx.Process(target=_child, args=(task_recv, reply_send, self._passes))
            try:
                proc.start()
            except BaseException:
                for c in (task_recv, task_send, reply_recv, reply_send):
                    c.close()
                raise
            task_recv.close()
            reply_send.close()  # so that recv() sees the end of the pipe if the child dies
            self._proc, self._conn, self._tasks_out, self._tasks = (
                proc,
                reply_recv,
                task_send,
                0,
            )
            self.starts += 1
        return self._tasks_out, self._conn

    def _discard(self) -> int | None:
        """Stop the child, if any. Returns its exit code."""
        proc = self._proc
        conns = (self._conn, self._tasks_out)
        self._proc = self._conn = self._tasks_out = None
        for c in conns:
            if c is not None:
                with contextlib.suppress(Exception):
                    c.close()
        if proc is None:
            return None
        _stop(proc)
        return proc.exitcode

    def run(
        self,
        src: Path,
        dst: Path | None,
        *,
        options: Options,
        limits: Limits,
        timeout: float | None,
        clobber: bool = True,
        earlier: Stamp | None = None,
    ) -> PipelineResult:
        """Like :func:`run_isolated`, in this worker's child. Without ``clobber``, an existing
        ``dst`` is left as it is and :class:`NameTaken` is raised, unless it still is the file
        that ``earlier`` describes. That is checked right before the move."""
        if dst is not None and dst.resolve() == src.resolve():
            raise ValueError("output path must differ from input path")
        auto = timeout is not None and math.isnan(timeout)
        limit = BASE_SECONDS if auto else timeout
        workdir = Path(tempfile.mkdtemp(dir=dst.parent, prefix=".pdfremedy-")) if dst else None
        out = workdir / "out.pdf" if workdir else None
        try:
            answer: tuple[str, object] | None = None
            timed_out = False
            clean = False
            code: int | None = None
            try:
                cancel.check()
                tx, conn = self._ensure()
                start = time.monotonic()
                proc = self._proc
                assert proc is not None  # noqa: S101  (_ensure made it)
                with cancel.killing(proc.kill):
                    try:
                        tx.send((src, out, options, limits, auto))
                        while answer is None:
                            left = (
                                None
                                if limit is None
                                else max(0.0, start + limit - time.monotonic())
                            )
                            if not conn.poll(left):
                                timed_out = True
                                break
                            message = conn.recv()
                            if message[0] == "pages":
                                pages = message[1]
                                limit = BASE_SECONDS + SECONDS_PER_PAGE * (
                                    pages if isinstance(pages, int) else 0
                                )
                            else:
                                answer = message
                    except (EOFError, OSError):
                        answer = None
                clean = answer is not None
            finally:
                if not clean:  # timeout, death, or an exit while the child is busy
                    code = self._discard()
            if timed_out:
                raise TimedOut(f"processing took longer than {_seconds(limit or 0)} s (--timeout)")
            if answer is None:
                raise WorkerStopped(f"the worker process stopped (exit {code})")
            self._tasks += 1
            payload = answer[1]
            if isinstance(payload, BaseException):
                if not isinstance(payload, (Rejected, pikepdf.PdfError)):
                    self._discard()  # out of memory, a crash...: the next file starts clean
                raise payload
            if not isinstance(payload, PipelineResult):
                if answer[0] == "unsendable":
                    self._discard()  # unknown state: do not reuse it
                raise WorkerError(str(payload))
            if dst is not None and out is not None:
                if os.name == "posix":
                    with contextlib.suppress(OSError):
                        out.chmod(_mode_for(dst))
                if clobber or (earlier is not None and earlier.fits(dst)):
                    out.replace(dst)  # atomic (os.replace)
                else:
                    publish_new(out, dst)
                return replace(payload, output_path=dst)
            return payload
        finally:
            if workdir is not None:
                shutil.rmtree(workdir, ignore_errors=True)


def run_isolated(
    passes: Sequence[Pass],
    src: Path,
    dst: Path | None,
    *,
    options: Options,
    limits: Limits,
    timeout: float | None,
) -> PipelineResult:
    """Like :func:`run_pipeline`, in a child process that is stopped after ``timeout`` seconds
    (None = no limit, :data:`AUTO` = 120 s plus 5 s per page, the pages counted by the child).
    A timeout raises :class:`Rejected`; nothing is written."""
    if dst is not None and dst.resolve() == src.resolve():
        raise ValueError("output path must differ from input path")
    with Worker(passes) as worker:
        return worker.run(src, dst, options=options, limits=limits, timeout=timeout)

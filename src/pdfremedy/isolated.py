"""Run the pipeline in a child process with a time limit.

A hostile file can keep a pass busy for minutes or hours. The child writes only inside a private
temp folder next to the output. The parent moves the result into place when the child finished
well, and removes the folder in every case, so a timeout or a crash leaves nothing behind.
The "spawn" start method behaves the same on Linux, macOS and Windows.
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
import tempfile
import threading
import time
from collections.abc import Iterator, Sequence
from dataclasses import replace
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any

import pikepdf

from pdfremedy.core.guards import Limits, check_size
from pdfremedy.core.model import Options, Pass, Rejected
from pdfremedy.core.pipeline import PipelineResult, run_pipeline

BASE_SECONDS = 120.0
SECONDS_PER_PAGE = 5.0
_GRACE = 5.0  # seconds to wait after terminate() before kill()
AUTO = math.nan  # timeout value meaning "120 s plus 5 s per page"


class WorkerStopped(RuntimeError):
    """The child ended without an answer (for example, killed for lack of memory)."""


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


def _child(
    conn: Connection,
    passes: Sequence[Pass],
    src: Path,
    out: Path | None,
    options: Options,
    limits: Limits,
    count_pages: bool,
) -> None:
    _exit_with_parent()
    if count_pages:
        with contextlib.suppress(Exception):
            conn.send(("pages", _page_count(src, limits)))
    try:
        reply: tuple[str, object] = (
            "ok",
            run_pipeline(passes, src, out, options=options, limits=limits),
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
        with contextlib.suppress(Exception):
            conn.send(("unsendable", "unsendable result"))
    finally:
        conn.close()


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
    with _signals_exit():
        return _run(passes, src, dst, options=options, limits=limits, timeout=timeout)


def _run(
    passes: Sequence[Pass],
    src: Path,
    dst: Path | None,
    *,
    options: Options,
    limits: Limits,
    timeout: float | None,
) -> PipelineResult:
    auto = timeout is not None and math.isnan(timeout)
    limit = BASE_SECONDS if auto else timeout
    workdir = Path(tempfile.mkdtemp(dir=dst.parent, prefix=".pdfremedy-")) if dst else None
    out = workdir / "out.pdf" if workdir else None
    try:
        ctx = multiprocessing.get_context("spawn")
        recv, send = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_child, args=(send, passes, src, out, options, limits, auto))
        try:
            proc.start()
            send.close()  # so that recv() sees the end of the pipe if the child dies
            start = time.monotonic()
            answer: tuple[str, object] | None = None
            timed_out = False
            try:
                while answer is None:
                    left = None if limit is None else max(0.0, start + limit - time.monotonic())
                    if not recv.poll(left):
                        timed_out = True
                        break
                    message = recv.recv()
                    if message[0] == "pages":
                        pages = message[1]
                        limit = BASE_SECONDS + SECONDS_PER_PAGE * (
                            pages if isinstance(pages, int) else 0
                        )
                    else:
                        answer = message
            except (EOFError, OSError):
                answer = None
            if timed_out:
                raise Rejected(f"processing took longer than {_seconds(limit or 0)} s (--timeout)")
        finally:
            recv.close()
            _stop(proc)
        if answer is None:
            raise WorkerStopped(f"the worker process stopped (exit {proc.exitcode})")
        payload = answer[1]
        if isinstance(payload, BaseException):
            raise payload
        if not isinstance(payload, PipelineResult):
            raise WorkerError(str(payload))
        if dst is not None and out is not None:
            if os.name == "posix":
                with contextlib.suppress(OSError):
                    out.chmod(_mode_for(dst))
            out.replace(dst)  # atomic (os.replace)
            return replace(payload, output_path=dst)
        return payload
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)

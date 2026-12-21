"""Run the pipeline in a child process with a time limit.

A hostile file can keep a pass busy for minutes or hours. The child writes only inside a private
temp folder next to the output. The parent moves the result into place when the child finished
well, and removes the folder in every case, so a timeout or a crash leaves nothing behind.
The "spawn" start method behaves the same on Linux, macOS and Windows.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import pickle
import shutil
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import replace
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path

import pikepdf

from pdfremedy.core.guards import Limits
from pdfremedy.core.model import Options, Pass, Rejected
from pdfremedy.core.pipeline import PipelineResult, run_pipeline

BASE_SECONDS = 120.0
SECONDS_PER_PAGE = 5.0
_GRACE = 5.0  # seconds to wait after terminate() before kill()


class WorkerStopped(RuntimeError):
    """The child ended without an answer (for example, killed for lack of memory)."""


class WorkerError(Exception):
    """An error from the child that could not be sent as itself."""

    def __init__(self, type_name: str) -> None:
        super().__init__(type_name)
        self.type_name = type_name


def auto_timeout(file: Path) -> float:
    """120 s plus 5 s per page. If the page count cannot be read, 120 s."""
    try:
        with pikepdf.open(file) as pdf:
            pages = len(pdf.pages)
    except Exception:
        return BASE_SECONDS
    return BASE_SECONDS + SECONDS_PER_PAGE * pages


def _child(
    conn: Connection,
    passes: Sequence[Pass],
    src: Path,
    out: Path | None,
    options: Options,
    limits: Limits,
) -> None:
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
    (None = no limit). A timeout raises :class:`Rejected`; nothing is written."""
    workdir = Path(tempfile.mkdtemp(dir=dst.parent, prefix=".pdfremedy-")) if dst else None
    out = workdir / "out.pdf" if workdir else None
    try:
        ctx = multiprocessing.get_context("spawn")
        recv, send = ctx.Pipe(duplex=False)
        proc = ctx.Process(target=_child, args=(send, passes, src, out, options, limits))
        try:
            proc.start()
            send.close()  # so that recv() sees the end of the pipe if the child dies
            answer: tuple[str, object] | None = None
            try:
                if recv.poll(timeout):
                    answer = recv.recv()
            except (EOFError, OSError):
                answer = None
            else:
                if answer is None:
                    raise Rejected(
                        f"processing took longer than {_seconds(timeout or 0)} s (--timeout)"
                    )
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

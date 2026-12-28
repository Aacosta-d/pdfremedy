"""Do one thing in a second thread while the main one waits for something else (ADR 0022).

veraPDF checks the input file while the passes run on it: both only read it. On a machine
without the memory or the processors for both, it waits for its turn as before.
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from collections.abc import Callable
from typing import Generic, TypeVar

from pdfremedy import cancel

T = TypeVar("T")

MIN_MEMORY = 7 * 1024**3
"""Bytes in the machine. The passes take up to 2.5 GB for the largest files, veraPDF 2 GB."""
MIN_PROCESSORS = 4
GRACE = 3.0
"""Seconds an unwanted check may still take before it is stopped: it is mostly shorter than
starting veraPDF again."""


def memory() -> int:
    """The bytes of memory in this machine, or 0 if it does not say."""
    if sys.platform == "win32":

        class Status(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_uint32),
                ("load", ctypes.c_uint32),
                ("total", ctypes.c_uint64),
                ("others", ctypes.c_uint64 * 6),
            ]

        status = Status(length=ctypes.sizeof(Status))
        done = ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
        return int(status.total) if done else 0
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError):
        return 0


def roomy() -> bool:
    return (os.cpu_count() or 1) >= MIN_PROCESSORS and memory() >= MIN_MEMORY


class Ahead(Generic[T]):
    """``work`` starts now, if the machine has room, and :meth:`result` waits for it. Leaving
    the block stops work that nobody waited for. Work that is not ``wanted`` does not start."""

    def __init__(self, work: Callable[[], T], wanted: bool = True) -> None:
        self._work, self._wanted = work, wanted
        self._scope = cancel.Scope()
        self._thread: threading.Thread | None = None
        self._value: list[T] = []
        self._error: BaseException | None = None

    def __enter__(self) -> Ahead[T]:
        if self._wanted and roomy():
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()
        return self

    def _run(self) -> None:
        try:
            with self._scope.here():
                self._value.append(self._work())
        except BaseException as e:  # raised again by result()
            self._error = e

    def result(self) -> T:
        if self._thread is None:
            return self._work()
        self._thread.join()
        if self._error is not None:
            raise self._error
        return self._value[0]

    def __exit__(self, *exc: object) -> None:
        if self._thread is None:
            return
        try:
            self._thread.join(GRACE)
        finally:
            self._scope.stop()
            self._thread.join()

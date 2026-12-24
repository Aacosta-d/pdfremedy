"""Stopping a job from another thread (``pdfremedy engine``).

The main thread is almost always waiting for a child process: the worker that runs the passes,
or veraPDF. :func:`cancel` kills the child, which ends the wait, and the main thread then raises
:class:`Cancelled` and cleans up on its way out. Nothing here does anything in a normal run.
"""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Iterator


class Cancelled(BaseException):
    """The job was cancelled. Not an ``Exception``: a file's error handling must not catch it."""


_lock = threading.RLock()
_cancelled = threading.Event()
_kills: list[Callable[[], object]] = []
armed = False
"""True while a job that can be cancelled is running."""


def arm() -> None:
    global armed
    _cancelled.clear()
    armed = True


def disarm() -> None:
    global armed
    _cancelled.clear()
    armed = False


def cancel() -> None:
    with _lock:
        if not armed:  # the job is over already
            return
        _cancelled.set()
        for kill in _kills:
            with contextlib.suppress(Exception):
                kill()


def cancelled() -> bool:
    return _cancelled.is_set()


def check() -> None:
    if _cancelled.is_set():
        raise Cancelled


@contextlib.contextmanager
def killing(kill: Callable[[], object]) -> Iterator[None]:
    """Around a wait for a child that ``kill`` ends. Raises :class:`Cancelled` afterwards if the
    job was cancelled, whatever the wait gave."""
    with _lock:
        _kills.append(kill)
        if _cancelled.is_set():
            kill()
    try:
        yield
    finally:
        with _lock:
            _kills.remove(kill)
        check()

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


class Scope:
    """Work in one thread that can be stopped alone, whether or not there is a job to cancel."""

    def __init__(self) -> None:
        self.stopped = threading.Event()
        self.kills: list[Callable[[], object]] = []

    @contextlib.contextmanager
    def here(self) -> Iterator[None]:
        """What this thread does inside belongs to the scope."""
        _local.scope = self
        try:
            yield
        finally:
            _local.scope = None

    def stop(self) -> None:
        with _lock:
            self.stopped.set()
            for kill in self.kills:
                with contextlib.suppress(Exception):
                    kill()


_local = threading.local()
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


def _scope() -> Scope | None:
    return getattr(_local, "scope", None)


def can_stop() -> bool:
    """True if what this thread does now may be stopped from another one."""
    return armed or _scope() is not None


def cancelled() -> bool:
    scope = _scope()
    return _cancelled.is_set() or (scope is not None and scope.stopped.is_set())


def check() -> None:
    if cancelled():
        raise Cancelled


@contextlib.contextmanager
def killing(kill: Callable[[], object]) -> Iterator[None]:
    """Around a wait for a child that ``kill`` ends. Raises :class:`Cancelled` afterwards if the
    job was cancelled, whatever the wait gave."""
    scope = _scope()
    lists = [_kills] if scope is None else [_kills, scope.kills]
    with _lock:
        for kills in lists:
            kills.append(kill)
        if cancelled():
            kill()
    try:
        yield
    finally:
        with _lock:
            for kills in lists:
                kills.remove(kill)
        check()

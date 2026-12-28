"""Read the pages of a long file in several processes.

Reading text with pdfminer is most of the time spent on a long PDF, and what is on one page does
not depend on the others. A reader is a function ``read(source, wanted)`` that yields
``(page index, result)`` in page order; here its pages are dealt out in runs to a few processes
and the results come back in the same order. The answer is the same as from one process.

Only the child of ``isolated`` does this (:func:`helpers`): a new process runs the main module
again, which a program that uses pdfremedy as a library may not expect. If the processes cannot
be started or one dies, the pages still missing are read here.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import threading
from collections import deque
from collections.abc import Callable, Generator, Iterator, Mapping
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from itertools import islice
from pathlib import Path
from typing import Any

MIN_PAGES = 40  # below this, starting the processes costs more than it saves
MAX_HELPERS = 4  # each one takes up to 250 MB
RUN = 24  # pages read at a time by one process
AHEAD = 2  # runs waiting for each process, so that results do not pile up in memory

Reader = Callable[[Path, dict[int, Any]], Iterator[tuple[int, Any]]]


class _Helpers:
    def __init__(self, count: int) -> None:
        self.count = count
        self.pool: ProcessPoolExecutor | None = None

    def start(self) -> ProcessPoolExecutor:
        if self.pool is None:
            self.pool = ProcessPoolExecutor(
                self.count, multiprocessing.get_context("spawn"), initializer=_exit_with_parent
            )
        return self.pool

    def stop(self) -> None:
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)
            self.pool = None


_helpers: _Helpers | None = None


def _processors() -> int:
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:  # not on macOS or Windows
        return os.cpu_count() or 1


@contextlib.contextmanager
def helpers(count: int | None = None) -> Generator[None]:
    """Let :func:`read` use other processes inside this block. They start when first needed."""
    global _helpers
    if count is None:
        count = min(MAX_HELPERS, _processors() - 1)
    before = _helpers
    _helpers = mine = _Helpers(count) if count > 1 else None
    try:
        yield
    finally:
        _helpers = before
        if mine is not None:
            mine.stop()


def _exit_with_parent() -> None:
    """End this process as soon as the one that started it is gone, for example killed at the
    time limit."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return

    def watch() -> None:
        parent.join()
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()


def _run(reader: Reader, source: Path, wanted: dict[int, Any]) -> list[tuple[int, Any]]:
    return list(reader(source, wanted))


def read(reader: Reader, source: Path, wanted: Mapping[int, Any]) -> Iterator[tuple[int, Any]]:
    """What ``reader(source, wanted)`` yields. ``wanted`` maps a page index to what the reader
    needs to know about the page. ``reader`` must be a function of a module, and must not carry
    anything from one page to the next that changes a result."""
    pages = dict(sorted(wanted.items()))
    if _helpers is None or len(pages) < MIN_PAGES:
        yield from reader(source, pages)
        return
    items = iter(pages.items())
    runs = iter(lambda: dict(islice(items, RUN)), {})
    waiting: deque[tuple[dict[int, Any], Future[list[tuple[int, Any]]] | None]] = deque()
    pool: ProcessPoolExecutor | None = None
    with contextlib.suppress(OSError, BrokenProcessPool):
        pool = _helpers.start()
    try:
        while True:
            while len(waiting) < _helpers.count * AHEAD and (run := next(runs, None)) is not None:
                future = None
                if pool is not None:
                    try:
                        future = pool.submit(_run, reader, source, run)
                    except (OSError, RuntimeError):  # a broken pool is a RuntimeError
                        pool = None
                waiting.append((run, future))
            if not waiting:
                return
            run, future = waiting.popleft()
            found = None
            if future is not None:
                try:
                    found = future.result()
                except BrokenProcessPool:  # a process died: carry on here
                    pool = None
                    _helpers.stop()
            yield from reader(source, run) if found is None else found
    finally:
        for _, future in waiting:
            if future is not None:
                future.cancel()

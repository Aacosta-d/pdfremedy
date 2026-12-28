"""Read the pages of a long file in several processes.

Reading text with pdfminer is most of the time spent on a long PDF, and what is on one page does
not depend on the others. A reader is a function ``read(source, wanted)`` that yields
``(page index, result)`` in page order; here its pages are dealt out in runs to a few processes
and the results come back in the same order. The answer is the same as from one process.

A helper reads the file the run started with. A pass that asks about the content of a page as
it is now sends :func:`contents_of` along, and the helper compares it with its own copy: a pass
that writes content always gives the page a new stream. A new stream that :func:`wrote` was told
about goes along too, so that the helper can read that instead.

Only the child of ``isolated`` does this (:func:`helpers`): a new process runs the main module
again, which a program that uses pdfremedy as a library may not expect. If the processes cannot
be started or one dies, the pages still missing are read here.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import threading
import zlib
from collections import deque
from collections.abc import Callable, Generator, Iterator, Mapping
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from typing import Any, TypeVar

import pikepdf
from pdfminer.pdfpage import PDFPage

from pdfremedy.fixes._util import get

MIN_PAGES = 40  # below this, starting the processes costs more than it saves
MAX_HELPERS = 4  # each one takes up to 250 MB
RUN = 24  # pages read at a time by one process
AHEAD = 2  # runs waiting for each process, so that results do not pile up in memory

Asked = TypeVar("Asked")
Reader = Callable[[Path, dict[int, Any]], Iterator[tuple[int, Any]]]


class _Helpers:
    def __init__(self, count: int) -> None:
        self.count = count
        self.pool: ProcessPoolExecutor | None = None
        self.written: set[tuple[int, int]] = set()

    def start(self) -> ProcessPoolExecutor:
        if self.pool is None:
            self.pool = ProcessPoolExecutor(
                self.count, multiprocessing.get_context("spawn"), initializer=_start_helper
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


def _start_helper() -> None:
    global _files
    _files = {}
    _exit_with_parent()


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


class _File:
    """A file a helper keeps open between runs of pages."""

    def __init__(self) -> None:
        self.pdf: pikepdf.Pdf | None = None
        self.pages: list[PDFPage] | None = None
        self.error: Exception | None = None  # what stopped pdfminer after ``pages``


_files: dict[Path, _File] | None = None  # only in a helper


def miner_pages(source: Path) -> Iterator[PDFPage]:
    """The pages of a file, for pdfminer."""
    if _files is None:
        with source.open("rb") as fh:
            yield from PDFPage.get_pages(fh, check_extractable=False)
        return
    file = _files.setdefault(source, _File())
    if file.pages is None:
        file.pages = []
        try:
            # left open: the pages read from it until the helper ends
            for page in PDFPage.get_pages(source.open("rb"), check_extractable=False):
                file.pages.append(page)
        except Exception as e:
            file.error = e
    try:
        yield from file.pages
        if file.error is not None:
            raise file.error
    finally:
        if file.pages:  # what pdfminer read of each page would pile up
            file.pages[0].doc._cached_objs.clear()  # pyright: ignore[reportPrivateUsage]
            file.pages[0].doc._parsed_objs.clear()  # pyright: ignore[reportPrivateUsage]


@contextlib.contextmanager
def opened(source: Path) -> Generator[pikepdf.Pdf]:
    """The file, for pikepdf. Not to be changed."""
    if _files is None:
        with pikepdf.open(source) as pdf:
            yield pdf
        return
    file = _files.setdefault(source, _File())
    if file.pdf is None:
        file.pdf = pikepdf.open(source)
    yield file.pdf


@dataclass(frozen=True)
class Contents:
    """What tells the content of a page from what it was in the file."""

    page: tuple[int, int]
    streams: tuple[tuple[int, int], ...]
    data: bytes | None = None
    """The content itself, compressed, when a pass wrote it."""


def wrote(stream: pikepdf.Stream) -> None:
    """Remember that a pass made ``stream``, compressed with zlib, the content of a page."""
    if _helpers is not None:
        _helpers.written.add(stream.objgen)


def contents_of(page: Any) -> Contents | None:
    """The object numbers of a page and its content streams, to know it again. None if one of
    them has no number."""
    value = get(page, "/Contents")
    streams = list(value) if isinstance(value, pikepdf.Array) else [value]
    if not all(isinstance(s, pikepdf.Stream) for s in streams):
        return None
    ogs = tuple(s.objgen for s in streams)
    if (0, 0) in ogs or page.objgen == (0, 0):
        return None
    data = None
    if _helpers is not None and len(ogs) == 1 and ogs[0] in _helpers.written:
        data = streams[0].read_raw_bytes()
    return Contents(page.objgen, ogs, data)


def content_now(pdf: pikepdf.Pdf, index: int, contents: Contents) -> Any:
    """In a helper: what to parse to read the page as it is now, or None if this copy of the
    file does not have it."""
    page = pdf.pages[index]
    if page.obj.objgen != contents.page:
        return None
    if contents.data is not None:
        return pikepdf.Stream(pdf, zlib.decompress(contents.data))
    return page if contents_of(page.obj) == contents else None


def in_parallel(count: int) -> bool:
    """Whether :func:`read` would use other processes for ``count`` pages."""
    return _helpers is not None and count >= MIN_PAGES


def _run(reader: Reader, source: Path, wanted: dict[int, Any]) -> list[tuple[int, Any]]:
    return list(reader(source, wanted))


def read(reader: Reader, source: Path, wanted: Mapping[int, Any]) -> Iterator[tuple[int, Any]]:
    """What ``reader(source, wanted)`` yields. ``wanted`` maps a page index to what the reader
    needs to know about the page. ``reader`` must be a function of a module, and must not carry
    anything from one page to the next that changes a result."""
    pages = dict(sorted(wanted.items()))
    if _helpers is None or not in_parallel(len(pages)):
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


def each(
    reader: Reader, source: Path, wanted: Mapping[int, Asked | None], here: Callable[[int], Any]
) -> Iterator[tuple[int, Any]]:
    """``(index, result)`` for every page in ``wanted``, in page order: what a helper found or,
    if there is none, ``here(index)``. A helper is not asked about a page that maps to None."""
    asked = {index: what for index, what in wanted.items() if what is not None}
    found = read(reader, source, asked) if in_parallel(len(asked)) else iter(())
    ahead = next(found, None)
    for index in sorted(wanted):
        result = None
        if ahead is not None and ahead[0] == index:
            result = ahead[1]
            ahead = next(found, None)
        yield index, here(index) if result is None else result

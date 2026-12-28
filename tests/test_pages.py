"""Reading the pages of a long file in several processes gives what one process gives."""

from __future__ import annotations

import multiprocessing
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_link, add_page, new_pdf, save, tagged_at, text_at
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import Context
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY, _artifact_chars, _pages, artifacts_graphics
from pdfremedy.fixes.artifacts_graphics import compressed, set_content

PAGES = _pages.MIN_PAGES + 20


def _numbers(source: Path, wanted: dict[int, Any]) -> Iterator[tuple[int, Any]]:
    for index, what in wanted.items():
        yield index, (what, os.getpid())


def _dies(source: Path, wanted: dict[int, Any]) -> Iterator[tuple[int, Any]]:
    if multiprocessing.parent_process() is not None and 30 in wanted:
        os._exit(3)
    yield from _numbers(source, wanted)


def _raises(source: Path, wanted: dict[int, Any]) -> Iterator[tuple[int, Any]]:
    yield from _numbers(source, wanted)
    raise ValueError("no")


def _none_for_odd(source: Path, wanted: dict[int, Any]) -> Iterator[tuple[int, Any]]:
    for index in wanted:
        yield index, None if index % 2 else "helper"


def _content(source: Path, wanted: dict[int, Any]) -> Iterator[tuple[int, Any]]:
    with _pages.opened(source) as pdf:
        for index, contents in wanted.items():
            content = _pages.content_now(pdf, index, contents)
            found = None
            if content is not None:
                found = [str(i.operator) for i in pikepdf.parse_content_stream(content)]
            yield index, found


WANTED = {i: i * i for i in range(PAGES)}


def test_the_pages_come_back_in_order_from_other_processes() -> None:
    with _pages.helpers(2):
        found = list(_pages.read(_numbers, Path("x"), dict(reversed(WANTED.items()))))
    assert [(i, what) for i, (what, _) in found] == list(WANTED.items())
    assert os.getpid() not in {pid for _, (_, pid) in found}


@pytest.mark.parametrize("count", [1, 2])
def test_a_short_file_or_one_processor_starts_nothing(count: int) -> None:
    wanted = WANTED if count == 1 else {0: 0}
    with _pages.helpers(count):
        assert {pid for _, (_, pid) in _pages.read(_numbers, Path("x"), wanted)} == {os.getpid()}


def test_nothing_starts_unless_it_was_allowed() -> None:
    assert not _pages.in_parallel(10_000)
    with _pages.helpers(2):
        assert _pages.in_parallel(10_000)
    assert not _pages.in_parallel(10_000)


def test_pages_are_read_here_when_a_process_dies() -> None:
    with _pages.helpers(2):
        found = list(_pages.read(_dies, Path("x"), WANTED))
        assert [(i, what) for i, (what, _) in found] == list(WANTED.items())
        # and later passes get new ones
        again = list(_pages.read(_numbers, Path("x"), WANTED))
    assert [i for i, _ in again] == list(WANTED)
    assert os.getpid() not in {pid for _, (_, pid) in again}


def test_an_error_in_a_reader_is_raised_here() -> None:
    with _pages.helpers(2), pytest.raises(ValueError, match="no"):
        list(_pages.read(_raises, Path("x"), WANTED))


def test_each_asks_here_for_what_a_helper_does_not_know() -> None:
    wanted = {**WANTED, 0: None}
    with _pages.helpers(2):
        found = dict(_pages.each(_none_for_odd, Path("x"), wanted, lambda i: f"here {i}"))
    assert list(found) == list(WANTED)
    assert found[0] == "here 0" and found[1] == "here 1" and found[2] == "helper"
    alone = dict(_pages.each(_none_for_odd, Path("x"), wanted, lambda i: f"here {i}"))
    assert set(alone.values()) == {f"here {i}" for i in WANTED}


def test_a_helper_reads_the_page_as_it_is_now(tmp_path: Path) -> None:
    pdf = new_pdf()
    for _ in range(PAGES):
        add_page(pdf, "q Q")
    source = save(pdf, tmp_path / "a.pdf")
    with pikepdf.open(source) as now, _pages.helpers(2):
        set_content(now, 3, compressed(b"BT ET"))  # known: the content goes along
        now.pages[4].obj.Contents = now.make_stream(b"n")  # written by someone else
        now.pages[5].obj.Contents = Array([])  # no stream at all
        del now.pages[6]  # every later page is another one
        wanted = {}
        for index, page in enumerate(now.pages):
            contents = _pages.contents_of(page.obj)
            assert contents is not None
            wanted[index] = contents
        found = dict(_pages.read(_content, source, wanted))
    assert found[0] == ["q", "Q"]
    assert found[3] == ["BT", "ET"]
    assert found[4] is None and found[5] is None
    assert all(found[i] is None for i in range(6, len(found)))


def test_content_without_a_number_cannot_be_told_apart() -> None:
    pdf = new_pdf()
    page = add_page(pdf, "q Q")
    page.obj.Contents = 7
    assert _pages.contents_of(page.obj) is None


def _document(tagged: bool) -> pikepdf.Pdf:
    """Pages with text, links without a tag, table lines and, if tagged, a row that holds
    lines as content, so that one pass writes a page before another reads it."""
    pdf = new_pdf()
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    pdf.Root.Lang = pikepdf.String("en")
    tables: list[Any] = []
    nums: list[Any] = []

    def elem(tag: str, parent: Any, **extra: Any) -> Any:
        return pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name(f"/{tag}"), P=parent, **extra)
        )

    for number in range(PAGES):
        words = f"See https://example.com/{number} for part {number}"
        lines = "72 690 300 .5 re f 72 640 m 372 640 l S"
        if not tagged:
            add_page(pdf, f"{text_at(72, 700, words)} {lines} {text_at(72, 600, 'More text')}")
            continue
        ruled = "/P <</MCID 1>> BDC 72 600 200 .5 re f EMC" if number % 3 else ""
        under = tagged_at(2, 22, 145, "Read more", "TD")
        page = add_page(pdf, f"{tagged_at(0, 72, 700, words, 'TD')} {ruled} {lines} {under}")
        add_link(pdf, number)
        table = elem("Table", root)
        row = elem("TR", table)
        kids = [elem("TD", row, Pg=page.obj, K=Array([0, 2]))]
        if ruled:
            kids.append(elem("Span", row, Pg=page.obj, K=1))
        row.K = Array(kids)
        table.K = Array([row])
        tables.append(table)
        nums += [number, pdf.make_indirect(Array([kids[0], kids[-1], kids[0]]))]
        page.obj.StructParents = number
    if tagged:
        root.K = Array(tables)
        root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array(nums)))
        root.ParentTreeNextKey = PAGES
        pdf.Root.StructTreeRoot = root
    return pdf


@pytest.mark.parametrize("tagged", [True, False])
def test_the_whole_pipeline_writes_the_same_file(tmp_path: Path, tagged: bool) -> None:
    source = save(_document(tagged), tmp_path / "in.pdf")
    results: list[Any] = []
    for count in (1, 2):
        out = tmp_path / f"{count}.pdf"
        with _pages.helpers(count):
            got = run_pipeline([make() for make in REGISTRY.values()], source, out)
        results.append((out.read_bytes(), got.results))
    assert results[0] == results[1]
    changed = {name for name, r in results[0][1].items() if r.changes}
    if tagged:
        assert {"row-graphics", "artifacts-graphics", "link-contents"} <= changed
    else:
        assert "tag-basic" in changed


def test_the_limit_on_text_is_the_same(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = new_pdf()
    for _ in range(PAGES):
        add_page(pdf, text_at(72, 700, "x" * 50))
    source = save(pdf, tmp_path / "a.pdf")
    ids = {i: page.obj.objgen[0] for i, page in enumerate(pikepdf.open(source).pages)}
    monkeypatch.setattr(_artifact_chars, "MAX_CHARS_PER_DOCUMENT", 50 * 45)
    alone = _artifact_chars.read_chars(source, ids)
    with _pages.helpers(2):
        helped = _artifact_chars.read_chars(source, ids)
    assert list(alone) == list(helped) == list(range(45))


def test_helpers_are_gone_after_the_block() -> None:
    before = {p.pid for p in multiprocessing.active_children()}
    with _pages.helpers(2):
        list(_pages.read(_numbers, Path("x"), WANTED))
        assert {p.pid for p in multiprocessing.active_children()} - before
    assert not {p.pid for p in multiprocessing.active_children()} - before


def _waits(source: Path, wanted: dict[int, Any]) -> Iterator[tuple[int, Any]]:
    (source / str(os.getpid())).touch()
    time.sleep(60)
    yield from _numbers(source, wanted)


@pytest.mark.skipif(os.name != "posix", reason="asks for a process by its number")
def test_helpers_end_when_the_process_that_started_them_is_killed(tmp_path: Path) -> None:
    script = (
        "from pathlib import Path\n"
        "from pdfremedy.fixes import _pages\n"
        "import test_pages\n"
        "if __name__ == '__main__':\n"
        "    with _pages.helpers(2):\n"
        f"        here = Path({str(tmp_path)!r})\n"
        "        list(_pages.read(test_pages._waits, here, test_pages.WANTED))\n"
    )
    main = tmp_path / "main.py"
    main.write_text(script)
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).parent)}
    proc = subprocess.Popen([sys.executable, str(main)], env=env, stderr=subprocess.DEVNULL)

    def until(true: Callable[[], bool]) -> bool:
        end = time.monotonic() + 30
        while not true() and time.monotonic() < end:
            time.sleep(0.1)
        return true()

    def alive(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True

    try:
        assert until(lambda: len([p for p in tmp_path.iterdir() if p.name.isdigit()]) == 2)
        pids = [int(p.name) for p in tmp_path.iterdir() if p.name.isdigit()]
    finally:
        proc.kill()
        proc.wait()
    assert until(lambda: not any(alive(pid) for pid in pids))


def test_a_form_on_every_page_counts_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = new_pdf()
    inner = pdf.make_stream(b"q Q " * 200, Type=Name.XObject, Subtype=Name.Form, BBox=[0, 0, 9, 9])
    form = pdf.make_stream(
        b"q Q " * 300 + b"/I Do",
        Type=Name.XObject,
        Subtype=Name.Form,
        BBox=[0, 0, 9, 9],
        Resources=Dictionary(XObject=Dictionary(I=inner)),
    )
    for _ in range(PAGES):
        add_page(pdf, "10 10 500 1 re f /F Do").obj.Resources.XObject = Dictionary(F=form)
    source = save(pdf, tmp_path / "a.pdf")
    # one process needs 3 a page and 1,001 for the forms
    for limit in (3 * PAGES + 1001, 3 * PAGES + 1000, 1000):
        monkeypatch.setattr(artifacts_graphics, "MAX_DOCUMENT_OPERATORS", limit)
        found: list[Any] = []
        for count in (1, 2):
            with pikepdf.open(source) as opened, _pages.helpers(count):
                pages, skipped = artifacts_graphics.analyse(opened, Context(source))
                found.append(([(p.index, p.scan, p.decorative) for p in pages], skipped))
        assert found[0] == found[1]
        assert bool(found[0][1]) == (limit != 3 * PAGES + 1001)

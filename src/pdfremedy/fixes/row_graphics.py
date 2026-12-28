"""Take table lines and cell shading out of the structure of table rows (7.2-10)."""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _pages
from pdfremedy.fixes._artifact_scan import (
    FRAME_MIN,
    MAX_DOCUMENT_OPERATORS,
    MAX_OPERATORS,
    Budget,
    PageScan,
)
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._decorate import (
    Candidate,
    Edit,
    Hold,
    Tree,
    check_owner,
    mcid_of,
    read_tree,
    remove,
    slots_of,
    write_pages,
)
from pdfremedy.fixes._structtree import TreeUnreadable, element_role, role_map
from pdfremedy.fixes._table_rules import scan_paths
from pdfremedy.fixes._util import inherited, struct_root

_CELLS = ("/TH", "/TD")
_BUILD = frozenset("m l c v y h re".split())  # noqa: SIM905
_PAINT = frozenset("S s f F f* B B* b b*".split())  # noqa: SIM905
# what else a sequence may hold: nothing that shows anything
_STATE = frozenset("q Q cm w J j M d ri i gs CS cs SC SCN sc scn G g RG rg K k W W*".split())  # noqa: SIM905


@dataclass
class _Page:
    opened: dict[int, list[int]]  # where each MCID begins
    good: set[int]  # the MCIDs whose sequence only draws table lines and shading
    why: dict[int, str]  # why the others do not


def _ruling(scan: PageScan) -> set[int]:
    """Where the paths that are table lines or cell shading end: thin lines and rectangles,
    and larger rectangles filled (shading) or only stroked (borders)."""

    def wide(box: tuple[float, float, float, float]) -> bool:
        return min(box[2] - box[0], box[3] - box[1]) > FRAME_MIN

    ends = {span.end for span in [*scan.thin, *scan.tiny, *scan.frames]}
    ends |= {span.end for span, label in scan.left_spans if label in ("short", "sliver")}
    ends |= {s.end for s in scan.boxes if s.start in scan.fills and wide(s.bbox)}
    return ends


def _read_page(instructions: list[Any], resources: Any, budget: Budget) -> _Page:
    scan, kept = scan_paths(instructions, resources, budget)
    if scan.problem is not None:
        raise Hold("the page content could not be read")
    ruling = {kept[end] for end in _ruling(scan)}

    opened: dict[int, list[int]] = {}
    why: dict[int, str] = {}
    good: set[int] = set()
    stack: list[int | None] = []
    target: int | None = None  # the MCID of the outermost sequence, the only kind we can change
    path = False
    pattern = [False, False]  # fill and stroke paint with a pattern
    saved: list[list[bool]] = []
    for i, instr in enumerate(instructions):
        plain = isinstance(instr, pikepdf.ContentStreamInstruction)
        op = str(instr.operator) if plain else ""
        if op in ("BMC", "BDC"):
            mcid = mcid_of(instr, resources)
            if mcid is not None:
                opened.setdefault(mcid, []).append(i)
            if target is not None:
                why[target] = "it has marked content inside"
            if not stack and mcid is not None:
                target = mcid
                if path:
                    why[mcid] = "a path crosses its start"
            elif mcid is not None:
                why[mcid] = "it is inside other marked content"
            stack.append(mcid)
            continue
        if op == "EMC":
            if not stack:
                raise Hold("the page content could not be read")
            stack.pop()
            if not stack and target is not None:
                if path:
                    why[target] = "a path crosses its end"
                if target not in why:
                    good.add(target)
                target = None
            continue
        if op == "q":
            saved.append(list(pattern))
        elif op == "Q" and saved:
            pattern = saved.pop()
        elif op in ("g", "rg", "k", "cs", "sc", "scn", "G", "RG", "K", "CS", "SC", "SCN"):
            named = op in ("scn", "SCN") and any(
                isinstance(o, pikepdf.Name) for o in instr.operands
            )
            pattern[op[0].isupper()] = named
        if op in _BUILD:
            path = True
        elif op in _PAINT or op == "n":
            path = False
        if target is None:
            continue
        if op in _PAINT:
            if i not in ruling:
                why[target] = "it draws something other than table lines and shading"
            elif any(pattern):
                why[target] = "it paints with a pattern"
        elif op not in _BUILD and op not in _STATE and op != "n":
            why[target] = "it shows more than lines and shading"
    if stack:
        raise Hold("the page content could not be read")
    return _Page(opened, good, why)


def _read_run(
    source: Path, wanted: dict[int, _pages.Contents]
) -> Iterator[tuple[int, tuple[_Page | str, int] | None]]:
    with _pages.opened(source) as pdf:
        for number, contents in wanted.items():
            found = None
            with contextlib.suppress(Exception):
                content = _pages.content_now(pdf, number, contents)
                if content is not None:
                    found = _read_content(content, pdf.pages[number], MAX_OPERATORS)
            yield number, found


def _read_content(content: Any, page: pikepdf.Page, allowed: int) -> tuple[_Page | str, int]:
    """What the page holds, or why it cannot be read, and how many operators were read."""
    budget = Budget(allowed)
    found: _Page | str
    try:
        instructions = list(pikepdf.parse_content_stream(content))
        found = _read_page(instructions, inherited(page.obj, "/Resources"), budget)
    except ScanLimit:
        found = "the page has too much content to read"
    except Exception:
        found = "the page content could not be read"
    return found, allowed - max(budget.left, 0)


def _proven(
    cand: Candidate,
    tree: Tree,
    pages: dict[int, _Page],
    slots: dict[int, Any],
    failed: dict[int, str],
) -> None:
    for number, mcid in cand.marks:
        if number in failed:
            raise Hold(failed[number])
        page = pages[number]
        if tree.uses[number, mcid] != 1 or len(page.opened.get(mcid, ())) != 1:
            raise Hold("its marked content is not used exactly once")
        if mcid not in page.good:
            raise Hold(page.why.get(mcid, "its marked content could not be followed"))
        check_owner(tree, slots, (number, mcid))


class RowGraphicsPass:
    """Make table lines and cell shading that are tagged as content of a row into artifacts
    (PDF/UA-1 7.2-10).

    For an element directly in a ``TR`` that is not a ``TH`` or ``TD``, whatever its name, and
    that holds only marked content which draws thin lines and rectangles, filled cell
    rectangles, cell borders, or nothing: each sequence becomes ``/Artifact``, its place in the
    ``/ParentTree`` becomes null and the element is removed. No drawing operator changes.

    Left alone and reported: text, images, forms, shadings, patterns and other shapes, an
    element with ``/Alt``, ``/ActualText``, ``/E``, ``/ID`` or an object reference, marked
    content used twice or nested, and a page or ``/ParentTree`` that cannot be read.
    """

    name: ClassVar[str] = "row-graphics"
    rules: ClassVar[tuple[str, ...]] = ("7.2-10",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        ogs = [page.obj.objgen for page in pdf.pages]
        times = Counter(ogs)
        index = {og: n for n, og in enumerate(ogs) if times[og] == 1}
        roles = role_map(root)

        def wanted(row: Any, kids: list[Any]) -> list[Any]:
            if element_role(row, roles) != "/TR":
                return []
            return [kid for kid in kids if element_role(kid, roles) not in (None, *_CELLS)]

        try:
            tree = read_tree(root, index, wanted)
            if not tree.candidates:
                return self._result(0, tree.held)
            slots = slots_of(pdf, root)
        except (Hold, TreeUnreadable) as exc:
            return PassResult(pending=(Note(f"Table rows left alone: {exc}."),))

        pages, failed = self._pages(pdf, ctx, {n for c in tree.candidates for n, _ in c.marks})
        ready: list[Candidate] = []
        for cand in tree.candidates:
            try:
                _proven(cand, tree, pages, slots, failed)
                ready.append(cand)
            except Hold as hold:
                tree.held[str(hold)] += 1

        edits: dict[int, Edit] = {}
        for cand in ready:
            for number, mcid in cand.marks:
                edits.setdefault(number, Edit()).artifacts.append(pages[number].opened[mcid][0])
            remove(cand, slots)
        write_pages(pdf, ctx, edits)
        return self._result(len(ready), tree.held)

    @staticmethod
    def _pages(
        pdf: pikepdf.Pdf, ctx: Context, wanted: set[int]
    ) -> tuple[dict[int, _Page], dict[int, str]]:
        bounds = bounds_of(pdf, ctx)
        left = MAX_DOCUMENT_OPERATORS
        pages: dict[int, _Page] = {}
        failed: dict[int, str] = {}
        asked: dict[int, _pages.Contents | None] = {}
        for number in sorted(wanted):
            if bounds.problem([number]) is not None:
                failed[number] = "the page has too much content to read"
            else:
                asked[number] = _pages.contents_of(pdf.pages[number].obj)

        def here(number: int) -> tuple[_Page | str, int]:
            page = pdf.pages[number]
            return _read_content(page, page, min(MAX_OPERATORS, left))

        for number, (found, spent) in _pages.each(_read_run, ctx.source, asked, here):
            if spent > left:  # the document did not have that much left
                found, spent = "the page has too much content to read", left
            left -= spent
            if isinstance(found, str):
                failed[number] = found
            else:
                pages[number] = found
        return pages, failed

    @staticmethod
    def _result(done: int, held: Counter[str]) -> PassResult:
        changes = (
            (Note(f"Marked the lines and shading of {done} table row part(s) as decoration."),)
            if done
            else ()
        )
        pending = tuple(
            Note(f"{n} part(s) of table rows left alone: {reason}.")
            for reason, n in sorted(held.items())
        )
        return PassResult(changes, pending)

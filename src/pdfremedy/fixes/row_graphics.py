"""Take table lines and cell shading out of the structure of table rows (7.2-10)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._artifact_scan import (
    FRAME_MIN,
    MAX_DOCUMENT_OPERATORS,
    MAX_OPERATORS,
    Budget,
    PageScan,
    scan_page,
)
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._structtree import (
    TreeUnreadable,
    element_role,
    kids_of,
    plain_int,
    read_number_tree,
    role_map,
)
from pdfremedy.fixes._util import get, inherited, is_dict, struct_root
from pdfremedy.fixes.artifacts_graphics import set_content
from pdfremedy.fixes.table_scope import inherited_page

_CELLS = ("/TH", "/TD")
# an element with one of these says something that would be lost, or can be referred to
_KEEP = ("/Alt", "/ActualText", "/E", "/ID")
_BUILD = frozenset("m l c v y h re".split())  # noqa: SIM905
_PAINT = frozenset("S s f F f* B B* b b*".split())  # noqa: SIM905
# what else a sequence may hold: nothing that shows anything
_STATE = frozenset("q Q cm w J j M d ri i gs CS cs SC SCN sc scn G g RG rg K k W W*".split())  # noqa: SIM905
_DROPPED = frozenset(("BMC", "BDC", "EMC", "Do"))  # nothing a path's shape depends on

_Mark = tuple[int, int]  # page index, MCID


class _Hold(Exception):
    """This element stays, for this reason."""


@dataclass
class _Candidate:
    row: Any
    elem: Any
    marks: list[_Mark]


@dataclass
class _Tree:
    candidates: list[_Candidate]
    held: Counter[str]
    uses: Counter[_Mark]  # how often the tree points at each marked content
    owners: dict[_Mark, tuple[int, int]]


def _is_elem(kid: Any) -> bool:
    return is_dict(kid) and get(kid, "/Type") not in (pikepdf.Name.MCR, pikepdf.Name.OBJR)


def _mark(item: Any, page: Any, index: dict[tuple[int, int], int]) -> _Mark | None:
    """The page and MCID an integer or /MCR kid of an element on ``page`` stands for."""
    mcid = plain_int(item)
    if is_dict(item):
        if get(item, "/Type") != pikepdf.Name.MCR or get(item, "/Stm") is not None:
            return None
        mcid = plain_int(get(item, "/MCID"))
        own = get(item, "/Pg")
        page = own if is_dict(own) else page
    if mcid is None or mcid < 0 or not is_dict(page) or page.objgen not in index:
        return None
    return index[page.objgen], mcid


def _contents(elem: Any, index: dict[tuple[int, int], int]) -> list[_Mark]:
    """All the marked content under ``elem``, if it and everything in it may go."""
    marks: list[_Mark] = []
    stack = [elem]
    budget = MAX_TREE_NODES
    while stack:
        node = stack.pop()
        if node.objgen == (0, 0):
            raise _Hold("it cannot be referred to")
        if any(get(node, key) is not None for key in _KEEP):
            raise _Hold("it has a description, replacement text or an identifier")
        kids = kids_of(node)
        budget -= 1 + len(kids)
        if budget < 0:
            raise _Hold("it is too large")
        page = inherited_page(node)
        for kid in kids:
            if _is_elem(kid):
                stack.append(kid)
                continue
            mark = _mark(kid, page, index)
            if mark is None:
                raise _Hold("it holds more than marked content of a known page")
            marks.append(mark)
    return marks


def _read(root: Any, roles: dict[str, str], index: dict[tuple[int, int], int]) -> _Tree:
    tree = _Tree([], Counter(), Counter(), {})
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [root]
    budget = MAX_TREE_NODES
    while stack:
        elem = stack.pop()
        kids = kids_of(elem)
        budget -= 1 + len(kids)
        if budget < 0:
            raise _Hold("the structure tree is too large")
        row = element_role(elem, roles) == "/TR"
        page = inherited_page(elem)
        for kid in kids:
            if isinstance(kid, pikepdf.Array):
                raise _Hold("the structure tree has a list inside a list")
            if not _is_elem(kid):
                mark = _mark(kid, page, index)
                if mark is not None:
                    tree.uses[mark] += 1
                    tree.owners[mark] = elem.objgen
                continue
            if kid.objgen != (0, 0):
                if kid.objgen in seen:
                    raise _Hold("the structure tree holds an element twice")
                seen.add(kid.objgen)
            stack.append(kid)
            if row and element_role(kid, roles) not in (None, *_CELLS):
                try:
                    tree.candidates.append(_Candidate(elem, kid, _contents(kid, index)))
                except _Hold as hold:
                    tree.held[str(hold)] += 1
    return tree


@dataclass
class _Page:
    instructions: list[Any]
    opened: dict[int, list[int]]  # where each MCID begins
    good: set[int]  # the MCIDs whose sequence only draws table lines and shading
    why: dict[int, str]  # why the others do not


def _mcid(instr: Any, resources: Any) -> int | None:
    operands = instr.operands
    if str(instr.operator) != "BDC" or len(operands) != 2:
        return None
    props = operands[1]
    if isinstance(props, pikepdf.Name):
        props = get(get(resources, "/Properties"), str(props))
    return plain_int(get(props, "/MCID"))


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
    kept = [
        i
        for i, instr in enumerate(instructions)
        if not isinstance(instr, pikepdf.ContentStreamInstruction)
        or str(instr.operator) not in _DROPPED
    ]
    scan = scan_page([instructions[i] for i in kept], resources, budget, {})
    if scan.problem is not None:
        raise _Hold("the page content could not be read")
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
            mcid = _mcid(instr, resources)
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
                raise _Hold("the page content could not be read")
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
        raise _Hold("the page content could not be read")
    return _Page(instructions, opened, good, why)


def _slots(pdf: pikepdf.Pdf, root: Any) -> dict[int, Any]:
    """For each page index, its array of the /ParentTree, if no other key uses it."""
    entries = read_number_tree(get(root, "/ParentTree"))
    shared = Counter(
        v.objgen for v in entries.values() if is_dict(v) or isinstance(v, pikepdf.Array)
    )
    keys = [plain_int(get(page.obj, "/StructParents")) for page in pdf.pages]
    times = Counter(keys)
    out: dict[int, Any] = {}
    for number, key in enumerate(keys):
        value = None if key is None or times[key] > 1 else entries.get(key)
        if isinstance(value, pikepdf.Array) and (
            value.objgen == (0, 0) or shared[value.objgen] == 1
        ):
            out[number] = value
    return out


def _proven(
    cand: _Candidate,
    tree: _Tree,
    pages: dict[int, _Page],
    slots: dict[int, Any],
    failed: dict[int, str],
) -> None:
    for number, mcid in cand.marks:
        if number in failed:
            raise _Hold(failed[number])
        page, slot = pages[number], slots.get(number)
        if tree.uses[number, mcid] != 1 or len(page.opened.get(mcid, ())) != 1:
            raise _Hold("its marked content is not used exactly once")
        if mcid not in page.good:
            raise _Hold(page.why.get(mcid, "its marked content could not be followed"))
        owner = tree.owners[number, mcid]
        if (
            slot is None
            or mcid >= len(slot)
            or not is_dict(slot[mcid])
            or slot[mcid].objgen != owner
        ):
            raise _Hold("the /ParentTree does not agree about its marked content")


def _remove(row: Any, elem: Any) -> None:
    kids = [k for k in kids_of(row) if not (is_dict(k) and k.objgen == elem.objgen)]
    row.K = pikepdf.Array(kids)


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
        try:
            tree = _read(root, role_map(root), index)
            if not tree.candidates:
                return self._result(0, tree.held)
            slots = _slots(pdf, root)
        except (_Hold, TreeUnreadable) as exc:
            return PassResult(pending=(Note(f"Table rows left alone: {exc}."),))

        pages, failed = self._pages(pdf, ctx, {n for c in tree.candidates for n, _ in c.marks})
        ready: list[_Candidate] = []
        for cand in tree.candidates:
            try:
                _proven(cand, tree, pages, slots, failed)
                ready.append(cand)
            except _Hold as hold:
                tree.held[str(hold)] += 1

        changed: dict[int, list[int]] = {}
        for cand in ready:
            for number, mcid in cand.marks:
                changed.setdefault(number, []).append(mcid)
                slots[number][mcid] = None
            _remove(cand.row, cand.elem)
        artifact = pikepdf.ContentStreamInstruction(
            [pikepdf.Name.Artifact], pikepdf.Operator("BMC")
        )
        for number, mcids in sorted(changed.items()):
            page = pages[number]
            for mcid in mcids:
                page.instructions[page.opened[mcid][0]] = artifact
            set_content(pdf, number, pikepdf.unparse_content_stream(page.instructions))
        return self._result(len(ready), tree.held)

    @staticmethod
    def _pages(
        pdf: pikepdf.Pdf, ctx: Context, wanted: set[int]
    ) -> tuple[dict[int, _Page], dict[int, str]]:
        bounds = bounds_of(pdf, ctx)
        left = MAX_DOCUMENT_OPERATORS
        pages: dict[int, _Page] = {}
        failed: dict[int, str] = {}
        for number in sorted(wanted):
            if left <= 0 or bounds.problem([number]) is not None:
                failed[number] = "the page has too much content to read"
                continue
            allowed = min(MAX_OPERATORS, left)
            budget = Budget(allowed)
            try:
                page = pdf.pages[number]
                instructions = list(pikepdf.parse_content_stream(page))
                resources = inherited(page.obj, "/Resources")
                pages[number] = _read_page(instructions, resources, budget)
            except ScanLimit:
                failed[number] = "the page has too much content to read"
            except Exception:
                failed[number] = "the page content could not be read"
            left -= allowed - max(budget.left, 0)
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

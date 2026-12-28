"""Take elements that are only decoration out of the structure tree and make their marked
content artifacts. What counts as decoration is up to the pass that asks."""

from __future__ import annotations

import contextlib
from collections import Counter
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes import _pages
from pdfremedy.fixes._content import MAX_TREE_NODES
from pdfremedy.fixes._structtree import is_element, kids_of, plain_int, read_number_tree
from pdfremedy.fixes._util import get, is_dict
from pdfremedy.fixes.artifacts_graphics import compressed, set_content
from pdfremedy.fixes.table_scope import inherited_page

# an element with one of these says something that would be lost, or can be referred to
_KEEP = ("/Alt", "/ActualText", "/E", "/ID")

Mark = tuple[int, int]  # page index, MCID


class Hold(Exception):
    """This element stays, for this reason."""


@dataclass
class Candidate:
    parent: Any
    elem: Any
    marks: list[Mark]


@dataclass
class Tree:
    candidates: list[Candidate]
    held: Counter[str]
    uses: Counter[Mark]  # how often the tree points at each marked content
    owners: dict[Mark, tuple[int, int]]


def _mark(item: Any, page: Any, index: dict[tuple[int, int], int]) -> Mark | None:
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


def _contents(elem: Any, index: dict[tuple[int, int], int]) -> list[Mark]:
    """All the marked content under ``elem``, if it and everything in it may go."""
    marks: list[Mark] = []
    stack = [elem]
    budget = MAX_TREE_NODES
    while stack:
        node = stack.pop()
        if node.objgen == (0, 0):
            raise Hold("it cannot be referred to")
        if any(get(node, key) is not None for key in _KEEP):
            raise Hold("it has a description, replacement text or an identifier")
        kids = kids_of(node)
        budget -= 1 + len(kids)
        if budget < 0:
            raise Hold("it is too large")
        page = inherited_page(node)
        for kid in kids:
            if is_element(kid):
                stack.append(kid)
                continue
            mark = _mark(kid, page, index)
            if mark is None:
                raise Hold("it holds more than marked content of a known page")
            marks.append(mark)
    return marks


def read_tree(
    root: Any, index: dict[tuple[int, int], int], wanted: Callable[[Any, list[Any]], list[Any]]
) -> Tree:
    """Look at the whole tree. ``wanted(element, its element kids)`` are the kids to take out."""
    tree = Tree([], Counter(), Counter(), {})
    seen: set[tuple[int, int]] = set()
    stack: list[tuple[Any, Any]] = [(root, None)]  # an element and the page above it
    budget = MAX_TREE_NODES
    while stack:
        elem, page = stack.pop()
        kids = kids_of(elem)
        budget -= 1 + len(kids)
        if budget < 0:
            raise Hold("the structure tree is too large")
        own = get(elem, "/Pg")
        page = own if is_dict(own) else page
        for kid in kids:
            if isinstance(kid, pikepdf.Array):
                raise Hold("the structure tree has a list inside a list")
            if not is_element(kid):
                mark = _mark(kid, page, index)
                if mark is not None:
                    tree.uses[mark] += 1
                    tree.owners[mark] = elem.objgen
                continue
            if kid.objgen != (0, 0):
                if kid.objgen in seen:
                    raise Hold("the structure tree holds an element twice")
                seen.add(kid.objgen)
            stack.append((kid, page))
        for kid in wanted(elem, [k for k in kids if is_element(k)]):
            try:
                tree.candidates.append(Candidate(elem, kid, _contents(kid, index)))
            except Hold as hold:
                tree.held[str(hold)] += 1
    return tree


def mcid_of(instr: Any, resources: Any) -> int | None:
    operands = instr.operands
    if str(instr.operator) != "BDC" or len(operands) != 2:
        return None
    props = operands[1]
    if isinstance(props, pikepdf.Name):
        props = get(get(resources, "/Properties"), str(props))
    return plain_int(get(props, "/MCID"))


def write_pages(pdf: pikepdf.Pdf, ctx: Context, edits: Mapping[int, list[int]]) -> None:
    """Turn the marked sequences that begin at the instructions ``edits`` lists for each page
    into artifacts."""
    wanted: dict[int, tuple[_pages.Contents, list[int]] | None] = {}
    for number, starts in edits.items():
        contents = _pages.contents_of(pdf.pages[number].obj)
        wanted[number] = None if contents is None else (contents, starts)
    written = _pages.each(
        _write_run, ctx.source, wanted, lambda n: _written(pdf.pages[n], edits[n])
    )
    for number, data in written:
        set_content(pdf, number, data)


def _write_run(
    source: Path, wanted: dict[int, tuple[_pages.Contents, list[int]]]
) -> Iterator[tuple[int, bytes | None]]:
    with _pages.opened(source) as pdf:
        for number, (contents, starts) in wanted.items():
            data = None
            with contextlib.suppress(Exception):
                content = _pages.content_now(pdf, number, contents)
                if content is not None:
                    data = _written(content, starts)
            yield number, data


def _written(content: Any, starts: list[int]) -> bytes:
    instructions = list(pikepdf.parse_content_stream(content))
    artifact = pikepdf.ContentStreamInstruction([pikepdf.Name.Artifact], pikepdf.Operator("BMC"))
    for start in starts:
        instructions[start] = artifact
    return compressed(pikepdf.unparse_content_stream(instructions))


def slots_of(pdf: pikepdf.Pdf, root: Any) -> dict[int, Any]:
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


def check_owner(tree: Tree, slots: dict[int, Any], mark: Mark) -> None:
    """Hold unless the /ParentTree says that ``mark`` belongs to the element that lists it."""
    number, mcid = mark
    slot = slots.get(number)
    if (
        slot is None
        or mcid >= len(slot)
        or not is_dict(slot[mcid])
        or slot[mcid].objgen != tree.owners[mark]
    ):
        raise Hold("the /ParentTree does not agree about its marked content")


def remove(cands: list[Candidate], slots: dict[int, Any]) -> None:
    """Take the elements out of the tree, and their marked content out of the /ParentTree."""
    gone = {cand.elem.objgen for cand in cands}
    done: set[tuple[int, int]] = set()
    for cand in cands:
        for number, mcid in cand.marks:
            if number in slots and mcid < len(slots[number]):
                slots[number][mcid] = None
        if cand.parent.objgen in done:
            continue  # with an earlier kid of the same element
        if cand.parent.objgen != (0, 0):
            done.add(cand.parent.objgen)
        kids = [k for k in kids_of(cand.parent) if not (is_dict(k) and k.objgen in gone)]
        cand.parent.K = pikepdf.Array(kids)

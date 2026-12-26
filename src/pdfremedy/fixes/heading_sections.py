"""Give each /H heading a section of its own when one node holds several (7.4.4-1)."""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._content import MAX_TREE_NODES
from pdfremedy.fixes._structtree import element_role
from pdfremedy.fixes._util import struct_root
from pdfremedy.fixes.heading_levels import (
    check_namespaces,
    checked_role_map,
    is_standard_namespace,
)

_GROUPING = frozenset(("/Document", "/Part", "/Art", "/Sect", "/Div"))
# types that need the parent they have
_BOUND = frozenset(
    f"/{name}"
    for name in "Document Caption TOCI LI Lbl LBody TR TH TD THead TBody TFoot".split()  # noqa: SIM905
)
_NUMBERED = re.compile(r"/H[0-9]+")


class _Hold(Exception):
    """Nothing is changed, for this reason."""


@dataclass
class _Node:
    elem: Any
    items: list[Any]  # its /K
    heads: list[int]  # which of them are /H elements
    grouping: bool  # the structure tree root, or a grouping element


def _items(elem: Any) -> list[Any]:
    kids = elem.get("/K")
    if kids is None:
        return []
    return list(kids) if isinstance(kids, pikepdf.Array) else [kids]


def _is_elem(item: Any) -> bool:
    return isinstance(item, pikepdf.Dictionary) and item.get("/Type") not in (
        pikepdf.Name.MCR,
        pikepdf.Name.OBJR,
    )


def _wrapped(node: _Node) -> int | None:
    """Where the new sections of the node start, or None if it does not get any."""
    return node.heads[0] if node.grouping and len(node.heads) > 1 else None


def _read(root: Any, roles: dict[str, str]) -> tuple[list[_Node], set[tuple[int, int]], bool]:
    """Every node with its /K; the level of each /H before and after the change, as
    (grouping elements above it, the same with the new sections); and whether there are
    numbered headings."""
    nodes: list[_Node] = []
    levels: set[tuple[int, int]] = set()
    numbered = False
    seen: set[tuple[int, int]] = set()
    budget = MAX_TREE_NODES
    stack: list[tuple[Any, bool, int, int]] = [(root, True, 0, 0)]
    while stack:
        elem, grouping, depth, shift = stack.pop()
        items = _items(elem)
        budget -= 1 + len(items)
        if budget < 0:
            raise _Hold("the structure tree is too large")
        roles_of: list[str | None] = []
        for item in items:
            if isinstance(item, pikepdf.Array):
                raise _Hold("the structure tree has a list inside a list")
            if not _is_elem(item):
                roles_of.append(None)
                continue
            if item.objgen != (0, 0):
                if item.objgen in seen:
                    raise _Hold("the structure tree holds an element twice")
                seen.add(item.objgen)
            if "/NS" in item and not is_standard_namespace(item.get("/NS")):
                raise _Hold("the document has tags of another namespace")
            roles_of.append(element_role(item, roles))
        node = _Node(elem, items, [i for i, r in enumerate(roles_of) if r == "/H"], grouping)
        nodes.append(node)
        start = _wrapped(node)
        for i, (item, role) in enumerate(zip(items, roles_of, strict=True)):
            if not _is_elem(item):
                continue
            down = shift + (start is not None and i >= start)
            if role == "/H":
                levels.add((depth, depth + down))
            elif role is not None and _NUMBERED.fullmatch(role):
                numbered = True
            group = role in _GROUPING
            stack.append((item, group, depth + group, down))
    return nodes, levels, numbered


def _check(nodes: list[_Node], levels: set[tuple[int, int]], roles: dict[str, str]) -> None:
    for node in nodes:
        if len(node.heads) < 2:
            continue
        if not node.grouping:
            raise _Hold("the headings are not directly in a section or in the document")
        if node.elem.objgen == (0, 0):
            raise _Hold("their parent element cannot be referred to")
        for item in node.items[node.heads[0] :]:
            if not _is_elem(item):
                raise _Hold("there is content between them that is not in an element")
            if item.objgen == (0, 0):
                raise _Hold("an element next to them cannot be referred to")
            if element_role(item, roles) in _BOUND:
                raise _Hold("an element next to them cannot be moved into a section")
    # equal levels must stay equal and a lower one lower
    after = [new for _, new in sorted(levels)]
    if len({old for old, _ in levels}) != len(levels) or after != sorted(set(after)):
        raise _Hold("new sections would change which heading is above which")


def _wrap(pdf: pikepdf.Pdf, node: _Node) -> None:
    starts = [*node.heads, len(node.items)]
    sections: list[Any] = []
    for start, end in itertools.pairwise(starts):
        section = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.Sect, P=node.elem)
        )
        for item in node.items[start:end]:
            item.P = section
        section.K = pikepdf.Array(node.items[start:end])
        sections.append(section)
    node.elem.K = pikepdf.Array([*node.items[: node.heads[0]], *sections])


class HeadingSectionsPass:
    """Put each ``/H`` of a node that has several into a ``Sect`` of its own (7.4.4-1).

    A document with ``/H`` headings takes the level of a heading from how deep its section is.
    In a ``Document``, ``Part``, ``Art``, ``Sect``, ``Div`` or the structure tree root with two
    or more ``/H`` children, each of them and the elements after it, up to the next, go into a
    new ``Sect`` in the same place. The order of the content stays. Nothing is changed unless
    every such node can be fixed and all headings keep their levels relative to each other.

    Left alone: a document that also has numbered headings, several ``/H`` in another kind of
    element, marked content or an object reference after the first of them, and a tree that
    cannot be read whole.
    """

    name: ClassVar[str] = "heading-sections"
    rules: ClassVar[tuple[str, ...]] = ("7.4.4-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        try:
            try:
                roles = checked_role_map(root)
                check_namespaces(root)
            except Exception as exc:
                raise _Hold("the tag names of the document are redefined or unreadable") from exc
            nodes, levels, numbered = _read(root, roles)
            faulty = [node for node in nodes if len(node.heads) > 1]
            if not faulty:
                return PassResult()
            if numbered:
                raise _Hold("the document also has numbered headings")
            _check(nodes, levels, roles)
        except _Hold as hold:
            return PassResult(pending=(Note(f"Headings without a level left alone: {hold}."),))
        except Exception:
            return PassResult(
                pending=(Note("Headings without a level left alone: the tags cannot be read."),)
            )
        for node in faulty:
            _wrap(pdf, node)
        count = sum(len(node.heads) for node in faulty)
        return PassResult(
            (Note(f"Put {count} heading(s), each with what follows it, in sections of their own."),)
        )

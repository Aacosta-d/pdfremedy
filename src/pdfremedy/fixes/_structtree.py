"""Read, search and edit the structure tree for ``link-struct`` and ``form-struct``. PDFs are
untrusted.

The ``/ParentTree`` is read with a strict walk of our own before anything is changed: pikepdf's
``NumberTree`` reads a tree whose nodes lack ``/Limits`` as empty, and finds nothing in a leaf
whose keys are out of order, so a damaged tree would look like a missing entry. Writes go
through ``NumberTree`` once the walk has accepted the tree.
"""

from __future__ import annotations

import contextlib
from typing import Any, cast

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit
from pdfremedy.fixes._util import MAX_DEPTH, MCR, OBJR, get, is_dict

MAX_PARENT_NODES = 200_000
MAX_PARENT_ENTRIES = 5_000_000
MAX_PARENT_DEPTH = 32
MAX_ROLES = 10_000
MAX_ROLE_STEPS = 256
_TYPES = "structure types"  # in Context.cache


class TreeUnreadable(Exception):
    """The number tree is damaged or too big to read completely."""


def plain_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def read_number_tree(node: Any) -> dict[int, Any]:
    """Every key and value of a number tree. Raises :class:`TreeUnreadable` if a node is not a
    dictionary, a leaf has an odd or unordered ``/Nums``, a non-root node has no valid
    ``/Limits``, keys fall outside their node's ``/Limits``, a node is visited twice, or a cap
    is reached."""
    entries: dict[int, Any] = {}
    order: list[int] = []
    seen: set[tuple[int, int]] = set()
    nodes = 0

    def walk(node: Any, depth: int, is_root: bool) -> None:
        nonlocal nodes
        nodes += 1
        if nodes > MAX_PARENT_NODES or depth > MAX_PARENT_DEPTH:
            raise TreeUnreadable("the /ParentTree is too large or too deep")
        if not is_dict(node):
            raise TreeUnreadable("a /ParentTree node is not a dictionary")
        og = node.objgen
        if og != (0, 0):
            if og in seen:
                raise TreeUnreadable("the /ParentTree visits a node twice")
            seen.add(og)
        limits: tuple[int, int] | None = None
        raw = get(node, "/Limits")
        if raw is not None:
            if not isinstance(raw, pikepdf.Array) or len(raw) != 2:
                raise TreeUnreadable("a /ParentTree node has bad /Limits")
            lo, hi = plain_int(raw[0]), plain_int(raw[1])
            if lo is None or hi is None or lo > hi:
                raise TreeUnreadable("a /ParentTree node has bad /Limits")
            limits = (lo, hi)
        elif not is_root:
            raise TreeUnreadable("a /ParentTree node has no /Limits")
        before = len(order)
        kids = get(node, "/Kids")
        nums = get(node, "/Nums")
        if kids is not None:
            if nums is not None or not isinstance(kids, pikepdf.Array) or len(kids) == 0:
                raise TreeUnreadable("a /ParentTree node has bad /Kids")
            for kid in kids:
                walk(kid, depth + 1, False)
        elif nums is not None:
            if not isinstance(nums, pikepdf.Array) or len(nums) % 2:
                raise TreeUnreadable("a /ParentTree leaf has bad /Nums")
            for i in range(0, len(nums), 2):
                key = plain_int(nums[i])
                value = nums[i + 1]
                if key is None:
                    raise TreeUnreadable("a /ParentTree leaf has a bad key or value")
                if order and key <= order[-1]:
                    raise TreeUnreadable("the /ParentTree keys are not in order")
                if len(order) >= MAX_PARENT_ENTRIES:
                    raise TreeUnreadable("the /ParentTree has too many entries")
                order.append(key)
                entries[key] = value
        elif not is_root:
            raise TreeUnreadable("a /ParentTree node has no /Kids or /Nums")
        if (
            limits is not None
            and len(order) > before
            and (order[before] < limits[0] or order[-1] > limits[1])
        ):
            raise TreeUnreadable("keys of the /ParentTree fall outside their /Limits")

    walk(node, 0, True)
    return entries


def role_map(root: Any) -> dict[str, str]:
    """The structure tree's /RoleMap as ``{"/Custom": "/Standard"}``. Entries that are not
    names are ignored."""
    out: dict[str, str] = {}
    raw = get(root, "/RoleMap")
    if not is_dict(raw):
        return out
    try:
        for count, key in enumerate(raw.keys()):
            if count >= MAX_ROLES:
                break
            value = raw.get(key)
            if isinstance(value, pikepdf.Name):
                out[str(key)] = str(value)
    except Exception:
        return {}
    return out


def resolve_role(name: str, roles: dict[str, str]) -> str:
    """Follow the role map from ``name`` until it names no further mapping. A cycle stops at
    the name where it closes."""
    seen: set[str] = set()
    for _ in range(MAX_ROLE_STEPS):
        if name in seen or name not in roles:
            break
        seen.add(name)
        name = roles[name]
    return name


def element_role(elem: Any, roles: dict[str, str]) -> str | None:
    """The standard type of a structure element (``/Link``, ``/P``...), or None if its /S is
    not a name that can be read."""
    kind = get(elem, "/S")
    if not isinstance(kind, pikepdf.Name):
        return None
    try:
        return resolve_role(str(kind), roles)
    except UnicodeDecodeError:
        return None


def kids_of(elem: Any) -> list[Any]:
    kids = get(elem, "/K")
    if kids is None:
        return []
    return items_of(kids) if isinstance(kids, pikepdf.Array) else [kids]


def items_of(array: Any) -> list[Any]:
    """``list(array)``, five times sooner."""
    return list(array.as_list())


def is_element(kid: Any) -> bool:
    """True for a kid of an element that is an element too, not a reference to content."""
    return is_dict(kid) and get(kid, "/Type") not in (MCR, OBJR)


def is_objr_for(item: Any, annot_og: tuple[int, int]) -> bool:
    if not is_dict(item) or get(item, "/Type") != OBJR:
        return False
    target = get(item, "/Obj")
    return is_dict(target) and target.objgen == annot_og


def find_objr_parents(root: Any, wanted: set[tuple[int, int]]) -> dict[tuple[int, int], Any]:
    """For each annotation in ``wanted``, the first structure element (in document order)
    whose /K holds an /OBJR for it. One bounded walk over the tree; raises ``ScanLimit``."""
    found: dict[tuple[int, int], Any] = {}
    visited: set[tuple[int, int]] = set()
    stack: list[Any] = [root]
    nodes = 0
    while stack and len(found) < len(wanted):
        elem = stack.pop()
        nodes += 1
        if nodes > MAX_TREE_NODES:
            raise ScanLimit("structure tree too large")
        og = elem.objgen
        if og != (0, 0):
            if og in visited:
                continue
            visited.add(og)
        children: list[Any] = []
        for item in kids_of(elem):
            if not is_dict(item):
                continue
            kind = get(item, "/Type")
            if kind == OBJR:
                target = get(item, "/Obj")
                if is_dict(target) and target.objgen in wanted:
                    found.setdefault(target.objgen, elem)
            elif kind != pikepdf.Name.MCR:
                children.append(item)
        stack.extend(reversed(children))
    return found


def read_parent_tree(root: Any, role: str) -> tuple[Any, dict[int, Any], dict[str, str]]:
    """``(/ParentTree, its entries, the role map)`` of a tree that is safe to edit. Raises
    :class:`TreeUnreadable`, with the reason, if there is no /ParentTree, it cannot be read
    completely or the role map changes what ``role`` means."""
    tree_dict = get(root, "/ParentTree")
    if not is_dict(tree_dict):
        raise TreeUnreadable("the document has no /ParentTree")
    try:
        entries = read_number_tree(tree_dict)
    except TreeUnreadable as exc:
        raise TreeUnreadable(f"{exc}, so the tree was not changed") from exc
    roles = role_map(root)
    if resolve_role(role, roles) != role:
        raise TreeUnreadable(f"the /RoleMap changes what {role} means")
    return tree_dict, entries, roles


class ParentTreeEditor:
    """Writes to a ``/ParentTree`` that :func:`read_parent_tree` accepted, and hands out free
    ``/StructParent`` keys."""

    def __init__(
        self, pdf: pikepdf.Pdf, root: Any, tree_dict: Any, entries: dict[int, Any]
    ) -> None:
        self.pdf = pdf
        self.root = root
        self.tree_dict = tree_dict
        self.entries = entries
        self.tree = pikepdf.NumberTree(tree_dict)
        self.next_key = self._first_free_key()
        self.grew = False

    def _first_free_key(self) -> int:
        top = max(self.entries, default=-1)
        for page in self.pdf.pages:
            key = plain_int(get(page.obj, "/StructParents"))
            if key is not None:
                top = max(top, key)
            annots = get(page.obj, "/Annots")
            if isinstance(annots, pikepdf.Array):
                for annot in annots:
                    sp = plain_int(get(annot, "/StructParent"))
                    if sp is not None:
                        top = max(top, sp)
        declared = plain_int(get(self.root, "/ParentTreeNextKey")) or 0
        return max(declared, top + 1)

    def new_key(self) -> int:
        key = self.next_key
        self.next_key += 1
        self.grew = True
        return key

    def set_entry(self, key: int, elem: Any) -> None:
        if get(self.tree_dict, "/Kids") is None and get(self.tree_dict, "/Nums") is None:
            self.tree_dict["/Nums"] = pikepdf.Array()  # an empty tree: pikepdf needs a leaf
        self.tree[key] = elem
        self.entries[key] = elem

    def finish(self) -> None:
        if self.grew:
            self.root.ParentTreeNextKey = self.next_key


def own_page(elem: Any) -> tuple[int, int] | None:
    """The page an element's own /Pg names, or the nearest ancestor's."""
    seen: set[tuple[int, int]] = set()
    node = elem
    for _ in range(MAX_DEPTH):
        if not is_dict(node):
            return None
        pg = get(node, "/Pg")
        if is_dict(pg) and pg.objgen != (0, 0):
            return pg.objgen
        if node.objgen != (0, 0):
            if node.objgen in seen:
                return None
            seen.add(node.objgen)
        node = get(node, "/P")
    return None


def refers_to(
    item: Any, mcids: set[int], page_og: tuple[int, int], owner_page: tuple[int, int] | None
) -> bool:
    """True if the kid ``item`` of an element is marked content ``mcids`` of the page."""
    if isinstance(item, int) and not isinstance(item, bool):
        return item in mcids and owner_page == page_og
    if not is_dict(item) or get(item, "/Type") != pikepdf.Name.MCR:
        return False
    if get(item, "/Stm") is not None:
        return False
    mcid = plain_int(get(item, "/MCID"))
    pg = get(item, "/Pg")
    own = pg.objgen if is_dict(pg) and pg.objgen != (0, 0) else owner_page
    return mcid in mcids and own == page_og


def types_in(root: Any, ctx: Context) -> frozenset[str] | None:
    """The names of the types of all the elements, looked up once per run: most documents have
    none of what a pass looks for. None if the tree is too large. Only for types that no pass
    adds."""
    if _TYPES not in ctx.cache:
        ctx.cache[_TYPES] = _types_in(root)
    return cast("frozenset[str] | None", ctx.cache[_TYPES])


def _types_in(root: Any) -> frozenset[str] | None:
    found: set[str] = set()
    seen: set[tuple[int, int]] = set()
    stack = [root]
    left = MAX_TREE_NODES
    while stack:
        elem = stack.pop()
        kind = get(elem, "/S")
        if isinstance(kind, pikepdf.Name):
            with contextlib.suppress(UnicodeDecodeError):  # no type a pass knows
                found.add(str(kind))
        kids = kids_of(elem)
        left -= 1 + len(kids)
        if left < 0:
            return None
        for kid in kids:
            if isinstance(kid, int) or not is_element(kid):
                continue
            if kid.objgen != (0, 0):
                if kid.objgen in seen:
                    continue
                seen.add(kid.objgen)
            stack.append(kid)
    return frozenset(found)

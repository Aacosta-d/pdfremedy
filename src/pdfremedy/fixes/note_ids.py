"""Give footnotes the identifier the standard asks for (7.9-1)."""

from __future__ import annotations

from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._content import MAX_TREE_NODES
from pdfremedy.fixes._structtree import (
    element_role,
    is_element,
    kids_of,
    resolve_role,
    role_map,
    types_in,
)
from pdfremedy.fixes._util import get, is_dict, struct_root

PREFIX = "pdfremedy-note-"


class NoteIdsPass:
    """Add an ``/ID`` to every ``Note`` that has none, and list it in the ``/IDTree``.

    The identifier only has to be there and be the only one of its kind (PDF/UA-1 7.9): it is
    a name for programs, and no reader shows it. An ``/ID`` that is already there is kept, also
    when two notes have the same one, since something may refer to it. An ``/IDTree`` that
    cannot be read is left alone, and then no note gets an identifier.
    """

    name: ClassVar[str] = "note-ids"
    rules: ClassVar[tuple[str, ...]] = ("7.9-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        roles = role_map(root)
        if not any(resolve_role(t, roles) == "/Note" for t in types_in(root, ctx) or ()):
            return PassResult()
        notes, used = _elements(root, roles)
        if not notes:
            return PassResult()
        try:
            ids = get(root, "/IDTree")
            tree = pikepdf.NameTree(ids) if is_dict(ids) else None
            listed: set[bytes] = set() if tree is None else {_bytes(key) for key in tree}
            if tree is not None and not listed and (get(ids, "/Names") or get(ids, "/Kids")):
                raise ValueError("a damaged tree reads as empty")
            used |= listed
            if tree is None:
                tree = pikepdf.NameTree.new(pdf)
                root.IDTree = tree.obj
            number = 0
            for elem in notes:
                number += 1
                while f"{PREFIX}{number}".encode() in used:
                    number += 1
                name = f"{PREFIX}{number}"
                tree[name] = elem
                elem.ID = pikepdf.String(name)
        except (pikepdf.PdfError, ValueError, TypeError, RuntimeError):
            why = "Footnotes left without an identifier: the list of identifiers cannot be read."
            return PassResult(pending=(Note(why),))
        return PassResult((Note(f"Gave {len(notes)} footnote(s) an identifier."),))


def _bytes(key: Any) -> bytes:
    return key.encode("utf-8", "surrogateescape") if isinstance(key, str) else bytes(key)


def _elements(root: Any, roles: dict[str, str]) -> tuple[list[Any], set[bytes]]:
    """The notes with no identifier, in reading order, and every identifier in the tree."""
    notes: list[Any] = []
    used: set[bytes] = set()
    seen: set[tuple[int, int]] = set()
    stack = [root]
    left = MAX_TREE_NODES
    while stack and left > 0:
        elem = stack.pop()
        left -= 1
        own = get(elem, "/ID")
        if isinstance(own, pikepdf.String):
            used.add(bytes(own))
        elif own is None and elem.objgen != (0, 0) and element_role(elem, roles) == "/Note":
            notes.append(elem)
        for kid in reversed(kids_of(elem)):
            if isinstance(kid, int) or not is_element(kid) or kid.objgen in seen:
                continue
            if kid.objgen != (0, 0):
                seen.add(kid.objgen)
            stack.append(kid)
    return notes, used

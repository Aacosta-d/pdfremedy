"""Keep list items to a label and a body (7.2-20)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._content import MAX_TREE_NODES
from pdfremedy.fixes._structtree import element_role, kids_of, resolve_role, role_map
from pdfremedy.fixes._util import get, is_dict, struct_root
from pdfremedy.fixes.table_scope import inherited_page

_PARTS = ("/Lbl", "/LBody")
# what can go into an LBody: nothing that needs another parent, and no unknown type
_MOVABLE = frozenset(
    f"/{name}"
    for name in (  # noqa: SIM905
        "P Span Div L Table Figure Form Formula Link Annot Reference Note Quote BlockQuote "
        "BibEntry Code"
    ).split()
)
# an LBody with one of these reads that text in place of what is inside it
_REPLACES = ("/ActualText", "/Alt", "/E")


class _Hold(Exception):
    """This list item is not changed, for this reason."""


class _Unreadable(Exception):
    """The tree cannot be read whole, so nothing is changed."""


@dataclass
class _Plan:
    item: Any  # the LI
    kids: list[Any]
    body: int | None  # where the LBody is, or None to make one
    head: range  # to the start of the body
    tail: range  # to the end of the body


def _is_elem(kid: Any) -> bool:
    return is_dict(kid) and get(kid, "/Type") not in (pikepdf.Name.MCR, pikepdf.Name.OBJR)


def _list_items(root: Any, roles: dict[str, str]) -> list[Any]:
    """Every LI element, in one bounded walk."""
    found: list[Any] = []
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [root]
    budget = MAX_TREE_NODES
    while stack:
        elem = stack.pop()
        kids = kids_of(elem)
        budget -= 1 + len(kids)
        if budget < 0:
            raise _Unreadable("the structure tree is too large")
        elements: list[Any] = []
        for kid in kids:
            if isinstance(kid, pikepdf.Array):
                raise _Unreadable("the structure tree has a list inside a list")
            if not _is_elem(kid):
                continue
            if kid.objgen != (0, 0):
                if kid.objgen in seen:
                    raise _Unreadable("the structure tree holds an element twice")
                seen.add(kid.objgen)
            if element_role(kid, roles) == "/LI":
                found.append(kid)
            elements.append(kid)
        stack.extend(reversed(elements))
    return found


def _takes_page(elem: Any) -> bool:
    """True if some content under ``elem`` takes its page from above it."""
    stack, budget = [elem], MAX_TREE_NODES
    while stack:
        node = stack.pop()
        if get(node, "/Pg") is not None:
            continue
        for kid in kids_of(node):
            budget -= 1
            if _is_elem(kid):
                stack.append(kid)
            elif get(kid, "/Pg") is None:
                return True
        if budget < 0:
            return True
    return False


def _plan(item: Any, roles: dict[str, str]) -> _Plan | None:
    """What has to move in one LI; None if it holds no other element than Lbl and LBody."""
    kids = kids_of(item)
    types = [element_role(kid, roles) if _is_elem(kid) else "" for kid in kids]
    others = [i for i, kind in enumerate(types) if kind not in ("", *_PARTS)]
    if not others:
        return None
    if any(types[i] is None for i in others):
        raise _Hold("an element in it has no valid type")
    if any(types[i] not in _MOVABLE for i in others):
        raise _Hold("it holds an element that cannot go into the body of a list item")
    bodies = [i for i, kind in enumerate(types) if kind == "/LBody"]
    if len(bodies) > 1:
        raise _Hold("it has more than one body")
    if item.objgen == (0, 0) or any(kids[i].objgen == (0, 0) for i in [*others, *bodies]):
        raise _Hold("an element in it cannot be referred to")
    if not bodies:
        first, end = others[0], others[-1] + 1
        if others != list(range(first, end)) or "/Lbl" in types[first:]:
            raise _Hold("it has no body and what would be its body is not in one piece")
        return _Plan(item, kids, None, range(first, end), range(0))
    body = bodies[0]
    if any(get(kids[body], key) is not None for key in _REPLACES):
        raise _Hold("the text of its body is replaced, which would hide what moves into it")
    start, end = body, body + 1
    while start and start - 1 in others:
        start -= 1
    while end in others:
        end += 1
    if len(others) != end - start - 1:
        raise _Hold("moving its content into the body would change the reading order")
    if (
        is_dict(get(kids[body], "/Pg"))
        and inherited_page(item) is None
        and any(_takes_page(kids[i]) for i in others)
    ):
        raise _Hold("the page of its content would change")
    return _Plan(item, kids, body, range(start, body), range(body + 1, end))


def _moved(plan: _Plan, body: Any, elems: list[Any]) -> list[Any]:
    """The elements, now children of ``body``, each on the page it was on before."""
    page = inherited_page(plan.item)
    new_page = get(body, "/Pg")
    for elem in elems:
        if (
            get(elem, "/Pg") is None
            and page is not None
            and is_dict(new_page)
            and new_page.objgen != page.objgen
        ):
            elem.Pg = page
        elem.P = body
    return elems


def _apply(pdf: pikepdf.Pdf, plan: _Plan) -> None:
    kids, head, tail = plan.kids, plan.head, plan.tail
    if plan.body is None:
        body = pdf.make_indirect(
            pikepdf.Dictionary(Type=pikepdf.Name.StructElem, S=pikepdf.Name.LBody, P=plan.item)
        )
        body.K = pikepdf.Array(_moved(plan, body, [kids[i] for i in head]))
        new = [*kids[: head.start], body, *kids[head.stop :]]
    else:
        body = kids[plan.body]
        old = kids_of(body)
        before = _moved(plan, body, [kids[i] for i in head])
        after = _moved(plan, body, [kids[i] for i in tail])
        body.K = pikepdf.Array([*before, *old, *after])
        start = head.start
        stop = max(tail.stop, plan.body + 1)
        new = [*kids[:start], body, *kids[stop:]]
    plan.item.K = pikepdf.Array(new)


class ListItemsPass:
    """Move what a list item holds beside its label and body into the body (7.2-20).

    An element that stands right before the ``LBody`` goes to the start of it, one right after
    it (or in a run after it) to its end. A list item with no ``LBody`` gets a new one around
    those elements, if they stand together and after the ``Lbl``. The order of the content
    never changes, and marked content listed directly in the ``LI`` stays where it is.

    Left alone and reported: two ``LBody``, an element that would have to cross a ``Lbl`` or
    marked content, an ``LI`` or table part inside an ``LI``, an unknown type, and an ``LBody``
    with replacement text.
    """

    name: ClassVar[str] = "list-items"
    rules: ClassVar[tuple[str, ...]] = ("7.2-20",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        roles = role_map(root)
        if resolve_role("/LBody", roles) != "/LBody":
            return PassResult()
        try:
            items = _list_items(root, roles)
        except _Unreadable as exc:
            return PassResult(pending=(Note(f"List items left alone: {exc}."),))
        held: Counter[str] = Counter()
        done = 0
        for item in items:
            try:
                plan = _plan(item, roles)
                if plan is not None:
                    _apply(pdf, plan)
                    done += 1
            except _Hold as hold:
                held[str(hold)] += 1
        changes = (
            (Note(f"Moved extra content of {done} list item(s) into the item's body."),)
            if done
            else ()
        )
        pending = tuple(
            Note(f"{n} list item(s) left alone: {reason}.") for reason, n in sorted(held.items())
        )
        return PassResult(changes, pending)

"""Find the pages of the structure elements in which a rule fails. Not in ``fixes.REGISTRY``:
it changes nothing and runs after veraPDF."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes._structtree import kids_of
from pdfremedy.fixes._util import MCR, OBJR, get, is_dict
from pdfremedy.fixes.table_scope import inherited_page

MAX_ELEMENTS = 200_000  # looked at in one file


class WherePass:
    """Find the page of the structure elements in ``Options.elements``. Changes nothing."""

    name: ClassVar[str] = "where"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        numbers = {page.obj.objgen: n for n, page in enumerate(pdf.pages, 1)}
        left = [MAX_ELEMENTS]
        found: dict[tuple[int, int], int] = {}
        for og in ctx.options.elements:
            page = _first_page(pdf.get_object(og), numbers, left)
            if page is not None:
                found[og] = page
        return PassResult(data=found)


def _first_page(elem: Any, numbers: Mapping[tuple[int, int], int], left: list[int]) -> int | None:
    """The page of the first content in an element, which says its own or has the one of the
    element it is in. An element with no content is on the page it says, or its parents do."""
    if not is_dict(elem):
        return None
    above = inherited_page(elem)
    stack = [(elem, above)]
    seen: set[tuple[int, int]] = set()
    while stack:
        node, page = stack.pop()
        if isinstance(node, int):  # an MCID
            if is_dict(page):
                return numbers.get(page.objgen)
            continue
        if not is_dict(node):
            continue
        if node.objgen != (0, 0):
            if node.objgen in seen:
                continue
            seen.add(node.objgen)
        own = get(node, "/Pg")
        page = own if is_dict(own) else page
        if get(node, "/Type") in (MCR, OBJR):
            if is_dict(page):
                return numbers.get(page.objgen)
            continue
        kids = kids_of(node)
        left[0] -= 1 + len(kids)
        if left[0] < 0:
            return None
        stack.extend((kid, page) for kid in reversed(kids))
    return numbers.get(above.objgen) if is_dict(above) else None

"""Find the pages of the structure elements in which a rule fails. Not in ``fixes.REGISTRY``:
it changes nothing and runs after veraPDF."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, PassResult
from pdfremedy.fixes._structtree import items_of
from pdfremedy.fixes._util import get, is_dict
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
    """The page an element starts on: its own, or that of the first thing in it that has one,
    or that of the element it is in."""
    if not is_dict(elem):
        return None
    stack = [elem]
    seen: set[tuple[int, int]] = set()
    while stack and left[0] > 0:
        node = stack.pop()
        left[0] -= 1
        if not is_dict(node) or (node.objgen != (0, 0) and node.objgen in seen):
            continue
        seen.add(node.objgen)
        page = get(node, "/Pg")
        if is_dict(page):
            return numbers.get(page.objgen)
        kids = get(node, "/K")
        stack.extend(reversed(items_of(kids)) if isinstance(kids, pikepdf.Array) else [kids])
    page = inherited_page(elem)
    return numbers.get(page.objgen) if is_dict(page) else None

"""Set /Tabs /S on pages with annotations."""

from __future__ import annotations

from typing import ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._util import get, is_dict, struct_root

MAX_ANNOTS_LOOKED_AT = 100_000


def _has_annotation(page_obj: object) -> bool | None:
    """True if /Annots holds at least one dictionary, False if empty or absent, None if the
    entry is malformed."""
    annots = get(page_obj, "/Annots")
    if annots is None:
        return False
    if not isinstance(annots, pikepdf.Array):
        return None
    for i, a in enumerate(annots):
        if i >= MAX_ANNOTS_LOOKED_AT:
            break
        if is_dict(a):
            return True
    return False


class TabsOrderPass:
    """Make keyboard tab order follow the structure tree on pages that have annotations.

    PDF/UA-1 7.18.3 wants /Tabs /S on every page with annotations. The value means "use
    structure order", which only makes sense when there is a structure tree, so untagged
    documents are left alone.
    """

    name: ClassVar[str] = "tabs-order"
    rules: ClassVar[tuple[str, ...]] = ("7.18.3-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        if struct_root(pdf) is None:
            return PassResult()
        changes: list[Note] = []
        pending: list[Note] = []
        for number, page in enumerate(pdf.pages, start=1):
            has = _has_annotation(page.obj)
            if has is None:
                pending.append(Note("/Annots is not an array; left alone.", number))
                continue
            if not has or get(page.obj, "/Tabs") == pikepdf.Name.S:
                continue
            page.obj["/Tabs"] = pikepdf.Name.S
            changes.append(Note("Set /Tabs /S.", number))
        return PassResult(tuple(changes), tuple(pending))

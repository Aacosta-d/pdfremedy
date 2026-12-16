"""Set /MarkInfo /Marked true when it is safe to."""

from __future__ import annotations

from typing import ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import ScanLimit, collect_references, scan_text
from pdfremedy.fixes._util import get, is_dict, is_true


def _pending(message: str, page: int | None = None) -> PassResult:
    return PassResult(pending=(Note(message, page),))


class MarkedPass:
    """Declare the document tagged, but only when the tags cover all of the text.

    /Marked tells readers to trust the structure tree. If some text sits outside marked
    content, a screen reader that trusts the tags can skip it, so the flag is set only when
    the tree references marked content and every text-showing operator on every page is
    inside an /Artifact, or inside marked content whose MCID the tree references for that
    page (and, for text in a Form XObject, for that stream). Anything that cannot be
    verified is reported and left alone.
    """

    name: ClassVar[str] = "marked"
    rules: ClassVar[tuple[str, ...]] = ("6.2-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        info = get(pdf.Root, "/MarkInfo")
        if info is not None and not is_dict(info):
            return _pending("/MarkInfo is not a dictionary; left alone.")
        if is_true(get(info, "/Marked")):
            return PassResult()
        if is_true(get(info, "/Suspects")):
            return _pending("/MarkInfo says the tags are suspect; /Marked was not set.")
        too_much = bounds_of(pdf, ctx).problem()
        if too_much is not None:
            return _pending(
                f"There is too much content to check safely ({too_much}); /Marked was not set."
            )
        try:
            refs = collect_references(pdf)
            if not refs:
                return _pending(
                    "The document has no structure tree that references page content; "
                    "/Marked was not set."
                )
            scan = scan_text(pdf, refs)
        except ScanLimit as e:
            return _pending(
                f"The document is too large to check safely ({e}); /Marked was not set."
            )
        if scan.unreadable:
            first = scan.unreadable[0]
            return _pending(
                f"{len(scan.unreadable)} page(s) have content that could not be parsed; "
                "/Marked was not set.",
                first,
            )
        if scan.untagged:
            first = scan.untagged[0]
            return _pending(
                f"{len(scan.untagged)} page(s) show text outside marked content; "
                "/Marked was not set.",
                first,
            )
        if scan.unreferenced:
            first = scan.unreferenced[0]
            return _pending(
                f"{len(scan.unreferenced)} page(s) show text in marked content that is not "
                "referenced by the structure tree, or that cannot be checked; "
                "/Marked was not set.",
                first,
            )
        if info is None:
            pdf.Root.MarkInfo = pikepdf.Dictionary(Marked=True)
        else:
            info["/Marked"] = True
        return PassResult(changes=(Note("Set /MarkInfo /Marked to true."),))

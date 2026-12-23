"""Write the PDF/UA identifier (``pdfuaid:part=1``) into existing XMP metadata.

Not in ``fixes.REGISTRY``: the identifier declares conformance, so :mod:`pdfremedy.declare`
runs this only after veraPDF, on a copy of the output. See
docs/decisions/0009-pdfua-identifier.md.
"""

from __future__ import annotations

from typing import ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _title
from pdfremedy.fixes._util import get, has_machine_tags


class PdfUaIdPass:
    """Add ``pdfuaid:part=1`` and keep the rest of the XMP. A file with no XMP stream, a DTD,
    any ``pdfuaid:part`` or tags made by tag-basic is left alone, and so is a PDF/A file, which
    would need an extension schema for the new property. XMP that cannot be parsed raises."""

    name: ClassVar[str] = "pdfua-id"
    rules: ClassVar[tuple[str, ...]] = ("5-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        if has_machine_tags(pdf):
            return PassResult()  # nobody has reviewed them
        metadata = get(pdf.Root, "/Metadata")
        if not isinstance(metadata, pikepdf.Stream):
            return PassResult()
        xmp = metadata.read_bytes()
        if _title.has_dtd(xmp) or _title.has_iso_part(xmp):
            return PassResult()
        with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False, strict=True) as m:
            m["pdfuaid:part"] = "1"
        return PassResult((Note("Wrote pdfuaid:part=1."),))

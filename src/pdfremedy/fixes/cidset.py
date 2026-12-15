"""Remove /CIDSet from font descriptors."""

from __future__ import annotations

import re
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._util import get, is_dict, read_stream

MAX_OBJECTS = 5_000_000
_PDFA1 = re.compile(
    rb"""pdfaid:part\s*=\s*["']\s*1\s*["']|<pdfaid:part>\s*1\s*</pdfaid:part>""", re.IGNORECASE
)


def claims_pdfa1(pdf: pikepdf.Pdf) -> bool:
    data = read_stream(get(pdf.Root, "/Metadata"))
    return data is not None and _PDFA1.search(data) is not None


def _is_font_descriptor(d: Any) -> bool:
    typ = get(d, "/Type")
    if typ is not None:
        return typ == pikepdf.Name.FontDescriptor
    return get(d, "/FontName") is not None and get(d, "/Flags") is not None


def font_descriptors_with_cidset(pdf: pikepdf.Pdf) -> list[Any]:
    """Every font descriptor reachable from the catalog that has a /CIDSet. Indirect and
    direct descriptors are both found; each object is visited once."""
    found: list[Any] = []
    visited: set[tuple[int, int]] = set()
    stack: list[Any] = [pdf.Root]
    count = 0
    while stack:
        node = stack.pop()
        if isinstance(node, pikepdf.Array):
            stack.extend(node)
            continue
        if not is_dict(node):
            continue
        og = node.objgen
        if og != (0, 0):
            if og in visited:
                continue
            visited.add(og)
        count += 1
        if count > MAX_OBJECTS:
            break
        if "/CIDSet" in node and _is_font_descriptor(node):
            found.append(node)
        stack.extend(v for k, v in node.items() if k != "/Parent")
    return found


class CidSetPass:
    """Remove /CIDSet, which is optional, wrong more often than right, and does not affect
    rendering.

    A missing /CIDSet passes PDF/UA-1 7.21.4.2 and a wrong one fails. It is optional in PDF
    1.7 and deprecated in PDF 2.0. PDF/A-1 requires it for subset fonts, so files that claim
    PDF/A-1 are skipped.
    """

    name: ClassVar[str] = "cidset"
    rules: ClassVar[tuple[str, ...]] = ("7.21.4.2-2",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        descriptors = font_descriptors_with_cidset(pdf)
        if not descriptors:
            return PassResult()
        if claims_pdfa1(pdf):
            return PassResult(
                pending=(
                    Note(
                        f"The file claims PDF/A-1, which requires /CIDSet; "
                        f"{len(descriptors)} font descriptor(s) were left alone."
                    ),
                )
            )
        for d in descriptors:
            del d["/CIDSet"]
        return PassResult(
            changes=(Note(f"Removed /CIDSet from {len(descriptors)} font descriptor(s)."),)
        )

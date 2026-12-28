"""Helpers shared by the passes. PDFs are untrusted: any key can hold any type."""

from __future__ import annotations

from typing import Any

import pikepdf

MAX_DEPTH = 64
# Kinds of kid of a structure element.
# made once: a loop over a large tree feels the time it takes to make them
MCR, OBJR = pikepdf.Name.MCR, pikepdf.Name.OBJR
_DICTIONARIES = (pikepdf.Dictionary, pikepdf.Stream)


def is_dict(obj: Any) -> bool:
    """True for a dictionary or a stream (which has a dictionary)."""
    return isinstance(obj, _DICTIONARIES)


def get(obj: Any, key: str) -> Any:
    """``obj[key]`` or None if ``obj`` is not a dictionary, the key is absent or reading fails."""
    if not isinstance(obj, _DICTIONARIES):
        return None
    try:
        # asking first: pikepdf takes six times as long to miss a key as to find it
        return obj.get(key) if key in obj else None
    except Exception:
        return None


def is_true(obj: Any) -> bool:
    return isinstance(obj, bool) and obj


def inherited(page_obj: Any, key: str) -> Any:
    """Look up an inheritable page attribute through the ``/Parent`` chain, with a cap."""
    node = page_obj
    seen: set[tuple[int, int]] = set()
    for _ in range(MAX_DEPTH):
        if not is_dict(node):
            return None
        value = get(node, key)
        if value is not None:
            return value
        og = node.objgen
        if og != (0, 0):
            if og in seen:
                return None
            seen.add(og)
        node = get(node, "/Parent")
    return None


def struct_root(pdf: pikepdf.Pdf) -> Any:
    root = get(pdf.Root, "/StructTreeRoot")
    return root if is_dict(root) else None


def read_stream(obj: Any, limit: int = 64 * 1024 * 1024) -> bytes | None:
    """Decoded bytes of a stream, or None if it is not a stream, is too big or cannot decode."""
    if not isinstance(obj, pikepdf.Stream):
        return None
    from pdfremedy.fixes._bounds import decoded_size  # here to avoid an import cycle

    if decoded_size(obj, limit) > limit:
        return None  # measured without inflating past the limit
    try:
        data = obj.read_bytes()
    except Exception:
        return None
    return data if len(data) <= limit else None


MACHINE_TAGS = "/XXpdfremedyMachineTags"
"""Private key (ISO 32000-1, Annex E) that tag-basic sets on the /StructTreeRoot it writes. It
goes away with the tree when a person tags the file again."""


def has_machine_tags(pdf: pikepdf.Pdf) -> bool:
    """True if tag-basic wrote the structure tree, in this run or an earlier one."""
    return get(struct_root(pdf), MACHINE_TAGS) is not None

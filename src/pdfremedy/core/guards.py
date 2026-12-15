"""Refuse files that must not be rewritten: signed, locked, encrypted against changes, too big.

PDFs are untrusted. Every walk here has a visited set and a depth cap, and every value is
type-checked, since any key can hold any type.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pikepdf

from pdfremedy.core.model import Rejected

MAX_FIELD_DEPTH = 64
MAX_FIELDS = 1_000_000


@dataclass(frozen=True)
class Limits:
    """Size limits. ``None`` disables a limit."""

    max_bytes: int | None = 100 * 1024 * 1024
    max_pages: int | None = 5000


def check_size(path: Path, limits: Limits) -> None:
    """Reject a file over ``max_bytes``. Runs before the file is opened."""
    if limits.max_bytes is None:
        return
    size = path.stat().st_size
    if size > limits.max_bytes:
        raise Rejected(f"file is {size} bytes, over the limit of {limits.max_bytes} bytes")


def _is_dict(obj: Any) -> bool:
    return isinstance(obj, pikepdf.Dictionary | pikepdf.Stream)


def _key(obj: Any, name: str) -> Any:
    """``obj[name]`` or None, even when reading it raises."""
    try:
        return obj.get(name)
    except Exception:
        return None


def _has_signature_field(pdf: pikepdf.Pdf) -> bool:
    """True if any form field is a signature field (``/FT /Sig``, possibly inherited) that
    has a ``/V`` dictionary."""
    acro = _key(pdf.Root, "/AcroForm")
    if not _is_dict(acro):
        return False
    fields = _key(acro, "/Fields")
    if not isinstance(fields, pikepdf.Array):
        return False
    visited: set[tuple[int, int]] = set()
    count = 0
    # (field, inherited /FT, depth)
    stack: list[tuple[Any, Any, int]] = [(f, None, 0) for f in fields]
    while stack:
        node, inherited_ft, depth = stack.pop()
        if not _is_dict(node) or depth > MAX_FIELD_DEPTH:
            continue
        og = node.objgen
        if og != (0, 0):
            if og in visited:
                continue
            visited.add(og)
        count += 1
        if count > MAX_FIELDS:
            break
        ft = _key(node, "/FT")
        if ft is None:
            ft = inherited_ft
        if ft == pikepdf.Name.Sig and _is_dict(_key(node, "/V")):
            return True
        kids = _key(node, "/Kids")
        if isinstance(kids, pikepdf.Array):
            stack.extend((k, ft, depth + 1) for k in kids)
    return False


def _has_certification(pdf: pikepdf.Pdf) -> bool:
    perms = _key(pdf.Root, "/Perms")
    if not _is_dict(perms):
        return False
    return _key(perms, "/DocMDP") is not None or _key(perms, "/UR3") is not None


def check_allowed(path: Path, pdf: pikepdf.Pdf, limits: Limits) -> None:
    """Raise :class:`Rejected` with the reason if ``pdf`` must not be processed.

    ``path`` is checked for size here too, but callers should call :func:`check_size`
    before opening the file; ``pikepdf.PasswordError`` is converted by the caller of
    ``pikepdf.open`` (see :func:`open_checked`).
    """
    check_size(path, limits)
    if pdf.is_encrypted and not pdf.allow.modify_other:
        raise Rejected("the file is encrypted and its permissions forbid modification")
    if _has_signature_field(pdf):
        raise Rejected("the file is digitally signed; rewriting it would invalidate the signature")
    if _has_certification(pdf):
        raise Rejected("the file has a certification or usage-rights signature (/Perms)")
    if limits.max_pages is not None and len(pdf.pages) > limits.max_pages:
        raise Rejected(f"the file has {len(pdf.pages)} pages, over the limit of {limits.max_pages}")


def open_checked(path: Path, limits: Limits) -> pikepdf.Pdf:
    """Check the size, open ``path`` and run :func:`check_allowed`; close it on rejection."""
    check_size(path, limits)
    try:
        pdf = pikepdf.open(path)
    except pikepdf.PasswordError as e:
        raise Rejected("the file needs a password to open") from e
    try:
        check_allowed(path, pdf, limits)
    except BaseException:
        pdf.close()
        raise
    return pdf

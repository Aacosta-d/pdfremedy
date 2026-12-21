"""Refuse files that must not be rewritten: signed, locked, encrypted against changes, too big,
or with font, CMap or metadata streams that inflate far past any real file (decompression bombs).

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
# Font files, CMaps, ToUnicode maps and metadata are read whole into memory by pdfminer, lxml and
# pikepdf. In 334 university PDFs the largest is 1.6 MB and the most in one file is 77 MB, so a
# stream past these limits is a decompression bomb. See ADR 0008.
MAX_STREAM_BYTES = 128 * 1024 * 1024
MAX_STREAMS_BYTES = 512 * 1024 * 1024
# Streams that are never read whole (images, attachments) or that have their own per-page limit
# in fixes._bounds, which skips the page instead of the file (page content and forms).
_UNREAD_TYPES = ("/EmbeddedFile", "/ObjStm", "/XRef")
_UNREAD_SUBTYPES = ("/Image", "/Form")
_FONT_KEYS = (
    "/ToUnicode",
    "/Encoding",
    "/FontFile",
    "/FontFile2",
    "/FontFile3",
    "/CIDSet",
    "/CIDToGIDMap",
    "/UseCMap",
)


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


class _TooDeep(Exception):
    """The form is too big or too deep to search completely."""


def _value_is_signature(value: Any) -> bool:
    """A signature value dictionary: it has /ByteRange or /Type /Sig."""
    return _is_dict(value) and (
        _key(value, "/Type") == pikepdf.Name.Sig or _key(value, "/ByteRange") is not None
    )


def _signed(node: Any, inherited_ft: Any, inherited_v: Any) -> bool:
    ft = _key(node, "/FT")
    if ft is None:
        ft = inherited_ft
    v = _key(node, "/V")
    if v is None:
        v = inherited_v
    if not _is_dict(v):
        return False
    return ft == pikepdf.Name.Sig or _value_is_signature(v)


def _from_parents(node: Any) -> tuple[Any, Any]:
    """/FT and /V a widget inherits from its /Parent chain (its own values are not read)."""
    ft: Any = None
    v: Any = None
    seen: set[tuple[int, int]] = set()
    cur = _key(node, "/Parent")
    for _ in range(MAX_FIELD_DEPTH + 1):
        if not _is_dict(cur):
            return ft, v
        og = cur.objgen
        if og != (0, 0):
            if og in seen:
                return ft, v
            seen.add(og)
        if ft is None:
            ft = _key(cur, "/FT")
        if v is None:
            v = _key(cur, "/V")
        cur = _key(cur, "/Parent")
    raise _TooDeep


def _has_signature(pdf: pikepdf.Pdf) -> bool:
    """True if a form field or a widget on a page holds a signature value. A field counts as a
    signature if it has a ``/V`` dictionary and is ``/FT /Sig`` (possibly inherited), or if the
    value looks like a signature (``/Type /Sig`` or ``/ByteRange``) whatever ``/FT`` says.
    Raises :class:`_TooDeep` when the search hits a cap, since the signature could be past it."""
    visited: set[tuple[int, int]] = set()
    count = 0

    def seen(node: Any) -> bool:
        nonlocal count
        og = node.objgen
        if og != (0, 0):
            if og in visited:
                return True
            visited.add(og)
        count += 1
        if count > MAX_FIELDS:
            raise _TooDeep
        return False

    acro = _key(pdf.Root, "/AcroForm")
    fields = _key(acro, "/Fields") if _is_dict(acro) else None
    if isinstance(fields, pikepdf.Array):
        # (field, inherited /FT, inherited /V, depth)
        stack: list[tuple[Any, Any, Any, int]] = [(f, None, None, 0) for f in fields]
        while stack:
            node, ft, v, depth = stack.pop()
            if not _is_dict(node):
                continue
            if depth > MAX_FIELD_DEPTH:
                raise _TooDeep
            if seen(node):
                continue
            if _signed(node, ft, v):
                return True
            ft = _key(node, "/FT") if _key(node, "/FT") is not None else ft
            v = _key(node, "/V") if _key(node, "/V") is not None else v
            kids = _key(node, "/Kids")
            if isinstance(kids, pikepdf.Array):
                stack.extend((k, ft, v, depth + 1) for k in kids)
    for page in pdf.pages:
        annots = _key(page.obj, "/Annots")
        if not isinstance(annots, pikepdf.Array):
            continue
        for annot in annots:
            if not _is_dict(annot) or _key(annot, "/Subtype") != pikepdf.Name.Widget:
                continue
            if seen(annot):
                continue
            ft, v = _from_parents(annot)
            if _signed(annot, ft, v):
                return True
    return False


def _has_certification(pdf: pikepdf.Pdf) -> bool:
    perms = _key(pdf.Root, "/Perms")
    if not _is_dict(perms):
        return False
    return _key(perms, "/DocMDP") is not None or _key(perms, "/UR3") is not None


def _font_streams(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    """Streams that a font, font descriptor or CMap points to. They are always checked, even if
    a page also uses them as its content."""
    found: set[tuple[int, int]] = set()
    for obj in pdf.objects:
        if not _is_dict(obj):
            continue
        for key in _FONT_KEYS:
            value = _key(obj, key)
            if isinstance(value, pikepdf.Stream):
                found.add(value.objgen)
    return found


def _content_streams(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    found: set[tuple[int, int]] = set()
    for page in pdf.pages:
        contents = _key(page.obj, "/Contents")
        for s in contents if isinstance(contents, pikepdf.Array) else [contents]:
            if isinstance(s, pikepdf.Stream):
                found.add(s.objgen)
    return found


def _inflating_stream(pdf: pikepdf.Pdf) -> str | None:
    """Why the file's font, CMap or metadata streams are too big once inflated, or None."""
    from pdfremedy.fixes._bounds import decoded_size  # here to avoid an import cycle

    fonts = _font_streams(pdf)
    skipped = _content_streams(pdf) - fonts
    total = 0
    for obj in pdf.objects:
        if not isinstance(obj, pikepdf.Stream) or obj.objgen in skipped:
            continue
        if obj.objgen not in fonts and (
            _key(obj, "/Type") in _UNREAD_TYPES or _key(obj, "/Subtype") in _UNREAD_SUBTYPES
        ):
            continue
        size = decoded_size(obj, min(MAX_STREAM_BYTES, MAX_STREAMS_BYTES - total))
        if size > MAX_STREAM_BYTES:
            return (
                f"a font, CMap or metadata stream inflates to more than {MAX_STREAM_BYTES >> 20} MB"
            )
        total += size
        if total > MAX_STREAMS_BYTES:
            return (
                f"font, CMap and metadata streams inflate to more than {MAX_STREAMS_BYTES >> 20} MB"
            )
    return None


def check_allowed(path: Path, pdf: pikepdf.Pdf, limits: Limits) -> None:
    """Raise :class:`Rejected` with the reason if ``pdf`` must not be processed.

    ``path`` is checked for size here too, but callers should call :func:`check_size`
    before opening the file; ``pikepdf.PasswordError`` is converted by the caller of
    ``pikepdf.open`` (see :func:`open_checked`).
    """
    check_size(path, limits)
    if pdf.is_encrypted and not pdf.allow.modify_other:
        raise Rejected("the file is encrypted and its permissions forbid modification")
    try:
        signed = _has_signature(pdf)
    except _TooDeep:
        raise Rejected("form too deep to check for signatures") from None
    if signed:
        raise Rejected("the file is digitally signed; rewriting it would invalidate the signature")
    if _has_certification(pdf):
        raise Rejected("the file has a certification or usage-rights signature (/Perms)")
    if limits.max_pages is not None and len(pdf.pages) > limits.max_pages:
        raise Rejected(f"the file has {len(pdf.pages)} pages, over the limit of {limits.max_pages}")
    why = _inflating_stream(pdf)
    if why is not None:
        raise Rejected(f"{why} (a decompression bomb)")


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

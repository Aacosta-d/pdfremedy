"""Deterministic work bounds for passes that read page content.

A hostile file can ask for far more work than its size suggests: a 400 KB file that inflates to
400 MB of spaces, or 22 nested forms that each draw the next one twice (2^22 draws). Nothing
here uses a clock. Everything is a count, so the answer does not depend on how fast the
computer is.

For every page this computes, with memoization over form XObjects:

- the number of form draws when the forms are expanded,
- the decoded size of the content when the forms are expanded.

Decoded size is measured without inflating more than the cap allows: ``zlib.decompressobj``
with ``max_length`` for FlateDecode (one filter, optionally behind ASCIIHex or ASCII85), the raw
size for an unfiltered stream, and the worst case for RunLength and LZW. Any other filter or
chain counts as over the cap. Predictors are ignored, since they change the size by a few
bytes.

Form draws are counted with a regular expression over the decoded bytes (``/Name Do``), not
with a content parser, so the check can run before any parser sees the data. A name inside a
string or an inline image can add a false draw, which only makes the check stricter.
"""

from __future__ import annotations

import base64
import binascii
import re
import zlib
from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict

MAX_FORM_DRAWS_PER_PAGE = 100_000
MAX_PAGE_BYTES = 64 * 1024 * 1024
MAX_DOCUMENT_BYTES = 512 * 1024 * 1024
MAX_CONTENT_STREAMS = 10_000  # per page
RUN_LENGTH_RATIO = 64  # the most RunLengthDecode can expand
LZW_RATIO = 1400  # the most LZWDecode can expand, with its 4096-entry table
_CHUNK = 1 << 20
_SPACE = rb"\x00\t\n\f\r "
_REGULAR = rb"[^" + _SPACE + rb"()<>\[\]{}/%]"
_DO = re.compile(
    rb"/((?:" + _REGULAR + rb")+)(?:[" + _SPACE + rb"]|%[^\r\n]*[\r\n])+Do(?!" + _REGULAR + rb")"
)
_NAME_ESCAPE = re.compile(rb"#([0-9A-Fa-f]{2})")


def _filters(stream: Any) -> list[str] | None:
    """The stream's filters, without identity /Crypt filters (pikepdf already hands out the
    raw data decrypted). None if they cannot be read."""
    value = get(stream, "/Filter")
    if value is None:
        return []
    if isinstance(value, pikepdf.Name):
        names: list[Any] = [value]
    elif isinstance(value, pikepdf.Array):
        names = list(value)
    else:
        return None
    parms = get(stream, "/DecodeParms")
    out: list[str] = []
    for i, item in enumerate(names):
        if not isinstance(item, pikepdf.Name):
            return None
        if str(item) == "/Crypt":
            p = parms[i] if isinstance(parms, pikepdf.Array) and i < len(parms) else parms
            name = get(p, "/Name") if is_dict(p) else None
            if name is not None and name != pikepdf.Name.Identity:
                return None
            continue
        out.append(str(item))
    return out


def _inflate_size(data: bytes, cap: int) -> int:
    """Size of the zlib data once inflated, stopping a little past ``cap``."""
    d = zlib.decompressobj()
    total = 0
    pending = data
    try:
        while pending and not d.eof:
            out = d.decompress(pending, _CHUNK)
            total += len(out)
            if total > cap:
                return total
            pending = d.unconsumed_tail
            if not out and not pending:
                break
    except zlib.error:
        pass  # a broken stream: what was readable counts, the parser will fail later
    return total


def decoded_size(stream: Any, cap: int) -> int:
    """Decoded size of ``stream``. A value over ``cap`` only means "more than ``cap``"."""
    if not isinstance(stream, pikepdf.Stream):
        return 0
    try:
        raw = bytes(stream.get_raw_stream_buffer())
    except Exception:
        return cap + 1
    filters = _filters(stream)
    if filters is None:
        return cap + 1
    if not filters:
        return len(raw)
    data = raw
    for name in filters[:-1] if filters[-1] in ("/FlateDecode", "/Fl") else filters:
        if name in ("/ASCIIHexDecode", "/AHx"):
            try:
                data = binascii.unhexlify(re.sub(rb"[^0-9A-Fa-f]", b"", data.split(b">")[0]) + b"0")
            except (binascii.Error, ValueError):
                return cap + 1
        elif name in ("/ASCII85Decode", "/A85"):
            try:
                body = data.strip()
                body = body[2:] if body.startswith(b"<~") else body
                body = body.split(b"~>")[0]
                data = base64.a85decode(body, ignorechars=b" \t\n\r\x00\x0c")
            except (ValueError, binascii.Error):
                return cap + 1
        elif name == filters[-1] and name in ("/RunLengthDecode", "/RL"):
            return len(data) * RUN_LENGTH_RATIO
        elif name == filters[-1] and name in ("/LZWDecode", "/LZW"):
            return len(data) * LZW_RATIO
        else:
            return cap + 1
    if filters[-1] in ("/FlateDecode", "/Fl"):
        return _inflate_size(data, cap)
    return len(data)


def _page_streams(page_obj: Any) -> list[Any]:
    contents = get(page_obj, "/Contents")
    if isinstance(contents, pikepdf.Stream):
        return [contents]
    if isinstance(contents, pikepdf.Array):
        return [s for s in list(contents)[:MAX_CONTENT_STREAMS] if isinstance(s, pikepdf.Stream)]
    return []


def _decode_name(raw: bytes) -> str:
    return "/" + _NAME_ESCAPE.sub(lambda m: bytes([int(m.group(1), 16)]), raw).decode("latin-1")


@dataclass
class _Cost:
    draws: int  # form draws when expanded, saturating at the cap + 1
    size: int  # decoded bytes when expanded, saturating at the cap + 1


@dataclass
class Bounds:
    """Work bounds for one open document. Build it with :func:`bounds_of`."""

    pdf: pikepdf.Pdf
    _memo: dict[tuple[tuple[int, int], tuple[int, int] | None], _Cost] = field(
        default_factory=lambda: {}
    )
    _pages: dict[int, str | None] = field(default_factory=lambda: {})
    _document: str | bool | None = False  # False = not computed yet
    _distinct: set[tuple[int, int]] = field(default_factory=lambda: set())

    def _stream_cost(
        self,
        stream: Any,
        resources: Any,
        inherits_from: tuple[int, int] | None,
        active: frozenset[tuple[int, int]],
        depth: int,
    ) -> _Cost:
        own = decoded_size(stream, MAX_PAGE_BYTES)
        cap_size = MAX_PAGE_BYTES
        if own > cap_size:
            return _Cost(0, cap_size + 1)
        try:
            data = stream.read_bytes()
        except Exception:
            return _Cost(0, own)
        draws = 0
        size = own
        counts: dict[str, int] = {}
        for m in _DO.finditer(data):
            name = _decode_name(m.group(1))
            counts[name] = counts.get(name, 0) + 1
        del data
        xobjects = get(resources, "/XObject")
        for name, count in counts.items():
            form = get(xobjects, name)
            if not isinstance(form, pikepdf.Stream) or get(form, "/Subtype") != pikepdf.Name.Form:
                continue
            og = form.objgen
            if og in active:
                continue
            if depth >= MAX_DEPTH:
                return _Cost(MAX_FORM_DRAWS_PER_PAGE + 1, size)
            inner = get(form, "/Resources")
            own_res = is_dict(inner)
            res = inner if own_res else resources
            memo_key = (og, None if own_res else inherits_from)
            sub = self._memo.get(memo_key) if og != (0, 0) else None
            if sub is None:
                self._distinct.add(og)
                sub = self._stream_cost(
                    form, res, None if own_res else (inherits_from or og), active | {og}, depth + 1
                )
                if og != (0, 0):
                    self._memo[memo_key] = sub
            draws += count * (1 + sub.draws)
            size += count * sub.size
            if draws > MAX_FORM_DRAWS_PER_PAGE or size > cap_size:
                return _Cost(min(draws, MAX_FORM_DRAWS_PER_PAGE + 1), min(size, cap_size + 1))
        return _Cost(draws, size)

    def page_problem(self, index: int) -> str | None:
        """Why page ``index`` (0-based) is too much work to read, or None."""
        if index in self._pages:
            return self._pages[index]
        reason: str | None = None
        try:
            page = self.pdf.pages[index]
            resources = inherited(page.obj, "/Resources")
            draws = 0
            size = 0
            for stream in _page_streams(page.obj):
                cost = self._stream_cost(stream, resources, None, frozenset(), 0)
                draws += cost.draws
                size += cost.size
                if draws > MAX_FORM_DRAWS_PER_PAGE or size > MAX_PAGE_BYTES:
                    break
            if draws > MAX_FORM_DRAWS_PER_PAGE:
                reason = f"page {index + 1} draws forms more than {MAX_FORM_DRAWS_PER_PAGE} times"
            elif size > MAX_PAGE_BYTES:
                reason = f"page {index + 1} has more than {MAX_PAGE_BYTES >> 20} MB of content"
        except Exception:
            reason = None  # unreadable pages are the parsers' problem, not a bound
        self._pages[index] = reason
        return reason

    def document_problem(self) -> str | None:
        """Why the decoded content of the whole document is too much to read, or None. Counts
        every page's own streams once and every form once, however often it is drawn."""
        if self._document is not False:
            return self._document  # type: ignore[return-value]
        total = 0
        reason: str | None = None
        seen: set[tuple[int, int]] = set()
        try:
            for page in self.pdf.pages:
                for stream in _page_streams(page.obj):
                    og = stream.objgen
                    if og != (0, 0) and og in seen:
                        continue
                    seen.add(og)
                    total += decoded_size(stream, MAX_DOCUMENT_BYTES - total)
                    if total > MAX_DOCUMENT_BYTES:
                        raise OverflowError
                for og in list(self._distinct):
                    if og not in seen:
                        seen.add(og)
                        total += decoded_size(self.pdf.get_object(og), MAX_DOCUMENT_BYTES - total)
                        if total > MAX_DOCUMENT_BYTES:
                            raise OverflowError
        except OverflowError:
            reason = f"the document has more than {MAX_DOCUMENT_BYTES >> 20} MB of page content"
        except Exception:
            reason = None
        self._document = reason
        return reason

    def problem(self, pages: list[int] | None = None) -> str | None:
        """The first reason the given pages (0-based; all if None) cannot be read safely."""
        indexes = range(len(self.pdf.pages)) if pages is None else pages
        for i in indexes:
            reason = self.page_problem(i)
            if reason is not None:
                return reason
        return self.document_problem()


def bounds_of(pdf: pikepdf.Pdf, ctx: Context) -> Bounds:
    """The :class:`Bounds` of ``pdf``, shared by every pass of one run through ``ctx``."""
    found = ctx.cache.get("bounds")
    if isinstance(found, Bounds) and found.pdf is pdf:
        return found
    made = Bounds(pdf)
    ctx.cache["bounds"] = made
    return made

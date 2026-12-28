"""The objects of a content stream, the same ones pdfminer's ``PDFContentParser`` yields, sooner.

pdfminer tokenizes in Python, one state per method call, and every pass that reads page text
pays for it. Here one compiled expression finds the tokens. It only answers for data it
reproduces exactly: at the first doubt (an inline image, unbalanced brackets, a string nested
too deeply, a token cut in two by the end of a stream, ...) pdfminer's own parser reads the
content again from the last stream boundary with nothing pending, and the objects already
yielded are dropped. ``tests/test_fasttokens.py`` compares the two, so a pdfminer release that
tokenizes differently shows up there.

pdfminer's debug logging of every token is left out. pdfminer is not patched: passes use
:class:`FastInterpreter` in place of ``PDFPageInterpreter``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Sequence
from typing import Any

from pdfminer import settings
from pdfminer.pdfinterp import PDFContentParser, PDFInterpreterError, PDFPageInterpreter
from pdfminer.pdftypes import stream_value
from pdfminer.psexceptions import PSEOF
from pdfminer.psparser import KWD, LIT, PSKeyword, PSLiteral, keyword_name, literal_name

log = logging.getLogger(__name__)

# Every byte that is not white space starts a match, so nothing is passed over unseen. The
# possessive repeats keep a failed match linear.
_TOKEN = re.compile(
    rb"""
      [A-Za-z][^\#/%\[\]()<>{}\s]*+                  # keyword
    | [-+0-9][0-9]*+(?:\.[0-9]*+)?+ | \.[0-9]*+      # number
    | /(?:[^\#/%\[\]()<>{}\s]++|\#[0-9a-fA-F]{0,2}+)*+  # name
    | \((?:[^()\\]++|\\.|\((?:[^()\\]++|\\.)*+\))*+\)   # string, one level of parentheses
    | << | >>
    | <(?!<)[\s0-9a-fA-F]*+(?:>(?!>))?+              # hex string
    | %[^\r\n]*+                                     # comment
    | \S                                             # any other byte
    """,
    re.VERBOSE | re.DOTALL,
)
_NAME_HEX = re.compile(rb"#([0-9a-fA-F]{0,2})")
_ESCAPE = re.compile(rb"\\([0-7]{1,3}|\r\n|.)", re.DOTALL)
_ESCAPES = {
    b"b": b"\b",
    b"t": b"\t",
    b"n": b"\n",
    b"f": b"\f",
    b"r": b"\r",
    b"(": b"(",
    b")": b")",
    b"\\": b"\\",
}
_OPEN = {KWD(b"["): "a", KWD(b"<<"): "d", KWD(b"{"): "p"}
_CLOSE = {KWD(b"]"): "a", KWD(b">>"): "d", KWD(b"}"): "p"}
_MAX_CACHE = 20_000  # distinct keywords, names and numbers remembered per content
_NOTHING: Any = object()  # a token that yields no object
_BRACKETS = {kwd.name: kwd for kwd in (*_OPEN, *_CLOSE)}


class _Doubt(Exception):
    """The data has something only pdfminer's parser is trusted with."""


def iter_objects(streams: Sequence[object]) -> Iterator[Any]:
    """The objects ``PDFContentParser(streams).nextobject()`` would give, raising what it
    would raise, until it would raise ``PSEOF``."""
    base = 0  # where pdfminer can start over: a stream reached with nothing pending
    done = 0  # objects yielded since then
    if not settings.STRICT:
        cache: dict[bytes, Any] = dict(_BRACKETS)
        context: list[tuple[str | None, list[Any]]] = []
        kind: str | None = None  # of the innermost open array, dictionary or procedure
        items: list[Any] = []
        try:
            index, data = _load(streams, 0)
            while data is not None:
                # pdfminer finishes the last token of a stream after it has loaded the next
                next_index, following = _load(streams, index + 1)
                _check_line_breaks(data)
                size = len(data)
                for match in _TOKEN.finditer(data):
                    token = match.group()
                    if match.end() == size:  # before anything comes of it
                        _check_end(token, following)
                    obj = cache.get(token)
                    if obj is None:
                        obj = _convert(token)
                        if token[0] not in b"(<" and len(cache) < _MAX_CACHE:
                            cache[token] = obj
                    if obj is _NOTHING:
                        continue
                    if obj.__class__ is PSKeyword:
                        if obj in _OPEN:
                            context.append((kind, items))
                            kind, items = _OPEN[obj], []
                            continue
                        if obj in _CLOSE:
                            if kind != _CLOSE[obj]:
                                raise _Doubt
                            obj = _dictionary(items) if kind == "d" else items
                            kind, items = context.pop()
                    if kind is None:
                        done += 1
                        yield obj
                    else:
                        items.append(obj)
                if kind is None:
                    base, done = next_index, 0
                index, data = next_index, following
            return
        except _Doubt:
            pass
    yield from _with_pdfminer(streams[base:], done)


def _with_pdfminer(streams: Sequence[object], skip: int) -> Iterator[Any]:
    try:
        parser = PDFContentParser(streams)
        while True:
            _, obj = parser.nextobject()
            if skip:
                skip -= 1
            else:
                yield obj
    except PSEOF:
        return


def _load(streams: Sequence[object], index: int) -> tuple[int, bytes | None]:
    """The first stream from ``index`` on that has data, or None after the last one."""
    while index < len(streams):
        try:
            data = stream_value(streams[index]).get_data()
        except MemoryError:
            raise
        except Exception as error:  # pdfminer raises it again, at its own point
            raise _Doubt from error
        if data:
            return index, bytes(data)
        index += 1
    return index, None


def _check_line_breaks(data: bytes) -> None:
    """A backslash before CR LF reads differently when pdfminer's buffer ends between them."""
    at = data.find(b"\\\r\n")
    while at >= 0:
        if (at + 1) % PDFContentParser.BUFSIZ == PDFContentParser.BUFSIZ - 1:
            raise _Doubt
        at = data.find(b"\\\r\n", at + 1)


def _check_end(token: bytes, following: bytes | None) -> None:
    """Doubt a last token that pdfminer would not finish as it stands."""
    first = token[:1]
    if first == b"/":
        if b"#" in token or (len(token) == 1 and following is not None):
            raise _Doubt
    elif (first == b"<" and token != b"<<") or token == b">":
        if first == b"<" and not token.endswith(b">"):
            raise _Doubt  # an open hex string
        if following is not None and following.startswith(b">"):
            raise _Doubt  # the two would make ">>"


def _convert(token: bytes) -> Any:
    """The object of one token. Brackets come out as their keywords."""
    first = token[0]
    if first in b"+-.0123456789":
        try:
            return float(token) if b"." in token else int(token)
        except ValueError:
            return _NOTHING
    if first == 0x2F:  # /
        name = token[1:]
        if b"#" in name:
            name = _NAME_HEX.sub(lambda m: bytes((int(m[1], 16),)) if m[1] else b"", name)
        try:
            return LIT(str(name, "utf-8"))
        except UnicodeDecodeError:
            return LIT(name)
    if first == 0x28:  # (
        if len(token) == 1:
            raise _Doubt  # unterminated, or nested deeper than the expression goes
        body = token[1:-1]
        return _ESCAPE.sub(_unescape, body) if b"\\" in body else body
    if first == 0x3C and token != b"<<":  # <
        digits = b"".join(token.rstrip(b">")[1:].split())
        if len(digits) % 2:  # a digit on its own is a whole byte
            return bytes.fromhex((digits[:-1] + b"0" + digits[-1:]).decode())
        return bytes.fromhex(digits.decode())
    if first == 0x25 or token in (b">", b"\x00"):  # %
        return _NOTHING
    if token == b"true":
        return True
    if token == b"false":
        return False
    if token in (b"BI", b"ID"):
        raise _Doubt  # an inline image
    return KWD(token)


def _unescape(match: re.Match[bytes]) -> bytes:
    what = match[1]
    if what[0] in b"01234567":
        code = int(what, 8)
        if code > 255:
            raise _Doubt
        return bytes((code,))
    return _ESCAPES.get(what, b"")


def _dictionary(items: list[Any]) -> dict[str, Any]:
    keys = items[::2]
    if len(items) % 2 or not all(isinstance(k, PSLiteral) for k in keys):
        raise _Doubt
    return {literal_name(k): v for k, v in zip(keys, items[1::2], strict=True)}


class FastInterpreter(PDFPageInterpreter):
    """pdfminer's interpreter, reading content streams with :func:`iter_objects`."""

    def execute(self, streams: Sequence[object]) -> None:
        # PDFPageInterpreter.execute, with the objects coming from iter_objects
        valid: list[object] = []
        self.stream_ids.clear()
        for obj in streams:
            stream = stream_value(obj)
            if stream.objid is None:
                log.warning("Execute called on non-indirect object (inline image?) %r", stream)
                continue
            if stream.objid in self.parent_stream_ids:
                log.warning(
                    "Refusing to execute circular reference to content stream %d", stream.objid
                )
            else:
                valid.append(stream)
                self.stream_ids.add(stream.objid)
        self.run_streams(valid)

    def run_streams(self, streams: Sequence[object]) -> None:
        for obj in iter_objects(streams):
            if isinstance(obj, PSKeyword):
                self.run_operator(keyword_name(obj))
            else:
                self.push(obj)

    def run_operator(self, name: str) -> None:
        operators = _OPERATORS.setdefault(type(self), {})
        known = operators.get(name)
        if known is None:
            method = "do_" + name.replace("*", "_a").replace('"', "_w").replace("'", "_q")
            func = getattr(type(self), method, None)
            if func is None:
                if settings.STRICT:
                    raise PDFInterpreterError(f"Unknown operator: {name!r}")
                return
            known = (func, func.__code__.co_argcount - 1, name in _PATHS)
            operators[name] = known
        func, count, ignored = known
        if count:
            stack = self.argstack
            args = stack[-count:]
            del stack[-count:]
            if len(args) == count and not ignored:
                func(self, *args)
        elif not ignored:
            func(self)

    def do_TJ(self, seq: Any) -> None:
        # as in pdfminer, without a copy of the graphics state for each string: no pass reads it
        if self.textstate.font is None:
            if settings.STRICT:
                raise PDFInterpreterError("No font specified!")
            return
        self.device.render_string(self.textstate, seq, self.graphicstate.ncs, self.graphicstate)


# (method, number of operands, whether it only draws lines and shapes), by class and operator
_OPERATORS: dict[type, dict[str, tuple[Any, int, bool]]] = {}
# Lines and shapes: the devices that use this interpreter only read text
_PATHS = frozenset(
    [
        "m",
        "l",
        "c",
        "v",
        "y",
        "h",
        "re",
        "S",
        "s",
        "f",
        "F",
        "f*",
        "B",
        "B*",
        "b",
        "b*",
        "n",
        "W",
        "W*",
    ]
)

"""Which codes the content streams of a document show in each font.

Every stream that can draw is read: pages, form XObjects, patterns, Type3 glyphs and annotation
appearances. A form is read once with the resources it can see, whether or not something draws
it, which can only report more codes. PDFs are untrusted: the bytes and the instructions read
are bounded, and anything unclear makes the answer "not known".
"""

from __future__ import annotations

from typing import Any

import pikepdf

from pdfremedy.fixes._bounds import decoded_size
from pdfremedy.fixes._util import get, inherited, is_dict

MAX_STREAM_BYTES = 32 * 1024 * 1024
MAX_TOTAL_BYTES = 256 * 1024 * 1024
MAX_STREAMS = 100_000
MAX_INSTRUCTIONS = 500_000  # about 25 seconds
MAX_ENTRIES = 500_000  # names looked up in resource dictionaries
MAX_STATE = 256  # q nesting

_OPERATORS = "q Q Tf Tj TJ ' \" gs"

Used = dict[tuple[int, int], set[int]]
# Which resources a stream sees: their object number or, for a direct dictionary, its owner.
Where = tuple[str, int, int]
NOTHING: Where = ("nothing", 0, 0)


class _Unknown(Exception):
    pass


def _where(resources: Any, owner: Any) -> Where:
    if resources.objgen != (0, 0):
        return ("resources", *resources.objgen)
    return ("owner", *owner.objgen)


class _Reader:
    def __init__(self) -> None:
        self.used: Used = {}
        self.todo: list[tuple[Any, Any, Where]] = []  # (content, resources, where)
        self.seen: set[tuple[tuple[int, int], Where]] = set()
        self.listed: set[Where] = set()  # resource dictionaries already queued
        self.type3: set[tuple[tuple[int, int], Where]] = set()  # fonts already queued
        self.bytes = 0
        self.streams = 0
        self.instructions = 0
        self.entries = 0

    def queue(self, content: Any, resources: Any, where: Where) -> None:
        if not isinstance(content, pikepdf.Stream):
            return
        own = get(content, "/Resources")
        if is_dict(own):
            resources, where = own, _where(own, content)
        key = (content.objgen, where)
        if key in self.seen:
            return
        self.seen.add(key)
        self.todo.append((content, resources, where))

    def names(self, table: Any) -> list[str]:
        if not is_dict(table):
            return []
        names = [str(key) for key in table.keys()]  # noqa: SIM118
        self.entries += len(names)
        if self.entries > MAX_ENTRIES:
            raise _Unknown
        return names

    def size(self, stream: Any) -> None:
        self.streams += 1
        size = decoded_size(stream, MAX_STREAM_BYTES)
        self.bytes += size
        if size > MAX_STREAM_BYTES or self.bytes > MAX_TOTAL_BYTES or self.streams > MAX_STREAMS:
            raise _Unknown

    def resources(self, resources: Any, where: Where) -> None:
        """Queue what the resources can draw."""
        if where in self.listed:
            return
        self.listed.add(where)
        for kind in ("/XObject", "/Pattern", "/Font", "/ExtGState"):
            table = get(resources, kind)
            for key in self.names(table):
                obj = get(table, key)
                if kind == "/XObject" and get(obj, "/Subtype") != pikepdf.Name.Form:
                    continue
                if kind == "/Font":
                    self.glyphs(obj, resources, where)
                elif kind == "/ExtGState":
                    self.queue(get(get(obj, "/SMask"), "/G"), resources, where)
                else:
                    self.queue(obj, resources, where)

    def glyphs(self, font: Any, resources: Any, where: Where) -> None:
        """Queue the glyphs of a Type3 font."""
        glyphs = get(font, "/CharProcs")
        if not is_dict(glyphs):
            return
        own = get(font, "/Resources")
        if is_dict(own) and (own.objgen != (0, 0) or font.objgen != (0, 0)):
            resources, where = own, _where(own, font)
        elif is_dict(own):
            raise _Unknown  # nothing tells these resources from others
        if font.objgen != (0, 0):
            if (font.objgen, where) in self.type3:
                return
            self.type3.add((font.objgen, where))
        for glyph in self.names(glyphs):
            self.queue(get(glyphs, glyph), resources, where)

    def show(self, font: Any, items: Any) -> None:
        codes = {code for text in items if isinstance(text, pikepdf.String) for code in bytes(text)}
        if not codes:
            return
        if font is None:
            raise _Unknown  # the font was set by whatever draws this stream
        if font.objgen != (0, 0):
            self.used.setdefault(font.objgen, set()).update(codes)

    def read(self, content: Any, resources: Any) -> None:
        font: Any = None
        stack: list[Any] = []
        for operands, operator in pikepdf.parse_content_stream(content, _OPERATORS):
            self.instructions += 1
            if self.instructions > MAX_INSTRUCTIONS:
                raise _Unknown
            op = str(operator)
            if op == "q":
                if len(stack) >= MAX_STATE:
                    raise _Unknown
                stack.append(font)
            elif op == "Q":
                font = stack.pop() if stack else font
            elif op == "Tf" and len(operands) == 2:
                font = get(get(resources, "/Font"), str(operands[0]))
            elif op == "gs" and len(operands) == 1:
                chosen = get(get(get(resources, "/ExtGState"), str(operands[0])), "/Font")
                if isinstance(chosen, pikepdf.Array) and len(chosen) == 2:
                    font = chosen[0]
            elif op in ("Tj", "'", '"') and operands:
                self.show(font, operands[-1:])
            elif op == "TJ" and operands and isinstance(operands[0], pikepdf.Array):
                self.show(font, operands[0])

    def document(self, pdf: pikepdf.Pdf) -> None:
        for page in pdf.pages:
            resources = inherited(page.obj, "/Resources")
            where = _where(resources, page.obj) if is_dict(resources) else NOTHING
            contents = get(page.obj, "/Contents")
            parts = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
            before = self.bytes
            for part in parts:
                if isinstance(part, pikepdf.Stream):
                    self.size(part)
            if self.bytes - before > MAX_STREAM_BYTES:
                raise _Unknown
            # a page is one stream of instructions, however many parts it has
            self.read(page, resources)
            self.resources(resources, where)
            annots = get(page.obj, "/Annots")
            for annot in list(annots) if isinstance(annots, pikepdf.Array) else []:
                appearance = get(annot, "/AP")
                for key in ("/N", "/R", "/D"):
                    found = get(appearance, key)
                    if isinstance(found, pikepdf.Stream):
                        self.queue(found, None, NOTHING)
                    elif is_dict(found):
                        for state in list(found.keys()):
                            self.queue(get(found, str(state)), None, NOTHING)
        while self.todo:
            content, resources, where = self.todo.pop()
            self.size(content)
            self.read(content, resources)
            self.resources(resources, where)


def used_codes(pdf: pikepdf.Pdf) -> Used | None:
    """The codes shown, by the object number of the font. A font that is not listed shows
    nothing. None when this cannot be known."""
    reader = _Reader()
    try:
        reader.document(pdf)
    except Exception:  # too big, damaged or unclear: the caller then assumes every code
        return None
    return reader.used

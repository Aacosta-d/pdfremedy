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
MAX_INSTRUCTIONS = 5_000_000
MAX_STATE = 256  # q nesting

_OPERATORS = "q Q Tf Tj TJ ' \" gs"

Used = dict[tuple[int, int], set[int]]


class _Unknown(Exception):
    pass


class _Reader:
    def __init__(self) -> None:
        self.used: Used = {}
        self.todo: list[tuple[Any, Any]] = []  # (content, resources)
        self.seen: set[tuple[tuple[int, int], tuple[int, int]]] = set()
        self.listed: set[tuple[int, int]] = set()  # resource dictionaries already queued
        self.bytes = 0
        self.streams = 0
        self.instructions = 0

    def queue(self, content: Any, resources: Any) -> None:
        if not isinstance(content, pikepdf.Stream):
            return
        own = get(content, "/Resources")
        resources = own if is_dict(own) else resources
        where = resources.objgen if is_dict(resources) else (0, 0)
        key = (content.objgen, where)
        if key in self.seen:
            return
        self.seen.add(key)
        self.todo.append((content, resources))

    def size(self, stream: Any) -> None:
        self.streams += 1
        size = decoded_size(stream, MAX_STREAM_BYTES)
        self.bytes += size
        if size > MAX_STREAM_BYTES or self.bytes > MAX_TOTAL_BYTES or self.streams > MAX_STREAMS:
            raise _Unknown

    def resources(self, resources: Any) -> None:
        """Queue what the resources can draw."""
        if is_dict(resources) and resources.objgen != (0, 0):
            if resources.objgen in self.listed:
                return
            self.listed.add(resources.objgen)
        for kind in ("/XObject", "/Pattern", "/Font", "/ExtGState"):
            table = get(resources, kind)
            if not is_dict(table):
                continue
            for key in list(table.keys()):
                obj = get(table, str(key))
                if kind == "/XObject" and get(obj, "/Subtype") != pikepdf.Name.Form:
                    continue
                if kind == "/Font":
                    glyphs = get(obj, "/CharProcs")
                    own = get(obj, "/Resources")
                    if is_dict(glyphs):
                        for glyph in list(glyphs.keys()):
                            self.queue(get(glyphs, str(glyph)), own if is_dict(own) else resources)
                elif kind == "/ExtGState":
                    self.queue(get(get(obj, "/SMask"), "/G"), resources)
                else:
                    self.queue(obj, resources)

    def show(self, font: Any, text: Any) -> None:
        if not isinstance(text, pikepdf.String):
            return
        if font is None:
            raise _Unknown  # the font was set by whatever draws this stream
        if font.objgen != (0, 0):
            self.used.setdefault(font.objgen, set()).update(bytes(text))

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
                self.show(font, operands[-1])
            elif op == "TJ" and operands and isinstance(operands[0], pikepdf.Array):
                for item in operands[0]:
                    self.show(font, item)

    def document(self, pdf: pikepdf.Pdf) -> None:
        for page in pdf.pages:
            resources = inherited(page.obj, "/Resources")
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
            self.resources(resources)
            annots = get(page.obj, "/Annots")
            for annot in list(annots) if isinstance(annots, pikepdf.Array) else []:
                appearance = get(annot, "/AP")
                for key in ("/N", "/R", "/D"):
                    found = get(appearance, key)
                    if isinstance(found, pikepdf.Stream):
                        self.queue(found, None)
                    elif is_dict(found):
                        for state in list(found.keys()):
                            self.queue(get(found, str(state)), None)
        while self.todo:
            content, resources = self.todo.pop()
            self.size(content)
            self.read(content, resources)
            self.resources(resources)


def used_codes(pdf: pikepdf.Pdf) -> Used | None:
    """The codes shown, by the object number of the font. A font that is not listed shows
    nothing. None when this cannot be known."""
    reader = _Reader()
    try:
        reader.document(pdf)
    except Exception:  # too big, damaged or unclear: the caller then assumes every code
        return None
    return reader.used

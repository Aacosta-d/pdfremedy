"""Pictures of the figures for the review page, rendered with pdfium (pypdfium2, BSD/Apache).

Runs only in the isolated child (ADR 0008), so a crash or a stuck renderer ends that file and
nothing else. PNG is written here with zlib.
"""

from __future__ import annotations

import io
import re
import struct
import zlib
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from pdfremedy.fixes._bounds import Bounds
from pdfremedy.fixes._util import get, inherited, is_dict, read_stream

Rect = tuple[float, float, float, float]

MAX_SIDE = 640  # pixels of a cut-out
MAX_PAGE_SIDE = 800  # pixels of a whole page
MAX_PAGE_PIXELS = 4_000_000  # of the bitmap a cut-out is taken from
MAX_IMAGE_PIXELS = 100_000_000  # a page with a bigger image is not rendered
MAX_PAGE_IMAGE_PIXELS = 200_000_000  # of all the images a page can reach
MAX_RESOURCES = 20_000  # objects looked at for one page
_INLINE = re.compile(rb"(?<![^\x00\t\n\f\r ])BI(?![^\x00\t\n\f\r /])")
MAX_SCALE = 2.0
MAX_CHARS = 100_000  # of one page, to look for the labels of its fields
MIN_INK = 40  # difference of brightness for text to count as visible
PADDING = 6.0  # points around a figure


def png(width: int, height: int, rgb: bytes) -> bytes:
    """An 8-bit RGB PNG of ``rgb`` (rows of ``width * 3`` bytes)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride : (y + 1) * stride] for y in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


class _TooMuch(Exception):
    """The page's images cannot be bounded, or are over the limits."""


class _Weigh:
    """Adds up the declared pixels of every image a page can make pdfium decode: its resources,
    forms, tiling patterns, soft masks, Type 3 glyphs, annotation appearances and inline
    images. An XObject whose name the content never mentions is not drawn and does not count:
    some producers share one list of images between all pages. Anything unclear raises
    :class:`_TooMuch`."""

    def __init__(self) -> None:
        self.total = 0.0
        self.looked = 0
        self.seen: set[tuple[int, int]] = set()
        self.todo: list[tuple[Any, Any]] = []  # (content stream, resources)

    def image(self, width: Any, height: Any) -> None:
        sizes: list[float] = []
        for value in (width, height):
            if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
                raise _TooMuch
            sizes.append(abs(float(value)))
        pixels = sizes[0] * sizes[1]
        self.total += pixels
        if not (pixels <= MAX_IMAGE_PIXELS and self.total <= MAX_PAGE_IMAGE_PIXELS):
            raise _TooMuch

    def new(self, obj: Any) -> bool:
        self.looked += 1
        if self.looked > MAX_RESOURCES:
            raise _TooMuch
        og = obj.objgen
        if og == (0, 0):
            return True
        if og in self.seen:
            return False
        self.seen.add(og)
        return True

    def stream(self, obj: Any, resources: Any) -> None:
        if isinstance(obj, pikepdf.Stream) and self.new(obj):
            own = get(obj, "/Resources")
            self.todo.append((obj, own if is_dict(own) else resources))

    def inline(self, data: bytes | None, content: Any) -> None:
        if data is None:
            raise _TooMuch
        if _INLINE.search(data):
            for instr in pikepdf.parse_content_stream(content):
                if isinstance(instr, pikepdf.ContentStreamInlineImage):
                    header = instr.iimage.obj
                    self.image(header.get("/Width"), header.get("/Height"))

    def resources(self, resources: Any, content: bytes) -> None:
        escaped = b"#" in content  # a name can be written with escapes: count everything
        for kind in ("/XObject", "/Pattern", "/ExtGState", "/Font"):
            table = get(resources, kind)
            if not is_dict(table):
                continue
            for key in list(table.keys()):
                obj = get(table, str(key))
                if kind == "/XObject" and not escaped and str(key).encode() not in content:
                    continue
                if kind == "/XObject" and get(obj, "/Subtype") == pikepdf.Name.Image:
                    if self.new(obj):
                        self.image(get(obj, "/Width"), get(obj, "/Height"))
                        for name in ("/SMask", "/Mask"):
                            mask = get(obj, name)
                            if isinstance(mask, pikepdf.Stream):
                                self.image(get(mask, "/Width"), get(mask, "/Height"))
                elif kind == "/ExtGState":
                    self.stream(get(get(obj, "/SMask"), "/G"), resources)
                elif kind == "/Font":
                    glyphs = get(obj, "/CharProcs")
                    if is_dict(glyphs):
                        own = get(obj, "/Resources")
                        for glyph in list(glyphs.keys()):
                            self.stream(get(glyphs, str(glyph)), own if is_dict(own) else resources)
                else:
                    self.stream(obj, resources)

    def page(self, page: pikepdf.Page) -> None:
        resources = inherited(page.obj, "/Resources")
        contents = get(page.obj, "/Contents")
        parts = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
        data = [read_stream(x) for x in parts if x is not None]
        joined = b"\n".join(x for x in data if x is not None)
        self.inline(None if None in data else joined, page)
        self.resources(resources, joined)
        annots = get(page.obj, "/Annots")
        for annot in list(annots) if isinstance(annots, pikepdf.Array) else []:
            appearance = get(annot, "/AP")
            for key in ("/N", "/R", "/D"):
                found = get(appearance, key)
                if isinstance(found, pikepdf.Stream):
                    self.stream(found, resources)
                elif is_dict(found):
                    for state in list(found.keys()):
                        self.stream(get(found, str(state)), resources)
        while self.todo:
            content, own = self.todo.pop()
            drawn = read_stream(content)
            self.inline(drawn, content)
            self.resources(own, drawn or b"")


@dataclass(frozen=True)
class Shot:
    png: bytes
    whole_page: bool
    uniform: bool
    """Every pixel has the same colour."""


@dataclass(frozen=True)
class View:
    """One page as it is shown: rectangles are in points, x to the right and y down."""

    width: float
    height: float
    scale: float
    conv: Any
    pixels: tuple[int, int, bytes]
    chars: list[tuple[str, Rect]]
    """The visible characters of the page, spaces included."""

    def place(self, rect: Rect) -> Rect:
        """Where a rectangle of page coordinates is on the shown page."""
        x0, y0, x1, y1 = rect
        corners = [self.conv.to_bitmap(x, y) for x in (x0, x1) for y in (y0, y1)]
        xs, ys = [c[0] / self.scale for c in corners], [c[1] / self.scale for c in corners]
        return (min(xs), min(ys), max(xs), max(ys))

    def _span(self, rect: Rect) -> tuple[int, int, int, int]:
        width, height, _ = self.pixels
        left, top, right, bottom = (round(v * self.scale) for v in rect)
        return max(0, left), max(0, top), min(width, right), min(height, bottom)

    def inked(self, rect: Rect) -> bool:
        """True if the area is not one flat colour: text there can be seen."""
        width, _, data = self.pixels
        left, top, right, bottom = self._span(rect)
        if right <= left or bottom <= top:
            return False
        low, high = 255, 0
        for y in range(top, bottom):
            row = data[(y * width + left) * 3 + 1 : (y * width + right) * 3 : 3]  # green
            low, high = min(low, min(row)), max(high, max(row))
        return high - low >= MIN_INK

    def cut(self, rect: Rect) -> tuple[bytes, Rect] | None:
        """A PNG of the area, and the area of whole pixels it shows."""
        width, _, data = self.pixels
        left, top, right, bottom = self._span(rect)
        if right - left < 2 or bottom - top < 2:
            return None
        cut = b"".join(
            data[(y * width + left) * 3 : (y * width + right) * 3] for y in range(top, bottom)
        )
        s = self.scale
        return png(right - left, bottom - top, cut), (left / s, top / s, right / s, bottom / s)


class Renderer:
    """Cut-outs of the pages of one open document (as the passes left it)."""

    def __init__(self, pdf: pikepdf.Pdf, bounds: Bounds, *, forms: bool = False) -> None:
        """``forms`` draws the form fields too."""
        buffer = io.BytesIO()
        pdf.save(
            buffer,
            encryption=False,
            preserve_pdfa=False,
            fix_metadata_version=False,
            compress_streams=False,  # decode nothing while copying
            stream_decode_level=pikepdf.StreamDecodeLevel.none,
        )
        self.data = buffer.getvalue()
        """The document as the passes left it, not encrypted."""
        self._doc = pdfium.PdfDocument(self.data)
        if forms:
            self._doc.init_forms()  # no JavaScript: pdfium is built without it
        self._pdf = pdf
        self._bounds = bounds
        self._safe: dict[int, bool] = {}
        self._boxes: dict[int, dict[int, list[Rect]]] = {}
        self._not_paths: dict[int, set[int]] = {}
        self._bitmap: tuple[tuple[int, float], Any, int, int, bytes] | None = None

    def close(self) -> None:
        self._bitmap = None
        self._doc.close()

    def safe(self, page: int) -> bool:
        """False for a page with too much content, or an image too large, to draw."""
        if page not in self._safe:
            try:
                safe = self._bounds.page_problem(page) is None
                if safe:
                    _Weigh().page(self._pdf.pages[page])
                self._safe[page] = safe
            except Exception:
                self._safe[page] = False
        return self._safe[page]

    def boxes(self, page: int) -> dict[int, list[Rect]]:
        """The rectangles drawn inside each MCID of the page, in page coordinates."""
        if page not in self._boxes:
            found: dict[int, list[Rect]] = {}
            other: set[int] = set()
            try:
                for obj in self._doc[page].get_objects(max_depth=1):
                    mcid = pdfium_c.FPDFPageObj_GetMarkedContentID(obj.raw)
                    if mcid >= 0:
                        found.setdefault(mcid, []).append(obj.get_bounds())
                        if pdfium_c.FPDFPageObj_GetType(obj.raw) != pdfium_c.FPDF_PAGEOBJ_PATH:
                            other.add(mcid)
            except Exception:
                found, other = {}, set()
            self._boxes[page] = found
            self._not_paths[page] = other
        return self._boxes[page]

    def only_paths(self, page: int, mcid: int) -> bool:
        """True if the MCID draws something on the page, and only lines and shapes."""
        return mcid in self.boxes(page) and mcid not in self._not_paths[page]

    def _render(self, index: int, scale: float) -> tuple[Any, int, int, bytes]:
        """The page at ``scale``: (converter, width, height, RGB rows without padding)."""
        if self._bitmap is None or self._bitmap[0] != (index, scale):
            self._bitmap = None
            page = self._doc[index]
            bitmap = page.render(
                scale=scale,  # pyright: ignore[reportArgumentType]
                rev_byteorder=True,
                prefer_bgrx=False,
            )
            conv = bitmap.get_posconv(page)
            width, height, stride = bitmap.width, bitmap.height, bitmap.stride
            data = bytes(bitmap.buffer)
            channels = bitmap.n_channels
            if channels != 3:
                raise ValueError(f"unexpected bitmap with {channels} channels")
            if stride != width * 3:
                data = b"".join(data[y * stride : y * stride + width * 3] for y in range(height))
            self._bitmap = ((index, scale), conv, width, height, data)
        _, conv, width, height, data = self._bitmap
        return conv, width, height, data

    def view(self, index: int, scale: float = 1.6) -> View:
        """The page as it is shown, with its visible characters."""
        page_w, page_h = self._doc[index].get_size()
        if page_w <= 0 or page_h <= 0:
            raise ValueError("page without a size")
        scale = min(scale, (MAX_PAGE_PIXELS / (page_w * page_h)) ** 0.5)
        conv, width, height, data = self._render(index, scale)
        view = View(width / scale, height / scale, scale, conv, (width, height, data), [])
        view.chars.extend(self._chars(index, view))
        return view

    def _chars(self, index: int, view: View) -> list[tuple[str, Rect]]:
        page = self._doc[index]
        text = page.get_textpage()
        out: list[tuple[str, Rect]] = []
        try:
            count = text.count_chars()
            if count > MAX_CHARS:
                return []
            for i in range(count):
                code = pdfium_c.FPDFText_GetUnicode(text.raw, i)
                if code < 32 or code > 0x10FFFF or 0xD800 <= code <= 0xDFFF:
                    continue
                drawn = pdfium_c.FPDFText_GetTextObject(text.raw, i)
                if drawn and (
                    pdfium_c.FPDFTextObj_GetTextRenderMode(drawn)
                    == pdfium_c.FPDF_TEXTRENDERMODE_INVISIBLE
                ):
                    continue
                box = view.place(text.get_charbox(i, loose=True))
                out.append((chr(code), box))
        finally:
            text.close()
        return out

    def shot(self, index: int, rect: Rect | None, longest: int = MAX_PAGE_SIDE) -> Shot:
        """A PNG of ``rect`` (page coordinates) on page ``index``, or of the whole page when
        ``rect`` is None or lies off the page."""
        page_w, page_h = self._doc[index].get_size()
        if page_w <= 0 or page_h <= 0:
            raise ValueError("page without a size")
        most = (MAX_PAGE_PIXELS / (page_w * page_h)) ** 0.5
        if rect is not None:
            x0, y0, x1, y1 = rect
            x0, y0, x1, y1 = x0 - PADDING, y0 - PADDING, x1 + PADDING, y1 + PADDING
            side = max(x1 - x0, y1 - y0, 1.0)
            scale = min(MAX_SCALE, MAX_SIDE / side, most)
            conv, width, height, data = self._render(index, scale)
            corners = [conv.to_bitmap(x, y) for x in (x0, x1) for y in (y0, y1)]
            left = max(0, min(c[0] for c in corners))
            right = min(width, max(c[0] for c in corners))
            top = max(0, min(c[1] for c in corners))
            bottom = min(height, max(c[1] for c in corners))
            if right - left >= 2 and bottom - top >= 2:
                cut = b"".join(
                    data[(y * width + left) * 3 : (y * width + right) * 3]
                    for y in range(top, bottom)
                )
                uniform = cut == cut[:3] * (len(cut) // 3)
                return Shot(png(right - left, bottom - top, cut), False, uniform)
        scale = min(MAX_SCALE, longest / max(page_w, page_h), most)
        _, width, height, data = self._render(index, scale)
        return Shot(png(width, height, data), True, False)

"""Pictures of the figures for the review page, rendered with pdfium (pypdfium2, BSD/Apache).

Runs only in the isolated child (ADR 0008), so a crash or a stuck renderer ends that file and
nothing else. PNG is written here with zlib.
"""

from __future__ import annotations

import io
import struct
import zlib
from dataclasses import dataclass
from typing import Any

import pikepdf
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from pdfremedy.fixes._bounds import Bounds
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict

Rect = tuple[float, float, float, float]

MAX_SIDE = 640  # pixels of a cut-out
MAX_PAGE_SIDE = 800  # pixels of a whole page
MAX_PAGE_PIXELS = 4_000_000  # of the bitmap a cut-out is taken from
MAX_IMAGE_PIXELS = 100_000_000  # a page drawing a bigger image is not rendered
MAX_SCALE = 2.0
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


def _huge_image(resources: Any, seen: set[tuple[int, int]], depth: int) -> bool:
    """True if the resources reach an image whose declared size is over the limit."""
    xobjects = get(resources, "/XObject")
    if not is_dict(xobjects):
        return False
    for key in list(xobjects.keys()):
        obj = get(xobjects, str(key))
        if not isinstance(obj, pikepdf.Stream) or obj.objgen in seen:
            continue
        seen.add(obj.objgen)
        if get(obj, "/Subtype") == pikepdf.Name.Image:
            sizes = [get(obj, "/Width"), get(obj, "/Height")]
            for mask in (get(obj, "/SMask"), get(obj, "/Mask")):
                if isinstance(mask, pikepdf.Stream):
                    sizes += [get(mask, "/Width"), get(mask, "/Height")]
            for w, h in zip(sizes[::2], sizes[1::2], strict=True):
                if isinstance(w, int) and isinstance(h, int) and w * h > MAX_IMAGE_PIXELS:
                    return True
        elif depth < MAX_DEPTH and _huge_image(get(obj, "/Resources"), seen, depth + 1):
            return True
    return False


@dataclass(frozen=True)
class Shot:
    png: bytes
    whole_page: bool
    uniform: bool
    """Every pixel has the same colour."""


class Renderer:
    """Cut-outs of the pages of one open document (as the passes left it)."""

    def __init__(self, pdf: pikepdf.Pdf, bounds: Bounds) -> None:
        buffer = io.BytesIO()
        pdf.save(buffer, encryption=False, preserve_pdfa=False, fix_metadata_version=False)
        self._doc = pdfium.PdfDocument(buffer.getvalue())
        self._pdf = pdf
        self._bounds = bounds
        self._safe: dict[int, bool] = {}
        self._boxes: dict[int, dict[int, list[Rect]]] = {}
        self._bitmap: tuple[tuple[int, float], Any, int, int, bytes] | None = None

    def close(self) -> None:
        self._bitmap = None
        self._doc.close()

    def safe(self, page: int) -> bool:
        """False for a page with too much content, or an image too large, to draw."""
        if page not in self._safe:
            obj = self._pdf.pages[page].obj
            try:
                self._safe[page] = self._bounds.page_problem(page) is None and not _huge_image(
                    inherited(obj, "/Resources"), set(), 0
                )
            except Exception:
                self._safe[page] = False
        return self._safe[page]

    def boxes(self, page: int) -> dict[int, list[Rect]]:
        """The rectangles drawn inside each MCID of the page, in page coordinates."""
        if page not in self._boxes:
            found: dict[int, list[Rect]] = {}
            try:
                for obj in self._doc[page].get_objects(max_depth=1):
                    mcid = pdfium_c.FPDFPageObj_GetMarkedContentID(obj.raw)
                    if mcid >= 0:
                        found.setdefault(mcid, []).append(obj.get_bounds())
            except Exception:
                found = {}
            self._boxes[page] = found
        return self._boxes[page]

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

    def shot(self, index: int, rect: Rect | None) -> Shot:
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
        scale = min(MAX_SCALE, MAX_PAGE_SIDE / max(page_w, page_h), most)
        _, width, height, data = self._render(index, scale)
        return Shot(png(width, height, data), True, False)

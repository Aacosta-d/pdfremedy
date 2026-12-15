"""Page rendering with pdftoppm and exact pixel comparison."""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from bench.compare import PageComparison, compare_hashes, sha256_hex
from bench.tools import EXTERNAL_TOOL_AS, run, which

CHUNK_PAGES = 10
CHUNK_TIMEOUT = 300.0
FAILED = "render-failed"
# Differing pages get before/after/diff PNGs for a person to look at. A pass that changes every
# page of a long document would otherwise render thousands of images.
MAX_DIFF_PAGES = 50


def read_ppm(path: Path) -> tuple[int, int, bytes]:
    """Decode a binary PNM (P4/P5/P6) file to (width, height, raw pixel bytes).

    Raises ``ValueError`` if the header is malformed or the pixel data is not exactly the size
    the header promises (a truncated file must never be hashed as if it were a page).
    """
    data = path.read_bytes()
    pos = 0
    tokens: list[bytes] = []
    want = 3 if data[:2] == b"P4" else 4
    while len(tokens) < want:
        while pos < len(data) and data[pos : pos + 1].isspace():
            pos += 1
        if data[pos : pos + 1] == b"#":
            while data[pos : pos + 1] not in (b"\n", b""):
                pos += 1
            continue
        start = pos
        while pos < len(data) and not data[pos : pos + 1].isspace():
            pos += 1
        if start == pos:
            raise ValueError("PNM header is incomplete")
        tokens.append(data[start:pos])
    pos += 1  # single whitespace byte after the header
    magic = tokens[0]
    if magic not in (b"P4", b"P5", b"P6"):
        raise ValueError(f"not a binary PNM: {magic!r}")
    try:
        width, height = int(tokens[1]), int(tokens[2])
        maxval = int(tokens[3]) if magic != b"P4" else 1
    except ValueError as exc:
        raise ValueError("PNM header has a non-numeric field") from exc
    if width <= 0 or height <= 0 or not 0 < maxval < 65536:
        raise ValueError("PNM header has an invalid size or maxval")
    if magic == b"P4":
        expected = ((width + 7) // 8) * height
    else:
        expected = width * height * (3 if magic == b"P6" else 1) * (2 if maxval > 255 else 1)
    raw = data[pos:]
    if len(raw) != expected:
        raise ValueError(f"PNM pixel data is {len(raw)} bytes, header promises {expected}")
    return width, height, raw


def _render_chunk(pdf: Path, first: int, last: int, dpi: int, out_dir: Path) -> dict[int, Path]:
    prefix = out_dir / "p"
    r = run(
        [
            which("pdftoppm"),
            "-r",
            str(dpi),
            "-f",
            str(first),
            "-l",
            str(last),
            str(pdf),
            str(prefix),
        ],
        timeout=CHUNK_TIMEOUT,
        limit_as=EXTERNAL_TOOL_AS,
    )
    pages: dict[int, Path] = {}
    if r.returncode != 0:
        return pages  # whatever it wrote cannot be trusted: every page of the chunk fails
    for p in out_dir.glob("p-*.ppm"):
        m = re.fullmatch(r"p-(\d+)\.ppm", p.name)
        if m:
            pages[int(m.group(1))] = p
    return pages


def _save_diff_images(
    a: tuple[int, int, bytes] | None,
    b: tuple[int, int, bytes] | None,
    page: int,
    diffs_dir: Path,
) -> None:
    from PIL import Image, ImageChops

    diffs_dir.mkdir(parents=True, exist_ok=True)

    def img(t: tuple[int, int, bytes]) -> Image.Image:
        w, h, raw = t
        mode = "RGB" if len(raw) == w * h * 3 else "L"
        return Image.frombytes(mode, (w, h), raw[: w * h * (3 if mode == "RGB" else 1)])

    ia = img(a).convert("RGB") if a else None
    ib = img(b).convert("RGB") if b else None
    if ia:
        ia.save(diffs_dir / f"page{page:04d}-before.png")
    if ib:
        ib.save(diffs_dir / f"page{page:04d}-after.png")
    if ia and ib and ia.size == ib.size:
        mask = ImageChops.difference(ia, ib).convert("L").point(lambda v: 255 if v else 0)  # type: ignore[reportUnknownLambdaType]
        base = ia.convert("L").point(lambda v: 128 + v // 2).convert("RGB")  # type: ignore[reportUnknownLambdaType]
        red = Image.new("RGB", ia.size, (255, 0, 0))
        base.paste(red, mask=mask)
        base.save(diffs_dir / f"page{page:04d}-diff.png")


@dataclass(frozen=True)
class RenderSide:
    """What rendering one PDF measured: a hash and a size per page, and the pages that failed.

    A failed page holds the ``FAILED`` marker and no size, so it can never equal a real page.
    """

    hashes: list[str]
    sizes: list[list[int] | None]
    failed_pages: list[int]

    def to_json(self) -> dict[str, Any]:
        return {"hashes": self.hashes, "sizes": self.sizes, "failed_pages": self.failed_pages}

    @staticmethod
    def from_json(d: dict[str, Any]) -> RenderSide:
        return RenderSide(list(d["hashes"]), list(d["sizes"]), list(d["failed_pages"]))


def render_side(
    pdf: Path, count: int, dpi: int, scratch: Path | None = None, chunk: int = CHUNK_PAGES
) -> RenderSide:
    """Render pages 1..count of ``pdf`` and keep each page's hash and size, not its pixels."""
    hashes: list[str] = []
    sizes: list[list[int] | None] = []
    failed: list[int] = []
    tmp_root = Path(tempfile.mkdtemp(prefix="render-", dir=scratch))
    try:
        for first in range(1, count + 1, chunk):
            last = min(first + chunk - 1, count)
            d = tmp_root / "chunk"
            d.mkdir()
            files = _render_chunk(pdf, first, last, dpi, d)
            for page in range(first, last + 1):
                t = _read_page(files.get(page))
                if t is None:
                    failed.append(page)
                    hashes.append(FAILED)
                    sizes.append(None)
                else:
                    hashes.append(sha256_hex(f"{t[0]}x{t[1]}:".encode() + t[2]))
                    sizes.append([t[0], t[1]])
            shutil.rmtree(d)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    return RenderSide(hashes, sizes, failed)


def _read_page(path: Path | None) -> tuple[int, int, bytes] | None:
    if path is None:
        return None
    try:
        return read_ppm(path)
    except ValueError:
        return None


def compare_sides(a: RenderSide, b: RenderSide) -> tuple[PageComparison, dict[str, Any]]:
    """Compare two measured sides exactly. A page's hash covers its size, so a size change differs.

    Returns the comparison and counters (``size_mismatch``, ``failed_pages_in``,
    ``failed_pages_out``). A page that failed to render on either side was not compared.
    """
    comp = compare_hashes(a.hashes, b.hashes)
    ok = sum(
        1 for i in range(comp.pages_compared) if a.hashes[i] != FAILED and b.hashes[i] != FAILED
    )
    size_mismatch = sum(
        1
        for sa, sb in zip(a.sizes, b.sizes, strict=False)
        if sa is not None and sb is not None and sa != sb
    )
    return replace(comp, pages_compared=ok), {
        "size_mismatch": size_mismatch,
        "failed_pages_in": a.failed_pages,
        "failed_pages_out": b.failed_pages,
    }


def save_diff_pages(
    pdf_in: Path,
    pdf_out: Path,
    pages_in: int,
    pages_out: int,
    pages: list[int],
    dpi: int,
    diffs_dir: Path,
    scratch: Path | None = None,
) -> None:
    """Render both sides of the differing pages again and write before/after/diff PNGs.

    Measuring keeps only hashes, so the pixels have to be rendered a second time. Only the
    first ``MAX_DIFF_PAGES`` pages are written.
    """
    tmp_root = Path(tempfile.mkdtemp(prefix="diff-", dir=scratch))
    try:
        for page in pages[:MAX_DIFF_PAGES]:
            imgs: list[tuple[int, int, bytes] | None] = []
            for side, pdf, count in (("in", pdf_in, pages_in), ("out", pdf_out, pages_out)):
                if page > count:
                    imgs.append(None)
                    continue
                d = tmp_root / side
                d.mkdir()
                imgs.append(_read_page(_render_chunk(pdf, page, page, dpi, d).get(page)))
                shutil.rmtree(d)
            if imgs[0] is not None or imgs[1] is not None:
                _save_diff_images(imgs[0], imgs[1], page, diffs_dir)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def compare_renders(
    pdf_in: Path,
    pdf_out: Path,
    pages_in: int,
    pages_out: int,
    dpi: int,
    diffs_dir: Path | None = None,
    scratch: Path | None = None,
    chunk: int = CHUNK_PAGES,
) -> tuple[PageComparison, dict[str, Any]]:
    """Render every page of both files and compare decoded pixels exactly."""
    a = render_side(pdf_in, pages_in, dpi, scratch, chunk)
    b = render_side(pdf_out, pages_out, dpi, scratch, chunk)
    comp, counters = compare_sides(a, b)
    if comp.differing and diffs_dir is not None:
        save_diff_pages(
            pdf_in, pdf_out, pages_in, pages_out, comp.differing, dpi, diffs_dir, scratch
        )
    return comp, counters

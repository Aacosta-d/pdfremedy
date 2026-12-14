"""Page rendering with pdftoppm and exact pixel comparison."""

from __future__ import annotations

import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

from bench.compare import PageComparison, compare_hashes, sha256_hex
from bench.tools import EXTERNAL_TOOL_AS, run, which

CHUNK_PAGES = 10
CHUNK_TIMEOUT = 300.0
FAILED = "render-failed"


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
    """Render every page of both files and compare decoded pixels exactly.

    Returns the comparison and a dict of counters (``size_mismatch``, ``failures_in``,
    ``failures_out``). A page's hash covers its width, height and pixel bytes, so a size
    change is also a difference.
    """
    n = max(pages_in, pages_out)
    in_hashes: list[str] = []
    out_hashes: list[str] = []
    size_mismatch = 0
    failed_pages: dict[str, list[int]] = {"in": [], "out": []}
    tmp_root = Path(tempfile.mkdtemp(prefix="render-", dir=scratch))
    try:
        for first in range(1, n + 1, chunk):
            last = min(first + chunk - 1, n)
            sides: dict[str, dict[int, Path]] = {}
            for side, pdf, count in (("in", pdf_in, pages_in), ("out", pdf_out, pages_out)):
                d = tmp_root / side
                d.mkdir()
                if first <= count:
                    sides[side] = _render_chunk(pdf, first, min(last, count), dpi, d)
                else:
                    sides[side] = {}
            for page in range(first, last + 1):
                imgs: dict[str, tuple[int, int, bytes] | None] = {}
                hashes: dict[str, str | None] = {}
                for side, count in (("in", pages_in), ("out", pages_out)):
                    if page > count:
                        imgs[side], hashes[side] = None, None
                        continue
                    path = sides[side].get(page)
                    t: tuple[int, int, bytes] | None = None
                    if path is not None:
                        try:
                            t = read_ppm(path)
                        except ValueError:
                            t = None
                    if t is None:
                        failed_pages[side].append(page)
                        imgs[side], hashes[side] = None, FAILED
                    else:
                        imgs[side] = t
                        hashes[side] = sha256_hex(f"{t[0]}x{t[1]}:".encode() + t[2])
                a, b = imgs["in"], imgs["out"]
                if a and b and (a[0], a[1]) != (b[0], b[1]):
                    size_mismatch += 1
                hi, ho = hashes["in"], hashes["out"]
                if hi is not None:
                    in_hashes.append(hi)
                if ho is not None:
                    out_hashes.append(ho)
                if hi != ho and diffs_dir is not None:
                    _save_diff_images(a, b, page, diffs_dir)
            shutil.rmtree(tmp_root / "in")
            shutil.rmtree(tmp_root / "out")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
    comp = compare_hashes(in_hashes, out_hashes)
    # A page that failed to render on either side was not compared.
    ok = sum(
        1 for i in range(comp.pages_compared) if in_hashes[i] != FAILED and out_hashes[i] != FAILED
    )
    comp = replace(comp, pages_compared=ok)
    return comp, {
        "size_mismatch": size_mismatch,
        "failed_pages_in": failed_pages["in"],
        "failed_pages_out": failed_pages["out"],
    }

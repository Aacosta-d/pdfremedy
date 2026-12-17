"""Draw what the artifacts-graphics pass would mark, to check by eye that nothing carries meaning.

    uv run python tools/review_artifacts.py DIR_OR_FILE [--sample 20 --seed 1] [--ids ID ...]
        [--out DIR]

For each PDF the pass runs in memory (nothing is written to the file). Every page it changes is
rendered with pdftoppm at 72 dpi, and the paths it would mark as artifacts are outlined in red.
Untagged paths it leaves alone (rectangles with no text, curves, other shapes) are outlined in
blue. PNGs go to --out (default ./review-artifacts). With --sample N, files are taken in a
seeded random order until N of them have a page the pass changes. With --ids, only files
whose name contains one of the ids are reviewed. Lines the pass leaves alone because they are
part of a dense pattern or cross text are outlined in blue too.
"""

from __future__ import annotations

import argparse
import random
import re
import signal
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import pikepdf
from PIL import Image, ImageDraw

from pdfremedy.core.model import Context
from pdfremedy.fixes._linktext import Rect, to_layout_space
from pdfremedy.fixes._util import inherited
from pdfremedy.fixes.artifacts_graphics import PageAnalysis, analyse

PER_DOC_SECONDS = 180
MAX_PAGES_PER_DOC = 6
RED = (230, 0, 0)
BLUE = (0, 90, 255)


class _Timeout(Exception):
    pass


def _alarm(_signum: int, _frame: Any) -> None:
    raise _Timeout


def pixel_box(
    rect: Rect, mediabox: tuple[float, float, float, float], rotate: int, scale: float
) -> Rect:
    """A box in default user space as pixels of the rendered page (origin top-left)."""
    lx0, ly0, lx1, ly1 = to_layout_space(rect, mediabox, rotate)
    x0, y0, x1, y1 = mediabox
    height = (x1 - x0) if rotate in (90, 270) else (y1 - y0)
    return (lx0 * scale, (height - ly1) * scale, lx1 * scale, (height - ly0) * scale)


def render_page(path: Path, number: int, dpi: int = 72) -> Image.Image | None:
    with tempfile.TemporaryDirectory() as d:
        base = Path(d) / "page"
        cmd = ["pdftoppm", "-r", str(dpi), "-f", str(number), "-l", str(number)]
        cmd += ["-png", "-singlefile", str(path), str(base)]
        r = subprocess.run(  # noqa: S603  (a fixed program, the file name is one argument)
            cmd, capture_output=True, check=False, timeout=PER_DOC_SECONDS
        )
        png = base.with_suffix(".png")
        if r.returncode != 0 or not png.exists():
            return None
        with Image.open(png) as im:
            return im.convert("RGB")


def outline(im: Image.Image, boxes: list[Rect], colour: tuple[int, int, int]) -> None:
    draw = ImageDraw.Draw(im)
    for x0, y0, x1, y1 in boxes:
        # a thin mark stays visible when it is outlined: grow it to at least 3 px
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        w, h = max(x1 - x0, 3.0), max(y1 - y0, 3.0)
        draw.rectangle(
            (cx - w / 2 - 1, cy - h / 2 - 1, cx + w / 2 + 1, cy + h / 2 + 1), outline=colour
        )


def page_geometry(pdf: pikepdf.Pdf, index: int) -> tuple[tuple[float, float, float, float], int]:
    obj = pdf.pages[index].obj
    box = [float(v) for v in inherited(obj, "/MediaBox")]
    rotate = int(inherited(obj, "/Rotate") or 0) % 360
    return (box[0], box[1], box[2], box[3]), rotate if rotate in (90, 180, 270) else 0


def review(path: Path, out: Path) -> tuple[int, int, int] | None:
    """Review one file. Returns (pages changed, paths marked, paths left) or None if the pass
    changes nothing or the file cannot be read."""
    try:
        pdf = pikepdf.open(path)
    except Exception:
        return None
    with pdf:
        try:
            pages, _ = analyse(pdf, Context(source=path))
        except Exception:
            return None
        changed: list[PageAnalysis] = [p for p in pages if p.decorative]
        if not changed:
            return None
        marked = sum(len(p.decorative) for p in changed)
        left = sum(len(p.left) for p in changed)
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem)[:60]
        for p in changed[:MAX_PAGES_PER_DOC]:
            im = render_page(path, p.index + 1)
            if im is None:
                continue
            mediabox, rotate = page_geometry(pdf, p.index)
            outline(im, [pixel_box(r, mediabox, rotate, 1.0) for r in p.left], BLUE)
            outline(im, [pixel_box(s.bbox, mediabox, rotate, 1.0) for s in p.decorative], RED)
            im.save(out / f"{stem}-p{p.index + 1}.png")
    return len(changed), marked, left


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("target", type=Path, help="a PDF or a folder of PDFs")
    ap.add_argument("--sample", type=int, default=0, help="stop after N files that change")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--ids", nargs="+", default=[], help="only files whose name has one of these")
    ap.add_argument("--max-mb", type=float, default=8.0, help="skip bigger files")
    ap.add_argument("--out", type=Path, default=Path("review-artifacts"))
    args = ap.parse_args()
    files = (
        [args.target]
        if args.target.is_file()
        else sorted(
            p for p in args.target.rglob("*.pdf") if p.stat().st_size <= args.max_mb * 1024 * 1024
        )
    )
    if args.ids:
        files = [f for f in files if any(i in f.name for i in args.ids)]
    if args.sample:
        random.Random(args.seed).shuffle(files)  # noqa: S311 (a reproducible sample)
    args.out.mkdir(parents=True, exist_ok=True)
    signal.signal(signal.SIGALRM, _alarm)
    reviewed = unchanged = failed = 0
    for path in files:
        if args.sample and reviewed >= args.sample:
            break
        signal.alarm(PER_DOC_SECONDS)
        try:
            res = review(path, args.out)
        except _Timeout:
            failed += 1
            print(f"{path.name}: timeout", file=sys.stderr)
            continue
        except Exception as e:  # one broken file must not stop the review
            failed += 1
            print(f"{path.name}: {type(e).__name__}", file=sys.stderr)
            continue
        finally:
            signal.alarm(0)
        if res is None:
            unchanged += 1
            continue
        reviewed += 1
        print(f"{path.name}: {res[0]} page(s) changed, {res[1]} path(s) marked, {res[2]} left")
    print(f"reviewed {reviewed}, unchanged or unreadable {unchanged}, failed {failed}")
    print(f"PNGs in {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

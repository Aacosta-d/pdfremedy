"""Draw the tag-basic plan on the rendered pages, to check by eye that the order makes sense.

    uv run python -I tools/review_tagging.py DIR_OR_FILE [--ids ID ...] [--pages N ...]
        [--only-accepted] [--max-pages 6] [--dpi 90] [--out DIR]

The plan (``pdfremedy.fixes._tagplan``) runs in memory; nothing is written to the PDF. Each page
is rendered with pdftoppm and every text block is outlined with its reading-order number and
planned tag (a legend is drawn at the bottom of every image): blue for
``P``, grey for ``Artifact`` (running headers, footers, page numbers),
green for ``Figure`` (images, forms, drawings), red for paths the artifacts-graphics rules mark
as decorative. A refused page gets a caption with the reason. PNGs go to --out (default
./review-tagging), one per page: NAME-pN.png. With --pages only those pages are drawn;
otherwise up to --max-pages pages spread over the document. Files that are already tagged are
skipped. The files are untrusted: they are only read, never run.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pikepdf
from PIL import Image, ImageDraw

from pdfremedy.core.model import Context
from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._tagplan import DocumentPlan, PagePlan, plan_document

PER_DOC_SECONDS = 600
BLUE = (0, 90, 255)
GREY = (120, 120, 120)
GREEN = (0, 150, 60)
RED = (230, 0, 0)
ORANGE = (240, 120, 0)
CAPTION = (255, 235, 150)


def render_page(path: Path, number: int, dpi: int) -> Image.Image | None:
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


def pixels(box: Rect, height: float, scale: float) -> Rect:
    """A box in the plan's page space (origin bottom left) as pixels (origin top left)."""
    return (box[0] * scale, (height - box[3]) * scale, box[2] * scale, (height - box[1]) * scale)


def draw(im: Image.Image, plan: PagePlan, scale: float) -> Image.Image:
    height = plan.size[1]
    d = ImageDraw.Draw(im)
    for mark in plan.decorative:
        x0, y0, x1, y1 = pixels(mark.bbox, height, scale)
        d.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), outline=RED)
    for fig in plan.figures:
        if fig.bbox is None:
            continue
        x0, y0, x1, y1 = pixels(fig.bbox, height, scale)
        d.rectangle((x0, y0, x1, y1), outline=GREEN, width=2)
        d.text((x0 + 3, y0 + 3), f"Figure ({fig.kind})", fill=GREEN)
    for b in plan.blocks:
        x0, y0, x1, y1 = pixels(b.bbox, height, scale)
        if b.attached_to is not None:
            d.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), outline=ORANGE, width=2)
            label = f"+ {b.text[:6]} -> {b.attached_to}"
            d.rectangle((x0 - 1, y1 + 1, x0 + d.textlength(label) + 3, y1 + 12), fill=ORANGE)
            d.text((x0 + 1, y1 + 2), label, fill=(255, 255, 255))
            continue
        if len(b.units) > 1:
            for n, u in enumerate(b.units):
                ux0, uy0, ux1, uy1 = pixels(u.bbox, height, scale)
                d.rectangle((ux0, uy0, ux1, uy1), outline=ORANGE if u.fragment else BLUE)
                d.text((ux0 + 1, uy1 - 11), f"u{n + 1}", fill=ORANGE if u.fragment else BLUE)
        colour = GREY if b.artifact else BLUE
        d.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), outline=colour)
        tag = "Artifact" if b.artifact else "P"
        label = f"{b.order} {tag}{' (rotated)' if b.rotated else ' (placed)' if b.placed else ''}"
        w = d.textlength(label) + 4
        d.rectangle((x0 - 1, y0 - 12, x0 - 1 + w, y0 - 1), fill=colour)
        d.text((x0 + 1, y0 - 11), label, fill=(255, 255, 255))
    return with_bands(im, plan)


LEGEND = (
    (BLUE, "P: text block (number = reading order)"),
    (GREY, "Artifact: running header, footer, page number"),
    (GREEN, "Figure: image, form, drawing"),
    (ORANGE, "+ label: short fragment attached to a line of block N; u1, u2: units in order"),
    (RED, "red outline: decorative path or border, marked as artifact"),
)


def with_bands(im: Image.Image, plan: PagePlan) -> Image.Image:
    """The page with a caption on top when it is refused and a legend at the bottom."""
    top = 18 if plan.refused is not None else 0
    legend = 16 * len(LEGEND) + 6
    out = Image.new("RGB", (im.width, im.height + top + legend), (255, 255, 255))
    d = ImageDraw.Draw(out)
    if plan.refused is not None:
        d.rectangle((0, 0, im.width, top), fill=CAPTION)
        d.text((4, 3), f"REFUSED: {plan.refused}", fill=(0, 0, 0))
    out.paste(im, (0, top))
    y = top + im.height + 4
    for colour, text in LEGEND:
        d.rectangle((6, y + 2, 18, y + 12), outline=colour, width=2)
        d.text((24, y + 1), text, fill=(0, 0, 0))
        y += 16
    return out


def pick_pages(plan: DocumentPlan, wanted: list[int], limit: int) -> list[int]:
    count = len(plan.pages)
    if wanted:
        return [n for n in wanted if 1 <= n <= count]
    if count <= limit:
        return list(range(1, count + 1))
    return sorted({1 + i * (count - 1) // (limit - 1) for i in range(limit)})


def review(path: Path, out: Path, wanted: list[int], limit: int, dpi: int, only_ok: bool) -> str:
    with pikepdf.open(path) as pdf:
        plan = plan_document(pdf, Context(source=path))
    if plan.already_tagged:
        return "already tagged"
    if only_ok and not plan.accepted:
        return f"refused ({plan.reason})"
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem)[:60]
    written = 0
    for n in pick_pages(plan, wanted, limit):
        im = render_page(path, n, dpi)
        if im is None:
            continue
        draw(im, plan.pages[n - 1], dpi / 72).save(out / f"{stem}-p{n}.png")
        written += 1
    state = "accepted" if plan.accepted else f"refused ({plan.reason})"
    return f"{state}, {written} page(s) drawn"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("target", type=Path, help="a PDF or a folder of PDFs")
    ap.add_argument("--ids", nargs="+", default=[], help="only files whose name has one of these")
    ap.add_argument("--pages", type=int, nargs="+", default=[], help="1-based page numbers")
    ap.add_argument("--max-pages", type=int, default=6)
    ap.add_argument("--dpi", type=int, default=90)
    ap.add_argument("--only-accepted", action="store_true")
    ap.add_argument("--out", type=Path, default=Path("review-tagging"))
    args = ap.parse_args()
    files = [args.target] if args.target.is_file() else sorted(args.target.rglob("*.pdf"))
    if args.ids:
        files = [f for f in files if any(i in f.name for i in args.ids)]
    args.out.mkdir(parents=True, exist_ok=True)
    for path in files:
        try:
            result = review(
                path, args.out, args.pages, args.max_pages, args.dpi, args.only_accepted
            )
        except Exception as e:  # one broken file must not stop the review
            result = f"error {type(e).__name__}"
        print(f"{path.name}: {result}")
    print(f"PNGs in {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Draw the tag-basic plan on the rendered pages, to check by eye that the order makes sense.

    uv run python -I tools/review_tagging.py DIR_OR_FILE [--ids ID ...] [--pages N ...]
        [--only-accepted] [--max-pages 6] [--dpi 90] [--out DIR]

    uv run python -I tools/review_tagging.py --written OUTPUT.pdf [--pages N ...] [--max-pages 6]

With ``--written`` the argument is an output of ``pdfremedy fix``: the tool reads its structure
tree and marked content and draws what was really written. Every structure element gets the
number of its place in the tree (reading order) and its tag (blue P, dark blue H1 to H3, teal
Lbl and LBody, green Figure); the L (purple) and LI (orange) elements get a box around all they
hold; an element
with several marked-content pieces numbers them "n.k" in the order of its /K; artifacts are
grey; text that is neither tagged nor an artifact is red.

Without it, the plan (``pdfremedy.fixes._tagplan``) runs in memory; nothing is written to the
PDF. Each page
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
from typing import Any

import pikepdf
from PIL import Image, ImageDraw

from pdfremedy.core.model import Context
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._linktext import Rect, to_layout_space
from pdfremedy.fixes._tagplan import (
    DocumentPlan,
    PagePlan,
    _form_box,  # pyright: ignore[reportPrivateUsage]
    plan_document,
)
from pdfremedy.fixes._util import get, inherited

PER_DOC_SECONDS = 600
BLUE = (0, 90, 255)
GREY = (120, 120, 120)
GREEN = (0, 150, 60)
RED = (230, 0, 0)
ORANGE = (240, 120, 0)
CAPTION = (255, 235, 150)
PURPLE = (150, 0, 190)
TAG_COLOURS = {  # headings dark blue, list parts teal; P and the rest blue
    "H1": (0, 0, 140),
    "H2": (0, 0, 140),
    "H3": (0, 0, 140),
    "Lbl": (0, 140, 140),
    "LBody": (0, 140, 140),
}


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
        tag = "Artifact" if b.artifact else b.role + (" +list" if b.parts else "")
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


RED_TEXT = (200, 0, 0)
Box = tuple[float, float, float, float]


def _union(a: Box | None, b: Box) -> Box:
    if a is None:
        return b
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _mul(m: tuple[float, ...], n: tuple[float, ...]) -> tuple[float, ...]:
    return (
        m[0] * n[0] + m[1] * n[2],
        m[0] * n[1] + m[1] * n[3],
        m[2] * n[0] + m[3] * n[2],
        m[2] * n[1] + m[3] * n[3],
        m[4] * n[0] + m[5] * n[2] + n[4],
        m[4] * n[1] + m[5] * n[3] + n[5],
    )


def _pt(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return (m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])


def _num(x: Any) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def non_text_boxes(page: pikepdf.Page) -> tuple[dict[int, Box], list[Box]]:
    """Boxes (default user space) of what each marked-content sequence draws besides text:
    paths, images and forms. Returns the boxes by MCID and the boxes of plain artifacts."""
    by_mcid: dict[int, Box] = {}
    artifacts: list[Box] = []
    ctm: tuple[float, ...] = (1, 0, 0, 1, 0, 0)
    saved: list[tuple[float, ...]] = []
    stack: list[tuple[str, int | None, Box | None]] = []
    pending: Box | None = None  # the path being built
    res = inherited(page.obj, "/Resources")

    def add(box: Box) -> None:
        if stack:
            kind, mcid, acc = stack[-1]
            stack[-1] = (kind, mcid, _union(acc, box))

    for instr in pikepdf.parse_content_stream(page):
        if isinstance(instr, pikepdf.ContentStreamInlineImage):
            xs, ys = zip(*(_pt(ctm, x, y) for x in (0, 1) for y in (0, 1)), strict=True)
            add((min(xs), min(ys), max(xs), max(ys)))
            continue
        op = str(instr.operator)
        a = [_num(x) for x in instr.operands]
        if op == "q":
            saved.append(ctm)
        elif op == "Q" and saved:
            ctm = saved.pop()
        elif op == "cm" and len(a) == 6:
            ctm = _mul(tuple(a), ctm)
        elif op in ("m", "l", "c", "v", "y", "re"):
            pts = [(a[i], a[i + 1]) for i in range(0, len(a) - 1, 2)]
            if op == "re" and len(a) == 4:
                pts = [(a[0], a[1]), (a[0] + a[2], a[1] + a[3])]
            for x, y in pts:
                px, py = _pt(ctm, x, y)
                pending = _union(pending, (px, py, px, py))
        elif op in ("f", "F", "f*", "B", "B*", "b", "b*", "S", "s"):
            if pending is not None:
                add(pending)
            pending = None
        elif op == "n":
            pending = None
        elif op == "Do" and instr.operands and isinstance(instr.operands[0], pikepdf.Name):
            xobj = get(get(res, "/XObject"), str(instr.operands[0]))
            box = None
            if isinstance(xobj, pikepdf.Stream) and get(xobj, "/Subtype") == pikepdf.Name.Form:
                box = _form_box(xobj, ctm)  # type: ignore[arg-type]
            if box is None:
                xs, ys = zip(*(_pt(ctm, x, y) for x in (0, 1) for y in (0, 1)), strict=True)
                box = (min(xs), min(ys), max(xs), max(ys))
            add(box)
        elif op in ("BDC", "BMC"):
            tag = str(instr.operands[0]) if instr.operands else ""
            mcid = None
            if op == "BDC" and len(instr.operands) > 1:
                props = instr.operands[1]
                if isinstance(props, pikepdf.Dictionary) and "/MCID" in props:
                    mcid = int(props.MCID)
            stack.append((tag, mcid, None))
        elif op == "EMC" and stack:
            kind, mcid, acc = stack.pop()
            if acc is not None:
                if mcid is not None:
                    by_mcid[mcid] = _union(by_mcid.get(mcid), acc)
                elif kind == "/Artifact":
                    artifacts.append(acc)
                add(acc)
    return by_mcid, artifacts


def tree_order(pdf: pikepdf.Pdf) -> dict[tuple[int, int], tuple[int, str, int, int]]:
    """(page index, MCID) -> (element number in tree order, tag, piece, pieces)."""
    pages = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
    out: dict[tuple[int, int], tuple[int, str, int, int]] = {}
    count = 0
    root = get(pdf.Root, "/StructTreeRoot")
    todo: list[tuple[Any, Any]] = [(k, None) for k in reversed(_kids(root))]
    while todo:
        el, inherited_pg = todo.pop()
        if not isinstance(el, pikepdf.Dictionary):
            continue
        pg = get(el, "/Pg") or inherited_pg
        kids = _kids(el)
        marks: list[tuple[int, Any]] = []
        for k in kids:
            if isinstance(k, int):
                marks.append((k, pg))
            elif isinstance(k, pikepdf.Dictionary) and get(k, "/Type") == pikepdf.Name.MCR:
                marks.append((int(k.MCID), get(k, "/Pg") or pg))
        if marks:
            count += 1
            for n, (mcid, page) in enumerate(marks):
                if page is not None and page.objgen in pages:
                    out[(pages[page.objgen], mcid)] = (count, str(el.S)[1:], n + 1, len(marks))
        todo.extend((k, pg) for k in reversed(kids) if isinstance(k, pikepdf.Dictionary))
    return out


def containers(pdf: pikepdf.Pdf) -> dict[int, list[tuple[str, set[int]]]]:
    """For each page index, the list elements (L, LI) that have content on it, each with the
    MCIDs of everything below it on that page."""
    pages = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}
    found: dict[int, list[tuple[str, set[int]]]] = {}

    def below(el: Any, pg: Any, into: dict[int, set[int]], depth: int) -> None:
        if not isinstance(el, pikepdf.Dictionary) or depth > 64:
            return
        here = get(el, "/Pg") or pg
        for k in _kids(el):
            if isinstance(k, int):
                if here is not None and here.objgen in pages:
                    into.setdefault(pages[here.objgen], set()).add(k)
            elif isinstance(k, pikepdf.Dictionary) and get(k, "/Type") == pikepdf.Name.MCR:
                target = get(k, "/Pg") or here
                if target is not None and target.objgen in pages:
                    into.setdefault(pages[target.objgen], set()).add(int(k.MCID))
            else:
                below(k, here, into, depth + 1)

    def visit(el: Any, depth: int) -> None:
        if not isinstance(el, pikepdf.Dictionary) or depth > 64:
            return
        tag = str(get(el, "/S") or "")[1:]
        if tag in ("L", "LI"):
            into: dict[int, set[int]] = {}
            below(el, None, into, 0)
            for index, mcids in into.items():
                found.setdefault(index, []).append((tag, mcids))
        for k in _kids(el):
            visit(k, depth + 1)

    for k in _kids(get(pdf.Root, "/StructTreeRoot")):
        visit(k, 0)
    return found


def _kids(el: Any) -> list[Any]:
    k = get(el, "/K")
    if k is None:
        return []
    return list(k) if isinstance(k, pikepdf.Array) else [k]


def draw_written(
    im: Image.Image,
    glyphs: _mcidtext.PageGlyphs,
    page: pikepdf.Page,
    index: int,
    order: dict[tuple[int, int], tuple[int, str, int, int]],
    height: float,
    scale: float,
    lists: list[tuple[str, set[int]]] | None = None,
) -> Image.Image:
    boxes: dict[int, Box] = {}
    arts: list[Box] = []
    loose: list[Box] = []
    run: Box | None = None
    run_kind = ""

    def flush() -> None:
        nonlocal run
        if run is not None:
            (arts if run_kind == "a" else loose).append(run)
        run = None

    for g in glyphs.glyphs:
        if g.blank or g.box is None:
            continue
        kind = "t" if g.mcid is not None else "a" if g.artifact else "u"
        if kind == "t":
            flush()
            boxes[int(g.mcid or 0)] = _union(boxes.get(int(g.mcid or 0)), g.box)
            continue
        if run is not None and kind != run_kind:
            flush()
        run_kind = kind
        run = _union(run, g.box)
    flush()
    extra, path_arts = non_text_boxes(page)
    for mcid, b in extra.items():
        boxes[mcid] = _union(boxes.get(mcid), to_layout_space(b, glyphs.mediabox, glyphs.rotate))
    arts += [to_layout_space(b, glyphs.mediabox, glyphs.rotate) for b in path_arts]
    d = ImageDraw.Draw(im)
    for b in arts:
        x0, y0, x1, y1 = pixels(b, height, scale)
        d.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), outline=GREY)
    for b in loose:
        x0, y0, x1, y1 = pixels(b, height, scale)
        d.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), outline=RED_TEXT, width=2)
        d.text((x0 + 2, y0 - 11), "UNTAGGED TEXT", fill=RED_TEXT)
    for tag, mcids in lists or []:
        inside = [boxes[m] for m in mcids if m in boxes]
        if not inside:
            continue
        box = inside[0]
        for other in inside[1:]:
            box = _union(box, other)
        grow = 5 if tag == "L" else 3
        x0, y0, x1, y1 = pixels(box, height, scale)
        d.rectangle(
            (x0 - grow, y0 - grow, x1 + grow, y1 + grow),
            outline=PURPLE if tag == "L" else ORANGE,
            width=2,
        )
        d.text((x1 - 14 * len(tag), y1 + grow + 1), tag, fill=PURPLE if tag == "L" else ORANGE)
    for mcid, b in boxes.items():
        info = order.get((index, mcid))
        if info is None:
            colour, label = RED_TEXT, f"MCID {mcid} not in tree"
        else:
            number, tag, piece, pieces = info
            colour = GREEN if tag == "Figure" else TAG_COLOURS.get(tag, BLUE)
            label = f"{number}{f'.{piece}' if pieces > 1 else ''} {tag}"
        x0, y0, x1, y1 = pixels(b, height, scale)
        d.rectangle((x0 - 1, y0 - 1, x1 + 1, y1 + 1), outline=colour, width=2)
        w = d.textlength(label) + 4
        d.rectangle((x0 - 1, y0 - 12, x0 - 1 + w, y0 - 1), fill=colour)
        d.text((x0 + 1, y0 - 11), label, fill=(255, 255, 255))
    return im


def review_written(path: Path, out: Path, wanted: list[int], limit: int, dpi: int) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem)[:60]
    with pikepdf.open(path) as pdf:
        if get(pdf.Root, "/StructTreeRoot") is None:
            return "not tagged"
        count = len(pdf.pages)
        if wanted:
            chosen = [n for n in wanted if 1 <= n <= count]
        elif count <= limit:
            chosen = list(range(1, count + 1))
        else:
            chosen = sorted({1 + i * (count - 1) // (limit - 1) for i in range(limit)})
        order = tree_order(pdf)
        groups = containers(pdf)
        objs = {n - 1: pdf.pages[n - 1].obj.objgen[0] for n in chosen}
        found = _mcidtext.extract(path, objs)
        written = 0
        for n in chosen:
            page = pdf.pages[n - 1]
            im = render_page(path, n, dpi)
            got = found.get(n - 1)
            if im is None or got is None:
                continue
            height = float(im.height) / (dpi / 72)
            im = draw_written(im, got, page, n - 1, order, height, dpi / 72, groups.get(n - 1))
            im.save(out / f"{stem}-written-p{n}.png")
            written += 1
    return f"{written} page(s) drawn"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("target", type=Path, help="a PDF or a folder of PDFs")
    ap.add_argument("--ids", nargs="+", default=[], help="only files whose name has one of these")
    ap.add_argument("--pages", type=int, nargs="+", default=[], help="1-based page numbers")
    ap.add_argument("--max-pages", type=int, default=6)
    ap.add_argument("--dpi", type=int, default=90)
    ap.add_argument("--only-accepted", action="store_true")
    ap.add_argument("--written", action="store_true", help="draw an output file's real tags")
    ap.add_argument("--out", type=Path, default=Path("review-tagging"))
    args = ap.parse_args()
    files = [args.target] if args.target.is_file() else sorted(args.target.rglob("*.pdf"))
    if args.ids:
        files = [f for f in files if any(i in f.name for i in args.ids)]
    args.out.mkdir(parents=True, exist_ok=True)
    for path in files:
        try:
            if args.written:
                result = review_written(path, args.out, args.pages, args.max_pages, args.dpi)
            else:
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

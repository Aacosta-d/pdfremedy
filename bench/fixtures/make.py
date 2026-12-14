"""Generate small synthetic PDFs (and a manifest) for the bench. Never committed.

Usage: ``python -m bench.fixtures.make <out_dir>`` writes ``<out_dir>/pdfs/*.pdf`` and
``<out_dir>/manifest.csv``.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, Pdf

from bench.manifest import Entry, sha256_file, write_manifest


def _font(pdf: Pdf) -> pikepdf.Object:
    return pdf.make_indirect(
        Dictionary(Type=Name.Font, Subtype=Name.Type1, BaseFont=Name.Helvetica)
    )


def _add_page(pdf: Pdf, content: bytes) -> pikepdf.Page:
    pdf.add_blank_page(page_size=(200, 200))
    page = pdf.pages[-1]
    page.Resources = Dictionary(Font=Dictionary(F1=_font(pdf)))
    page.Contents = pdf.make_stream(content)
    return page


def text_content(text: str, mcid: int | None = None) -> bytes:
    body = f"BT /F1 12 Tf 20 150 Td ({text}) Tj ET"
    if mcid is None:
        return body.encode("latin-1")
    return f"/P <</MCID {mcid}>> BDC {body} EMC".encode("latin-1")


def make_text_pdf(path: Path, pages: Sequence[str]) -> Path:
    pdf = pikepdf.new()
    for t in pages:
        _add_page(pdf, text_content(t))
    pdf.save(path)
    return path


def make_rect_pdf(path: Path, rects: Sequence[tuple[int, int, int, int]]) -> Path:
    """One page with black rectangles; a 1x1 rect is a one-pixel mark at 72 dpi."""
    pdf = pikepdf.new()
    ops = " ".join(f"{x} {y} {w} {h} re f" for x, y, w, h in rects)
    _add_page(pdf, f"0 g {ops}".encode("ascii"))
    pdf.save(path)
    return path


def make_tagged_pdf(
    path: Path,
    content_mcids: Sequence[int],
    tree_mcids: Sequence[int],
    use_mcr: bool = False,
    mcr_pg_on_mcr: bool = False,
) -> Path:
    """A tagged page whose content uses ``content_mcids`` and whose tree references
    ``tree_mcids``. Mismatches produce orphans (content only) or dangling refs (tree only).
    """
    pdf = pikepdf.new()
    content = b" ".join(text_content(f"t{m}", m) for m in content_mcids) or b""
    page = _add_page(pdf, content)
    kids: list[object] = []
    for m in tree_mcids:
        if use_mcr:
            d = Dictionary(Type=Name.MCR, MCID=m)
            if mcr_pg_on_mcr:
                d.Pg = page.obj
            kids.append(d)
        else:
            kids.append(m)
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))
    elem = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.P, P=doc, K=Array(kids)))
    if not (use_mcr and mcr_pg_on_mcr):
        elem.Pg = page.obj
    doc.K = Array([elem])
    root.K = Array([doc])
    pdf.Root.StructTreeRoot = root
    pdf.Root.MarkInfo = Dictionary(Marked=True)
    pdf.save(path)
    return path


def make_link_pdf(path: Path) -> Path:
    pdf = pikepdf.new()
    page = _add_page(pdf, text_content("link"))
    annot = pdf.make_indirect(
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Link,
            Rect=[20, 140, 80, 160],
            Border=[0, 0, 0],
            A=Dictionary(S=Name.URI, URI=pikepdf.String("https://example.com/")),
        )
    )
    page.Annots = Array([annot])
    pdf.save(path)
    return path


def make_gradient_pdf(path: Path) -> Path:
    """Many small filled rectangles in different grays, to give the renderer real pixels."""
    pdf = pikepdf.new()
    ops = " ".join(
        f"{i / 20:.2f} g {10 * (i % 20)} {10 * (i // 20)} 10 10 re f" for i in range(400)
    )
    _add_page(pdf, ops.encode("ascii"))
    pdf.save(path)
    return path


FIXTURES: dict[str, Callable[[Path], Path]] = {
    "blank": lambda p: make_text_pdf(p, [""]),
    "text-3pages": lambda p: make_text_pdf(p, ["alpha", "beta", "gamma"]),
    "rect": lambda p: make_rect_pdf(p, [(10, 10, 50, 50)]),
    "gradient": make_gradient_pdf,
    "tagged-ok": lambda p: make_tagged_pdf(p, [0, 1], [0, 1]),
    "tagged-orphan": lambda p: make_tagged_pdf(p, [0, 1], [0]),
    "tagged-dangling": lambda p: make_tagged_pdf(p, [0], [0, 7], use_mcr=True),
    "link": make_link_pdf,
}


def generate(out_dir: Path) -> list[Entry]:
    pdfs = out_dir / "pdfs"
    pdfs.mkdir(parents=True, exist_ok=True)
    entries: list[Entry] = []
    for name, build in FIXTURES.items():
        path = build(pdfs / f"{name}.pdf")
        sha = sha256_file(path)
        entries.append(
            Entry(
                id=sha[:16],
                url="",
                sha256=sha,
                size_bytes=path.stat().st_size,
                doc_type="synthetic",
                path=f"{name}.pdf",
            )
        )
    write_manifest(out_dir / "manifest.csv", entries)
    return entries


if __name__ == "__main__":
    generate(Path(sys.argv[1]))
    print(f"fixtures written to {sys.argv[1]}")

"""Characters of a page with the marked-content ID they sit in, from pdfminer.

pdfminer only parses. Characters drawn by Form XObjects count as having no ID, since a form's
marked content belongs to the form's own stream and not to the page's ``/ParentTree`` array.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from pdfminer.layout import LTChar, LTFigure
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pdfminer.pdftypes import resolve1
from pdfminer.psparser import PSLiteral

from pdfremedy.fixes import _pages
from pdfremedy.fixes._fastdevice import FastAggregator
from pdfremedy.fixes._fasttokens import FastInterpreter
from pdfremedy.fixes._linktext import Rect, to_layout_space

MAX_NODES_PER_PAGE = 2_000_000


@dataclass(frozen=True)
class Glyph:
    """One character: its centre in layout space, whether it is blank, and its MCID (None:
    untagged, an artifact, or drawn by a form)."""

    cx: float
    cy: float
    blank: bool
    mcid: int | None
    box: Rect | None = None
    """The character's box in layout space."""
    artifact: bool = False
    """Drawn inside an /Artifact sequence."""
    text: str = ""
    size: float = 0.0
    """Font size, as ``_pdfminer`` measures it."""
    artifact_mcid: int | None = None
    """The MCID of the /Artifact sequence around it, which should have none."""


class _Aggregator(FastAggregator):
    """Records, for each character drawn on the page itself, the innermost marked content."""

    def __init__(self, rsrcmgr: PDFResourceManager) -> None:
        super().__init__(rsrcmgr, laparams=None)
        # (is artifact, MCID or None) of each open sequence
        self.tags: list[tuple[bool, int | None]] = []
        self.figures = 0
        self.page_mcids: list[int | None] = []
        self.page_artifact: list[tuple[bool, int | None]] = []

    def begin_tag(self, tag: PSLiteral, props: Any = None) -> None:
        mcid: int | None = None
        if isinstance(props, dict):
            value = resolve1(props.get("MCID"))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                mcid = value
        self.tags.append((getattr(tag, "name", None) == "Artifact", mcid))

    def end_tag(self) -> None:
        if self.tags:
            self.tags.pop()

    def begin_figure(self, name: str, bbox: Any, matrix: Any) -> None:
        self.figures += 1
        super().begin_figure(name, bbox, matrix)

    def end_figure(self, _: str) -> None:
        self.figures -= 1
        super().end_figure(_)

    def render_char(self, *args: Any, **kwargs: Any) -> float:
        if self.figures == 0:
            found: int | None = None
            around: tuple[bool, int | None] = (False, None)
            for artifact, mcid in reversed(self.tags):
                if artifact:
                    around = (True, mcid)
                    break
                if mcid is not None:
                    found = mcid
                    break
            self.page_mcids.append(found)
            self.page_artifact.append(around)
        return super().render_char(*args, **kwargs)


class _Interpreter(FastInterpreter):
    def do_BDC(self, tag: Any, props: Any) -> None:
        if isinstance(props, PSLiteral):  # a name: look it up in /Properties
            table = resolve1(self.resources.get("Properties"))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
            if isinstance(table, dict):
                props = resolve1(table.get(props.name))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
        super().do_BDC(tag, props)


@dataclass(frozen=True)
class PageGlyphs:
    """The glyphs of a page, in pdfminer's layout space, and how to get there from default
    user space."""

    glyphs: list[Glyph]
    mediabox: tuple[float, float, float, float]
    rotate: int

    def regions(self, regions: Sequence[Rect]) -> list[Rect]:
        return [to_layout_space(r, self.mediabox, self.rotate) for r in regions]


def _glyphs(agg: _Aggregator) -> list[Glyph]:
    out: list[Glyph] = []
    top = iter(agg.page_mcids)
    art = iter(agg.page_artifact)
    at_top = 0
    seen = 0
    stack: list[tuple[Iterator[Any], bool]] = [(iter(agg.get_result()), True)]
    while stack:
        items, at_page = stack[-1]
        node = next(items, None)
        if node is None:
            stack.pop()
            continue
        seen += 1
        if seen > MAX_NODES_PER_PAGE:
            raise RuntimeError("page layout too large")
        if isinstance(node, LTChar):
            mcid = None
            artifact, own = False, None
            if at_page:
                at_top += 1
                mcid = next(top, None)
                artifact, own = next(art, (False, None))
            text = node.get_text()
            out.append(
                Glyph(
                    float(node.x0 + node.x1) / 2,
                    float(node.y0 + node.y1) / 2,
                    not text.strip(),
                    mcid,
                    (float(node.x0), float(node.y0), float(node.x1), float(node.y1)),
                    artifact,
                    text,
                    float(node.size),
                    own,
                )
            )
        elif isinstance(node, LTFigure):
            stack.append((iter(node), False))
    if at_top != len(agg.page_mcids):
        raise RuntimeError("characters and marked content do not line up")
    return out


def extract(source: Path | BinaryIO, pages: dict[int, int]) -> dict[int, PageGlyphs]:
    """Glyphs of each page in ``pages`` (index -> page object number), keyed by index. A page
    that pdfminer cannot read, or that does not match, is missing from the result."""
    if not isinstance(source, Path):
        return dict(_read(source, pages))
    return dict(_pages.read(_read, source, pages))


def _read(source: Path | BinaryIO, pages: dict[int, int]) -> Iterator[tuple[int, PageGlyphs]]:
    if not pages:
        return
    rsrc = PDFResourceManager()
    device = _Aggregator(rsrc)
    interp = _Interpreter(rsrc, device)
    if isinstance(source, Path):
        found = _pages.miner_pages(source)
    else:
        source.seek(0)
        found = PDFPage.get_pages(source, check_extractable=False)
    try:
        for index, page in enumerate(found):
            if index > max(pages):
                break
            if pages.get(index) != page.pageid:
                continue
            device.tags = []
            device.figures = 0
            device.page_mcids = []
            device.page_artifact = []
            try:
                interp.process_page(page)
                glyphs = _glyphs(device)
                x0, y0, x1, y1 = (float(v) for v in page.mediabox)
                rotate = page.rotate if page.rotate in (90, 180, 270) else 0
            except Exception:  # noqa: S112  (a page pdfminer cannot read)
                continue
            yield index, PageGlyphs(glyphs, (x0, y0, x1, y1), rotate)
    except Exception:  # noqa: S110  (a file pdfminer cannot read: keep what we have)
        pass


def inside(glyph: Glyph, regions: Sequence[Rect]) -> bool:
    return any(r[0] <= glyph.cx <= r[2] and r[1] <= glyph.cy <= r[3] for r in regions)

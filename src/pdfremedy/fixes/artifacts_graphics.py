"""Mark decorative graphics as artifacts in tagged documents.

See docs/decisions/0006-artifacts-and-link-structure.md. A painted path that is outside any
marked content becomes ``/Artifact`` marked content only when it is

1. a straight line, stroked, at least 6 pt long, whose box and line width are both at most
   2 pt across;
2. a filled rectangle at most 2 pt across, at least 6 pt long and at least 5 times longer
   than it is thick (squares and dots are not rules);
3. a filled rectangle (axis-aligned, thicker than 2 pt) with text inside, all of it tagged, or
   one with no text that is an empty cell of a shaded table row (see ``_continue_rows``).

"Across" is measured after the current matrix, in default user space. The line width comes
from ``w`` or an ExtGState ``/LW`` (restored by ``Q``, 1 by default) and is scaled by the
larger of the matrix's area scale and axis scales. Filled and stroked rectangles (``B``,
``b``) count like filled ones, when they come from ``re``.

Candidates of rules 1 and 2 are still left alone when they are

- in a group of 12 or more parallel ones at most 3 pt apart that overlap along their length
  (a barcode or a pattern), counted as patterns;
- horizontal and cross a character at 30% to 70% of its height (strikethrough), counted as
  lines through text. This needs the text positions, so a page with horizontal candidates
  whose text cannot be read is left alone.

Candidates of every rule are also left alone when they sit within 3 pt of three or more other
untagged paths that were left alone (a QR code, a chart, an icon), counted as lines or
rectangles next to a graphic. Images and shadings are not counted as neighbours.

Three more shapes are artifacts too:

4. a corner: a filled ``re`` at most 2 pt across both ways that covers or adjoins (gap at most
   0.1 pt) an end of a rule the pass marks on the page, or of one already inside ``/Artifact``,
   or that touches two or more of them. Squares touching each other count as one. A square
   along the middle of a single rule may be a point of a plot and is left. More than 8
   different squares touching each other are a drawing;
5. an invisible rectangle: a ``re`` only filled with plain DeviceGray, DeviceRGB or
   DeviceCMYK white, with no ExtGState in force that changes blending, alpha, soft mask,
   overprint or transfer, and with nothing painted under it (an overlap of up to 0.15 pt does
   not count: cells drawn side by side often share such a strip). If anything at all was painted
   before it, no character of the page may be over it either. It changes no pixel, so no other
   rule applies to it and it never counts as a path left alone;
6. a frame: a ``re`` only stroked, more than 12 pt across both ways, with at least 3 non-blank
   characters inside and no untagged one.

Corners and frames are left alone next to a graphic, like the other candidates. The
comparisons of rules 4 to 6 have a budget for the whole document; once it is spent they mark
nothing more, and the other rules go on.

Marked content with no MCID that is not an artifact counts as if it was not there, unless it
says it is content (``/Figure``, ``/Form``, ``/Formula``, ``/ADBE_FillSign``, or an ``/Alt``,
``/ActualText`` or ``/E``): paths there are reported and never marked.

Everything else is left as it is and counted in the report.
"""

from __future__ import annotations

import contextlib
import zlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _pages
from pdfremedy.fixes._artifact_chars import MAX_CHECKS, PageChars, iter_chars, same_box
from pdfremedy.fixes._artifact_near import near_graphics
from pdfremedy.fixes._artifact_patterns import dense_groups
from pdfremedy.fixes._artifact_scan import (
    MAX_DOCUMENT_OPERATORS,
    MAX_OPERATORS,
    Budget,
    Counts,
    Fill,
    PageScan,
    Span,
    scan_page,
)
from pdfremedy.fixes._artifact_shapes import Pairs, corners, grown
from pdfremedy.fixes._bounds import Bounds, bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._linktext import Rect
from pdfremedy.fixes._util import inherited, struct_root

# Operators that may sit between two decorative paths that share one sequence.
_BETWEEN = frozenset(
    {"w", "J", "j", "M", "d", "ri", "i", "gs", "CS", "cs", "SC", "SCN"}
    | {"sc", "scn", "G", "g", "RG", "rg", "K", "k"}
)


_NEAR_CAPPED = "Too many marks to compare on this page: every line and rectangle was left alone."
_TOO_MUCH = "Page left alone: too much content to read safely."

ROW_TOL = 0.1  # points: how much the top and bottom of two cells of a row may differ
ROW_GAP = 0.1  # points: how far apart, or how much over each other, their sides may be
FRAME_TEXT = 3  # non-blank characters inside a frame


@dataclass
class PageAnalysis:
    index: int
    scan: PageScan
    decorative: list[Span]
    row_cells: dict[int, frozenset[int]] = field(default_factory=lambda: {})
    rects_no_text: int = 0
    rects_untagged_text: int = 0
    left: list[Rect] = field(default_factory=lambda: [])
    """Boxes of the untagged paths the pass did not mark (for the review tool)."""
    patterns: int = 0
    """Groups of many parallel lines that were left alone."""
    pattern_lines: int = 0
    through_text: int = 0
    """Horizontal lines left alone because they cross text at mid height."""
    near_graphic: int = 0
    """Candidates left alone because they sit next to a graphic that was left alone."""
    near_capped: bool = False
    """The neighbour check needed too many comparisons: every candidate was left alone."""
    hidden: frozenset[int] = frozenset()
    """``start`` of the invisible rectangles: no guard applies to them."""
    added: frozenset[int] = frozenset()
    """The invisible ones that only that rule marks: they are no part of any pattern."""
    framed: list[Span] = field(default_factory=lambda: [])
    """Frames around tagged text."""
    corners: list[Span] = field(default_factory=lambda: [])
    """Tiny rectangles that may be corners of the rules on the page."""
    pairs: Pairs = field(default_factory=Pairs)
    """The comparisons the document may still make for corners, white boxes and frames."""


def _groups(decorative: list[Span], instructions: list[Any]) -> list[tuple[int, int]]:
    """Ranges (first construction operator, painting operator) to wrap, merging neighbours
    that have only color or line-style operators between them."""
    out: list[tuple[int, int]] = []
    for span in sorted(decorative, key=lambda s: s.start):
        if out:
            first, last = out[-1]
            between = instructions[last + 1 : span.start]
            if all(
                isinstance(i, pikepdf.ContentStreamInstruction) and str(i.operator) in _BETWEEN
                for i in between
            ):
                out[-1] = (first, span.end)
                continue
        out.append((span.start, span.end))
    return out


def _rewrite(instructions: list[Any], decorative: list[Span]) -> bytes:
    begin = pikepdf.ContentStreamInstruction([pikepdf.Name.Artifact], pikepdf.Operator("BMC"))
    end = pikepdf.ContentStreamInstruction([], pikepdf.Operator("EMC"))
    starts = {a for a, _ in _groups(decorative, instructions)}
    ends = {b for _, b in _groups(decorative, instructions)}
    out: list[Any] = []
    for i, instr in enumerate(instructions):
        if i in starts:
            out.append(begin)
        out.append(instr)
        if i in ends:
            out.append(end)
    return pikepdf.unparse_content_stream(out)


def _rewrite_run(
    source: Path, wanted: dict[int, tuple[_pages.Contents, list[Span]]]
) -> Iterator[tuple[int, bytes | None]]:
    """The new content of each page, compressed. None if it is up to the caller."""
    with _pages.opened(source) as pdf:
        for index, (contents, decorative) in wanted.items():
            data = None
            with contextlib.suppress(Exception):
                content = _pages.content_now(pdf, index, contents)
                if content is not None:
                    data = _rewritten(content, decorative)
            yield index, data


def _rewritten(content: Any, decorative: list[Span]) -> bytes:
    return compressed(_rewrite(list(pikepdf.parse_content_stream(content)), decorative))


def compressed(data: bytes) -> bytes:
    return zlib.compress(data, 9)


def set_content(pdf: pikepdf.Pdf, index: int, data: bytes) -> None:
    """Give page ``index`` one new content stream, already :func:`compressed`."""
    stream = pdf.make_stream(data)
    stream["/Filter"] = pikepdf.Name.FlateDecode
    pdf.pages[index].obj["/Contents"] = stream
    _pages.wrote(stream)


def _describe(
    counts: Counts,
    rects_no_text: int,
    rects_untagged_text: int,
    patterns: int = 0,
    through_text: int = 0,
    near_graphic: int = 0,
) -> str | None:
    parts: list[str] = []

    def add(n: int, one: str, many: str) -> None:
        if n:
            parts.append(f"{n} {one if n == 1 else many}")

    add(rects_no_text, "rectangle with no text", "rectangles with no text")
    add(rects_untagged_text, "rectangle behind untagged text", "rectangles behind untagged text")
    add(
        patterns,
        "pattern of many parallel lines (they may be barcodes)",
        "patterns of many parallel lines (they may be barcodes)",
    )
    add(
        through_text,
        "line through text (they may be strikethrough)",
        "lines through text (they may be strikethrough)",
    )
    add(
        near_graphic,
        "line or rectangle next to a graphic that was left alone",
        "lines or rectangles next to a graphic that was left alone",
    )
    add(
        counts.claimed,
        "path in a Figure or Form mark that has no tag",
        "paths in Figure or Form marks that have no tag",
    )
    add(counts.curves, "curve", "curves")
    add(counts.other_paths, "other path", "other paths")
    add(counts.images, "image", "images")
    add(counts.shadings, "shading", "shadings")
    add(counts.untagged_text, "untagged text string", "untagged text strings")
    add(counts.in_forms, "item in forms", "items in forms")
    if not parts:
        return None
    return (
        "Left untagged: "
        + ", ".join(parts)
        + " (they may be charts, logos or content; tag them or mark them as artifacts by hand)."
    )


class ArtifactsGraphicsPass:
    """Mark rules, borders and cell shading as artifacts so PDF/UA 7.1-3 stops flagging them."""

    name: ClassVar[str] = "artifacts-graphics"
    rules: ClassVar[tuple[str, ...]] = ("7.1-3",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        if struct_root(pdf) is None:
            return PassResult()
        pages, skipped = analyse(pdf, ctx)
        total = Counts()
        changes: list[Note] = []
        rects_no_text = rects_untagged = patterns = through_text = near = 0
        rewritten: set[tuple[int, int]] = set()
        written = self._written(pdf, ctx, pages)
        for p in pages:
            og = pdf.pages[p.index].obj.objgen
            if p.decorative and og in rewritten:
                # the same page object listed twice: its content was already rewritten
                skipped.append(Note("Page left alone: it repeats an earlier page.", p.index + 1))
                continue
            rewritten.add(og)
            if p.decorative:
                set_content(pdf, p.index, next(written)[1])
                n = len(p.decorative)
                changes.append(Note(f"Marked {n} decorative path(s) as artifacts.", p.index + 1))
            total.add(p.scan.counts)
            rects_no_text += p.rects_no_text
            rects_untagged += p.rects_untagged_text
            patterns += p.patterns
            through_text += p.through_text
            near += p.near_graphic
            if p.near_capped:
                skipped.append(Note(_NEAR_CAPPED, p.index + 1))
        pending = list(skipped)
        data = Summary(total, rects_no_text, rects_untagged, patterns, through_text, near)
        summary = data.message(Counts())
        if summary is not None:
            pending.append(Note(summary))
        pending.sort(key=lambda n: (n.page is None, n.page or 0))
        return PassResult(tuple(changes), tuple(pending), data=None if summary is None else data)

    @staticmethod
    def _written(
        pdf: pikepdf.Pdf, ctx: Context, pages: list[PageAnalysis]
    ) -> Iterator[tuple[int, bytes]]:
        """The new content of each page that gets one, in page order.

        Parsed again rather than kept from the analysis: holding every page's instructions at
        once takes gigabytes on a document of a few thousand pages."""
        todo: dict[int, list[Span]] = {}
        seen: set[tuple[int, int]] = set()
        for p in pages:
            og = pdf.pages[p.index].obj.objgen
            if p.decorative and og not in seen:
                todo[p.index] = p.decorative
            seen.add(og)
        wanted: dict[int, tuple[_pages.Contents, list[Span]] | None] = {}
        for index, spans in todo.items():
            contents = _pages.contents_of(pdf.pages[index].obj)
            wanted[index] = None if contents is None else (contents, spans)
        return _pages.each(
            _rewrite_run, ctx.source, wanted, lambda i: _rewritten(pdf.pages[i], todo[i])
        )


@dataclass(frozen=True)
class Summary:
    """The data of :class:`ArtifactsGraphicsPass`: what its note about the rest counts."""

    counts: Counts
    rects_no_text: int
    rects_untagged_text: int
    patterns: int
    through_text: int
    near_graphic: int

    def message(self, gone: Counts) -> str | None:
        """The note once ``gone``, answered by a person, is no longer left."""
        c = self.counts
        left = Counts(
            c.curves,
            c.other_paths,
            max(c.images - gone.images, 0),
            max(c.shadings - gone.shadings, 0),
            c.untagged_text,
            max(c.in_forms - gone.in_forms, 0),
            c.claimed,
        )
        return _describe(
            left,
            self.rects_no_text,
            self.rects_untagged_text,
            self.patterns,
            self.through_text,
            self.near_graphic,
        )


@dataclass
class _Scanned:
    """What a helper found on one page, and what it spent of the budgets of the document."""

    scan: PageScan
    operators: int  # without those of ``forms``
    forms: dict[tuple[int, int], tuple[int, Counts]]
    """The forms first read for this page. One process reads a form once for the whole
    document, but every run of pages reads it again."""
    pairs: int

    def spent(self, known: dict[tuple[int, int], Counts]) -> int:
        """What the page takes when the forms in ``known`` were read before."""
        return self.operators + sum(n for og, (n, _) in self.forms.items() if og not in known)


def _scan_run(
    source: Path, wanted: dict[int, _pages.Contents]
) -> Iterator[tuple[int, _Scanned | None]]:
    """The scan of each page as it is in the file. None for a page that is another one now,
    cannot be read or has too much content, which the caller looks at itself."""
    memo: dict[tuple[int, int], Counts] = {}
    with _pages.opened(source) as pdf:
        for index, contents in wanted.items():
            budget, pairs = Budget(MAX_OPERATORS), Pairs()
            before = pairs.left
            found = None
            with contextlib.suppress(Exception):
                page = pdf.pages[index]
                content = _pages.content_now(pdf, index, contents)
                if content is not None:
                    resources = inherited(page.obj, "/Resources")
                    instructions = list(pikepdf.parse_content_stream(content))
                    scan = scan_page(instructions, resources, budget, memo, pairs, strict=True)
                    forms = {og: (n, memo[og]) for og, n in budget.forms.items()}
                    own = MAX_OPERATORS - budget.left - sum(budget.forms.values())
                    found = _Scanned(scan, own, forms, before - pairs.left)
            yield index, found


def _scans(pdf: pikepdf.Pdf, ctx: Context, bounds: Bounds) -> Iterator[tuple[int, _Scanned | None]]:
    """The pages other processes can scan, in page order."""
    if not _pages.in_parallel(len(pdf.pages)):
        return
    wanted: dict[int, _pages.Contents] = {}
    for index, page in enumerate(pdf.pages):
        contents = _pages.contents_of(page.obj)
        if contents is not None and bounds.problem([index]) is None:
            wanted[index] = contents
    yield from _pages.read(_scan_run, ctx.source, wanted)


def analyse(pdf: pikepdf.Pdf, ctx: Context) -> tuple[list[PageAnalysis], list[Note]]:
    """Find what each readable page holds. Returns the pages that can be rewritten and a note
    for every page that was left alone. Nothing in ``pdf`` changes."""
    bounds = bounds_of(pdf, ctx)
    document_left = MAX_DOCUMENT_OPERATORS
    form_memo: dict[tuple[int, int], Counts] = {}
    pairs = Pairs()
    pages: list[PageAnalysis] = []
    skipped: list[Note] = []
    scans = _scans(pdf, ctx, bounds)
    ahead = next(scans, None)
    for index, page in enumerate(pdf.pages):
        number = index + 1
        done = None
        if ahead is not None and ahead[0] == index:
            done = ahead[1]
            ahead = next(scans, None)
        try:
            if bounds.problem([index]) is not None:
                skipped.append(Note(_TOO_MUCH, number))
                continue
            resources = inherited(page.obj, "/Resources")
            # what a helper found holds if the document's budgets would have allowed it too
            spent = 0 if done is None else done.spent(form_memo)
            if done is not None and spent <= document_left and done.pairs < pairs.left:
                document_left -= spent
                pairs.take(done.pairs)
                scan = done.scan
                form_memo.update({og: counts for og, (_, counts) in done.forms.items()})
            else:
                # each page has its own budget, cut short when the document's is nearly spent
                allowed = min(MAX_OPERATORS, document_left)
                budget = Budget(allowed)
                instructions = list(pikepdf.parse_content_stream(page))
                try:
                    scan = scan_page(instructions, resources, budget, form_memo, pairs, strict=True)
                finally:
                    document_left -= allowed - max(budget.left, 0)
        except ScanLimit:
            if document_left > 0:
                skipped.append(Note(_TOO_MUCH, number))
                continue
            # the document budget is spent: no later page can be read either
            skipped.extend(Note(_TOO_MUCH, n + 1) for n in range(index, len(pdf.pages)))
            break
        except Exception:
            skipped.append(Note("Page left alone: its content could not be read.", number))
            continue
        if scan.problem is not None:
            skipped.append(Note(f"Page left alone: {scan.problem}.", number))
            continue
        page_analysis = PageAnalysis(
            index, scan, list(scan.thin), left=list(scan.left), pairs=pairs
        )
        pages.append(page_analysis)
    _resolve_boxes(pdf, ctx, pages, skipped)
    for page_analysis in pages:
        _admit(page_analysis)
        _drop_near_graphics(page_analysis)
        _drop_patterns(page_analysis)
        _drop_orphan_cells(page_analysis)
        _hang_corners(page_analysis)
    return pages, skipped


def _take(p: PageAnalysis, spans: list[Span]) -> None:
    """Stop counting ``spans`` as paths left alone."""
    starts = {s.start for s in spans}
    ours = [s for s, _ in p.scan.left_spans if s.start in starts]
    if not ours:
        return
    gone = Counter(s.bbox for s in ours)
    kept: list[Rect] = []
    for box in p.left:
        if gone[box]:
            gone[box] -= 1
        else:
            kept.append(box)
    p.left = kept
    p.scan.counts.other_paths -= len(ours)


def _admit(p: PageAnalysis) -> None:
    """Add the invisible rectangles and the frames to the candidates, and pick the possible
    corners, before the guards look at what was left alone."""
    marked = {s.start for s in p.decorative}
    white = [s for s, _ in p.scan.white if s.start in p.hidden and s.start not in marked]
    p.added = frozenset(s.start for s in white)
    extra = white + [s for s in p.framed if s.start not in p.hidden]
    _take(p, extra)
    p.decorative = sorted(p.decorative + extra, key=lambda s: s.start)
    tiny = [s for s in p.scan.tiny if s.start not in p.hidden]
    hung = corners([s.bbox for s in tiny], _rules(p), p.pairs)
    p.corners = [s for i, s in enumerate(tiny) if i in hung]
    _take(p, p.corners)


def _rules(p: PageAnalysis) -> list[Rect]:
    """The painted boxes of the rules the pass marks now, and of those already artifacts."""
    thin = {s.start for s in p.scan.thin}
    ours = [
        grown(s.bbox, p.scan.reach.get(s.start, 0.0))
        for s in p.decorative
        if s.start in thin and s.start not in p.hidden
    ]
    return ours + p.scan.artifact_lines


def _hang_corners(p: PageAnalysis) -> None:
    """A corner is decoration only while a rule it hangs from is."""
    if not p.corners:
        return
    hung = corners([s.bbox for s in p.corners], _rules(p), p.pairs)
    lost = [s for i, s in enumerate(p.corners) if i not in hung]
    p.decorative = sorted(
        p.decorative + [s for i, s in enumerate(p.corners) if i in hung], key=lambda s: s.start
    )
    p.left.extend(s.bbox for s in lost)
    p.scan.counts.other_paths += len(lost)


def _drop_near_graphics(p: PageAnalysis) -> None:
    """Rule 6: candidates next to three or more untagged paths that were left alone are part
    of a graphic. One round: the boxes left alone are those from the rules above."""
    candidates = p.decorative + p.corners
    if not candidates or not p.left:
        return
    lines = len(p.decorative)
    # frames and corners are compared on the document's budget, the rest as before
    new = {s.start for s in p.framed} | {s.start for s in p.corners}
    old = [i for i, s in enumerate(candidates) if s.start not in new and s.start not in p.hidden]
    extra = [i for i, s in enumerate(candidates) if s.start in new and s.start not in p.hidden]
    near: set[int] = set()
    for group, pairs in ((old, None), (extra, p.pairs)):
        if not group:
            continue
        got = near_graphics([candidates[i].bbox for i in group], p.left, pairs)
        if got is None:
            near.update(group)
            p.near_capped = p.near_capped or pairs is None
        else:
            near.update(group[i] for i in got)
    if not near:
        return
    p.left.extend(s.bbox for i, s in enumerate(candidates) if i in near)
    p.corners = [s for i, s in enumerate(candidates) if i >= lines and i not in near]
    p.scan.counts.other_paths += sum(1 for i in near if i >= lines)
    p.decorative = [s for i, s in enumerate(p.decorative) if i not in near]
    p.near_graphic = sum(1 for i in near if i < lines)


def _drop_patterns(p: PageAnalysis) -> None:
    """Rule 4: candidates that sit in a dense group of parallel ones are not decorative."""
    lines = [s for s in p.decorative if s.start not in p.added]
    groups = dense_groups([s.bbox for s in lines])
    groups = [g for g in groups if any(lines[i].start not in p.hidden for i in g)]
    if not groups:
        return
    dense = {lines[i].start for g in groups for i in g} - p.hidden
    p.left.extend(s.bbox for s in p.decorative if s.start in dense)
    p.decorative = [s for s in p.decorative if s.start not in dense]
    p.patterns = len(groups)
    p.pattern_lines = len(dense)


def _resolve_boxes(
    pdf: pikepdf.Pdf, ctx: Context, pages: list[PageAnalysis], skipped: list[Note]
) -> None:
    """Rules 3 and 5: decide the rectangles thicker than 2 pt from the text inside them, and
    keep out the horizontal lines that run through text. A page that needs the text and whose
    text positions cannot be matched is left alone.

    Frames, and white rectangles painted after something else, also need the text; when it
    cannot be read they are left alone and the rest of the page goes on."""
    needs: set[int] = set()  # pages that are left alone without their text
    wanted: dict[int, PageAnalysis] = {}
    for p in pages:
        # a white rectangle with nothing painted before it needs no text
        p.hidden = frozenset(s.start for s, after in p.scan.white if not after)
        if p.scan.boxes or _horizontal(pdf, p):
            needs.add(p.index)
        if p.index in needs or p.scan.frames or any(after for _, after in p.scan.white):
            wanted[p.index] = p
    if not wanted:
        return
    objids = {i: pdf.pages[i].obj.objgen[0] for i in wanted}
    checked: set[int] = set()
    dropped: set[int] = set()

    def check(p: PageAnalysis, chars: PageChars | None) -> None:
        checked.add(p.index)
        if chars is not None:
            _check_shapes(pdf, p, chars)
        if p.index not in needs:
            return
        note = _check_page(pdf, p, chars)
        if note is not None:
            skipped.append(Note(note, p.index + 1))
            dropped.add(p.index)

    # one page of characters at a time: all of them at once take gigabytes on a large document
    for index, chars in iter_chars(ctx.source, objids):
        if index in wanted and index not in checked:
            check(wanted[index], chars)
    for p in wanted.values():
        if p.index not in checked:
            check(p, None)  # pdfminer could not read it
    pages[:] = [p for p in pages if p.index not in dropped]


def _mismatch(pdf: pikepdf.Pdf, index: int, chars: PageChars) -> str | None:
    """Why the text positions of ``chars`` cannot be used on the page, or None."""
    obj = pdf.pages[index].obj
    box = inherited(obj, "/MediaBox")
    try:
        ours = [float(v) for v in box]
        rotate = inherited(obj, "/Rotate")
        ours_rotate = (int(rotate) if rotate is not None else 0) % 360
        ours_rotate = ours_rotate if ours_rotate in (90, 180, 270) else 0
    except Exception:
        return "Page left alone: the page size could not be read."
    if not same_box(ours, chars.mediabox) or ours_rotate != chars.rotate:
        return "Page left alone: the text positions do not match the page."
    return None


def _check_shapes(pdf: pikepdf.Pdf, p: PageAnalysis, chars: PageChars) -> None:
    """The white rectangles with no text over them, and the frames around tagged text."""
    if _mismatch(pdf, p.index, chars) is not None:
        return
    allowed = max(min(MAX_CHECKS, p.pairs.left), 0)
    budget = [allowed]
    after = [s for s, painted in p.scan.white if painted]
    if after:
        reach = max(((b[2] - b[0]) / 2 for b in chars.boxes), default=0.0)
        p.hidden |= {s.start for s in after if chars.over(s.bbox, reach, budget) is False}
    for span in p.scan.frames:
        got = chars.words(span.bbox, budget)
        if got is None:
            break
        if got[0] >= FRAME_TEXT and not got[1]:
            p.framed.append(span)
    p.pairs.take(allowed - max(budget[0], 0))


def _rotation(pdf: pikepdf.Pdf, index: int) -> int:
    try:
        rotate = inherited(pdf.pages[index].obj, "/Rotate")
        return (int(rotate) if rotate is not None else 0) % 360
    except Exception:
        return 0


def _horizontal(pdf: pikepdf.Pdf, p: PageAnalysis) -> list[Span]:
    """The candidates that run along the text lines of the page (as the reader sees it)."""
    turned = _rotation(pdf, p.index) in (90, 270)
    return [
        s for s in p.decorative if ((s.bbox[2] - s.bbox[0]) >= (s.bbox[3] - s.bbox[1])) != turned
    ]


def _check_page(pdf: pikepdf.Pdf, p: PageAnalysis, chars: PageChars | None) -> str | None:
    """Apply rule 3 to one page. Returns why the page must be left alone, or None."""
    if chars is None:
        return "Page left alone: the text positions could not be read."
    note = _mismatch(pdf, p.index, chars)
    if note is not None:
        return note
    budget = [MAX_CHECKS]
    for span in _horizontal(pdf, p):
        if span.start in p.hidden:
            continue
        crossed = chars.through_text(span.bbox, budget)
        if crossed is None:
            return "Page left alone: too much text to check."
        if crossed:
            p.decorative.remove(span)
            p.left.append(span.bbox)
            p.through_text += 1
    held: list[Span] = []  # hold tagged text
    empty: list[Span] = []
    for span in p.scan.boxes:
        got = chars.inside(span.bbox, budget)
        if got is None:
            return "Page left alone: too much text to check."
        total, untagged = got
        if total and not untagged:
            held.append(span)
        elif total:
            if span.start in p.hidden:
                continue
            p.left.append(span.bbox)
            p.rects_untagged_text += 1
        else:
            empty.append(span)
    p.row_cells = _continue_rows(held, empty, p.scan.fills)
    alone = [s for s in empty if s.start not in p.row_cells and s.start not in p.hidden]
    cells = [s for s in empty if s.start in p.row_cells]
    p.decorative.extend(sorted(held + cells, key=lambda s: s.start))
    p.left.extend(s.bbox for s in alone)
    p.rects_no_text += len(alone)
    return None


def _continue_rows(
    held: list[Span], empty: list[Span], fills: dict[int, Fill]
) -> dict[int, frozenset[int]]:
    """The rectangles with no text that are empty cells of a shaded table row, by ``start``,
    each with the rectangles of its row that hold tagged text.

    A row is a run of plain fills side by side with the same top, bottom and colour. On the page
    it looks like one rectangle, and one that holds text is decoration. It must also have a
    twin: another row of that colour with the same left and right ends, as in a table with
    alternate rows shaded. Bars of a chart or a schedule end where their value says."""
    colours: dict[Fill, list[tuple[Span, bool]]] = {}
    for span, holds in [(s, True) for s in held] + [(s, False) for s in empty]:
        if span.start in fills:
            colours.setdefault(fills[span.start], []).append((span, holds))
    out: dict[int, frozenset[int]] = {}
    for same_colour in colours.values():
        # rectangles of one row sort together
        same_colour.sort(key=lambda x: (round(x[0].bbox[1]), round(x[0].bbox[3]), x[0].bbox[0]))
        rows: list[list[tuple[Span, bool]]] = []
        for item in same_colour:
            if rows and _side_by_side(rows[-1][-1][0].bbox, item[0].bbox):
                rows[-1].append(item)
            else:
                rows.append([item])
        rows = [r for r in rows if any(holds for _, holds in r)]
        ends = Counter((round(r[0][0].bbox[0]), round(r[-1][0].bbox[2])) for r in rows)
        for r in rows:
            if ends[round(r[0][0].bbox[0]), round(r[-1][0].bbox[2])] < 2:
                continue
            anchors = frozenset(s.start for s, holds in r if holds)
            out.update({s.start: anchors for s, holds in r if not holds})
    return out


def _drop_orphan_cells(p: PageAnalysis) -> None:
    """An empty cell is decoration only while a cell with text of its row is."""
    kept = {s.start for s in p.decorative}
    lost = [
        s
        for s in p.decorative
        if s.start in p.row_cells and s.start not in p.hidden and not p.row_cells[s.start] & kept
    ]
    if lost:
        gone = {s.start for s in lost}
        p.decorative = [s for s in p.decorative if s.start not in gone]
        p.left.extend(s.bbox for s in lost)
        p.rects_no_text += len(lost)


def _side_by_side(a: Rect, b: Rect) -> bool:
    """``b`` starts where ``a`` ends."""
    level = abs(a[1] - b[1]) <= ROW_TOL and abs(a[3] - b[3]) <= ROW_TOL
    return level and abs(b[0] - a[2]) <= ROW_GAP

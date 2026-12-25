"""Apply what a person answered: alternative text and decorative figures.

Not in ``fixes.REGISTRY``: it runs after the other passes, only with ``--answers``. The title
and the language are applied by their own passes; this one only checks that they took effect.
A figure is found by its fingerprint. An answer that does not match exactly one figure, or that
cannot be applied safely, is left for a person (docs/decisions/0010).
"""

from __future__ import annotations

import re
import zlib
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, FigureAnswer, FileAnswers, Note, PassResult
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.fixes import _structtree
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._figures import Figure, PageContent, Tree, find_figures
from pdfremedy.fixes._tagwrite import roundtrip_problem
from pdfremedy.fixes._util import get, is_dict, struct_root
from pdfremedy.fixes.lang import existing_lang
from pdfremedy.fixes.tag_basic import ORDER_SEEN

STALE = (
    "answers.json has no answers for this exact file (it changed since the review, or it was "
    "not reviewed). Nothing from it was applied; run review again."
)


# tag-basic's note; the answers step reports the pictures that are still without text
_TAG_NOTE = re.compile(r"\d+ figure\(s\) have no alternative text; a person has to write it\.")


def settle(result: PipelineResult) -> PipelineResult:
    """Drop tag-basic's note about figures without text once this step has looked at every
    figure: it was written before the answers were applied."""
    mine = result.results.get(AnswersPass.name)
    tags = result.results.get("tag-basic")
    if mine is None or tags is None or not isinstance(mine.data, Outcome):
        return result
    kept = tuple(n for n in tags.pending if not _TAG_NOTE.fullmatch(n.message))
    return replace(result, results={**result.results, "tag-basic": replace(tags, pending=kept)})


@dataclass(frozen=True)
class Outcome:
    """The data of :class:`AnswersPass` once it has looked at every figure."""

    all_applied: bool
    """Everything the person answered is in the file."""


@dataclass
class _Run:
    changes: list[Note] = field(default_factory=lambda: [])
    pending: list[Note] = field(default_factory=lambda: [])


def _page_of(figure: Figure) -> int | None:
    return figure.pages[0] + 1 if figure.pages else None


def _mcid_problem(tree: Tree, page: int, mcid: int) -> str | None:
    read = tree.pages.get(page)
    if read is None:
        return "its page could not be read"
    marks = read.marks.get(mcid)
    if marks is None or len(marks.opens) != 1:
        return "its content is not marked exactly once on the page"
    if marks.nested:
        return "its content is mixed with other tagged content"
    if tree.refs[(page, mcid)] != 1:
        return "its content is shared with another part of the document"
    if marks.hides_tags:
        return "it draws a part that holds tagged content or cannot be read"
    return None


def _parent_entries(
    pdf: pikepdf.Pdf, figure: Figure, entries: dict[int, Any]
) -> list[tuple[Any, int]] | str:
    """The (/ParentTree array, position) of each MCID, or why they cannot be cleared."""
    found: list[tuple[Any, int]] = []
    for page, mcid in figure.content:
        key = _structtree.plain_int(get(pdf.pages[page].obj, "/StructParents"))
        array = None if key is None else entries.get(key)
        if array is None:
            continue
        if not isinstance(array, pikepdf.Array):
            return "the structure tree is damaged"
        if mcid >= len(array):
            continue
        owner: Any = array[mcid]
        if owner is None:
            continue
        if not is_dict(owner) or owner.objgen != figure.elem.objgen:
            return "its content is shared with another part of the document"
        found.append((array, mcid))
    return found


def _decorative_problem(figure: Figure, tree: Tree) -> str | None:
    if figure.linked:
        return "it is inside a link, reference or annotation, which would be left empty"
    if not figure.plain or figure.unplaced:
        return "it holds more than page content (other elements, links or forms)"
    if figure.elem.objgen == (0, 0) or figure.elem.objgen in tree.repeated:
        return "it appears more than once in the structure tree"
    if get(figure.elem, "/ID") is not None:
        return "other parts of the document refer to it"
    for page, mcid in figure.content:
        why = _mcid_problem(tree, page, mcid)
        if why is not None:
            return why
    return None


def _can_rewrite(pdf: pikepdf.Pdf, read: PageContent) -> bool:
    data = pikepdf.unparse_content_stream(read.instructions)
    again = list(pikepdf.parse_content_stream(pdf.make_stream(data)))
    return roundtrip_problem(read.instructions, again) is None


def _remove(figure: Figure) -> bool:
    """Take the element out of its parent's /K. False if it is not there."""
    og = figure.elem.objgen
    kids = get(figure.parent, "/K")
    if isinstance(kids, pikepdf.Array):
        for i, item in enumerate(kids):
            if is_dict(item) and item.objgen == og:
                del kids[i]
                return True
        return False
    if is_dict(kids) and kids.objgen == og:
        del figure.parent["/K"]
        return True
    return False


def _make_decorative(pdf: pikepdf.Pdf, figures: list[Figure], tree: Tree, run: _Run) -> None:
    root = struct_root(pdf)
    entries: dict[int, Any] = {}
    parent_tree = get(root, "/ParentTree")
    damaged = False
    if parent_tree is not None:
        try:
            entries = _structtree.read_number_tree(parent_tree)
        except _structtree.TreeUnreadable:
            damaged = True
    ogs = [p.obj.objgen for p in pdf.pages]
    accepted: list[tuple[Figure, list[tuple[Any, int]]]] = []
    safe: dict[int, bool] = {}
    for figure in figures:
        why = _decorative_problem(figure, tree)
        clear: list[tuple[Any, int]] | str = []
        if why is None:
            clear = (
                "the structure tree is damaged"
                if damaged
                else _parent_entries(pdf, figure, entries)
            )
            if isinstance(clear, str):
                why = clear
        if why is None:
            for page, _ in figure.content:
                if page not in safe:
                    read = tree.pages.get(page)
                    safe[page] = (
                        read is not None and ogs.count(ogs[page]) == 1 and _can_rewrite(pdf, read)
                    )
                if not safe[page]:
                    why = "its page cannot be rewritten safely"
        if why is None and isinstance(clear, list) and _remove(figure):
            accepted.append((figure, clear))
        else:
            run.pending.append(
                Note(
                    f"Not marked as decorative: {why or 'it is not where expected'}.",
                    _page_of(figure),
                )
            )
    pages: dict[int, set[int]] = {}
    for figure, clear in accepted:
        for array, mcid in clear:
            array[mcid] = None
        for page, mcid in figure.content:
            pages.setdefault(page, set()).add(mcid)
        run.changes.append(Note("Marked a picture as decoration.", _page_of(figure)))
    for page, mcids in pages.items():
        read = tree.pages[page]
        assert read is not None  # noqa: S101  (checked above)
        out = list(read.instructions)
        for mcid in mcids:
            out[read.marks[mcid].opens[0]] = pikepdf.ContentStreamInstruction(
                [pikepdf.Name.Artifact], pikepdf.Operator("BMC")
            )
        stream = pdf.make_stream(zlib.compress(pikepdf.unparse_content_stream(out), 9))
        stream["/Filter"] = pikepdf.Name.FlateDecode
        pdf.pages[page].obj["/Contents"] = stream


def _check_title_and_lang(pdf: pikepdf.Pdf, ctx: Context, answers: FileAnswers, run: _Run) -> None:
    """A title or language that was answered but did not end up in the file. A --title or
    --lang flag takes its place, so it is not reported then."""
    title = answers.title
    if title is not None and ctx.options.title == title:
        info = pdf.trailer.get("/Info")
        if str(get(info, "/Title") or "") != title:
            run.pending.append(Note("The title in answers.json was not applied."))
    lang = answers.lang
    if lang is not None and ctx.options.lang == lang and existing_lang(pdf) != lang:
        run.pending.append(Note("The language in answers.json was not applied."))


class AnswersPass:
    """Apply a person's answers about figures, and report what was not applied."""

    name: ClassVar[str] = "answers"
    rules: ClassVar[tuple[str, ...]] = ("7.3-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        answers = ctx.options.answers
        if answers is None:
            return PassResult()
        if answers.stale:
            return PassResult(pending=(Note(STALE),))
        run = _Run()
        _check_title_and_lang(pdf, ctx, answers, run)
        if answers.orders and not ctx.cache.get(ORDER_SEEN):
            run.pending.append(
                Note(
                    "The reading order in answers.json was not applied: tag-basic did not plan "
                    "this file (it is already tagged, has no language, or the pass was skipped)."
                )
            )
        try:
            tree = find_figures(pdf, bounds_of(pdf, ctx))
        except ScanLimit:
            run.pending.append(Note("The structure is too large to read; no picture was changed."))
            return PassResult(pending=tuple(run.pending))
        by_id: dict[str, list[Figure]] = {}
        for figure in tree.figures:
            by_id.setdefault(figure.fingerprint, []).append(figure)

        decorative: list[Figure] = []
        answered: set[str] = set()
        unmatched = 0
        for answer in answers.figures:
            found = by_id.get(answer.id, [])
            if len(found) != 1:
                unmatched += 1
                continue
            answered.add(answer.id)
            self._one(found[0], answer, decorative, run)
        if decorative:
            _make_decorative(pdf, decorative, tree, run)
        if unmatched:
            run.pending.append(
                Note(
                    f"{unmatched} answer(s) about pictures match no picture in this file exactly; "
                    "not applied. Run review again."
                )
            )
        outcome = Outcome(all_applied=not run.pending)
        left = [f for f in tree.figures if not f.described and f.fingerprint not in answered]
        if left:
            run.pending.append(
                Note(
                    f"{len(left)} picture(s) still have no description (tagging can add new "
                    "ones). Run `pdfremedy review` on the original with --answers to describe "
                    "them.",
                    _page_of(left[0]),
                )
            )
        return PassResult(tuple(run.changes), tuple(run.pending), data=outcome)

    def _one(
        self, figure: Figure, answer: FigureAnswer, decorative: list[Figure], run: _Run
    ) -> None:
        if answer.alt is None:
            if figure.described:
                run.pending.append(
                    Note(
                        "Not marked as decorative: it already has a description.", _page_of(figure)
                    )
                )
            else:
                decorative.append(figure)
            return
        if figure.described:
            if str(get(figure.elem, "/Alt") or "") != answer.alt:
                run.pending.append(
                    Note("Not changed: the picture already has a description.", _page_of(figure))
                )
            return
        figure.elem["/Alt"] = pikepdf.String(answer.alt)
        run.changes.append(Note("Added your description to a picture.", _page_of(figure)))

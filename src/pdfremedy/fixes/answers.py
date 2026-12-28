"""Apply what a person answered: alternative text, decorative figures and field names.

Not in ``fixes.REGISTRY``: it runs after the other passes, only with ``--answers``. The title
and the language are applied by their own passes; this one only checks that they took effect.
A figure is found by its fingerprint. An answer that does not match exactly one figure, or that
cannot be applied safely, is left for a person (docs/decisions/0010). A picture with no tag is
answered the same way (docs/decisions/0020).
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, cast

import pikepdf

from pdfremedy.core.model import Context, FieldAnswer, FigureAnswer, FileAnswers, Note, PassResult
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.fixes import _loose, _structtree
from pdfremedy.fixes._artifact_scan import Counts
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import ScanLimit
from pdfremedy.fixes._fields import Elements, find_fields, fingerprints, is_named, readable
from pdfremedy.fixes._figures import Figure, PageContent, Tree, find_figures
from pdfremedy.fixes._tagwrite import roundtrip_problem
from pdfremedy.fixes._util import get, is_dict, struct_root
from pdfremedy.fixes.artifacts_graphics import ArtifactsGraphicsPass, Summary
from pdfremedy.fixes.field_names import NO_DESCRIPTION, FieldNamesPass
from pdfremedy.fixes.form_struct import PLACED
from pdfremedy.fixes.lang import existing_lang
from pdfremedy.fixes.tag_basic import ORDER_SEEN
from pdfremedy.render import Renderer

MAX_MCID = 100_000  # a page numbered further than this is not believable
MCID_MARGIN = 64  # unused numbers a page may have below the new ones

STALE = (
    "answers.json has no answers for this exact file (it changed since the review, or it was "
    "not reviewed). Nothing from it was applied; run review again."
)


# tag-basic's note; the answers step reports the pictures that are still without text
_TAG_NOTE = re.compile(r"\d+ figure\(s\) have no alternative text; a person has to write it\.")


def settle(result: PipelineResult) -> PipelineResult:
    """Drop the notes about figures without text and fields without a name once this step has
    looked at every one: they were written before the answers were applied."""
    mine = result.results.get(AnswersPass.name)
    if mine is None or not isinstance(mine.data, Outcome):
        return result
    results = dict(result.results)
    tags = results.get("tag-basic")
    if tags is not None:
        kept = tuple(n for n in tags.pending if not _TAG_NOTE.fullmatch(n.message))
        results["tag-basic"] = replace(tags, pending=kept)
    graphics = results.get(ArtifactsGraphicsPass.name)
    if graphics is not None and isinstance(graphics.data, Summary):
        old = graphics.data.message(Counts())
        new = graphics.data.message(mine.data.untagged)
        if new != old:
            notes = [
                replace(n, message=new or "") if n.message == old else n for n in graphics.pending
            ]
            results[ArtifactsGraphicsPass.name] = replace(
                graphics, pending=tuple(n for n in notes if n.message)
            )
    names = results.get(FieldNamesPass.name)
    if names is not None:  # the answers step reports the fields that are left
        results[FieldNamesPass.name] = replace(names, pending=())
    return replace(result, results=results)


@dataclass(frozen=True)
class Outcome:
    """The data of :class:`AnswersPass` once it has looked at every figure and field."""

    all_applied: bool
    """Everything the person answered is in the file."""
    untagged: Counts = field(default_factory=Counts)
    """The pictures with no tag that the answers took care of."""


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


def _name_fields(pdf: pikepdf.Pdf, answers: tuple[FieldAnswer, ...], run: _Run) -> list[Note]:
    """Write the names a person gave to fields. Returns the notes for the fields that still
    have none."""
    fields = find_fields(pdf)
    by_id = dict(zip(fingerprints(fields), fields, strict=True))
    elements = Elements(pdf)
    lang = existing_lang(pdf) is not None
    unmatched = 0
    for answer in answers:
        item = by_id.get(answer.id)
        if item is None:
            unmatched += 1
            continue
        page = item.widgets[0].page + 1
        if item.counted and is_named(item, elements):
            if readable(get(item.holder, "/TU")) != answer.name:
                run.pending.append(Note("Not changed: the form field already has a name.", page))
        elif not lang:
            run.pending.append(
                Note("Not named: the document has no language, which the name needs.", page)
            )
        else:
            item.holder["/TU"] = pikepdf.String(answer.name)
            run.changes.append(Note("Named a form field with your text.", page))
    if unmatched:
        run.pending.append(
            Note(
                f"{unmatched} answer(s) about form fields match no field in this file; not "
                "applied. Run review again."
            )
        )
    left: dict[int, int] = {}
    for item in fields:
        if item.counted and not is_named(item, elements):
            page = item.counted[0].page + 1
            left[page] = left.get(page, 0) + 1
    return [Note(NO_DESCRIPTION.format(n=n), page) for page, n in sorted(left.items())]


@dataclass
class _Loose:
    """One answered picture with no tag, ready to be written."""

    item: _loose.Item
    alt: str | None
    places: list[tuple[_loose.Spot, _loose.Anchor]] = field(default_factory=lambda: [])


def _number_tree(pdf: pikepdf.Pdf) -> tuple[pikepdf.NumberTree, int]:
    """The /ParentTree and the first key neither it nor a page uses."""
    root = struct_root(pdf)
    used = list(_structtree.read_number_tree(root.ParentTree))
    used += [_structtree.plain_int(get(p.obj, "/StructParents")) or 0 for p in pdf.pages]
    declared = _structtree.plain_int(get(root, "/ParentTreeNextKey")) or 0
    return pikepdf.NumberTree(root.ParentTree), max(declared, max(used, default=-1) + 1)


def _first_free(pdf: pikepdf.Pdf, places: _loose.Places, page: int, referenced: int) -> int:
    """The first MCID of the page that nothing uses: not the content, not its /ParentTree array
    and not the tree (``referenced`` is the highest it names, or -1)."""
    key = _structtree.plain_int(get(pdf.pages[page].obj, "/StructParents"))
    if key is not None and places.keys[key] > 1:
        raise _loose.Unclear("the structure tree is damaged")
    array = None if key is None else places.entries.get(key)
    if array is not None and not isinstance(array, pikepdf.Array):
        raise _loose.Unclear("the structure tree is damaged")
    listed = 0 if array is None else len(array)
    content = places.read(page).marks
    # the array is padded up to the new MCID, so a number in the file must not decide its size
    first = max(listed, max(content, default=-1) + 1, referenced + 1)
    if first > min(max(listed, len(content)) + MCID_MARGIN, MAX_MCID):
        raise _loose.Unclear("the page numbers its marked content too far apart")
    return first


def _plan_loose(
    pdf: pikepdf.Pdf,
    ctx: Context,
    asked: list[tuple[_loose.Item, str | None]],
    refs: Iterable[tuple[int, int]],
    renderer: list[Renderer],
    run: _Run,
) -> tuple[list[_Loose], dict[int, int]]:
    """What can be written. A picture is written everywhere it appears, or not at all."""
    shared = _loose.shared_content(pdf)
    rewritable: dict[int, bool] = {}
    places: _loose.Places | None = None
    out: list[_Loose] = []
    referenced: dict[int, int] = {}
    for at, mcid in refs:
        referenced[at] = max(mcid, referenced.get(at, -1))
    free: dict[int, int] = {}
    for item, alt in asked:
        page = item.spots[0].page
        planned = _Loose(item, alt)
        why = None
        for at in item.pages:
            if at in shared:
                why = "its page shares its content with another page"
            else:
                if at not in rewritable:
                    rewritable[at] = _loose.can_rewrite(pdf, at)
                if not rewritable[at]:
                    why = "its page cannot be rewritten safely"
        if why is None and alt is not None:
            targets = item.spots[:1] if item.same_place else item.spots
            try:
                if existing_lang(pdf) is None:
                    raise _loose.Unclear("the document has no language, which a description needs")
                if places is None:
                    renderer.append(Renderer(pdf, bounds_of(pdf, ctx)))
                    places = _loose.Places(pdf, renderer[0])
                for spot in targets:
                    page = spot.page
                    if spot.artifacts:
                        raise _loose.Unclear("it holds parts that are marked as decoration")
                    if page not in free:
                        free[page] = _first_free(pdf, places, page, referenced.get(page, -1))
                    anchor = places.anchor(page, spot.box)
                    if anchor.ref.parent.objgen == (0, 0):
                        raise _loose.Unclear("the structure tree is damaged")
                    planned.places.append((spot, anchor))
            except _loose.Unclear as unclear:
                why = str(unclear)
            except ScanLimit:
                why = "the structure is too large to read"
            except Exception:
                why = "the structure tree could not be read"
        if why is None:
            out.append(planned)
        else:
            done = "Not marked as decorative" if alt is None else "Description not added"
            run.pending.append(Note(f"{done}: {why}.", page + 1))
    return out, free


def _write_loose(
    pdf: pikepdf.Pdf, planned: list[_Loose], used: dict[int, int], run: _Run
) -> Counts:
    gone = Counts()
    marks: dict[int, dict[int, Any]] = {}
    # by parent and place in it: several pictures can go to the same one
    inserts: dict[tuple[int, int], dict[int, list[tuple[int, float, Any]]]] = {}
    parents: dict[tuple[int, int], Any] = {}
    tree: pikepdf.NumberTree | None = None
    next_key = 0
    for entry in planned:
        described = {(s.page, s.index): a for s, a in entry.places}
        repeats = 0
        for spot in entry.item.spots:
            gone.add(spot.counts)
            anchor = described.get((spot.page, spot.index))
            if anchor is None:
                marks.setdefault(spot.page, {})[spot.index] = _loose.artifact_mark()
                repeats += entry.alt is not None
                continue
            if tree is None:
                tree, next_key = _number_tree(pdf)
            page = pdf.pages[spot.page].obj
            key = _structtree.plain_int(get(page, "/StructParents"))
            if key is None:
                key, next_key = next_key, next_key + 1
                page["/StructParents"] = key
            if key not in tree:
                tree[key] = pdf.make_indirect(pikepdf.Array())
                struct_root(pdf)["/ParentTreeNextKey"] = next_key
            array: Any = tree[key]
            mcid = used[spot.page]
            used[spot.page] += 1
            while len(array) < mcid:
                array.append(None)
            parent = anchor.ref.parent
            elem = pikepdf.Dictionary(
                Type=pikepdf.Name.StructElem,
                S=pikepdf.Name.Figure,
                P=parent,
                Pg=page,
                K=mcid,
                Alt=pikepdf.String(entry.alt or ""),
            )
            if spot.box is not None:
                elem["/A"] = pikepdf.Dictionary(
                    O=pikepdf.Name.Layout, BBox=[round(v, 2) for v in spot.box]
                )
            elem = pdf.make_indirect(elem)
            array.append(elem)
            marks.setdefault(spot.page, {})[spot.index] = _loose.figure_mark(mcid)
            parents[parent.objgen] = parent
            place = anchor.ref.path[-1] + anchor.after
            top = -spot.box[3] if spot.box is not None else 0.0
            inserts.setdefault(parent.objgen, {}).setdefault(place, []).append(
                (spot.page, top, elem)
            )
            run.changes.append(Note("Added a picture with your description.", spot.page + 1))
        first = entry.item.spots[0].page + 1
        if entry.alt is None:
            run.changes.append(Note("Marked a picture as decoration.", first))
        elif repeats:
            run.changes.append(
                Note(f"Marked {repeats} repeat(s) of that picture as decoration.", first)
            )
    for og, places in inserts.items():
        parent = parents[og]
        kids = _structtree.kids_of(parent)
        out: list[Any] = []
        for place in range(len(kids) + 1):
            found = sorted(places.get(place, []), key=lambda f: (f[0], f[1]))
            out += [elem for _, _, elem in found]
            out += kids[place : place + 1]
        parent["/K"] = pikepdf.Array(out)
    for page, wanted in marks.items():
        _loose.wrap(pdf, page, wanted)
    return gone


def _apply_loose(
    pdf: pikepdf.Pdf,
    ctx: Context,
    asked: list[tuple[_loose.Item, str | None]],
    refs: Iterable[tuple[int, int]],
    run: _Run,
) -> Counts:
    renderer: list[Renderer] = []
    try:
        planned, free = _plan_loose(pdf, ctx, asked, refs, renderer, run)
    finally:
        for r in renderer:
            r.close()
    return _write_loose(pdf, planned, free, run)


class AnswersPass:
    """Apply a person's answers about figures and fields, and report what was not applied."""

    name: ClassVar[str] = "answers"
    rules: ClassVar[tuple[str, ...]] = ("7.3-1", "7.18.1-3")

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
        done = ctx.cache.get(PLACED)
        placed = cast("set[str]", done) if isinstance(done, set) else set[str]()
        lost = sum(a.id not in placed for a in answers.places)
        if lost:
            run.pending.append(
                Note(
                    f"{lost} answer(s) about where a form field is read were not applied. "
                    "Run review again."
                )
            )
        unnamed = _name_fields(pdf, answers.fields, run)
        # before any figure is changed: a fingerprint is of the file as review saw it
        loose: dict[str, _loose.Item] = {}
        if answers.figures:
            try:
                loose = {i.id: i for i in _loose.find_loose(pdf, bounds_of(pdf, ctx)).items}
            except ScanLimit:
                run.pending.append(Note("Too much content: no picture without a tag was changed."))
        try:
            tree = find_figures(pdf, bounds_of(pdf, ctx))
        except ScanLimit:
            run.pending.append(Note("The structure is too large to read; no picture was changed."))
            return PassResult(tuple(run.changes), tuple(run.pending))
        by_id: dict[str, list[Figure]] = {}
        for figure in tree.figures:
            by_id.setdefault(figure.fingerprint, []).append(figure)

        decorative: list[Figure] = []
        answered: set[str] = set()
        untagged: list[tuple[_loose.Item, str | None]] = []
        unmatched = 0
        for answer in answers.figures:
            if answer.id in loose:
                untagged.append((loose[answer.id], answer.alt))
                continue
            found = by_id.get(answer.id, [])
            if len(found) != 1:
                unmatched += 1
                continue
            answered.add(answer.id)
            self._one(found[0], answer, decorative, run)
        if decorative:
            _make_decorative(pdf, decorative, tree, run)
        gone = _apply_loose(pdf, ctx, untagged, tree.refs, run) if untagged else Counts()
        if unmatched:
            run.pending.append(
                Note(
                    f"{unmatched} answer(s) about pictures match no picture in this file exactly; "
                    "not applied. Run review again."
                )
            )
        outcome = Outcome(all_applied=not run.pending, untagged=gone)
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
        return PassResult(tuple(run.changes), (*run.pending, *unnamed), data=outcome)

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

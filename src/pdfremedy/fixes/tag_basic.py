"""Tag an untagged PDF with paragraphs, figures and artifacts, or leave it alone.

See docs/decisions/0007-basic-tagging.md. The pass runs only when the document has no
structure tree, has a valid /Lang and the plan (``_tagplan``) accepts every page: a partly
tagged file hides its untagged pages from screen readers. Each page's content is rewritten in
memory and read back; nothing is written to the document unless every page passes.
"""

from __future__ import annotations

import zlib
from collections import Counter
from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import MAX_ORDER_PAGES, Context, Note, PassResult
from pdfremedy.fixes import _tagwrite as tw
from pdfremedy.fixes._tagplan import DocumentPlan, PagePlan, plan_document
from pdfremedy.fixes._tagplan_ask import OrderQuestion, shown
from pdfremedy.fixes._tagplan_struct import find_lists, plain
from pdfremedy.fixes._util import MACHINE_TAGS, get, is_dict, struct_root
from pdfremedy.fixes.lang import existing_lang

MAX_NOTES = 200  # refusal notes listed one by one; the rest is counted in the summary
ORDER_QUESTIONS = "tag-basic.order-questions"  # in Context.cache: for ``review``
ORDER_SEEN = "tag-basic.orders"  # in Context.cache: the answered orders were looked at


@dataclass
class _Staged:
    """What one page needs once every page has passed."""

    index: int
    data: bytes
    elements: list[tw.Element]
    """The top-level elements of the page; lists hold their items."""
    flattened: bool = False
    """Headings or lists the plan had could not be written: paragraphs only."""


def _pending(*notes: Note) -> PassResult:
    return PassResult(pending=notes)


def _stage(pdf: pikepdf.Pdf, plan: PagePlan) -> _Staged | str:
    page = pdf.pages[plan.index]
    try:
        instructions = list(pikepdf.parse_content_stream(page))
    except Exception:
        return "the page content could not be read"
    if len(instructions) != plan.op_count:
        return "the page content changed since it was planned"
    got = tw.sequences(plan, instructions)
    flattened = False
    if isinstance(got, str):
        flattened = any(b.role != tw.PARAGRAPH or b.parts for b in plan.blocks)
        # a list or a joined heading may not nest with q/Q on this page: paragraphs only
        plain(plan)
        got = tw.sequences(plan, instructions)
    if isinstance(got, str):
        return got
    seqs, elements = got
    try:
        again = list(
            pikepdf.parse_content_stream(
                pdf.make_stream(pikepdf.unparse_content_stream(instructions))
            )
        )
    except Exception:
        return "the content does not survive being written and read back"
    why = tw.roundtrip_problem(instructions, again)
    if why is not None:
        return why
    mcids = tw.number(seqs, elements)
    written, added = tw.rewrite(instructions, seqs, mcids)
    data = pikepdf.unparse_content_stream(written)
    try:
        reread = list(pikepdf.parse_content_stream(pdf.make_stream(data)))
    except Exception:
        return "the rewritten content could not be read"
    why = tw.verify(instructions, reread, added)
    if why is not None:
        return why
    return _Staged(plan.index, zlib.compress(data, 9), elements, flattened)


def _writable(pdf: pikepdf.Pdf, page: PagePlan) -> bool:
    """True if the page can be written in the proposed order. Leaves the plan as it was."""
    refused = page.refused
    page.order, page.refused = shown(page), None
    find_lists(page)
    got = _stage(pdf, page)
    plain(page)
    page.order, page.refused = None, refused
    return not isinstance(got, str)


def _questions(pdf: pikepdf.Pdf, plan: DocumentPlan) -> tuple[tuple[OrderQuestion, ...], str]:
    """The questions to put to a person, or why none are: tagging is all or nothing, so they
    are worth asking only if answering them all would tag the file."""
    if not any(p.order_doubt for p in plan.pages):
        return (), ""
    asked = {q.page for q in plan.questions}
    for page in plan.refused_pages:
        if page.index + 1 not in asked:
            why = f" ({page.unaskable})" if page.unaskable else ""
            return (), (
                f"The reading order cannot be settled by a person for this file: page "
                f"{page.index + 1} cannot be asked{why}."
            )
    if len(plan.questions) > MAX_ORDER_PAGES:
        return (), (
            f"The reading order cannot be settled by a person for this file: more than "
            f"{MAX_ORDER_PAGES} pages are in doubt."
        )
    for page in plan.refused_pages:
        if not _writable(pdf, page):
            return (), (
                f"The reading order cannot be settled by a person for this file: page "
                f"{page.index + 1} cannot be written safely."
            )
    return tuple(plan.questions), ""


def _order_notes(plan: DocumentPlan, asked: tuple[OrderQuestion, ...], why: str) -> list[Note]:
    notes = [
        Note(
            "The reading order in answers.json does not match this page as it is now; it was "
            "not applied. Run review again.",
            page,
        )
        for page in plan.stale_orders
    ]
    if why:
        notes.append(Note(why))
    left = [q.page for q in asked if plan.pages[q.page - 1].refused is not None]
    if left:
        notes.append(
            Note(
                f"A person can settle the reading order of {len(left)} page(s): run "
                "`pdfremedy review`, confirm every one of them, then fix with --answers.",
                left[0],
            )
        )
    return notes


def _annotations(pdf: pikepdf.Pdf) -> int:
    total = 0
    for page in pdf.pages:
        annots = get(page.obj, "/Annots")
        if isinstance(annots, Array):
            total += len(annots)
    return total


def _first_key(pdf: pikepdf.Pdf) -> int:
    """A key for /StructParents above every /StructParent or /StructParents already used."""
    top = -1
    for page in pdf.pages:
        for holder in (page.obj, *_annots(page.obj)):
            for key in ("/StructParents", "/StructParent"):
                value = get(holder, key)
                if isinstance(value, int) and not isinstance(value, bool):
                    top = max(top, value)
    return top + 1


def _annots(page_obj: Any) -> list[Any]:
    annots = get(page_obj, "/Annots")
    return [a for a in annots if is_dict(a)] if isinstance(annots, Array) else []


class TagBasicPass:
    """Give an untagged document a minimal structure: ``P`` per text block, ``Figure`` per
    image or drawing (no alternative text is invented), artifacts for running headers,
    footers, page numbers and decorative paths. Links and form fields are not in the tree.
    """

    name: ClassVar[str] = "tag-basic"
    rules: ClassVar[tuple[str, ...]] = ("7.1-3", "6.2-1")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        if struct_root(pdf) is not None or get(pdf.Root, "/StructTreeRoot") is not None:
            return PassResult()
        if existing_lang(pdf) is None:
            if ctx.options.ask_order:
                _collect(pdf, ctx)
            return _pending(
                Note("Not tagged: the document has no valid /Lang (use --lang or the lang pass).")
            )
        info = get(pdf.Root, "/MarkInfo")
        if info is not None and not is_dict(info):
            return _pending(Note("Not tagged: /MarkInfo is not a dictionary."))
        ogs = [p.obj.objgen for p in pdf.pages]
        if len(set(ogs)) != len(ogs):
            return _pending(Note("Not tagged: a page object appears twice in the page tree."))
        try:
            plan = plan_document(pdf, ctx)
            asked, why = _questions(pdf, plan)
            ctx.cache[ORDER_QUESTIONS] = asked
            ctx.cache[ORDER_SEEN] = True
            if not plan.accepted:
                return _refused(plan, _order_notes(plan, asked, why))
            staged: list[_Staged] = []
            for page in plan.pages:
                got = _stage(pdf, page)
                if isinstance(got, str):
                    return _pending(Note(f"Not tagged: {got}.", page.index + 1))
                staged.append(got)
        except Exception as e:  # nothing has been changed yet: leave the document as it is
            return _pending(Note(f"Not tagged: unexpected {type(e).__name__} while planning."))
        done = _commit(pdf, staged, plan.clamps)
        extra = _order_notes(plan, (), "")
        confirmed = sum(1 for p in plan.pages if p.order is not None)
        extra += [
            Note(
                "Headings and lists could not be written in the confirmed order; the page has "
                "paragraphs only.",
                got.index + 1,
            )
            for got in staged
            if got.flattened and plan.pages[got.index].order is not None
        ]
        if confirmed:
            extra.append(Note(f"{confirmed} page(s) follow the reading order a person confirmed."))
        return PassResult(done.changes, (*done.pending, *extra))


def _collect(pdf: pikepdf.Pdf, ctx: Context) -> None:
    """The order questions of a file that has no language yet, for ``review`` to ask with it."""
    try:
        ctx.cache[ORDER_QUESTIONS] = _questions(pdf, plan_document(pdf, ctx))[0]
    except Exception:
        ctx.cache[ORDER_QUESTIONS] = ()


def _refused(plan: DocumentPlan, extra: list[Note]) -> PassResult:
    pages = plan.refused_pages
    notes = [Note(f"Not tagged: {p.refused}.", p.index + 1) for p in pages[:MAX_NOTES]]
    if len(pages) > MAX_NOTES:
        notes.append(Note(f"{len(pages) - MAX_NOTES} more page(s) are refused."))
    why = plan.reason
    total = len(plan.pages)
    summary = (
        f"Not tagged: {len(pages)} of {total} page(s) cannot be tagged safely ({why}). "
        "A partly tagged file would hide the other pages from screen readers, so nothing was "
        "changed."
        if pages
        else f"Not tagged: {why}."
    )
    return _pending(Note(summary), *extra, *notes)


def _node(
    pdf: pikepdf.Pdf, el: tw.Element, parent: Any, page: Any, by_mcid: dict[int, Any]
) -> Any | None:
    """The structure element for ``el`` and, below it, its kids; None for one that holds
    nothing."""
    if not el.kids and not el.mcids:
        return None
    node = pdf.make_indirect(
        Dictionary(Type=Name.StructElem, S=Name("/" + el.tag), P=parent, Pg=page.obj)
    )
    if el.kids:
        made = [_node(pdf, k, node, page, by_mcid) for k in el.kids]
        node.K = Array([m for m in made if m is not None])
    else:
        node.K = el.mcids[0] if len(el.mcids) == 1 else Array(el.mcids)
        for m in el.mcids:
            by_mcid[m] = node
    return node


def _commit(pdf: pikepdf.Pdf, staged: list[_Staged], clamps: int = 0) -> PassResult:
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))
    kids: list[Any] = []
    nums: list[Any] = []
    first = _first_key(pdf)
    assign: list[tuple[Any, Any, int | None]] = []  # page, new content, its key
    key = first
    counts = Counter(el.tag for got in staged for el in tw.walk(got.elements))
    for got in staged:
        page = pdf.pages[got.index]
        stream = pdf.make_stream(got.data)
        stream["/Filter"] = Name.FlateDecode
        by_mcid: dict[int, Any] = {}
        for el in got.elements:
            made = _node(pdf, el, doc, page, by_mcid)
            if made is not None:
                kids.append(made)
        assign.append((page.obj, stream, key if by_mcid else None))
        if by_mcid:
            nums += [key, Array([by_mcid[m] for m in sorted(by_mcid)])]
            key += 1
    doc.K = Array(kids)
    root.K = Array([doc])
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array(nums)))
    root.ParentTreeNextKey = key
    root[MACHINE_TAGS] = True
    # everything above only built new objects; the document changes from here on, and nothing
    # below can fail
    for page_obj, stream, page_key in assign:
        page_obj["/Contents"] = stream
        if page_key is not None:
            page_obj["/StructParents"] = page_key
    pdf.Root.StructTreeRoot = root
    info = get(pdf.Root, "/MarkInfo")
    if info is None:
        pdf.Root.MarkInfo = Dictionary(Marked=True)
    else:
        info["/Marked"] = True
    headings = sum(counts[f"H{n}"] for n in (1, 2, 3))
    done = Note(
        f"Tagged {len(staged)} page(s): {counts[tw.PARAGRAPH]} paragraph(s), "
        f"{headings} heading(s), {counts['L']} list(s) with {counts['LI']} item(s), "
        f"{counts[tw.FIGURE]} figure(s); running headers, footers, page numbers and decorative "
        "paths are artifacts."
    )
    pending = [
        Note(f"{counts[tw.FIGURE]} figure(s) have no alternative text; a person has to write it.")
        if counts[tw.FIGURE]
        else None,
        Note(
            f"{_annotations(pdf)} annotation(s) (links, form fields) are not in the structure "
            "tree yet."
        )
        if _annotations(pdf)
        else None,
        Note(
            f"{clamps} heading(s) got a lower level than their size says, so that no level is "
            "skipped."
        )
        if clamps
        else None,
        Note(
            "Tables are not tagged. Headings and lists are tagged only where they are clear; "
            "check them and the reading order."
        ),
    ]
    return PassResult(changes=(done,), pending=tuple(n for n in pending if n is not None))

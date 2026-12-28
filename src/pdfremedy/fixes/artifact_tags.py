"""Settle content that is marked as decoration and as real content at once (7.1-1, 7.1-2 and
7.1-5)."""

from __future__ import annotations

import contextlib
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import Bounds, bounds_of
from pdfremedy.fixes._content import MAX_TREE_NODES, ScanLimit, collect_references
from pdfremedy.fixes._decorate import (
    Candidate,
    Hold,
    Mark,
    Tree,
    check_owner,
    mcid_of,
    read_tree,
    remove,
    slots_of,
    write_pages,
)
from pdfremedy.fixes._structtree import (
    TreeUnreadable,
    element_role,
    is_element,
    kids_of,
    plain_int,
    read_number_tree,
    role_map,
    types_in,
)
from pdfremedy.fixes._util import get, inherited, is_dict, struct_root
from pdfremedy.fixes.artifacts_graphics import compressed

MAX_INSTRUCTIONS = 2_000_000  # read for the whole document, about 10 seconds
MAX_FORMS = 200_000  # forms with tags of their own, counted once for each page

_MEANING = ("/Figure", "/Formula", "/Form", "/Link", "/Annot")
_TEXT = frozenset({"Tj", "TJ", "'", '"'})

_UNREAD = (
    "The background of the page holds text, and a screen reader does not read it. If it says "
    "something that is nowhere else, add it to the text of the document."
)

Og = tuple[int, int]


@dataclass
class _Sequence:
    start: int
    artifact: bool
    mcid: int | None
    depth: int
    tagged_outside: bool
    tagged_inside: bool = False
    text: bool = False
    forms: list[str] = field(default_factory=lambda: [])


def _sequences(instructions: list[Any], resources: Any) -> list[_Sequence]:
    """The marked sequences of a page. Raises :class:`Hold` if they do not pair up."""
    outside = _Sequence(-1, False, None, 0, False)  # what is in no sequence
    out: list[_Sequence] = [outside]
    stack: list[_Sequence] = []
    objects = get(resources, "/XObject")
    for i, instr in enumerate(instructions):
        if not isinstance(instr, pikepdf.ContentStreamInstruction):
            continue  # an inline image
        op = str(instr.operator)
        if op in ("BMC", "BDC"):
            mcid = mcid_of(instr, resources)
            seq = _Sequence(
                i,
                bool(instr.operands) and instr.operands[0] == pikepdf.Name.Artifact,
                mcid,
                len(stack),
                any(s.mcid is not None for s in stack),
            )
            for outer in stack:
                outer.tagged_inside |= mcid is not None
            stack.append(seq)
            out.append(seq)
        elif op == "EMC":
            if not stack:
                raise Hold("the page content could not be read")
            stack.pop()
        elif op == "Do" and len(instr.operands) == 1:
            name = str(instr.operands[0])
            image = get(get(objects, name), "/Subtype") == pikepdf.Name.Image
            if not image:
                for seq in stack or [outside]:
                    seq.forms.append(name)
        elif op in _TEXT:
            for seq in stack:
                seq.text = True
    if stack:
        raise Hold("the page content could not be read")
    return out


class _Pages:
    """The marked sequences of the pages asked about."""

    def __init__(self, pdf: pikepdf.Pdf, ctx: Context, bounds: Bounds) -> None:
        self.pdf = pdf
        self.source = ctx.source
        self.bounds = bounds
        self.left = MAX_INSTRUCTIONS
        self.known: dict[int, list[_Sequence] | str] = {}
        self.by_mcid: dict[int, dict[int, list[_Sequence]]] = {}
        self.blank: set[Mark] = set()

    def __getitem__(self, number: int) -> list[_Sequence]:
        if number not in self.known:
            self.known[number] = self._read(number)
        found = self.known[number]
        if isinstance(found, str):
            raise Hold(found)
        return found

    def _read(self, number: int) -> list[_Sequence] | str:
        if self.left <= 0 or self.bounds.problem([number]) is not None:
            return "the page has too much content to read"
        try:
            page = self.pdf.pages[number]
            instructions = list(pikepdf.parse_content_stream(page))
            self.left -= len(instructions)
            return _sequences(instructions, inherited(page.obj, "/Resources"))
        except Exception:
            return "the page content could not be read"

    def numbered(self, mark: Mark) -> list[_Sequence]:
        """The sequences of a page with this MCID: none if the page has no such content, more
        than one if it comes in pieces."""
        number, mcid = mark
        if number not in self.by_mcid:
            found: dict[int, list[_Sequence]] = {}
            for seq in self[number]:
                if seq.mcid is not None:
                    found.setdefault(seq.mcid, []).append(seq)
            self.by_mcid[number] = found
        return self.by_mcid[number].get(mcid, [])

    def find_blank(self, marks: list[Mark]) -> None:
        """Look up which of ``marks`` show text that is nothing but spaces. All at once: every
        look at the text opens the file again."""
        ask: set[int] = set()
        for mark in marks:
            with contextlib.suppress(Hold):
                if mark[0] not in ask and any(seq.text for seq in self.numbered(mark)):
                    ask.add(mark[0])
        ids = {number: self.pdf.pages[number].obj.objgen[0] for number in sorted(ask)}
        try:
            read = _mcidtext.extract(self.source, ids) if ids else {}
        except Exception:
            read = {}
        for number, page in read.items():
            spaces: dict[int, bool] = {}
            for glyph in page.glyphs:
                mcid = glyph.artifact_mcid if glyph.mcid is None else glyph.mcid
                if mcid is not None:
                    spaces[mcid] = spaces.get(mcid, True) and not glyph.text.strip()
            self.blank |= {(number, mcid) for mcid, blank in spaces.items() if blank}

    def form_shows_text(self, number: int, name: str) -> bool:
        """Whether a form of the page holds text, tags or another form, or cannot be read."""
        page = self.pdf.pages[number]
        form = get(get(inherited(page.obj, "/Resources"), "/XObject"), name)
        if not isinstance(form, pikepdf.Stream) or self.left <= 0:
            return True
        objects = get(get(form, "/Resources"), "/XObject")
        try:
            instructions = list(pikepdf.parse_content_stream(form, "Tj TJ ' \" BDC Do"))
        except pikepdf.PdfError:
            return True
        self.left -= len(instructions)
        return any(
            str(operator) != "Do"
            or get(get(objects, str(operands[0])), "/Subtype") != pikepdf.Name.Image
            for operands, operator in instructions
        )


def _is_artifact(elem: Any) -> bool:
    return get(elem, "/S") == pikepdf.Name.Artifact


def _wanted(elem: Any, kids: list[Any]) -> list[Any]:
    del elem
    return [kid for kid in kids if _is_artifact(kid)]


def _means_something(elem: Any, roles: dict[str, str]) -> bool:
    """Whether the element, or one in it, is of a type that says more than ``Artifact`` does:
    a picture with no description is a fault to report, not to remove."""
    stack = [elem]
    left = MAX_TREE_NODES
    while stack and left > 0:
        node = stack.pop()
        left -= 1
        if element_role(node, roles) in _MEANING:
            return True
        stack.extend(kid for kid in kids_of(node) if is_element(kid))
    return bool(stack)


def _starts(cand: Candidate, tree: Tree, pages: _Pages, slots: dict[int, Any]) -> list[Og]:
    """The page and the first instruction of each sequence of ``cand``, if it can go."""
    out: list[Og] = []
    for mark in cand.marks:
        number = mark[0]
        if tree.uses[mark] != 1:
            raise Hold("its marked content is used more than once")
        check_owner(tree, slots, mark)
        for seq in pages.numbered(mark):
            if seq.tagged_inside or seq.tagged_outside:
                raise Hold("its marked content is mixed with other tagged content")
            if seq.text and mark not in pages.blank:
                raise Hold("it holds text")
            if any(pages.form_shows_text(number, name) for name in seq.forms):
                raise Hold("it draws a form that may hold text")
            out.append((number, seq.start))
    return out


class _Leftovers:
    """Forms with tags that belong to nothing, drawn as decoration. A page that was turned into
    the background of another one still has the numbers of its old document: they are the same
    as numbers of the page, and no element lists them for the form."""

    def __init__(self, pdf: pikepdf.Pdf, bounds: Bounds) -> None:
        self.pdf = pdf
        self.bounds = bounds
        self.users: dict[Og, list[tuple[int, str]]] = {}  # the pages and names of each form
        self.forms: dict[Og, Any] = {}
        looked: dict[Og, list[tuple[str, Any]]] = {}
        total = 0
        for number, page in enumerate(pdf.pages):
            objects = get(inherited(page.obj, "/Resources"), "/XObject")
            if not is_dict(objects):
                continue
            og = objects.objgen
            if og not in looked or og == (0, 0):
                looked[og] = [
                    (str(name), form)
                    for name, form in objects.items()
                    if isinstance(form, pikepdf.Stream)
                    and form.objgen != (0, 0)
                    and plain_int(get(form, "/StructParents")) is not None
                ]
            total += len(looked[og])
            if total > MAX_FORMS:  # which pages draw a form is not known in full
                self.forms = {}
                return
            for name, form in looked[og]:
                self.forms[form.objgen] = form
                self.users.setdefault(form.objgen, []).append((number, name))

    def clean(self, root: Any, pages: _Pages) -> list[tuple[int, bool]]:
        """Take the tags out of such forms. Returns the first page of each form that changed
        and whether the form shows text."""
        done: list[tuple[int, bool]] = []
        streams: set[Og | None] | None = None  # the forms the tree lists content of
        entries: dict[int, Any] = {}
        for og, form in self.forms.items():
            users = self.users[og]
            try:
                if not all(self._decoration(pages[number], name) for number, name in users):
                    continue
                if self.bounds.problem([users[0][0]]) is not None:
                    continue
                if streams is None:
                    found = collect_references(self.pdf, inherit=True)
                    streams = {stream for _, stream, _ in found}
                    entries = read_number_tree(get(root, "/ParentTree"))
                if og in streams or not self._shares_key(form, users, entries):
                    continue
                data, text = _untagged(form)
            except (Hold, ScanLimit, TreeUnreadable, pikepdf.PdfError, ValueError, TypeError):
                continue
            if data is None:
                continue
            form.write(compressed(data), filter=pikepdf.Name.FlateDecode)
            del form.StructParents
            done.append((users[0][0], text))
        return done

    @staticmethod
    def _decoration(sequences: list[_Sequence], name: str) -> bool:
        """Whether the page draws ``name``, and only as decoration."""
        drawn = [s for s in sequences if name in s.forms]
        outer = [s for s in drawn if s.depth == 0]
        return (
            bool(drawn)
            and all(s.artifact and s.mcid is None for s in outer)
            and all(s.mcid is None for s in drawn)
        )

    def _shares_key(self, form: Any, users: list[tuple[int, str]], entries: dict[int, Any]) -> bool:
        """Whether the form's place in the /ParentTree is that of a page, or empty."""
        key = plain_int(get(form, "/StructParents"))
        if key not in entries:
            return True
        return any(
            plain_int(get(page.obj, "/StructParents")) == key
            for page in (self.pdf.pages[number] for number, _ in users)
        )


def _untagged(form: Any) -> tuple[bytes | None, bool]:
    """The content of ``form`` with no MCID, or None if it has none, and whether it may
    show text."""
    resources = get(form, "/Resources")
    objects = get(resources, "/XObject")
    out: list[Any] = []
    changed = text = False
    for instr in pikepdf.parse_content_stream(form):
        if (
            isinstance(instr, pikepdf.ContentStreamInstruction)
            and mcid_of(instr, resources) is not None
        ):
            tag = instr.operands[0]
            out.append(pikepdf.ContentStreamInstruction([tag], pikepdf.Operator("BMC")))
            changed = True
        else:
            op = str(instr.operator)
            # a form in the form can hold text too
            text |= op in _TEXT or (
                op == "Do"
                and get(get(objects, str(instr.operands[0])), "/Subtype") != pikepdf.Name.Image
            )
            out.append(instr)
    return pikepdf.unparse_content_stream(out) if changed else None, text


class ArtifactTagsPass:
    """Settle content that the document calls decoration and real content at once.

    An element of type ``Artifact`` is decoration by its own name, but PDF 1.7 has no such
    type: the name has no meaning in the tree, and what it lists counts as real content. When
    its marked content shows no text, the content becomes a real ``/Artifact`` and the element
    is removed. With text, or a form that may hold some, it is left alone and reported.

    A form that pages draw only as decoration can still have tags inside, left over from
    another document. When no element lists them for that form, they are taken out: a screen
    reader has never read them. Text in such a form is reported, since nobody hears it.

    No drawing operator changes.
    """

    name: ClassVar[str] = "artifact-tags"
    rules: ClassVar[tuple[str, ...]] = ("7.1-1", "7.1-2", "7.1-5")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        bounds = bounds_of(pdf, ctx)
        pages = _Pages(pdf, ctx, bounds)
        edits: dict[int, list[int]] = {}
        changes: list[Note] = []
        pending: tuple[Note, ...] = ()
        if "/Artifact" in (types_in(root, ctx) or ()):
            pending = self._elements(pdf, root, pages, edits, changes)
        write_pages(pdf, ctx, edits)
        cleaned = _Leftovers(pdf, bounds).clean(root, pages)
        if cleaned:
            changes.append(
                Note(
                    f"Removed tags that belong to nothing from {len(cleaned)} background "
                    "drawing(s)."
                )
            )
        pending += tuple(Note(_UNREAD, number + 1) for number, text in cleaned if text)
        return PassResult(tuple(changes), pending)

    @staticmethod
    def _elements(
        pdf: pikepdf.Pdf, root: Any, pages: _Pages, edits: dict[int, list[int]], changes: list[Note]
    ) -> tuple[Note, ...]:
        ogs = [page.obj.objgen for page in pdf.pages]
        times = Counter(ogs)
        index = {og: n for n, og in enumerate(ogs) if times[og] == 1}
        try:
            tree = read_tree(root, index, _wanted)
            if not tree.candidates:
                return _held(tree.held)
            slots = slots_of(pdf, root)
        except (Hold, TreeUnreadable):
            return ()  # `marked` and the table passes report such a tree
        roles = role_map(root)
        pages.find_blank([mark for cand in tree.candidates for mark in cand.marks])
        ready: list[Candidate] = []
        starts: set[Og] = set()  # an Artifact can be inside another
        for cand in tree.candidates:
            try:
                if _means_something(cand.elem, roles):
                    raise Hold("it is a picture, formula, link or form field, or holds one")
                starts.update(_starts(cand, tree, pages, slots))
                ready.append(cand)
            except Hold as hold:
                tree.held[str(hold)] += 1
        for number, start in sorted(starts):
            edits.setdefault(number, []).append(start)
        remove(ready, slots)
        if ready:
            changes.append(
                Note(f"Marked {len(ready)} part(s) that the document calls decoration as such.")
            )
        return _held(tree.held)


def _held(held: Counter[str]) -> tuple[Note, ...]:
    return tuple(
        Note(f"{n} part(s) that the document calls decoration left alone: {reason}.")
        for reason, n in sorted(held.items())
    )

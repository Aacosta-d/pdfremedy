"""Settle content that is marked as decoration and as real content at once (7.1-1, 7.1-2 and
7.1-5)."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._bounds import Bounds, bounds_of
from pdfremedy.fixes._content import Ref, ScanLimit, collect_references
from pdfremedy.fixes._decorate import (
    Candidate,
    Edit,
    Hold,
    Tree,
    check_owner,
    mcid_of,
    read_tree,
    remove,
    slots_of,
    write_pages,
)
from pdfremedy.fixes._structtree import TreeUnreadable, plain_int, types_in
from pdfremedy.fixes._util import get, inherited, is_dict, struct_root

MAX_INSTRUCTIONS = 2_000_000  # read for the whole document, about 10 seconds
MAX_FORMS = 10_000

_TEXT = frozenset({"Tj", "TJ", "'", '"'})
_PATHS = frozenset("S s f F f* B B* b b* sh".split())  # noqa: SIM905
# what may stand beside a form in its wrapper: nothing that shows anything
_SILENT = frozenset("q Q cm gs w J j M d ri i re W W* n".split())  # noqa: SIM905

Og = tuple[int, int]


@dataclass
class _Sequence:
    start: int
    artifact: bool
    mcid: int | None
    depth: int
    end: int = -1
    text: bool = False
    form: bool = False
    tagged_inside: bool = False
    tagged_outside: bool = False
    silent: bool = True
    """It draws nothing but forms."""
    forms: list[str] = field(default_factory=lambda: [])


def _sequences(instructions: list[Any], resources: Any) -> list[_Sequence]:
    """The marked sequences of a page. Raises :class:`Hold` if they do not pair up."""
    out: list[_Sequence] = []
    stack: list[_Sequence] = []
    objects = get(resources, "/XObject")
    for i, instr in enumerate(instructions):
        if not isinstance(instr, pikepdf.ContentStreamInstruction):  # an inline image
            for seq in stack:
                seq.silent = False
            continue
        op = str(instr.operator)
        if op in ("BMC", "BDC"):
            mcid = mcid_of(instr, resources)
            seq = _Sequence(
                i,
                bool(instr.operands) and instr.operands[0] == pikepdf.Name.Artifact,
                mcid,
                len(stack),
                tagged_outside=any(s.mcid is not None for s in stack),
            )
            for outer in stack:
                outer.silent = False
                outer.tagged_inside |= mcid is not None
            stack.append(seq)
            out.append(seq)
        elif op == "EMC":
            if not stack:
                raise Hold("the page content could not be read")
            stack.pop().end = i
        elif stack and op == "Do" and len(instr.operands) == 1:
            name = str(instr.operands[0])
            image = get(get(objects, name), "/Subtype") == pikepdf.Name.Image
            for seq in stack:
                seq.form |= not image
                seq.silent &= not image
                seq.forms.append(name)
        elif stack and op not in _SILENT:
            for seq in stack:
                seq.text |= op in _TEXT
                seq.silent = False
    if stack:
        raise Hold("the page content could not be read")
    return out


class _Pages:
    """The marked sequences of the pages asked about."""

    def __init__(self, pdf: pikepdf.Pdf, bounds: Bounds) -> None:
        self.pdf = pdf
        self.bounds = bounds
        self.left = MAX_INSTRUCTIONS
        self.known: dict[int, list[_Sequence] | str] = {}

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


def _is_artifact(elem: Any) -> bool:
    return get(elem, "/S") == pikepdf.Name.Artifact


def _wanted(elem: Any, kids: list[Any]) -> list[Any]:
    del elem
    return [kid for kid in kids if _is_artifact(kid)]


def _starts(cand: Candidate, tree: Tree, pages: _Pages, slots: dict[int, Any]) -> list[Og]:
    """The page and the first instruction of each sequence of ``cand``, if it can go."""
    out: list[Og] = []
    for mark in cand.marks:
        number, mcid = mark
        found = [s for s in pages[number] if s.mcid == mcid]
        if tree.uses[mark] != 1 or len(found) > 1:
            raise Hold("its marked content is used more than once")
        check_owner(tree, slots, mark)
        if not found:
            continue  # the page has no such content
        seq = found[0]
        if seq.tagged_inside or seq.tagged_outside:
            raise Hold("its marked content is mixed with other tagged content")
        if seq.text:
            raise Hold("it holds text")
        if seq.form:
            raise Hold("it draws a form, which may hold text")
        out.append((number, seq.start))
    return out


def _tagged_mcids(form: Any) -> set[int]:
    """The MCIDs in a form in which everything shown is tagged or an artifact, or nothing."""
    resources = get(form, "/Resources")
    objects = get(resources, "/XObject")
    stack: list[bool] = []  # whether the sequence, or one around it, says what it is
    mcids: set[int] = set()
    tagged = [False]
    for instr in pikepdf.parse_content_stream(form):
        plain = isinstance(instr, pikepdf.ContentStreamInstruction)
        op = str(instr.operator) if plain else "BI"
        if op in ("BMC", "BDC"):
            mcid = mcid_of(instr, resources)
            artifact = bool(instr.operands) and instr.operands[0] == pikepdf.Name.Artifact
            if (mcid is not None and (tagged[-1] or mcid in mcids)) or (artifact and tagged[-1]):
                return set()  # mixed, the same fault once more
            if mcid is not None:
                mcids.add(mcid)
            stack.append(mcid is not None or artifact or bool(stack and stack[-1]))
            tagged.append(tagged[-1] or mcid is not None or artifact)
        elif op == "EMC":
            if not stack:
                return set()
            stack.pop()
            tagged.pop()
        elif op == "Do":
            if get(get(objects, str(instr.operands[0])), "/Subtype") != pikepdf.Name.Image:
                return set()
            if not (stack and stack[-1]):
                return set()
        elif (op in _TEXT or op in _PATHS or op == "BI") and not (stack and stack[-1]):
            return set()
    return set() if stack else mcids


class _Wrapped:
    """Forms with tags of their own that a page draws inside an artifact."""

    def __init__(self, pdf: pikepdf.Pdf, bounds: Bounds) -> None:
        self.pdf = pdf
        self.bounds = bounds
        self.refs: frozenset[Ref] | None = None

    def pages(self) -> Iterator[tuple[int, dict[str, Any]]]:
        """The pages that can draw a form with a key in the /ParentTree, and those forms."""
        listed: dict[Og, dict[str, Any]] = {}
        users: Counter[Og] = Counter()
        found: list[tuple[int, dict[str, Any]]] = []
        for number, page in enumerate(self.pdf.pages):
            objects = get(inherited(page.obj, "/Resources"), "/XObject")
            if not is_dict(objects):
                continue
            og = objects.objgen
            if og not in listed or og == (0, 0):
                listed[og] = {
                    str(name): form
                    for name, form in objects.items()
                    if isinstance(form, pikepdf.Stream)
                    and plain_int(get(form, "/StructParents")) is not None
                    and form.objgen != (0, 0)
                }
            forms = listed[og]
            users.update({form.objgen for form in forms.values()})
            if sum(users.values()) > MAX_FORMS:
                return
            if forms:
                found.append((number, forms))
        for number, forms in found:
            alone = {name: form for name, form in forms.items() if users[form.objgen] == 1}
            if alone:
                yield number, alone

    def read_out(self, number: int, form: Any) -> bool:
        """Whether everything in ``form`` is tagged and the structure tree lists all of it."""
        if self.bounds.problem([number]) is not None:
            return False
        try:
            mcids = _tagged_mcids(form)
            if not mcids:
                return False
            if self.refs is None:
                self.refs = collect_references(self.pdf, inherit=True)
        except (ScanLimit, pikepdf.PdfError, ValueError, TypeError):
            return False
        page = self.pdf.pages[number].obj.objgen
        return all((page, form.objgen, mcid) in self.refs for mcid in mcids)


class ArtifactTagsPass:
    """Settle content that the document calls decoration and real content at once.

    An element of type ``Artifact`` is decoration by its own name, but PDF 1.7 has no such
    type: the name has no meaning in the tree, and what it lists counts as real content. When
    its marked content shows no text, the content becomes a real ``/Artifact`` and the element
    is removed. With text, or a form that may hold some, it is left alone and reported.

    A form whose content is all tagged, and listed in the structure tree, can be drawn inside
    an ``/Artifact`` sequence. A screen reader follows the tree and reads it, so the sequence
    around it is removed. If the form holds anything that is not tagged, nothing changes.

    No drawing operator changes.
    """

    name: ClassVar[str] = "artifact-tags"
    rules: ClassVar[tuple[str, ...]] = ("7.1-1", "7.1-2", "7.1-5")

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        root = struct_root(pdf)
        if root is None:
            return PassResult()
        bounds = bounds_of(pdf, ctx)
        pages = _Pages(pdf, bounds)
        edits: dict[int, Edit] = {}
        changes: list[Note] = []
        pending: tuple[Note, ...] = ()
        if "/Artifact" in (types_in(root, ctx) or ()):
            pending = self._elements(pdf, root, pages, edits, changes)
        self._forms(pdf, _Wrapped(pdf, bounds), pages, edits, changes)
        write_pages(pdf, ctx, edits)
        return PassResult(tuple(changes), pending)

    @staticmethod
    def _elements(
        pdf: pikepdf.Pdf, root: Any, pages: _Pages, edits: dict[int, Edit], changes: list[Note]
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
        ready: list[tuple[Candidate, list[Og]]] = []
        for cand in tree.candidates:
            try:
                ready.append((cand, _starts(cand, tree, pages, slots)))
            except Hold as hold:
                tree.held[str(hold)] += 1
        for cand, starts in ready:
            for number, start in starts:
                artifacts = edits.setdefault(number, Edit()).artifacts
                if start not in artifacts:  # an Artifact can be inside another
                    artifacts.append(start)
            remove(cand, slots)
        if ready:
            changes.append(
                Note(f"Marked {len(ready)} part(s) that the document calls decoration as such.")
            )
        return _held(tree.held)

    @staticmethod
    def _forms(
        pdf: pikepdf.Pdf,
        wrapped: _Wrapped,
        pages: _Pages,
        edits: dict[int, Edit],
        changes: list[Note],
    ) -> None:
        del pdf
        for number, forms in wrapped.pages():
            try:
                sequences = pages[number]
            except Hold:
                continue
            for seq in sequences:
                if (
                    seq.artifact
                    and seq.mcid is None
                    and seq.depth == 0
                    and seq.silent
                    and seq.forms
                    and len(set(seq.forms)) == len(seq.forms)
                    and all(
                        name in forms and wrapped.read_out(number, forms[name])
                        for name in seq.forms
                    )
                ):
                    edits.setdefault(number, Edit()).dropped |= {seq.start, seq.end}
                    changes.append(
                        Note("Took tagged content out of a part marked as decoration.", number + 1)
                    )


def _held(held: Counter[str]) -> tuple[Note, ...]:
    return tuple(
        Note(f"{n} part(s) that the document calls decoration left alone: {reason}.")
        for reason, n in sorted(held.items())
    )

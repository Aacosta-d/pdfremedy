"""Report tagged content that the structure tree does not list."""

from __future__ import annotations

from collections.abc import Iterator
from enum import Flag, auto
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import MAX_FORM_DEPTH, Ref, ScanLimit, collect_references
from pdfremedy.fixes._structtree import (
    TreeUnreadable,
    element_role,
    plain_int,
    read_number_tree,
    role_map,
)
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict

MAX_BYTES = 512 * 1024 * 1024  # decoded page content read, per document
SNIPPET = 60
_TEXT = frozenset({"Tj", "TJ", "'", '"'})
_PAINT = frozenset({"f", "F", "f*", "S", "s", "B", "B*", "b", "b*", "sh", "INLINE IMAGE"})
_OPERATORS = " ".join(sorted(_TEXT | _PAINT | {"Do", "BMC", "BDC", "EMC", "BI", "ID", "EI"}))


class _Paints(Flag):
    """What a marked-content sequence paints."""

    TEXT = auto()
    FORM_TEXT = auto()  # text in a form it draws
    DRAWING = auto()


_NOTHING = _Paints(0)


class _Reader:
    """Finds what each MCID of the pages' own content paints. A content stream that pages
    share is read once, and so is a form."""

    def __init__(self) -> None:
        self._pages: dict[Any, dict[int, _Paints]] = {}
        self._sizes: dict[tuple[int, int], int] = {}
        self._forms: dict[tuple[int, int], _Paints | None] = {}
        self._left = MAX_BYTES

    def page(self, page: Any) -> dict[int, _Paints]:
        """Raises :class:`ScanLimit` when the document has too much content."""
        contents = get(page, "/Contents")
        streams = list(contents) if isinstance(contents, pikepdf.Array) else [contents]
        resources = inherited(page, "/Resources")
        table = get(resources, "/Properties")
        objects = get(resources, "/XObject")
        ogs = tuple(s.objgen for s in streams if isinstance(s, pikepdf.Stream))
        shared = (ogs, _og(table), _og(objects), _og(resources))
        # with no object number there is no telling whether the names mean the same
        known = _og(resources) is not None or (
            (table is None or _og(table) is not None)
            and (objects is None or _og(objects) is not None)
        )
        if known and shared in self._pages:
            return self._pages[shared]
        for stream in streams:
            if isinstance(stream, pikepdf.Stream):
                if stream.objgen not in self._sizes:
                    self._sizes[stream.objgen] = len(stream.read_bytes())
                self._left -= self._sizes[stream.objgen]
        if self._left < 0:
            raise ScanLimit("too much page content")
        found = self._read(page, resources, table)
        if known:
            self._pages[shared] = found
        return found

    def _read(self, page: Any, resources: Any, table: Any) -> dict[int, _Paints]:
        found: dict[int, _Paints] = {}
        # (inside an artifact, innermost MCID) of each open sequence
        stack: list[tuple[bool, int | None]] = [(False, None)]
        for item in pikepdf.parse_content_stream(page, _OPERATORS):
            op = str(item.operator)
            artifact, mcid = stack[-1]
            if op in ("BMC", "BDC"):
                operands = list(item.operands)
                props = operands[1] if len(operands) == 2 else None
                if isinstance(props, pikepdf.Name):
                    props = get(table, str(props))
                own = plain_int(get(props, "/MCID")) if is_dict(props) else None
                if own is not None and own >= 0:
                    mcid = own
                if operands and operands[0] == pikepdf.Name.Artifact:
                    artifact = True
                stack.append((artifact, mcid))
            elif op == "EMC":
                if len(stack) > 1:
                    stack.pop()
            elif not artifact and mcid is not None:
                if op == "Do":
                    paints = self._object(list(item.operands), resources, 0)
                    if paints is None:
                        continue
                else:
                    paints = _Paints.TEXT if op in _TEXT else _Paints.DRAWING
                found[mcid] = found.get(mcid, _NOTHING) | paints
        return found

    def _object(self, operands: list[Any], resources: Any, depth: int) -> _Paints | None:
        """What a ``Do`` paints. None for a form that has tags of its own."""
        name = operands[0] if len(operands) == 1 else None
        if not isinstance(name, pikepdf.Name):
            return _NOTHING
        form = get(get(resources, "/XObject"), str(name))
        if not isinstance(form, pikepdf.Stream):
            return _NOTHING
        if get(form, "/Subtype") != pikepdf.Name.Form:
            return _Paints.DRAWING
        if form.objgen in self._forms:
            return self._forms[form.objgen]
        if depth >= MAX_FORM_DEPTH:
            raise ScanLimit("forms nested too deeply")
        self._forms[form.objgen] = _NOTHING  # a form that draws itself adds nothing
        paints: _Paints | None = _Paints.DRAWING
        inner = get(form, "/Resources")
        for item in pikepdf.parse_content_stream(form, _OPERATORS):
            op = str(item.operator)
            if op == "BDC" and str(item.operands[0]) != "/Artifact":
                props = item.operands[1]
                if isinstance(props, pikepdf.Name):
                    props = get(get(inner, "/Properties"), str(props))
                if get(props, "/MCID") is not None:
                    paints = None
                    break
            elif op in _TEXT:
                paints |= _Paints.FORM_TEXT
            elif op == "Do":
                below = self._object(
                    list(item.operands), inner if is_dict(inner) else resources, depth + 1
                )
                if below is None:
                    paints = None
                    break
                paints |= below
        self._forms[form.objgen] = paints
        return paints


def _og(obj: Any) -> tuple[int, int] | None:
    og = obj.objgen if isinstance(obj, pikepdf.Object) else (0, 0)
    return None if og == (0, 0) else og


class UnlistedPass:
    """Say which content a screen reader skips although it has a tag.

    Content is tagged with a number (MCID), and the structure tree says what each number is.
    When no element of the tree lists the number, a screen reader never gets to the content,
    and it looks fine to a person. PDF/UA-1 7.1-3 rejects it.

    Nothing is changed. In the corpus most of it is real text, so hiding it would be wrong, and
    the element it once had is usually cut off from the tree with no sign of where it belongs.
    A drawing is not reported when that element says it is decoration: an ``Artifact``, or a
    ``Figure`` with an empty description. Text is always reported.
    Text in a form counts for the sequence that draws the form. A form with tags of its own is
    not looked at.
    """

    name: ClassVar[str] = "unlisted"
    rules: ClassVar[tuple[str, ...]] = ("7.1-3",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        if not is_dict(get(pdf.Root, "/StructTreeRoot")):
            return PassResult()
        too_much = bounds_of(pdf, ctx).problem()
        if too_much is not None:
            return PassResult(pending=(_unchecked(too_much),))
        pending: list[Note] = []
        try:
            refs = collect_references(pdf, inherit=True)
        except ScanLimit as e:
            return PassResult(pending=(_unchecked(e),))
        if not refs:
            return PassResult()  # `marked` reports a tree with no content
        lost: dict[int, dict[int, _Paints]] = {}
        try:
            for index, mcids in _lost(pdf, refs):
                lost[index] = mcids
        except ScanLimit as e:
            pending.append(_unchecked(e))
        lost = _without_decoration(pdf, lost)
        pages = {index: pdf.pages[index].obj.objgen[0] for index in lost}
        texts = _mcidtext.extract(ctx.source, pages)
        for index, mcids in sorted(lost.items()):
            pieces: dict[int, list[str]] = {}
            if index in texts:
                for glyph in texts[index].glyphs:
                    if glyph.mcid in mcids:
                        pieces.setdefault(glyph.mcid, []).append(glyph.text)
            shown = {m: " ".join("".join(p).split()) for m, p in pieces.items()}
            text: list[str] = []
            drawn = 0
            for m, paints in sorted(mcids.items()):
                # text pdfminer cannot read still counts; blank text does not
                unread = _Paints.TEXT in paints and index not in texts
                if shown.get(m) or unread or _Paints.FORM_TEXT in paints:
                    text.append(shown.get(m, ""))
                elif _Paints.DRAWING in paints:
                    drawn += 1
            note = _message(text, drawn)
            if note is not None:
                pending.append(Note(note, index + 1))
        return PassResult(pending=tuple(pending))


def _unchecked(why: object) -> Note:
    return Note(f"Not all pages were checked for content missing from the structure tree ({why}).")


def _lost(pdf: pikepdf.Pdf, refs: frozenset[Ref]) -> Iterator[tuple[int, dict[int, _Paints]]]:
    """By page index, the painted MCIDs no element lists."""
    listed: dict[tuple[int, int], set[int]] = {}
    for page, stream, mcid in refs:
        if stream is None:
            listed.setdefault(page, set()).add(mcid)
    reader = _Reader()
    for index, page in enumerate(pdf.pages):
        try:
            found = reader.page(page.obj)
        except ScanLimit:
            raise
        except Exception:  # noqa: S112  (`marked` and others report unreadable content)
            continue
        have = listed.get(page.obj.objgen, set())
        lost = {m: paints for m, paints in found.items() if m not in have}
        if lost:
            yield index, lost


def _without_decoration(
    pdf: pikepdf.Pdf, lost: dict[int, dict[int, _Paints]]
) -> dict[int, dict[int, _Paints]]:
    """``lost`` with the drawings that the /ParentTree gives to a decorative element no longer
    counted as drawings. They stay in, since they can hold text as well."""
    if not lost:
        return lost
    root = pdf.Root.StructTreeRoot
    try:
        tree = read_number_tree(get(root, "/ParentTree"))
    except TreeUnreadable:
        return lost
    roles = role_map(root)
    out: dict[int, dict[int, _Paints]] = {}
    for index, mcids in lost.items():
        key = plain_int(get(pdf.pages[index].obj, "/StructParents"))
        owners = tree.get(key) if key is not None else None
        size = len(owners) if isinstance(owners, pikepdf.Array) else 0
        out[index] = {
            m: paints & ~_Paints.DRAWING
            if m < size and _decorative(owners[m], roles)  # pyright: ignore[reportOptionalSubscript]
            else paints
            for m, paints in mcids.items()
        }
    return out


def _decorative(elem: Any, roles: dict[str, str]) -> bool:
    for _ in range(MAX_DEPTH):
        if not is_dict(elem):
            return False
        role = element_role(elem, roles)
        # Office maps /Artifact to /Sect, so the name itself counts too
        if role == "/Artifact" or get(elem, "/S") == pikepdf.Name.Artifact:
            return True
        if role == "/Figure":
            alt = get(elem, "/Alt")
            if isinstance(alt, pikepdf.String) and not str(alt).strip():
                return True
        elem = get(elem, "/P")
    return False


def _message(text: list[str], drawn: int) -> str | None:
    parts: list[str] = []
    if text:
        parts.append("1 piece of text" if len(text) == 1 else f"{len(text)} pieces of text")
    if drawn:
        parts.append("1 picture or drawing" if drawn == 1 else f"{drawn} pictures or drawings")
    if not parts:
        return None
    one = len(text) + drawn == 1
    example = ""
    longest = max(text, key=len, default="")
    if longest:
        cut = longest if len(longest) <= SNIPPET else longest[:SNIPPET].rstrip() + "..."
        example = f" The text is '{cut}'." if len(text) == 1 else f" One of the texts is '{cut}'."
    return (
        f"{' and '.join(parts)} {'is' if one else 'are'} missing from the structure tree, so a "
        f"screen reader skips {'it' if one else 'them'}.{example} Fix this in a tag editor."
    )

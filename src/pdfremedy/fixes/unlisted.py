"""Report tagged content that the structure tree does not list."""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext, _pages
from pdfremedy.fixes._bounds import MAX_PAGE_BYTES, bounds_of, decoded_size, page_streams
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


# What a marked-content sequence paints, added up.
_Paints = int
TEXT = 1
FORM_TEXT = 2  # text in a form it draws
DRAWING = 4
_NOTHING = 0


class _Reader:
    """Finds what each MCID of a page's own content paints. A form is read once."""

    def __init__(self) -> None:
        self._forms: dict[tuple[int, int], _Paints | None] = {}

    def page(self, page: Any) -> dict[int, _Paints]:
        """Raises :class:`ScanLimit` when forms are nested too deeply."""
        resources = inherited(page, "/Resources")
        return self._read(page, resources, get(resources, "/Properties"))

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
                    paints = TEXT if op in _TEXT else DRAWING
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
            return DRAWING
        if form.objgen in self._forms:
            return self._forms[form.objgen]
        if depth >= MAX_FORM_DEPTH:
            raise ScanLimit("forms nested too deeply")
        self._forms[form.objgen] = _NOTHING  # a form that draws itself adds nothing
        paints: _Paints | None = DRAWING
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
                paints |= FORM_TEXT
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


def _read_run(
    source: Path, wanted: dict[int, _pages.Contents]
) -> Iterator[tuple[int, dict[int, _Paints] | None]]:
    """What the pages paint, as they are in the file. None for a page that is another one now
    or that cannot be read, which the caller looks at itself."""
    reader = _Reader()
    with _pages.opened(source) as pdf:
        for index, contents in wanted.items():
            found = None
            with contextlib.suppress(Exception):
                page = pdf.pages[index].obj
                if contents.data is None and _pages.contents_of(page) == contents:
                    found = reader.page(page)
            yield index, found


def _same_content(page: Any) -> tuple[Any, ...] | None:
    """Equal for two pages whose content is the same streams with the same resources."""
    contents = _pages.contents_of(page)
    resources = inherited(page, "/Resources")
    if contents is None or not is_dict(resources):
        return None
    if resources.objgen != (0, 0):
        return (*contents.streams, resources.objgen)
    parts = [get(resources, "/Properties"), get(resources, "/XObject")]
    if any(is_dict(p) and p.objgen == (0, 0) for p in parts):
        return None  # no telling whether the names mean the same
    return (*contents.streams, *(p.objgen if is_dict(p) else None for p in parts))


def _painted(pdf: pikepdf.Pdf, ctx: Context) -> Iterator[tuple[int, dict[int, _Paints]]]:
    """What the pages that can be read paint, in page order. Pages that share their content are
    read once. Raises :class:`ScanLimit` when the document has too much content."""
    first: dict[tuple[Any, ...], int] = {}
    same: dict[int, int] = {}  # page -> the earlier page it repeats
    sizes: dict[tuple[int, int], int] = {}
    left = MAX_BYTES
    wanted: list[int] = []
    cut = False
    for index, page in enumerate(pdf.pages):
        try:
            key = _same_content(page.obj)
            if key is not None and first.setdefault(key, index) != index:
                same[index] = first[key]
                continue
            for stream in page_streams(page.obj):
                if stream.objgen == (0, 0) or stream.objgen not in sizes:
                    sizes[stream.objgen] = decoded_size(stream, MAX_PAGE_BYTES)
                left -= sizes[stream.objgen]
        except Exception:  # noqa: S112  (`marked` and others report unreadable content)
            continue
        if left < 0:
            cut = True
            break
        wanted.append(index)
    known: dict[int, dict[int, _Paints]] = {}
    repeated = set(same.values())
    reader = _Reader()
    helped: Iterator[tuple[int, dict[int, _Paints] | None]] = iter(())
    if _pages.in_parallel(len(wanted)):
        asked = {i: c for i in wanted if (c := _pages.contents_of(pdf.pages[i].obj)) is not None}
        helped = _pages.read(_read_run, ctx.source, asked)
    ahead = next(helped, None)
    reach = set(wanted)
    for index in sorted([*wanted, *same]):
        if index in reach:
            found = None
            if ahead is not None and ahead[0] == index:
                found = ahead[1]
                ahead = next(helped, None)
            if found is None:
                try:
                    found = reader.page(pdf.pages[index].obj)
                except ScanLimit:
                    raise
                except Exception:  # noqa: S112  (as above)
                    continue
            if index in repeated:
                known[index] = found
            yield index, found
        elif same[index] in known:
            yield index, known[same[index]]
    if cut:
        raise ScanLimit("too much page content")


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
            for index, mcids in _lost(pdf, ctx, refs):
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
                unread = paints & TEXT and index not in texts
                if shown.get(m) or unread or paints & FORM_TEXT:
                    text.append(shown.get(m, ""))
                elif paints & DRAWING:
                    drawn += 1
            note = _message(text, drawn)
            if note is not None:
                pending.append(Note(note, index + 1))
        return PassResult(pending=tuple(pending))


def _unchecked(why: object) -> Note:
    return Note(f"Not all pages were checked for content missing from the structure tree ({why}).")


def _lost(
    pdf: pikepdf.Pdf, ctx: Context, refs: frozenset[Ref]
) -> Iterator[tuple[int, dict[int, _Paints]]]:
    """By page index, the painted MCIDs no element lists."""
    listed: dict[tuple[int, int], set[int]] = {}
    for page, stream, mcid in refs:
        if stream is None:
            listed.setdefault(page, set()).add(mcid)
    for index, found in _painted(pdf, ctx):
        have = listed.get(pdf.pages[index].obj.objgen, set())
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
            m: paints & ~DRAWING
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

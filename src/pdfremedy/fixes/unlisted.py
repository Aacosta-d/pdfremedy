"""Report tagged content that the structure tree does not list."""

from __future__ import annotations

from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import Ref, ScanLimit, collect_references
from pdfremedy.fixes._structtree import (
    TreeUnreadable,
    element_role,
    plain_int,
    read_number_tree,
    role_map,
)
from pdfremedy.fixes._util import MAX_DEPTH, get, inherited, is_dict

MAX_OPERATORS = 5_000_000  # per document
SNIPPET = 60
_TEXT = frozenset({"Tj", "TJ", "'", '"'})
_PAINT = frozenset({"f", "F", "f*", "S", "s", "B", "B*", "b", "b*", "sh", "Do", "INLINE IMAGE"})
_OPERATORS = " ".join(sorted(_TEXT | _PAINT | {"BMC", "BDC", "EMC", "BI", "ID", "EI"}))


def _painted(page: Any) -> tuple[dict[int, bool], int]:
    """The MCIDs of a page's own content that paint something, with whether any of it is not
    text, and the number of operators read."""
    found: dict[int, bool] = {}
    table = get(inherited(page, "/Resources"), "/Properties")
    stack: list[tuple[bool, int | None]] = []  # (artifact, MCID) of each open sequence
    read = 0
    for item in pikepdf.parse_content_stream(page, _OPERATORS):
        read += 1
        op = str(item.operator)
        if op in ("BMC", "BDC"):
            operands = list(item.operands)
            props = operands[1] if len(operands) == 2 else None
            if isinstance(props, pikepdf.Name):
                props = get(table, str(props))
            mcid = plain_int(get(props, "/MCID")) if is_dict(props) else None
            stack.append((bool(operands) and operands[0] == pikepdf.Name.Artifact, mcid))
        elif op == "EMC":
            if stack:
                stack.pop()
        elif not any(artifact for artifact, _ in stack):
            mcid = next((m for _, m in reversed(stack) if m is not None), None)
            if mcid is not None:
                found[mcid] = found.get(mcid, False) or op not in _TEXT
    return found, read


class UnlistedPass:
    """Say which content a screen reader skips although it has a tag.

    Content is tagged with a number (MCID), and the structure tree says what each number is.
    When no element of the tree lists the number, a screen reader never gets to the content,
    and it looks fine to a person. PDF/UA-1 7.1-3 rejects it.

    Nothing is changed. In the corpus most of it is real text, so hiding it would be wrong, and
    the element it once had is usually cut off from the tree with no sign of where it belongs.
    A drawing is not reported when that element says it is decoration: an ``Artifact``, or a
    ``Figure`` with an empty description. Text is always reported.
    Only the content of the page itself is looked at, not that of forms it draws.
    """

    name: ClassVar[str] = "unlisted"
    rules: ClassVar[tuple[str, ...]] = ("7.1-3",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        if not is_dict(get(pdf.Root, "/StructTreeRoot")):
            return PassResult()
        if bounds_of(pdf, ctx).problem() is not None:
            return PassResult()  # other passes report the size
        try:
            refs = collect_references(pdf)
        except ScanLimit:
            return PassResult()
        if not refs:
            return PassResult()  # `marked` reports a tree with no content
        lost = _without_decoration(pdf, _lost(pdf, refs))
        if not lost:
            return PassResult()
        pages = {index: pdf.pages[index].obj.objgen[0] for index in lost}
        texts = _mcidtext.extract(ctx.source, pages)
        pending: list[Note] = []
        for index, mcids in sorted(lost.items()):
            by_mcid: dict[int, str] = {}
            if index in texts:
                for glyph in texts[index].glyphs:
                    if glyph.mcid in mcids:
                        by_mcid[glyph.mcid] = by_mcid.get(glyph.mcid, "") + glyph.text
            text = [t for m in sorted(by_mcid) if (t := " ".join(by_mcid[m].split()))]
            drawn = sum(mcids[m] and not by_mcid.get(m, "").strip() for m in mcids)
            note = _message(text, drawn)
            if note is not None:
                pending.append(Note(note, index + 1))
        return PassResult(pending=tuple(pending))


def _lost(pdf: pikepdf.Pdf, refs: frozenset[Ref]) -> dict[int, dict[int, bool]]:
    """By page index, the painted MCIDs no element lists (see ``_painted``)."""
    listed: dict[tuple[int, int], set[int]] = {}
    for page, stream, mcid in refs:
        if stream is None:
            listed.setdefault(page, set()).add(mcid)
    out: dict[int, dict[int, bool]] = {}
    left = MAX_OPERATORS
    for index, page in enumerate(pdf.pages):
        try:
            found, read = _painted(page.obj)
        except Exception:  # noqa: S112  (`marked` and others report unreadable content)
            continue
        have = listed.get(page.obj.objgen, set())
        lost = {m: other for m, other in found.items() if m not in have}
        if lost:
            out[index] = lost
        left -= read
        if left < 0:
            break
    return out


def _without_decoration(
    pdf: pikepdf.Pdf, lost: dict[int, dict[int, bool]]
) -> dict[int, dict[int, bool]]:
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
    out: dict[int, dict[int, bool]] = {}
    for index, mcids in lost.items():
        key = plain_int(get(pdf.pages[index].obj, "/StructParents"))
        owners = tree.get(key) if key is not None else None
        size = len(owners) if isinstance(owners, pikepdf.Array) else 0
        out[index] = {
            m: other and not (m < size and _decorative(owners[m], roles))  # pyright: ignore[reportOptionalSubscript]
            for m, other in mcids.items()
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
    if text:
        longest = max(text, key=len)
        cut = longest if len(longest) <= SNIPPET else longest[:SNIPPET].rstrip() + "..."
        example = f" The text is '{cut}'." if len(text) == 1 else f" One of the texts is '{cut}'."
    return (
        f"{' and '.join(parts)} {'is' if one else 'are'} missing from the structure tree, so a "
        f"screen reader skips {'it' if one else 'them'}.{example} Fix this in a tag editor."
    )

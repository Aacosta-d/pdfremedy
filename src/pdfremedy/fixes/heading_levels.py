"""Renumber headings H1..H6 when the document never uses some level (7.4.2-1)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes import _mcidtext
from pdfremedy.fixes._bounds import bounds_of
from pdfremedy.fixes._content import MAX_TREE_NODES
from pdfremedy.fixes._heading import text_of
from pdfremedy.fixes._structtree import MAX_ROLE_STEPS, MAX_ROLES, kids_of, plain_int
from pdfremedy.fixes._util import get, is_dict, struct_root
from pdfremedy.fixes.table_scope import inherited_page

# The standard types of PDF 1.7, as veraPDF 1.30.4 lists them for PDF/UA-1.
_STANDARD = frozenset(
    f"/{name}"
    for name in (  # noqa: SIM905
        "Annot Art BibEntry BlockQuote Caption Code Div Document Figure Form Formula H H1 H2 H3 "
        "H4 H5 H6 Index L LBody LI Lbl Link NonStruct Note P Part Private Quote RB RP RT "
        "Reference Ruby Sect Span TBody TD TFoot TH THead TOC TOCI TR Table WP WT Warichu"
    ).split()
)
_NUMBERED = re.compile(r"/H([0-9]+)")
_NO_UNICODE = re.compile(r"\(cid:\d+\)")  # pdfminer's text for a code it cannot name
# one word that is a web or e-mail address
_ADDRESS = re.compile(
    r"(?:https?://|mailto:|www\.)\S*"
    r"|[\w.+-]+@[\w-]+(?:\.[\w-]+)+"
    r"|(?:[\w-]+\.)+(?:com|org|net|edu|gov|mil|info|us|uk|ca|mx|es|de|fr)(?:/\S*)?",
    re.IGNORECASE,
)
# the standard structure namespaces of PDF 1.7 and PDF 2.0 (ISO 32000-2, 14.8.6)
_NAMESPACES = (b"http://iso.org/pdf/ssn", b"http://iso.org/pdf2/ssn")


class _Leave(Exception):
    """Something here cannot be read or proven, so nothing is changed."""


@dataclass
class _Heading:
    elem: Any
    role: str | None
    """The /RoleMap key whose target says the level; None if /S itself says it."""
    level: int


def _role_map(root: Any) -> dict[str, str]:
    """/RoleMap as veraPDF reads it (values that are not names do not count). No standard type
    may be mapped to another one."""
    raw = get(root, "/RoleMap")
    if raw is None:
        return {}
    if not is_dict(raw) or len(raw.keys()) > MAX_ROLES:
        raise _Leave
    out: dict[str, str] = {}
    for key in raw.keys():  # noqa: SIM118  (a pikepdf dictionary does not iterate its keys)
        value = raw.get(key)
        if isinstance(value, pikepdf.Name):
            out[str(key)] = str(value)
    if any(key in _STANDARD and value != key for key, value in out.items()):
        raise _Leave
    return out


def _is_standard_namespace(namespace: Any) -> bool:
    """True for a standard namespace that maps no type of its own."""
    uri = namespace.get("/NS") if is_dict(namespace) else None
    return (
        isinstance(uri, pikepdf.String)
        and bytes(uri) in _NAMESPACES
        and "/RoleMapNS" not in namespace
    )


def _check_namespaces(root: Any) -> None:
    namespaces = root.get("/Namespaces")
    if namespaces is None:
        return
    if not isinstance(namespaces, pikepdf.Array) or len(namespaces) > MAX_ROLES:
        raise _Leave
    if not all(_is_standard_namespace(namespace) for namespace in namespaces):
        raise _Leave


def _level(name: str, roles: dict[str, str]) -> tuple[str | None, int] | None:
    """The heading level of an element of type ``name``, and the role map key that says it.
    None if it is not a numbered heading. veraPDF takes the first standard type after the
    name in the role map."""
    key: str | None = None
    target = roles.get(name, name)
    seen = {name}
    if target != name:
        key = name
        while target not in _STANDARD and target in roles:
            if target in seen or len(seen) > MAX_ROLE_STEPS:
                raise _Leave
            seen.add(target)
            key, target = target, roles[target]
    found = _NUMBERED.fullmatch(target)
    if target == "/H" or (found and target not in _STANDARD):  # /H, or H0, H7 and the like
        raise _Leave
    return (key, int(found[1])) if found else None


def _headings(root: Any, roles: dict[str, str]) -> list[_Heading]:
    """Every numbered heading, in structure order (the order veraPDF checks them in)."""
    found: list[_Heading] = []
    seen: set[tuple[int, int]] = set()
    budget = MAX_TREE_NODES

    def kids(elem: Any) -> list[Any]:
        value = elem.get("/K")  # an error here means a damaged tree, not an empty one
        if isinstance(value, pikepdf.Array):
            once(value)
            if len(value) > budget:
                raise _Leave
            items = list(value)
            if any(isinstance(item, pikepdf.Array) for item in items):
                raise _Leave
            return items
        return [value]

    def once(item: Any) -> None:
        if item.objgen != (0, 0):
            if item.objgen in seen:
                raise _Leave
            seen.add(item.objgen)

    stack = kids(root)[::-1]
    while stack:
        item = stack.pop()
        budget -= 1
        if budget < 0:
            raise _Leave
        if item is None or isinstance(item, int):
            continue
        if not isinstance(item, pikepdf.Dictionary):
            raise _Leave
        kind = item.get("/Type")
        if kind in (pikepdf.Name.MCR, pikepdf.Name.OBJR):
            continue
        if kind is not None and kind != pikepdf.Name.StructElem:
            raise _Leave
        once(item)
        name = item.get("/S")
        namespaced = "/NS" in item
        # /RoleMap does not apply in a namespace, so there the two readings must agree
        if namespaced and (
            not _is_standard_namespace(item.get("/NS"))
            or (isinstance(name, pikepdf.Name) and roles.get(str(name), str(name)) != str(name))
        ):
            raise _Leave
        if isinstance(name, pikepdf.Name):
            level = _level(str(name), roles)
            if level is not None:
                found.append(_Heading(item, *level))
        stack.extend(reversed(kids(item)))
    return found


def _content(elem: Any) -> list[tuple[Any, int]] | None:
    """The marked content under the element as (page, MCID). None if some of it cannot be
    looked up on a page: it is inside a form, or has no page or number."""
    out: list[tuple[Any, int]] = []
    seen: set[tuple[int, int]] = set()
    stack: list[tuple[Any, Any]] = [(elem, inherited_page(elem))]
    budget = MAX_TREE_NODES
    while stack:
        node, page = stack.pop()
        if node.objgen != (0, 0):
            if node.objgen in seen:
                continue
            seen.add(node.objgen)
        own = get(node, "/Pg")
        page = own if is_dict(own) else page
        for item in kids_of(node):
            budget -= 1
            if budget < 0:
                return None
            mcid, where = plain_int(item), page
            if is_dict(item):
                kind = get(item, "/Type")
                if kind == pikepdf.Name.OBJR:
                    continue  # an annotation draws no text of the page
                if kind != pikepdf.Name.MCR:
                    stack.append((item, page))
                    continue
                if get(item, "/Stm") is not None:
                    return None
                mcid = plain_int(get(item, "/MCID"))
                pg = get(item, "/Pg")
                where = pg if is_dict(pg) else page
            if mcid is None or where is None:
                return None
            out.append((where, mcid))
    return out


def _says_something(pdf: pikepdf.Pdf, ctx: Context, elem: Any) -> bool:
    """True if the page text of the element is proven to have a letter and to be more than web
    or e-mail addresses."""
    content = _content(elem)
    if not content:
        return False
    index = {page.obj.objgen: number for number, page in enumerate(pdf.pages)}
    wanted: dict[int, set[int]] = {}
    for page, mcid in content:
        if page.objgen not in index:
            return False
        wanted.setdefault(index[page.objgen], set()).add(mcid)
    bounds = bounds_of(pdf, ctx)
    if any(bounds.problem([number]) is not None for number in wanted):
        return False
    pages = {number: pdf.pages[number].obj.objgen[0] for number in wanted}
    read = _mcidtext.extract(Path(ctx.source), pages)
    if len(read) != len(wanted):
        return False
    words = " ".join(
        text_of([g for g in read[number].glyphs if g.mcid in wanted[number]])
        for number in sorted(wanted)
    )
    words = _NO_UNICODE.sub("", words).split()
    return any(c.isalpha() for word in words for c in word) and not all(
        _ADDRESS.fullmatch(word.strip("<>()[].,;:")) for word in words
    )


def _skips(levels: list[int]) -> bool:
    """True if veraPDF 7.4.2-1 fails: a heading more than one level below the one before it,
    the start counting as level 0."""
    return any(level > last + 1 for last, level in zip([0, *levels], levels, strict=False))


class HeadingLevelsPass:
    """Close the gaps in the heading levels of a document (PDF/UA-1 7.4.2-1).

    Only for a document that never uses some level, such as one with H2 and H3 and no H1. The
    levels it does use become 1, 2, 3... in the same order, so headings of one level stay
    equal and a lower one stays lower. Nothing is changed unless the headings then pass the
    rule, and the first of them, which becomes H1, shows text on its page with a letter that is
    not just an address: an H1 that says nothing would pass the rule and hide the fault. A
    custom type is changed in /RoleMap, a standard H1 to H6 in its /S.

    Left alone: ``/H`` headings, H7 and above, a namespace other than the standard ones of PDF
    1.7 and 2.0 (or one with its own role map), a standard type mapped to another, and a
    structure tree that cannot be read whole. No note is left, since veraPDF
    reports the rule itself.
    """

    name: ClassVar[str] = "heading-levels"
    rules: ClassVar[tuple[str, ...]] = ("7.4.2-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        try:
            root = struct_root(pdf)
            if root is None:
                return PassResult()
            _check_namespaces(root)
            headings = _headings(root, _role_map(root))
        except Exception:  # damaged in any way: change nothing
            return PassResult()
        used = sorted({h.level for h in headings})
        new = {old: number for number, old in enumerate(used, start=1)}
        if used == list(new.values()) or _skips([new[h.level] for h in headings]):
            return PassResult()
        try:  # the first heading is the first that becomes H1, or the rule would still fail
            proven = _says_something(pdf, ctx, headings[0].elem)
        except Exception:
            proven = False
        if not proven:
            return PassResult()
        changed = [h for h in headings if new[h.level] != h.level]
        for heading in changed:
            name = pikepdf.Name(f"/H{new[heading.level]}")
            if heading.role is None:
                heading.elem["/S"] = name
            else:
                root.RoleMap[heading.role] = name
        pairs = ", ".join(f"H{old} to H{number}" for old, number in new.items() if old != number)
        return PassResult(
            (
                Note(
                    f"Renumbered {len(changed)} heading(s) ({pairs}): the document skipped a level."
                ),
            )
        )

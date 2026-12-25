"""The only main heading of a tagged document, as a second witness for its title.

Text that stands out on page 1 is often not the title. When the person or program that tagged
the file also marked exactly one H1 or Title, and it is that same text, it has been right
(docs/decisions/0005). Anything unclear here gives no heading, and so does any error.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes import _mcidtext, _title
from pdfremedy.fixes._structtree import element_role, plain_int, role_map
from pdfremedy.fixes._util import get, has_machine_tags, is_dict, struct_root

MAX_TREE_ITEMS = 200_000  # elements, arrays and content references looked at
_HEADINGS = ("/H1", "/Title")
_GAP = 0.15  # of the font size: more space than this between two characters separates words


@dataclass(frozen=True)
class Heading:
    text: str
    biggest: bool
    """Some of it is in the largest font size of page 1."""


class _Unclear(Exception):
    pass


class _Walk:
    """A depth-first walk of /K with one budget, in which nothing may be met twice."""

    def __init__(self, start: Any, page: Any) -> None:
        self.stack: list[tuple[Any, Any]] = [(start, page)]
        self.left = MAX_TREE_ITEMS
        self.seen: set[tuple[int, int]] = set()

    def see(self, item: Any) -> None:
        if isinstance(item, pikepdf.Array | pikepdf.Dictionary) and item.objgen != (0, 0):
            if item.objgen in self.seen:
                raise _Unclear("the tree visits a node twice")
            self.seen.add(item.objgen)

    def push(self, kids: Any, page: Any) -> None:
        if isinstance(kids, pikepdf.Array):
            self.see(kids)
            if len(kids) + len(self.stack) > self.left:
                raise _Unclear("the tree is too large")
            self.stack.extend((kid, page) for kid in reversed(list(kids)))
        elif kids is not None:
            self.stack.append((kids, page))

    def pop(self) -> tuple[Any, Any]:
        self.left -= 1
        if self.left < 0:
            raise _Unclear("the tree is too large")
        return self.stack.pop()


def _headings(root: Any) -> list[tuple[Any, Any]]:
    """Every H1 or Title element, with the /Pg it inherits. Stops at the second one."""
    roles = role_map(root)
    walk = _Walk(get(root, "/K"), None)
    found: list[tuple[Any, Any]] = []
    while walk.stack and len(found) < 2:
        item, page = walk.pop()
        if isinstance(item, pikepdf.Array):
            walk.push(item, page)
        elif is_dict(item) and get(item, "/Type") not in (pikepdf.Name.MCR, pikepdf.Name.OBJR):
            walk.see(item)
            if element_role(item, roles) in _HEADINGS:
                found.append((item, page))
            else:
                walk.push(get(item, "/K"), _page_of(item, page))
    return found


def _page_of(item: Any, inherited_page: Any) -> Any:
    own = get(item, "/Pg")
    return inherited_page if own is None else own


def _mcids(elem: Any, page: Any, page_one: tuple[int, int]) -> set[int]:
    """The MCIDs of the element's content, all of which must be on page 1 itself."""
    walk = _Walk(elem, page)
    found: set[int] = set()
    while walk.stack:
        item, page = walk.pop()
        number = plain_int(item)
        if isinstance(item, pikepdf.Array):
            walk.push(item, page)
            continue
        if number is None:
            if not is_dict(item):
                raise _Unclear("an unknown kind of content")
            kind = get(item, "/Type")
            if kind == pikepdf.Name.OBJR:
                continue  # an annotation draws no text of the page
            page = _page_of(item, page)
            if kind != pikepdf.Name.MCR:
                if get(item, "/MCID") is not None:
                    raise _Unclear("marked content that does not say what it is")
                walk.see(item)
                walk.push(get(item, "/K"), page)
                continue
            number = plain_int(get(item, "/MCID"))
            if number is None or get(item, "/Stm") is not None:
                raise _Unclear("marked content of a form, or without a number")
        if not is_dict(page) or page.objgen != page_one:
            raise _Unclear("content that is not on page 1")
        found.add(number)
    return found


def text_of(glyphs: list[_mcidtext.Glyph]) -> str:
    """The characters in drawing order, with a space at each gap or new line."""
    out: list[str] = []
    last: tuple[float, float] | None = None  # the end and the middle of the character before
    for glyph in glyphs:
        if glyph.box is None:
            continue
        if last is not None and (
            abs(glyph.cy - last[1]) > glyph.size / 2 or glyph.box[0] - last[0] > glyph.size * _GAP
        ):
            out.append(" ")
        out.append(glyph.text)
        last = glyph.box[2], glyph.cy
    return _title.normalize_title("".join(out))


def only_heading(pdf: pikepdf.Pdf, ctx: Context) -> Heading | None:
    """The document's one H1 or Title, if all of its text is on page 1. The caller has checked
    the work bounds of page 1."""
    try:
        root = struct_root(pdf)
        # tags written by tag-basic are a guess from the same font sizes: no second witness
        if root is None or has_machine_tags(pdf):
            return None
        found = _headings(root)
        if len(found) != 1:
            return None
        page_one = pdf.pages[0].obj.objgen
        mcids = _mcids(*found[0], page_one)
        if not mcids:
            return None
        read = _mcidtext.extract(ctx.source, {0: page_one[0]}).get(0)
        if read is None:
            return None
        mine = [g for g in read.glyphs if g.mcid in mcids]
        text = text_of(mine)
        if not text:
            return None
        largest = max(g.size for g in read.glyphs if not g.blank)
        return Heading(text, max(g.size for g in mine if not g.blank) >= largest - 0.1)
    except Exception:
        return None


def confirms(pdf: pikepdf.Pdf, ctx: Context, candidate: str) -> bool:
    """True if the only main heading is ``candidate``, in the largest font size of page 1."""
    heading = only_heading(pdf, ctx)
    return heading is not None and heading.biggest and _title.same_words(heading.text, candidate)


def suggestion(pdf: pikepdf.Pdf, ctx: Context, candidate: str | None) -> str | None:
    """What to offer a person as the title: the text that stands out on page 1, or else the
    only main heading."""
    if candidate is not None:
        return candidate
    heading = only_heading(pdf, ctx)
    if heading is None or not _title.is_candidate(heading.text, ctx.source.stem):
        return None
    return heading.text

"""On which pages the failed rules are.

For every failed check, up to 100 of each rule, veraPDF says where it was: a page by its place
in the document, or an element of the structure tree by its object number. The first is an
answer already. For the second the file has to be opened, which only the isolated child does
(``fixes/where.py``).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

SHOWN_PAGES = 5

_PAGE = re.compile(r"/pages\[(\d{1,7})\]")
_ELEMENT = re.compile(r"/StructTreeRoot\[0\].*/K\[\d+\]\((\d{1,10}) (\d{1,5}) obj [^/]*\)$")


@dataclass(frozen=True)
class Places:
    """Where the failed checks of one rule are."""

    pages: frozenset[int] = frozenset()
    """Page numbers, the first page is 1."""
    elements: frozenset[tuple[int, int]] = frozenset()
    """Structure elements whose page is not known yet, by object number."""
    more: bool = False
    """There are failed checks whose page is not known."""


def places_of(contexts: Sequence[object], failed: int) -> Places:
    """Read the places veraPDF lists for a rule with ``failed`` failed checks."""
    pages: set[int] = set()
    elements: set[tuple[int, int]] = set()
    more = failed > len(contexts)
    for context in contexts:
        text = context if isinstance(context, str) else ""
        if page := _PAGE.search(text):
            pages.add(int(page[1]) + 1)
        elif element := _ELEMENT.search(text):
            elements.add((int(element[1]), int(element[2])))
        else:
            more = True
    return Places(frozenset(pages), frozenset(elements), more)


def asked(found: Mapping[str, Places]) -> tuple[tuple[int, int], ...]:
    """The elements ``WherePass`` has to find the page of."""
    return tuple(sorted({og for places in found.values() for og in places.elements}))


def resolved(
    found: Mapping[str, Places], known: Mapping[tuple[int, int], int]
) -> dict[str, Places]:
    """``found`` with the page of each element that is ``known``."""
    out: dict[str, Places] = {}
    for rule, places in found.items():
        pages = {known[og] for og in places.elements if og in known}
        more = places.more or any(og not in known for og in places.elements)
        out[rule] = Places(places.pages | pages, frozenset(), more)
    return out


def sentence(places: Sequence[Places | None]) -> str:
    """``Where: pages 1, 3 and 7.`` for all the ``places`` together, or an empty string."""
    pages = sorted({page for p in places if p is not None for page in p.pages})
    if not pages:
        return ""
    more = any(p is None or p.more or p.elements for p in places)
    shown = [str(page) for page in pages[:SHOWN_PAGES]]
    left = len(pages) - len(shown)
    if left or more:
        shown.append("others" if more else f"{left} more")
    if len(shown) == 1:
        return f"Where: page {shown[0]}."
    # one page and "others" are several pages too
    return f"Where: pages {', '.join(shown[:-1])} and {shown[-1]}."


Find = Callable[[tuple[tuple[int, int], ...]], object]
"""Runs ``WherePass`` for these elements and returns its data."""


def locate(found: Mapping[str, Places], find: Find) -> dict[str, Places]:
    """``found`` with pages instead of elements. If the file cannot be read, without them."""
    elements = asked(found)
    known: object = {}
    if elements:
        try:
            known = find(elements)
        except Exception:  # too slow, too big, stopped: the reports just say less
            known = {}
    return resolved(found, known if isinstance(known, dict) else {})  # pyright: ignore[reportUnknownArgumentType]

"""Marked content that is already in the page, read before anything is planned.

See docs/decisions/0007-basic-tagging.md. A page that holds a marked-content sequence with an MCID
or optional content (``/OC``), or one that is not balanced, is refused. Whether new sequences
nest with the existing ones, q/Q and BT/ET is checked when they are written (``_tagwrite``).
The sequences left are of two kinds:

- ``/Artifact``: kept as they are. What they paint is left out of the plan, and no new sequence
  with an MCID may hold or cross one.
- every other one (``/Span``, ``/P``, ``/Layer``, ``/PlacedPDF``...): a *container* when its tag is
  not a structure type and it has no ``/ActualText``, ``/Alt``, ``/E`` or ``/Lang``. New sequences
  may sit inside it. Any other one is *strict*: it must end up whole inside one new sequence
  (text of one block), or the page is refused.

Nothing is changed here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pikepdf

from pdfremedy.fixes._util import get, is_dict

MARK_MCID = "content already has marked-content IDs (MCID)"
MARK_OC = "content has optional content (OC)"
MARK_UNBALANCED = "existing marked content is not balanced"
MARK_PROPS = "existing marked content has properties that cannot be read"

_OPEN = frozenset({"BDC", "BMC"})
_MEANING = ("/ActualText", "/Alt", "/E", "/Lang")
_STRUCTURE = frozenset(
    {
        "/Span",
        "/P",
        "/H",
        "/H1",
        "/H2",
        "/H3",
        "/H4",
        "/H5",
        "/H6",
        "/L",
        "/LI",
        "/Lbl",
        "/LBody",
        "/Table",
        "/TR",
        "/TH",
        "/TD",
        "/THead",
        "/TBody",
        "/TFoot",
        "/Caption",
        "/Figure",
        "/Formula",
        "/Form",
        "/Link",
        "/Note",
        "/Reference",
        "/Quote",
        "/BlockQuote",
        "/Code",
        "/Document",
        "/Part",
        "/Art",
        "/Sect",
        "/Div",
        "/TOC",
        "/TOCI",
        "/Index",
        "/BibEntry",
        "/Annot",
        "/Ruby",
        "/RB",
        "/RT",
        "/RP",
        "/Warichu",
        "/WT",
        "/WP",
        "/NonStruct",
        "/Private",
        "/Artifact",
    }
)


@dataclass(frozen=True)
class Existing:
    """The marked content the page already has, as inclusive instruction ranges."""

    art: tuple[tuple[int, int], ...] = ()
    """``/Artifact`` sequences, outermost first."""
    strict: tuple[tuple[int, int], ...] = ()
    """Sequences that must end up whole inside one new sequence."""
    inside_art: frozenset[int] = field(default_factory=lambda: frozenset[int]())
    """Every instruction index inside an artifact sequence (its BDC and EMC included)."""

    def in_art(self, start: int, end: int) -> bool:
        return start in self.inside_art or end in self.inside_art


def _props(operand: Any, resources: Any) -> Any:
    if isinstance(operand, pikepdf.Name):
        return get(get(resources, "/Properties"), str(operand))
    return operand


def read_marks(instructions: list[Any], resources: Any) -> Existing | str:
    """The sequences of the page, or the reason the page cannot take new ones."""
    try:
        return _read(instructions, resources)
    except UnicodeDecodeError:  # a name that is not UTF-8
        return MARK_PROPS


def _read(instructions: list[Any], resources: Any) -> Existing | str:
    stack: list[tuple[int, str, bool]] = []  # start, tag, strict
    art: list[tuple[int, int]] = []
    strict: list[tuple[int, int]] = []
    for i, instr in enumerate(instructions):
        if isinstance(instr, pikepdf.ContentStreamInlineImage):
            continue
        op = str(instr.operator)
        if op in _OPEN:
            ops = list(instr.operands)
            tag = str(ops[0]) if ops and isinstance(ops[0], pikepdf.Name) else ""
            if tag == "/OC":
                return MARK_OC
            plain = True
            if op == "BDC":
                props = _props(ops[1], resources) if len(ops) == 2 else None
                if len(ops) == 2 and isinstance(ops[1], pikepdf.Name) and props is None:
                    return MARK_PROPS
                if props is not None:
                    if not is_dict(props):
                        return MARK_PROPS
                    if get(props, "/MCID") is not None:
                        return MARK_MCID
                    if get(props, "/Type") in (pikepdf.Name.OCG, pikepdf.Name.OCMD):
                        return MARK_OC
                    plain = not any(get(props, k) is not None for k in _MEANING)
            container = tag not in _STRUCTURE and plain
            stack.append((i, tag, not container))
        elif op == "EMC":
            if not stack:
                return MARK_UNBALANCED
            start, tag, is_strict = stack.pop()
            if tag == "/Artifact":
                art.append((start, i))
            elif is_strict:
                strict.append((start, i))
    if stack:
        return MARK_UNBALANCED
    art.sort()
    # an artifact found inside a longer one is dropped: only the outermost count
    outer = [a for a in art if not any(o != a and o[0] <= a[0] and a[1] <= o[1] for o in art)]
    inside = frozenset(i for a, b in outer for i in range(a, b + 1))
    kept = sorted(r for r in strict if r[0] not in inside)
    return Existing(tuple(outer), tuple(kept), inside)

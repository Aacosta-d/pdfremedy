"""Move the description a form widget carries to where a screen reader looks for it."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

import pikepdf

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._fields import (
    Elements,
    Field,
    field_type,
    find_fields,
    is_named,
    readable,
)
from pdfremedy.fixes._util import get
from pdfremedy.fixes.lang import existing_lang

NO_DESCRIPTION = "{n} form field(s) have no description."
_DIFFERENT = (
    "{n} form field(s) have no description: their widgets carry different texts, so none of "
    "them names the field."
)
_NO_LANG = (
    "{n} form field(s) have no description: the document has no language, so their text was "
    "not moved to the field (use --lang or the lang pass)."
)
_COPIED = "Named {n} form field(s) with the description of their widget."
_ALT = "Described {n} button(s) of a group in the structure tree."
# texts that say what one button answers, never what the group asks
_ANSWERS = frozenset(
    {"yes", "no", "y", "n", "true", "false", "on", "off"}
    | {"n/a", "na", "not applicable", "none", "other", "maybe"}
)


@dataclass(frozen=True)
class Plan:
    """What the pass can do for one field without a person."""

    copy: Any = None
    """The /TU to put on the field."""
    alts: tuple[tuple[Any, Any], ...] = ()
    """(Form element, /Alt for it), one per widget of a group."""
    why: str = NO_DESCRIPTION


def _is_group(item: Field) -> bool:
    """Several visible radio buttons or check boxes: one text of theirs may be one answer."""
    return len(item.counted) > 1 and field_type(item.holder) in ("radio", "checkbox")


def _names_group(item: Field, found: dict[str, Any]) -> bool:
    """True if every visible button says the same, and it is more than an answer."""
    every = all(readable(get(w.annot, "/TU")) is not None for w in item.counted)
    return every and next(iter(found)).strip(" .:?").casefold() not in _ANSWERS


def plan(item: Field, elements: Elements) -> Plan:
    texts = [(w, get(w.annot, "/TU")) for w in item.widgets]
    found = {str(t).strip(): t for _, t in texts if readable(t) is not None}
    if len(found) == 1:
        if _is_group(item) and not _names_group(item, found):
            return Plan()
        return Plan(copy=next(iter(found.values())))
    if not found:
        return Plan()
    alts: list[tuple[Any, Any]] = []
    for widget in item.counted:
        if elements.alt(widget) is not None:
            continue
        text = get(widget.annot, "/TU")
        elem = elements.own_form(widget)
        if readable(text) is None or elem is None or get(elem, "/Alt") is not None:
            return Plan(why=_DIFFERENT)
        alts.append((elem, text))
    return Plan(alts=tuple(alts))


class FieldNamesPass:
    """Give form fields the name their widgets already carry (7.18.1-3).

    A screen reader takes the name of a field from the /TU of the field, not from the /TU of a
    widget that is only one of its kids. If the widgets that have a text agree, it is copied to
    the field; the widgets keep theirs. For several radio buttons or check boxes of one field,
    every visible one must have that text, and it must not be an answer such as "Yes". A group
    whose buttons have different texts gets each text as the /Alt of the ``Form`` element of its
    button, only when every button can. Nothing is written without a document language, and no
    text is ever made up.
    """

    name: ClassVar[str] = "field-names"
    rules: ClassVar[tuple[str, ...]] = ("7.18.1-3",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        fields = find_fields(pdf)
        if not fields:
            return PassResult()
        elements = Elements(pdf)
        lang = existing_lang(pdf) is not None
        copied: dict[int, int] = {}
        described: dict[int, int] = {}
        held: dict[tuple[int, str], int] = {}
        for item in fields:
            counted = item.counted
            if not counted or is_named(item, elements):
                continue
            page = counted[0].page + 1
            found = plan(item, elements)
            if found.copy is None and not found.alts:
                why = found.why
            elif not lang:
                why = _NO_LANG
            else:
                if found.copy is not None:
                    item.holder["/TU"] = found.copy
                    copied[page] = copied.get(page, 0) + 1
                for elem, text in found.alts:
                    elem["/Alt"] = text
                    described[page] = described.get(page, 0) + 1
                continue
            held[(page, why)] = held.get((page, why), 0) + 1
        changes = [Note(_COPIED.format(n=n), page) for page, n in sorted(copied.items())]
        changes += [Note(_ALT.format(n=n), page) for page, n in sorted(described.items())]
        pending = tuple(Note(why.format(n=n), page) for (page, why), n in sorted(held.items()))
        return PassResult(tuple(changes), pending)

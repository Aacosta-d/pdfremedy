"""Compare the failed veraPDF rules of a file before and after a fix.

Rules are maps from rule id (``<clause>-<test>``) to the number of failed checks.
"""

from __future__ import annotations

# Rules that veraPDF cannot evaluate until another rule is fixed. Fixing the masking rule makes
# the masked one fail for the first time, though the document did not get worse. Each pair needs
# a written reason; add a pair only with one.
UNMASKED_BY: dict[str, tuple[str, str]] = {
    "5-1": (
        "7.1-8",
        "The PDF/UA identification is read from the XMP metadata. With no metadata stream the "
        "file fails 7.1-8 and veraPDF has nothing to test for 5-1.",
    ),
    "7.1-9": (
        "7.1-8",
        "dc:title is read from the XMP metadata. With no metadata stream the file fails 7.1-8 "
        "and veraPDF has nothing to test for 7.1-9.",
    ),
    "7.3-1": (
        "7.1-3",
        "A Figure without alternative text can only exist once the content is in the structure "
        "tree. In an untagged file every drawing fails 7.1-3 and there is no Figure to test.",
    ),
}

# Rules that veraPDF counts once for each use inside real (tagged) content. When the masking
# rule goes to zero, the same defect is counted at every use, so the number can grow although
# nothing in the file changed. Only a rule that already failed before counts as unmasked here.
COUNTED_PER_USE: dict[str, tuple[str, str]] = {
    "7.21.7-1": (
        "7.1-3",
        "A font whose glyphs have no Unicode value is checked at each use in tagged content; "
        "untagged text was checked once.",
    ),
    "7.21.8-1": (
        "7.1-3",
        "A .notdef glyph is checked at each use in tagged content; untagged text was checked once.",
    ),
}

# What a failed rule means for the person who has the file. Only what the rule says for sure:
# most need the program the document was made with, or a PDF editor.
_TABLE_ROWS = "A table has rows with different numbers of columns. Correct it in the original."
_HEADINGS = "The heading levels do not follow the order the standard asks for."
PLAIN: dict[str, str] = {
    "6.2-1": "The document is not marked as tagged.",
    "7.1-1": "Some content is marked as decoration inside content that is read aloud.",
    "7.1-2": "Some content that should be read aloud is inside content marked as decoration.",
    "7.1-3": "Some content is not tagged, so a screen reader can miss it.",
    "7.1-5": "The document uses tag names of its own without saying what they mean.",
    "7.1-8": "The document has no metadata.",
    "7.1-9": "The document has no title.",
    "7.1-10": "The document does not ask readers to show its title in the window.",
    "7.1-11": "The document has no tags, so a screen reader cannot follow its structure.",
    "7.2-33": "The language of the document's metadata is not known.",
    "7.2-34": "The language of some text is not known.",
    "7.2-42": _TABLE_ROWS,
    "7.2-43": _TABLE_ROWS,
    "7.3-1": "A picture has no description.",
    "7.4.2-1": _HEADINGS,
    "7.4.4-1": _HEADINGS,
    "7.4.4-2": _HEADINGS,
    "7.4.4-3": _HEADINGS,
    "7.5-1": "A table has header cells that do not say if they belong to a row or a column.",
    "7.9-1": "A footnote has no identifier.",
    "7.18.1-2": "A comment or other annotation has no description.",
    "7.18.1-3": "A form field has no description, so a screen reader cannot say what to type.",
    "7.18.3-1": "The Tab key does not follow the reading order on some pages.",
    "7.18.4-1": "A form field is not tagged as one.",
    "7.18.4-2": "A form field is tagged in a way the standard does not allow.",
    "7.18.5-1": "A link is not tagged as one.",
    "7.18.5-2": "A link has no description.",
    "7.21.4.1-1": "A font is not embedded. Export the PDF again with its fonts embedded.",
    "7.21.7-1": "Some characters cannot be turned into text, so they cannot be read aloud.",
}
IDENTIFIER = "5-1"
"""The identifier is only written when nothing else fails, so it is not a problem of its own."""


def explain(after: dict[str, int], descriptions: dict[str, str]) -> list[str]:
    """One sentence per kind of problem left: ours, or veraPDF's when we have none."""
    said = [
        PLAIN.get(rule) or f"{descriptions.get(rule, 'A rule of the standard fails')} ({rule})"
        for rule in sorted(after)
        if rule != IDENTIFIER
    ]
    if not said and IDENTIFIER in after:
        return ["Only the PDF/UA mark is missing. It is added when nothing is left to check."]
    return list(dict.fromkeys(said))


def unmasked_rules(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """Rules that fail only now, or more often, because their masking rule failed before and
    passes after."""
    newly = {
        rule
        for rule, (masker, _reason) in UNMASKED_BY.items()
        if before.get(rule, 0) == 0
        and after.get(rule, 0) > 0
        and before.get(masker, 0) > 0
        and after.get(masker, 0) == 0
    }
    counted = {
        rule
        for rule, (masker, _reason) in COUNTED_PER_USE.items()
        if 0 < before.get(rule, 0) < after.get(rule, 0)
        and before.get(masker, 0) > 0
        and after.get(masker, 0) == 0
    }
    return sorted(newly | counted)


def increased_rules(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """Rules whose failed checks went up, including rules that newly fail.

    Rules that were only unmasked are not included: see ``unmasked_rules``.
    """
    unmasked = set(unmasked_rules(before, after))
    return sorted(r for r, n in after.items() if n > before.get(r, 0) and r not in unmasked)

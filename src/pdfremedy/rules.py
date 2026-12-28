"""Compare the failed veraPDF rules of a file before and after a fix.

Rules are maps from rule id (``<clause>-<test>``) to the number of failed checks.
"""

from __future__ import annotations

from collections.abc import Mapping

from pdfremedy import where
from pdfremedy.where import Places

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

# What a failed rule means for the person who has the file, from the wording of veraPDF's
# PDF/UA-1 profile, and what the person can do about it. Only what is certain: most need the
# program the document was made with, or a PDF editor.
_TABLE_ROWS = (
    "A table has rows with different numbers of columns. Correct the table in the original "
    "or in a PDF tag editor."
)
_TABLE = "Correct the table in the original or in a PDF tag editor."
_LIST = "Make the list with the list buttons of the original program, then export again."
_HEADING_FIX = "In the original, use heading styles in order without skipping a level."
_HEADINGS = f"The heading levels are not in the order the standard asks for. {_HEADING_FIX}"
_MIXED_HEADINGS = f"The document mixes two kinds of heading tags. {_HEADING_FIX}"
_EXPORT_TAGS = "Export it again with tags turned on."
PLAIN: dict[str, str] = {
    "6.2-1": f"The document is not marked as tagged. {_EXPORT_TAGS}",
    "7.1-1": (
        "Some content is marked as decoration inside content that is read aloud. Correct it "
        "in a PDF tag editor or export the original again."
    ),
    "7.1-2": (
        "Some content that should be read aloud is inside content marked as decoration. "
        "Correct it in a PDF tag editor or export the original again."
    ),
    "7.1-3": (
        "Some content is not tagged, so a screen reader can miss it. Tag it in a PDF tag "
        "editor or export the original again with tags turned on."
    ),
    "7.1-5": (
        "The document uses tag names of its own without saying what they mean. Map them to "
        "standard tags in a PDF tag editor."
    ),
    "7.1-8": (
        "The document has no metadata. It is added when the document gets a title and a language."
    ),
    "7.1-9": "The document has no title. Give it one.",
    "7.1-10": (
        "The document does not ask readers to show its title in the window. This is set when "
        "the document gets a title."
    ),
    "7.1-11": f"The document has no tags, so a screen reader cannot follow it. {_EXPORT_TAGS}",
    "7.1-12": (
        "Part of the tag structure is broken: a tag does not say which tag it is inside. "
        "Export the original again or rebuild the tags in a PDF tag editor."
    ),
    "7.2-4": f"A table row is not inside a table. {_TABLE}",
    "7.2-10": f"A table row holds something that is not a table cell. {_TABLE}",
    "7.2-15": "Two table cells cover the same space. Check the merged cells in the original.",
    "7.2-18": f"The text of a list item is not inside a list item. {_LIST}",
    "7.2-19": f"A list holds something that is not a list item. {_LIST}",
    "7.2-20": f"A list item holds something other than its bullet or number and its text. {_LIST}",
    "7.2-33": "The language of the document's metadata is not known. Set the document language.",
    "7.2-34": "The language of some text is not known. Set the document language.",
    "7.2-41": f"A table has columns with different numbers of rows. {_TABLE}",
    "7.2-42": _TABLE_ROWS,
    "7.2-43": _TABLE_ROWS,
    "7.3-1": "A picture has no description. Describe it, or say that it is decoration.",
    "7.4.2-1": _HEADINGS,
    "7.4.4-1": "A section has more than one heading without a level. Give each heading its level "
    "in the original, then export it again.",
    "7.4.4-2": _MIXED_HEADINGS,
    "7.4.4-3": _MIXED_HEADINGS,
    "7.5-1": (
        "A table has header cells that do not say if they belong to a row or a column. Set "
        "this in a PDF tag editor."
    ),
    "7.9-1": "A footnote has no identifier. Add one in a PDF tag editor.",
    "7.10-2": (
        "A layer setting switches layers on and off by itself, which the standard does not "
        "allow. Export the original again without layers."
    ),
    "7.18.1-1": (
        "A comment or other annotation is not tagged as one. Delete it if it is not needed, "
        "or tag it in a PDF tag editor."
    ),
    "7.18.1-2": "A comment or other annotation has no description. Add one in a PDF editor.",
    "7.18.1-3": (
        "A form field has no description, so a screen reader cannot say what to type. Add a "
        "tooltip to the field in a PDF form editor."
    ),
    "7.18.3-1": (
        "The Tab key does not follow the reading order on some pages. Set the tab order of "
        "those pages in a PDF editor."
    ),
    "7.18.4-1": "A form field is not tagged as one. Tag it in a PDF tag editor.",
    "7.18.4-2": (
        "A form field is tagged in a way the standard does not allow. Tag it again in a PDF "
        "tag editor."
    ),
    "7.18.5-1": "A link is not tagged as one. Tag it in a PDF tag editor.",
    "7.18.5-2": "A link has no description. Add one in a PDF editor.",
    "7.21.3.2-1": (
        "An embedded font does not say which shape to draw for each character. This has to be "
        "corrected where the PDF was made."
    ),
    "7.21.4.1-1": "A font is not embedded. Export the PDF again with its fonts embedded.",
    "7.21.5-1": (
        "The character widths listed for a font do not match the font itself. This has to be "
        "corrected where the PDF was made."
    ),
    "7.21.6-3": (
        "A symbol font is set up in a way the standard does not allow. This has to be "
        "corrected where the PDF was made."
    ),
    "7.21.7-1": (
        "Some characters cannot be turned into text, so they cannot be read aloud. This has "
        "to be corrected where the PDF was made."
    ),
    "7.21.7-2": (
        "A font gives some characters a text value that stands for nothing, so they cannot be "
        "read aloud. This has to be corrected where the PDF was made."
    ),
    "7.21.8-1": (
        "Some text uses a character that its font does not have. Change the font in the "
        "original and export again."
    ),
}
IDENTIFIER = "5-1"
"""The identifier is only written when nothing else fails, so it is not a problem of its own."""


def explain(
    after: Mapping[str, int],
    descriptions: Mapping[str, str],
    places: Mapping[str, Places] | None = None,
) -> list[str]:
    """What to say about each kind of problem left: our words, or veraPDF's when we have none,
    and the pages it is on."""
    said: dict[str, list[Places | None]] = {}  # two rules can have the same words
    for rule in sorted(after):
        if rule != IDENTIFIER:
            text = PLAIN.get(rule)
            if text is None:
                text = f"{descriptions.get(rule, 'A rule of the standard fails')} ({rule})"
            said.setdefault(text, []).append((places or {}).get(rule))
    if not said and IDENTIFIER in after:
        return ["Only the PDF/UA mark is missing. It is added when nothing is left to check."]
    return [f"{text} {where.sentence(found)}".rstrip() for text, found in said.items()]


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

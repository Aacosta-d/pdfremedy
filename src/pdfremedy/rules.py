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

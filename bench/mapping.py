"""Phase 0 mapping from veraPDF UA-1 rules to remediation groups.

Ported from the Phase 0 analysis. Keys are (clause, test number). Groups:
  A   deterministic fix, no judgment needed
  AF  font-program rule; deterministic only optimistically
  B   needs structure work (tagging)
  C   needs a human (alt text, descriptions)
"""

from __future__ import annotations

# (clause, test) -> (group, note)
MAPPING: dict[tuple[str, int], tuple[str, str]] = {
    ("5", 1): ("A", "PDF/UA identifier in XMP (pdfuaid:part)"),
    ("7.1", 8): ("A", "Catalog has no /Metadata (XMP) stream"),
    ("7.1", 9): ("A", "dc:title in XMP"),
    ("7.1", 10): ("A", "ViewerPreferences/DisplayDocTitle true"),
    ("6.2", 1): ("A", "MarkInfo/Marked true"),
    ("7.2", 33): ("A", "Document /Lang"),
    ("7.2", 34): ("A", "Page text language: resolved by document /Lang"),
    ("7.2", 2): ("A", "Outline entry language: resolved by /Lang"),
    ("7.2", 30): ("A", "ActualText span language: resolved by /Lang"),
    ("7.2", 22): ("A", "Alt language: resolved by /Lang"),
    ("7.2", 25): ("A", "Form field TU language: resolved by /Lang"),
    ("7.2", 21): ("A", "ActualText language: resolved by /Lang"),
    ("7.18.3", 1): ("A", "/Tabs /S on pages with annotations"),
    ("7.10", 1): ("A", "Optional content configuration (/Name, etc.)"),
    ("7.10", 2): ("A", "/AS key in optional content configuration"),
    ("7.21.4.2", 2): ("A", "Incomplete CIDSet"),
    ("7.21.3.2", 1): ("A", "CIDToGIDMap on embedded CIDFontType2"),
    ("7.21.6", 3): ("A", "Encoding on symbolic TrueType"),
    ("7.21.7", 2): ("A", "Invalid ToUnicode values"),
    ("7.21.7", 1): ("AF", "ToUnicode missing"),
    ("7.21.5", 1): ("AF", "Inconsistent glyph widths"),
    ("7.21.4.1", 1): ("AF", "Font not embedded"),
    ("7.21.8", 1): ("B", "Reference to .notdef glyph"),
    ("7.1", 11): ("B", "No StructTreeRoot (untagged document)"),
    ("7.1", 3): ("B", "Content neither tagged nor artifact"),
    ("7.1", 1): ("B", "Artifact inside tagged content"),
    ("7.1", 2): ("B", "Tagged content inside artifact"),
    ("7.1", 5): ("B", "Non-standard structure type without RoleMap"),
    ("7.1", 12): ("B", "Structure element without /P"),
    ("7.2", 42): ("B", "Table rows with different column counts"),
    ("7.2", 43): ("B", "Table rows with different column counts"),
    ("7.2", 41): ("B", "Table columns with different row counts"),
    ("7.2", 15): ("B", "Intersecting table cells"),
    ("7.2", 10): ("B", "TR only with TH/TD"),
    ("7.2", 4): ("B", "TR outside Table/THead/TBody/TFoot"),
    ("7.2", 20): ("B", "LI only with Lbl and LBody"),
    ("7.2", 19): ("B", "L only with L, LI and Caption"),
    ("7.2", 18): ("B", "LBody inside LI"),
    ("7.5", 1): ("B", "TH cells / table headers"),
    ("7.4.2", 1): ("B", "Heading hierarchy H1-H6"),
    ("7.4.4", 1): ("B", "Single H per node"),
    ("7.4.4", 2): ("B", "Mixed strong and weak structure"),
    ("7.4.4", 3): ("B", "Mixed strong and weak structure"),
    ("7.9", 1): ("B", "Note without ID"),
    ("7.18.5", 1): ("B", "Links not tagged as Link"),
    ("7.18.1", 1): ("B", "Annotation not nested in Annot tag"),
    ("7.18.4", 1): ("B", "Widget outside Form tag"),
    ("7.18.4", 2): ("B", "Form with invalid children"),
    ("7.3", 1): ("C", "Figure without alternate text"),
    ("7.18.5", 2): ("C", "Link without /Contents"),
    ("7.18.1", 2): ("C", "Annotation without /Contents"),
    ("7.18.1", 3): ("C", "Form field without TU / description"),
}


def group_of_rule(rule_id: str) -> str:
    """Return the group for a rule id like ``7.1-3``, or ``UNMAPPED``."""
    clause, _, test = rule_id.rpartition("-")
    try:
        return MAPPING.get((clause, int(test)), ("UNMAPPED", ""))[0]
    except ValueError:
        return "UNMAPPED"

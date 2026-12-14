"""Per-file regression detection and categorization (pure functions over result dicts)."""

from __future__ import annotations

from typing import Any

from bench.qpdfcheck import QpdfCheck
from bench.qpdfcheck import is_regression as qpdf_regression
from bench.structure import StructureCounts
from bench.structure import is_regression as structure_regression

KINDS = ["visual", "text", "structure", "qpdf", "rules"]
CATEGORIES = ["unchanged", "improved", "fixed", "regressed", "error", "unavailable"]


def new_rules(before: dict[str, int], after: dict[str, int]) -> list[str]:
    """Rules that fail after but did not fail before."""
    return sorted(set(after) - set(before))


def detect_regressions(f: dict[str, Any]) -> dict[str, Any]:
    """Compute regression flags from a per-file result with all comparator sections."""
    render = f["render"]
    text = f["text"]
    visual = (
        render["pages_differing"] > 0
        or render["pages_in"] != render["pages_out"]
        or render["size_mismatch_pages"] > 0
    )
    text_reg = any(
        text[k]["pages_differing"] > 0 or text[k]["pages_in"] != text[k]["pages_out"]
        for k in ("pdfminer", "pdftotext")
    )
    sb, sa = f["structure"]["before"], f["structure"]["after"]
    struct_reg = structure_regression(
        StructureCounts(sb["orphans"], sb["dangling"], sb["tagged"]),
        StructureCounts(sa["orphans"], sa["dangling"], sa["tagged"]),
    )
    qb, qa = f["qpdf"]["before"], f["qpdf"]["after"]
    qpdf_reg = qpdf_regression(
        QpdfCheck(qb["exit_code"], qb["status"], qb["warnings"]),
        QpdfCheck(qa["exit_code"], qa["status"], qa["warnings"]),
    )
    rules = new_rules(f["vera"]["before"]["rules"], f["vera"]["after"]["rules"])
    return {
        "visual": visual,
        "text": text_reg,
        "structure": struct_reg,
        "qpdf": qpdf_reg,
        "rules": rules,
    }


def has_regression(reg: dict[str, Any]) -> bool:
    return bool(reg["visual"] or reg["text"] or reg["structure"] or reg["qpdf"] or reg["rules"])


def categorize(f: dict[str, Any]) -> str:
    """Category of a fully evaluated file (not error/unavailable)."""
    if has_regression(f["regressions"]):
        return "regressed"
    before, after = f["vera"]["before"], f["vera"]["after"]
    if after["compliant"] and not before["compliant"]:
        return "fixed"
    if sum(after["rules"].values()) < sum(before["rules"].values()):
        return "improved"
    return "unchanged"

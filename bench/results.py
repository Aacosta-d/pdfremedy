"""Per-file regression detection and categorization (pure functions over result dicts)."""

from __future__ import annotations

from typing import Any

from bench.qpdfcheck import QpdfCheck
from bench.qpdfcheck import is_regression as qpdf_regression
from bench.structure import StructureCounts
from bench.structure import is_regression as structure_regression
from bench.structure import is_unreliable as structure_unreliable
from pdfremedy.rules import increased_rules, unmasked_rules

# Categories of files that were not compared: the checks did not run, or the file was refused.
NOT_EVALUATED = ("error", "unavailable", "rejected")
KINDS = ["visual", "text", "structure", "qpdf", "rules"]
CATEGORIES = ["unchanged", "improved", "fixed", "regressed", "rejected", "error", "unavailable"]


def _structure(d: dict[str, Any]) -> StructureCounts:
    return StructureCounts(
        d["orphans"],
        d["dangling"],
        d["tagged"],
        d.get("content_parse_errors", 0),
        d.get("depth_cap_hits", 0),
        d.get("broken_annot_refs", 0),
    )


def _pages(pages: list[int]) -> str:
    shown = ", ".join(f"p.{p}" for p in pages[:5])
    return shown + (f" and {len(pages) - 5} more" if len(pages) > 5 else "")


def unverified_reasons(f: dict[str, Any]) -> list[str]:
    """Reasons the comparison cannot be trusted. Any reason makes the file an ``error``.

    A tool that fails the same way on both sides would otherwise look like "no change".
    """
    why: list[str] = []
    render = f["render"]
    for side, name in (("in", "input"), ("out", "output")):
        pages = render[f"failed_pages_{side}"]
        if pages:
            why.append(f"render failed on {name} {_pages(pages)}")
        for ex in ("pdfminer", "pdftotext"):
            pages = f["text"][ex][f"error_pages_{side}"]
            if pages:
                why.append(f"{ex} failed on {name} {_pages(pages)}")
    for side, name in (("before", "input"), ("after", "output")):
        q = f["qpdf"][side]
        if q["status"] == "error":
            why.append(f"qpdf --check failed on {name} (exit {q['exit_code']})")
        if structure_unreliable(_structure(f["structure"][side])):
            why.append(f"structure counts unreliable on {name} (parse error or depth cap)")
    pc = f["page_counts"]
    for side, name in (("in", "input"), ("out", "output")):
        if pc[side]["poppler"] is None:
            why.append(f"poppler could not count pages of {name}")
        elif pc[side]["pikepdf"] != pc[side]["poppler"]:
            why.append(
                f"page count mismatch on {name}: pikepdf {pc[side]['pikepdf']}, "
                f"poppler {pc[side]['poppler']}"
            )
        for ex in ("pdfminer", "pdftotext"):
            t = f["text"][ex]
            # An extractor that failed holds one marker string, not a page list: already reported.
            if t[f"error_pages_{side}"]:
                continue
            if t[f"pages_{side}"] != pc[side]["pikepdf"]:
                why.append(
                    f"{ex} returned {t[f'pages_{side}']} pages, document has {pc[side]['pikepdf']}"
                )
    return why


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
    ) or bool(f.get("fonts_only", {}).get("pages_with_other_words"))
    struct_reg = structure_regression(
        _structure(f["structure"]["before"]), _structure(f["structure"]["after"])
    )
    qb, qa = f["qpdf"]["before"], f["qpdf"]["after"]
    qpdf_reg = qpdf_regression(
        QpdfCheck(qb["exit_code"], qb["status"], qb["warnings"], tuple(qb["messages"])),
        QpdfCheck(qa["exit_code"], qa["status"], qa["warnings"], tuple(qa["messages"])),
    )
    vb, va = f["vera"]["before"]["rules"], f["vera"]["after"]["rules"]
    rules = increased_rules(vb, va)
    return {
        "visual": visual,
        "text": text_reg,
        "structure": struct_reg,
        "qpdf": qpdf_reg,
        "rules": rules,
        "unmasked": unmasked_rules(vb, va),
    }


def has_regression(reg: dict[str, Any]) -> bool:
    """``unmasked`` is not a regression and is left out on purpose."""
    return bool(reg["visual"] or reg["text"] or reg["structure"] or reg["qpdf"] or reg["rules"])


def categorize(f: dict[str, Any]) -> str:
    """Category of a fully evaluated file: regressed, fixed, improved or unchanged."""
    if has_regression(f["regressions"]):
        return "regressed"
    before, after = f["vera"]["before"], f["vera"]["after"]
    if after["compliant"] and not before["compliant"]:
        return "fixed"
    unmasked = set(f["regressions"].get("unmasked", []))
    after_total = sum(n for rule, n in after["rules"].items() if rule not in unmasked)
    if after_total < sum(before["rules"].values()):
        return "improved"
    return "unchanged"


def finalize_file(
    f: dict[str, Any], vera_before: dict[str, Any], vera_after: dict[str, Any]
) -> dict[str, Any]:
    """Attach veraPDF results, then regressions and the category (``error`` if unverified)."""
    f["vera"] = {"before": vera_before, "after": vera_after}
    f["regressions"] = detect_regressions(f)
    reasons = unverified_reasons(f)
    if reasons:
        f["category"] = "error"
        f["error"] = "unverified: " + "; ".join(reasons)
    else:
        f["category"] = categorize(f)
    return f

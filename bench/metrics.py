"""Aggregate metrics (plan D9) over per-file results."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

from bench.mapping import group_of_rule
from bench.results import CATEGORIES, KINDS, NOT_EVALUATED


def group_counts(rule_sets: Iterable[Iterable[str]]) -> dict[str, int]:
    """Group-based counts, with the same semantics as the Phase 0 analysis.

    ``has_C`` is the number of PDFs that fail at least one group-C rule (needs a human).
    ``A_B_no_C_strict`` counts PDFs whose failures are all in groups A and B.
    """
    cnt: Counter[str] = Counter()
    n = 0
    for rules in rule_sets:
        n += 1
        groups = {group_of_rule(r) for r in rules}
        if not groups:
            cnt["pass"] += 1
            continue
        if groups <= {"A"}:
            cnt["only_A_strict"] += 1
        if groups <= {"A", "AF"}:
            cnt["only_A_incl_fonts"] += 1
        if groups <= {"A", "AF", "B"}:
            cnt["A_B_no_C_incl_fonts"] += 1
        if groups <= {"A", "B"}:
            cnt["A_B_no_C_strict"] += 1
        if "C" in groups:
            cnt["has_C"] += 1
        if "B" in groups:
            cnt["has_B"] += 1
        if "UNMAPPED" in groups:
            cnt["has_unmapped"] += 1
        if groups & {"A", "AF"}:
            cnt["has_A_or_AF"] += 1
    keys = [
        "pass",
        "only_A_strict",
        "only_A_incl_fonts",
        "A_B_no_C_strict",
        "A_B_no_C_incl_fonts",
        "has_A_or_AF",
        "has_B",
        "has_C",
        "has_unmapped",
    ]
    return {"n": n, **{k: cnt[k] for k in keys}}


def aggregate(
    files: dict[str, dict[str, Any]],
    manifest_total: int,
    unavailable: dict[str, str],
    quarantined: dict[str, str],
    wall_time_s: float,
) -> dict[str, Any]:
    """Aggregate over all files; ``files`` holds every processed file incl. errors."""
    cats: Counter[str] = Counter(f["category"] for f in files.values())
    cats["unavailable"] += len(unavailable)
    evaluated = {k: f for k, f in files.items() if f["category"] not in NOT_EVALUATED}
    n = len(evaluated)

    regressions: dict[str, int] = {k: 0 for k in KINDS}
    for f in evaluated.values():
        reg = f["regressions"]
        for k in KINDS:
            regressions[k] += int(bool(reg[k]))

    unmasked_files = 0
    unmasked_instances: Counter[str] = Counter()
    for f in evaluated.values():
        rules_unmasked = f["regressions"].get("unmasked", [])
        unmasked_files += int(bool(rules_unmasked))
        for rule in rules_unmasked:
            unmasked_instances[rule] += f["vera"]["after"]["rules"][rule]

    before = [f["vera"]["before"] for f in evaluated.values()]
    after = [f["vera"]["after"] for f in evaluated.values()]
    rules: dict[str, dict[str, int]] = {}
    for side, results in (("before", before), ("after", after)):
        for r in results:
            for rule, checks in r["rules"].items():
                row = rules.setdefault(
                    rule, {"checks_before": 0, "checks_after": 0, "pdfs_before": 0, "pdfs_after": 0}
                )
                row[f"checks_{side}"] += checks
                row[f"pdfs_{side}"] += 1

    input_cached = sum(1 for f in evaluated.values() if f.get("input_cached"))
    passes: dict[str, dict[str, int]] = {}
    for f in evaluated.values():
        for name, p in f.get("pipeline", {}).get("passes", {}).items():
            row = passes.setdefault(name, {"files_changed": 0, "files_pending": 0})
            row["files_changed"] += int(p["n_changes"] > 0)
            row["files_pending"] += int(p["n_pending"] > 0)

    pages = sum(f["pages"] for f in evaluated.values())
    worker_s = sum(f["times"]["total_s"] for f in evaluated.values())
    return {
        "denominators": {
            "manifest_total": manifest_total,
            "unavailable": len(unavailable),
            "quarantined": len(quarantined),
            "evaluated": n,
            "errors": cats["error"],
            "rejected": cats["rejected"],
        },
        "categories": {c: cats[c] for c in CATEGORIES},
        "regressions": regressions,
        "unmasked": {"files": unmasked_files, "rules": dict(sorted(unmasked_instances.items()))},
        "passes": passes,
        "input_cached_files": input_cached,
        "pass_ua1": {
            "before": sum(1 for r in before if r["compliant"]),
            "after": sum(1 for r in after if r["compliant"]),
            "of": n,
        },
        "groups": {
            "before": group_counts(r["rules"] for r in before),
            "after": group_counts(r["rules"] for r in after),
        },
        "failed_checks_total": {
            "before": sum(sum(r["rules"].values()) for r in before),
            "after": sum(sum(r["rules"].values()) for r in after),
        },
        "rules": dict(sorted(rules.items())),
        "pages_total": pages,
        "time": {
            "wall_s": round(wall_time_s, 2),
            "worker_total_s": round(worker_s, 2),
            "worker_s_per_page": round(worker_s / pages, 5) if pages else None,
            "worker_s_per_file_mean": round(worker_s / n, 3) if n else None,
            "step_totals_s": _step_totals(evaluated.values()),
        },
    }


def _step_totals(files: Iterable[dict[str, Any]]) -> dict[str, float]:
    tot: Counter[str] = Counter()
    for f in files:
        for k, v in f["times"]["steps"].items():
            tot[k] += v
    return {k: round(v, 2) for k, v in sorted(tot.items())}

"""Acceptance check: compare a bench run against the Phase 0 results."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.manifest import Entry
from bench.results import NOT_EVALUATED
from bench.verapdf import VeraResult, parse_report


def load_raw_ua1(raw_dir: Path) -> dict[str, VeraResult]:
    """Phase 0 veraPDF outputs keyed by file stem (the manifest id)."""
    out: dict[str, VeraResult] = {}
    for f in sorted(raw_dir.glob("*.json")):
        text = f.read_text(encoding="utf-8")
        if not text.strip():
            continue
        for name, res in parse_report(text).items():
            if isinstance(res, VeraResult):
                out[Path(name).stem] = res
    return out


def compare(
    result: dict[str, Any],
    entries: list[Entry],
    phase0_results: dict[str, Any],
    raw_ua1: dict[str, VeraResult],
) -> list[str]:
    """Return a list of mismatch descriptions (empty means everything agrees)."""
    mism: list[str] = []
    m = result["metrics"]
    before_groups = m["groups"]["before"]
    ev = m["denominators"]["evaluated"]
    ref = phase0_results["all"]
    if ev != ref["n"]:
        mism.append(f"evaluated files {ev} != Phase 0 n {ref['n']}")
    for key in ("pass_ua1", "has_C", "A_B_no_C_strict", "has_B", "has_A_or_AF", "only_A_strict"):
        mine = m["pass_ua1"]["before"] if key == "pass_ua1" else before_groups[key]
        if mine != ref[key]:
            mism.append(f"all.{key}: bench {mine} != Phase 0 {ref[key]}")

    mine_rules = m["rules"]
    ref_rules = {r["rule"]: r for r in phase0_results["all_rules"]}
    for rule in sorted(set(mine_rules) | set(ref_rules)):
        a = mine_rules.get(rule, {}).get("checks_before", 0)
        b = ref_rules.get(rule, {}).get("checks", 0)
        if a != b:
            mism.append(f"rule {rule} failed checks: bench {a} != Phase 0 {b}")
        pa = mine_rules.get(rule, {}).get("pdfs_before", 0)
        pb = ref_rules.get(rule, {}).get("pdfs", 0)
        if pa != pb:
            mism.append(f"rule {rule} PDFs failing: bench {pa} != Phase 0 {pb}")

    ids = {e.id for e in entries}
    for missing in sorted(ids - set(raw_ua1)):
        mism.append(f"file {missing}: no Phase 0 veraPDF result")
    for extra in sorted(set(raw_ua1) - ids):
        mism.append(f"file {extra}: in Phase 0 results but not in manifest")
    for eid, f in sorted(result["files"].items()):
        if eid not in raw_ua1:
            continue
        if f["category"] in NOT_EVALUATED:
            mism.append(f"file {eid}: category {f['category']}, cannot compare")
            continue
        mine = f["vera"]["before"]
        ref_f = raw_ua1[eid]
        if mine["compliant"] != ref_f.compliant:
            mism.append(f"file {eid}: compliant bench {mine['compliant']} != {ref_f.compliant}")
        if set(mine["rules"]) != set(ref_f.rules):
            diff = set(mine["rules"]) ^ set(ref_f.rules)
            mism.append(f"file {eid}: failed-rule sets differ on {sorted(diff)}")
        else:
            for rule, n in mine["rules"].items():
                if n != ref_f.rules[rule]:
                    mism.append(f"file {eid}: rule {rule} checks bench {n} != {ref_f.rules[rule]}")
    return mism


def run_compare(result_path: Path, manifest: list[Entry], phase0_dir: Path) -> list[str]:
    result = json.loads(result_path.read_text(encoding="utf-8"))
    phase0_results = json.loads((phase0_dir / "results.json").read_text(encoding="utf-8"))
    raw = load_raw_ua1(phase0_dir / "results_raw" / "ua1")
    return compare(result, manifest, phase0_results, raw)

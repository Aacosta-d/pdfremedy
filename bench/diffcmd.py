"""``bench diff A.json B.json``: markdown comparison of two runs."""

from __future__ import annotations

from typing import Any

from bench.results import KINDS


def _tp(r: dict[str, Any]) -> str:
    v = r["metrics"]["time"]["worker_s_per_page"]
    return "n/a" if v is None else f"{v:.4f}"


def diff_markdown(a: dict[str, Any], b: dict[str, Any]) -> str:
    ma, mb = a["metrics"], b["metrics"]
    out: list[str] = [f"# Bench diff: `{a['run_id']}` -> `{b['run_id']}`", ""]

    out += ["## Settings", ""]
    for key in ("passes", "dpi"):
        va, vb = a["settings"][key], b["settings"][key]
        out.append(f"- {key}: {va} -> {vb}" + ("" if va == vb else " (differs)"))
    same = a["manifest"]["sha256"] == b["manifest"]["sha256"]
    out.append(f"- manifest sha256: {'same' if same else 'differs'}")
    out.append("")

    out += ["## Summary", "", "| metric | A | B |", "|---|---|---|"]
    ea, eb = ma["denominators"]["evaluated"], mb["denominators"]["evaluated"]
    out.append(f"| evaluated files | {ea} | {eb} |")
    out.append(
        f"| pass UA-1 after | {ma['pass_ua1']['after']}/{ma['pass_ua1']['of']} "
        f"| {mb['pass_ua1']['after']}/{mb['pass_ua1']['of']} |"
    )
    out.append(
        f"| failed checks after | {ma['failed_checks_total']['after']} "
        f"| {mb['failed_checks_total']['after']} |"
    )
    out.append(f"| errors | {ma['denominators']['errors']} | {mb['denominators']['errors']} |")
    out.append(
        f"| rejected | {ma['denominators'].get('rejected', 0)} "
        f"| {mb['denominators'].get('rejected', 0)} |"
    )
    ua, ub = ma.get("unmasked", {}), mb.get("unmasked", {})
    out.append(f"| unmasked files | {ua.get('files', 0)} | {ub.get('files', 0)} |")
    for rule in sorted(set(ua.get("rules", {})) | set(ub.get("rules", {}))):
        out.append(
            f"| unmasked instances {rule} | {ua.get('rules', {}).get(rule, 0)} "
            f"| {ub.get('rules', {}).get(rule, 0)} |"
        )
    out.append("")

    out += ["## Regressions by kind (files)", "", "| kind | A | B |", "|---|---|---|"]
    for k in KINDS:
        out.append(f"| {k} | {ma['regressions'][k]} | {mb['regressions'][k]} |")
    out.append("")

    fa, fb = a["files"], b["files"]
    changed = [
        (k, fa[k]["category"], fb[k]["category"])
        for k in sorted(set(fa) & set(fb))
        if fa[k]["category"] != fb[k]["category"]
    ]
    out += [f"## Files that changed category ({len(changed)})", ""]
    if changed:
        out += ["| id | A | B |", "|---|---|---|"]
        out += [f"| {k} | {x} | {y} |" for k, x, y in changed]
    else:
        out.append("None.")
    only_a, only_b = sorted(set(fa) - set(fb)), sorted(set(fb) - set(fa))
    if only_a or only_b:
        out += ["", f"Files only in A: {len(only_a)}; only in B: {len(only_b)}."]
    out.append("")

    common = sorted(set(fa) & set(fb))
    rule_delta: dict[str, list[int]] = {}
    for k in common:
        ra = fa[k].get("vera", {}).get("after", {}).get("rules")
        rb = fb[k].get("vera", {}).get("after", {}).get("rules")
        if ra is None or rb is None:
            continue
        for rule in set(ra) | set(rb):
            d = rb.get(rule, 0) - ra.get(rule, 0)
            if d:
                row = rule_delta.setdefault(rule, [0, 0])
                row[0 if d > 0 else 1] += abs(d)
    out += ["## Failed-check instances after the fix, B vs A, per rule (common files)", ""]
    if rule_delta:
        out += ["| rule | added | removed |", "|---|---|---|"]
        out += [f"| {r} | {v[0]} | {v[1]} |" for r, v in sorted(rule_delta.items())]
    else:
        out.append("No changes.")
    out += ["", "## Time per page (worker seconds)", "", f"- A: {_tp(a)}", f"- B: {_tp(b)}", ""]
    out.append(f"- wall time: A {ma['time']['wall_s']}s, B {mb['time']['wall_s']}s")
    return "\n".join(out) + "\n"

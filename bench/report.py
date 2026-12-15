"""Human-readable summary of a results dict."""

from __future__ import annotations

from typing import Any


def _rate(num: int, den: int) -> str:
    return f"{num}/{den}" + (f" ({100 * num / den:.1f}%)" if den else "")


def summary(result: dict[str, Any]) -> str:
    m = result["metrics"]
    d = m["denominators"]
    ev = d["evaluated"]
    lines = [
        f"run {result['run_id']}  passes={','.join(result['settings']['passes']) or 'none'}  "
        f"dpi={result['settings']['dpi']}",
        f"files: {d['manifest_total']} in manifest, {d['evaluated']} evaluated, "
        f"{d['errors']} errors, {d.get('rejected', 0)} rejected, {d['unavailable']} unavailable, "
        f"{d['quarantined']} quarantined",
        "categories: " + ", ".join(f"{k}={v}" for k, v in m["categories"].items()),
        f"PDF/UA-1 pass before: {_rate(m['pass_ua1']['before'], ev)}",
        f"PDF/UA-1 pass after:  {_rate(m['pass_ua1']['after'], ev)}",
        f"failed checks total: {m['failed_checks_total']['before']} -> "
        f"{m['failed_checks_total']['after']}",
    ]
    for side in ("before", "after"):
        g = m["groups"][side]
        lines.append(
            f"  {side}: has_C (needs a human) {_rate(g['has_C'], ev)}, "
            f"A_B_no_C_strict {_rate(g['A_B_no_C_strict'], ev)}"
        )
    r = m["regressions"]
    lines.append(f"regressions (files, of {ev}): " + ", ".join(f"{k}={v}" for k, v in r.items()))
    um = m.get("unmasked", {"files": 0, "rules": {}})
    lines.append(
        f"unmasked (files): {um['files']}"
        + (
            ", instances " + ", ".join(f"{k}={v}" for k, v in um["rules"].items())
            if um["rules"]
            else ""
        )
        + "  (rules that fail only because the rule hiding them was fixed; not regressions)"
    )
    if result["settings"].get("input_cache"):
        lines.append(
            f"input cache: {m['input_cached_files']}/{ev} files reused a cached input side"
        )
    for name, row in m.get("passes", {}).items():
        lines.append(
            f"pass {name}: files changed {_rate(row['files_changed'], ev)}, "
            f"files with pending items {_rate(row['files_pending'], ev)}"
        )
    t = m["time"]
    lines.append(
        f"time: wall {t['wall_s']}s, worker total {t['worker_total_s']}s over "
        f"{m['pages_total']} pages ({t['worker_s_per_page']} s/page)"
    )
    steps = sorted(t["step_totals_s"].items(), key=lambda kv: -kv[1])[:5]
    lines.append("slowest steps (summed worker s): " + ", ".join(f"{k}={v}" for k, v in steps))
    for s in result["sanity"]:
        lines.append(f"SANITY FAILURE: {s}")
    errs = [(k, f["error"]) for k, f in result["files"].items() if f["category"] == "error"]
    for k, e in errs[:20]:
        lines.append(f"error {k}: {e[:200]}")
    return "\n".join(lines)

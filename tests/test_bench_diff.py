from __future__ import annotations

from typing import Any

from bench.diffcmd import diff_markdown
from bench.results import CATEGORIES, KINDS


def _result(run_id: str, files: dict[str, dict[str, Any]], regs: int = 0) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "settings": {"passes": [], "dpi": 72},
        "manifest": {"sha256": "x"},
        "metrics": {
            "denominators": {"evaluated": len(files), "errors": 0},
            "pass_ua1": {"after": 0, "of": len(files)},
            "failed_checks_total": {"after": 0},
            "regressions": {k: regs for k in KINDS},
            "categories": dict.fromkeys(CATEGORIES, 0),
            "time": {"worker_s_per_page": 0.25, "wall_s": 10},
        },
        "files": files,
    }


def _f(category: str, rules: dict[str, int]) -> dict[str, Any]:
    return {"category": category, "vera": {"after": {"rules": rules}}}


def test_diff_markdown_reports_changes() -> None:
    a = _result(
        "run-a", {"f1": _f("unchanged", {"5-1": 10, "7.1-3": 5}), "f2": _f("unchanged", {})}
    )
    b = _result(
        "run-b",
        {"f1": _f("improved", {"5-1": 4, "7.2-33": 2}), "f2": _f("unchanged", {})},
        regs=1,
    )
    md = diff_markdown(a, b)
    assert "`run-a` -> `run-b`" in md
    assert "| f1 | unchanged | improved |" in md
    assert "| f2 |" not in md
    assert "| 5-1 | 0 | 6 |" in md  # 6 removed
    assert "| 7.1-3 | 0 | 5 |" in md
    assert "| 7.2-33 | 2 | 0 |" in md  # 2 added
    assert "| visual | 0 | 1 |" in md
    assert "A: 0.2500" in md


def test_diff_of_identical_runs_shows_no_changes() -> None:
    r = _result("same", {"f1": _f("unchanged", {"5-1": 1})})
    md = diff_markdown(r, r)
    assert "None." in md
    assert "No changes." in md

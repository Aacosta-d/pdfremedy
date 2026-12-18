"""A rule that newly fails only because the rule masking it got fixed is not a regression."""

from __future__ import annotations

from typing import Any

from test_bench_metrics import _file

from bench.diffcmd import diff_markdown
from bench.metrics import aggregate
from bench.report import summary
from bench.results import detect_regressions, has_regression
from pdfremedy.rules import UNMASKED_BY


def test_table_entries_have_a_written_reason() -> None:
    assert set(UNMASKED_BY) == {"5-1", "7.1-9", "7.3-1"}
    for masker, reason in UNMASKED_BY.values():
        assert masker in ("7.1-8", "7.1-3")
        assert len(reason) > 20


def test_masked_rule_that_appears_after_the_masker_is_fixed_is_unmasked() -> None:
    f = _file({"7.1-8": 1}, {"5-1": 1, "7.1-9": 1})
    assert f["regressions"]["unmasked"] == ["5-1", "7.1-9"]
    assert f["regressions"]["rules"] == []
    assert not has_regression(f["regressions"])
    assert f["category"] == "improved"  # 7.1-8 gone, nothing else counted


def test_total_down_ignores_unmasked_instances() -> None:
    # the instances of the unmasked rule must not offset the fix
    f = _file({"7.1-8": 1}, {"5-1": 40})
    assert f["category"] == "improved"
    # the masker still fails here, so the new rule is a real regression, not an unmasked one
    g = _file({"7.1-8": 1, "7.2-33": 1}, {"7.1-8": 1, "7.2-33": 1, "5-1": 9})
    assert g["regressions"]["unmasked"] == []  # masker still fails: this is a regression
    assert g["regressions"]["rules"] == ["5-1"]
    assert g["category"] == "regressed"


def test_masker_still_failing_is_a_regression() -> None:
    f = _file({"7.1-8": 1}, {"7.1-8": 1, "5-1": 1})
    assert f["regressions"]["rules"] == ["5-1"]
    assert f["regressions"]["unmasked"] == []
    assert f["category"] == "regressed"


def test_masker_not_failing_before_is_a_regression() -> None:
    f = _file({}, {"5-1": 1})
    assert f["regressions"]["rules"] == ["5-1"]
    assert f["category"] == "regressed"


def test_rule_that_already_failed_and_grew_is_a_regression_even_if_masker_was_fixed() -> None:
    f = _file({"7.1-8": 1, "5-1": 1}, {"5-1": 2})
    assert f["regressions"]["rules"] == ["5-1"]
    assert f["regressions"]["unmasked"] == []


def test_unmasked_with_a_real_regression_elsewhere_still_regresses() -> None:
    f = _file({"7.1-8": 1}, {"5-1": 1, "7.2-33": 1})
    assert f["regressions"]["unmasked"] == ["5-1"]
    assert f["regressions"]["rules"] == ["7.2-33"]
    assert f["category"] == "regressed"


def test_unmasked_other_rule_is_not_masked_by_the_table() -> None:
    f = _file({"7.1-8": 1}, {"7.2-33": 1})
    assert f["regressions"]["rules"] == ["7.2-33"]
    assert f["regressions"]["unmasked"] == []


def _run(files: dict[str, dict[str, Any]]) -> dict[str, Any]:
    m = aggregate(files, len(files), {}, {}, 1.0)
    return {
        "run_id": "r",
        "settings": {"passes": [], "dpi": 72},
        "manifest": {"sha256": "x", "entries": len(files)},
        "metrics": m,
        "sanity": [],
        "files": files,
    }


def test_metrics_summary_and_diff_show_unmasked_counts() -> None:
    files = {
        "a": _file({"7.1-8": 1}, {"5-1": 3, "7.1-9": 2}),
        "b": _file({"7.1-8": 1}, {"5-1": 1}),
        "c": _file({"5-1": 1}, {"5-1": 1}),
    }
    r = _run(files)
    assert r["metrics"]["unmasked"] == {"files": 2, "rules": {"5-1": 4, "7.1-9": 2}}
    assert all(v == 0 for v in r["metrics"]["regressions"].values())
    assert "unmasked (files): 2" in summary(r)
    assert "5-1=4" in summary(r)
    md = diff_markdown(_run({"a": _file({}, {})}), r)
    assert "| unmasked files | 0 | 2 |" in md


def test_detect_regressions_has_unmasked_key_even_when_empty() -> None:
    assert detect_regressions(_file({}, {}))["unmasked"] == []


def test_counted_per_use_needs_an_earlier_failure_and_a_cleared_masker() -> None:
    from pdfremedy.rules import increased_rules, unmasked_rules

    before = {"7.1-3": 900, "7.21.7-1": 1}
    after = {"7.21.7-1": 15}
    assert unmasked_rules(before, after) == ["7.21.7-1"]
    assert increased_rules(before, after) == []
    # never failed before: a new font failure is a regression
    assert increased_rules({"7.1-3": 900}, {"7.21.7-1": 3}) == ["7.21.7-1"]
    # the masking rule still fails: the growth is a regression
    assert increased_rules({"7.1-3": 900, "7.21.7-1": 1}, {"7.1-3": 5, "7.21.7-1": 4}) == [
        "7.21.7-1"
    ]

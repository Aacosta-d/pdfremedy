from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from bench.mapping import MAPPING, group_of_rule
from bench.metrics import aggregate, group_counts
from bench.results import CATEGORIES, KINDS, categorize, detect_regressions

RULES = [f"{c}-{t}" for (c, t) in MAPPING] + ["99-1"]


def test_group_of_rule() -> None:
    assert group_of_rule("5-1") == "A"
    assert group_of_rule("7.1-3") == "B"
    assert group_of_rule("7.3-1") == "C"
    assert group_of_rule("7.21.7-1") == "AF"
    assert group_of_rule("99-1") == "UNMAPPED"


def test_group_counts_semantics() -> None:
    sets = [
        [],  # pass
        ["5-1"],  # only A
        ["5-1", "7.21.7-1"],  # A + AF
        ["5-1", "7.1-3"],  # A + B
        ["7.1-3", "7.3-1"],  # B + C
        ["99-1"],  # unmapped
    ]
    g = group_counts(sets)
    assert g["n"] == 6
    assert g["pass"] == 1
    assert g["only_A_strict"] == 1
    assert g["only_A_incl_fonts"] == 2
    assert g["A_B_no_C_strict"] == 2  # "only A" and "A + B"; passing files are excluded
    assert g["A_B_no_C_incl_fonts"] == 3
    assert g["has_C"] == 1
    assert g["has_B"] == 2
    assert g["has_unmapped"] == 1
    assert g["has_A_or_AF"] == 3


def _file(before: dict[str, int], after: dict[str, int], **over: Any) -> dict[str, Any]:
    f: dict[str, Any] = {
        "pages": 2,
        "times": {"total_s": 1.0, "steps": {"render": 0.5}},
        "page_counts": {
            "in": {"pikepdf": 2, "poppler": 2},
            "out": {"pikepdf": 2, "poppler": 2},
        },
        "render": {
            "pages_differing": 0,
            "pages_in": 2,
            "pages_out": 2,
            "size_mismatch_pages": 0,
            "failed_pages_in": [],
            "failed_pages_out": [],
        },
        "text": {
            "pdfminer": {
                "pages_differing": 0,
                "pages_in": 2,
                "pages_out": 2,
                "error_pages_in": [],
                "error_pages_out": [],
            },
            "pdftotext": {
                "pages_differing": 0,
                "pages_in": 2,
                "pages_out": 2,
                "error_pages_in": [],
                "error_pages_out": [],
            },
        },
        "structure": {
            "before": {"orphans": 0, "dangling": 0, "tagged": False},
            "after": {"orphans": 0, "dangling": 0, "tagged": False},
        },
        "qpdf": {
            "before": {"exit_code": 0, "status": "ok", "warnings": 0, "messages": []},
            "after": {"exit_code": 0, "status": "ok", "warnings": 0, "messages": []},
        },
        "vera": {
            "before": {"compliant": not before, "rules": before},
            "after": {"compliant": not after, "rules": after},
        },
    }
    f.update(over)
    f["regressions"] = detect_regressions(f)
    f["category"] = categorize(f)
    return f


def test_categories() -> None:
    assert _file({"5-1": 1}, {"5-1": 1})["category"] == "unchanged"
    assert _file({"5-1": 3}, {"5-1": 1})["category"] == "improved"
    assert _file({"5-1": 1}, {})["category"] == "fixed"
    assert _file({"5-1": 1}, {"5-1": 1, "7.1-3": 2})["category"] == "regressed"


def test_each_regression_kind_flagged() -> None:
    base = _file({}, {})
    for key, mutate in {
        "visual": lambda f: f["render"].update(pages_differing=1),
        "text": lambda f: f["text"]["pdftotext"].update(pages_differing=1),
        "structure": lambda f: f["structure"]["after"].update(orphans=1),
        "qpdf": lambda f: f["qpdf"]["after"].update(status="error", exit_code=2),
        "rules": lambda f: f["vera"]["after"].update(rules={"5-1": 1}),
    }.items():
        f = {k: (v.copy() if isinstance(v, dict) else v) for k, v in base.items()}
        for k in ("render", "text", "structure", "qpdf", "vera"):
            f[k] = {kk: (vv.copy() if isinstance(vv, dict) else vv) for kk, vv in base[k].items()}
        if key == "text":
            f["text"]["pdftotext"] = base["text"]["pdftotext"].copy()
        mutate(f)
        reg = detect_regressions(f)
        assert reg[key], key
        assert categorize({**f, "regressions": reg}) == "regressed"


def test_page_count_change_is_visual_and_text_regression() -> None:
    f = _file({}, {})
    f["render"] = {**f["render"], "pages_out": 1}
    f["text"] = {k: {**v, "pages_out": 1} for k, v in f["text"].items()}
    reg = detect_regressions(f)
    assert reg["visual"]
    assert reg["text"]


rule_dicts = st.dictionaries(st.sampled_from(RULES), st.integers(1, 1000), max_size=6)


@given(st.lists(st.tuples(rule_dicts, rule_dicts), max_size=15), st.integers(0, 5))
def test_aggregate_invariants(
    pairs: list[tuple[dict[str, int], dict[str, int]]], n_unavail: int
) -> None:
    files = {f"id{i}": _file(b, a) for i, (b, a) in enumerate(pairs)}
    unavailable = {f"u{i}": "missing" for i in range(n_unavail)}
    m = aggregate(files, len(files) + n_unavail, unavailable, {}, 1.0)
    d = m["denominators"]
    assert d["evaluated"] == len(pairs)
    assert sum(m["categories"].values()) == len(pairs) + n_unavail
    assert set(m["categories"]) == set(CATEGORIES)
    assert m["pass_ua1"]["before"] == sum(1 for b, _ in pairs if not b)
    assert m["pass_ua1"]["after"] == sum(1 for _, a in pairs if not a)
    assert m["failed_checks_total"]["before"] == sum(sum(b.values()) for b, _ in pairs)
    assert set(m["regressions"]) == set(KINDS)
    for row in m["rules"].values():
        assert row["pdfs_before"] <= d["evaluated"]
        assert row["pdfs_after"] <= d["evaluated"]
    assert m["groups"]["before"]["n"] == d["evaluated"]
    assert m["groups"]["before"]["pass"] == m["pass_ua1"]["before"]

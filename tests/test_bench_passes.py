from __future__ import annotations

from pathlib import Path

import pytest

from bench import passes as passes_mod


def _fake(name: str) -> object:
    return object()


def test_all_returns_every_registered_name_in_registry_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        passes_mod, "REGISTRY", {"zeta": lambda: _fake("zeta"), "alpha": lambda: _fake("alpha")}
    )  # type: ignore[arg-type]
    assert passes_mod.parse_passes("all") == ["zeta", "alpha"]


def test_all_with_an_empty_registry_is_the_zero_pass_control() -> None:
    assert passes_mod.parse_passes("all") == list(passes_mod.REGISTRY)


def test_none_and_lists_still_work(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(passes_mod.REGISTRY, "a", lambda: _fake("a"))  # type: ignore[arg-type]
    assert passes_mod.parse_passes("none") == []
    assert passes_mod.parse_passes("a") == ["a"]
    with pytest.raises(ValueError):
        passes_mod.parse_passes("nope")


def test_labels_stay_short_enough_for_a_windows_path() -> None:
    label = passes_mod.passes_label
    assert label([]) == "none"
    assert label(passes_mod.parse_passes("all")) == "all"
    assert label(["lang", "title"]) == "lang+title"
    names = list(passes_mod.REGISTRY)
    assert len(label(names[1:])) <= passes_mod.MAX_LABEL
    assert label(names[1:]) != label(names[:-1])


def test_committed_results_have_short_names() -> None:
    results = Path(__file__).parent.parent / "bench" / "results"
    assert all(len(p.name) < 200 for p in results.iterdir())

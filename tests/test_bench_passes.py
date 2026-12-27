"""The names of bench results must fit in a path on Windows."""

from pathlib import Path

from bench.passes import MAX_LABEL, parse_passes, passes_label
from pdfremedy.fixes import REGISTRY


def test_labels_stay_short() -> None:
    assert passes_label([]) == "none"
    assert passes_label(parse_passes("all")) == "all"
    assert passes_label(["lang", "title"]) == "lang+title"
    most = list(REGISTRY)[:-1]
    assert len(passes_label(most)) <= MAX_LABEL
    assert passes_label(most) != passes_label(list(REGISTRY)[1:])


def test_committed_results_fit() -> None:
    results = Path(__file__).parent.parent / "bench" / "results"
    assert all(len(p.name) < 200 for p in results.iterdir())

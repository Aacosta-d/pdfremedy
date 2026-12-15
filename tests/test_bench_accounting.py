"""Per-pass counts: what changed and what is left for a person. Never the messages themselves."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from test_bench_metrics import _file

from bench import passes as passes_mod
from bench import report
from bench.fixtures.make import make_text_pdf
from bench.metrics import aggregate
from bench.worker import process
from pdfremedy.core.model import Note, PassResult

SECRET = "Quarterly salary of Jane Roe"


class _Counting:
    def __init__(self, name: str, changes: int, pending: int) -> None:
        self.name = name
        self._n = (changes, pending)

    def apply(self, pdf: pikepdf.Pdf, ctx: object = None) -> PassResult:
        del ctx
        if self._n[0]:
            pdf.docinfo["/Title"] = "changed"
        return PassResult(
            changes=tuple(Note(f"{SECRET} {i}", page=1) for i in range(self._n[0])),
            pending=tuple(Note(f"{SECRET} pending {i}") for i in range(self._n[1])),
        )


def _job(tmp: Path, src: Path, names: list[str]) -> dict[str, Any]:
    return {
        "id": "t",
        "input": str(src),
        "output": str(tmp / "out.pdf"),
        "passes": names,
        "dpi": 72,
        "diffs_dir": str(tmp / "diffs"),
        "scratch": str(tmp / "scratch"),
    }


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_worker_stores_counts_per_pass_and_no_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(passes_mod.REGISTRY, "two", lambda: _Counting("two", 2, 1))  # type: ignore[arg-type]
    monkeypatch.setitem(passes_mod.REGISTRY, "idle", lambda: _Counting("idle", 0, 3))  # type: ignore[arg-type]
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    res = process(_job(tmp_path, src, ["two", "idle"]))
    assert res["pipeline"] == {
        "changed": True,
        "passes": {
            "two": {"n_changes": 2, "n_pending": 1},
            "idle": {"n_changes": 0, "n_pending": 3},
        },
    }
    assert SECRET not in json.dumps(res)


def _with_pipeline(passes: dict[str, tuple[int, int]]) -> dict[str, Any]:
    f = _file({}, {})
    f["pipeline"] = {
        "changed": any(c for c, _ in passes.values()),
        "passes": {k: {"n_changes": c, "n_pending": p} for k, (c, p) in passes.items()},
    }
    return f


def test_metrics_count_files_changed_and_files_with_pending_per_pass() -> None:
    files = {
        "a": _with_pipeline({"x": (3, 0), "y": (0, 2)}),
        "b": _with_pipeline({"x": (1, 1), "y": (0, 0)}),
        "c": _with_pipeline({"x": (0, 0), "y": (0, 5)}),
        "old": _file({}, {}),  # a result without pipeline data is simply not counted
    }
    m = aggregate(files, 4, {}, {}, 1.0)
    assert m["passes"] == {
        "x": {"files_changed": 2, "files_pending": 1},
        "y": {"files_changed": 0, "files_pending": 2},
    }


def test_summary_prints_per_pass_counts() -> None:
    files = {"a": _with_pipeline({"x": (3, 1)})}
    r = {
        "run_id": "r",
        "settings": {"passes": ["x"], "dpi": 72},
        "manifest": {"sha256": "x", "entries": 1},
        "metrics": aggregate(files, 1, {}, {}, 1.0),
        "sanity": [],
        "files": files,
    }
    out = report.summary(r)
    assert "pass x: files changed 1/1 (100.0%), files with pending items 1/1 (100.0%)" in out

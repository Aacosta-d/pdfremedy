"""A file the pipeline refuses is its own category: counted, never an error, never evaluated."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from test_bench_metrics import _file

from bench import report, runner, worker
from bench.diffcmd import diff_markdown
from bench.fixtures.make import generate, make_text_pdf
from bench.metrics import aggregate
from bench.results import CATEGORIES
from pdfremedy.core.model import Rejected


def _rejected(reason: str = "signed") -> dict[str, Any]:
    return {
        "category": "rejected",
        "rejected": reason,
        "pages": 0,
        "times": {"total_s": 0.0, "steps": {}},
    }


def test_rejected_is_a_category() -> None:
    assert "rejected" in CATEGORIES


def test_worker_returns_the_reason_when_the_pipeline_rejects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_a: Any, **_k: Any) -> Any:
        raise Rejected("signed document")

    monkeypatch.setattr(worker, "run_pipeline", refuse)
    src = make_text_pdf(tmp_path / "in.pdf", ["x"])
    job = {
        "id": "t",
        "input": str(src),
        "output": str(tmp_path / "out.pdf"),
        "passes": [],
        "dpi": 72,
        "scratch": str(tmp_path / "s"),
    }
    assert worker.process(job) == {"id": "t", "rejected": "signed document"}


def test_metrics_count_rejected_in_denominators_but_do_not_evaluate_them() -> None:
    files = {"a": _file({"5-1": 1}, {"5-1": 1}), "r": _rejected()}
    m = aggregate(files, 2, {}, {}, 1.0)
    assert m["denominators"]["rejected"] == 1
    assert m["denominators"]["evaluated"] == 1
    assert m["denominators"]["errors"] == 0
    assert m["categories"]["rejected"] == 1
    assert sum(m["categories"].values()) == 2
    assert m["pass_ua1"]["of"] == 1
    assert m["pages_total"] == 2  # only the evaluated file's pages


def _result(files: dict[str, dict[str, Any]]) -> dict[str, Any]:
    return {
        "run_id": "r",
        "settings": {"passes": ["p"], "dpi": 72},
        "manifest": {"sha256": "x", "entries": len(files)},
        "metrics": aggregate(files, len(files), {}, {}, 1.0),
        "sanity": [],
        "files": files,
    }


def test_summary_and_diff_show_rejected() -> None:
    r = _result({"a": _file({}, {}), "r": _rejected("encrypted")})
    assert "1 rejected" in report.summary(r)
    assert "rejected=1" in report.summary(r)
    md = diff_markdown(_result({"a": _file({}, {}), "r": _file({}, {})}), r)
    assert "| rejected | 0 | 1 |" in md
    assert "| r | unchanged | rejected |" in md


def test_exit_code_ignores_rejected() -> None:
    r = _result({"a": _file({}, {}), "r": _rejected()})
    assert runner.exit_code(r) == 0


@pytest.mark.verapdf
@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_runner_puts_a_rejected_file_in_its_category(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entries = generate(tmp_path / "fx")[:3]
    from bench.manifest import write_manifest

    write_manifest(tmp_path / "fx" / "manifest.csv", entries)
    victim = entries[0].id
    real = runner.run_worker

    def fake(job: dict[str, Any], job_file: Path, timeout: float) -> dict[str, Any]:
        if job["id"] == victim:
            return {"id": victim, "rejected": "signed"}
        return real(job, job_file, timeout)

    monkeypatch.setattr(runner, "run_worker", fake)
    cfg = runner.RunConfig(
        jobs=2,
        out_dir=tmp_path / "results",
        manifest=tmp_path / "fx" / "manifest.csv",
        pdf_dir=tmp_path / "fx" / "pdfs",
        work_dir=tmp_path / "work",
        quarantine=tmp_path / "none.csv",
    )
    result, _ = runner.run_bench(cfg, log=lambda _m: None)
    f = result["files"][victim]
    assert (f["category"], f["rejected"]) == ("rejected", "signed")
    d = result["metrics"]["denominators"]
    assert (d["rejected"], d["evaluated"], d["errors"]) == (1, 2, 0)
    assert result["sanity"] == []
    assert runner.exit_code(result) == 0

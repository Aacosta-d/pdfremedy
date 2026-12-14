"""End-to-end bench run over generated fixtures (needs all external tools)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench import report, runner
from bench.fixtures.make import generate


@pytest.mark.verapdf
@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_zero_pass_run_over_fixtures(tmp_path: Path) -> None:
    entries = generate(tmp_path / "fx")
    cfg = runner.RunConfig(
        passes="none",
        jobs=2,
        out_dir=tmp_path / "results",
        manifest=tmp_path / "fx" / "manifest.csv",
        pdf_dir=tmp_path / "fx" / "pdfs",
        work_dir=tmp_path / "work",
        quarantine=tmp_path / "none.csv",
    )
    result, path = runner.run_bench(cfg, log=lambda _m: None)
    assert runner.exit_code(result) == 0, report.summary(result)
    m = result["metrics"]
    assert m["denominators"]["evaluated"] == len(entries)
    assert m["categories"]["unchanged"] == len(entries)
    assert all(v == 0 for v in m["regressions"].values())
    assert result["schema_version"] == 1
    for f in result["files"].values():
        assert f["bytes_identical"]
        assert f["render"]["pages_compared"] == f["pages"] > 0
        assert len(f["render"]["in_sha256"]) == f["pages"]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["manifest"]["entries"] == len(entries)
    # the orphan / dangling fixtures are counted before and after, equally
    by_path = {e.path: e.id for e in entries}
    orphan = result["files"][by_path["tagged-orphan.pdf"]]["structure"]
    assert orphan["before"]["orphans"] == orphan["after"]["orphans"] == 1


def test_unknown_pass_is_rejected(tmp_path: Path) -> None:
    cfg = runner.RunConfig(passes="does-not-exist", out_dir=tmp_path)
    with pytest.raises(ValueError):
        runner.run_bench(cfg, log=lambda _m: None)

"""The runner side of the input cache: when it is on, and that a run reports it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from bench import cli, report, runner
from bench import passes as passes_mod
from bench.fixtures.make import generate
from bench.manifest import write_manifest
from bench.worker import process
from pdfremedy.core.model import PassResult

pytestmark = [pytest.mark.verapdf, pytest.mark.needs_pdftoppm, pytest.mark.needs_qpdf]


class _Idle:
    name = "idle"

    def apply(self, pdf: object, ctx: object = None) -> PassResult:
        del pdf, ctx
        return PassResult()


@pytest.fixture
def in_process(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Run workers in this process, so test passes are visible. Returns the jobs it saw."""
    monkeypatch.setitem(passes_mod.REGISTRY, "idle", _Idle)  # type: ignore[arg-type]
    jobs: list[dict[str, Any]] = []

    def fake(job: dict[str, Any], job_file: Path, timeout: float) -> dict[str, Any]:
        del job_file, timeout
        jobs.append(job)
        return process(job)

    monkeypatch.setattr(runner, "run_worker", fake)
    return jobs


def _cfg(tmp: Path, **over: Any) -> runner.RunConfig:
    fx = tmp / "fx"
    if not fx.exists():
        write_manifest(fx / "manifest.csv", generate(fx)[:3])
    return runner.RunConfig(
        jobs=1,
        out_dir=tmp / "results",
        manifest=fx / "manifest.csv",
        pdf_dir=fx / "pdfs",
        work_dir=tmp / "work",
        quarantine=tmp / "none.csv",
        **over,
    )


def _strip(files: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for k, f in files.items():
        g = {a: b for a, b in f.items() if a not in ("times", "input_cached", "sha256_out")}
        out[k] = g
    return out


def test_second_run_reuses_the_input_side_and_reports_it(
    tmp_path: Path, in_process: list[dict[str, Any]]
) -> None:
    first, _ = runner.run_bench(_cfg(tmp_path, passes="idle"), log=lambda _m: None)
    second, _ = runner.run_bench(_cfg(tmp_path, passes="idle"), log=lambda _m: None)
    assert first["settings"]["input_cache"] is True
    assert {f["input_cached"] for f in first["files"].values()} == {False}
    assert {f["input_cached"] for f in second["files"].values()} == {True}
    assert second["metrics"]["input_cached_files"] == 3
    assert _strip(first["files"]) == _strip(second["files"])
    assert "input cache: 3/3 files reused" in report.summary(second)
    # one key for every job, taken from versions the runner read once
    assert len({(j["input_cache"]["dir"], j["input_cache"]["key"]) for j in in_process}) == 1


def test_no_input_cache_measures_everything_fresh(
    tmp_path: Path, in_process: list[dict[str, Any]]
) -> None:
    runner.run_bench(_cfg(tmp_path, passes="idle"), log=lambda _m: None)
    res, _ = runner.run_bench(_cfg(tmp_path, passes="idle", input_cache=False), log=lambda _m: None)
    assert res["settings"]["input_cache"] is False
    assert {f["input_cached"] for f in res["files"].values()} == {False}
    assert all("input_cache" not in j for j in in_process[3:])


def test_zero_pass_control_never_gets_a_cache(
    tmp_path: Path, in_process: list[dict[str, Any]]
) -> None:
    runner.run_bench(_cfg(tmp_path, passes="idle"), log=lambda _m: None)
    res, _ = runner.run_bench(_cfg(tmp_path, passes="none"), log=lambda _m: None)
    assert res["settings"]["input_cache"] is False
    assert {f["input_cached"] for f in res["files"].values()} == {False}
    assert all("input_cache" not in j for j in in_process[3:])
    assert runner.exit_code(res) == 0


def test_cli_flag_turns_the_cache_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[runner.RunConfig] = []

    def fake_run(cfg: runner.RunConfig, log: Any = print) -> Any:
        del log
        seen.append(cfg)
        raise ValueError("stop")

    monkeypatch.setattr(runner, "run_bench", fake_run)
    cli_runner = CliRunner()
    cli_runner.invoke(cli.app, ["run", "--no-input-cache"])
    cli_runner.invoke(cli.app, ["run"])
    assert [c.input_cache for c in seen] == [False, True]

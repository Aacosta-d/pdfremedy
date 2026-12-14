"""Smoke tests for the external tools; skipped when a tool is missing."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest


@pytest.mark.needs_qpdf
def test_qpdf_check_accepts_tiny_pdf(tiny_pdf: Path) -> None:
    r = subprocess.run(["qpdf", "--check", "--", str(tiny_pdf)], capture_output=True, timeout=60)
    assert r.returncode == 0


@pytest.mark.needs_pdftoppm
def test_pdftoppm_renders_tiny_pdf(tiny_pdf: Path, tmp_path: Path) -> None:
    prefix = tmp_path / "page"
    subprocess.run(
        ["pdftoppm", "-r", "72", "-png", "--", str(tiny_pdf), str(prefix)],
        check=True,
        timeout=60,
    )
    assert len(list(tmp_path.glob("page*.png"))) == 1


@pytest.mark.verapdf
def test_verapdf_ua1_reports_failures_for_untagged_pdf(tiny_pdf: Path) -> None:
    r = subprocess.run(
        ["verapdf", "--flavour", "ua1", "--format", "json", str(tiny_pdf)],
        capture_output=True,
        text=True,
        timeout=300,
    )
    job = json.loads(r.stdout)["report"]["jobs"][0]
    result = job["validationResult"][0]
    assert result["compliant"] is False
    rules = {(s["clause"], s["testNumber"]) for s in result["details"]["ruleSummaries"]}
    assert ("7.1", 11) in rules

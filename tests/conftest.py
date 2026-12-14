"""Shared fixtures and tool-availability skips."""

from __future__ import annotations

import shutil
from pathlib import Path

import pikepdf
import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    del config
    tools = {"needs_pdftoppm": "pdftoppm", "needs_qpdf": "qpdf", "verapdf": "verapdf"}
    for item in items:
        for marker, binary in tools.items():
            if marker in item.keywords and shutil.which(binary) is None:
                item.add_marker(pytest.mark.skip(reason=f"{binary} not found on PATH"))


def make_pdf(path: Path, pages: int = 1) -> Path:
    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(200, 200))
    pdf.save(path)
    return path


@pytest.fixture
def tiny_pdf(tmp_path: Path) -> Path:
    return make_pdf(tmp_path / "in.pdf")

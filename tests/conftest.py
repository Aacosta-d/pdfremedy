"""Shared fixtures and tool-availability skips."""

from __future__ import annotations

import shutil
from pathlib import Path

import pikepdf
import pytest

from pdfremedy import verapdf


@pytest.fixture(autouse=True)
def own_data_dir(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """No test sees what ``setup-verapdf`` put in this person's data folder."""
    base = tmp_path_factory.mktemp("data")
    monkeypatch.setattr(verapdf, "data_dir", lambda: base / "pdfremedy")
    monkeypatch.delenv(verapdf.HOME_ENV_VAR, raising=False)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    del config
    tools = {"needs_pdftoppm": "pdftoppm", "needs_qpdf": "qpdf", "verapdf": "verapdf"}
    extra = {"needs_pdftoppm": "pdftotext"}
    for item in items:
        for marker, binary in tools.items():
            needed = [binary, *([extra[marker]] if marker in extra else [])]
            for b in needed:
                if marker in item.keywords and shutil.which(b) is None:
                    item.add_marker(pytest.mark.skip(reason=f"{b} not found on PATH"))


def make_pdf(path: Path, pages: int = 1) -> Path:
    pdf = pikepdf.new()
    for _ in range(pages):
        pdf.add_blank_page(page_size=(200, 200))
    pdf.save(path)
    return path


@pytest.fixture
def tiny_pdf(tmp_path: Path) -> Path:
    return make_pdf(tmp_path / "in.pdf")

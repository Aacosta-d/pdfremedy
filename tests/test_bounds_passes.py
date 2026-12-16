"""Hostile files: passes that read page content stop before any parser runs."""

from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_link, bomb, forms_exp, save, tag_pdf
from pikepdf import String

from pdfremedy.core.model import Context, Options
from pdfremedy.fixes import _langdetect, _linktext, _pdfminer
from pdfremedy.fixes.lang import LangPass
from pdfremedy.fixes.link_contents import LinkContentsPass
from pdfremedy.fixes.marked import MarkedPass
from pdfremedy.fixes.title import TitlePass


def _boom(*_a: Any, **_k: Any) -> Any:
    raise AssertionError("a parser ran on a file over the bounds")


@pytest.fixture
def hostile(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    if request.param == "bomb":
        return bomb(tmp_path / "h.pdf", 100)
    return save(forms_exp(22), tmp_path / "h.pdf")


both = pytest.mark.parametrize("hostile", ["bomb", "forms"], indirect=True)


@both
def test_lang_reports_instead_of_reading(hostile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_langdetect, "detect", _boom)
    with pikepdf.open(hostile) as pdf:
        res = LangPass().apply(pdf, Context(hostile))
        assert not res.changed
        assert "too much" in res.pending[0].message
        assert "Lang" not in pdf.Root


@both
def test_title_reports_instead_of_reading(hostile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_pdfminer, "first_page_lines", _boom)
    with pikepdf.open(hostile) as pdf:
        pdf.Root.Lang = String("en")
        res = TitlePass().apply(pdf, Context(hostile))
        assert not res.changed
        assert any("too much" in n.message for n in res.pending)


@both
def test_marked_reports_instead_of_parsing(hostile: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pikepdf, "parse_content_stream", _boom)
    with pikepdf.open(hostile) as pdf:
        tag_pdf(pdf, [[0]])
        res = MarkedPass().apply(pdf, Context(hostile))
        assert not res.changed
        assert "too much" in res.pending[0].message


@both
def test_link_contents_falls_back_to_the_url(
    hostile: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_linktext, "extract", _boom)
    with pikepdf.open(hostile) as pdf:
        pdf.Root.Lang = String("en")
        annot = add_link(pdf, uri="https://example.org/a")
        res = LinkContentsPass().apply(pdf, Context(hostile, Options()))
        assert res.changed
        assert str(annot.Contents) == "https://example.org/a"
        assert any("too much" in n.message.lower() for n in res.pending)


_RUN = textwrap.dedent(
    """
    import resource, sys, time
    from pathlib import Path
    from pdfremedy import fixes
    from pdfremedy.core.pipeline import run_pipeline
    t = time.monotonic()
    res = run_pipeline([m() for m in fixes.REGISTRY.values()], sys.argv[1], None)
    print(round(time.monotonic() - t, 1), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    for name, r in res.results.items():
        print(name, len(r.changes), len(r.pending))
    """
)


@pytest.mark.skipif(sys.platform != "linux", reason="ru_maxrss is in kilobytes on Linux")
@pytest.mark.parametrize("kind", ["forms", "bomb"])
def test_full_pipeline_is_quick_and_small(kind: str, tmp_path: Path) -> None:
    path = save(forms_exp(22), tmp_path / "h.pdf") if kind == "forms" else bomb(tmp_path / "h.pdf")
    start = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-I", "-c", _RUN, str(path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    elapsed = time.monotonic() - start
    seconds, rss_kb = proc.stdout.split("\n")[0].split()
    assert float(seconds) < 15, proc.stdout
    assert int(rss_kb) < 600 * 1024, proc.stdout
    assert elapsed < 60

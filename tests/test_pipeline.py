from __future__ import annotations

from pathlib import Path

import pikepdf
import pytest
from conftest import make_pdf
from hypothesis import given, settings
from hypothesis import strategies as st

from pdfremedy.core.pipeline import PassResult, run_pipeline


class NoopPass:
    name = "noop"

    def apply(self, pdf: pikepdf.Pdf) -> PassResult:
        del pdf
        return PassResult(changed=False)


class TitlePass:
    name = "title"

    def apply(self, pdf: pikepdf.Pdf) -> PassResult:
        pdf.docinfo["/Title"] = "Hello"
        return PassResult(changed=True, notes=["set title"])


def test_zero_passes_is_byte_identical(tiny_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pdf"
    res = run_pipeline([], tiny_pdf, out)
    assert not res.changed
    assert out.read_bytes() == tiny_pdf.read_bytes()


def test_unchanged_passes_is_byte_identical(tiny_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pdf"
    res = run_pipeline([NoopPass()], tiny_pdf, out)
    assert not res.changed
    assert out.read_bytes() == tiny_pdf.read_bytes()


def test_changed_pass_writes_new_file_and_leaves_input(tiny_pdf: Path, tmp_path: Path) -> None:
    before = tiny_pdf.read_bytes()
    out = tmp_path / "out.pdf"
    res = run_pipeline([NoopPass(), TitlePass()], tiny_pdf, out)
    assert res.changed
    assert res.results["title"].notes == ["set title"]
    assert tiny_pdf.read_bytes() == before
    with pikepdf.open(out) as pdf:
        assert str(pdf.docinfo["/Title"]) == "Hello"


def test_refuses_same_path(tiny_pdf: Path) -> None:
    with pytest.raises(ValueError):
        run_pipeline([], tiny_pdf, tiny_pdf)


def test_no_temp_files_left_on_failure(tiny_pdf: Path, tmp_path: Path) -> None:
    class Boom:
        name = "boom"

        def apply(self, pdf: pikepdf.Pdf) -> PassResult:
            raise RuntimeError("boom")

    outdir = tmp_path / "o"
    outdir.mkdir()
    with pytest.raises(RuntimeError):
        run_pipeline([Boom()], tiny_pdf, outdir / "out.pdf")
    assert list(outdir.iterdir()) == []


def test_existing_output_replaced_atomically(tiny_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pdf"
    out.write_bytes(b"old")
    run_pipeline([], tiny_pdf, out)
    assert out.read_bytes() == tiny_pdf.read_bytes()
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


@settings(max_examples=15, deadline=None)
@given(pages=st.integers(1, 5), title=st.text(max_size=20))
def test_zero_pass_identity_property(pages: int, title: str) -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        src = make_pdf(Path(d) / "a.pdf", pages)
        with pikepdf.open(src, allow_overwriting_input=True) as pdf:
            pdf.docinfo["/Title"] = title
            pdf.save(src)
        out = Path(d) / "b.pdf"
        run_pipeline([], src, out)
        assert out.read_bytes() == src.read_bytes()

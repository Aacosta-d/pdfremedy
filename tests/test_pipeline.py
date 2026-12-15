from __future__ import annotations

from pathlib import Path
from typing import ClassVar

import pikepdf
import pytest
from conftest import make_pdf
from hypothesis import given, settings
from hypothesis import strategies as st

from pdfremedy.core.guards import Limits
from pdfremedy.core.model import Context, Note, Options, PassResult, Rejected
from pdfremedy.core.pipeline import run_pipeline


class NoopPass:
    name: ClassVar[str] = "noop"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del pdf, ctx
        return PassResult()


class TitlePass:
    name: ClassVar[str] = "title"
    rules: ClassVar[tuple[str, ...]] = ()

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        pdf.docinfo["/Title"] = "Hello"
        return PassResult(changes=(Note("set title"),))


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
    assert res.results["title"].changes == (Note("set title"),)
    assert tiny_pdf.read_bytes() == before
    with pikepdf.open(out) as pdf:
        assert str(pdf.docinfo["/Title"]) == "Hello"


def test_refuses_same_path(tiny_pdf: Path) -> None:
    with pytest.raises(ValueError):
        run_pipeline([], tiny_pdf, tiny_pdf)


def test_no_temp_files_left_on_failure(tiny_pdf: Path, tmp_path: Path) -> None:
    class Boom:
        name: ClassVar[str] = "boom"
        rules: ClassVar[tuple[str, ...]] = ()

        def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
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


def test_dry_run_writes_nothing_and_reports(tiny_pdf: Path, tmp_path: Path) -> None:
    before = sorted(p.name for p in tmp_path.iterdir())
    res = run_pipeline([TitlePass()], tiny_pdf, None)
    assert res.changed
    assert res.output_path is None
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_zero_passes_does_not_open_the_file(tmp_path: Path) -> None:
    src = tmp_path / "junk.pdf"
    src.write_bytes(b"not a pdf at all" * 10)
    out = tmp_path / "out.pdf"
    res = run_pipeline([], src, out, limits=Limits(max_bytes=1))
    assert not res.changed
    assert out.read_bytes() == src.read_bytes()


def test_same_input_same_bytes(tiny_pdf: Path, tmp_path: Path) -> None:
    a, b = tmp_path / "a.pdf", tmp_path / "b.pdf"
    run_pipeline([TitlePass()], tiny_pdf, a)
    run_pipeline([TitlePass()], tiny_pdf, b)
    assert a.read_bytes() == b.read_bytes()


def test_save_does_not_stamp_metadata(tiny_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pdf"
    run_pipeline([TitlePass()], tiny_pdf, out)
    with pikepdf.open(out) as pdf:
        assert "/Producer" not in pdf.docinfo
        assert "/ModDate" not in pdf.docinfo
        assert "/Metadata" not in pdf.Root


def test_rejected_file_writes_nothing(tiny_pdf: Path, tmp_path: Path) -> None:
    out = tmp_path / "out.pdf"
    with pytest.raises(Rejected):
        run_pipeline([NoopPass()], tiny_pdf, out, limits=Limits(max_bytes=10))
    assert not out.exists()
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_options_reach_the_pass(tiny_pdf: Path) -> None:
    seen: list[Options] = []

    class Spy:
        name: ClassVar[str] = "spy"
        rules: ClassVar[tuple[str, ...]] = ()

        def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
            del pdf
            seen.append(ctx.options)
            assert ctx.source == tiny_pdf
            return PassResult()

    run_pipeline([Spy()], tiny_pdf, None, options=Options(lang="es"))
    assert seen == [Options(lang="es")]


def _encrypted(path: Path, allow_modify: bool) -> Path:
    pdf = pikepdf.new()
    pdf.add_blank_page(page_size=(200, 200))
    pdf.save(
        path,
        encryption=pikepdf.Encryption(
            owner="owner", user="", R=6, allow=pikepdf.Permissions(modify_other=allow_modify)
        ),
    )
    return path


def test_encrypted_but_modifiable_keeps_its_encryption(tmp_path: Path) -> None:
    src = _encrypted(tmp_path / "e.pdf", allow_modify=True)
    out = tmp_path / "out.pdf"
    res = run_pipeline([TitlePass()], src, out)
    assert res.changed
    with pikepdf.open(src) as a, pikepdf.open(out) as b:
        assert b.is_encrypted
        ea, eb = a.encryption, b.encryption
        assert (ea.R, ea.V, ea.P, ea.bits) == (eb.R, eb.V, eb.P, eb.bits)
        assert ea.encryption_key == eb.encryption_key
        assert str(b.docinfo["/Title"]) == "Hello"


def test_encrypted_forbidding_modification_is_rejected(tmp_path: Path) -> None:
    src = _encrypted(tmp_path / "e.pdf", allow_modify=False)
    with pytest.raises(Rejected, match="permissions"):
        run_pipeline([NoopPass()], src, tmp_path / "out.pdf")


def test_save_leaves_xmp_bytes_alone(tiny_pdf: Path, tmp_path: Path) -> None:
    bad = b"<x:xmpmeta><broken"
    with pikepdf.open(tiny_pdf, allow_overwriting_input=True) as pdf:
        pdf.Root.Metadata = pdf.make_stream(bad, Type=pikepdf.Name.Metadata)
        pdf.save(tiny_pdf, preserve_pdfa=False, fix_metadata_version=False)
    out = tmp_path / "out.pdf"
    run_pipeline([TitlePass()], tiny_pdf, out)
    with pikepdf.open(out) as pdf:
        assert pdf.Root.Metadata.read_bytes() == bad

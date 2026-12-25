"""Failures must never look like "no change", and real damage must end up `regressed`."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from test_bench_metrics import _file

from bench import passes as passes_mod
from bench import render
from bench.fixtures.make import make_tagged_pdf, make_text_pdf
from bench.results import detect_regressions, finalize_file, unverified_reasons
from bench.structure import StructureCounts, is_regression, is_unreliable
from bench.tools import EXTERNAL_TOOL_AS, MEMORY_LIMITS, run
from bench.worker import process
from pdfremedy.core.model import Context, Note, PassResult


def _clean() -> dict[str, Any]:
    return _file({"5-1": 1}, {"5-1": 1})


def _final(f: dict[str, Any]) -> dict[str, Any]:
    v = f["vera"]
    return finalize_file(f, v["before"], v["after"])


def test_clean_file_has_no_unverified_reasons() -> None:
    assert unverified_reasons(_clean()) == []
    assert _final(_clean())["category"] == "unchanged"


@pytest.mark.parametrize(
    ("mutate", "expect"),
    [
        (lambda f: f["render"].update(failed_pages_in=[12]), "render failed on input p.12"),
        (lambda f: f["render"].update(failed_pages_out=[3]), "render failed on output p.3"),
        (lambda f: f["text"]["pdfminer"].update(error_pages_in=[1]), "pdfminer failed on input"),
        (
            lambda f: f["text"]["pdftotext"].update(error_pages_out=[1]),
            "pdftotext failed on output",
        ),
        (
            lambda f: f["qpdf"]["before"].update(status="error", exit_code=2),
            "qpdf --check failed on input",
        ),
        (
            lambda f: f["qpdf"]["after"].update(status="error", exit_code=2),
            "qpdf --check failed on output",
        ),
        (
            lambda f: f["structure"]["after"].update(content_parse_errors=1),
            "structure counts unreliable",
        ),
        (
            lambda f: f["structure"]["before"].update(depth_cap_hits=2),
            "structure counts unreliable",
        ),
        (lambda f: f["page_counts"]["in"].update(poppler=3), "page count mismatch on input"),
        (lambda f: f["page_counts"]["out"].update(poppler=None), "poppler could not count"),
        (
            lambda f: f["text"]["pdfminer"].update(pages_in=1),
            "pdfminer returned 1 pages, document has 2",
        ),
        (
            lambda f: f["text"]["pdfminer"].update(pages_out=3),
            "pdfminer returned 3 pages, document has 2",
        ),
        (
            lambda f: f["text"]["pdftotext"].update(pages_in=3),
            "pdftotext returned 3 pages, document has 2",
        ),
        (
            lambda f: f["text"]["pdftotext"].update(pages_out=1),
            "pdftotext returned 1 pages, document has 2",
        ),
    ],
)
def test_any_tool_failure_makes_the_file_an_error(mutate: Any, expect: str) -> None:
    f = _clean()
    mutate(f)
    done = _final(f)
    assert done["category"] == "error"
    assert done["error"].startswith("unverified: ")
    assert expect in done["error"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda f: f.pop("page_counts"),
        lambda f: f["render"].pop("failed_pages_in"),
        lambda f: f["render"].pop("failed_pages_out"),
        lambda f: f["text"]["pdfminer"].pop("error_pages_in"),
        lambda f: f["text"]["pdfminer"].pop("error_pages_out"),
        lambda f: f["text"]["pdftotext"].pop("error_pages_in"),
        lambda f: f["text"]["pdftotext"].pop("error_pages_out"),
    ],
)
def test_missing_verification_field_raises(mutate: Any) -> None:
    f = _clean()
    mutate(f)
    with pytest.raises(KeyError):
        unverified_reasons(f)


def test_same_failure_on_both_sides_is_still_an_error() -> None:
    f = _clean()
    f["render"].update(failed_pages_in=[1], failed_pages_out=[1])
    f["qpdf"]["before"].update(status="error", exit_code=2)
    f["qpdf"]["after"].update(status="error", exit_code=2)
    assert _final(f)["category"] == "error"


def test_failed_pages_are_not_counted_as_compared(tmp_path: Path, monkeypatch: Any) -> None:
    pdf = make_text_pdf(tmp_path / "a.pdf", ["x", "y"])
    monkeypatch.setattr(render, "which", lambda _n: shutil.which("false") or "false")
    comp, counters = render.compare_renders(pdf, pdf, 2, 2, 72)
    assert comp.pages_compared == 0
    assert counters["failed_pages_in"] == [1, 2]


def test_rule_increase_on_existing_rule_is_a_regression() -> None:
    f = _file({"7.1-3": 10}, {"7.1-3": 11})
    assert detect_regressions(f)["rules"] == ["7.1-3"]
    assert f["category"] == "regressed"


def test_improved_means_total_down_and_no_rule_up() -> None:
    assert _file({"7.1-3": 10, "5-1": 1}, {"7.1-3": 2, "5-1": 1})["category"] == "improved"
    # total down but one rule up: regressed
    assert _file({"7.1-3": 10, "5-1": 1}, {"7.1-3": 2, "5-1": 2})["category"] == "regressed"


def test_tagged_to_untagged_is_a_structure_regression() -> None:
    assert is_regression(StructureCounts(0, 0, True), StructureCounts(0, 0, False))
    assert not is_regression(StructureCounts(0, 0, False), StructureCounts(0, 0, True))
    assert is_unreliable(StructureCounts(0, 0, True, content_parse_errors=1))
    assert is_unreliable(StructureCounts(0, 0, True, depth_cap_hits=1))
    assert not is_unreliable(StructureCounts(0, 0, True))


@pytest.mark.skipif(not MEMORY_LIMITS, reason="RLIMIT_AS is only applied on Linux")
def test_external_tool_memory_limit_applies() -> None:
    code = "x = bytearray(600 * 1024 * 1024)"
    ok = run([sys.executable, "-c", code], timeout=60)
    assert ok.returncode == 0
    capped = run([sys.executable, "-c", code], timeout=60, limit_as=300 * 1024**2)
    assert capped.returncode != 0
    assert EXTERNAL_TOOL_AS == 4 * 1024**3


# --- end to end through the worker, with passes that exist only in tests -----------------


class _Edit:
    def __init__(self, name: str, fn: Any) -> None:
        self.name = name
        self._fn = fn

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        self._fn(pdf)
        return PassResult(changes=(Note(self.name),))


def _change_char(pdf: pikepdf.Pdf) -> None:
    s = pdf.pages[0].Contents
    s.write(s.read_bytes().replace(b"(hello world)", b"(hello worle)"))


def _add_pixel(pdf: pikepdf.Pdf) -> None:
    s = pdf.pages[0].Contents
    s.write(s.read_bytes() + b" 0 g 150 20 1 1 re f")


def _drop_struct_tree(pdf: pikepdf.Pdf) -> None:
    del pdf.Root["/StructTreeRoot"]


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


def _finish(res: dict[str, Any]) -> dict[str, Any]:
    same = {"compliant": False, "rules": {"5-1": 1}}
    return finalize_file(res, dict(same), dict(same))


@pytest.fixture
def test_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, fn in (
        ("change-char", _change_char),
        ("add-pixel", _add_pixel),
        ("drop-struct", _drop_struct_tree),
        ("noop", lambda _pdf: None),
    ):
        monkeypatch.setitem(passes_mod.REGISTRY, name, lambda n=name, f=fn: _Edit(n, f))  # type: ignore[misc]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
@pytest.mark.parametrize(
    ("pass_name", "src_kind", "kind"),
    [
        ("change-char", "text", "text"),
        ("add-pixel", "text", "visual"),
        ("drop-struct", "tagged", "structure"),
    ],
)
def test_damaging_pass_ends_regressed(
    tmp_path: Path, test_passes: None, pass_name: str, src_kind: str, kind: str
) -> None:
    del test_passes
    if src_kind == "text":
        src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    else:
        src = make_tagged_pdf(tmp_path / "in.pdf", [0, 1], [0, 1])
    res = process(_job(tmp_path, src, [pass_name]))
    done = _finish(res)
    assert done["category"] == "regressed", done.get("error")
    assert done["regressions"][kind]
    assert not res["bytes_identical"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_one_pixel_pass_leaves_text_alone_and_saves_diff_images(
    tmp_path: Path, test_passes: None
) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    res = process(_job(tmp_path, src, ["add-pixel"]))
    assert res["render"]["pages_differing"] == 1
    assert res["text"]["pdfminer"]["pages_differing"] == 0
    assert (tmp_path / "diffs" / "page0001-diff.png").is_file()


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
@pytest.mark.parametrize(
    ("passes", "kind"),
    [(["fonts"], None), (["add-pixel", "fonts"], "visual"), (["change-char", "fonts"], "text")],
)
def test_new_fonts_do_not_hide_what_other_passes_change(
    tmp_path: Path, test_passes: None, passes: list[str], kind: str | None
) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])  # Helvetica, not embedded
    res = process(_job(tmp_path, src, passes))
    assert res["fonts_only"] == {"pages_with_other_words": []}
    done = _finish(res)
    found = [k for k in ("visual", "text", "structure", "qpdf") if done["regressions"][k]]
    assert (kind in found) if kind else not found


def test_a_word_lost_by_the_fonts_is_a_regression(tmp_path: Path) -> None:
    f = {**_clean(), "fonts_only": {"pages_with_other_words": [2]}}
    assert detect_regressions(f)["text"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_noop_pass_stays_unchanged_end_to_end(tmp_path: Path, test_passes: None) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    done = _finish(process(_job(tmp_path, src, ["noop"])))
    assert done["category"] == "unchanged", done.get("error")


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_render_tool_failing_on_both_sides_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    monkeypatch.setattr(render, "which", lambda _n: shutil.which("false") or "false")
    done = _finish(process(_job(tmp_path, src, [])))
    assert done["category"] == "error"
    assert "render failed on input p.1" in done["error"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_worker_never_modifies_the_input(tmp_path: Path, test_passes: None) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    before = (src.read_bytes(), src.stat().st_mtime_ns)
    process(_job(tmp_path, src, ["add-pixel"]))
    assert (src.read_bytes(), src.stat().st_mtime_ns) == before


def _summary_result(unavailable: int, total: int, limit: float) -> dict[str, Any]:
    return {
        "sanity": [],
        "settings": {"max_unavailable": limit},
        "metrics": {
            "denominators": {"errors": 0, "unavailable": unavailable, "manifest_total": total},
            "regressions": dict.fromkeys(["visual", "text", "structure", "qpdf", "rules"], 0),
        },
    }


def test_max_unavailable_threshold() -> None:
    from bench.runner import exit_code

    assert exit_code(_summary_result(0, 100, 0.0)) == 0
    assert exit_code(_summary_result(1, 100, 0.0)) == 1
    assert exit_code(_summary_result(5, 100, 0.05)) == 0
    assert exit_code(_summary_result(6, 100, 0.05)) == 1


# --- render integrity -----------------------------------------------------------------------


def _ppm(tmp: Path, data: bytes) -> Path:
    p = tmp / "x.ppm"
    p.write_bytes(data)
    return p


def test_read_ppm_accepts_a_complete_p6(tmp_path: Path) -> None:
    w, h, raw = render.read_ppm(_ppm(tmp_path, b"P6\n2 1\n255\n" + b"\x01" * 6))
    assert (w, h, len(raw)) == (2, 1, 6)


def test_read_ppm_accepts_16_bit_samples(tmp_path: Path) -> None:
    w, h, raw = render.read_ppm(_ppm(tmp_path, b"P6\n1 1\n65535\n" + b"\x01" * 6))
    assert (w, h, len(raw)) == (1, 1, 6)


@pytest.mark.parametrize(
    "data",
    [
        b"P6\n2 1\n255\n" + b"\x01" * 5,  # truncated
        b"P6\n2 1\n255\n" + b"\x01" * 7,  # trailing garbage
        b"P6\n2 1\n",  # header cut short
        b"",
        b"XX\n2 1\n255\n" + b"\x01" * 6,  # not a PNM
        b"P6\nab 1\n255\n",  # non-numeric size
        b"P6\n0 1\n255\n",
    ],
)
def test_read_ppm_rejects_malformed_files(tmp_path: Path, data: bytes) -> None:
    with pytest.raises(ValueError):
        render.read_ppm(_ppm(tmp_path, data))


@pytest.mark.needs_pdftoppm
def test_truncated_ppm_is_a_failed_page_not_a_hash(tmp_path: Path, monkeypatch: Any) -> None:
    pdf = make_text_pdf(tmp_path / "a.pdf", ["x", "y"])
    real = render.run

    def truncating(args: list[str], *a: Any, **kw: Any) -> Any:
        r = real(args, *a, **kw)
        for p in Path(args[-1]).parent.glob("p-*.ppm"):
            p.write_bytes(p.read_bytes()[:-1])
        return r

    monkeypatch.setattr(render, "run", truncating)
    comp, counters = render.compare_renders(pdf, pdf, 2, 2, 72)
    assert counters["failed_pages_in"] == [1, 2]
    assert comp.pages_compared == 0


@pytest.mark.needs_pdftoppm
def test_nonzero_pdftoppm_exit_fails_the_chunk_even_with_files(
    tmp_path: Path, monkeypatch: Any
) -> None:
    pdf = make_text_pdf(tmp_path / "a.pdf", ["x", "y"])
    real = render.run

    def failing(args: list[str], *a: Any, **kw: Any) -> Any:
        r = real(args, *a, **kw)
        r.returncode = 1
        return r

    monkeypatch.setattr(render, "run", failing)
    _comp, counters = render.compare_renders(pdf, pdf, 2, 2, 72)
    assert counters["failed_pages_in"] == [1, 2]
    assert counters["failed_pages_out"] == [1, 2]


def test_pdftotext_trailing_form_feed_is_not_an_extra_page(monkeypatch: Any) -> None:
    from bench import text

    class R:
        returncode = 0

        def __init__(self, out: bytes) -> None:
            self.stdout = out

    for out, expect in (
        (b"a\fb\f", ["a", "b"]),
        (b"a\f\f", ["a", ""]),  # a blank last page is still a page
        (b"", []),
    ):
        monkeypatch.setattr(text, "run", lambda *_a, _o=out, **_k: R(_o))
        monkeypatch.setattr(text, "which", lambda n: n)
        assert text.pdftotext_page_texts(Path("x.pdf")) == expect


# --- coupling between worker output and unverified_reasons -----------------------------------


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_worker_output_has_every_field_unverified_reasons_needs(tmp_path: Path) -> None:
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    res = process(_job(tmp_path, src, []))
    assert set(res["page_counts"]) == {"in", "out"}
    for side in ("in", "out"):
        assert set(res["page_counts"][side]) == {"pikepdf", "poppler"}
        assert isinstance(res["render"][f"failed_pages_{side}"], list)
        for ex in ("pdfminer", "pdftotext"):
            assert isinstance(res["text"][ex][f"error_pages_{side}"], list)
    for side in ("before", "after"):
        assert isinstance(res["qpdf"][side]["messages"], list)
    assert unverified_reasons(res) == []


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_pdfminer_failing_on_both_sides_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bench import text

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(text, "PDFDocument", boom)
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    done = _finish(process(_job(tmp_path, src, [])))
    assert done["category"] == "error"
    assert "pdfminer failed on input" in done["error"]
    assert "pdfminer failed on output" in done["error"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_pdftotext_failing_on_both_sides_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bench import text

    real_which = text.which
    monkeypatch.setattr(
        text,
        "which",
        lambda n: (shutil.which("false") or "false") if n == "pdftotext" else real_which(n),
    )
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    done = _finish(process(_job(tmp_path, src, [])))
    assert done["category"] == "error"
    assert "pdftotext failed on input" in done["error"]
    assert "pdftotext failed on output" in done["error"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_text_page_count_mismatch_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bench import worker

    monkeypatch.setattr(worker, "pdfminer_page_texts", lambda _p: [])
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    done = _finish(process(_job(tmp_path, src, [])))
    assert done["category"] == "error"
    assert "pdfminer returned 0 pages, document has 1" in done["error"]


def test_every_external_tool_call_site_sets_the_memory_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from bench import qpdfcheck, text, tools

    calls: dict[str, Any] = {}

    def make_fake(label: str) -> Any:
        def fake(args: list[str], *_a: Any, **kw: Any) -> Any:
            calls[label] = kw.get("limit_as")
            return subprocess.CompletedProcess(args, 0, b"Pages: 1\n", b"")

        return fake

    for label, mod in (
        ("pdftoppm", render),
        ("pdftotext", text),
        ("qpdf", qpdfcheck),
        ("pdfinfo", tools),
    ):
        monkeypatch.setattr(mod, "run", make_fake(label))
        monkeypatch.setattr(mod, "which", lambda n: n)
    pdf = tmp_path / "a.pdf"
    render.compare_renders(pdf, pdf, 1, 1, 72)
    text.pdftotext_page_texts(pdf)
    qpdfcheck.qpdf_check(pdf)
    tools.poppler_page_count(pdf)
    assert calls == dict.fromkeys(("pdftoppm", "pdftotext", "qpdf", "pdfinfo"), EXTERNAL_TOOL_AS)

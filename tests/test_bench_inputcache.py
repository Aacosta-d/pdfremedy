"""The input-side cache: its key, what it refuses to store, and that it never hides damage."""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from test_bench_integrity import _add_pixel, _change_char, _drop_struct_tree, _Edit

from bench import inputcache, render, text
from bench import passes as passes_mod
from bench.fixtures.make import make_tagged_pdf, make_text_pdf
from bench.inputcache import InputCache, cache_key, is_clean
from bench.results import finalize_file
from bench.text import laparams_dict
from bench.tools import tool_versions
from bench.worker import process
from pdfremedy.core.model import PassResult

VERSIONS = {
    "pdftoppm": "pdftoppm 24",
    "pdftotext": "pdftotext 24",
    "pdfinfo": "pdfinfo 24",
    "qpdf": "qpdf 11",
    "pdfminer.six": "2024",
    "pikepdf": "9.0",
    "python": "3.12.0",
    "verapdf": "1.30",
    "pillow": "10",
}
LAPARAMS = {"char_margin": 2.0, "boxes_flow": None}


def _side(pages: int = 2) -> dict[str, Any]:
    text_side = {"hashes": ["h"] * pages, "error_pages": []}
    return {
        "pages": pages,
        "poppler": pages,
        "structure": {
            "orphans": 0,
            "dangling": 0,
            "tagged": False,
            "content_parse_errors": 0,
            "depth_cap_hits": 0,
        },
        "qpdf": {"exit_code": 0, "status": "ok", "warnings": 0, "messages": []},
        "render": {
            "hashes": ["r"] * pages,
            "sizes": [[200, 200]] * pages,
            "failed_pages": [],
        },
        "text": {"pdfminer": dict(text_side), "pdftotext": dict(text_side)},
    }


# --- key ---------------------------------------------------------------------------------


def test_key_is_stable() -> None:
    assert cache_key(VERSIONS, 72, LAPARAMS) == cache_key(dict(VERSIONS), 72, dict(LAPARAMS))


@pytest.mark.parametrize(
    "name", ["pdftoppm", "pdftotext", "pdfinfo", "qpdf", "pdfminer.six", "pikepdf", "python"]
)
def test_key_changes_with_each_tool_version(name: str) -> None:
    other = {**VERSIONS, name: VERSIONS[name] + "x"}
    assert cache_key(other, 72, LAPARAMS) != cache_key(VERSIONS, 72, LAPARAMS)


def test_key_changes_with_dpi_laparams_and_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    base = cache_key(VERSIONS, 72, LAPARAMS)
    assert cache_key(VERSIONS, 150, LAPARAMS) != base
    assert cache_key(VERSIONS, 72, {**LAPARAMS, "char_margin": 3.0}) != base
    monkeypatch.setattr(inputcache, "SCHEMA_VERSION", inputcache.SCHEMA_VERSION + 1)
    assert cache_key(VERSIONS, 72, LAPARAMS) != base


def test_key_ignores_versions_that_do_not_change_the_measurement() -> None:
    other = {**VERSIONS, "verapdf": "9.9", "pillow": "99"}
    assert cache_key(other, 72, LAPARAMS) == cache_key(VERSIONS, 72, LAPARAMS)


@pytest.mark.verapdf
@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_key_works_with_the_real_versions() -> None:
    assert cache_key(tool_versions(), 72, laparams_dict())


# --- store and load ----------------------------------------------------------------------


def test_round_trip_layout_and_no_temp_files_left(tmp_path: Path) -> None:
    c = InputCache(tmp_path, "k1")
    assert c.load("abc") is None
    assert c.store("abc", _side())
    assert (tmp_path / "k1" / "abc.json").is_file()
    assert [p.name for p in (tmp_path / "k1").iterdir()] == ["abc.json"]
    assert c.load("abc") == _side()


def test_another_key_misses(tmp_path: Path) -> None:
    InputCache(tmp_path, "k1").store("abc", _side())
    assert InputCache(tmp_path, "k2").load("abc") is None


@pytest.mark.parametrize(
    "content", ["", "{not json", "[]", "{}", '{"pages": 2}', json.dumps({**_side(), "pages": 5})]
)
def test_corrupt_or_malformed_entry_is_ignored(tmp_path: Path, content: str) -> None:
    c = InputCache(tmp_path, "k")
    c.dir.mkdir()
    c.path("abc").write_text(content, encoding="utf-8")
    assert c.load("abc") is None


def test_an_entry_edited_on_disk_into_a_failed_side_is_not_trusted(tmp_path: Path) -> None:
    c = InputCache(tmp_path, "k")
    c.store("abc", _side())
    bad = _side()
    bad["render"]["failed_pages"] = [1]
    c.path("abc").write_text(json.dumps(bad), encoding="utf-8")
    assert c.load("abc") is None


def _mut(fn: Any) -> dict[str, Any]:
    s = _side()
    fn(s)
    return s


@pytest.mark.parametrize(
    "side",
    [
        _mut(lambda s: s["render"].update(failed_pages=[2])),
        _mut(lambda s: s["render"].update(sizes=[[200, 200], None])),
        _mut(lambda s: s["text"]["pdfminer"].update(error_pages=[1])),
        _mut(lambda s: s["text"]["pdftotext"].update(error_pages=[1])),
        _mut(lambda s: s["text"]["pdftotext"].update(hashes=["h"])),
        _mut(lambda s: s["qpdf"].update(status="error", exit_code=2)),
        _mut(lambda s: s["structure"].update(content_parse_errors=1)),
        _mut(lambda s: s["structure"].update(depth_cap_hits=1)),
        _mut(lambda s: s.update(poppler=None)),
        _mut(lambda s: s.update(poppler=3)),
        _mut(lambda s: s["render"].update(hashes=["r"])),
    ],
)
def test_a_side_with_any_failure_is_not_stored(tmp_path: Path, side: dict[str, Any]) -> None:
    c = InputCache(tmp_path, "k")
    assert not is_clean(side)
    assert not c.store("abc", side)
    assert not c.dir.exists() or list(c.dir.iterdir()) == []


def test_qpdf_warnings_are_not_a_failure() -> None:
    s = _side()
    s["qpdf"] = {"exit_code": 3, "status": "warnings", "warnings": 1, "messages": ["w"]}
    assert is_clean(s)


# --- through the worker (needs poppler and qpdf) ------------------------------------------

needs_tools = [pytest.mark.needs_pdftoppm, pytest.mark.needs_qpdf]


class _Idle:
    """Changes nothing, so the pipeline copies the input byte for byte."""

    name = "idle"

    def apply(self, pdf: object, ctx: object = None) -> PassResult:
        del pdf, ctx
        return PassResult()


@pytest.fixture
def test_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(passes_mod.REGISTRY, "idle", _Idle)  # type: ignore[arg-type]
    for name, fn in (
        ("change-char", _change_char),
        ("add-pixel", _add_pixel),
        ("drop-struct", _drop_struct_tree),
        ("noop", lambda _pdf: None),
    ):
        monkeypatch.setitem(passes_mod.REGISTRY, name, lambda n=name, f=fn: _Edit(n, f))  # type: ignore[misc]


def _job(
    tmp: Path, src: Path, names: list[str], cache: Path | None, key: str = "k"
) -> dict[str, Any]:
    tmp.mkdir(parents=True, exist_ok=True)
    job: dict[str, Any] = {
        "id": "t",
        "input": str(src),
        "output": str(tmp / "out.pdf"),
        "passes": names,
        "dpi": 72,
        "diffs_dir": str(tmp / "diffs"),
        "scratch": str(tmp / "scratch"),
    }
    if cache is not None:
        job["input_cache"] = {"dir": str(cache), "key": key}
    return job


def _comparable(res: dict[str, Any]) -> dict[str, Any]:
    """Everything except wall times, the cache flag and the hash of a rewritten output."""
    r = copy.deepcopy(res)
    r.pop("times")
    r.pop("input_cached")
    r.pop("sha256_out")  # saving writes a fresh /ID, so the bytes differ between runs
    return r


def _done(res: dict[str, Any]) -> dict[str, Any]:
    same = {"compliant": False, "rules": {"5-1": 1}}
    return finalize_file(res, dict(same), dict(same))


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
@pytest.mark.parametrize("pass_name", ["noop", "change-char", "add-pixel"])
def test_cached_and_uncached_runs_give_identical_results(
    tmp_path: Path, test_passes: None, pass_name: str
) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello world", "page two"])
    cache = tmp_path / "cache"
    fresh = process(_job(tmp_path / "a", src, [pass_name], None))
    miss = process(_job(tmp_path / "b", src, [pass_name], cache))
    hit = process(_job(tmp_path / "c", src, [pass_name], cache))
    assert (fresh["input_cached"], miss["input_cached"], hit["input_cached"]) == (
        False,
        False,
        True,
    )
    assert _comparable(fresh) == _comparable(miss) == _comparable(hit)
    assert _done(hit)["category"] == _done(fresh)["category"]
    assert len(list((cache / "k").iterdir())) == 1


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
@pytest.mark.parametrize(
    ("pass_name", "kind", "tagged"),
    [
        ("change-char", "text", False),
        ("add-pixel", "visual", False),
        ("drop-struct", "structure", True),
    ],
)
def test_damage_is_still_caught_when_the_input_is_cached(
    tmp_path: Path, test_passes: None, pass_name: str, kind: str, tagged: bool
) -> None:
    del test_passes
    if tagged:
        src = make_tagged_pdf(tmp_path / "in.pdf", [0, 1], [0, 1])
    else:
        src = make_text_pdf(tmp_path / "in.pdf", ["hello world"])
    cache = tmp_path / "cache"
    process(_job(tmp_path / "warm", src, ["noop"], cache))  # fills the cache
    res = process(_job(tmp_path / "hit", src, [pass_name], cache))
    assert res["input_cached"] is True
    done = _done(res)
    assert done["category"] == "regressed", done.get("error")
    assert done["regressions"][kind]
    if kind == "visual":
        # the pixels were rendered again for the images although the input side was cached
        assert (tmp_path / "hit" / "diffs" / "page0001-diff.png").is_file()


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_identical_output_is_still_measured_when_the_input_is_cached(
    tmp_path: Path, test_passes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    cache = tmp_path / "cache"
    process(_job(tmp_path / "warm", src, ["idle"], cache))
    calls: list[Path] = []
    real = render.render_side

    def spy(pdf: Path, *a: Any, **k: Any) -> Any:
        calls.append(pdf)
        return real(pdf, *a, **k)

    monkeypatch.setattr(render, "render_side", spy)
    res = process(_job(tmp_path / "hit", src, ["idle"], cache))
    assert res["bytes_identical"] and res["input_cached"]
    assert calls == [tmp_path / "hit" / "out.pdf"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_a_different_key_misses(tmp_path: Path, test_passes: None) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    cache = tmp_path / "cache"
    process(_job(tmp_path / "a", src, ["noop"], cache, key="old"))
    assert process(_job(tmp_path / "b", src, ["noop"], cache, key="old"))["input_cached"]
    assert not process(_job(tmp_path / "c", src, ["noop"], cache, key="new"))["input_cached"]
    assert (cache / "new").is_dir()


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_a_failed_input_side_is_not_stored(
    tmp_path: Path, test_passes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    cache = tmp_path / "cache"
    monkeypatch.setattr(render, "which", lambda _n: shutil.which("false") or "false")
    res = process(_job(tmp_path / "a", src, ["noop"], cache))
    assert res["render"]["failed_pages_in"] == [1]
    assert not cache.exists() or list(cache.rglob("*.json")) == []


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_an_extractor_error_on_the_input_is_not_stored(
    tmp_path: Path, test_passes: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    del test_passes

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(text, "PDFDocument", boom)
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    cache = tmp_path / "cache"
    process(_job(tmp_path / "a", src, ["noop"], cache))
    assert list(cache.rglob("*.json")) == []


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_zero_passes_never_reads_or_writes_the_cache(tmp_path: Path) -> None:
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    cache = tmp_path / "cache"
    fresh = process(_job(tmp_path / "a", src, [], None))
    # a poisoned entry: well formed and clean, but wrong. A run that read it would report damage
    from bench.manifest import sha256_file

    poison = _side(pages=1)
    poison["render"]["hashes"] = ["poisoned"]
    InputCache(cache, "k").store(sha256_file(src), poison)
    res = process(_job(tmp_path / "b", src, [], cache))
    assert res["input_cached"] is False
    assert _comparable(res) == _comparable(fresh)
    assert _done(res)["category"] == "unchanged"
    # and it wrote nothing new either
    assert [p.name for p in (cache / "k").iterdir()] == [f"{sha256_file(src)}.json"]
    assert json.loads((cache / "k" / f"{sha256_file(src)}.json").read_text())["render"][
        "hashes"
    ] == ["poisoned"]


@pytest.mark.needs_pdftoppm
@pytest.mark.needs_qpdf
def test_a_corrupt_entry_is_measured_again_and_replaced(tmp_path: Path, test_passes: None) -> None:
    del test_passes
    src = make_text_pdf(tmp_path / "in.pdf", ["hello"])
    cache = tmp_path / "cache"
    first = process(_job(tmp_path / "a", src, ["noop"], cache))
    (entry,) = (cache / "k").iterdir()
    entry.write_text("{corrupt", encoding="utf-8")
    again = process(_job(tmp_path / "b", src, ["noop"], cache))
    assert again["input_cached"] is False
    assert _comparable(again) == _comparable(first)
    assert json.loads(entry.read_text(encoding="utf-8"))["pages"] == 1
    assert process(_job(tmp_path / "c", src, ["noop"], cache))["input_cached"] is True

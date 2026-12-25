"""Per-file worker. Runs in its own subprocess: ``python -m bench.worker <job.json>``.

The job file holds ``{id, input, output, passes, dpi, diffs_dir, scratch, result, rlimit_as}``
and, when the input cache is on, ``input_cache: {dir, key}``. ``measure_only`` skips the
pipeline and measures the output that is already there. The result is written as JSON to
the ``result`` path, never to stdout. A file the pipeline refuses (``Rejected``) yields
``{id, rejected: <reason>}`` and nothing else.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from collections.abc import Callable
from functools import partial
from itertools import zip_longest
from pathlib import Path
from typing import Any

from bench import passes as passes_mod
from bench import render
from bench.compare import compare_hashes, sha256_hex
from bench.inputcache import EXTRACTORS, InputCache
from bench.manifest import sha256_file
from bench.qpdfcheck import qpdf_check
from bench.structure import inspect_pdf
from bench.text import error_pages, pdfminer_page_texts, pdftotext_page_texts
from bench.tools import MEMORY_LIMITS, poppler_page_count
from pdfremedy.core.model import Rejected
from pdfremedy.core.pipeline import run_pipeline

FONTS = "fonts"  # the one pass that may change the look of a page


def _set_limits(rlimit_as: int) -> None:
    if not MEMORY_LIMITS:
        return
    import resource

    # Soft limit only: children set their own explicit limit (bench.tools.EXTERNAL_TOOL_AS).
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    resource.setrlimit(resource.RLIMIT_AS, (rlimit_as, hard))


class _Timer:
    def __init__(self) -> None:
        self.steps: dict[str, float] = {}

    def run(self, name: str, fn: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return fn()
        finally:
            self.steps[name] = round(time.perf_counter() - t0, 4)


def _input_cache(job: dict[str, Any]) -> InputCache | None:
    """The cache named in the job, if the runner enabled it. The runner computes the key once."""
    spec = job.get("input_cache")
    return InputCache(Path(spec["dir"]), spec["key"]) if spec else None


def measure_side(path: Path, label: str, dpi: int, scratch: Path, timer: _Timer) -> dict[str, Any]:
    """Everything measured on one PDF by itself. ``label`` is ``in`` or ``out``.

    The result is plain JSON and is what the input cache stores, so a cached side and a fresh
    one go through the same comparison code.
    """
    pages, structure = timer.run(f"structure_{label}", lambda: inspect_pdf(path))
    poppler = timer.run(f"pdfinfo_{label}", lambda: poppler_page_count(path))
    qpdf = timer.run(f"qpdf_{label}", lambda: qpdf_check(path))
    # Render up to the larger of the two counts so a disagreement cannot hide pages.
    count = max(pages, poppler or 0)
    rendered = timer.run(f"render_{label}", lambda: render.render_side(path, count, dpi, scratch))
    extractors: dict[str, Callable[[Path], list[str]]] = {
        "pdfminer": pdfminer_page_texts,
        "pdftotext": pdftotext_page_texts,
    }
    texts: dict[str, Any] = {}
    for name, fn in extractors.items():
        pages_text: list[str] = timer.run(f"text_{name}_{label}", partial(fn, path))
        texts[name] = {
            "hashes": [sha256_hex(t.encode("utf-8")) for t in pages_text],
            "error_pages": error_pages(pages_text),
        }
    return {
        "pages": pages,
        "poppler": poppler,
        "structure": structure.to_json(),
        "qpdf": qpdf.to_json(),
        "render": rendered.to_json(),
        "text": texts,
    }


def fonts_only(
    src: Path, side_in: dict[str, Any], dpi: int, scratch: Path, timer: _Timer
) -> tuple[Path, dict[str, Any], list[int]] | None:
    """The input with only its missing fonts embedded, when the ``fonts`` pass changes it.

    A new font cannot render to the same pixels, so for those files this is what the output is
    compared with: every difference that another pass makes still counts. Returns its path, the
    input side with the render and the pdfminer text of that file, and the pages (from 1) where
    the fonts alone changed a word that pdfminer reads. ``pdftotext`` is still compared with the
    untouched input (docs/decisions/0015).
    """
    ref = scratch / "fonts-only.pdf"
    made = timer.run(
        "fonts_only", lambda: run_pipeline(passes_mod.build_passes(["fonts"]), src, ref)
    )
    if not made.changed:
        return None
    count = max(side_in["pages"], side_in["poppler"] or 0)
    rendered = timer.run("render_ref", lambda: render.render_side(ref, count, dpi, scratch))
    before: list[str] = timer.run("words_in", lambda: pdfminer_page_texts(src))
    after: list[str] = timer.run("words_ref", lambda: pdfminer_page_texts(ref))
    lost = [
        i
        for i, (a, b) in enumerate(zip_longest(before, after), 1)
        if a is None or b is None or sorted(a.split()) != sorted(b.split())
    ]
    text = {
        "hashes": [sha256_hex(t.encode("utf-8")) for t in after],
        "error_pages": error_pages(after),
    }
    side = {
        **side_in,
        "render": rendered.to_json(),
        "text": {**side_in["text"], "pdfminer": text},
    }
    return ref, side, lost


def process(job: dict[str, Any]) -> dict[str, Any]:
    t_start = time.perf_counter()
    src = Path(job["input"])
    dst = Path(job["output"])
    dpi = int(job["dpi"])
    timer = _Timer()
    out: dict[str, Any] = {"id": job["id"]}

    names = list(job["passes"])
    # ``measure_only``: compare an output that already exists (a declared one) with its input.
    if not job.get("measure_only"):
        try:
            pipe = timer.run(
                "pipeline", lambda: run_pipeline(passes_mod.build_passes(names), src, dst)
            )
        except Rejected as exc:
            return {"id": job["id"], "rejected": str(exc)}
        # Counts only. The notes quote the document, and results are committed.
        # ``Any`` until run_pipeline returns core.model.PassResult (changes / pending tuples).
        results: dict[str, Any] = dict(pipe.results)
        out["pipeline"] = {
            "changed": pipe.changed,
            "passes": {
                name: {"n_changes": len(r.changes), "n_pending": len(r.pending)}
                for name, r in results.items()
            },
        }
    in_sha, out_sha = sha256_file(src), sha256_file(dst)
    out["bytes_identical"] = in_sha == out_sha
    out["sha256_in"], out["sha256_out"] = in_sha, out_sha

    # The input side is measured once per (input, tool versions, settings) and reused, but only
    # when passes ran: the zero-pass control always measures both sides fresh.
    scratch = Path(job["scratch"])
    scratch.mkdir(parents=True, exist_ok=True)
    cache = _input_cache(job) if names else None
    side_in = timer.run("input_cache_load", lambda: cache.load(in_sha)) if cache else None
    out["input_cached"] = side_in is not None
    if side_in is None:
        side_in = measure_side(src, "in", dpi, scratch, timer)
        if cache:
            cache.store(in_sha, side_in)
    side_out = measure_side(dst, "out", dpi, scratch, timer)

    out["pages"] = side_in["pages"]
    out["page_counts"] = {
        "in": {"pikepdf": side_in["pages"], "poppler": side_in["poppler"]},
        "out": {"pikepdf": side_out["pages"], "poppler": side_out["poppler"]},
    }
    out["structure"] = {"before": side_in["structure"], "after": side_out["structure"]}
    out["qpdf"] = {"before": side_in["qpdf"], "after": side_out["qpdf"]}

    look = src
    if FONTS in names and not out["bytes_identical"]:
        reference = fonts_only(src, side_in, dpi, scratch, timer)
        if reference is not None:
            look, side_in, lost = reference
            out["fonts_only"] = {"pages_with_other_words": lost}

    r_in, r_out = (render.RenderSide.from_json(s["render"]) for s in (side_in, side_out))
    comp, counters = render.compare_sides(r_in, r_out)
    diffs = Path(job["diffs_dir"]) if job.get("diffs_dir") else None
    if comp.differing and diffs is not None:
        timer.run(
            "render_diff_images",
            lambda: render.save_diff_pages(
                look, dst, len(r_in.hashes), len(r_out.hashes), comp.differing, dpi, diffs, scratch
            ),
        )
    out["render"] = {
        **comp.to_json(),
        "size_mismatch_pages": counters["size_mismatch"],
        "failed_pages_in": counters["failed_pages_in"],
        "failed_pages_out": counters["failed_pages_out"],
        "dpi": dpi,
    }

    out["text"] = {
        name: {
            **compare_hashes(
                side_in["text"][name]["hashes"], side_out["text"][name]["hashes"]
            ).to_json(),
            "error_pages_in": side_in["text"][name]["error_pages"],
            "error_pages_out": side_out["text"][name]["error_pages"],
        }
        for name in EXTRACTORS
    }

    out["times"] = {
        "total_s": round(time.perf_counter() - t_start, 4),
        "steps": timer.steps,
    }
    return out


def main(argv: list[str]) -> int:
    job = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    _set_limits(int(job.get("rlimit_as", 2 * 1024**3)))
    result_path = Path(job["result"])
    try:
        res = process(job)
    except BaseException as exc:
        res = {
            "id": job["id"],
            "error": f"{type(exc).__name__}: {exc}",
            "traceback": traceback.format_exc()[-2000:],
        }
    tmp = result_path.with_suffix(".tmp")
    tmp.write_text(json.dumps(res), encoding="utf-8")
    tmp.replace(result_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

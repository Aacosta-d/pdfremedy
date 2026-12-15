"""Per-file worker. Runs in its own subprocess: ``python -m bench.worker <job.json>``.

The job file holds ``{id, input, output, passes, dpi, diffs_dir, scratch, result,
rlimit_as}``. The result is written as JSON to the ``result`` path, never to stdout.
A file the pipeline refuses (``Rejected``) yields ``{id, rejected: <reason>}`` and nothing else.
"""

from __future__ import annotations

import json
import sys
import time
import traceback
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from bench import passes as passes_mod
from bench.manifest import sha256_file
from bench.qpdfcheck import qpdf_check
from bench.render import compare_renders
from bench.structure import inspect_pdf
from bench.text import compare_texts, error_pages, pdfminer_page_texts, pdftotext_page_texts
from bench.tools import MEMORY_LIMITS, poppler_page_count
from pdfremedy.core.model import Rejected
from pdfremedy.core.pipeline import run_pipeline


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


def process(job: dict[str, Any]) -> dict[str, Any]:
    t_start = time.perf_counter()
    src = Path(job["input"])
    dst = Path(job["output"])
    dpi = int(job["dpi"])
    timer = _Timer()
    out: dict[str, Any] = {"id": job["id"]}

    names = list(job["passes"])
    try:
        pipe = timer.run("pipeline", lambda: run_pipeline(passes_mod.build_passes(names), src, dst))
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

    (pages_in, st_in) = timer.run("structure_in", lambda: inspect_pdf(src))
    (pages_out, st_out) = timer.run("structure_out", lambda: inspect_pdf(dst))
    pop_in = timer.run("pdfinfo_in", lambda: poppler_page_count(src))
    pop_out = timer.run("pdfinfo_out", lambda: poppler_page_count(dst))
    out["pages"] = pages_in
    out["page_counts"] = {
        "in": {"pikepdf": pages_in, "poppler": pop_in},
        "out": {"pikepdf": pages_out, "poppler": pop_out},
    }
    # Render up to the larger of the two counts so a disagreement cannot hide pages.
    render_in = max(pages_in, pop_in or 0)
    render_out = max(pages_out, pop_out or 0)
    out["structure"] = {"before": st_in.to_json(), "after": st_out.to_json()}

    out["qpdf"] = {
        "before": timer.run("qpdf_in", lambda: qpdf_check(src)).to_json(),
        "after": timer.run("qpdf_out", lambda: qpdf_check(dst)).to_json(),
    }

    scratch = Path(job["scratch"])
    scratch.mkdir(parents=True, exist_ok=True)
    diffs = Path(job["diffs_dir"]) if job.get("diffs_dir") else None
    comp, counters = timer.run(
        "render",
        lambda: compare_renders(src, dst, render_in, render_out, dpi, diffs, scratch),
    )
    render = comp.to_json()
    render["size_mismatch_pages"] = counters["size_mismatch"]
    render["failed_pages_in"] = counters["failed_pages_in"]
    render["failed_pages_out"] = counters["failed_pages_out"]
    render["dpi"] = dpi
    out["render"] = render

    text: dict[str, Any] = {}
    extractors: dict[str, Callable[[Path], list[str]]] = {
        "pdfminer": pdfminer_page_texts,
        "pdftotext": pdftotext_page_texts,
    }
    for name, fn in extractors.items():
        a: list[str] = timer.run(f"text_{name}_in", partial(fn, src))
        b: list[str] = timer.run(f"text_{name}_out", partial(fn, dst))
        text[name] = compare_texts(a, b).to_json()
        text[name]["error_pages_in"] = error_pages(a)
        text[name]["error_pages_out"] = error_pages(b)
    out["text"] = text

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

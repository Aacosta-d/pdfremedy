"""Per-file worker. Runs in its own subprocess: ``python -m bench.worker <job.json>``.

The job file holds ``{id, input, output, passes, dpi, diffs_dir, scratch, result,
rlimit_as}``. The result is written as JSON to the ``result`` path, never to stdout.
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
from bench.text import compare_texts, pdfminer_page_texts, pdftotext_page_texts
from pdfremedy.core.pipeline import run_pipeline


def _set_limits(rlimit_as: int) -> None:
    try:
        import resource
    except ImportError:  # Windows
        return
    resource.setrlimit(resource.RLIMIT_AS, (rlimit_as, rlimit_as))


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
    pipe = timer.run("pipeline", lambda: run_pipeline(passes_mod.build_passes(names), src, dst))
    out["pipeline"] = {
        "changed": pipe.changed,
        "notes": {k: v.notes for k, v in pipe.results.items()},
    }
    in_sha, out_sha = sha256_file(src), sha256_file(dst)
    out["bytes_identical"] = in_sha == out_sha
    out["sha256_in"], out["sha256_out"] = in_sha, out_sha

    (pages_in, st_in) = timer.run("structure_in", lambda: inspect_pdf(src))
    (pages_out, st_out) = timer.run("structure_out", lambda: inspect_pdf(dst))
    out["pages"] = pages_in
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
        lambda: compare_renders(src, dst, pages_in, pages_out, dpi, diffs, scratch),
    )
    render = comp.to_json()
    render["size_mismatch_pages"] = counters["size_mismatch"]
    render["render_failures_in"] = counters["failures_in"]
    render["render_failures_out"] = counters["failures_out"]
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

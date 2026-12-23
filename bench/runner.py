"""Orchestration of a bench run."""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bench import paths, verapdf
from bench.inputcache import cache_key
from bench.manifest import (
    Entry,
    manifest_sha256,
    read_manifest,
    read_quarantine,
    sha256_file,
    verify_entries,
)
from bench.metrics import aggregate
from bench.passes import parse_passes, passes_label
from bench.results import NOT_EVALUATED, finalize_file, has_regression
from bench.text import laparams_dict
from bench.tools import tool_versions
from pdfremedy import declare, isolated
from pdfremedy.core.guards import Limits
from pdfremedy.core.model import Options
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.fixes.pdfua_id import PdfUaIdPass

SCHEMA_VERSION = 1
# Guards against hung tools only. The slowest corpus file (2,008 pages) took more than
# 3600 s with 6 workers running in parallel, so the limit sits well above that.
DEFAULT_TIMEOUT = 7200.0
RLIMIT_AS = 2 * 1024**3


@dataclass
class RunConfig:
    passes: str = "none"
    limit: int | None = None
    jobs: int = 4
    dpi: int = 72
    out_dir: Path = paths.RESULTS_DIR
    manifest: Path = paths.MANIFEST
    pdf_dir: Path = paths.PDF_DIR
    work_dir: Path = paths.WORK_DIR
    quarantine: Path = paths.QUARANTINE
    timeout: float = DEFAULT_TIMEOUT
    keep_outputs: bool = False
    max_unavailable: float = 0.0
    input_cache: bool = True
    declare: bool = False


def git_info() -> dict[str, Any]:
    def g(*args: str) -> str | None:
        try:
            r = subprocess.run(
                ["git", *args],
                capture_output=True,
                text=True,
                timeout=30,
                cwd=paths.ROOT,
                check=True,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip()

    commit = g("rev-parse", "HEAD")
    if commit is None:
        return {"commit": None, "short": "nogit", "dirty": None}
    status = g("status", "--porcelain", "--untracked-files=no")
    return {"commit": commit, "short": commit[:7], "dirty": bool(status)}


def run_worker(job: dict[str, Any], job_file: Path, timeout: float) -> dict[str, Any]:
    """Run one file in a worker subprocess, killing it on timeout."""
    job_file.write_text(json.dumps(job), encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(paths.ROOT) + os.pathsep + str(paths.ROOT / "src")
    cmd = [sys.executable, "-P", "-m", "bench.worker", str(job_file)]
    posix = os.name == "posix"
    proc = subprocess.Popen(
        cmd,
        cwd=job_file.parent,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=posix,
    )
    try:
        _, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if posix:
            import signal

            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
        proc.communicate()
        return {"id": job["id"], "error": f"timeout after {timeout:.0f}s"}
    result = Path(job["result"])
    if result.is_file():
        return json.loads(result.read_text(encoding="utf-8"))
    tail = err.decode("utf-8", "replace")[-500:]
    return {"id": job["id"], "error": f"worker crashed (exit {proc.returncode}): {tail}"}


def _utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def run_bench(cfg: RunConfig, log: Callable[[str], None] = print) -> tuple[dict[str, Any], Path]:
    """Run the full bench. Returns (results dict, path written)."""
    t_wall = time.perf_counter()
    started = _utc_now()
    names = parse_passes(cfg.passes)
    label = passes_label(names)
    git = git_info()
    if cfg.declare:
        label += "-declare"  # never overwrites the results of a run without it
    run_id = f"{started:%Y%m%dT%H%M%SZ}-{label}"
    work = cfg.work_dir / run_id
    out_dir_files = work / "out"
    job_dir = work / "jobs"
    diffs_root = work / "diffs"
    for d in (out_dir_files, job_dir, work / "scratch"):
        d.mkdir(parents=True, exist_ok=True)

    # Versions are read once here, not in each worker. They also form the input cache key.
    versions = tool_versions()
    # The zero-pass run is the bench's control: it always measures both sides fresh.
    use_cache = cfg.input_cache and bool(names)
    input_cache = (
        {
            "dir": str((cfg.work_dir / "cache" / "input").resolve()),
            "key": cache_key(versions, cfg.dpi, laparams_dict()),
        }
        if use_cache
        else None
    )

    entries = read_manifest(cfg.manifest)
    quarantined = read_quarantine(cfg.quarantine)
    status = verify_entries(entries, cfg.pdf_dir)
    unavailable: dict[str, str] = {}
    todo: list[Entry] = []
    for e in entries:
        if e.id in quarantined:
            continue
        if status[e.id] != "ok":
            unavailable[e.id] = status[e.id]
        else:
            todo.append(e)
    if cfg.limit is not None:
        todo = todo[: cfg.limit]
    log(
        f"manifest: {len(entries)} entries, {len(todo)} to run, "
        f"{len(unavailable)} unavailable, {len(quarantined)} quarantined"
    )

    def one(e: Entry, measure_only: bool = False) -> tuple[str, dict[str, Any]]:
        job: dict[str, Any] = {
            "id": e.id,
            "input": str((cfg.pdf_dir / e.path).resolve()),
            "output": str((out_dir_files / f"{e.id}.pdf").resolve()),
            "passes": names,
            "dpi": cfg.dpi,
            "diffs_dir": str((diffs_root / e.id).resolve()),
            "scratch": str((work / "scratch" / e.id).resolve()),
            "result": str((job_dir / f"{e.id}.result.json").resolve()),
            "rlimit_as": RLIMIT_AS,
        }
        if input_cache is not None:
            job["input_cache"] = input_cache
        if measure_only:
            job["measure_only"] = True
        try:
            res = run_worker(job, job_dir / f"{e.id}.job.json", cfg.timeout)
        finally:
            shutil.rmtree(work / "scratch" / e.id, ignore_errors=True)
        return e.id, res

    raw: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=max(1, cfg.jobs)) as pool:
        # Largest files first so the long tail does not leave workers idle at the end.
        by_size = sorted(todo, key=lambda e: e.size_bytes, reverse=True)
        for i, (eid, res) in enumerate(pool.map(one, by_size), 1):
            raw[eid] = res
            if i % 20 == 0 or i == len(todo):
                log(f"  workers: {i}/{len(todo)} done")

    # veraPDF over inputs and outputs, batched and cached by sha256.
    vera_version = verapdf.version()
    cache = verapdf.Cache(cfg.work_dir / "cache", vera_version)
    to_validate: dict[str, Path] = {}
    for e in todo:
        r = raw[e.id]
        if "error" in r or "rejected" in r:
            continue
        to_validate.setdefault(r["sha256_in"], (cfg.pdf_dir / e.path).resolve())
        to_validate.setdefault(r["sha256_out"], (out_dir_files / f"{e.id}.pdf").resolve())
    log(f"veraPDF: validating {len(to_validate)} distinct files (cache: {cache.dir})")
    vera = verapdf.validate_many(to_validate, cache, jobs=min(cfg.jobs, 3))

    files: dict[str, dict[str, Any]] = {}
    for e in todo:
        r = raw[e.id]
        if "error" in r:
            files[e.id] = {
                "category": "error",
                "error": r["error"],
                "pages": 0,
                "times": {"total_s": 0.0, "steps": {}},
            }
            continue
        if "rejected" in r:
            files[e.id] = {
                "category": "rejected",
                "rejected": r["rejected"],
                "pages": 0,
                "times": {"total_s": 0.0, "steps": {}},
            }
            continue
        vin, vout = vera[r["sha256_in"]], vera[r["sha256_out"]]
        if isinstance(vin, str) or isinstance(vout, str):
            files[e.id] = {
                "category": "error",
                "error": vin if isinstance(vin, str) else str(vout),
                "pages": r["pages"],
                "times": r["times"],
            }
            continue
        del r["id"]
        files[e.id] = finalize_file(r, vin.to_json(), vout.to_json())

    declared: dict[str, int] = {}
    if cfg.declare:
        declared = _declare_outputs(
            {e.id: e for e in todo}, files, out_dir_files, cache, lambda e: one(e, True)[1], cfg
        )
        log(f"declared: {declared['declared']} of {declared['eligible']} eligible")

    wall = time.perf_counter() - t_wall
    metrics = aggregate(files, len(entries), unavailable, quarantined, wall)
    if cfg.declare:
        metrics["declared"] = declared
    sanity = sanity_checks(files, names, len(todo))

    result = {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "timestamp_utc": started.isoformat(timespec="seconds"),
        "git": {"commit": git["commit"], "dirty": git["dirty"]},
        "tools": versions,
        "settings": {
            "passes": names,
            "dpi": cfg.dpi,
            "jobs": cfg.jobs,
            "limit": cfg.limit,
            "input_cache": use_cache,
            **({"declare": True} if cfg.declare else {}),
            "max_unavailable": cfg.max_unavailable,
            "veraPDF": {
                "flavour": verapdf.FLAVOUR,
                "xmx": verapdf.DEFAULT_XMX,
                "retry_xmx": verapdf.RETRY_XMX,
            },
            "pdfminer_laparams": laparams_dict(),
            "pdftotext": "-raw -enc UTF-8, pages split on form feed, line endings normalized",
            "worker_timeout_s": cfg.timeout,
            "worker_rlimit_as_bytes": RLIMIT_AS,
        },
        "manifest": {"sha256": manifest_sha256(cfg.manifest), "entries": len(entries)},
        "sanity": sanity,
        "metrics": metrics,
        "unavailable": unavailable,
        "quarantined": quarantined,
        "files": files,
    }
    suffix = f"-{cfg.dpi}dpi" if cfg.dpi != 72 else ""
    cfg.out_dir.mkdir(parents=True, exist_ok=True)
    out_path = cfg.out_dir / f"{started:%Y-%m-%d}-{git['short']}-{label}{suffix}.json"
    fd, tmp_name = tempfile.mkstemp(dir=cfg.out_dir, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(result, f, indent=1, sort_keys=False)
        f.write("\n")
    Path(tmp_name).replace(out_path)

    if not cfg.keep_outputs:
        shutil.rmtree(out_dir_files, ignore_errors=True)
    shutil.rmtree(job_dir, ignore_errors=True)
    shutil.rmtree(work / "scratch", ignore_errors=True)
    if diffs_root.exists() and not any(diffs_root.iterdir()):
        diffs_root.rmdir()
    return result, out_path


def _declare_outputs(
    entries: dict[str, Entry],
    files: dict[str, dict[str, Any]],
    out_dir: Path,
    cache: verapdf.Cache,
    remeasure: Callable[[Entry], dict[str, Any]],
    cfg: RunConfig,
) -> dict[str, int]:
    """Do to the outputs what ``pdfremedy fix`` does after veraPDF, and measure the declared
    ones again. ``files`` is updated in place."""

    def run(src: Path, dst: Path) -> PipelineResult:
        return isolated.run_isolated(
            [PdfUaIdPass()], src, dst, options=Options(), limits=Limits(), timeout=isolated.AUTO
        )

    copies: dict[str, Path] = {}  # file id -> declared copy
    n_eligible = 0
    for eid, f in files.items():
        if f["category"] in NOT_EVALUATED:
            continue
        passes = f["pipeline"]["passes"]
        if not declare.eligible(
            f["vera"]["after"]["rules"],
            pending=any(p["n_pending"] for p in passes.values()),
            tagged=passes.get("tag-basic", {}).get("n_changes", 0) > 0,
        ):
            continue
        n_eligible += 1
        copy = declare.write_copy(out_dir / f"{eid}.pdf", run)
        if copy is not None:
            copies[eid] = copy
    shas = {eid: sha256_file(p) for eid, p in copies.items()}
    vera = verapdf.validate_many(
        {shas[eid]: p for eid, p in copies.items()}, cache, jobs=min(cfg.jobs, 3)
    )
    n_declared = 0
    for eid, copy in copies.items():
        after = vera[shas[eid]]
        if isinstance(after, str) or not after.compliant or after.rules:
            copy.unlink()
            continue
        copy.replace(out_dir / f"{eid}.pdf")
        old = files[eid]
        new = remeasure(entries[eid])
        if "error" in new:
            files[eid] = {**old, "category": "error", "error": new["error"]}
            continue
        del new["id"]
        new["pipeline"] = {
            "changed": True,
            "passes": {**old["pipeline"]["passes"], declare.NAME: {"n_changes": 1, "n_pending": 0}},
        }
        new["declared"] = True
        files[eid] = finalize_file(new, old["vera"]["before"], after.to_json())
        n_declared += 1
    return {"eligible": n_eligible, "declared": n_declared}


def sanity_checks(files: dict[str, dict[str, Any]], names: list[str], n_todo: int) -> list[str]:
    """Return a list of failed sanity checks (empty is good)."""
    problems: list[str] = []
    evaluated = [f for f in files.values() if f["category"] not in NOT_EVALUATED]
    if n_todo == 0:
        problems.append("no files were run")
    if not names:
        bad = [k for k, f in files.items() if "bytes_identical" in f and not f["bytes_identical"]]
        if bad:
            problems.append(f"zero-pass output differs from input for {len(bad)} file(s)")
    short = [
        k
        for k, f in files.items()
        if f["category"] not in NOT_EVALUATED
        and f["render"]["pages_compared"] != min(f["render"]["pages_in"], f["render"]["pages_out"])
    ]
    if short:
        problems.append(f"{len(short)} file(s) compared fewer pages than they have")
    if any(f["render"]["pages_compared"] == 0 and f["pages"] > 0 for f in evaluated):
        problems.append("some file with pages compared zero rendered pages")
    return problems


def exit_code(result: dict[str, Any]) -> int:
    m = result["metrics"]
    if result["sanity"]:
        return 2
    d = m["denominators"]
    if d["errors"] or any(m["regressions"].values()):
        return 1
    if d["unavailable"] > result["settings"].get("max_unavailable", 0.0) * d["manifest_total"]:
        return 1
    return 0


def regression_files(result: dict[str, Any]) -> list[str]:
    return [
        k
        for k, f in result["files"].items()
        if "regressions" in f and has_regression(f["regressions"])
    ]

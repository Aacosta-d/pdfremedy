"""veraPDF invocation (batched), JSON parsing and a result cache."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from bench.tools import run, which

FLAVOUR = "ua1"
DEFAULT_XMX = "2g"
# A file that fails in its batch is retried alone with a larger heap. One ~2,300-page
# corpus catalog runs out of memory at 2g and validates at 4g. Batches keep 2g so three
# JVMs in parallel fit in RAM.
RETRY_XMX = "4g"
BATCH_SIZE = 20
BATCH_TIMEOUT = 900.0
SINGLE_TIMEOUT = 600.0


@dataclass(frozen=True)
class VeraResult:
    """Validation outcome for one file: failed rules as ``<clause>-<test>`` -> failedChecks."""

    compliant: bool
    rules: dict[str, int]

    @property
    def failed_checks(self) -> int:
        return sum(self.rules.values())

    def to_json(self) -> dict[str, Any]:
        return {"compliant": self.compliant, "rules": self.rules}

    @staticmethod
    def from_json(d: dict[str, Any]) -> VeraResult:
        return VeraResult(bool(d["compliant"]), {str(k): int(v) for k, v in d["rules"].items()})


def parse_report(text: str) -> dict[str, VeraResult | str]:
    """Parse veraPDF JSON output. Maps the item name to a result, or to an error string."""
    jobs = cast("list[dict[str, Any]]", json.loads(text)["report"]["jobs"])
    out: dict[str, VeraResult | str] = {}
    for job in jobs:
        name = str(job["itemDetails"]["name"])
        results = cast("list[dict[str, Any]]", job.get("validationResult") or [])
        if not results:
            task = cast("dict[str, Any]", job.get("taskException") or job.get("taskResult") or {})
            out[name] = f"no validation result ({task.get('exceptionMessage', 'unknown')})"
            continue
        vr = results[0]
        rules: dict[str, int] = {}
        for rs in vr.get("details", {}).get("ruleSummaries", []):
            if rs.get("status") == "failed":
                rules[f"{rs['clause']}-{rs['testNumber']}"] = int(rs["failedChecks"])
        out[name] = VeraResult(bool(vr["compliant"]), rules)
    return out


def _env(xmx: str) -> dict[str, str]:
    env = dict(os.environ)
    # The launcher script passes $JAVA_OPTS straight to java.
    env["JAVA_OPTS"] = f"-Xmx{xmx}"
    return env


def run_batch(
    paths: Sequence[Path], xmx: str = DEFAULT_XMX, timeout: float = BATCH_TIMEOUT
) -> dict[str, VeraResult | str]:
    args = [
        which("verapdf"),
        "--flavour",
        FLAVOUR,
        "--format",
        "json",
        "--maxfailuresdisplayed",
        "1",
        "--",
        *[str(p) for p in paths],
    ]
    try:
        r = run(args, timeout=timeout, env=_env(xmx))
    except subprocess.TimeoutExpired:
        return {str(p): "veraPDF timeout" for p in paths}
    try:
        parsed = parse_report(r.stdout.decode("utf-8", "replace"))
    except (ValueError, KeyError):
        tail = r.stderr.decode("utf-8", "replace")[-200:]
        return {str(p): f"unparseable veraPDF output (exit {r.returncode}): {tail}" for p in paths}
    return {str(p): parsed.get(str(p), "missing from veraPDF output") for p in paths}


def version() -> str:
    r = run([which("verapdf"), "--version"], timeout=60)
    m = re.search(r"veraPDF\s+([\d.]+)", r.stdout.decode("utf-8", "replace"))
    return m.group(1) if m else "unknown"


class Cache:
    """On-disk cache keyed by (file sha256, veraPDF version, flavour)."""

    def __init__(self, root: Path, vera_version: str, flavour: str = FLAVOUR) -> None:
        self.dir = root / f"verapdf-{vera_version}-{flavour}"

    def get(self, sha: str) -> VeraResult | None:
        p = self.dir / f"{sha}.json"
        if not p.is_file():
            return None
        try:
            return VeraResult.from_json(json.loads(p.read_text(encoding="utf-8")))
        except (ValueError, KeyError):
            return None

    def put(self, sha: str, result: VeraResult) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = self.dir / f".{sha}.tmp"
        tmp.write_text(json.dumps(result.to_json()), encoding="utf-8")
        tmp.replace(self.dir / f"{sha}.json")


def validate_many(
    files: dict[str, Path],
    cache: Cache,
    jobs: int = 3,
    xmx: str = DEFAULT_XMX,
    batch_size: int = BATCH_SIZE,
) -> dict[str, VeraResult | str]:
    """Validate ``files`` (sha256 -> path), using the cache and batching the rest."""
    results: dict[str, VeraResult | str] = {}
    todo: list[tuple[str, Path]] = []
    for sha, path in files.items():
        hit = cache.get(sha)
        if hit is not None:
            results[sha] = hit
        else:
            todo.append((sha, path))

    batches = [todo[i : i + batch_size] for i in range(0, len(todo), batch_size)]

    def work(batch: list[tuple[str, Path]]) -> dict[str, VeraResult | str]:
        got = run_batch([p for _, p in batch], xmx)
        out: dict[str, VeraResult | str] = {}
        for sha, p in batch:
            res = got[str(p)]
            if isinstance(res, str) and "OutOfMemory" in res:
                # A big file can exhaust the batch heap: retry it alone with more memory.
                res = run_batch([p], RETRY_XMX, SINGLE_TIMEOUT)[str(p)]
            elif isinstance(res, str) and len(batch) > 1:
                # One bad file can sink a batch: retry it alone.
                res = run_batch([p], xmx, SINGLE_TIMEOUT)[str(p)]
            out[sha] = res
        return out

    if batches:
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            for got in pool.map(work, batches):
                for sha, res in got.items():
                    results[sha] = res
                    if isinstance(res, VeraResult):
                        cache.put(sha, res)
    return results

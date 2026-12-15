from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench import verapdf
from bench.verapdf import Cache, VeraResult, parse_report

# Shape taken from real veraPDF 1.30.4 `--format json --maxfailuresdisplayed 1` output.
SAMPLE = {
    "report": {
        "buildInformation": {"releaseDetails": [{"id": "core", "version": "1.30.4"}]},
        "jobs": [
            {
                "itemDetails": {"name": "/x/a.pdf", "size": 10},
                "validationResult": [
                    {
                        "compliant": False,
                        "details": {
                            "passedRules": 100,
                            "failedRules": 2,
                            "ruleSummaries": [
                                {
                                    "ruleStatus": "FAILED",
                                    "clause": "5",
                                    "testNumber": 1,
                                    "status": "failed",
                                    "failedChecks": 1,
                                    "checks": [],
                                },
                                {
                                    "ruleStatus": "FAILED",
                                    "clause": "7.1",
                                    "testNumber": 3,
                                    "status": "failed",
                                    "failedChecks": 427,
                                    "checks": [],
                                },
                                {
                                    "ruleStatus": "PASSED",
                                    "clause": "7.2",
                                    "testNumber": 1,
                                    "status": "passed",
                                    "failedChecks": 0,
                                },
                            ],
                        },
                    }
                ],
            },
            {
                "itemDetails": {"name": "/x/b.pdf", "size": 10},
                "validationResult": [{"compliant": True, "details": {"ruleSummaries": []}}],
            },
            {
                "itemDetails": {"name": "/x/c.pdf", "size": 10},
                "taskResult": {"exceptionMessage": "boom"},
            },
        ],
    }
}


def test_parse_report() -> None:
    got = parse_report(json.dumps(SAMPLE))
    assert got["/x/a.pdf"] == VeraResult(False, {"5-1": 1, "7.1-3": 427})
    assert got["/x/b.pdf"] == VeraResult(True, {})
    err = got["/x/c.pdf"]
    assert isinstance(err, str)
    assert "boom" in err


def test_failed_checks_sum() -> None:
    assert VeraResult(False, {"5-1": 1, "7.1-3": 427}).failed_checks == 428


def test_cache_roundtrip_and_key(tmp_path: Path) -> None:
    c = Cache(tmp_path, "1.30.4")
    assert c.get("abc") is None
    r = VeraResult(False, {"5-1": 2})
    c.put("abc", r)
    assert c.get("abc") == r
    assert Cache(tmp_path, "1.30.5").get("abc") is None  # different version, different key
    assert Cache(tmp_path, "1.30.4", "ua2").get("abc") is None  # different flavour


def test_cache_ignores_corrupt_entry(tmp_path: Path) -> None:
    c = Cache(tmp_path, "1.30.4")
    c.dir.mkdir(parents=True)
    (c.dir / "abc.json").write_text("{not json", encoding="utf-8")
    assert c.get("abc") is None


def test_parse_report_reads_task_exception() -> None:
    # Shape veraPDF 1.30.4 emits when the JVM runs out of heap on an item.
    report = {
        "report": {
            "jobs": [
                {
                    "itemDetails": {"name": "/x/big.pdf", "size": 10},
                    "taskException": {
                        "exceptionMessage": "Exception: OutOfMemory caught when validating item"
                    },
                }
            ]
        }
    }
    err = parse_report(json.dumps(report))["/x/big.pdf"]
    assert isinstance(err, str)
    assert "OutOfMemory" in err


def test_failed_file_is_retried_alone_with_more_heap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[list[str], str]] = []

    def fake_run_batch(
        paths: list[Path], xmx: str = verapdf.DEFAULT_XMX, timeout: float = 0.0
    ) -> dict[str, VeraResult | str]:
        calls.append(([p.name for p in paths], xmx))
        if xmx == verapdf.RETRY_XMX:
            return {str(p): VeraResult(False, {"7.1-3": 1}) for p in paths}
        return {str(p): "no validation result (OutOfMemory)" for p in paths}

    monkeypatch.setattr(verapdf, "run_batch", fake_run_batch)
    cache = Cache(tmp_path / "cache", "1.30.4")
    got = verapdf.validate_many({"aa": tmp_path / "big.pdf"}, cache, jobs=1)
    assert got["aa"] == VeraResult(False, {"7.1-3": 1})
    assert calls == [(["big.pdf"], verapdf.DEFAULT_XMX), (["big.pdf"], verapdf.RETRY_XMX)]


def test_single_file_non_memory_failure_is_not_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_run_batch(
        paths: list[Path], xmx: str = verapdf.DEFAULT_XMX, timeout: float = 0.0
    ) -> dict[str, VeraResult | str]:
        calls.append(xmx)
        return {str(p): "no validation result (encrypted)" for p in paths}

    monkeypatch.setattr(verapdf, "run_batch", fake_run_batch)
    cache = Cache(tmp_path / "cache", "1.30.4")
    got = verapdf.validate_many({"aa": tmp_path / "locked.pdf"}, cache, jobs=1)
    assert isinstance(got["aa"], str)
    assert calls == [verapdf.DEFAULT_XMX]

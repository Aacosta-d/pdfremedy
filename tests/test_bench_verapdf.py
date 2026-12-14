from __future__ import annotations

import json
from pathlib import Path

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

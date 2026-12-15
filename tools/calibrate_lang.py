"""Compare language detection with the /Lang that PDFs already declare.

Usage: ``python tools/calibrate_lang.py <dir-of-pdfs> [--timeout SECONDS]``

Each file runs in its own subprocess with a timeout, since the PDFs are untrusted. Files
without a valid declared /Lang are skipped. Prints totals and the ids (file stems) where
the declared primary subtag and the detection disagree.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_CHILD = """
import json, sys
from pathlib import Path
import pikepdf
from pdfremedy.fixes import _langdetect
from pdfremedy.fixes.lang import existing_lang
p = Path(sys.argv[1])
with pikepdf.open(p) as pdf:
    declared = existing_lang(pdf)
    n = len(pdf.pages)
if declared is None:
    print(json.dumps({"declared": None}))
else:
    d = _langdetect.detect(p, n)
    print(json.dumps({"declared": declared, "detected": d.lang, "reason": d.reason}))
"""


def probe(path: Path, timeout: float) -> dict[str, object]:
    try:
        r = subprocess.run(  # noqa: S603
            [sys.executable, "-I", "-c", _CHILD, str(path)],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": "timeout"}
    if r.returncode != 0:
        return {"error": "crash"}
    return json.loads(r.stdout.strip().splitlines()[-1])  # type: ignore[no-any-return]


def main(argv: list[str]) -> int:
    root = Path(argv[1])
    timeout = float(argv[argv.index("--timeout") + 1]) if "--timeout" in argv else 300.0
    tot = {"declared": 0, "detected": 0, "abstained": 0, "agree": 0, "disagree": 0, "errors": 0}
    disagreements: list[str] = []
    for path in sorted(root.rglob("*.pdf")):
        res = probe(path, timeout)
        if "error" in res:
            tot["errors"] += 1
            continue
        if res["declared"] is None:
            continue
        tot["declared"] += 1
        if res["detected"] is None:
            tot["abstained"] += 1
            continue
        tot["detected"] += 1
        declared = str(res["declared"]).split("-")[0].lower()
        if declared == res["detected"]:
            tot["agree"] += 1
        else:
            tot["disagree"] += 1
            disagreements.append(
                f"{path.stem} declared={res['declared']} detected={res['detected']}"
            )
        print(path.stem, res, flush=True)
    print(json.dumps(tot))
    print("\n".join(disagreements))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))

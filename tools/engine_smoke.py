"""Run ``pdfremedy engine`` on one blank page and check the events. CI runs it on every OS.

Standard input stays open until the engine is done, because closing it cancels the job.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pikepdf


def main() -> int:
    command = shutil.which("pdfremedy")
    if command is None:
        print("pdfremedy is not on PATH")
        return 1
    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "smoke.pdf", Path(tmp) / "out" / "smoke.pdf"
        pdf = pikepdf.new()
        pdf.add_blank_page()
        pdf.save(src)
        job = {
            "protocol": 1,
            "action": "fix",
            "files": [{"id": "1", "input": str(src), "output": str(out)}],
            "lang": None,
            "answers": None,
            "report": str(Path(tmp) / "out" / "report.html"),
        }
        pipe = subprocess.PIPE
        with subprocess.Popen([command, "engine"], stdin=pipe, stdout=pipe) as proc:  # noqa: S603
            assert proc.stdin is not None and proc.stdout is not None  # noqa: S101
            proc.stdin.write(json.dumps(job).encode() + b"\n")
            proc.stdin.flush()
            events = []
            for line in proc.stdout:
                print(line.decode("ascii").rstrip())
                events.append(json.loads(line))
                if events[-1]["event"] in ("done", "error"):
                    break
            proc.stdin.close()
            code = proc.wait(timeout=60)
        names = [e["event"] for e in events]
        ok = names == ["hello", "start", "file", "done"] and code == 0 and out.is_file()
        ok = ok and events[2]["status"] != "failed"
    print("ok" if ok else f"failed: events {names}, exit {code}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

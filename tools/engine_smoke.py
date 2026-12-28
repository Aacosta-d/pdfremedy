"""Run ``pdfremedy engine`` on one blank page and check the events. CI runs it on every OS.

    python tools/engine_smoke.py [FOLDER]

FOLDER holds ``engine/`` and ``verapdf/`` as the desktop app carries them. Then that engine is
used, and its veraPDF must have checked the file.

Standard input stays open until the engine is done, because closing it cancels the job.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pikepdf


def main(bundle: Path | None) -> int:
    env = dict(os.environ)
    if bundle is None:
        command = shutil.which("pdfremedy")
    else:
        command = shutil.which("pdfremedy", path=str(bundle.resolve() / "engine"))
        env["PDFREMEDY_VERAPDF_HOME"] = str(bundle.resolve() / "verapdf")
    if command is None:
        print("pdfremedy was not found")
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
        errors = Path(tmp) / "errors.txt"
        with (
            errors.open("wb") as stderr,
            subprocess.Popen(  # noqa: S603
                [command, "engine"], stdin=pipe, stdout=pipe, stderr=stderr, env=env
            ) as proc,
        ):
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
        said = errors.read_text("utf-8", "replace").strip()
        if said:
            print(said)
        names = [e["event"] for e in events]
        ok = names == ["hello", "start", "file", "done"] and code == 0 and out.is_file()
        ok = ok and not said
        ok = ok and events[2]["status"] not in (
            ("failed",) if bundle is None else ("failed", "unchecked")
        )
    print("ok" if ok else f"failed: events {names}, exit {code}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]) if len(sys.argv) > 1 else None))

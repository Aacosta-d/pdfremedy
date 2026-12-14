"""pdfminer.six text extraction must be deterministic for the bench's exact comparison.

pdfminer's hierarchical layout analysis (``boxes_flow`` not None) breaks distance ties in
``group_textboxes`` by ``id()`` of the boxes, i.e. by memory address, so the text order of a
page can change between runs on identical bytes. The bench disables it.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from bench.text import LAPARAMS

ROOT = Path(__file__).resolve().parents[1]
CORPUS_FILE = next((ROOT / "bench" / "corpus" / "pdfs").glob("*/ac2467beb189d6ef.pdf"), None)


def test_hierarchical_layout_analysis_is_disabled() -> None:
    assert LAPARAMS.boxes_flow is None


@pytest.mark.skipif(CORPUS_FILE is None, reason="corpus file not downloaded")
def test_corpus_page_text_is_stable_across_processes() -> None:
    # This corpus file gave a different pdfminer text in 12 of 12 processes with boxes_flow=0.5.
    code = (
        "import hashlib, sys; from pathlib import Path; from bench.text import pdfminer_page_texts;"
        "p = Path(sys.argv[1]); h = lambda x: hashlib.sha256(x.encode()).hexdigest();"
        "t = [h(x) for x in pdfminer_page_texts(p)]; u = [h(x) for x in pdfminer_page_texts(p)];"
        "print(t == u, h(''.join(t)))"
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    outs = {
        subprocess.run(
            [sys.executable, "-P", "-c", code, str(CORPUS_FILE)],
            capture_output=True,
            text=True,
            check=True,
            env=env,
            cwd=ROOT,
        ).stdout.strip()
        for _ in range(6)
    }
    assert len(outs) == 1
    assert next(iter(outs)).startswith("True ")

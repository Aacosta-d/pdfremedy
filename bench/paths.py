"""Default locations, relative to the repository root."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORPUS_DIR = ROOT / "bench" / "corpus"
MANIFEST = CORPUS_DIR / "manifest.csv"
QUARANTINE = CORPUS_DIR / "quarantine.csv"
PDF_DIR = CORPUS_DIR / "pdfs"
WORK_DIR = ROOT / "bench" / "work"
RESULTS_DIR = ROOT / "bench" / "results"

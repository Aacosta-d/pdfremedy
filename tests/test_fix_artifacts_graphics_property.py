"""Random pages: the pass is idempotent, adds only artifact sequences, and keeps the look."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
from builders import loose_run, operators, render, save, tagged_pdf, tagged_run
from hypothesis import given, settings
from hypothesis import strategies as st

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

DECORATIVE = [
    "0 0 0 RG 1 w 50 600 m 550 600 l S",
    "0.5 g 50 590 500 1 re f",
    "q 3 0 0 1 0 0 cm 20 500 100 0.5 re f Q",
    "q 0 1 -1 0 612 0 cm 0 G 2 w 10 10 m 400 10 l S Q",
    "q 0.001 0 0 1 0 0 cm 100000 480 100 1 re f Q",
    "10 460 400 1 re B",
    "10 450 m 400 450 l 400 451 l 10 451 l h f",
]
STAYING = [
    "0 0 1 rg 100 100 30 80 re f",
    "0 0.6 0 rg 300 300 m 320 360 340 360 360 300 c f",
    "q 1 0 0 1 0 0 cm 10 10 m 300 300 l S Q",
    "q 0.7071 0.7071 -0.7071 0.7071 300 0 cm 0 g 1 w 0 0 m 200 0 l S Q",
    "q 4 0 0 1 0 0 cm 100 100 1 500 re f Q",
    "0 0 612 792 re W n",
    "10 10 m 100 10 l 10 20 m 100 20 l S",
    loose_run("loose", 50, 380),
]
CELLS = ["0.9 g 40 680 200 30 re f\n" + tagged_run("Cell", 50, 690, mcid=0)]
TEXT = [tagged_run("Hi", 50, 740, mcid=0), "1 0 0 RG", "0.2 g", "2 w", "[3 2] 0 d"]
ITEMS = st.sampled_from(DECORATIVE + STAYING + CELLS + TEXT)


def strip_added(ops: list[tuple[str, tuple[str, ...]]]) -> list[tuple[str, tuple[str, ...]]]:
    out: list[tuple[str, tuple[str, ...]]] = []
    kinds: list[bool] = []  # True for an /Artifact BMC
    for op, args in ops:
        if op in ("BMC", "BDC"):
            artifact = op == "BMC" and args == ("/Artifact",)
            kinds.append(artifact)
            if artifact:
                continue
        elif op == "EMC" and kinds and kinds.pop():
            continue
        out.append((op, args))
    return out


def build(items: list[str], path: Path) -> Path:
    return save(tagged_pdf(["\n".join(items)]), path)


@settings(max_examples=40, deadline=None)
@given(st.lists(ITEMS, min_size=1, max_size=12))
def test_idempotent_and_only_adds_artifact_sequences(items: list[str]) -> None:
    passes = [cls() for cls in REGISTRY.values()]
    with tempfile.TemporaryDirectory() as d:
        src = build(items, Path(d) / "in.pdf")
        out1, out2 = Path(d) / "o1.pdf", Path(d) / "o2.pdf"
        run_pipeline(passes, src, out1)
        res = run_pipeline(passes, out1, out2)
        assert not res.changed
        assert out2.read_bytes() == out1.read_bytes()
        assert strip_added(operators(out1)) == operators(src)


@pytest.mark.needs_pdftoppm
@settings(max_examples=6, deadline=None)
@given(st.lists(ITEMS, min_size=1, max_size=12))
def test_rendering_does_not_change(items: list[str]) -> None:
    with tempfile.TemporaryDirectory() as d:
        src = build(items, Path(d) / "in.pdf")
        out = Path(d) / "out.pdf"
        run_pipeline([REGISTRY["artifacts-graphics"]()], src, out)
        assert render(src) == render(out)

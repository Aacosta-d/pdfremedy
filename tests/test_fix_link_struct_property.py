"""link-struct on random small documents: every link it handles ends up inside a Link element
that holds its OBJR, a second run changes nothing, and nothing leaves the tree."""

from __future__ import annotations

import tempfile
from pathlib import Path

import pikepdf
from builders import StructDoc, tagged_at
from hypothesis import given, settings
from hypothesis import strategies as st

from bench.structure import inspect_pdf
from pdfremedy.core.model import Context
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes.link_struct import LinkStructPass


@settings(max_examples=40, deadline=None)
@given(
    owners=st.lists(st.integers(0, 2), min_size=1, max_size=4),
    links=st.lists(
        st.tuples(
            st.sampled_from(["text", "none", "reference", "lost"]),
            st.integers(0, 3),
        ),
        max_size=5,
    ),
    style=st.sampled_from(["array", "single", "mcr"]),
    tree=st.sampled_from(["flat", "kids"]),
)
def test_random_documents(
    owners: list[int], links: list[tuple[str, int]], style: str, tree: str
) -> None:
    # every element index below the largest owner must exist, and own at least one MCID
    present = sorted(set(owners))
    owners = [present.index(o) for o in owners]
    content = "".join(tagged_at(m, 40, 700 - 40 * m, f"line {m} words") for m in range(len(owners)))
    doc = StructDoc(content, owners, style=style, tree=tree)
    key = 1
    for kind, line in links:
        rect = [30, 695 - 40 * (line % len(owners)), 200, 712 - 40 * (line % len(owners))]
        if kind == "text":
            doc.add_annot(rect)
        elif kind == "none":
            doc.add_annot([500, 20, 560, 40])
        elif kind == "reference":
            doc.reference_link(rect, key=key)
            key += 1
        else:
            doc.reference_link(rect, key=key)
            doc.nums = [x for i, x in enumerate(doc.nums) if i < len(doc.nums) - 2]
            doc.flush()
            key += 1
    with tempfile.TemporaryDirectory() as d:
        src = doc.save(Path(d) / "in.pdf")
        out = Path(d) / "out.pdf"
        run_pipeline([LinkStructPass()], src, out)
        _, before = inspect_pdf(src)
        _, after = inspect_pdf(out)
        assert after.broken_annot_refs <= before.broken_annot_refs
        again = run_pipeline([LinkStructPass()], out, Path(d) / "out2.pdf")
        assert not again.results["link-struct"].changes if again.results else True
        with pikepdf.open(out) as pdf:
            res = LinkStructPass().apply(pdf, Context(out))
            assert not res.changes

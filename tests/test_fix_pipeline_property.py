from __future__ import annotations

import tempfile
from pathlib import Path

import pikepdf
from builders import add_link, save, set_info, tagged_pdf, title_page
from hypothesis import given, settings
from hypothesis import strategies as st
from pikepdf import Dictionary, Name

from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

DEFECTS = ["lang", "placeholder-title", "link", "loose-text", "cidset", "no-mark"]


def _build(defects: set[str], path: Path) -> Path:
    body = title_page()
    if "loose-text" in defects:
        body += "\nBT /F1 9 Tf (loose) Tj ET"
    pdf = tagged_pdf(
        ["/P <</MCID 0>> BDC\n" + title_page() + "\nEMC\n" + body.split(title_page())[1]]
    )
    if "lang" not in defects:
        pdf.Root.Lang = pikepdf.String("en")
    if "placeholder-title" in defects:
        set_info(pdf, "Microsoft Word - a.docx")
    if "link" in defects:
        add_link(pdf)
    if "cidset" in defects:
        pdf.Root.Extra = Dictionary(
            F=pdf.make_indirect(
                Dictionary(
                    Type=Name.FontDescriptor,
                    FontName=Name.X,
                    Flags=4,
                    CIDSet=pdf.make_stream(b"\x80"),
                )
            )
        )
    if "no-mark" not in defects:
        pdf.Root.MarkInfo = Dictionary(Marked=True)
    return save(pdf, path)


@settings(max_examples=25, deadline=None)
@given(st.sets(st.sampled_from(DEFECTS)))
def test_all_passes_are_deterministic_and_idempotent(defects: set[str]) -> None:
    passes = [cls() for cls in REGISTRY.values()]
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src = _build(defects, root / "in.pdf")
        a, b = root / "a.pdf", root / "b.pdf"
        run_pipeline(passes, src, a)
        run_pipeline(passes, src, b)
        assert a.read_bytes() == b.read_bytes()
        again = run_pipeline(passes, a, root / "c.pdf")
        assert not again.changed
        assert (root / "c.pdf").read_bytes() == a.read_bytes()

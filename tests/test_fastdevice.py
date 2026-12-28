"""The fast devices give what pdfminer's own devices give: the same characters with the same
values to the last bit, and the same lines of text. A pdfminer release that computes them
differently fails here."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_page, new_pdf, save
from hypothesis import given
from hypothesis import settings as hyp_settings
from hypothesis import strategies as st
from pdfminer.converter import PDFPageAggregator
from pdfminer.layout import LAParams, LTChar, LTTextLine
from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
from pdfminer.pdfpage import PDFPage
from pikepdf import Array, Dictionary, Name

from pdfremedy.fixes._fastdevice import FastAggregator
from pdfremedy.fixes._fasttokens import FastInterpreter


def _flat(layout: Any) -> list[Any]:
    out: list[Any] = []
    stack = [layout]
    while stack:
        item = stack.pop()
        if isinstance(item, LTChar):
            numbers = (item.bbox, item.adv, item.size, item.matrix, item.width, item.height)
            out.append((repr(numbers), item.get_text(), item.upright, item.fontname))
        elif isinstance(item, LTTextLine):
            out.append((repr(item.bbox), item.get_text()))
            stack.extend(item)
        elif hasattr(item, "__iter__"):
            stack.extend(item)
    return out


def _read(path: Path, fast: bool, laparams: LAParams | None) -> list[Any]:
    manager = PDFResourceManager()
    device = (FastAggregator if fast else PDFPageAggregator)(manager, laparams=laparams)
    interpreter = (FastInterpreter if fast else PDFPageInterpreter)(manager, device)
    out: list[Any] = []
    with path.open("rb") as fh:
        for page in PDFPage.get_pages(fh):
            interpreter.process_page(page)
            out.append(_flat(device.get_result()))
    return out


def _same(path: Path) -> list[Any]:
    for laparams in (None, LAParams(boxes_flow=None)):
        theirs = _read(path, False, laparams)
        assert _read(path, True, laparams) == theirs
    return theirs


def _fonts(pdf: pikepdf.Pdf, page: pikepdf.Page) -> None:
    """F1 is Helvetica. F2: widths, a descent and a code with no text. F3: a CID font that is
    read across, F4: one that is read down. F5: a Type3 font."""
    simple = Dictionary(
        Type=Name.Font,
        Subtype=Name.TrueType,
        BaseFont=Name.Odd,
        FirstChar=65,
        LastChar=67,
        Widths=Array([333, 777.5, 0]),
        FontDescriptor=Dictionary(
            Type=Name.FontDescriptor, FontName=Name.Odd, Descent=-219, Ascent=900, Flags=4
        ),
    )
    page.obj.Resources.Font.F2 = pdf.make_indirect(simple)
    for name, encoding in (("/F3", "/Identity-H"), ("/F4", "/Identity-V")):
        descendant = Dictionary(
            Type=Name.Font,
            Subtype=Name.CIDFontType2,
            BaseFont=Name.Cid,
            CIDSystemInfo=Dictionary(
                Registry=pikepdf.String("Adobe"), Ordering=pikepdf.String("Identity"), Supplement=0
            ),
            FontDescriptor=Dictionary(
                Type=Name.FontDescriptor, FontName=Name.Cid, Descent=-250, Flags=4
            ),
            DW=600,
            W=Array([65, Array([250, 512.25])]),
        )
        page.obj.Resources.Font[name] = pdf.make_indirect(
            Dictionary(
                Type=Name.Font,
                Subtype=Name.Type0,
                BaseFont=Name.Cid,
                Encoding=Name(encoding),
                DescendantFonts=Array([pdf.make_indirect(descendant)]),
            )
        )
    page.obj.Resources.Font.F5 = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type3,
            FontBBox=Array([0, 0, 750, 750]),
            FontMatrix=Array([0.001, 0, 0, 0.001, 0, 0]),
            CharProcs=Dictionary(),
            Encoding=Dictionary(Type=Name.Encoding, Differences=Array([65, Name.A, Name.B])),
            FirstChar=65,
            LastChar=66,
            Widths=Array([1000, 500]),
        )
    )


def _doc(path: Path, *contents: str) -> Path:
    pdf = new_pdf()
    for content in contents:
        _fonts(pdf, add_page(pdf, content))
    return save(pdf, path)


@pytest.mark.parametrize(
    "content",
    [
        "BT /F1 12 Tf 72 700 Td (Hello there) Tj 0 -14 Td [(sp) -250 (aced) 30.5 ( out)] TJ ET",
        "BT /F2 9.5 Tf 1.5 Tc 3 Tw 80 Tz 2 Ts 72 700 Td (ABCABC D) Tj ET",
        "BT /F3 10 Tf 72 700 Td <004100420043> Tj [<0041> 120 <0042>] TJ ET",
        "BT /F4 10 Tf 72 700 Td <004100420043> Tj [<0041> 120 <0042>] TJ ET",
        "BT /F5 10 Tf 72 700 Td (AB) Tj ET",
        "BT /F1 10 Tf 0 1 -1 0 300 300 Tm (turned) Tj 1 0 0 -1 72 90 Tm (mirrored) Tj ET",
        "BT /F1 0 Tf 72 700 Td (no size) Tj ET",
        "q 2 0 0 .5 3 4 cm 0 0 100 50 re f 10 10 m 20 20 l S BT /F1 8 Tf (scaled) ' ET Q",
        "BT (no font) Tj /F9 10 Tf (unknown font) Tj ET",
        '/F1 10 Tf (outside BT) Tj 1 2 (both) " T* (next) Tj',
    ],
)
def test_the_same_characters(tmp_path: Path, content: str) -> None:
    _same(_doc(tmp_path / "a.pdf", content))


def test_a_font_name_that_means_something_else_on_the_next_page(tmp_path: Path) -> None:
    show = "BT /F1 12 Tf 72 700 Td (ABC) Tj ET"
    pdf = new_pdf()
    for _ in range(2):
        _fonts(pdf, add_page(pdf, show))
    pdf.pages[1].obj.Resources.Font.F1 = pdf.pages[1].obj.Resources.Font.F2
    first, second = _same(save(pdf, tmp_path / "a.pdf"))
    assert first and second and first != second


_number = st.floats(-40, 40, allow_nan=False).map(lambda v: f"{v:.3f}")
_step = st.one_of(
    st.tuples(st.sampled_from(["Tc", "Tw", "Ts", "TL"]), _number).map(lambda t: f"{t[1]} {t[0]}"),
    st.tuples(_number, _number).map(lambda t: f"{t[0]} {t[1]} Td"),
    st.tuples(_number, _number).map(lambda t: f"1 {t[0]} {t[1]} 1 200 300 Tm"),
    st.tuples(st.sampled_from("1235"), st.integers(1, 30)).map(lambda t: f"/F{t[0]} {t[1]} Tf"),
    st.sampled_from(["(ABC AB) Tj", "[(A) -300 (B C) 20] TJ", "T*", "50 Tz", "q", "Q"]),
)


@given(st.lists(_step, max_size=25))
@hyp_settings(max_examples=60, deadline=None)
def test_the_same_characters_for_any_text(
    tmp_path_factory: pytest.TempPathFactory, steps: list[str]
) -> None:
    content = "BT /F1 10 Tf " + " ".join(steps) + " (end) Tj ET"
    _same(_doc(tmp_path_factory.mktemp("fast") / "a.pdf", content))

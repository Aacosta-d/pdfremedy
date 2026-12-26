"""Each pass moves its veraPDF rules from fail to pass on a generated PDF."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import add_link, save, tagged_at, tagged_pdf, title_page
from pikepdf import Array, Dictionary, Name

from pdfremedy.core.model import Options
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY

pytestmark = pytest.mark.verapdf

FONT = Path("/usr/share/fonts/TTF/VeraBd.ttf")


def failed_rules(path: Path) -> set[str]:
    r = subprocess.run(
        ["verapdf", "--flavour", "ua1", "--format", "json", str(path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    job = json.loads(r.stdout)["report"]["jobs"][0]
    details = job["validationResult"][0]["details"]["ruleSummaries"]
    return {f"{d['clause']}-{d['testNumber']}" for d in details if d["status"] == "failed"}


def fix(src: Path, names: list[str], out: Path, **opts: object) -> None:
    passes = [REGISTRY[n]() for n in names]
    res = run_pipeline(passes, src, out, options=Options(**opts))  # type: ignore[arg-type]
    assert res.changed


def _doc(tmp_path: Path) -> Path:
    pdf = tagged_pdf([title_page().replace("/F1", "/F1")])
    page = pdf.pages[0]
    # wrap the title and body in one marked-content sequence so the page is fully tagged
    page.Contents = pdf.make_stream(
        ("/P <</MCID 0>> BDC\n" + title_page() + "\nEMC").encode("latin-1")
    )
    add_link(pdf)
    return save(pdf, tmp_path / "doc.pdf")


def test_lang_title_marked_tabs(tmp_path: Path) -> None:
    src = _doc(tmp_path)
    before = failed_rules(src)
    assert {"7.2-34", "7.1-8", "7.1-10", "6.2-1", "7.18.3-1"} <= before
    out = tmp_path / "out.pdf"
    fix(src, ["lang", "title", "marked", "tabs-order"], out, lang="en", title="Annual Report")
    after = failed_rules(out)
    assert not ({"7.2-34", "7.1-10", "6.2-1", "7.18.3-1", "7.1-8"} & after), after


@pytest.mark.skipif(not FONT.exists(), reason="no TrueType font found")
def test_cidset(tmp_path: Path) -> None:
    pdf = tagged_pdf(["/P <</MCID 0>> BDC BT /C0 12 Tf 40 700 Td <0024> Tj ET EMC"])
    ff = pdf.make_stream(FONT.read_bytes(), Length1=FONT.stat().st_size)
    desc = pdf.make_indirect(
        Dictionary(
            Type=Name.FontDescriptor,
            FontName=Name("/ABCDEF+Vera"),
            Flags=4,
            FontBBox=[-200, -300, 1200, 1000],
            ItalicAngle=0,
            Ascent=900,
            Descent=-200,
            CapHeight=700,
            StemV=80,
            FontFile2=ff,
            CIDSet=pdf.make_stream(b"\x80"),
        )
    )
    cid = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.CIDFontType2,
            BaseFont=Name("/ABCDEF+Vera"),
            CIDSystemInfo=Dictionary(
                Registry=pikepdf.String("Adobe"), Ordering=pikepdf.String("Identity"), Supplement=0
            ),
            FontDescriptor=desc,
            CIDToGIDMap=Name.Identity,
        )
    )
    f0 = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type0,
            BaseFont=Name("/ABCDEF+Vera"),
            Encoding=Name.Identity_H,
            DescendantFonts=Array([cid]),
        )
    )
    pdf.pages[0].Resources.Font.C0 = f0
    src = save(pdf, tmp_path / "c.pdf")
    assert "7.21.4.2-2" in failed_rules(src)
    out = tmp_path / "out.pdf"
    fix(src, ["cidset"], out)
    assert "7.21.4.2-2" not in failed_rules(out)


def test_table_scope_and_layer_names(tmp_path: Path) -> None:
    cells = [(40, 700, "Term", "TH"), (150, 700, "Days", "TH")]
    cells += [(40, 680, "Fall", "TD"), (150, 680, "10", "TD")]
    content = "".join(tagged_at(m, x, y, s, tag) for m, (x, y, s, tag) in enumerate(cells))
    pdf = tagged_pdf([content])
    doc = pdf.Root.StructTreeRoot.K[0]

    def elem(tag: str, **extra: Any) -> pikepdf.Object:
        return pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name(f"/{tag}"), Pg=pdf.pages[0].obj, **extra)
        )

    table = elem("Table", P=doc)
    rows = [elem("TR", P=table, K=Array()), elem("TR", P=table, K=Array())]
    for m, tag in enumerate(["TH", "TH", "TD", "TD"]):
        row = rows[m // 2]
        cell = elem(tag, P=row, K=m)
        row.K = Array([*row.K, cell])
    table.K = Array(rows)
    doc.K = Array([table])
    pdf.Root.OCProperties = Dictionary(OCGs=Array(), D=Dictionary(Order=Array()))
    src = save(pdf, tmp_path / "doc.pdf")
    assert {"7.5-1", "7.10-1"} <= failed_rules(src)
    out = tmp_path / "out.pdf"
    fix(src, ["table-scope", "layer-names"], out)
    assert not {"7.5-1", "7.10-1"} & failed_rules(out)


def test_table_span(tmp_path: Path) -> None:
    texts = ["Courses", "Term", "Days", "Fall", "10"]
    places = [(40, 700), (40, 680), (150, 680), (40, 660), (150, 660)]
    tags = ["TH", "TH", "TH", "TD", "TD"]
    content = "".join(
        tagged_at(m, x, y, s, t)
        for m, ((x, y), s, t) in enumerate(zip(places, texts, tags, strict=True))
    )
    pdf = tagged_pdf([content])
    doc = pdf.Root.StructTreeRoot.K[0]

    def elem(tag: str, **extra: Any) -> pikepdf.Object:
        return pdf.make_indirect(
            Dictionary(Type=Name.StructElem, S=Name(f"/{tag}"), Pg=pdf.pages[0].obj, **extra)
        )

    table = elem("Table", P=doc)
    rows = [elem("TR", P=table, K=Array()) for _ in range(3)]
    for m, tag in enumerate(tags):
        row = rows[(m + 1) // 2]
        row.K = Array([*row.K, elem(tag, P=row, K=m)])
    table.K = Array(rows)
    doc.K = Array([table])
    src = save(pdf, tmp_path / "doc.pdf")
    assert "7.2-42" in failed_rules(src)
    out = tmp_path / "out.pdf"
    fix(src, ["table-span", "table-scope"], out)
    assert not {"7.2-15", "7.2-41", "7.2-42", "7.2-43", "7.5-1"} & failed_rules(out)


def test_fonts(tmp_path: Path) -> None:
    fonts = {
        "A": ("Helvetica", "Type1", {}),
        "B": ("Times-Roman", "Type1", {"Encoding": Name.WinAnsiEncoding}),
        "C": (
            "Courier-BoldOblique",
            "Type1",
            {"Encoding": Dictionary(Differences=Array([65, Name.Euro, Name("/lslash")]))},
        ),
        "D": ("ZapfDingbats", "Type1", {}),
        "E": (
            "ArialMT",
            "TrueType",
            {
                "Encoding": Name.WinAnsiEncoding,
                "FirstChar": 65,
                "LastChar": 66,
                "Widths": [667, 667],
            },
        ),
        "F": (
            "TimesNewRomanPS-ItalicMT",
            "TrueType",
            {
                "Encoding": Name.MacRomanEncoding,
                "FirstChar": 65,
                "LastChar": 66,
                "Widths": [611, 611],
            },
        ),
    }
    content = " ".join(
        f"BT /{k} 12 Tf 40 {700 - 20 * i} Td (AB) Tj ET" for i, k in enumerate(fonts)
    )
    pdf = tagged_pdf([f"/P <</MCID 0>> BDC {content} EMC"])
    for k, (base, subtype, extra) in fonts.items():
        d = Dictionary(Type=Name.Font, Subtype=Name("/" + subtype), BaseFont=Name("/" + base))
        for key, value in extra.items():
            d["/" + key] = value
        if subtype == "TrueType":
            d.FontDescriptor = pdf.make_indirect(
                Dictionary(Type=Name.FontDescriptor, FontName=Name("/" + base), Flags=32)
            )
        pdf.pages[0].Resources.Font[f"/{k}"] = pdf.make_indirect(d)
    src = save(pdf, tmp_path / "f.pdf")
    assert "7.21.4.1-1" in failed_rules(src)
    out = tmp_path / "out.pdf"
    fix(src, ["fonts"], out)
    assert not {r for r in failed_rules(out) if r.startswith("7.21")}


def test_heading_levels(tmp_path: Path) -> None:
    content = "\n".join(tagged_at(i, 72, 700 - 30 * i, f"Heading {i}") for i in range(3))
    pdf = tagged_pdf([content], [[0, 1, 2]])
    root = pdf.Root.StructTreeRoot
    for elem, kind in zip(root.K[0].K, ["/H2", "/Sub", "/H4"], strict=True):
        elem.S = Name(kind)
    root.RoleMap = Dictionary(Sub=Name.H4)
    src = save(pdf, tmp_path / "doc.pdf")
    assert "7.4.2-1" in failed_rules(src)
    before = failed_rules(src)
    out = tmp_path / "out.pdf"
    fix(src, ["heading-levels"], out)
    assert failed_rules(out) == before - {"7.4.2-1"}

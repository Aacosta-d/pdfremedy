"""Build small PDFs for the pass tests."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import pikepdf
from pikepdf import Array, Dictionary, Name, Pdf, String

EN = (
    "The quick brown fox jumps over the lazy dog while the committee reviews the annual "
    "report on public transport, housing and education in the northern region of the country. "
    "Every citizen has the right to read the documents that concern them, and a screen reader "
    "must pronounce each word correctly, which depends on knowing the language of the text. "
)
ES = (
    "El comité revisa el informe anual sobre el transporte público, la vivienda y la educación "
    "en la región norte del país mientras el zorro salta sobre el perro perezoso. Todos los "
    "ciudadanos tienen derecho a leer los documentos que les conciernen, y un lector de pantalla "
    "debe pronunciar bien cada palabra, lo cual depende de conocer el idioma del texto. "
)
DE = (
    "Der Ausschuss prüft den Jahresbericht über den öffentlichen Verkehr, das Wohnen und die "
    "Bildung in der nördlichen Region des Landes, während der Fuchs über den faulen Hund springt. "
    "Jeder Bürger hat das Recht, die Dokumente zu lesen, die ihn betreffen, und ein Screenreader "
    "muss jedes Wort richtig aussprechen, was von der Sprache des Textes abhängt. "
)


def paragraph(sentence: str, letters: int = 1800) -> list[str]:
    """Lines of about 80 characters holding at least ``letters`` characters of text."""
    text = sentence * (letters // len(sentence) + 1)
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        if len(cur) + len(w) + 1 > 80:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def text_ops(lines: Sequence[str], size: float = 10, top: float = 700, lead: float = 12) -> str:
    """One BT..ET block per call. Characters are limited to Latin-1 (WinAnsi)."""
    out = [f"BT /F1 {size} Tf {lead} TL 40 {top} Td"]
    for ln in lines:
        out.append(f"({esc(ln)}) Tj T*")
    out.append("ET")
    return "\n".join(out)


def new_pdf() -> Pdf:
    return pikepdf.new()


def add_page(pdf: Pdf, content: str | bytes, *, size: tuple[int, int] = (612, 792)) -> pikepdf.Page:
    pdf.add_blank_page(page_size=size)
    page = pdf.pages[-1]
    font = pdf.make_indirect(
        Dictionary(
            Type=Name.Font,
            Subtype=Name.Type1,
            BaseFont=Name.Helvetica,
            Encoding=Name.WinAnsiEncoding,
        )
    )
    page.Resources = Dictionary(Font=Dictionary(F1=font))
    data = content.encode("latin-1") if isinstance(content, str) else content
    page.Contents = pdf.make_stream(data)
    return page


def tag_pdf(pdf: Pdf, mcids_per_page: Sequence[Sequence[int]]) -> None:
    """A structure tree referencing the given MCIDs on each page; sets MarkInfo only if asked
    by the caller (this helper does not)."""
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    doc = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Document, P=root))
    kids = []
    for page, mcids in zip(pdf.pages, mcids_per_page, strict=False):
        for m in mcids:
            kids.append(
                pdf.make_indirect(
                    Dictionary(Type=Name.StructElem, S=Name.P, P=doc, Pg=page.obj, K=m)
                )
            )
    doc.K = Array(kids)
    root.K = Array([doc])
    pdf.Root.StructTreeRoot = root


def tagged_text(lines: Sequence[str], mcid: int = 0, **kw: float) -> str:
    return f"/P <</MCID {mcid}>> BDC\n{text_ops(lines, **kw)}\nEMC"


def save(pdf: Pdf, path: Path) -> Path:
    # pikepdf's default save re-serializes XMP; keep the fixture bytes as built.
    pdf.save(path, preserve_pdfa=False, fix_metadata_version=False)
    return path


def set_info(pdf: Pdf, title: str) -> None:
    pdf.docinfo["/Title"] = String(title)


def lang_of(path: Path) -> str | None:
    with pikepdf.open(path) as pdf:
        v = pdf.Root.get("/Lang")
        return None if v is None else str(v)


def tagged_pdf(pages: Sequence[str | bytes], mcids: Sequence[Sequence[int]] | None = None) -> Pdf:
    """Pages with the given content and a structure tree referencing ``mcids`` per page
    (default: MCID 0 on each page). MarkInfo is not set."""
    pdf = new_pdf()
    for content in pages:
        add_page(pdf, content)
    tag_pdf(pdf, mcids if mcids is not None else [[0]] * len(pages))
    return pdf


def add_link(pdf: Pdf, page_index: int = 0, *, uri: str = "https://example.com/") -> pikepdf.Object:
    annot = pdf.make_indirect(
        Dictionary(
            Type=Name.Annot,
            Subtype=Name.Link,
            Rect=[20, 140, 80, 160],
            Border=[0, 0, 0],
            A=Dictionary(S=Name.URI, URI=String(uri)),
        )
    )
    page = pdf.pages[page_index]
    if "/Annots" not in page.obj:
        page.obj.Annots = Array()
    page.obj.Annots.append(annot)
    return annot


def set_xmp(pdf: Pdf, **fields: str | list[str]) -> None:
    """Write XMP fields (``dc:title`` as ``dc_title``-style keys are given with a colon in
    the dict)."""
    with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as m:
        for k, v in fields.items():
            m[k.replace("__", ":")] = v


def title_page(
    title: str = "Annual Report on Public Transport",
    *,
    title_size: float = 24,
    body_lines: int = 12,
) -> str:
    """A page with a big title near the top and body text below it."""
    body = text_ops(paragraph(EN, 1500)[:body_lines], size=10, top=600)
    return f"{text_ops([title], size=title_size, top=740)}\n{body}"


def forms_exp(levels: int = 22, text: str | None = None) -> Pdf:
    """One page whose content draws a chain of ``levels`` forms, each drawing the next twice
    (2**levels draws in all). ``text`` is shown on the page too."""
    body = text if text is not None else text_ops(paragraph(EN, 1500)[:6])
    pdf = new_pdf()
    page = add_page(pdf, f"{body}\n/Fm0 Do")
    forms = [
        pdf.make_stream(
            b"/Fm0 Do /Fm0 Do",
            Type=Name.XObject,
            Subtype=Name.Form,
            BBox=[0, 0, 10, 10],
        )
        for _ in range(levels)
    ]
    for i, form in enumerate(forms):
        form.Resources = Dictionary(
            XObject=Dictionary(Fm0=forms[i + 1]) if i + 1 < levels else Dictionary()
        )
    page.Resources.XObject = Dictionary(Fm0=forms[0])
    return pdf


def bomb(path: Path, megabytes: int = 400, text: str | None = None) -> Path:
    """A one-page file whose content inflates to ``megabytes`` MB of spaces after the text."""
    import zlib

    body = text if text is not None else text_ops(paragraph(EN, 1500)[:6])
    comp = zlib.compressobj(9)
    chunks = [comp.compress(body.encode("latin-1") + b"\n")]
    block = b" " * (1 << 20)
    for _ in range(megabytes):
        chunks.append(comp.compress(block))
    chunks.append(comp.flush())
    pdf = new_pdf()
    page = add_page(pdf, "q Q")
    page.Contents = pdf.make_stream(b"".join(chunks), Filter=Name.FlateDecode)
    return save(pdf, path)


# ---- pages for the artifacts-graphics tests -------------------------------------------------


def tagged_run(text: str, x: float, y: float, mcid: int = 0, size: float = 12) -> str:
    """One short tagged text string at (x, y)."""
    return f"/P <</MCID {mcid}>> BDC BT /F1 {size} Tf {x} {y} Td ({esc(text)}) Tj ET EMC"


def loose_run(text: str, x: float, y: float, size: float = 12) -> str:
    """One short text string that is not inside marked content."""
    return f"BT /F1 {size} Tf {x} {y} Td ({esc(text)}) Tj ET"


def operators(path: Path, page: int = 0) -> list[tuple[str, tuple[str, ...]]]:
    """(operator, operands as text) for every instruction of a page's content."""
    out: list[tuple[str, tuple[str, ...]]] = []
    with pikepdf.open(path) as pdf:
        for ins in pikepdf.parse_content_stream(pdf.pages[page]):
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                out.append(("BI", ()))
            else:
                out.append((str(ins.operator), tuple(str(o) for o in ins.operands)))
    return out


def render(path: Path, dpi: int = 72) -> list[tuple[tuple[int, int], bytes]]:
    """Pixels of every page, rendered with pdftoppm."""
    import subprocess
    import tempfile

    from PIL import Image

    with tempfile.TemporaryDirectory() as d:
        subprocess.run(
            ["pdftoppm", "-r", str(dpi), "-png", str(path), f"{d}/p"], check=True, timeout=120
        )
        pages: list[tuple[tuple[int, int], bytes]] = []
        for f in sorted(Path(d).glob("p-*.png")):
            with Image.open(f) as im:
                rgb = im.convert("RGB")
                pages.append((rgb.size, rgb.tobytes()))
    return pages


def add_parent_tree(pdf: Pdf) -> None:
    """A /ParentTree (and /StructParents on each page) for a tree made by ``tag_pdf``, which
    veraPDF needs before it accepts the MCIDs as tagged."""
    root = pdf.Root.StructTreeRoot
    nums: list[object] = []
    doc = root.K[0]
    for key, page in enumerate(pdf.pages):
        by_mcid: dict[int, pikepdf.Object] = {}
        for kid in doc.K:
            if kid.Pg.objgen == page.obj.objgen:
                by_mcid[int(kid.K)] = kid
        page.obj.StructParents = key
        nums += [key, Array([by_mcid[m] for m in sorted(by_mcid)])]
    root.ParentTree = pdf.make_indirect(Dictionary(Nums=Array(nums)))
    root.ParentTreeNextKey = len(pdf.pages)

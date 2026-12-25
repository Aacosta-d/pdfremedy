"""Build the font data in src/pdfremedy/fonts/ from pinned official releases (ADR 0015).

    uv run --group fonts python tools/build_fonts.py

It downloads into a new empty folder, checks every SHA-256, and only parses what it downloaded.
The result is the same bytes on every run.

The fonts written here:

- Remedy Sans, Serif and Mono: Latin subsets of Liberation 2 in four styles. Each has a TrueType
  file for /TrueType font dictionaries (the Arial, Times New Roman and Courier New widths) and a
  bare CFF for /Type1 ones (the widths of the Adobe core fonts).
- Remedy Dingbats: FoxitDingbats from pdf.js as a CFF with the ZapfDingbats encoding and widths.

data.json holds the widths, the descriptor values and the encoding tables the pass needs.
"""

# fontTools ships only in the "fonts" group and types its tables loosely.
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportIndexIssue=false
# pyright: reportArgumentType=false, reportReturnType=false

from __future__ import annotations

import hashlib
import io
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from fontTools.cffLib import CFFFontSet
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.recordingPen import DecomposingRecordingPen
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont, newTable
from fontTools.ttLib.tables._c_m_a_p import CmapSubtable
from pdfminer.glyphlist import glyphname2unicode
from pdfminer.latin_enc import ENCODING

OUT = Path(__file__).resolve().parent.parent / "src" / "pdfremedy" / "fonts"

LIBERATION = "liberation-fonts-ttf-2.1.5"
_PDFJS = "https://raw.githubusercontent.com/mozilla/pdf.js/v5.4.149/external/standard_fonts/"
_AFM = (
    "https://raw.githubusercontent.com/apache/pdfbox/3.0.5/pdfbox/src/main/resources/"
    "org/apache/pdfbox/resources/afm/"
)
_AGL = (
    "https://raw.githubusercontent.com/adobe-type-tools/agl-aglfn/"
    "4036a9ca80a62f64f9de4f7321a9a045ad0ecfd6/"
)

# file name -> (url, sha256)
DOWNLOADS: dict[str, tuple[str, str]] = {
    "liberation.tar.gz": (
        f"https://github.com/liberationfonts/liberation-fonts/files/7261482/{LIBERATION}.tar.gz",
        "7191c669bf38899f73a2094ed00f7b800553364f90e2637010a69c0e268f25d0",
    ),
    "FoxitDingbats.pfb": (
        _PDFJS + "FoxitDingbats.pfb",
        "845c752392b6c914fb989c75a08b7792b88f542d2499042ef2889f8c814a16ed",
    ),
    "LICENSE_FOXIT": (
        _PDFJS + "LICENSE_FOXIT",
        "b578cdd2345840ada550bd12519533812320d5f1d21cf4c1c7e1b1b0a31c98b7",
    ),
    "zapfdingbats.txt": (
        _AGL + "zapfdingbats.txt",
        "f6394e3cb8a447e84a1dad75d4baaf2aa7f45dc104faf369f4720e1a774ef2dc",
    ),
    "Courier.afm": (
        _AFM + "Courier.afm",
        "e72833dda79161e3aaf385adfeb59c61c89a4a3e184f27d21c178056eea30e17",
    ),
    "Courier-Bold.afm": (
        _AFM + "Courier-Bold.afm",
        "1e86f0a949e316c08df32adc2fc2e2a92ed9902ffd54e3516e5a66a32db856da",
    ),
    "Courier-BoldOblique.afm": (
        _AFM + "Courier-BoldOblique.afm",
        "e1349f5f306b16338972eaf7f43d7913535cc075a15189b5f3efc841aee3d02e",
    ),
    "Courier-Oblique.afm": (
        _AFM + "Courier-Oblique.afm",
        "9e3494b4abb127a6586c095a377924514dd6956973f8f3b0bd7d6d00fcc89ea6",
    ),
    "Helvetica.afm": (
        _AFM + "Helvetica.afm",
        "5654761eab868ccb3080122accf13b4fb79edf37af09e1c57a881c35c334ee03",
    ),
    "Helvetica-Bold.afm": (
        _AFM + "Helvetica-Bold.afm",
        "59ac93091bc7e76eb6baf60210526a4df88fe107dd5e13eb0ae70c9fc6d91fb9",
    ),
    "Helvetica-BoldOblique.afm": (
        _AFM + "Helvetica-BoldOblique.afm",
        "1f848276efd76c0e5020ef98ccb459005f5a022f56cb8579e52c98e33ffab03b",
    ),
    "Helvetica-Oblique.afm": (
        _AFM + "Helvetica-Oblique.afm",
        "8c00ac46ca5963df22d4fc1153ea1246c8778475820378640c8d54d4fd3a46fe",
    ),
    "Times-Bold.afm": (
        _AFM + "Times-Bold.afm",
        "37efa084183acfb06f45ad73bd75f6dd09b20d1e498c66ce1b9aa72b00db4ac7",
    ),
    "Times-BoldItalic.afm": (
        _AFM + "Times-BoldItalic.afm",
        "1bf83cee5300d4de1ce90681a2a2d70fd1876c664e91c1c4c6b6b5b12873b6da",
    ),
    "Times-Italic.afm": (
        _AFM + "Times-Italic.afm",
        "2f34d3bc49530532daa690aec165b68368162d4c27d24fbe6a3fb24aae49a74a",
    ),
    "Times-Roman.afm": (
        _AFM + "Times-Roman.afm",
        "b6dbde33196ff61f051f8468fb81a0dece63997a80b7fba058e8295f49480026",
    ),
    "ZapfDingbats.afm": (
        _AFM + "ZapfDingbats.afm",
        "d3e7b9f6366ab0df06acbb217c8586c5962ff2efbd4e1b5566c7eaf5b745dd41",
    ),
}

# key -> (Liberation file, Adobe core font, family name, style, descriptor flags)
STYLES: dict[str, tuple[str, str, str, str, int]] = {
    f"{kind}-{style.lower()}": (
        f"Liberation{lib}-{style}.ttf",
        core[i],
        f"Remedy {name}",
        style,
        flags | (64 if "Italic" in style else 0),
    )
    for kind, lib, name, flags, core in (
        (
            "sans",
            "Sans",
            "Sans",
            32,
            ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"),
        ),
        (
            "serif",
            "Serif",
            "Serif",
            34,
            ("Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"),
        ),
        (
            "mono",
            "Mono",
            "Mono",
            33,
            ("Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique"),
        ),
    )
    for i, style in enumerate(("Regular", "Bold", "Italic", "BoldItalic"))
}

# AGL gives some names another code point than the Greek letter Liberation draws.
_SAME_SHAPE = {0x2206: 0x0394, 0x2126: 0x03A9, 0x00B5: 0x03BC, 0x2219: 0x00B7, 0x02C9: 0x00AF}


def download(folder: Path) -> None:
    for name, (url, digest) in DOWNLOADS.items():
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (fixed https)
            data = response.read(20 * 1024 * 1024)
        if hashlib.sha256(data).hexdigest() != digest:
            sys.exit(f"{name}: the download does not have the pinned SHA-256")
        (folder / name).write_bytes(data)


def member(archive: tarfile.TarFile, name: str) -> bytes:
    """One regular file of the archive. Nothing is extracted to disk."""
    found = archive.extractfile(f"{LIBERATION}/{name}")
    if found is None:
        sys.exit(f"{name} is not in the Liberation archive")
    return found.read()


def read_afm(path: Path) -> tuple[dict[str, int], dict[int, str], dict[str, str]]:
    """Widths by glyph name, the built-in encoding, and the header values."""
    widths: dict[str, int] = {}
    encoding: dict[int, str] = {}
    header: dict[str, str] = {}
    for line in path.read_text("latin-1").splitlines():
        if line.startswith("C "):
            fields = dict(
                part.strip().split(" ", 1) for part in line.split(";") if " " in part.strip()
            )
            widths[fields["N"]] = int(fields["WX"])
            if int(fields["C"]) >= 0:
                encoding[int(fields["C"])] = fields["N"]
        elif " " in line:
            key, value = line.split(" ", 1)
            header.setdefault(key, value.strip())
    return widths, encoding, header


def _metrics(header: dict[str, str]) -> dict[str, float]:
    """Ascent, Descent and CapHeight of an Adobe core font. ZapfDingbats has only a box."""
    box = [float(v) for v in header["FontBBox"].split()]
    ascent = float(header.get("Ascender", box[3]))
    return {
        "Ascent": ascent,
        "Descent": float(header.get("Descender", box[1])),
        "CapHeight": float(header.get("CapHeight", ascent)),
    }


def base_encoding(column: int) -> dict[int, str]:
    """MacRoman (2) or WinAnsi (3) from pdfminer's table of PDF 32000 Annex D."""
    table = {row[column]: row[0] for row in ENCODING if row[column] is not None}
    if column == 3:
        table[0xA0], table[0xAD] = "space", "hyphen"  # Annex D: both are second codes
    return table


def _glyphs(font: TTFont, names: Iterable[str]) -> dict[str, str]:
    """Adobe glyph name -> name of the Liberation glyph that draws it."""
    cmap = font.getBestCmap()
    found: dict[str, str] = {}
    for name in names:
        text = glyphname2unicode.get(name, "")
        if len(text) != 1:
            continue
        code = ord(text)
        source = cmap.get(code) or cmap.get(_SAME_SHAPE.get(code, -1))
        if source:
            found[name] = source
    return found


def _names(family: str, style: str, original: TTFont) -> dict[str, str]:
    spaced = "Bold Italic" if style == "BoldItalic" else style
    return {
        "copyright": original["name"].getDebugName(0),
        "familyName": family,
        "styleName": spaced,
        "uniqueFontIdentifier": f"{family} {spaced} (pdfremedy)",
        "fullName": f"{family} {spaced}",
        "version": original["name"].getDebugName(5),
        "psName": f"{family.replace(' ', '')}-{style}",
        "licenseDescription": "SIL Open Font License, Version 1.1. A modified subset of a "
        "Liberation font, renamed because Liberation is a reserved font name.",
        "licenseInfoURL": "https://openfontlicense.org",
    }


def _bbox(glyph_set: Any, names: Iterable[str]) -> list[int]:
    from fontTools.pens.boundsPen import BoundsPen

    boxes = []
    for name in names:
        pen = BoundsPen(glyph_set)
        glyph_set[name].draw(pen)
        if pen.bounds:
            boxes.append(pen.bounds)
    return [
        int(min(b[0] for b in boxes)),
        int(min(b[1] for b in boxes)),
        int(max(b[2] for b in boxes) + 0.999),
        int(max(b[3] for b in boxes) + 0.999),
    ]


def truetype(source: TTFont, glyphs: dict[str, str], names: dict[str, str]) -> bytes:
    """A TrueType subset with Adobe glyph names, a (3,1) cmap and a (1,0) cmap, no hinting."""
    upem = source["head"].unitsPerEm
    original = source.getGlyphSet()
    order = [".notdef", *sorted(glyphs)]
    drawn: dict[str, Any] = {}
    metrics: dict[str, tuple[int, int]] = {}
    for name in order:
        src = glyphs.get(name, ".notdef")
        record = DecomposingRecordingPen(original)
        original[src].draw(record)
        pen = TTGlyphPen(None)
        record.replay(pen)
        drawn[name] = pen.glyph()
        metrics[name] = source["hmtx"][src]
    cmap = {ord(glyphname2unicode[n]): n for n in sorted(glyphs)}
    cmap.setdefault(0x00A0, "space")
    cmap.setdefault(0x00AD, "hyphen")

    fb = FontBuilder(upem, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap(cmap)
    fb.setupGlyf(drawn)
    fb.setupHorizontalMetrics(metrics)
    hhea, os2, post = source["hhea"], source["OS/2"], source["post"]
    fb.setupHorizontalHeader(ascent=hhea.ascent, descent=hhea.descent)
    fb.setupNameTable(names, mac=False)
    fb.setupOS2(
        sTypoAscender=os2.sTypoAscender,
        sTypoDescender=os2.sTypoDescender,
        usWinAscent=os2.usWinAscent,
        usWinDescent=os2.usWinDescent,
        sCapHeight=os2.sCapHeight,
        sxHeight=os2.sxHeight,
        usWeightClass=os2.usWeightClass,
        fsSelection=os2.fsSelection,
        fsType=os2.fsType,
    )
    fb.setupPost(italicAngle=post.italicAngle, isFixedPitch=post.isFixedPitch)
    fb.font["head"].macStyle = source["head"].macStyle
    mac = CmapSubtable.newSubtable(6)  # format 0 allows only 256 glyphs
    mac.platformID, mac.platEncID, mac.language = 1, 0, 0
    table = base_encoding(2)
    mac.cmap = {code: name for code, name in table.items() if name in glyphs}
    fb.font["cmap"].tables.append(mac)
    return _save(fb.font)


def _save(font: TTFont) -> bytes:
    font["head"].created = font["head"].modified = 3_600_000_000  # fixed, for equal bytes
    font.recalcTimestamp = False
    out = io.BytesIO()
    font.save(out)
    return out.getvalue()


def cff(
    name: str,
    charstrings: dict[str, Any],
    bbox: list[int],
    notice: str,
    encoding: dict[int, str] | None = None,
) -> bytes:
    """A bare CFF (FontFile3 /Type1C). Its built-in encoding is StandardEncoding unless given."""
    fb = FontBuilder(1000, isTTF=False)
    order = [".notdef", *sorted(n for n in charstrings if n != ".notdef")]
    fb.setupGlyphOrder(order)
    fb.setupCFF(name, {"FullName": name, "Notice": notice, "FontBBox": bbox}, charstrings, {})
    top = fb.font["CFF "].cff.topDictIndex[0]
    if encoding is not None:
        top.Encoding = [encoding.get(code, ".notdef") for code in range(256)]
    head = newTable("head")  # CFF compile reads the glyph order only
    fb.font["head"] = head
    return fb.font["CFF "].compile(fb.font)


def latin_cff(
    source: TTFont,
    glyphs: dict[str, str],
    widths: dict[str, int],
    name: str,
    notice: str,
) -> tuple[bytes, dict[str, int], list[int]]:
    """The same outlines in 1000 units, with the advance widths of the Adobe core font."""
    scale = 1000 / source["head"].unitsPerEm
    original = source.getGlyphSet()
    charstrings: dict[str, Any] = {}
    final: dict[str, int] = {}
    for glyph in [".notdef", *sorted(glyphs)]:
        src = glyphs.get(glyph, ".notdef")
        width = widths.get(glyph, round(source["hmtx"][src][0] * scale))
        pen = T2CharStringPen(width, original)
        record = DecomposingRecordingPen(original)
        original[src].draw(record)
        record.replay(TransformPen(pen, (scale, 0, 0, scale, 0, 0)))
        charstrings[glyph] = pen.getCharString()
        if glyph != ".notdef":
            final[glyph] = width
    bbox = [int(v * scale) for v in _bbox(original, glyphs.values())]
    return cff(name, charstrings, bbox, notice), final, bbox


def dingbats(
    pfb: Path, widths: dict[str, int], encoding: dict[int, str]
) -> tuple[bytes, dict[str, int], list[int]]:
    fonts = CFFFontSet()
    fonts.decompile(io.BytesIO(pfb.read_bytes()), None)  # a CFF, despite its .pfb name
    glyph_set = fonts[0].CharStrings
    missing = [n for n in encoding.values() if n not in glyph_set]
    if missing:
        sys.exit(f"FoxitDingbats lacks {missing}")
    names = [n for n in widths if n in glyph_set]
    charstrings: dict[str, Any] = {}
    for name in [".notdef", *names]:
        pen = T2CharStringPen(widths.get(name, 0), glyph_set)
        glyph_set[name].draw(pen)
        charstrings[name] = pen.getCharString()
    bbox = _bbox(glyph_set, names)
    data = cff("RemedyDingbats", charstrings, bbox, "Foxit Dingbats, see LICENSE-Foxit", encoding)
    return data, {n: widths[n] for n in names}, bbox


def build(downloads: Path, out: Path) -> None:
    afm = {p.stem: read_afm(p) for p in sorted(downloads.glob("*.afm"))}
    win, mac = base_encoding(3), base_encoding(2)
    standard = afm["Helvetica"][1]
    wanted = {*win.values(), *mac.values(), *standard.values()}
    for name, (widths, _, _) in afm.items():
        if name != "ZapfDingbats":
            wanted |= widths.keys()

    unicode_of: dict[str, int] = {}
    for line in (downloads / "zapfdingbats.txt").read_text("ascii").splitlines():
        if line and not line.startswith("#"):
            name, code = line.split(";")
            unicode_of[name] = int(code, 16)

    data: dict[str, Any] = {
        "encodings": {"standard": standard, "mac": mac, "win": win},
        "core_widths": {name: widths for name, (widths, _, _) in afm.items()},
        # what readers assume for a standard font that has no descriptor
        "core_metrics": {name: _metrics(header) for name, (_, _, header) in afm.items()},
        "fonts": {},
    }
    with tarfile.open(downloads / "liberation.tar.gz") as archive:
        (out / "LICENSE-Liberation.txt").write_bytes(member(archive, "LICENSE"))
        for key, (file, core, family, style, flags) in STYLES.items():
            source = TTFont(io.BytesIO(member(archive, file)), recalcTimestamp=False)
            glyphs = _glyphs(source, sorted(wanted))
            names = _names(family, style, source)
            core_widths, _, header = afm[core]
            ttf = truetype(source, glyphs, names)
            type1, type1_widths, type1_bbox = latin_cff(
                source, glyphs, core_widths, names["psName"], names["licenseDescription"]
            )
            (out / f"{key}.ttf").write_bytes(ttf)
            (out / f"{key}.cff").write_bytes(type1)
            scale = 1000 / source["head"].unitsPerEm
            descriptor = {
                "Flags": flags,
                "ItalicAngle": source["post"].italicAngle,
                "Ascent": round(source["hhea"].ascent * scale),
                "Descent": round(source["hhea"].descent * scale),
                "CapHeight": round(source["OS/2"].sCapHeight * scale),
                "StemV": int(header["StdVW"]),
                "FontBBox": type1_bbox,
            }
            data["fonts"][key] = {
                "descriptor": descriptor,
                "truetype": {
                    n: round(source["hmtx"][g][0] * scale, 3) for n, g in sorted(glyphs.items())
                },
                "cff": type1_widths,
            }

    zd_widths, zd_encoding, header = afm["ZapfDingbats"]
    program, widths, bbox = dingbats(downloads / "FoxitDingbats.pfb", zd_widths, zd_encoding)
    (out / "dingbats.cff").write_bytes(program)
    data["fonts"]["dingbats"] = {
        "descriptor": {
            "Flags": 4,
            "ItalicAngle": 0,
            "Ascent": bbox[3],
            "Descent": bbox[1],
            "CapHeight": bbox[3],
            "StemV": int(header.get("StdVW", 90)),
            "FontBBox": bbox,
        },
        "cff": widths,
        "encoding": zd_encoding,
        "unicode": {n: unicode_of[n] for n in sorted(widths) if n in unicode_of},
    }
    (out / "data.json").write_text(
        json.dumps(data, sort_keys=True, separators=(",", ":")) + "\n", "utf-8"
    )

    shutil.copyfile(downloads / "LICENSE_FOXIT", out / "LICENSE-Foxit.txt")
    notices = [
        "The glyph widths in data.json come from the Adobe core font metrics (AFM files).",
        "Their notices, and the licence of Adobe's zapfdingbats glyph list, follow.",
        "",
    ]
    notices += sorted(
        {
            line.removeprefix("Comment ").strip()
            for p in downloads.glob("*.afm")
            for line in p.read_text("latin-1").splitlines()
            if line.startswith("Comment Copyright")
        }
    )
    notices.append("")
    notices += [
        line.removeprefix("#").strip()
        for line in (downloads / "zapfdingbats.txt").read_text("ascii").splitlines()
        if line.startswith("#")
    ]
    (out / "LICENSE-Adobe.txt").write_text("\n".join(notices) + "\n", "utf-8")
    source_text = [
        "Built by tools/build_fonts.py. Do not edit by hand.",
        "",
        "sans-*, serif-*, mono-*: subsets of Liberation 2.1.5 (SIL OFL 1.1), renamed to Remedy.",
        "dingbats.cff: Foxit Dingbats from pdf.js 5.4.149 (BSD), with ZapfDingbats widths.",
        "data.json: widths (Adobe AFM files from Apache PDFBox 3.0.5) and encoding tables.",
        "",
    ]
    source_text += [f"{digest}  {url}" for url, digest in DOWNLOADS.values()]
    (out / "SOURCE.txt").write_text("\n".join(source_text) + "\n", "utf-8")


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        download(folder)
        OUT.mkdir(parents=True, exist_ok=True)
        build(folder, OUT)
    print(f"{sum(p.stat().st_size for p in OUT.iterdir())} bytes in {OUT}")


if __name__ == "__main__":
    main()

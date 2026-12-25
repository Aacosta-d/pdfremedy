"""Embed a free font in place of a standard one the file did not include (ADR 0015)."""

from __future__ import annotations

import contextlib
import json
import math
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from importlib import resources
from typing import Any, ClassVar, cast

import pikepdf
from pdfminer.glyphlist import glyphname2unicode

from pdfremedy.core.model import Context, Note, PassResult
from pdfremedy.fixes._fontuse import Used, used_codes
from pdfremedy.fixes._util import get, is_dict

MAX_OBJECTS = 5_000_000
MAX_DIFFERENCES = 4096
MAX_NOTES = 50  # distinct font names reported
MAX_NAME = 100
TOLERANCE = 1.0  # one thousandth of the font size

_STYLES = ("regular", "bold", "italic", "bolditalic")


def _spellings() -> dict[str, tuple[str, str | None]]:
    """The closed list: BaseFont (spaces removed) -> (our font, Adobe core font). The core font
    is None for names that are not one of the standard fonts."""
    names: dict[str, tuple[str, str | None]] = {"ZapfDingbats": ("dingbats", "ZapfDingbats")}
    core = {
        "sans": ("Helvetica", "Helvetica-Bold", "Helvetica-Oblique", "Helvetica-BoldOblique"),
        "serif": ("Times-Roman", "Times-Bold", "Times-Italic", "Times-BoldItalic"),
        "mono": ("Courier", "Courier-Bold", "Courier-Oblique", "Courier-BoldOblique"),
    }
    for kind, fonts in core.items():
        for style, name in zip(_STYLES, fonts, strict=True):
            names[name] = (f"{kind}-{style}", name)
    suffixes = {"regular": "", "bold": "Bold", "italic": "Italic", "bolditalic": "BoldItalic"}
    for kind, family, ps in (
        ("sans", "Arial", "Arial"),
        ("serif", "TimesNewRoman", "TimesNewRomanPS"),
        ("mono", "CourierNew", "CourierNewPS"),
    ):
        for style, suffix in suffixes.items():
            spellings = [f"{family},{suffix}", f"{family}-{suffix}"] if suffix else [family]
            # PostScript names: ArialMT, Arial-BoldMT, TimesNewRomanPS-BoldItalicMT
            if kind == "sans":
                spellings.append(f"Arial-{suffix}MT" if suffix else "ArialMT")
            else:
                spellings.append(f"{ps}-{suffix}MT" if suffix else f"{ps}MT")
            for spelling in spellings:
                names[spelling] = (f"{kind}-{style}", None)
    return names


NAMES = _spellings()


@cache
def _core_of(key: str) -> str:
    """The Adobe core font that one of ours stands for."""
    return next(core for ours, core in NAMES.values() if ours == key and core is not None)


# why a font was left alone, in words for a person
NO_FONT = "there is no free font with the same letter widths for it"
NOT_SIMPLE = "it is a kind of font that pdfremedy does not replace"
BAD_ENCODING = "pdfremedy cannot reproduce which character each code shows"
MISSING_GLYPH = "it can show characters that the free font does not have"
BAD_WIDTHS = "the free font has other letter widths, so text would move"
NO_WIDTHS = "the file does not say how wide its characters are"
SYMBOLIC = "it is marked as a symbol font"
DAMAGED = "its settings are damaged"


class _Leave(Exception):
    """The font stays as it is; the message says why."""


@cache
def _data() -> dict[str, Any]:
    text = (resources.files("pdfremedy") / "fonts" / "data.json").read_text("utf-8")
    return cast("dict[str, Any]", json.loads(text))


@cache
def _program(name: str) -> bytes:
    return (resources.files("pdfremedy") / "fonts" / name).read_bytes()


def _base_table(which: str) -> dict[int, str]:
    data = _data()
    table = data["fonts"]["dingbats"]["encoding"] if which == "dingbats" else None
    if table is None:
        table = data["encodings"][which]
    return {int(code): str(name) for code, name in table.items()}


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | Decimal | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _name(value: Any) -> str:
    """A PDF name without its slash, or "" for anything else."""
    if not isinstance(value, pikepdf.Name):
        return ""
    try:
        return str(value)[1:]
    except Exception:  # not UTF-8
        return ""


def _is_embedded(descriptor: Any) -> bool:
    return any(get(descriptor, k) is not None for k in ("/FontFile", "/FontFile2", "/FontFile3"))


# the tags of a long document are most of its objects, and no font is found through them
_NO_FONTS = ("/Parent", "/StructTreeRoot")


def _walk(root: Any) -> Iterator[Any]:
    """Every dictionary reachable from ``root``, each object once."""
    seen: set[tuple[int, int]] = set()
    stack: list[Any] = [root]
    count = 0
    while stack:
        node = stack.pop()
        if isinstance(node, pikepdf.Array):
            og = node.objgen
            if og != (0, 0):
                if og in seen:
                    continue
                seen.add(og)
            stack.extend(node)
            continue
        if not is_dict(node):
            continue
        og = node.objgen
        if og != (0, 0):
            if og in seen:
                continue
            seen.add(og)
        count += 1
        if count > MAX_OBJECTS:
            return
        yield node
        with contextlib.suppress(Exception):  # a key that is not text
            stack.extend(v for k, v in node.items() if k not in _NO_FONTS)


@dataclass(frozen=True)
class _Plan:
    font: Any
    name: str
    key: str  # our font: "sans-bold", ..., "dingbats"
    file: str
    truetype: bool
    encoding: Mapping[int, str]  # code -> glyph name
    reads: Mapping[int, str]  # the same, with the bullets of WinAnsi
    widths: Mapping[str, float]  # of the program that will be embedded
    add_widths: bool
    core: str | None  # the Adobe core font it stands for, if the name is a standard one


def _differences(value: Any, table: dict[int, str]) -> None:
    if value is None:
        return
    if not isinstance(value, pikepdf.Array) or len(value) > MAX_DIFFERENCES:
        raise _Leave(DAMAGED)
    code: int | None = None
    for item in cast("list[object]", value):
        if type(item) is int:
            code = item
        elif isinstance(item, pikepdf.Name) and code is not None and 0 <= code <= 255:
            name = _name(item)
            if name == ".notdef":
                table.pop(code, None)
            else:
                table[code] = name
            code += 1
        else:
            raise _Leave(DAMAGED)


def _encoding(font: Any, key: str, core: str | None, truetype: bool) -> dict[int, str]:
    """Code -> glyph name, as a reader of the file sees it now."""
    value = get(font, "/Encoding")
    named = {"/WinAnsiEncoding": "win", "/MacRomanEncoding": "mac"}
    differences: Any = None
    if isinstance(value, pikepdf.Dictionary):
        differences = get(value, "/Differences")
        value = get(value, "/BaseEncoding")
    elif value is not None and not isinstance(value, pikepdf.Name):
        raise _Leave(BAD_ENCODING)
    if key == "dingbats":
        if value is not None:
            raise _Leave(BAD_ENCODING)
        base = "dingbats"
    elif value is None:
        # only a standard Type1 font has a known built-in encoding
        if truetype or core is None:
            raise _Leave(BAD_ENCODING)
        base = "standard"
    else:
        base = named.get(str(value)) if isinstance(value, pikepdf.Name) else None
        if base is None:
            raise _Leave(BAD_ENCODING)
    table = _base_table(base)
    _differences(differences, table)
    # a TrueType font is read through the Adobe Glyph List (PDF/UA-1 7.21.6)
    if truetype and any(name not in glyphname2unicode for name in table.values()):
        raise _Leave(BAD_ENCODING)
    return table


def _declared(font: Any) -> tuple[int, list[float]] | None:
    """FirstChar and the widths, or None if the font declares none."""
    widths = get(font, "/Widths")
    if widths is None:
        return None
    first = get(font, "/FirstChar")
    last = get(font, "/LastChar")
    if not isinstance(widths, pikepdf.Array) or len(widths) > 256:
        raise _Leave(DAMAGED)
    if not isinstance(first, int) or not 0 <= first <= 255:
        raise _Leave(DAMAGED)
    numbers = [_number(w) for w in widths]
    if any(n is None for n in numbers):
        raise _Leave(DAMAGED)
    if isinstance(last, int) and first <= last:
        numbers = numbers[: last - first + 1]
    return first, cast("list[float]", numbers)


def _form_fonts(pdf: pikepdf.Pdf) -> set[tuple[int, int]]:
    """The fonts for text a person types in the form fields."""
    fonts = get(get(get(pdf.Root, "/AcroForm"), "/DR"), "/Font")
    if not is_dict(fonts):
        return set()
    return {f.objgen for f in (get(fonts, str(k)) for k in list(fonts.keys())) if is_dict(f)}


def _plan(font: Any, name: str, used: Used | None, typed: bool) -> _Plan:
    subtype = _name(get(font, "/Subtype"))
    if subtype not in ("Type1", "TrueType"):
        raise _Leave(NOT_SIMPLE)
    truetype = subtype == "TrueType"
    found = NAMES.get(name.replace(" ", ""))
    if found is None:
        raise _Leave(NO_FONT)
    key, core = found
    if key == "dingbats" and truetype:
        raise _Leave(BAD_ENCODING)
    descriptor = get(font, "/FontDescriptor")
    flags = get(descriptor, "/Flags")
    if key != "dingbats" and isinstance(flags, int) and flags & 4:
        raise _Leave(SYMBOLIC)
    encoding = _encoding(font, key, core, truetype)

    data = _data()
    ours: Mapping[str, float] = data["fonts"][key]["truetype" if truetype else "cff"]
    # The codes that must fit: those the file shows. When that is not known, or when the font
    # may show others later (form fields, or nothing shown so far), also the whole encoding.
    shown: set[int] = set()
    if used is not None and font.objgen != (0, 0):
        shown = used.get(font.objgen, shown)
    every = typed or not shown
    reads = dict(encoding)
    value = get(font, "/Encoding")
    if _name(get(value, "/BaseEncoding") if is_dict(value) else value) == "WinAnsiEncoding":
        for code in range(33, 256):  # WinAnsi shows a bullet for its unused codes
            reads.setdefault(code, "bullet")
    needed = shown | set(encoding) if every else shown
    if any(reads.get(code) not in ours for code in needed):
        raise _Leave(MISSING_GLYPH)

    declared = _declared(font)
    if declared is None:
        if core is None or (truetype and key != "dingbats"):
            raise _Leave(NO_WIDTHS)
        adobe: Mapping[str, float] = data["core_widths"][core]
        wanted = {code: adobe.get(reads[code]) for code in needed}
    else:
        first, widths = declared
        missing = _number(get(get(font, "/FontDescriptor"), "/MissingWidth")) or 0.0
        wanted = {
            code: widths[code - first] if 0 <= code - first < len(widths) else missing
            for code in needed
            if code in shown or 0 <= code - first < len(widths)
        }
    for code, width in wanted.items():
        if width is None or abs(ours[reads[code]] - width) > TOLERANCE:
            raise _Leave(BAD_WIDTHS)

    file = f"{key}.ttf" if truetype else f"{key}.cff"
    return _Plan(font, name, key, file, truetype, encoding, reads, ours, declared is None, core)


def _valid_box(value: Any) -> bool:
    if not isinstance(value, pikepdf.Array) or len(value) != 4:
        return False
    n = [_number(v) for v in value]
    return (
        all(v is not None for v in n)
        and cast(float, n[0]) < cast(float, n[2])
        and cast(float, n[1]) < cast(float, n[3])
    )


_CHECKS: dict[str, Callable[[Any], bool]] = {
    "/Flags": lambda v: isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 2**32,
    "/FontBBox": _valid_box,
    "/ItalicAngle": lambda v: _number(v) is not None,
    "/Ascent": lambda v: (_number(v) or 0) > 0,
    "/Descent": lambda v: _number(v) is not None and cast(float, _number(v)) <= 0,
    "/CapHeight": lambda v: (_number(v) or 0) > 0,
    "/StemV": lambda v: (_number(v) or 0) > 0,
}


def _descriptor(plan: _Plan, stream: Any) -> pikepdf.Dictionary:
    """A new descriptor that keeps every valid value of the old one. New, because the old one
    may be shared with a font that stays as it is."""
    old = get(plan.font, "/FontDescriptor")
    new = pikepdf.Dictionary()
    if isinstance(old, pikepdf.Dictionary):
        for k, v in old.items():
            if k not in ("/FontFile", "/FontFile2", "/FontFile3", "/CharSet", "/CIDSet"):
                new[k] = v
    ours = dict(_data()["fonts"][plan.key]["descriptor"])
    if plan.core is not None:
        # the values readers assumed so far, so that they keep grouping lines the same way
        ours.update(_data()["core_metrics"][plan.core])
    for key, valid in _CHECKS.items():
        if not valid(get(new, key)):
            value = ours[key[1:]]
            new[key] = (
                pikepdf.Array(cast("list[float]", value)) if isinstance(value, list) else value
            )
    if plan.key == "dingbats":
        new["/Flags"] = ours["Flags"]
    # Readers ignore these two in the file while a font like Arial is not embedded, and use the
    # standard ones. Keeping those keeps the order in which they read the lines.
    standard = _data()["core_metrics"][_core_of(plan.key)]
    new["/Ascent"], new["/Descent"] = standard["Ascent"], standard["Descent"]
    new["/Type"] = pikepdf.Name.FontDescriptor
    new["/FontName"] = pikepdf.Name("/" + plan.name)
    new["/FontFile2" if plan.truetype else "/FontFile3"] = stream
    return new


def _to_unicode(encoding: Mapping[int, str]) -> bytes:
    """A ToUnicode CMap for ZapfDingbats, whose glyph names are not in the Adobe Glyph List."""
    names = _data()["fonts"]["dingbats"]["unicode"]
    rows = [
        f"<{code:02X}> <{names.get(glyph, 0x20):04X}>"
        for code, glyph in sorted(encoding.items())
        if glyph in names or glyph == "space"
    ]
    blocks = [
        f"{len(rows[i : i + 100])} beginbfchar\n" + "\n".join(rows[i : i + 100]) + "\nendbfchar"
        for i in range(0, len(rows), 100)
    ]
    return "\n".join(
        [
            "/CIDInit /ProcSet findresource begin",
            "12 dict begin",
            "begincmap",
            "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
            "/CMapName /Adobe-Identity-UCS def",
            "/CMapType 2 def",
            "1 begincodespacerange",
            "<00> <FF>",
            "endcodespacerange",
            *blocks,
            "endcmap",
            "CMapName currentdict /CMap defineresource pop",
            "end",
            "end",
        ]
    ).encode("ascii")


class _Writer:
    """Embeds, keeping one copy of each program and ToUnicode map in the document."""

    def __init__(self, pdf: pikepdf.Pdf) -> None:
        self.pdf = pdf
        self.programs: dict[str, Any] = {}
        self.maps: dict[bytes, Any] = {}

    def _stream(self, plan: _Plan) -> Any:
        if plan.file not in self.programs:
            data = _program(plan.file)
            stream = self.pdf.make_stream(data)
            if plan.truetype:
                stream["/Length1"] = len(data)
            else:
                stream["/Subtype"] = pikepdf.Name.Type1C
            self.programs[plan.file] = stream
        return self.programs[plan.file]

    def embed(self, plan: _Plan) -> None:
        font = plan.font
        descriptor = self.pdf.make_indirect(_descriptor(plan, self._stream(plan)))
        if plan.add_widths:
            # WinAnsi shows a bullet for its unused codes; other unused codes show nothing
            first, last = min(plan.reads), max(plan.reads)
            widths = [
                round(plan.widths.get(plan.reads.get(code, ""), 0))
                for code in range(first, last + 1)
            ]
            font["/FirstChar"] = first
            font["/LastChar"] = last
            font["/Widths"] = pikepdf.Array(widths)
        font["/FontDescriptor"] = descriptor
        if plan.key == "dingbats" and get(font, "/ToUnicode") is None:
            cmap = _to_unicode(plan.encoding)
            if cmap not in self.maps:
                self.maps[cmap] = self.pdf.make_stream(cmap)
            font["/ToUnicode"] = self.maps[cmap]


def _missing_fonts(pdf: pikepdf.Pdf) -> Iterator[tuple[Any, str]]:
    """Font dictionaries with no font program, and their names."""
    for node in _walk(pdf.Root):
        subtype = _name(get(node, "/Subtype"))
        if subtype not in ("Type1", "TrueType", "MMType1", "Type0"):
            continue
        name = _name(get(node, "/BaseFont"))
        if not name:
            continue
        if subtype == "Type0":
            kids = get(node, "/DescendantFonts")
            kid = kids[0] if isinstance(kids, pikepdf.Array) and len(kids) else None
            if not is_dict(kid) or _is_embedded(get(kid, "/FontDescriptor")):
                continue
        elif _is_embedded(get(node, "/FontDescriptor")):
            continue
        yield node, name


class FontsPass:
    """Embed a free font with the same widths in place of Helvetica/Arial, Times, Courier or
    ZapfDingbats when the file did not include them (PDF/UA-1 7.21.4.1-1).

    Only simple fonts on a closed list of names are touched, and only when every code the file
    shows has a glyph whose width is the declared one. For the fonts of form fields, for those
    that show nothing yet and when the codes are not known, every code of the encoding must fit.
    So no text moves. A /TrueType font gets a TrueType program, a /Type1 font a CFF with the same
    glyph names, so each code shows the character it showed. The dictionary keeps its
    name, encoding and widths.
    """

    name: ClassVar[str] = "fonts"
    rules: ClassVar[tuple[str, ...]] = ("7.21.4.1-1",)

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult:
        del ctx
        missing = list(_missing_fonts(pdf))
        if not missing:
            return PassResult()
        typed = _form_fonts(pdf)
        used = used_codes(pdf)
        writer = _Writer(pdf)
        embedded: dict[str, None] = {}
        left: dict[tuple[str, str], None] = {}
        for font, name in missing:
            # a missing font that shows nothing is not a problem to report
            unused = used is not None and font.objgen != (0, 0) and not used.get(font.objgen)
            shown = name[:MAX_NAME]
            try:
                plan = _plan(font, name, used, font.objgen in typed)
                writer.embed(plan)
                embedded[shown] = None
            except _Leave as why:
                if unused:
                    continue
                left[(shown, str(why))] = None
            except Exception:  # hostile values must not stop the other fonts
                if not unused:
                    left[(shown, DAMAGED)] = None
        changes = tuple(
            Note(
                f"Embedded a free font with the same letter widths in place of {name}, "
                "which the file did not include."
            )
            for name in list(embedded)[:MAX_NOTES]
        )
        pending = tuple(
            Note(f"The font {name} is not in the file and was not replaced: {why}.")
            for name, why in list(left)[:MAX_NOTES]
        )
        return PassResult(changes, pending)

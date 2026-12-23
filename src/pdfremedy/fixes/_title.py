"""Judging titles: what makes one good, and what page 1 suggests."""

from __future__ import annotations

import importlib
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from typing import Any

from pdfremedy.fixes._pdfminer import Line

MIN_LENGTH = 4
MAX_LENGTH = 200
MIN_SIZE_RATIO = 1.2  # the candidate must be at least this much larger than the body text

_EXTENSIONS = (
    "doc|docx|docm|dot|dotx|pdf|indd|ppt|pptx|pps|ppsx|xls|xlsx|xlsm|qxd|qxp|rtf|odt|odp|ods|"
    "txt|tex|pub|vsd|vsdx|ai|psd|eps|ps|htm|html|xml|cdr|pages|key|numbers|wpd|wps|tmp|mpp"
)
_PLACEHOLDERS = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"microsoft (?:word|powerpoint|excel|publisher|visio|access|project)\b.*",
        r"(?:untitled|new)(?: (?:document|presentation|file))?\s*\d*",
        r"(?:document|presentation|book|sheet|slide|page)\s*\d*",
        r"powerpoint presentation",
        r"(?:\w[\w .,()&'-]*)\.(?:" + _EXTENSIONS + r")",
        r"(?:[a-z]:\\|\\\\|/).*",
    )
]
_MOJIBAKE = re.compile(
    r"\ufeff|\ufffd|\xfe\xff|\xff\xfe|\xc3[\x80-\xbf]|\xe2\u20ac|\xc2[\xa0-\xbf]"
)
_WHITESPACE = re.compile(r"\s+")


def normalize_title(raw: str) -> str:
    """Drop control characters, collapse every whitespace run (newlines included) to one space."""
    spaced = (" " if ch.isspace() else ch for ch in raw)
    kept = "".join(ch for ch in spaced if unicodedata.category(ch) != "Cc")
    return _WHITESPACE.sub(" ", kept).strip()


def validate_title(raw: str) -> str:
    """The title a person asked for, normalized. Raises ValueError for an empty one, one over
    ``MAX_LENGTH`` characters, or one with control characters (a newline or tab counts)."""
    if any(unicodedata.category(ch) == "Cc" for ch in raw):
        raise ValueError("--title cannot contain control characters.")
    title = normalize_title(raw)
    if not title:
        raise ValueError("--title cannot be empty.")
    if len(title) > MAX_LENGTH:
        raise ValueError(f"--title is {len(title)} characters; the limit is {MAX_LENGTH}.")
    return title


_DC = "http://purl.org/dc/elements/1.1/"
_RDF = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"
_XML = "http://www.w3.org/XML/1998/namespace"


_PDFUA_ID = "http://www.aiim.org/pdfua/ns/id/"
_PDFA_ID = "http://www.aiim.org/pdfa/ns/id/"


def has_dtd(xmp: bytes) -> bool:
    """XMP does not allow a DTD, and an entity left unexpanded would become text like "&e;"."""
    return any(
        mark.encode(enc) in xmp
        for mark in ("<!DOCTYPE", "<!ENTITY")
        for enc in ("ascii", "utf-16-le", "utf-16-be")
    )


def _parse(xmp: bytes) -> Any:
    """The root of an XMP packet, parsed without entities, DTDs or network."""
    etree: Any = importlib.import_module("lxml.etree")  # untyped; pikepdf depends on it
    parser = etree.XMLParser(
        resolve_entities=False,
        no_network=True,
        load_dtd=False,
        dtd_validation=False,
        huge_tree=False,
    )
    return etree.fromstring(xmp, parser)


def has_iso_part(xmp: bytes) -> bool:
    """True if the packet has any ``pdfuaid:part`` or ``pdfaid:part``, as element or attribute.
    Raises on malformed XML."""
    parts = [f"{{{ns}}}part" for ns in (_PDFUA_ID, _PDFA_ID)]
    return any(el.tag == p or p in el.attrib for el in _parse(xmp).iter() for p in parts)


def alt_titles(xmp: bytes) -> dict[str, str]:
    """The ``dc:title`` language alternatives of an XMP packet, keyed by lower-case language
    tag (``x-default`` included). Parsed without entities, DTDs or network. Empty if there is
    no ``rdf:Alt`` title; raises on malformed XML."""
    root = _parse(xmp)
    out: dict[str, str] = {}
    for title in root.iter(f"{{{_DC}}}title"):
        for item in title.iter(f"{{{_RDF}}}li"):
            lang = (item.get(f"{{{_XML}}}lang") or "x-default").lower()
            out.setdefault(lang, "".join(item.itertext()))
    return out


def title_form(xmp: bytes) -> str:
    """How the document's ``dc:title`` is written (7.1-9): ``ok`` when there is none or it is an
    ``rdf:Alt`` whose entries all name a language; ``single`` when it is anything else but holds
    one text, so writing it again loses nothing; ``unclear`` otherwise. Titles of other things in
    the packet (ingredients, history) are not looked at. Raises on malformed XML."""
    tag, alt, li = f"{{{_DC}}}title", f"{{{_RDF}}}Alt", f"{{{_RDF}}}li"
    lang = f"{{{_XML}}}lang"
    root = _parse(xmp)
    rdf = root if root.tag == f"{{{_RDF}}}RDF" else root.find(f".//{{{_RDF}}}RDF")
    if rdf is None:
        return "ok"
    texts: list[str] = []
    elements: list[Any] = []
    for description in rdf.findall(f"{{{_RDF}}}Description"):
        if tag in description.attrib:
            texts.append(description.attrib[tag])
        elements.extend(description.findall(tag))
    if not texts and not elements:
        return "ok"
    if not texts and len(elements) == 1 and not elements[0].attrib and len(elements[0]) == 1:
        items = list(elements[0][0])
        if (
            elements[0][0].tag == alt
            and items
            and all(i.tag == li and i.get(lang) is not None for i in items)
        ):
            return "ok"
    for el in elements:
        if set(el.attrib) - {lang}:
            return "unclear"
        nodes = el.findall(f"*/{li}") if len(el) else [el]
        if len(el) > 1 or not nodes or any(len(n) for n in nodes):
            return "unclear"
        texts.extend(n.text or "" for n in nodes)
    return "single" if len(set(texts)) == 1 else "unclear"


def _is_file_name(title: str, stem: str) -> bool:
    """``fall_2026-final`` in ``fall_2026-final.pdf`` is a file name, not a title. A title with
    spaces is kept even if the file was named after it."""
    return " " not in title and title.casefold() == stem.casefold()


def is_good_title(raw: object, source_stem: str = "") -> bool:
    """True if ``raw`` is a real title: text with letters, not a placeholder, not mojibake."""
    if not isinstance(raw, str) or _MOJIBAKE.search(raw):
        return False
    title = normalize_title(raw)
    if not any(ch.isalpha() for ch in title):
        return False
    if any(p.fullmatch(title) for p in _PLACEHOLDERS):
        return False
    return not _is_file_name(title, source_stem)


def _has_junk(text: str) -> bool:
    return "(cid:" in text or any(unicodedata.category(ch) in {"Co", "Cs", "Cn"} for ch in text)


def pick_candidate(lines: Sequence[Line], page_height: float, source_stem: str = "") -> str | None:
    """The page-1 title, or None unless one block of text clearly stands out.

    Candidate: the largest font size among lines in the top half, merging consecutive lines
    of that size. It must be at least ``MIN_SIZE_RATIO`` times the body size (the most common
    size by characters), and exactly one such block must exist.
    """
    if not lines or page_height <= 0:
        return None
    by_size: Counter[float] = Counter()
    for ln in lines:
        by_size[ln.size] += ln.chars
    body = max(by_size, key=lambda s: (by_size[s], -s))
    top = [(i, ln) for i, ln in enumerate(lines) if (ln.y0 + ln.y1) / 2 >= page_height / 2]
    if not top:
        return None
    biggest = max(ln.size for _, ln in top)
    if body <= 0 or biggest < body * MIN_SIZE_RATIO:
        return None
    runs: list[list[Line]] = []
    last = -2
    for i, ln in enumerate(lines):
        if ln.size != biggest or (ln.y0 + ln.y1) / 2 < page_height / 2:
            continue
        if i == last + 1:
            runs[-1].append(ln)
        else:
            runs.append([ln])
        last = i
    if len(runs) != 1:
        return None
    text = normalize_title(" ".join(ln.text for ln in runs[0]))
    if not (MIN_LENGTH <= len(text) <= MAX_LENGTH) or _has_junk(text):
        return None
    return text if is_good_title(text, source_stem) else None

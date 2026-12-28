"""Judging titles: what makes one good, and what page 1 suggests."""

from __future__ import annotations

import importlib
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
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


# RDF's own attributes, which old files write with no namespace
_RDF_ATTRIBUTES = frozenset({"about", "ID", "resource", "parseType", "bagID", "aboutEach"})


def drop_bare_titles(xmp: bytes, title: str | None) -> tuple[bytes | None, bool]:
    """Some producers (Equidox 7) write ``<title>`` in no namespace next to the properties. XMP
    does not allow that, and a validator then reads none of the packet. Returns the packet
    without those elements (None if there is nothing to take out), and whether any property
    with no namespace is left. An element goes only when it describes the document (not, say,
    a picture in it) and all it says is ``title``; None takes all of those. Raises on malformed
    XML."""
    etree: Any = importlib.import_module("lxml.etree")
    alt, li = f"{{{_RDF}}}Alt", f"{{{_RDF}}}li"
    root = _parse(xmp)
    rdf = root if root.tag == f"{{{_RDF}}}RDF" else root.find(f".//{{{_RDF}}}RDF")
    if rdf is None:
        return None, False
    changed = False
    for description in rdf.findall(f"{{{_RDF}}}Description"):
        for el in description.findall("title"):
            nodes = el.findall(f"{alt}/{li}") if len(el) else [el]
            plain = len(el) <= 1 and bool(nodes) and not any(len(n) for n in nodes)
            whole = "".join(n.text or "" for n in nodes)
            plain = plain and "".join(el.itertext()).split() == whole.split()
            same = plain and all(normalize_title(n.text or "") == title for n in nodes)
            if not (same or title is None):
                continue
            before = el.getprevious()
            if el.tail and before is not None:
                before.tail = (before.tail or "") + el.tail
            elif el.tail:
                description.text = (description.text or "") + el.tail
            description.remove(el)
            changed = True
    left = any(
        isinstance(el.tag, str)
        and (
            not el.tag.startswith("{")
            or any(not k.startswith("{") and k not in _RDF_ATTRIBUTES for k in el.attrib)
        )
        for el in rdf.iter()
    )
    if not changed:
        return None, left
    return etree.tostring(root.getroottree(), encoding="utf-8"), left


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


def is_candidate(text: str, source_stem: str = "") -> bool:
    """True if text read from the page is fit to be offered as a title."""
    if not (MIN_LENGTH <= len(text) <= MAX_LENGTH) or _has_junk(text):
        return False
    return is_good_title(text, source_stem)


def same_words(one: str, other: str) -> bool:
    """The same words in the same order, whatever the case, the punctuation and the ligatures."""
    a, b = (re.findall(r"\w+", unicodedata.normalize("NFKC", t).casefold()) for t in (one, other))
    return bool(a) and a == b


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
    return text if is_candidate(text, source_stem) else None


# A title that passes the check can still be wrong. Saying so is a warning for a person: the
# title is kept and written as it is.
FILE_NAME = "It looks like a file name."
OTHER_YEAR = "Its year is not the one in the heading of page 1."
_FILE_NAMES = [
    re.compile(p)
    for p in (
        r"%20",
        r"[^\W_]_[^\W_]",
        # the rest only for a title written as one word
        r"^(?=\S*$)\S*%[0-9A-Fa-f]{2}",
        r"^(?=\S*$)\S*[A-Za-z]{3}(?:19|20)\d\d",
        r"^(?=\S*$)\S*\dv\d{1,2}$",
        r"^[A-Za-z]{5,}(?:-[A-Za-z]{5,})+$",
    )
]
# 2026, 2026-27, 2026/2027; the second part is checked in _years
_YEARS = re.compile(r"(?<!\d)((?:19|20)\d\d)(?:\s?[-/\u2010-\u2015]\s?(\d{4}|\d\d))?(?!\d)")
_MAX_SPAN = 10  # years of the longest range read as one


@dataclass(frozen=True)
class Doubt:
    """Why a title that is kept may be wrong."""

    title: str
    why: str


def _years(text: str) -> set[tuple[int, int]]:
    """The years a text names: (first, last) of each year or range of years."""
    found: set[tuple[int, int]] = set()
    for match in _YEARS.finditer(text):
        first = int(match[1])
        second = match[2]
        if second is None:
            found.add((first, first))
        elif len(second) == 2:
            last = first + 1 if int(second) == (first + 1) % 100 else first
            found.add((first, last))
        elif 0 <= int(second) - first <= _MAX_SPAN:
            found.add((first, int(second)))
        else:
            found |= {(first, first)}
            if second.startswith(("19", "20")):
                found.add((int(second), int(second)))
    return found


def _same_years(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Two ranges must be equal; a single year also fits a range that holds it."""
    if a == b:
        return True
    one, other = (a, b) if a[0] == a[1] else (b, a)
    return one[0] == one[1] and other[0] <= one[0] <= other[1]


def names_years(title: str) -> bool:
    return bool(_years(title))


def title_doubt(title: str, lines: Sequence[Line] = (), page_height: float = 0.0) -> str | None:
    """Why ``title`` is doubtful, or None. ``lines`` are those of page 1, needed only for a
    title that names years."""
    one_word = " " not in title
    if any(p.search(title) for p in _FILE_NAMES) or (one_word and title.islower()):
        return FILE_NAME
    named = _years(title)
    top = [ln for ln in lines if (ln.y0 + ln.y1) / 2 >= page_height / 2]
    if not named or not top:
        return None
    biggest = max(ln.size for ln in top)
    cover = _years(" ".join(ln.text for ln in top if ln.size == biggest))
    if cover and not any(_same_years(a, b) for a in named for b in cover):
        return OTHER_YEAR
    return None

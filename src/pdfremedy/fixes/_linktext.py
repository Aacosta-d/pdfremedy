"""Find the text under a link annotation, and decide whether a string is fit to be a description.

Annotation rectangles are in default user space. pdfminer reports characters after applying
the page's MediaBox origin and /Rotate, using the matrices in ``PDFPageInterpreter.process_page``.
``to_layout_space`` repeats those four cases, so a link rectangle and a character box end up in
the same space.

Known limit: pdfminer returns characters in the order the content stream draws them, so
right-to-left text comes out in visual order. Text with any strong right-to-left character is
rejected rather than guessed at (see ``clean_text``).
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pikepdf
from pdfminer.layout import LAParams, LTChar, LTTextLine
from pdfminer.pdfinterp import PDFResourceManager
from pdfminer.pdfpage import PDFPage

from pdfremedy.fixes import _pages
from pdfremedy.fixes._fastdevice import FastAggregator
from pdfremedy.fixes._fasttokens import FastInterpreter
from pdfremedy.fixes._util import get

# A screen reader reads /Contents aloud in full. 300 characters is already about 20 seconds.
# Text over the cap is not truncated, since a cut sentence can say something else.
MAX_TEXT = 300
MAX_URL = 2048
MAX_QUADS = 32
MAX_NODES_PER_PAGE = 500_000
_LAPARAMS = LAParams(boxes_flow=None, all_texts=True)
_SPACES = re.compile(r"\s+")
_BIDI_CONTROLS = frozenset("‪‫‬‭‮⁦⁧⁨⁩")
_RTL = frozenset({"R", "AL", "RLE", "RLO", "RLI"})
_BAD_CATEGORIES = frozenset({"Cc", "Co", "Cn", "Cs"})

Rect = tuple[float, float, float, float]


def number(value: Any) -> float | None:
    """A finite float from a PDF number (int or real), else None. Booleans are not numbers."""
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        return None
    try:
        f = float(value)
    except (OverflowError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _numbers(value: Any, count_ok: Callable[[int], bool]) -> list[float] | None:
    if not isinstance(value, pikepdf.Array) or not count_ok(len(value)):
        return None
    out: list[float] = []
    for item in value:
        f = number(item)
        if f is None:
            return None
        out.append(f)
    return out


def annotation_rect(annot: Any) -> Rect | None:
    """The annotation's /Rect with corners put in order, or None if absent or malformed."""
    try:
        nums = _numbers(annot.get("/Rect"), lambda n: n == 4)
    except Exception:
        return None
    if nums is None:
        return None
    x0, y0, x1, y1 = nums
    return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))


def link_regions(annot: Any) -> list[Rect] | None:
    """Areas where a link's text can be, in default user space.

    ``/QuadPoints`` when valid: a sane count, each quad has area and lies inside ``/Rect``
    grown by a margin. Otherwise ``/Rect``. None when there is no usable ``/Rect`` or it has no
    area. Each quad is replaced by its bounding box.
    """
    rect = annotation_rect(annot)
    if rect is None or rect[2] <= rect[0] or rect[3] <= rect[1]:
        return None
    try:
        quads = _numbers(
            annot.get("/QuadPoints"), lambda n: n > 0 and n % 8 == 0 and n <= 8 * MAX_QUADS
        )
    except Exception:
        quads = None
    if quads is None:
        return [rect]
    pad = max(2.0, 0.25 * min(rect[2] - rect[0], rect[3] - rect[1]))
    boxes: list[Rect] = []
    for i in range(0, len(quads), 8):
        xs = quads[i : i + 8 : 2]
        ys = quads[i + 1 : i + 8 : 2]
        box = (min(xs), min(ys), max(xs), max(ys))
        inside = (
            box[0] >= rect[0] - pad
            and box[1] >= rect[1] - pad
            and box[2] <= rect[2] + pad
            and box[3] <= rect[3] + pad
        )
        if box[2] <= box[0] or box[3] <= box[1] or not inside:
            return [rect]
        boxes.append(box)
    return boxes


def to_layout_space(rect: Rect, mediabox: Sequence[float], rotate: int) -> Rect:
    """Move a rectangle from default user space to pdfminer's page space."""
    x0, y0, x1, y1 = mediabox
    corners = [(rect[0], rect[1]), (rect[2], rect[1]), (rect[0], rect[3]), (rect[2], rect[3])]
    moved: list[tuple[float, float]] = []
    for x, y in corners:
        if rotate == 90:
            moved.append((y - y0, x1 - x))
        elif rotate == 180:
            moved.append((x1 - x, y1 - y))
        elif rotate == 270:
            moved.append((y1 - y, x - x0))
        else:
            moved.append((x - x0, y - y0))
    xs = [p[0] for p in moved]
    ys = [p[1] for p in moved]
    return (min(xs), min(ys), max(xs), max(ys))


_LEADER = re.compile(r"(?:[._·…][ \t]*){4,}")
_LIGATURES = {
    "ﬀ": "ff",
    "ﬁ": "fi",
    "ﬂ": "fl",
    "ﬃ": "ffi",
    "ﬄ": "ffl",
    "ﬅ": "st",
    "ﬆ": "st",
}
_URLISH = re.compile(r"(?:(?:https?|ftp)://\S+|www\.\S+|mailto:\S+|[^\s@]+@[^\s@]+\.[^\s@]+)")
_ONLY_SCHEME = re.compile(r"(?:https?|ftp)(?::/{0,2})?|mailto:?", re.IGNORECASE)
_BRACKETS = (("(", ")"), ("[", "]"), ("{", "}"))
_QUOTE_PAIRS = (
    ("\u201c", "\u201d"),
    ("\u2018", "\u2019"),
    ("\u00ab", "\u00bb"),
    ("\u2039", "\u203a"),
)


def _strip_ends(text: str) -> str:
    """Remove punctuation that is left over at the ends of a cut-out piece of text: commas,
    semicolons and colons, and brackets or quotes that have no partner."""
    while True:
        before = text
        text = text.strip().strip(",;:").strip()
        if not text:
            return text
        for opener, closer in _BRACKETS:
            if text.endswith(closer) and text.count(closer) > text.count(opener):
                text = text[:-1]
            elif text.startswith(opener) and text.count(opener) > text.count(closer):
                text = text[1:]
        for opener, closer in _QUOTE_PAIRS:
            if text.startswith(closer) or text.endswith(opener):
                text = text[1:] if text.startswith(closer) else text[:-1]
            elif text.startswith(opener) and text.count(opener) > text.count(closer):
                text = text[1:]
            elif text.endswith(closer) and text.count(closer) > text.count(opener):
                text = text[:-1]
        if text.count('"') % 2 == 1:
            if text.startswith('"'):
                text = text[1:]
            elif text.endswith('"'):
                text = text[:-1]
        if text == before:
            return text


def tidy(text: str) -> str:
    """Latin ligatures as letters, leader runs (``.....``) as one space, stray punctuation off
    the ends. A final ``.`` is dropped only from a web address or an e-mail address."""
    text = "".join(_LIGATURES.get(ch, ch) for ch in text)
    text = _LEADER.sub(" ", text)
    text = _strip_ends(_SPACES.sub(" ", text))
    if text.endswith(".") and not text.endswith("..") and _URLISH.fullmatch(text):
        text = text[:-1]
    return text


def clean_text(raw: str) -> str | None:
    """Tidy text taken from the page and return it, or None if it is not fit to describe a link.

    Rejected: ``(cid:`` markers (unmapped glyphs), control, private-use, unassigned or
    surrogate characters, U+FFFD, bidi overrides, any strong right-to-left character (pdfminer
    gives visual order, so the text would be reversed), no letter or digit (also after
    :func:`tidy`), over ``MAX_TEXT``.
    """
    if "(cid:" in raw:
        return None
    text = _SPACES.sub(" ", raw.replace("­", "")).strip()
    if not text or len(text) > MAX_TEXT:
        return None
    for ch in text:
        if ch in _BIDI_CONTROLS or ch == "�":
            return None
        if unicodedata.category(ch) in _BAD_CATEGORIES or unicodedata.bidirectional(ch) in _RTL:
            return None
    text = tidy(text)
    if not any(ch.isalnum() for ch in text) or _ONLY_SCHEME.fullmatch(text):
        return None
    return text


def clean_uri(raw: str) -> str | None:
    """A link target as a description: ``mailto:`` and ``tel:`` lose their scheme, ``mailto:``
    loses its query. None for empty text, control characters or bidi overrides."""
    text = raw.strip()
    lower = text.lower()
    if lower.startswith("mailto:"):
        text = text[7:].split("?", 1)[0].strip()
    elif lower.startswith("tel:"):
        text = text[4:].strip()
    if not text or len(text) > MAX_URL:
        return None
    for ch in text:
        if ch in _BIDI_CONTROLS or unicodedata.category(ch) in _BAD_CATEGORIES:
            return None
    return text


_UNSPACED = ("CJK", "HIRAGANA", "KATAKANA", "THAI", "LAO", "KHMER", "MYANMAR")


def _is_unspaced_script(ch: str) -> bool:
    """True for scripts written without spaces between words: each character stands alone."""
    try:
        return unicodedata.name(ch[0]).startswith(_UNSPACED)
    except (ValueError, IndexError):
        return False


def _is_word_text(text: str) -> bool:
    return bool(text) and all(
        (c.isalnum() or unicodedata.category(c).startswith("M")) and not _is_unspaced_script(c)
        for c in text
    )


@dataclass(frozen=True)
class Row:
    """Text of one visual line inside a link, with where it is (layout space)."""

    text: str
    y: float  # vertical centre
    height: float
    x0: float
    x1: float


def _centre_inside(ch: LTChar, regions: Sequence[Rect]) -> bool:
    cx = (ch.x0 + ch.x1) / 2
    cy = (ch.y0 + ch.y1) / 2
    return any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in regions)


def _units(line: LTTextLine) -> Iterator[list[LTChar] | None]:
    """The line as words and single characters. A word is a maximal run of letters and digits
    (combining marks, and apostrophes between letters, belong to it). ``None`` marks a space
    the layout put between characters."""
    elems: list[LTChar | None] = []
    for node in line:
        if isinstance(node, LTChar):
            elems.append(node)
        elif node.get_text() == " ":
            elems.append(None)
    word = [e is not None and _is_word_text(e.get_text()) for e in elems]
    for i, e in enumerate(elems):
        if (
            e is not None
            and e.get_text() in ("'", "\u2019")
            and 0 < i < len(elems) - 1
            and word[i - 1]
            and word[i + 1]
        ):
            word[i] = True
    run: list[LTChar] = []
    for e, w in zip(elems, word, strict=True):
        if e is not None and w:
            run.append(e)
            continue
        if run:
            yield run
            run = []
        yield None if e is None else [e]
    if run:
        yield run


def _line_row(line: LTTextLine, regions: Sequence[Rect]) -> Row | None:
    out: list[str] = []
    chars: list[LTChar] = []
    gap = False  # a space or skipped unit since the last included character
    for unit in _units(line):
        if unit is None:
            gap = True
            continue
        inside = sum(_centre_inside(ch, regions) for ch in unit)
        is_word = len(unit) > 1 or _is_word_text(unit[0].get_text())
        keep = 2 * inside >= len(unit) if is_word else inside > 0
        if not keep:
            gap = True
            continue
        if gap and out and not out[-1].isspace():
            out.append(" ")
        gap = False
        out.extend(ch.get_text() for ch in unit)
        chars.extend(unit)
    if not chars:
        return None
    ys = [(c.y0 + c.y1) / 2 for c in chars]
    return Row(
        "".join(out),
        sum(ys) / len(ys),
        max(float(c.y1 - c.y0) for c in chars),
        float(min(c.x0 for c in chars)),
        float(max(c.x1 for c in chars)),
    )


def _rows(rows: list[Row]) -> list[Row]:
    """Top to bottom, left to right. Pieces whose vertical centres are within half a line
    height are one visual line."""
    rows = sorted(rows, key=lambda p: -p.y)
    lines: list[list[Row]] = []
    for p in rows:
        if lines and abs(lines[-1][0].y - p.y) <= 0.5 * max(lines[-1][0].height, p.height):
            lines[-1].append(p)
        else:
            lines.append([p])
    out: list[Row] = []
    for line in lines:
        line.sort(key=lambda q: q.x0)
        out.append(
            Row(
                " ".join(p.text for p in line),
                sum(p.y for p in line) / len(line),
                max(p.height for p in line),
                min(p.x0 for p in line),
                max(p.x1 for p in line),
            )
        )
    return out


def _text_lines(layout: Any) -> Iterator[LTTextLine]:
    stack: list[Any] = [layout]
    seen = 0
    while stack:
        node = stack.pop()
        seen += 1
        if seen > MAX_NODES_PER_PAGE:
            raise RuntimeError("page layout too large")
        if isinstance(node, LTTextLine):
            yield node
        elif hasattr(node, "__iter__"):
            stack.extend(reversed(list(node)))


@dataclass(frozen=True)
class PlacedLine:
    """A text line and the box around the centres of its characters. A line whose box touches
    no region has no character in it, and most lines of a page are ruled out that way."""

    line: LTTextLine
    centres: Rect


def placed(lines: Iterable[LTTextLine]) -> list[PlacedLine]:
    out: list[PlacedLine] = []
    for line in lines:
        middles = [((c.x0 + c.x1) / 2, (c.y0 + c.y1) / 2) for c in line if isinstance(c, LTChar)]
        # a centre that is not a number is in no region
        xs = [x for x, y in middles if x == x and y == y]
        ys = [y for x, y in middles if x == x and y == y]
        if xs:
            out.append(PlacedLine(line, (min(xs), min(ys), max(xs), max(ys))))
    return out


def _touches(a: Rect, b: Rect) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def rows_in_regions(lines: Iterable[PlacedLine], regions: Sequence[Rect]) -> list[Row]:
    found = (
        _line_row(p.line, regions) for p in lines if any(_touches(p.centres, r) for r in regions)
    )
    return _rows([row for row in found if row is not None])


@dataclass(frozen=True)
class Request:
    """Links on one page that need text. ``regions[i]`` is in default user space."""

    page_index: int
    page_objid: int
    regions: list[list[Rect]]


def extract(path: Path, requests: Sequence[Request]) -> dict[tuple[int, int], list[Row]]:
    """Text for each requested link, keyed by ``(page_index, i)``.

    A missing key means the page could not be read (pdfminer failed or the page did not match).
    An empty list means no text is under the link. Only the requested pages are interpreted.
    """
    wanted = {r.page_index: r for r in requests}
    return {
        (index, i): rows
        for index, links in _pages.read(_read, path, wanted)
        for i, rows in enumerate(links)
    }


def _read(path: Path, wanted: dict[int, Request]) -> Iterator[tuple[int, list[list[Row]]]]:
    if not wanted:
        return
    rsrc = PDFResourceManager()
    device = FastAggregator(rsrc, laparams=_LAPARAMS)
    interp = FastInterpreter(rsrc, device)
    with path.open("rb") as fh:
        try:
            for index, page in enumerate(PDFPage.get_pages(fh, check_extractable=False)):
                req = wanted.get(index)
                if req is None:
                    if index >= max(wanted):
                        break
                    continue
                if page.pageid != req.page_objid:
                    continue
                try:
                    interp.process_page(page)
                    lines = placed(_text_lines(device.get_result()))
                    rotate = page.rotate if page.rotate in (90, 180, 270) else 0
                    mediabox = page.mediabox
                    links = [
                        rows_in_regions(
                            lines, [to_layout_space(r, mediabox, rotate) for r in regions]
                        )
                        for regions in req.regions
                    ]
                except Exception:  # noqa: S112  (a page pdfminer cannot read: no text for it)
                    continue
                yield index, links
        except Exception:  # noqa: S110  (a file pdfminer cannot read: keep what we have)
            pass


def uri_of(annot: Any) -> str | None:
    """The ``/A /URI`` string of a link, if the action is a URI action. Never followed."""
    action = get(annot, "/A")
    if get(action, "/S") != pikepdf.Name.URI:
        return None
    value = get(action, "/URI")
    if not isinstance(value, pikepdf.String):
        return None
    try:
        return clean_uri(str(value))
    except Exception:
        return None


# ---- pieces of one wrapped link

_SCHEME = re.compile(r"^(?:[a-z][a-z0-9+.-]*://|mailto:)", re.IGNORECASE)
_ANY_SCHEME = re.compile(r"[a-z][a-z0-9+.-]*://", re.IGNORECASE)
_ELLIPSIS = re.compile(r"(?:…|\.{3})$")


def _bare(url: str) -> str:
    """A web address without its scheme and trailing slash, in lower case, for comparing."""
    return _SCHEME.sub("", url.strip()).rstrip("/").lower()


def _skeleton(text: str) -> str:
    """Only the letters and digits, in lower case: pieces of a wrapped address can differ from
    the address in dashes, dots and slashes (a hyphen at a line end, a dot shown twice)."""
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _drop_shared_characters(rows: Sequence[Row]) -> list[tuple[str, bool]]:
    """Texts of the rows, where a character that sits in the link areas of two neighbouring
    pieces (so two rows both read it) is kept once. The flag says the text continues the
    previous one with nothing between them."""
    out: list[tuple[str, bool]] = []
    prev: Row | None = None
    for row in rows:
        text = row.text.strip()
        glue = False
        if (
            prev is not None
            and abs(prev.y - row.y) <= 0.5 * max(prev.height, row.height)
            and row.x0 < prev.x1 - 0.1 * row.height
        ):
            before = out[-1][0]
            for k in range(min(4, len(text), len(before)), 0, -1):
                if before.endswith(text[:k]):
                    text = text[k:]
                    glue = True
                    break
        if text:
            out.append((text, glue))
            prev = row
    return out


_HYPHENS = "-\u2010\u2011"


def _join_lines(parts: Sequence[tuple[str, bool]]) -> str:
    """Join with a space. A hyphen written at the end of a line and again at the start of the
    next (``One-`` / ``-Pager``) is one hyphen, with nothing around it."""
    out = parts[0][0]
    for text, glue in parts[1:]:
        if glue:
            out += text
        elif out[-1] in _HYPHENS and text[:1] == out[-1]:
            out += text[1:]
        else:
            out += " " + text
    return out


def compose(rows: Sequence[Row], uri: str | None) -> str | None:
    """One description from the lines of a link, or of the pieces of a wrapped link.

    Lines are joined with a space, except when they are one web or e-mail address that wrapped:
    then the pieces have no spaces and, put together, they are the link's address (ignoring
    punctuation and the scheme), so the address is used as it is. If they are only the start of
    the address, or the text is cut short with an ellipsis, they are joined without a space.
    """
    parts = _drop_shared_characters(rows)
    if not parts:
        return None
    texts = [t for t, _ in parts]
    if len(texts) > 1 and uri is not None and not any(re.search(r"\s", t) for t in texts):
        glued = "".join(texts)
        target = _skeleton(_bare(uri))
        cut = _ELLIPSIS.search(glued)
        if cut is not None:
            head = _skeleton(glued[: cut.start()])
            if head and target.startswith(head):
                return clean_text(uri)
        else:
            mine = _skeleton(_ANY_SCHEME.sub("", glued, count=1))
            if mine and mine == target:
                return clean_text(uri)
            if mine and mine in target:
                return clean_text(glued)
    return _snap_to_uri(clean_text(_join_lines(parts)), uri)


def _snap_to_uri(text: str | None, uri: str | None) -> str | None:
    """If the text ends in the start of the link's own address (the link area stopped short),
    finish it with the address. E-mail addresses are always completed; a web address only when
    the cut falls inside a word of it."""
    if text is None or uri is None:
        return text
    full = clean_uri(uri)
    if full is None:
        return text
    head, _, last = text.rpartition(" ")
    last = last.rstrip(",;:")
    if len(last) < 6 or re.search(r"[./@]", last) is None:
        return text
    want, have = _bare(full), _bare(last)
    if not want.startswith(have) or want == have:
        return text
    # trailing slashes were dropped by _bare; compare the true next character
    rest = want[len(have) :]
    if "@" not in last and not (rest[0].isalnum() and not last.endswith("/")):
        return text
    snapped = f"{head} {full}" if head else full
    return clean_text(snapped)


def _dest_key(dest: Any) -> Any:
    """A comparable form of a destination (name, string or explicit array)."""
    if isinstance(dest, pikepdf.Name | pikepdf.String):
        try:
            return ("n", str(dest))
        except Exception:
            return None
    if isinstance(dest, pikepdf.Array):
        parts: list[Any] = []
        for item in dest:
            if isinstance(item, pikepdf.Dictionary | pikepdf.Stream):
                parts.append(("o", item.objgen))
            else:
                parts.append(("v", str(item)))
        return ("a", tuple(parts))
    return None


def target_key(annot: Any) -> Any:
    """What a link points at, for telling whether two links go to the same place: the action's
    type with its ``/URI`` or ``/D``, or ``/Dest``. None when there is nothing to compare."""
    action = get(annot, "/A")
    if action is not None:
        kind = get(action, "/S")
        if kind == pikepdf.Name.URI:
            value = get(action, "/URI")
            try:
                return ("uri", str(value)) if isinstance(value, pikepdf.String) else None
            except Exception:
                return None
        dest = _dest_key(get(action, "/D"))
        return None if dest is None or not isinstance(kind, pikepdf.Name) else (str(kind), dest)
    dest = _dest_key(get(annot, "/Dest"))
    return None if dest is None else ("dest", dest)


def continues(prev: Row, nxt: Row) -> bool:
    """True if ``nxt`` looks like the next piece of a link that wrapped after ``prev``: on the
    same line within half a line height, or on the line below starting further left."""
    h = max(prev.height, nxt.height)
    if abs(prev.y - nxt.y) <= 0.5 * h:
        return -h <= nxt.x0 - prev.x1 <= 0.5 * h
    below = prev.y - nxt.y
    return 0.5 * h < below <= 2 * h and nxt.x0 < prev.x1

"""Guess what a form field asks from the text printed around it, only to offer it to a person.

All rectangles are in points of the page as it is shown, x to the right and y down. A guess
that could belong to something else is no guess.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace

from pdfremedy import report

Rect = tuple[float, float, float, float]

BESIDE_BOX = 24.0  # points between a check box and its text
BEFORE_FIELD = 60.0  # points between a label and the field after it
ABOVE = 5.0  # points (plus the text height) between a label above and its field
BELOW = 8.0
MAX_LABEL = 80
MAX_BOX_LABEL = 160  # also for a label that ends like one, with ":" or "?"
MAX_LINES = 6  # of a label that wraps
_BREAKS = re.compile(r"_{2,}|\.{4,}|…{2,}")
_ENDS = " \t:;*-\u2013\u2014|\u2022\u00b7"
_CUT = re.compile(r"(?:[,&/(-]|\b(?:and|or|of|the|a|an|to|for|with|in|on|at|by|is|are|be))$", re.I)
_URL = re.compile(r"\s*[(<]?\s*(?:https?://|www\.)\S*")
_NUMBER = re.compile(r"^(?:\d{1,2}|[A-Za-z])[.)]\s+")
_SENTENCE = re.compile(r"(?<=[a-z)\u2019\u201d]{2})[.?!](?=\s|$)")
_EMPTY_ANSWERS = frozenset({"yes", "no", "y", "n", "on", "off", "or", "and", "of", "to", "if"})
_GENERIC = re.compile(
    r"^(?:text|check|checkbox|radio|button|btn|field|fill|undefined|untitled|group|combo|"
    r"list|drop|dropdown|yes|no|on|off)\b",
    re.I,
)


@dataclass(frozen=True)
class Phrase:
    """Words of one line with no wide gap between them."""

    text: str
    box: Rect


@dataclass(frozen=True)
class Char:
    text: str
    box: Rect
    spaced: bool = False
    """A space comes before it in the text of the page."""


def phrases(chars: Sequence[Char]) -> list[Phrase]:
    """The characters, given in the order the page draws them, as lines, split where a gap, a
    symbol, a blank line or dot leaders part them."""
    drawn: list[Char] = []
    space = False
    for c in chars:  # a space has no height of its own: it is kept on the character after it
        if not c.text.isspace():
            drawn.append(replace(c, spaced=space))
        space = c.text.isspace()
    lines: list[list[Char]] = []
    mid = 0.0
    for c in sorted(drawn, key=lambda c: (c.box[1] + c.box[3]) / 2):
        y = (c.box[1] + c.box[3]) / 2
        if lines and y - mid <= 0.4 * (c.box[3] - c.box[1]):
            lines[-1].append(c)
        else:
            lines.append([c])
            mid = y
    out: list[Phrase] = []
    for line in lines:
        line.sort(key=lambda c: c.box[0])
        run: list[Char] = []
        text = ""
        for c in line:
            height = c.box[3] - c.box[1]
            symbol = unicodedata.category(c.text[0]) in ("So", "Co")  # drawn check boxes
            gap = c.box[0] - run[-1].box[2] if run else 0.0
            if run and (symbol or gap > 0.8 * height):
                out += _split(text, run)
                run, text = [], ""
            if symbol:
                continue
            if run and (c.spaced or gap > 0.11 * height):
                text += " "
                run.append(Char(" ", (run[-1].box[2], c.box[1], c.box[0], c.box[3])))
            run.append(c)
            text += c.text
        out += _split(text, run)
    return out


def _split(text: str, run: list[Char]) -> list[Phrase]:
    """Cut at blank lines and leaders. ``text`` has one character for each entry of ``run``."""
    if not run:
        return []
    owner = [c for c in run for _ in c.text]
    out: list[Phrase] = []
    at = 0
    for found in [*_BREAKS.finditer(text), None]:
        end = len(text) if found is None else found.start()
        piece = text[at:end]
        if piece.strip():
            left = at + len(piece) - len(piece.lstrip())
            right = at + len(piece.rstrip())
            boxes = [c.box for c in owner[left:right]]
            out.append(
                Phrase(
                    " ".join(piece.split()),
                    (
                        min(b[0] for b in boxes),
                        min(b[1] for b in boxes),
                        max(b[2] for b in boxes),
                        max(b[3] for b in boxes),
                    ),
                )
            )
        if found is not None:
            at = found.end()
    return out


def clean(text: str, limit: int) -> str | None:
    """The text as a name, or None if it does not read as one."""
    text = report.clean(text, 1_000, report.JOINERS)
    if text.rstrip(" ").endswith((":", "?")):
        limit = max(limit, MAX_BOX_LABEL)
    text = _NUMBER.sub("", text.strip(_ENDS))
    if (
        not text
        or len(text) > limit
        or "�" in text
        or sum(c.isalpha() for c in text) < 2
        or text[0].islower()
        or text.casefold() in _EMPTY_ANSWERS
        or _CUT.search(text)
    ):
        return None
    if text.count("(") != text.count(")"):
        return None
    return text


def _same_line(a: Rect, b: Rect) -> bool:
    return min(a[3], b[3]) - max(a[1], b[1]) >= 0.5 * min(a[3] - a[1], b[3] - b[1])


def _between(others: Sequence[Rect], line: Rect, left: float, right: float) -> bool:
    """Another field on this line, between two x positions."""
    return any(_same_line(o, line) and o[0] < right - 1 and o[2] > left + 1 for o in others)


def _whole(first: Phrase, others: Sequence[Rect], found: Sequence[Phrase]) -> str:
    """The label of a check box with the lines it wraps onto, or its first sentence when all of
    it is too long for a name."""
    text, last = first.text, first.box
    for _ in range(MAX_LINES):
        if text.rstrip().endswith((".", "?", "!", ":")):
            break
        height = last[3] - last[1]
        below = [
            p
            for p in found
            if abs(p.box[0] - first.box[0]) <= 12
            and -3 <= p.box[1] - last[3] <= 0.6 * height
            and not any(_same_line(o, p.box) for o in others)  # the next item
        ]
        if not below:
            break
        line = min(below, key=lambda p: p.box[1])
        text, last = f"{text} {line.text}", line.box
    text = _URL.sub("", text).strip()
    if len(text) <= MAX_BOX_LABEL:
        return text
    end = _SENTENCE.search(text)
    return text[: end.start()] if end else text


def beside_box(box: Rect, others: Sequence[Rect], found: Sequence[Phrase]) -> str | None:
    """The text of a check box or radio button: right after it on its line, else before it."""
    after = [p for p in found if _same_line(p.box, box) and -3 <= p.box[0] - box[2] <= BESIDE_BOX]
    before = [p for p in found if _same_line(p.box, box) and -3 <= box[0] - p.box[2] <= BESIDE_BOX]
    right = min(after, key=lambda p: p.box[0], default=None)
    left = max(before, key=lambda p: p.box[2], default=None)
    if right is not None:
        gap = right.box[0] - box[2]
        # nearer to the next box than to this one, or "label [ ] label [ ]" read the other way
        taken = any(_same_line(o, box) and -3 <= o[0] - right.box[2] < gap - 1 for o in others) or (
            left is not None and box[0] - left.box[2] < gap - 4
        )
        if not taken:
            return clean(_whole(right, others, found), MAX_BOX_LABEL)
    if left is None:
        return None
    gap = box[0] - left.box[2]
    taken = any(_same_line(o, box) and -3 <= left.box[0] - o[2] <= gap + 1 for o in others)
    return None if taken else clean(left.text, MAX_BOX_LABEL)


def _opens(text: str) -> bool:
    """True for text that introduces what comes after it, so it is no caption."""
    return text.rstrip().endswith((":", "?")) or _NUMBER.match(text) is not None


def label(box: Rect, others: Sequence[Rect], found: Sequence[Phrase]) -> str | None:
    """The label of any other field: before it on its line, else the line just above it,
    else the line just below."""
    before = [
        p
        for p in found
        if _same_line(p.box, box)
        and p.box[0] < box[0]
        and -3 <= box[0] - p.box[2] <= BEFORE_FIELD
        and not _between(others, box, p.box[2], box[0])
    ]
    if before:
        return clean(max(before, key=lambda p: p.box[2]).text, MAX_LABEL)

    def near(p: Phrase) -> bool:
        # a numbered question hangs its number out to the left of its field
        hang = 18 if _NUMBER.match(p.text) else 8
        return box[0] - hang <= p.box[0] < box[2] - 4 and p.box[2] <= box[2] + 40

    def clear(top: float, bottom: float) -> bool:
        return not any(
            o[0] < box[2] and o[2] > box[0] and o[1] < bottom - 1 and o[3] > top + 1 for o in others
        )

    above = [
        (box[1] - p.box[3], p)
        for p in found
        if near(p)
        and -0.4 * (p.box[3] - p.box[1]) <= box[1] - p.box[3] <= ABOVE + (p.box[3] - p.box[1])
        and clear(p.box[3], box[1])
    ]
    below = [
        (p.box[1] - box[3], p)
        for p in found
        if near(p)
        and -2 <= p.box[1] - box[3] <= BELOW
        and clear(box[3], p.box[1])
        and not _opens(p.text)
    ]
    up = min(above, key=lambda x: (x[0], x[1].box[0]), default=None)
    down = min(below, key=lambda x: (x[0], x[1].box[0]), default=None)
    if up and down and abs(up[0] - down[0]) < 3:
        return None  # captions above or below: it cannot be told which
    best = up if up and (not down or up[0] < down[0]) else down
    return None if best is None else clean(best[1].text, MAX_LABEL)


def _letters(text: str) -> str:
    return re.sub(r"\W+", "", text).casefold()


def from_name(partial: str, found: Sequence[Phrase]) -> str | None:
    """The field's /T, only when a person could read it as words and it is not the start of a
    longer text of the page: tools name fields after the first words of a label."""
    text = " ".join(partial.split())
    if not re.fullmatch(r"[^\W\d_]+(?:[ '/&,()-]+[^\W\d_]+)*[)?:]?", text) or _GENERIC.match(text):
        return None
    words = re.findall(r"[^\W\d_]+", text)
    if all(len(w) < 3 for w in words) or any(re.search(r"[a-z][A-Z]", w) for w in words):
        return None
    start = _letters(text)
    for p in found:
        whole = _letters(_NUMBER.sub("", p.text))
        if len(whole) > len(start) and whole.startswith(start):
            return None
    return clean(text, MAX_LABEL)

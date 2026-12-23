"""Detect the language of a document from its text, or abstain.

A wrong language makes a screen reader mispronounce the whole document, so this errs
towards abstaining: it needs enough text, and nearly all chunks must agree with high
confidence. Lists, calendars and directories rarely reach that confidence, so a second
rule then accepts English or Spanish when several independent signals agree.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

from pdfremedy.fixes._pdfminer import sample_text

MIN_LETTERS = 500  # total letters needed in the sample
CHUNK_CHARS = 1000  # about this many characters per classified chunk
MIN_CHUNK_LETTERS = 200  # a chunk with fewer letters (tables, numbers) does not vote
AGREEMENT = 0.9  # share of voting chunks that must agree on one language
MIN_PROBABILITY = 0.9  # normalized probability a chunk needs to count as agreeing
MAX_GARBAGE_SHARE = 0.2  # share of "(cid:n)" / private-use characters above which there is no text

# Second rule, for text made of lists (ADR 0005 has the data behind these values).
MIN_FULL_PROBABILITY = 0.6  # of the whole sample, classified at once
MIN_DISTINCT_WORDS = 5  # different words of the language's list
MIN_WORD_SHARE = 0.03  # of all words
MAX_FOREIGN_RATIO = 0.02  # words typical of other languages per word of the language's list
WINDOW_CHARS = 150  # short windows, to notice another language mixed in line by line
MIN_WINDOW_PROBABILITY = 0.3
MAX_FOREIGN_WINDOWS = 0.02  # share of windows confidently in another language

_WORD = re.compile(r"[^\W\d_]+")
_ADDRESS = re.compile(r"\S*(?:@|://|www\.|\w\.\w)\S*")
_CID = re.compile(r"\(cid:\d+\)")
# "pcm" is Nigerian Pidgin: the model gives it for English lists and for mixed text.
_NOT_A_LANGUAGE = frozenset({"zxx", "pcm"})
MIN_LOWERCASE_SHARE = 0.3  # of cased words, to believe a language with no word list

# The model tends to call English lists Nigerian Pidgin, an English-based creole.
_ALSO_COUNTS_AS = {"en": frozenset({"en", "pcm"}), "es": frozenset({"es"})}


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


# Function words, weekdays, months and common words that are rare in other languages.
_LEXICON = {
    "en": _words(
        "the and with from this that these those which their they are were will shall must "
        "has have been would should could you your our its his her who when where each other "
        "than then about after before between during through under only also "
        "monday tuesday wednesday thursday friday saturday sunday "
        "january february march june july october "
        "students student university college school department week year hours begins ends "
        "classes holiday services"
    ),
    "es": _words(
        "los las que por con para como más pero sus este esta estos estas entre cuando desde "
        "hasta también según sobre todos puede ser está son han sin muy "
        "lunes martes miércoles jueves viernes sábado domingo "
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre "
        "diciembre año años día días semana horario clases estudiantes universidad escuela "
        "departamento"
    ),
}

# Words that show another language is in the text. The ones that are also normal English or
# Spanish words are taken out below.
_OTHER_LANGUAGES = _words(
    # French
    "le les du et est une pour dans que qui sur avec pas aux cette lundi mardi mercredi "
    "jeudi vendredi janvier février mars juin juillet août "
    # German
    "der das und ist nicht mit ein eine für von zu dem auf im wird sich auch bei oder "
    "montag dienstag mittwoch donnerstag freitag januar februar märz mai juni juli oktober "
    "dezember "
    # Portuguese
    "os não uma para com por mais como dos em um ao são ou seu sua segunda terça quarta "
    "quinta sexta janeiro fevereiro março junho julho setembro outubro "
    # Italian
    "il che di della per con una sono nel alla gli le dei delle più si lunedì martedì "
    "mercoledì giovedì venerdì gennaio febbraio maggio giugno luglio settembre ottobre "
    # Dutch
    "het een en niet met voor zijn worden wordt naar ook uit deze maandag dinsdag woensdag "
    "donderdag vrijdag januari februari maart mei augustus "
    # Catalan
    "els amb és aquest aquesta dilluns dimarts dimecres dijous divendres gener febrer març "
    "juny juliol setembre desembre "
    # Galician
    "unha polo pola máis das na luns mércores xoves venres xaneiro febreiro xuño xullo "
    "decembro "
    # Languages common in US schools that the model does not know or confuses with English:
    # Hmong, Haitian Creole, Somali, Tagalog, Vietnamese, Turkish, Polish
    "kawm ntawv yuav rau cov thiab lub hnub uas nyob tsev koj txiv "
    "lekòl pou premye jou klas elèv fè sou pwofesè "
    "iyo waxaa waa ardayda dugsiga macallin "
    "ng mga ang ay paaralan "
    "và của các không học cho người "
    "ve bir için ile okul olarak "
    "nie się dla oraz jest szkoła"
)
_ALSO_ENGLISH = _words("per met polo con est mit mars im")
_ALSO_SPANISH = _words("del el una si le les dos")
_SPANISH_MARKERS = _words("los las del como más pero sus este esta lunes martes miércoles")
_FOREIGN = {
    "en": (_OTHER_LANGUAGES | _SPANISH_MARKERS | _words("el jueves viernes enero febrero"))
    - _LEXICON["en"]
    - _ALSO_ENGLISH,
    "es": (_OTHER_LANGUAGES | _LEXICON["en"]) - _LEXICON["es"] - _ALSO_SPANISH,
}


class Classifier(Protocol):
    def classify(self, text: str) -> tuple[str, float]: ...


@dataclass(frozen=True)
class Detection:
    """``lang`` is None when detection abstained; ``reason`` then says why."""

    lang: str | None
    reason: str = ""


@lru_cache(maxsize=1)
def _classifier() -> Classifier:
    from py3langid.langid import (  # pyright: ignore[reportMissingTypeStubs]
        MODEL_FILE,
        LanguageIdentifier,
    )

    return LanguageIdentifier.from_model_file(MODEL_FILE, norm_probs=True)  # type: ignore[no-any-return]


def _is_junk(ch: str) -> bool:
    cat = unicodedata.category(ch)
    return cat in {"Co", "Cs", "Cn", "Cc", "Cf"} or ch == "�"


def clean_text(raw: str) -> str | None:
    """Drop garbage and normalize spaces. None if too much of the text is garbage."""
    visible = sum(1 for c in raw if not c.isspace())
    if visible == 0:
        return None
    cid_chars = sum(len(m) for m in _CID.findall(raw))
    stripped = _CID.sub(" ", raw)
    junk = sum(1 for c in stripped if not c.isspace() and _is_junk(c))
    if (cid_chars + junk) / visible > MAX_GARBAGE_SHARE:
        return None
    kept = "".join(" " if _is_junk(c) else c for c in stripped)
    return " ".join(kept.split())


def chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    """Split on spaces into pieces of about ``size`` characters; a short tail joins the last."""
    out: list[str] = []
    start = 0
    n = len(text)
    while start < n:
        end = min(start + size, n)
        if end < n:
            space = text.find(" ", end)
            end = n if space == -1 else space
        out.append(text[start:end].strip())
        start = end
    if len(out) > 1 and len(out[-1]) < size // 2:
        tail = out.pop()
        out[-1] = f"{out[-1]} {tail}"
    return [c for c in out if c]


def letters(text: str) -> int:
    return sum(1 for c in text if c.isalpha())


def _reads_as_prose(text: str) -> bool:
    """False for lists of names, which the model takes for Polish, Vietnamese or Turkish: few of
    their words are in lower case. Addresses (mail, web) do not count: they are lower case
    whatever the text is. True for scripts without case."""
    words = _WORD.findall(_ADDRESS.sub(" ", text))
    cased = [w for w in words if w.lower() != w.upper()]
    if len(cased) * 2 < len(words):
        return True
    return sum(w.islower() for w in cased) >= MIN_LOWERCASE_SHARE * len(cased)


def _confirmed_by_words(text: str, lang: str, clf: Classifier) -> bool:
    """Second rule: words of ``lang`` all over the text and no sign of another language."""
    full_lang, full_prob = clf.classify(text)
    if full_lang != lang or full_prob < MIN_FULL_PROBABILITY:
        return False
    lexicon = _LEXICON[lang]
    words = _WORD.findall(text.lower())
    hits = [w for w in words if w in lexicon]
    if len(set(hits)) < MIN_DISTINCT_WORDS or len(hits) < MIN_WORD_SHARE * len(words):
        return False
    if sum(w in _FOREIGN[lang] for w in words) > MAX_FOREIGN_RATIO * len(hits):
        return False
    # Every quarter needs some: a heading over a list of names says nothing about the list.
    tokens = text.split()
    for i in range(4):
        quarter = " ".join(tokens[i * len(tokens) // 4 : (i + 1) * len(tokens) // 4])
        if lexicon.isdisjoint(_WORD.findall(quarter.lower())):
            return False
    windows = [clf.classify(w) for w in chunks(text, WINDOW_CHARS)]
    foreign = sum(
        found not in _ALSO_COUNTS_AS[lang] and prob >= MIN_WINDOW_PROBABILITY
        for found, prob in windows
    )
    return foreign <= MAX_FOREIGN_WINDOWS * len(windows)


def detect_text(raw: str, classifier: Classifier | None = None) -> Detection:
    cleaned = clean_text(raw)
    if cleaned is None:
        return Detection(None, "the text is mostly unmapped glyphs")
    total = letters(cleaned)
    if total < MIN_LETTERS:
        return Detection(None, f"only {total} letters of text (need {MIN_LETTERS})")
    clf = classifier or _classifier()
    votes: dict[str, int] = {}
    agreeing: dict[str, int] = {}
    counted = 0
    for chunk in chunks(cleaned):
        if letters(chunk) < MIN_CHUNK_LETTERS:
            continue
        lang, prob = clf.classify(chunk)
        counted += 1
        votes[lang] = votes.get(lang, 0) + 1
        if prob >= MIN_PROBABILITY:
            agreeing[lang] = agreeing.get(lang, 0) + 1
    if counted == 0:
        return Detection(None, "no chunk has enough text to classify")
    best = max(agreeing, key=lambda k: (agreeing[k], k), default=None)
    if best is not None and agreeing[best] / counted >= AGREEMENT and best not in _NOT_A_LANGUAGE:
        if best in _LEXICON or _reads_as_prose(cleaned):
            return Detection(best)
        return Detection(None, "the text looks like a list of names")
    for lang, same in _ALSO_COUNTS_AS.items():
        if votes.keys() <= same and _confirmed_by_words(cleaned, lang, clf):
            return Detection(lang)
    return Detection(None, "the text is mixed or the classifier is not confident")


def detect(path: Path, page_count: int) -> Detection:
    """Detect the language of ``path``. May raise if pdfminer cannot read the file."""
    return detect_text(sample_text(path, page_count))

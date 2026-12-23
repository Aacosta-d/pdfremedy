"""Read ``answers.json``, the file the review page saves. It is untrusted input.

Nothing in it is ever used as a path: an entry belongs to a file only if the SHA-256 of that
file's bytes matches. The ``name`` of an entry is only used to say which file has changed.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdfremedy import report
from pdfremedy.core.model import FigureAnswer, FileAnswers
from pdfremedy.fixes._title import validate_title
from pdfremedy.fixes.lang import is_valid_lang

SCHEMA_VERSION = 1
MAX_BYTES = 5 * 1024 * 1024
MAX_FILES = 10_000
MAX_FIGURES = 5_000  # per file; review does not list more
MAX_ALT = 2_000
MAX_NAME = 1_000
_HEX = re.compile(r"[0-9a-f]{64}")


class AnswersError(ValueError):
    """answers.json cannot be used."""


@dataclass(frozen=True)
class Answers:
    by_sha: dict[str, FileAnswers]

    def for_file(self, sha: str | None, name: str | None) -> FileAnswers | None:
        """The entry for the file with this hash. In a folder, ``name`` is the file's relative
        name: an entry with that name and another hash is reported as stale, and a file that
        has no entry gets None. With ``name`` None (a single file), no match is stale."""
        found = self.by_sha.get(sha or "")
        if found is not None:
            return found
        if name is None:
            return FileAnswers(stale=True)
        shown = report.clean(name, MAX_NAME)
        if any(e.name == shown for e in self.by_sha.values()):
            return FileAnswers(name=shown, stale=True)
        return None

    def unused(self, shas: Iterable[str], names: Iterable[str]) -> list[str]:
        """Names of the entries that belong to no file of a folder run, by hash or name."""
        seen = set(shas)
        known = {report.clean(n, MAX_NAME) for n in names}
        return [e.name for sha, e in self.by_sha.items() if sha not in seen and e.name not in known]


def sha256_of(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _fail(where: str, what: str) -> AnswersError:
    return AnswersError(f"answers file: {where}{': ' if where else ''}{what}.")


def _object(value: Any, where: str, required: set[str], optional: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise _fail(where, "must be an object")
    unknown = sorted(set(value) - required - optional)
    if unknown:
        raise _fail(where, f"unknown key {report.clean(unknown[0], 40)!r}")
    missing = sorted(required - set(value))
    if missing:
        raise _fail(where, f"missing key {missing[0]!r}")
    return value


def _list(value: Any, where: str, limit: int) -> list[Any]:
    if not isinstance(value, list):
        raise _fail(where, "must be a list")
    if len(value) > limit:
        raise _fail(where, f"has more than {limit} entries")
    return value


def _string(value: Any, where: str, limit: int) -> str:
    if not isinstance(value, str):
        raise _fail(where, "must be text")
    if len(value) > limit:
        raise _fail(where, f"is longer than {limit} characters")
    return value


def _hex(value: Any, where: str) -> str:
    text = _string(value, where, 64)
    if not _HEX.fullmatch(text):
        raise _fail(where, "must be 64 lower-case hexadecimal characters")
    return text


def _figure(value: Any, where: str) -> FigureAnswer:
    entry = _object(value, where, {"id"}, {"alt", "decorative"})
    ident = _hex(entry["id"], f"{where}.id")
    if ("alt" in entry) == ("decorative" in entry):
        raise _fail(where, "needs either 'alt' or 'decorative'")
    if "decorative" in entry:
        if entry["decorative"] is not True:
            raise _fail(f"{where}.decorative", "must be true")
        return FigureAnswer(ident)
    alt = report.clean(_string(entry["alt"], f"{where}.alt", MAX_ALT), MAX_ALT)
    if not alt:
        raise _fail(f"{where}.alt", "is empty")
    return FigureAnswer(ident, alt)


def _file(value: Any, where: str) -> tuple[str, FileAnswers]:
    entry = _object(value, where, {"sha256", "name"}, {"title", "lang", "figures"})
    sha = _hex(entry["sha256"], f"{where}.sha256")
    name = report.clean(_string(entry["name"], f"{where}.name", MAX_NAME), MAX_NAME)
    title = None
    if "title" in entry:
        raw = _string(entry["title"], f"{where}.title", 1_000)
        try:
            title = validate_title(raw)
        except ValueError:
            raise _fail(
                f"{where}.title", "must be 1 to 200 characters with no line breaks or tabs"
            ) from None
    lang = None
    if "lang" in entry:
        lang = _string(entry["lang"], f"{where}.lang", 100)
        if not is_valid_lang(lang):
            raise _fail(f"{where}.lang", "is not a valid language tag")
    figures = tuple(
        _figure(f, f"{where}.figures[{i}]")
        for i, f in enumerate(_list(entry.get("figures", []), f"{where}.figures", MAX_FIGURES))
    )
    if len({f.id for f in figures}) != len(figures):
        raise _fail(f"{where}.figures", "answers the same figure twice")
    return sha, FileAnswers(name, title, lang, figures)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise _fail("", "an object has the same key twice")
    return out


def parse(data: bytes) -> Answers:
    if len(data) > MAX_BYTES:
        raise _fail("", f"is larger than {MAX_BYTES >> 20} MB")
    try:
        value = json.loads(data.decode("utf-8-sig"), object_pairs_hook=_no_duplicates)
    except AnswersError:
        raise
    except (ValueError, RecursionError):
        raise _fail("", "is not valid JSON") from None
    top = _object(value, "", {"schema_version", "files"}, set())
    version = top["schema_version"]
    if type(version) is not int or version != SCHEMA_VERSION:
        raise _fail("schema_version", f"must be {SCHEMA_VERSION}")
    by_sha: dict[str, FileAnswers] = {}
    for i, item in enumerate(_list(top["files"], "files", MAX_FILES)):
        sha, entry = _file(item, f"files[{i}]")
        if sha in by_sha:
            raise _fail(f"files[{i}]", "answers the same file twice")
        by_sha[sha] = entry
    return Answers(by_sha)


def load(path: Path) -> Answers:
    """Read and check ``path``. Raises :class:`AnswersError`."""
    if not path.is_file():
        raise AnswersError(f"answers file: {path} is not a file.")
    try:
        with path.open("rb") as f:
            data = f.read(MAX_BYTES + 1)
    except OSError as e:
        raise AnswersError(f"answers file: cannot read {path}: {e.strerror or e}.") from None
    return parse(data)

"""Types shared by the pipeline and the passes."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar, Protocol

import pikepdf


@dataclass(frozen=True)
class FigureAnswer:
    """A person's answer about one figure, found by its fingerprint. ``alt`` None means the
    figure is decorative."""

    id: str
    alt: str | None = None


@dataclass(frozen=True)
class FieldAnswer:
    """The name a person gave one form field, found by its fingerprint."""

    id: str
    name: str


@dataclass(frozen=True)
class PlaceAnswer:
    """The text a person said one form field is read after. ``id`` is from
    ``_fields.place_ids``; ``after`` is the MCID of that text on the field's page and a check
    of its words, as in ``14-1f2e3d4c``."""

    id: str
    after: str


MAX_PLACES = 1_000  # questions about where a field is read, per file
MAX_ORDER_PAGES = 10  # reading-order questions per file
MAX_ORDER_BLOCKS = 40  # blocks of a page a person is asked to put in order


@dataclass(frozen=True)
class OrderAnswer:
    """The reading order a person confirmed for one page (docs/decisions/0013). ``id`` is the
    fingerprint of the question; ``order`` holds its block numbers in reading order."""

    page: int
    id: str
    order: tuple[int, ...]


@dataclass(frozen=True)
class FileAnswers:
    """What a person answered about one file (docs/decisions/0010). ``stale`` means answers.json
    was given but has nothing for this exact file."""

    name: str = ""
    title: str | None = None
    lang: str | None = None
    figures: tuple[FigureAnswer, ...] = ()
    stale: bool = False
    orders: tuple[OrderAnswer, ...] = ()
    fields: tuple[FieldAnswer, ...] = ()
    places: tuple[PlaceAnswer, ...] = ()


@dataclass(frozen=True)
class Options:
    """What the user asked for."""

    lang: str | None = None
    title: str | None = None
    answers: FileAnswers | None = None
    pictures: bool = True
    """``review`` only: draw the pictures. Off after the renderer crashed on a file."""
    elements: tuple[tuple[int, int], ...] = ()
    """``where`` only: the structure elements to find the page of."""
    ask_order: bool = False
    """``review`` only: collect the reading-order questions even before there is a language."""


@dataclass(frozen=True)
class Context:
    """Read-only facts a pass may need besides the open PDF."""

    source: Path
    options: Options = field(default_factory=Options)
    # Scratch space shared by the passes of one run (for example work bounds computed once).
    cache: dict[str, object] = field(default_factory=lambda: {}, compare=False, repr=False)


@dataclass(frozen=True)
class Note:
    """One change made, or one thing left for a person. ``page`` is 1-based."""

    message: str
    page: int | None = None


@dataclass(frozen=True)
class PassResult:
    """``changes`` is what the pass did; ``pending`` is what it found but did not touch."""

    changes: tuple[Note, ...] = ()
    pending: tuple[Note, ...] = ()
    data: object = None
    """Anything a pass has to hand back besides notes (the questions of ``review``)."""

    @property
    def changed(self) -> bool:
        return bool(self.changes)


class Pass(Protocol):
    """A deterministic, idempotent transformation applied to an open PDF."""

    name: ClassVar[str]
    rules: ClassVar[tuple[str, ...]]

    def apply(self, pdf: pikepdf.Pdf, ctx: Context) -> PassResult: ...


class Rejected(Exception):
    """The file must not be processed (signed, encrypted, over a limit)."""

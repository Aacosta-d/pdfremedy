"""The passes, in the order they run (see docs/decisions/0005-document-passes.md)."""

from __future__ import annotations

from collections.abc import Callable

from pdfremedy.core.model import Pass
from pdfremedy.fixes.lang import LangPass

REGISTRY: dict[str, Callable[[], Pass]] = {
    LangPass.name: LangPass,
}

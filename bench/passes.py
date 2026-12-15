"""Registry of passes the bench can run (``pdfremedy.fixes.REGISTRY``)."""

from __future__ import annotations

from pdfremedy.core.model import Pass
from pdfremedy.fixes import REGISTRY


def parse_passes(spec: str) -> list[str]:
    """``none`` -> [], ``all`` -> every registered name, ``a,b`` -> [a, b].

    Raises ValueError for unknown names.
    """
    names = [n.strip() for n in spec.split(",") if n.strip()]
    if names == ["all"]:
        return list(REGISTRY)
    if names == ["none"] or not names:
        return []
    unknown = [n for n in names if n not in REGISTRY]
    if unknown:
        raise ValueError(f"unknown pass(es): {', '.join(unknown)}")
    return names


def build_passes(names: list[str]) -> list[Pass]:
    return [REGISTRY[n]() for n in names]


def passes_label(names: list[str]) -> str:
    return "+".join(names) if names else "none"

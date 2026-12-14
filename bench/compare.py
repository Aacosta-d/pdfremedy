"""Per-page hash list comparison shared by the render and text comparators."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class PageComparison:
    """Result of comparing per-page hashes of an input and its output.

    ``in_sha256`` holds every input page hash. ``out_diff`` holds the output hash only for
    pages where it differs from the input (1-based page number as key), so identical pages
    need no second hash.
    """

    pages_in: int
    pages_out: int
    pages_compared: int
    differing: list[int]
    in_sha256: list[str]
    out_diff: dict[int, str] = field(default_factory=lambda: {})

    @property
    def count_mismatch(self) -> bool:
        return self.pages_in != self.pages_out

    @property
    def regression(self) -> bool:
        return bool(self.differing) or self.count_mismatch

    def to_json(self) -> dict[str, object]:
        return {
            "pages_in": self.pages_in,
            "pages_out": self.pages_out,
            "pages_compared": self.pages_compared,
            "pages_differing": len(self.differing),
            "differing_pages": self.differing,
            "in_sha256": self.in_sha256,
            "out_diff_sha256": {str(k): v for k, v in self.out_diff.items()},
        }


def compare_hashes(in_hashes: list[str], out_hashes: list[str]) -> PageComparison:
    n = min(len(in_hashes), len(out_hashes))
    differing = [i + 1 for i in range(n) if in_hashes[i] != out_hashes[i]]
    # Pages present on only one side count as differing too.
    differing += list(range(n + 1, max(len(in_hashes), len(out_hashes)) + 1))
    out_diff = {p: out_hashes[p - 1] for p in differing if p <= len(out_hashes)}
    return PageComparison(len(in_hashes), len(out_hashes), n, differing, in_hashes, out_diff)

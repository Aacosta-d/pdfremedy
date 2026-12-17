"""Cache of the measurements of the input side of a bench run.

The input of a file never changes between runs, and measuring it (structure, page count,
``qpdf --check``, renders, two text extractions) is about half the work. An entry holds what
``bench.worker.measure_side`` returned for one input, under
``<root>/<key>/<sha256 of the input>.json``.

The key covers everything that can change a measurement: the schema of an entry, the versions
of the external tools and libraries that produce it, the render resolution and the pdfminer
layout parameters. A different key never finds the old entries; it does not delete them either.

Rules that keep a cached run from hiding a problem:

- Only a side with no failure of any kind is stored. A failed side must be measured again
  next time, and it makes its file an ``error``.
- An entry that cannot be read, or whose shape is wrong, is ignored and measured again.
- The runner never uses the cache for the zero-pass control (see ``bench.runner``).
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from bench.structure import StructureCounts, is_unreliable

# Bump when the shape or the meaning of an entry changes.
SCHEMA_VERSION = 2
# Tool versions that influence what is measured. veraPDF has its own cache; Pillow only writes
# the diff images.
KEY_TOOLS = ("pdftoppm", "pdftotext", "pdfinfo", "qpdf", "pdfminer.six", "pikepdf", "python")
EXTRACTORS = ("pdfminer", "pdftotext")


def cache_key(versions: Mapping[str, str], dpi: int, laparams: Mapping[str, Any]) -> str:
    """Hash of everything that can change a measurement of the input side."""
    material = {
        "schema": SCHEMA_VERSION,
        "tools": {name: versions[name] for name in KEY_TOOLS},
        "dpi": dpi,
        "laparams": dict(laparams),
    }
    blob = json.dumps(material, sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:24]


def is_clean(side: Any) -> bool:
    """True if every check ran on this side and none of them failed.

    This is the one-sided version of ``bench.results.unverified_reasons``. Any doubt returns False,
    including a dict of the wrong shape.
    """
    try:
        pages: int = side["pages"]
        render = side["render"]
        if render["failed_pages"] or side["poppler"] != pages:
            return False
        if len(render["hashes"]) != pages or len(render["sizes"]) != pages:
            return False
        if any(s is None for s in render["sizes"]):
            return False
        for name in EXTRACTORS:
            t = side["text"][name]
            if t["error_pages"] or len(t["hashes"]) != pages:
                return False
        if side["qpdf"]["status"] == "error":
            return False
        st = side["structure"]
        return not is_unreliable(
            StructureCounts(
                st["orphans"],
                st["dangling"],
                st["tagged"],
                st.get("content_parse_errors", 0),
                st.get("depth_cap_hits", 0),
                st.get("broken_annot_refs", 0),
            )
        )
    except (KeyError, TypeError):
        return False


class InputCache:
    def __init__(self, root: Path, key: str) -> None:
        self.dir = root / key

    def path(self, sha256: str) -> Path:
        return self.dir / f"{sha256}.json"

    def load(self, sha256: str) -> dict[str, Any] | None:
        """The stored measurement, or None if there is none or it cannot be trusted."""
        try:
            data = json.loads(self.path(sha256).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or not is_clean(data):  # pyright: ignore[reportUnknownArgumentType]
            return None
        return data  # pyright: ignore[reportUnknownVariableType]

    def store(self, sha256: str, side: dict[str, Any]) -> bool:
        """Write ``side`` atomically. Returns False, writing nothing, if the side had a failure."""
        if not is_clean(side):
            return False
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(side, f)
            Path(tmp).replace(self.path(sha256))
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return True

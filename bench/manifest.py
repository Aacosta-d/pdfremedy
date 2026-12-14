"""Corpus manifest: reading, writing, building from the Phase 0 manifest."""

from __future__ import annotations

import csv
import hashlib
from dataclasses import dataclass
from pathlib import Path

COLUMNS = ["id", "url", "sha256", "size_bytes", "doc_type", "path"]


@dataclass(frozen=True)
class Entry:
    id: str
    url: str
    sha256: str
    size_bytes: int
    doc_type: str
    path: str


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def manifest_sha256(path: Path) -> str:
    return sha256_file(path)


def read_manifest(path: Path) -> list[Entry]:
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return [
        Entry(
            id=r["id"],
            url=r["url"],
            sha256=r["sha256"],
            size_bytes=int(r["size_bytes"]),
            doc_type=r["doc_type"],
            path=r["path"],
        )
        for r in rows
    ]


def write_manifest(path: Path, entries: list[Entry]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        for e in entries:
            w.writerow([e.id, e.url, e.sha256, e.size_bytes, e.doc_type, e.path])


def build_from_phase0(source: Path) -> list[Entry]:
    """Convert a Phase 0 manifest (url, universidad, tipo, tamano_bytes, sha256, archivo).

    The id is the first 16 hex digits of the sha256, which is also the file stem in the
    Phase 0 path scheme. The ``universidad`` column is dropped.
    """
    with source.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    entries: list[Entry] = []
    seen: set[str] = set()
    for r in rows:
        sha = r["sha256"].lower()
        eid = sha[:16]
        if eid in seen:
            raise ValueError(f"duplicate id {eid}")
        seen.add(eid)
        entries.append(
            Entry(
                id=eid,
                url=r["url"],
                sha256=sha,
                size_bytes=int(r["tamano_bytes"]),
                doc_type=r["tipo"],
                path=r["archivo"],
            )
        )
    entries.sort(key=lambda e: e.path)
    return entries


def verify_entries(entries: list[Entry], pdf_dir: Path) -> dict[str, str]:
    """Return id -> "ok" | "missing" | "mismatch" for files under ``pdf_dir``."""
    status: dict[str, str] = {}
    for e in entries:
        p = pdf_dir / e.path
        if not p.is_file():
            status[e.id] = "missing"
        elif sha256_file(p) != e.sha256:
            status[e.id] = "mismatch"
        else:
            status[e.id] = "ok"
    return status


def read_quarantine(path: Path) -> dict[str, str]:
    if not path.is_file():
        return {}
    with path.open(newline="", encoding="utf-8") as f:
        return {r["id"]: r["reason"] for r in csv.DictReader(f)}

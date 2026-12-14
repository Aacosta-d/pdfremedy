"""Corpus acquisition: download from the manifest URLs, or link from a local copy."""

from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from bench.manifest import Entry, sha256_file

MAX_BYTES = 100 * 1024 * 1024
USER_AGENT = "pdfremedy-bench/0.1"


@dataclass
class AcquireReport:
    ok: list[str] = field(default_factory=lambda: [])
    already: list[str] = field(default_factory=lambda: [])
    missing: dict[str, str] = field(default_factory=lambda: {})
    mismatch: dict[str, str] = field(default_factory=lambda: {})

    @property
    def verified(self) -> int:
        return len(self.ok) + len(self.already)


def _place(tmp: Path, dest: Path, expected_sha: str) -> bool:
    """Move ``tmp`` to ``dest`` only if its hash matches."""
    if sha256_file(tmp) != expected_sha:
        tmp.unlink()
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp.replace(dest)
    return True


def download_one(entry: Entry, dest: Path, timeout: float, max_bytes: int = MAX_BYTES) -> str:
    """Download one entry. Returns "" on success or a short reason."""
    if urlparse(entry.url).scheme not in ("http", "https"):
        return "unsupported URL scheme"
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".dl-", suffix=".tmp")
    tmp = Path(name)
    try:
        req = urllib.request.Request(entry.url, headers={"User-Agent": USER_AGENT})  # noqa: S310
        h = hashlib.sha256()
        size = 0
        with os.fdopen(fd, "wb") as out, urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            while block := resp.read(1 << 16):
                size += len(block)
                if size > max_bytes:
                    return f"larger than {max_bytes} bytes"
                h.update(block)
                out.write(block)
        if h.hexdigest() != entry.sha256:
            return "sha256 mismatch (content changed)"
        tmp.replace(dest)
        return ""
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
    finally:
        if tmp.exists():
            tmp.unlink()


def download(entries: list[Entry], pdf_dir: Path, timeout: float = 60.0) -> AcquireReport:
    rep = AcquireReport()
    for e in entries:
        dest = pdf_dir / e.path
        if dest.is_file() and sha256_file(dest) == e.sha256:
            rep.already.append(e.id)
            continue
        reason = download_one(e, dest, timeout)
        if not reason:
            rep.ok.append(e.id)
        elif "mismatch" in reason:
            rep.mismatch[e.id] = reason
        else:
            rep.missing[e.id] = reason
    return rep


def link(entries: list[Entry], source_dir: Path, pdf_dir: Path) -> AcquireReport:
    """Hardlink (or copy) local files into ``pdf_dir`` after verifying each sha256."""
    rep = AcquireReport()
    for e in entries:
        src = source_dir / e.path
        dest = pdf_dir / e.path
        if dest.is_file() and sha256_file(dest) == e.sha256:
            rep.already.append(e.id)
            continue
        if not src.is_file():
            rep.missing[e.id] = "not found in source directory"
            continue
        if sha256_file(src) != e.sha256:
            rep.mismatch[e.id] = "sha256 mismatch in source file"
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            dest.unlink()
        try:
            os.link(src, dest)
        except OSError:
            fd, name = tempfile.mkstemp(dir=dest.parent, prefix=".cp-", suffix=".tmp")
            os.close(fd)
            tmp = Path(name)
            shutil.copyfile(src, tmp)
            if not _place(tmp, dest, e.sha256):
                rep.mismatch[e.id] = "sha256 mismatch after copy"
                continue
        rep.ok.append(e.id)
    return rep

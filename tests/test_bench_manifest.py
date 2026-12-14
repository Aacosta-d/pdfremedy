from __future__ import annotations

import csv
import hashlib
from pathlib import Path

import pytest

from bench import corpus
from bench.manifest import (
    COLUMNS,
    Entry,
    build_from_phase0,
    read_manifest,
    read_quarantine,
    verify_entries,
    write_manifest,
)


def _entry(name: str, data: bytes) -> Entry:
    sha = hashlib.sha256(data).hexdigest()
    return Entry(sha[:16], "https://example.org/" + name, sha, len(data), "other", f"d/{name}")


def test_build_from_phase0_drops_university(tmp_path: Path) -> None:
    src = tmp_path / "m.csv"
    sha = "ab" * 32
    with src.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["url", "universidad", "tipo", "tamano_bytes", "sha256", "archivo"])
        w.writerow(["https://u.edu/a.pdf", "u.edu", "form", "12", sha, f"u.edu/{sha[:16]}.pdf"])
    entries = build_from_phase0(src)
    out = tmp_path / "out.csv"
    write_manifest(out, entries)
    rows = list(csv.DictReader(out.open()))
    assert list(rows[0]) == COLUMNS
    assert rows[0]["id"] == sha[:16]
    assert "universidad" not in rows[0]
    assert read_manifest(out) == entries


def test_build_rejects_duplicate_ids(tmp_path: Path) -> None:
    src = tmp_path / "m.csv"
    sha = "cd" * 32
    with src.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["url", "universidad", "tipo", "tamano_bytes", "sha256", "archivo"])
        w.writerow(["u1", "a", "form", "1", sha, "a/x.pdf"])
        w.writerow(["u2", "b", "form", "1", sha, "b/x.pdf"])
    with pytest.raises(ValueError):
        build_from_phase0(src)


def test_verify_entries(tmp_path: Path) -> None:
    good, bad, gone = _entry("g.pdf", b"good"), _entry("b.pdf", b"bad"), _entry("m.pdf", b"gone")
    (tmp_path / "d").mkdir()
    (tmp_path / good.path).write_bytes(b"good")
    (tmp_path / bad.path).write_bytes(b"tampered")
    status = verify_entries([good, bad, gone], tmp_path)
    assert status == {good.id: "ok", bad.id: "mismatch", gone.id: "missing"}


def test_link_verifies_and_never_accepts_mismatch(tmp_path: Path) -> None:
    good, bad, gone = _entry("g.pdf", b"good"), _entry("b.pdf", b"bad"), _entry("m.pdf", b"gone")
    src, dst = tmp_path / "src", tmp_path / "dst"
    (src / "d").mkdir(parents=True)
    (src / good.path).write_bytes(b"good")
    (src / bad.path).write_bytes(b"tampered")
    rep = corpus.link([good, bad, gone], src, dst)
    assert rep.ok == [good.id]
    assert list(rep.mismatch) == [bad.id]
    assert list(rep.missing) == [gone.id]
    assert (dst / good.path).read_bytes() == b"good"
    assert not (dst / bad.path).exists()
    # second run finds it already in place
    assert corpus.link([good], src, dst).already == [good.id]


def test_download_rejects_non_http_scheme(tmp_path: Path) -> None:
    e = Entry("x", "file:///etc/passwd", "0" * 64, 1, "other", "d/x.pdf")
    rep = corpus.download([e], tmp_path)
    assert e.id in rep.missing
    assert not (tmp_path / e.path).exists()


def test_quarantine(tmp_path: Path) -> None:
    assert read_quarantine(tmp_path / "nope.csv") == {}
    q = tmp_path / "q.csv"
    q.write_text("id,reason\nabc,nondeterministic render\n", encoding="utf-8")
    assert read_quarantine(q) == {"abc": "nondeterministic render"}

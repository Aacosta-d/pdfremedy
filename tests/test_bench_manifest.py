from __future__ import annotations

import csv
import hashlib
import io
import ssl
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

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


def _serve(monkeypatch: pytest.MonkeyPatch, replies: list[Any]) -> list[float]:
    """Answer each request with the next reply; return the list that records the pauses."""
    pauses: list[float] = []

    def fake(req: Any, timeout: float) -> Any:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(reply)

    monkeypatch.setattr(corpus.urllib.request, "urlopen", fake)
    monkeypatch.setattr(corpus.time, "sleep", pauses.append)
    return pauses


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.org/a", code, "reason", Message(), None)


@pytest.mark.parametrize(
    "failure",
    [_http_error(502), _http_error(429), urllib.error.URLError(TimeoutError()), TimeoutError()],
)
def test_download_retries_a_temporary_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    data = b"%PDF-1.7 a"
    e = _entry("a.pdf", data)
    pauses = _serve(monkeypatch, [failure, data])
    rep = corpus.download([e], tmp_path)
    assert rep.ok == [e.id]
    assert not rep.missing
    assert (tmp_path / e.path).read_bytes() == data
    assert len(pauses) == 1


def test_download_stops_retrying_and_reports_the_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    e = _entry("a.pdf", b"%PDF-1.7 a")
    replies: list[Any] = [_http_error(502) for _ in range(corpus.ATTEMPTS)]
    _serve(monkeypatch, replies)
    rep = corpus.download([e], tmp_path)
    assert replies == []
    assert "502" in rep.missing[e.id]


@pytest.mark.parametrize(
    "failure",
    [_http_error(404), urllib.error.URLError(ssl.SSLCertVerificationError("Hostname mismatch"))],
)
def test_download_does_not_retry_a_lasting_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    e = _entry("a.pdf", b"%PDF-1.7 a")
    pauses = _serve(monkeypatch, [failure])
    rep = corpus.download([e], tmp_path)
    assert e.id in rep.missing
    assert not rep.mismatch
    assert pauses == []


def test_download_tells_a_changed_pdf_from_a_page_that_is_not_a_pdf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    changed, blocked = _entry("a.pdf", b"%PDF-1.7 a"), _entry("b.pdf", b"%PDF-1.7 b")
    _serve(monkeypatch, [b"%PDF-1.7 new", b"<html>Access denied</html>"])
    rep = corpus.download([changed, blocked], tmp_path)
    assert list(rep.mismatch) == [changed.id]
    assert "not a PDF" in rep.missing[blocked.id]
    assert not [p for p in tmp_path.rglob("*") if p.is_file()]


def test_quarantine(tmp_path: Path) -> None:
    assert read_quarantine(tmp_path / "nope.csv") == {}
    q = tmp_path / "q.csv"
    q.write_text("id,reason\nabc,nondeterministic render\n", encoding="utf-8")
    assert read_quarantine(q) == {"abc": "nondeterministic render"}

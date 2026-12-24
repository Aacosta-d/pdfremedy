"""``setup-verapdf`` without the network: checked downloads, safe unpacking, all or nothing."""

from __future__ import annotations

import hashlib
import io
import os
import re
import sys
import tarfile
import zipfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from pdfremedy import setup_verapdf, verapdf
from pdfremedy.cli import app

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="the fake java is a shell script")
runner = CliRunner()

# Java "installs" by writing the jar the real installer would, and knows its version.
FAKE_JAVA = """#!/bin/sh
for last; do :; done
if [ "$last" = "--version" ]; then echo "veraPDF 1.30.4"; exit 0; fi
dir=$(sed -n 's:.*<installpath>\\(.*\\)</installpath>.*:\\1:p' "$last")
mkdir -p "$dir/bin" && echo jar > "$dir/bin/cli-1.30.4.jar"
"""


def tar_of(path: Path, *members: tuple[str, str | bytes]) -> Path:
    """A .tar.gz. A str value is a symbolic link's target."""
    with tarfile.open(path, "w:gz") as t:
        for name, value in members:
            info = tarfile.TarInfo(name)
            info.mode = 0o755
            if isinstance(value, str):
                info.type, info.linkname = tarfile.SYMTYPE, value
                t.addfile(info)
            else:
                info.size = len(value)
                t.addfile(info, io.BytesIO(value))
    return path


def zip_of(path: Path, *names: str) -> Path:
    with zipfile.ZipFile(path, "w") as z:
        for name in names:
            z.writestr(name, "x")
    return path


@pytest.mark.parametrize(
    "members",
    [
        [("/etc/x", b"x")],
        [("a/../../x", b"x")],
        [("a/link", "/etc/passwd")],
        [("a/link", "../../x")],
        pytest.param(  # Windows reads ".." in a link's target differently, and stays inside
            [("a/here", "."), ("a/up", "here/../.."), ("a/up/x", b"x")], marks=posix_only
        ),
    ],
)
def test_unsafe_tar_is_refused(tmp_path: Path, members: list[tuple[str, str | bytes]]) -> None:
    archive = tar_of(tmp_path / "a.tar.gz", *members)
    with pytest.raises((setup_verapdf.SetupError, tarfile.TarError, OSError)):
        setup_verapdf.extract(archive, tmp_path / "into")
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("name", ["/abs", "../x", "a/../../x", "C:/x", "a\\..\\..\\x"])
def test_unsafe_zip_is_refused(tmp_path: Path, name: str) -> None:
    archive = zip_of(tmp_path / "a.zip", name)
    with pytest.raises(setup_verapdf.SetupError):
        setup_verapdf.extract(archive, tmp_path / "into")
    assert not (tmp_path / "x").exists()


@posix_only
def test_links_inside_the_folder_are_kept(tmp_path: Path) -> None:
    archive = tar_of(tmp_path / "a.tar.gz", ("a/f", b"x"), ("a/b/link", "../f"))
    setup_verapdf.extract(archive, tmp_path / "into")
    assert (tmp_path / "into" / "a" / "b" / "link").read_bytes() == b"x"


class Response(io.BytesIO):
    url = "https://example.org/x"

    def geturl(self) -> str:
        return self.url


def serve(monkeypatch: pytest.MonkeyPatch, files: dict[str, bytes]) -> list[Any]:
    asked: list[Any] = []

    def urlopen(request: Any, timeout: float) -> Response:
        asked.append(request)
        return Response(files[request.full_url])

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return asked


def pinned(url: str, data: bytes) -> setup_verapdf.Download:
    return setup_verapdf.Download(url, len(data), hashlib.sha256(data).hexdigest())


def test_a_download_must_match_size_and_hash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = pinned("https://example.org/f", b"data")
    asked = serve(monkeypatch, {good.url: b"data"})
    assert setup_verapdf.fetch(good, tmp_path).read_bytes() == b"data"
    assert asked[0].get_header("User-agent") == "pdfremedy"
    for wrong in (replace(good, sha256="0" * 64), replace(good, size=3), replace(good, size=5)):
        with pytest.raises(setup_verapdf.SetupError):
            setup_verapdf.fetch(wrong, tmp_path)


def test_the_pinned_values_are_complete() -> None:
    items = [*setup_verapdf.JAVA.values(), setup_verapdf.INSTALLER, setup_verapdf.LICENSE]
    for item in items:
        assert item.url.startswith("https://") and item.size > 0
        assert re.fullmatch("[0-9a-f]{64}", item.sha256), item.url


def test_installer_answers_and_hash_match_ci() -> None:
    github = Path(__file__).parent.parent / ".github"
    package = Path(setup_verapdf.__file__).parent
    assert (package / "verapdf-auto-install.xml").read_text() == (
        github / "verapdf" / "auto-install.xml"
    ).read_text()
    action = (github / "actions" / "setup-verapdf" / "action.yml").read_text()
    assert setup_verapdf.INSTALLER.sha256 in action
    assert f'default: "{setup_verapdf.VERAPDF_VERSION}"' in action


@pytest.fixture
def fake_downloads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    java = tar_of(tmp_path / "jre.tar.gz", ("jdk-21-jre/bin/java", FAKE_JAVA.encode()))
    installer = zip_of(tmp_path / "i.zip", "verapdf/verapdf-izpack-installer-1.30.4.jar")
    files = {
        "https://example.org/jre.tar.gz": java.read_bytes(),
        "https://example.org/installer.zip": installer.read_bytes(),
        "https://example.org/LICENSE.MPL": b"licence",
    }
    java_item, *rest = [pinned(url, data) for url, data in files.items()]
    monkeypatch.setattr(setup_verapdf, "java_download", lambda: java_item)
    monkeypatch.setattr(setup_verapdf, "verapdf_downloads", lambda: rest)
    serve(monkeypatch, files)
    monkeypatch.delenv(verapdf.ENV_VAR, raising=False)
    return files


@posix_only
def test_install_find_and_remove(fake_downloads: dict[str, bytes]) -> None:
    target = verapdf.installed_home()
    r = runner.invoke(app, ["setup-verapdf"], input="y\n")
    assert r.exit_code == 0, r.output
    for url in fake_downloads:
        assert url in r.output
    assert verapdf.find() == str(target) and verapdf.version() == "1.30.4"
    assert sorted(p.name for p in target.iterdir()) == [
        ".pdfremedy-verapdf",
        "LICENSE.MPL",
        "SOURCE.txt",
        "java",
        "verapdf-cli.jar",
    ]
    again = runner.invoke(app, ["setup-verapdf", "--yes"])  # replaces its own folder
    assert again.exit_code == 0, again.output
    assert [p.name for p in target.parent.iterdir()] == ["verapdf"]  # no temporary folders
    assert runner.invoke(app, ["setup-verapdf", "--remove"]).exit_code == 0
    assert not target.exists() and target.parent.is_dir()


@posix_only
def test_put_verapdf_alone_for_a_build_with_its_own_java(
    fake_downloads: dict[str, bytes], tmp_path: Path
) -> None:
    java = tmp_path / "own-java"
    java.write_text(FAKE_JAVA)
    java.chmod(0o755)
    target = tmp_path / "bundle" / "verapdf"
    setup_verapdf.put_verapdf(java, target)
    assert sorted(p.name for p in target.iterdir()) == [
        "LICENSE.MPL",
        "SOURCE.txt",
        "verapdf-cli.jar",
    ]
    source = (target / "SOURCE.txt").read_text(encoding="utf-8")
    assert "veraPDF-apps" in source and "Temurin" not in source
    assert [p.name for p in target.parent.iterdir()] == ["verapdf"]  # no temporary folders


def test_nothing_is_downloaded_without_a_yes(
    fake_downloads: dict[str, bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*a: object, **k: object) -> None:
        raise AssertionError("must not download")

    monkeypatch.setattr("urllib.request.urlopen", fail)
    r = runner.invoke(app, ["setup-verapdf"], input="n\n")
    assert r.exit_code == 2 and "nothing was downloaded" in r.output
    assert not verapdf.installed_home().parent.exists()


@pytest.mark.parametrize("stop", [KeyboardInterrupt, OSError])
def test_a_run_that_stops_leaves_nothing(
    fake_downloads: dict[str, bytes], monkeypatch: pytest.MonkeyPatch, stop: type[BaseException]
) -> None:
    def broken(*a: object) -> None:
        raise stop

    monkeypatch.setattr(setup_verapdf, "extract", broken)
    with pytest.raises(stop):
        setup_verapdf.install(verapdf.installed_home(), lambda s: None)
    assert list(verapdf.installed_home().parent.iterdir()) == []


def test_a_folder_it_did_not_make_is_left_alone(fake_downloads: dict[str, bytes]) -> None:
    target = verapdf.installed_home()
    target.mkdir(parents=True)
    (target / "mine.txt").write_text("keep")
    for args in (["--remove"], ["--yes"]):
        r = runner.invoke(app, ["setup-verapdf", *args])
        assert r.exit_code == 2 and "left alone" in r.output
    assert (target / "mine.txt").read_text() == "keep"


def test_a_removal_that_cannot_finish_changes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "verapdf"
    target.mkdir()
    (target / setup_verapdf.MARKER).touch()
    rename = Path.rename

    def busy(self: Path, to: Path) -> Path:
        if self == target:
            raise PermissionError(13, "in use")
        return rename(self, to)

    monkeypatch.setattr(Path, "rename", busy)
    with pytest.raises(setup_verapdf.SetupError, match="in use"):
        setup_verapdf.remove(target)
    assert [p.name for p in tmp_path.iterdir()] == ["verapdf"]
    monkeypatch.setattr(Path, "rename", rename)
    assert setup_verapdf.remove(target) and not list(tmp_path.iterdir())


def test_leftovers_of_a_killed_run_are_swept(tmp_path: Path) -> None:
    old, recent = tmp_path / ".verapdf-old", tmp_path / ".verapdf-new"
    old.mkdir()
    recent.mkdir()
    os.utime(old, (1, 1))
    assert setup_verapdf.remove(tmp_path / "verapdf") is False
    assert [p.name for p in tmp_path.iterdir()] == [".verapdf-new"]

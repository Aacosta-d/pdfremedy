"""Build the interface font (Atkinson Hyperlegible Next, SIL OFL 1.1) from a pinned commit.

    uv run --no-project --with fonttools==4.60.1 --with brotli==1.1.0 python tools/build_ui_font.py

It downloads into a new empty folder, checks every SHA-256, and only parses what it downloaded.

The files written:

- desktop/ui/fonts/: the official variable woff2 as released, for the app.
- src/pdfremedy/fonts/atkinson-latin.woff2: a subset (Latin and Latin Extended-A, weights 400 to
  700) that the report and the questions page carry inside them as a data: URI.
"""

# fontTools ships only in the "fonts" group and types its tables loosely.
# pyright: reportMissingImports=false, reportAttributeAccessIssue=false, reportIndexIssue=false

from __future__ import annotations

import hashlib
import io
import shutil
import tempfile
import urllib.request
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / "desktop" / "ui" / "fonts"
ENGINE = ROOT / "src" / "pdfremedy" / "fonts"

_REPO = "https://raw.githubusercontent.com/googlefonts/atkinson-hyperlegible-next/"
_COMMIT = "7925f50f649b3813257faf2f4c0b381011f434f1"
_BASE = f"{_REPO}{_COMMIT}/"

# file name -> (url, sha256)
DOWNLOADS: dict[str, tuple[str, str]] = {
    "app.woff2": (
        _BASE + "fonts/webfonts/AtkinsonHyperlegibleNext%5Bwght%5D.woff2",
        "abde1ad5cf78b9ac575ef90d991f2e9101eb0b3b6668bde9a00e2e1e27d99afd",
    ),
    "source.ttf": (
        _BASE + "fonts/variable/AtkinsonHyperlegibleNext%5Bwght%5D.ttf",
        "5a455d1cfa099b601ab70751bb9673e8fe1854dc4500c80e1a220d0d75e31745",
    ),
    "OFL.txt": (
        _BASE + "OFL.txt",
        "aca6a428580965d2297d1b718042dd427c2a9443ece3b0d02d758e161e0c4030",
    ),
}

# Latin, Latin Extended-A, and the punctuation the pages use
RANGES = (
    (0x20, 0x7E),
    (0xA0, 0x17F),
    (0x2013, 0x2014),
    (0x2018, 0x201E),
    (0x2022, 0x2022),
    (0x2026, 0x2026),
    (0x20AC, 0x20AC),
    (0x2122, 0x2122),
    (0x2212, 0x2212),
)


def fetch(folder: Path) -> None:
    for name, (url, digest) in DOWNLOADS.items():
        with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (pinned https)
            data = response.read()
        if hashlib.sha256(data).hexdigest() != digest:
            raise SystemExit(f"{name}: the SHA-256 is not the pinned one")
        (folder / name).write_bytes(data)


def smaller(source: Path, target: Path) -> None:
    font = TTFont(source, recalcTimestamp=False)
    limited = io.BytesIO()
    instancer.instantiateVariableFont(font, {"wght": (400, 700)}).save(limited)
    limited.seek(0)
    font = TTFont(limited, recalcTimestamp=False)
    options = subset.Options()
    options.layout_features = ["kern", "liga", "tnum", "ccmp", "locl", "mark", "mkmk"]
    subsetter = subset.Subsetter(options)
    subsetter.populate(unicodes=[c for low, high in RANGES for c in range(low, high + 1)])
    subsetter.subset(font)
    font.flavor = "woff2"
    font.save(target)


def main() -> None:
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        fetch(folder)
        APP.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(folder / "app.woff2", APP / "AtkinsonHyperlegibleNext.woff2")
        shutil.copyfile(folder / "OFL.txt", APP / "OFL.txt")
        shutil.copyfile(folder / "OFL.txt", ENGINE / "LICENSE-Atkinson.txt")
        smaller(folder / "source.ttf", ENGINE / "atkinson-latin.woff2")
    head = "Built by tools/build_ui_font.py. Do not edit by hand.\n\n"
    lines = "".join(f"{digest}  {url}\n" for url, digest in DOWNLOADS.values())
    (APP / "SOURCE.txt").write_text(
        head + f"Atkinson Hyperlegible Next (SIL OFL 1.1, OFL.txt), the variable woff2.\n\n{lines}",
        "utf-8",
    )
    (ENGINE / "SOURCE-Atkinson.txt").write_text(
        head + "atkinson-latin.woff2: a subset of Atkinson Hyperlegible Next (SIL OFL 1.1,\n"
        f"LICENSE-Atkinson.txt), Latin and Latin Extended-A, weights 400 to 700.\n\n{lines}",
        "utf-8",
    )


if __name__ == "__main__":
    main()

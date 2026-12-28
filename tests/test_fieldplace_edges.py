"""The characters near a field, found by height, are the same as with a full look."""

from __future__ import annotations

import math
import random

from pdfremedy.fixes._fieldplace import _Edges, _near  # pyright: ignore[reportPrivateUsage]
from pdfremedy.fixes._mcidtext import Glyph


def _glyph(x: float, y: float, height: float, artifact: bool = False) -> Glyph:
    box = (x, y, x + 5, y + height)
    return Glyph(x + 2.5, y + height / 2, False, 0, box, artifact, "a", height)


def test_same_as_looking_at_every_character() -> None:
    rnd = random.Random(7)  # noqa: S311
    for _ in range(60):
        glyphs = [
            _glyph(
                rnd.uniform(0, 200), rnd.uniform(0, 300), rnd.choice([6, 9, 30]), rnd.random() < 0.1
            )
            for _ in range(200)
        ]
        broken = [_glyph(9, math.nan, 9), _glyph(math.nan, 50, 9), _glyph(9, math.inf, 9)]
        edges = _Edges([*glyphs, *broken])
        for _ in range(20):
            x, y = rnd.uniform(0, 150), rnd.uniform(0, 280)
            field = (x, y, x + rnd.uniform(5, 90), y + rnd.uniform(5, 40))
            for above in (True, False):
                full = {
                    i
                    for i, g in enumerate(glyphs)
                    if not g.artifact and _near(g, field, above) is not None
                }
                close = edges.close(field, above)
                assert {i for i in close if _near(glyphs[i], field, above) is not None} == full

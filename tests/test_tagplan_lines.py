"""Lines are grown piece by piece; the result must be that of building each one again."""

# pyright: reportPrivateUsage=false
from __future__ import annotations

import math
import random
import statistics

from pdfremedy.fixes import _tagplan_blocks as blocks
from pdfremedy.fixes._tagplan_read import Ch


def _slow(segments: list[blocks._Segment]) -> list[blocks._Line]:
    out: list[blocks._Line] = []
    group: list[blocks._Segment] = []
    for seg in segments:
        solid = seg.solid
        if not solid:
            continue
        x0 = min(c.x0 for c in solid)
        base = statistics.median(c.base for c in solid)
        size = blocks._size_of(solid)
        cur = out[-1] if out else None
        if cur is not None and (
            abs(base - cur.base) <= blocks.BASELINE_TOL * min(size, cur.size)
            and x0 >= cur.x1 - 0.5 * size
            and x0 - cur.x1 <= blocks.SEGMENT_GAP * size
        ):
            group.append(seg)
            out[-1] = blocks._make_line(group)
            continue
        group = [seg]
        out.append(blocks._make_line(group))
    return out


def test_same_lines_as_building_each_one_again() -> None:
    r = random.Random(1)  # noqa: S311
    joined = 0
    for _ in range(3000):
        odd = r.random() < 0.3
        x = 0.0
        segments: list[blocks._Segment] = []
        for op in range(r.randrange(1, 9)):
            seg = blocks._Segment(op=op)
            for _ in range(r.randrange(1, 5)):
                x += r.choice([0, 3, 5, 5, 5, 40, -30])
                x0, x1, base = x, x + 5, r.choice([100.0, 100.0, 101.5, 88.0])
                if odd and r.random() < 0.3:
                    x0, x1, base = (r.choice([v, math.nan, math.inf]) for v in (x0, x1, base))
                text = " " if r.random() < 0.1 else "a"
                size = r.choice([10.0, 10.0, 12.0])
                seg.add(Ch(op, x0, base, x1, base + size, base, size, text))
            segments.append(seg)
        new, old = blocks._lines(segments), _slow(segments)
        assert repr(new) == repr(old)  # NaN is not equal to itself
        joined += len(new) < len(segments)
    assert joined > 500

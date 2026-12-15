"""Measuring one side on its own gives the same answer as comparing two files in one call."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench import render
from bench.fixtures.make import make_rect_pdf, make_text_pdf

pytestmark = [pytest.mark.needs_pdftoppm]


def test_sides_compared_later_equal_compare_renders(tmp_path: Path) -> None:
    a = make_text_pdf(tmp_path / "a.pdf", ["one", "two", "three"])
    b = make_text_pdf(tmp_path / "b.pdf", ["one", "TWO", "three"])
    whole, whole_counters = render.compare_renders(a, b, 3, 3, 72)
    side_a, side_b = render.render_side(a, 3, 72), render.render_side(b, 3, 72)
    parts, parts_counters = render.compare_sides(side_a, side_b)
    assert parts == whole
    assert parts_counters == whole_counters
    assert whole.differing == [2]


def test_side_survives_a_json_round_trip(tmp_path: Path) -> None:
    side = render.render_side(make_text_pdf(tmp_path / "a.pdf", ["x", "y"]), 2, 72)
    back = render.RenderSide.from_json(json.loads(json.dumps(side.to_json())))
    assert back == side
    assert all(s == [200, 200] for s in side.sizes)


def test_failed_pages_are_marked_and_have_no_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    monkeypatch.setattr(render, "which", lambda _n: shutil.which("false") or "false")
    side = render.render_side(make_text_pdf(tmp_path / "a.pdf", ["x"]), 1, 72)
    assert side.hashes == [render.FAILED]
    assert side.sizes == [None]
    assert side.failed_pages == [1]


def test_size_change_is_counted(tmp_path: Path) -> None:
    small = make_rect_pdf(tmp_path / "s.pdf", [(1, 1, 1, 1)])
    side = render.render_side(small, 1, 72)
    wider = render.RenderSide(["other"], [[300, 200]], [])
    comp, counters = render.compare_sides(side, wider)
    assert counters["size_mismatch"] == 1
    assert comp.differing == [1]


def test_diff_images_are_rendered_again_from_the_differing_pages_only(tmp_path: Path) -> None:
    a = make_text_pdf(tmp_path / "a.pdf", ["one", "two", "three"])
    b = make_text_pdf(tmp_path / "b.pdf", ["one", "TWO", "three"])
    out = tmp_path / "diffs"
    render.save_diff_pages(a, b, 3, 3, [2], 72, out)
    assert sorted(p.name for p in out.iterdir()) == [
        "page0002-after.png",
        "page0002-before.png",
        "page0002-diff.png",
    ]


def test_diff_images_are_capped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a = make_text_pdf(tmp_path / "a.pdf", ["one", "two", "three"])
    b = make_text_pdf(tmp_path / "b.pdf", ["ONE", "TWO", "THREE"])
    monkeypatch.setattr(render, "MAX_DIFF_PAGES", 2)
    render.save_diff_pages(a, b, 3, 3, [1, 2, 3], 72, tmp_path / "d")
    assert len(list((tmp_path / "d").glob("*-diff.png"))) == 2

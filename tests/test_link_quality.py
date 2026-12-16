"""Text quality of link descriptions: whole words, wrapped links, cleanup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pikepdf import String
from test_fix_link_contents import build, contents, link, run, text_at

from pdfremedy.fixes import _linktext

URI = "https://example.com/"


def _described(tmp_path: Path, content: str, rects: list[list[float]], **kw: Any) -> list[str]:
    uris = kw.pop("uris", None) or [URI] * len(rects)
    src = build(
        tmp_path,
        content,
        [lambda p, r=r, u=u: link(p, r, uri=u) for r, u in zip(rects, uris, strict=True)],
        **kw,
    )
    _, pdf = run(src)
    return [str(contents(pdf, i)) for i in range(len(rects))]


# ---- whole words (4a)

LINE = text_at(40, 700, "Tuition Rates and fees")


def test_word_cut_by_less_than_half_is_left_out(tmp_path: Path) -> None:
    # 'a' of "and" (101.7-107.3) is inside, 'n' and 'd' are not
    assert _described(tmp_path, LINE, [[30, 695, 108, 712]]) == ["Tuition Rates"]


def test_word_cut_by_half_or_more_is_taken_whole(tmp_path: Path) -> None:
    assert _described(tmp_path, LINE, [[30, 695, 114, 712]]) == ["Tuition Rates and"]


def test_word_started_inside_the_link_is_dropped_when_mostly_outside(tmp_path: Path) -> None:
    # starts inside the last two letters of "Tuition"
    assert _described(tmp_path, LINE, [[59, 695, 100, 712]]) == ["Rates"]


def test_cjk_stays_per_character() -> None:

    assert _linktext._is_unspaced_script("日")
    assert _linktext._is_unspaced_script("か")
    assert _linktext._is_unspaced_script("ก")
    assert not _linktext._is_unspaced_script("a")


# ---- wrapped links (4b)

WRAP = text_at(40, 700, "Read the schedule of deferred") + text_at(40, 688, "examinations online")
# line 1: "schedule of deferred" starts at 83.4; line 2: "examinations" is 40-98.9


def test_wrapped_link_pieces_share_one_description(tmp_path: Path) -> None:
    got = _described(tmp_path, WRAP, [[80, 698, 200, 712], [38, 684, 100, 697]])
    assert got == ["schedule of deferred examinations"] * 2


def test_same_target_far_apart_stays_separate(tmp_path: Path) -> None:
    content = text_at(40, 700, "first one") + text_at(40, 600, "second one")
    got = _described(tmp_path, content, [[38, 695, 100, 712], [38, 595, 100, 612]])
    assert got == ["first one", "second one"]


def test_same_line_close_pieces_group(tmp_path: Path) -> None:
    # "alpha" ends at 64.5, "beta" starts at 67.3 (one space apart)
    content = text_at(40, 700, "alpha") + text_at(67.3, 700, "beta")
    got = _described(tmp_path, content, [[38, 695, 65.5, 712], [66, 695, 100, 712]])
    assert got == ["alpha beta"] * 2


def test_different_targets_do_not_group(tmp_path: Path) -> None:
    got = _described(
        tmp_path,
        WRAP,
        [[80, 698, 200, 712], [38, 684, 100, 697]],
        uris=[URI, "https://example.org/"],
    )
    assert got == ["schedule of deferred", "examinations"]


def test_next_line_starting_further_right_is_not_a_continuation(tmp_path: Path) -> None:
    content = text_at(40, 700, "left") + text_at(150, 688, "right")
    got = _described(tmp_path, content, [[38, 695, 70, 712], [148, 684, 190, 697]])
    assert got == ["left", "right"]


def test_described_piece_is_kept_and_blocks_grouping(tmp_path: Path) -> None:
    content = text_at(40, 700, "one") + text_at(40, 688, "two") + text_at(40, 676, "three")
    src = build(
        tmp_path,
        content,
        [
            lambda p: link(p, [38, 698, 100, 712]),
            lambda p: link(p, [38, 686, 100, 698], Contents=String("Written by a person")),
            lambda p: link(p, [38, 674, 100, 686]),
        ],
    )
    _, pdf = run(src)
    assert [contents(pdf, i) for i in range(3)] == ["one", "Written by a person", "three"]


def test_wrapped_url_joins_without_a_space(tmp_path: Path) -> None:
    uri = "https://registrar.unc.edu/ugrad/forms"
    content = text_at(40, 700, "see https://registrar.unc.edu/ug") + text_at(
        40, 688, "rad/forms for"
    )
    got = _described(tmp_path, content, [[58, 699, 400, 712], [38, 684, 84, 697]], uris=[uri, uri])
    assert got == [uri, uri]


def test_scheme_alone_on_a_line(tmp_path: Path) -> None:
    uri = "https://registrar.unc.edu/ugrad"
    content = text_at(40, 700, "go to https://") + text_at(40, 688, "registrar.unc.edu/ugrad")
    got = _described(tmp_path, content, [[70, 699, 400, 712], [38, 684, 200, 697]], uris=[uri, uri])
    assert got == [uri, uri]


# ---- cleanup (4c)


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("Tuition Rates ........ 12", "Tuition Rates 12"),
        ("Policies . . . . . . 7", "Policies 7"),
        ("Policies 12", "Policies 12"),
        ("Chapter____ 3", "Chapter 3"),
        ("Loading...", "Loading..."),
        ("ﬁnal oﬃce ﬂow", "final office flow"),
        ("ﬅ ﬆ", "st st"),
        ("㎏ 5", "㎏ 5"),
        (", hello;", "hello"),
        ("see page:", "see page"),
        ("(see page", "see page"),
        ("see page)", "see page"),
        ("(see page)", "(see page)"),
        ("[a] b]", "[a] b"),
        ("“quoted", "quoted"),
        ('"hi', "hi"),
        ("“a” and “b”", "“a” and “b”"),
        ("https://a.org/x.", "https://a.org/x"),
        ("ana@example.org.", "ana@example.org"),
        ("Read more.", "Read more."),
    ],
)
def test_cleanup(raw: str, want: str) -> None:
    assert _linktext.clean_text(raw) == want


@pytest.mark.parametrize("raw", [", ;", "........", "( )", "...... . ."])
def test_nothing_left_after_cleanup_is_none(raw: str) -> None:
    assert _linktext.clean_text(raw) is None


def test_leaders_in_a_table_of_contents_line(tmp_path: Path) -> None:
    content = text_at(40, 700, "Admission " + "." * 40 + " 12")
    assert _described(tmp_path, content, [[38, 695, 400, 712]]) == ["Admission 12"]


def test_text_that_is_only_dots_uses_the_url(tmp_path: Path) -> None:
    content = text_at(40, 700, "." * 30)
    assert _described(tmp_path, content, [[38, 695, 400, 712]]) == [URI]


def test_email_cut_short_by_the_link_area_is_completed(tmp_path: Path) -> None:
    content = text_at(40, 700, "write to help@camden.rutgers.edu today")
    # the area stops inside "rutgers.edu"
    got = _described(
        tmp_path, content, [[30, 695, 140, 712]], uris=["mailto:help@camden.rutgers.edu"]
    )
    assert got == ["write to help@camden.rutgers.edu"]


def test_web_address_cut_inside_a_word_is_completed(tmp_path: Path) -> None:
    uri = "https://example.com/rosters/search.html"
    content = text_at(40, 700, "see https://example.com/rosters/search.html now")
    got = _described(tmp_path, content, [[30, 695, 216, 712]], uris=[uri])
    assert got[0].endswith(uri)


def test_short_domain_text_is_not_replaced_by_a_longer_url(tmp_path: Path) -> None:
    content = text_at(40, 700, "www.example.com")
    got = _described(
        tmp_path, content, [[30, 695, 200, 712]], uris=["https://www.example.com/deep/page"]
    )
    assert got == ["www.example.com"]


def test_wrapped_address_with_a_different_dash_and_a_shared_dot(tmp_path: Path) -> None:
    uri = "https://example.com/doc/residence-classification.pdf"
    # the wrapped address matches the target once dashes and dots are ignored
    content = text_at(40, 700, "see https://example.com/doc/residence-") + text_at(
        40, 688, "classification.pdf"
    )
    got = _described(tmp_path, content, [[58, 699, 400, 712], [38, 684, 150, 697]], uris=[uri, uri])
    assert got == [uri, uri]


def test_a_hyphen_repeated_at_the_line_break_is_written_once(tmp_path: Path) -> None:
    # "One-" ends the first piece and "-Pager" starts the second
    content = text_at(40, 700, "Pluralism One-") + text_at(40, 688, "-Pager")
    got = _described(tmp_path, content, [[38, 698, 200, 712], [38, 684, 80, 697]])
    assert got == ["Pluralism One-Pager"] * 2


def test_a_character_in_two_link_areas_is_read_once(tmp_path: Path) -> None:
    # the "-" (centre 66.1) is inside both areas
    content = text_at(40, 700, "alpha-beta")
    got = _described(tmp_path, content, [[38, 695, 67, 712], [66, 695, 100, 712]])
    assert got == ["alpha-beta"] * 2

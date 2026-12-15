from __future__ import annotations

from pathlib import Path

import pytest

from bench.qpdfcheck import QpdfCheck, is_regression, parse_check, qpdf_check


def test_parse_exit_codes() -> None:
    assert parse_check(0, "No syntax or stream encoding errors found", "").status == "ok"
    w = parse_check(3, "", "WARNING: x.pdf: something\nWARNING: y")
    assert (w.status, w.warnings, w.exit_code) == ("warnings", 2, 3)
    e = parse_check(2, "", "qpdf: damaged")
    assert (e.status, e.exit_code) == ("error", 2)
    assert parse_check(1, "", "").status == "error"


def test_regression_semantics() -> None:
    ok, warn, err = QpdfCheck(0, "ok", 0), QpdfCheck(3, "warnings", 1), QpdfCheck(2, "error", 0)
    assert not is_regression(ok, ok)
    assert not is_regression(warn, warn)
    assert not is_regression(err, err)  # input already broken
    assert not is_regression(warn, ok)
    assert is_regression(ok, warn)
    assert is_regression(ok, err)
    assert is_regression(warn, err)


@pytest.mark.needs_qpdf
def test_qpdf_check_real(tiny_pdf: Path, tmp_path: Path) -> None:
    assert qpdf_check(tiny_pdf).status == "ok"
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"this is not a pdf at all")
    assert qpdf_check(bad).status == "error"


def test_more_warnings_is_a_regression_even_at_same_status() -> None:
    w1, w3 = QpdfCheck(3, "warnings", 1), QpdfCheck(3, "warnings", 3)
    assert is_regression(w1, w3)
    assert not is_regression(w3, w1)
    assert is_regression(QpdfCheck(0, "ok", 0), QpdfCheck(0, "ok", 1))


def test_different_warning_at_same_count_is_a_regression() -> None:
    before = parse_check(3, "", "WARNING: in.pdf (offset 10): bad xref")
    after = parse_check(3, "", "WARNING: out.pdf (offset 10): bad stream length")
    assert before.warnings == after.warnings == 1
    assert is_regression(before, after)


def test_same_warnings_with_other_path_are_not_a_regression() -> None:
    before = parse_check(3, "", "WARNING: /tmp/a/in.pdf (offset 10): bad xref")
    after = parse_check(3, "", "WARNING: /work/out.pdf (offset 10): bad xref")
    assert not is_regression(before, after)


def test_repeated_warning_counts_as_multiset() -> None:
    one = parse_check(3, "", "WARNING: a.pdf: x")
    two = parse_check(3, "", "WARNING: a.pdf: x\nWARNING: a.pdf: x")
    assert is_regression(one, two)
    assert not is_regression(two, one)


# --- object numbers are not part of a warning's identity (saving renumbers objects) ---------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        (
            "WARNING: in.pdf (object 6 0): object has offset 0 - a common error",
            "WARNING: out.pdf (object 14 0): object has offset 0 - a common error",
        ),
        (
            "WARNING: in.pdf: page 1: shared object 8: in hint table but not computed list",
            "WARNING: out.pdf: page 1: shared object 3: in hint table but not computed list",
        ),
        (
            "WARNING: in.pdf (offset 5): object 6/0 is bad",
            "WARNING: out.pdf (offset 90): object 11/0 is bad",
        ),
        (
            "WARNING: in.pdf: no xref table entry for 12 0",
            "WARNING: out.pdf: no xref table entry for 3 0",
        ),
    ],
)
def test_object_numbers_do_not_change_a_warning(a: str, b: str) -> None:
    assert parse_check(3, "", a).messages == parse_check(3, "", b).messages
    assert not is_regression(parse_check(3, "", a), parse_check(3, "", b))


def test_object_numbers_are_stripped_from_the_stored_message() -> None:
    q = parse_check(3, "", "WARNING: in.pdf (object 6 0): object has offset 0 - x")
    assert q.messages == ("WARNING: (object): object has offset 0 - x",)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        # a different page is a different problem
        (
            "WARNING: f.pdf: page 1: shared object 8: in hint table",
            "WARNING: f.pdf: page 2: shared object 8: in hint table",
        ),
        # a different kind of problem on the same object
        ("WARNING: f.pdf (object 6 0): bad length", "WARNING: f.pdf (object 6 0): bad type"),
        # numbers that are not object numbers keep their value
        (
            "WARNING: f.pdf: object count mismatch for page 1: hint table = 3; computed = 4",
            "WARNING: f.pdf: object count mismatch for page 1: hint table = 5; computed = 6",
        ),
        (
            "WARNING: f.pdf: dictionary has duplicated key /h.abc",
            "WARNING: f.pdf: dictionary has duplicated key /h.xyz",
        ),
    ],
)
def test_genuinely_different_warnings_stay_different(a: str, b: str) -> None:
    assert parse_check(3, "", a).messages != parse_check(3, "", b).messages


def test_renumbered_warnings_keep_their_counts() -> None:
    before = parse_check(3, "", "WARNING: a (object 6 0): x\nWARNING: a (object 8 0): x")
    same = parse_check(3, "", "WARNING: b (object 2 0): x\nWARNING: b (object 3 0): x")
    more = parse_check(
        3, "", "WARNING: b (object 2 0): x\nWARNING: b (object 3 0): x\nWARNING: b (object 4 0): x"
    )
    assert not is_regression(before, same)
    assert is_regression(before, more)

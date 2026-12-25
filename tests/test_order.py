"""The reading order a person confirms (docs/decisions/0013)."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pikepdf
import pytest
from builders import EN, add_page, new_pdf, paragraph, render, save, text_at, text_ops
from pdfminer.high_level import extract_text
from pikepdf import Dictionary, Name, String
from test_review import image, invoke, write_answers

from pdfremedy import answers, verapdf
from pdfremedy.core.model import Context, FileAnswers, Options, OrderAnswer
from pdfremedy.core.pipeline import run_pipeline
from pdfremedy.fixes import REGISTRY
from pdfremedy.fixes._tagplan import DocumentPlan, plan_document


@pytest.fixture(autouse=True)
def no_vera(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(verapdf.ENV_VAR, "/nonexistent/verapdf")


def lines(top: float, n: int = 4, start: int = 0) -> str:
    return text_ops(paragraph(EN, 1500)[start : start + n], top=top) + "\n"


# the lower paragraph is drawn first: the order gate refuses the page
BACKWARDS = lines(400, start=4) + lines(700)


def build(tmp_path: Path, *pages: str, lang: str | None = "en", name: str = "in.pdf") -> Path:
    pdf = new_pdf()
    for content in pages:
        add_page(pdf, content)
    if lang is not None:
        pdf.Root.Lang = String(lang)
    return save(pdf, tmp_path / name)


def plan_of(src: Path, *orders: OrderAnswer) -> DocumentPlan:
    options = Options(answers=FileAnswers(orders=orders))
    with pikepdf.open(src) as pdf:
        return plan_document(pdf, Context(src, options))


def confirmed(src: Path, *orders: tuple[int, ...]) -> tuple[OrderAnswer, ...]:
    """An answer for every question of the file, in the given orders."""
    asked = plan_of(src).questions
    return tuple(OrderAnswer(q.page, q.id, o) for q, o in zip(asked, orders, strict=True))


def fix(src: Path, out: Path, *orders: OrderAnswer) -> Any:
    options = Options(answers=FileAnswers(orders=orders))
    return run_pipeline([REGISTRY["tag-basic"](), _answers()], src, out, options=options)


def _answers() -> Any:
    from pdfremedy.fixes.answers import AnswersPass

    return AnswersPass()


def notes(result: Any) -> str:
    return "\n".join(n.message for r in result.results.values() for n in r.pending)


def tagged_texts(path: Path) -> list[tuple[str, str]]:
    """(tag, first words) of every element in the order the structure tree gives."""
    words: dict[tuple[int, int], str] = {}
    with pikepdf.open(path) as pdf:
        for i, page in enumerate(pdf.pages):
            mcid = -1
            for ins in pikepdf.parse_content_stream(page):
                op = str(getattr(ins, "operator", ""))
                if op == "BDC" and "/MCID" in ins.operands[1]:
                    mcid = int(ins.operands[1]["/MCID"])
                elif op == "EMC":
                    mcid = -1
                elif op == "Tj" and mcid >= 0:
                    words[(i, mcid)] = words.get((i, mcid), "") + str(ins.operands[0])
    out: list[tuple[str, str]] = []
    with pikepdf.open(path) as pdf:
        pages = {p.obj.objgen: i for i, p in enumerate(pdf.pages)}

        def walk(el: Any) -> None:
            k = el.K
            kids = list(k) if isinstance(k, pikepdf.Array) else [k]
            mine = [int(x) for x in kids if isinstance(x, int)]
            if mine:
                page = pages[el.Pg.objgen]
                out.append((str(el.S), " ".join(words[(page, m)] for m in mine)[:20]))
            for kid in kids:
                if isinstance(kid, pikepdf.Dictionary):
                    walk(kid)

        walk(pdf.Root.StructTreeRoot)
    return out


# which pages are asked -----------------------------------------------------------------


def test_a_page_refused_for_its_order_is_asked(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS)
    plan = plan_of(src)
    assert not plan.accepted and plan.pages[0].order_doubt
    (q,) = plan.questions
    assert q.page == 1 and len(q.texts) == 2 and q.texts[0].startswith(paragraph(EN, 1500)[4][:20])
    assert all(0 <= v <= 1 for block in q.boxes for box in block for v in box)
    assert q.boxes[0][0][1] > q.boxes[1][0][1]  # the first block sits lower on the page
    assert plan_of(src).questions == plan.questions  # deterministic


def _table(tmp_path: Path) -> str:
    """Labels and values, each column drawn on its own, so the values jump back up."""
    labels = "".join(text_at(40, 700 - 12 * i, f"Label {i}:") for i in range(4))
    values = "".join(text_at(300, 700 - 12 * i, f"Value {i}") for i in range(4))
    return lines(500) + labels + values


@pytest.mark.parametrize(
    ("content", "why"),
    [
        (_table(Path()), "like a table"),
        (
            lines(400) + "".join(text_at(20, 700 - 60 * i, str(i + 11)) for i in range(3)),
            "numbers",
        ),
        (
            "".join(
                text_at(60, 100 + 14 * i * 1.6, f"Item number {i} of the list") for i in range(41)
            ),
            "more than 40 blocks",
        ),
        (
            BACKWARDS + "".join(f"0 0 1 rg {40 + 45 * i} 200 30 30 re f\n" for i in range(12)),
            "separate drawings",
        ),
    ],
)
def test_pages_no_order_can_repair_are_not_asked(tmp_path: Path, content: str, why: str) -> None:
    plan = plan_of(build(tmp_path, content))
    assert not plan.accepted and not plan.questions
    assert why in str(plan.pages[0].unaskable), plan.pages[0].refused


def test_the_report_says_why_a_page_cannot_be_asked(tmp_path: Path) -> None:
    drawings = "".join(f"0 0 1 rg {40 + 45 * i} 200 30 30 re f\n" for i in range(12))
    src = build(tmp_path, BACKWARDS + drawings)
    assert "cannot be asked (the page has more than 10" in notes(fix(src, tmp_path / "o.pdf"))


def test_text_on_text_is_not_asked(tmp_path: Path) -> None:
    src = build(tmp_path, lines(700) + lines(705, start=4))
    plan = plan_of(src)
    assert "overlaps" in str(plan.reason) and not plan.pages[0].order_doubt and not plan.questions


def test_another_reason_on_any_page_means_no_question(tmp_path: Path) -> None:
    invisible = "BT /F1 10 Tf 3 Tr 40 700 Td (hidden words) Tj ET\n"
    src = build(tmp_path, BACKWARDS, lines(700) + invisible)
    result = fix(src, tmp_path / "out.pdf")
    assert "cannot be settled" in notes(result) and "page 2" in notes(result)
    assert "can settle the reading order" not in notes(result)


def test_more_than_ten_doubtful_pages_are_not_asked(tmp_path: Path) -> None:
    src = build(tmp_path, *[BACKWARDS] * 11)
    assert "more than 10 pages" in notes(fix(src, tmp_path / "out.pdf"))


# answers.json --------------------------------------------------------------------------


def _file(**order: Any) -> bytes:
    entry = {"page": 1, "id": "a" * 64, "order": [2, 1], **order}
    top = {"schema_version": 1, "files": [{"sha256": "b" * 64, "name": "x", "orders": [entry]}]}
    return json.dumps(top).encode()


def test_a_valid_order_is_read_and_old_files_stay_valid() -> None:
    (got,) = answers.parse(_file()).by_sha["b" * 64].orders
    assert got == OrderAnswer(1, "a" * 64, (2, 1))
    old = {"schema_version": 1, "files": [{"sha256": "b" * 64, "name": "x"}]}
    assert answers.parse(json.dumps(old).encode()).by_sha["b" * 64].orders == ()


@pytest.mark.parametrize(
    "bad",
    [
        {"order": [1, 1]},
        {"order": [1, 3]},
        {"order": [0, 1]},
        {"order": [1]},
        {"order": [True, 2]},
        {"order": [1.0, 2]},
        {"order": "21"},
        {"order": list(range(1, 42))},
        {"page": 0},
        {"page": True},
        {"page": "1"},
        {"id": "A" * 64},
        {"confirmed": True},
    ],
)
def test_bad_orders_are_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(answers.AnswersError):
        answers.parse(_file(**bad))


def test_a_page_answered_twice_is_refused() -> None:
    data = json.loads(_file())
    data["files"][0]["orders"] *= 2
    with pytest.raises(answers.AnswersError, match="twice"):
        answers.parse(json.dumps(data).encode())


# applying ------------------------------------------------------------------------------


@pytest.mark.needs_pdftoppm
def test_the_tree_follows_the_confirmed_order_and_nothing_visible_changes(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS, lines(700))
    out = tmp_path / "out.pdf"
    result = fix(src, out, *confirmed(src, (2, 1)))
    assert "1 page(s) follow the reading order" in notes(result), notes(result)
    assert "not applied" not in notes(result)
    a, b = paragraph(EN, 1500)[0][:20], paragraph(EN, 1500)[4][:20]
    assert [t for _, t in tagged_texts(out)] == [a, b, a]
    assert render(out) == render(src)
    assert extract_text(str(out)) == extract_text(str(src))


def test_without_an_answer_the_file_is_left_alone(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS)
    out = tmp_path / "out.pdf"
    result = fix(src, out)
    assert not result.changed and out.read_bytes() == src.read_bytes()
    assert "run `pdfremedy review`" in notes(result)


def test_every_doubtful_page_needs_an_answer(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS, BACKWARDS)
    first, _ = confirmed(src, (2, 1), (2, 1))
    result = fix(src, tmp_path / "out.pdf", first)
    assert not result.changed and "settle the reading order of 1 page" in notes(result)


@pytest.mark.parametrize("change", ["id", "page", "length"])
def test_an_answer_that_does_not_match_is_reported_and_not_applied(
    tmp_path: Path, change: str
) -> None:
    src = build(tmp_path, BACKWARDS)
    (good,) = confirmed(src, (2, 1))
    bad = {
        "id": replace(good, id="0" * 64),
        "page": replace(good, page=2),
        "length": replace(good, order=(3, 2, 1)),
    }[change]
    result = fix(src, tmp_path / "out.pdf", bad)
    assert not result.changed and "does not match this page" in notes(result)


def test_a_changed_page_makes_the_answer_stale(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS)
    other = build(tmp_path, BACKWARDS + "0 0 1 rg 100 100 50 50 re f\n", name="other.pdf")
    result = fix(other, tmp_path / "out.pdf", *confirmed(src, (2, 1)))
    assert not result.changed and "does not match this page" in notes(result)


def test_an_order_for_a_tagged_file_is_reported(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS)
    orders = confirmed(src, (2, 1))
    fix(src, tmp_path / "out.pdf", *orders)
    again = fix(tmp_path / "out.pdf", tmp_path / "again.pdf", *orders)
    assert "reading order in answers.json was not applied" in notes(again)


def test_lists_are_found_in_the_confirmed_order(tmp_path: Path) -> None:
    # the second item is drawn before the first, below the lead-in paragraph
    content = text_at(60, 600, "2. Second thing to do") + text_at(60, 620, "1. First thing to do")
    src = build(tmp_path, content + lines(700))
    (q,) = plan_of(src).questions
    assert q.texts[0].startswith("2.")
    out = tmp_path / "out.pdf"
    fix(src, out, *confirmed(src, (3, 2, 1)))
    got = tagged_texts(out)
    # the label and its text share an operator, so each item is an LBody
    assert [tag for tag, _ in got] == ["/P", "/LBody", "/LBody"], got
    assert [t[:2] for _, t in got][1:] == ["1.", "2."]
    with pikepdf.open(out) as pdf:
        assert [str(e.S) for e in pdf.Root.StructTreeRoot.K[0].K] == ["/P", "/L"]


def test_review_asks_language_and_order_in_one_round_and_keeps_the_answer(
    tmp_path: Path,
) -> None:
    pdf = new_pdf()
    page = add_page(pdf, BACKWARDS + "q 100 0 0 80 300 100 cm /Im0 Do Q\n")
    page.Resources.XObject = Dictionary(Im0=image(pdf))
    pdf.Root.MarkInfo = Dictionary(Type=Name.MarkInfo)
    src = save(pdf, tmp_path / "in.pdf")

    invoke("review", src, "-o", tmp_path / "1.html", "--lang", "en")
    one = (tmp_path / "1.html").read_text(encoding="utf-8")
    assert one.count('data-type="order"') == 1
    assert 'class="confirm">' in one and 'class="confirm" checked' not in one
    (q,) = plan_of(src).questions
    assert f'data-id="{q.id}"' in one

    given = write_answers(
        tmp_path / "a.json",
        {
            "sha256": answers.sha256_of(src),
            "name": src.name,
            "lang": "en",
            "orders": [{"page": 1, "id": q.id, "order": [2, 1]}],
        },
    )
    r = invoke("fix", src, "-o", tmp_path / "out.pdf", "--answers", given)
    assert "follow the reading order" in r.output, r.output

    # the second round: the figure tag-basic made, and the earlier order still there
    invoke("review", src, "-o", tmp_path / "2.html", "--answers", given)
    two = (tmp_path / "2.html").read_text(encoding="utf-8")
    assert two.count('data-type="figure"') == 1
    assert 'class="confirm" checked' in two
    assert two.index('<li data-n="2">') < two.index('<li data-n="1">')


# headings and lists on a confirmed page ------------------------------------------------

TITLE = text_at(60, 720, "A very long annual report title", size=20) + text_at(
    60, 690, "of the department of things", size=20
)
HEADING = text_at(60, 720, "Annual report", size=20)
FOOT = text_at(60, 60, "Office of the registrar, room 12")
MARGIN_LINE = "BT /F1 20 Tf 0 1 -1 0 30 250 Tm (arXiv:1234.5678v1 cs.DL 1 Jan 2020) Tj ET\n"


def tags_of(path: Path) -> list[str]:
    with pikepdf.open(path) as pdf:
        return [str(e.S) for e in pdf.Root.StructTreeRoot.K[0].K]


def test_a_title_over_two_blocks_keeps_headings_and_lists(tmp_path: Path) -> None:
    items = text_at(60, 500, "1. First thing to do") + text_at(60, 480, "2. Second thing to do")
    src = build(tmp_path, FOOT + TITLE + lines(640) + items)
    (q,) = plan_of(src).questions
    out = tmp_path / "out.pdf"
    n = len(q.texts)
    result = fix(src, out, *confirmed(src, (*range(2, n + 1), 1)))
    assert tags_of(out) == ["/H1", "/P", "/L", "/P"], notes(result)


def test_a_rotated_margin_line_is_read_but_takes_no_part_in_headings(tmp_path: Path) -> None:
    src = build(tmp_path, HEADING + lines(400, start=4) + lines(640) + MARGIN_LINE)
    (q,) = plan_of(src).questions
    assert q.texts[3].startswith("arXiv")
    out = tmp_path / "out.pdf"
    result = fix(src, out, *confirmed(src, (1, 3, 2, 4)))
    assert tags_of(out) == ["/H1", "/P", "/P", "/P"], notes(result)
    assert tagged_texts(out)[-1][1].startswith("arXiv")
    # in the middle of the order it stays where the person put it
    fix(src, out, *confirmed(src, (1, 4, 3, 2)))
    assert tagged_texts(out)[1][1].startswith("arXiv") and tags_of(out)[0] == "/H1"


def test_a_rotated_line_between_heading_and_text_does_not_cost_the_heading(
    tmp_path: Path,
) -> None:
    head = text_at(60, 520, "Background of the study", size=20)
    turned = "BT /F1 12 Tf 0 1 -1 0 30 350 Tm (arXiv:1234.5678v1 cs.DL 1 Jan 2020) Tj ET\n"
    src = build(tmp_path, lines(460) + lines(700, start=4) + head + turned)
    out = tmp_path / "out.pdf"
    result = fix(src, out, *confirmed(src, (2, 3, 4, 1)))
    assert "/H1" in tags_of(out), (tags_of(out), notes(result))


def test_falling_back_to_paragraphs_is_said(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfremedy.fixes import _tagwrite

    real = _tagwrite.sequences

    def refuse_headings(plan: Any, instructions: list[Any]) -> Any:
        if any(b.role != "P" for b in plan.blocks):
            return "two marked-content ranges overlap"
        return real(plan, instructions)

    src = build(tmp_path, HEADING + lines(400, start=4) + lines(640))
    orders = confirmed(src, (1, 3, 2))
    monkeypatch.setattr(_tagwrite, "sequences", refuse_headings)
    result = fix(src, tmp_path / "out.pdf", *orders)
    assert "paragraphs only" in notes(result) and result.changed


# where the boxes are drawn --------------------------------------------------------------


def test_a_cropbox_larger_than_the_page_does_not_move_the_boxes(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS)
    (plain_q,) = plan_of(src).questions
    wide = tmp_path / "wide.pdf"
    with pikepdf.open(src) as pdf:
        pdf.pages[0].obj.CropBox = pikepdf.Array([-200, -200, 812, 992])
        pdf.save(wide)
    (got,) = plan_of(wide).questions
    assert got.boxes == plain_q.boxes


def test_a_page_listed_twice_is_not_asked_without_a_language(tmp_path: Path) -> None:
    src = build(tmp_path, BACKWARDS, lang=None)
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.Root.Pages.Kids.append(pdf.Root.Pages.Kids[0])
        pdf.Root.Pages.Count = 2
        pdf.save(src)
    invoke("review", src, "-o", tmp_path / "1.html")
    assert 'data-type="order"' not in (tmp_path / "1.html").read_text(encoding="utf-8")


def _badges_over_their_block(page: str) -> list[str]:
    boxes: dict[str, list[tuple[float, ...]]] = {}
    for m in re.finditer(
        r'<rect class="box" data-n="(\d+)" x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" '
        r'height="([\d.]+)"',
        page,
    ):
        x, y, w, h = (float(v) for v in m.groups()[1:])
        boxes.setdefault(m[1], []).append((x, y, x + w, y + h))
    bad: list[str] = []
    for m in re.finditer(
        r'<g class="badge" data-n="(\d+)"><rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" '
        r'height="([\d.]+)"',
        page,
    ):
        x, y, w, h = (float(v) for v in m.groups()[1:])
        assert x >= 0 and y >= 0
        for x0, y0, x1, y1 in boxes[m[1]]:
            if min(x + w, x1) - max(x, x0) > 0.2 and min(y + h, y1) - max(y, y0) > 0.2:
                bad.append(m[1])
    return bad


def test_numbers_stay_off_the_text_of_their_block(tmp_path: Path) -> None:
    edge = text_at(2, 400, "At the very left edge of the page") + text_at(2, 600, "Also at it")
    src = build(tmp_path, edge + lines(700))
    invoke("review", src, "-o", tmp_path / "1.html")
    page = (tmp_path / "1.html").read_text(encoding="utf-8")
    assert page.count('class="badge"') == 3 and not _badges_over_their_block(page)


def test_the_position_is_in_the_text_and_the_names(tmp_path: Path) -> None:
    same = "".join(text_at(60, 100 + 60 * i, "Signature and date") for i in range(8))
    src = build(tmp_path, same)
    invoke("review", src, "-o", tmp_path / "1.html")
    page = (tmp_path / "1.html").read_text(encoding="utf-8")
    assert '<ol class="order" role="list"' in page
    assert 'class="pos">1.</span>' in page and 'class="pos" aria-hidden' not in page
    names = re.findall(r'aria-label="(Move[^"]*)"', page)
    assert len(names) == 32 and len(set(names)) == 32, names[:5]
    assert "Move up, block 1: Signature and date" in names


def test_a_number_goes_where_it_hides_least_of_the_other_blocks() -> None:
    from pdfremedy.review_html import _badge_places

    above, block, below = (
        (10.0, 50.0, 300.0, 78.0),
        (10.0, 80.0, 200.0, 95.0),
        (10.0, 98.0, 300.0, 200.0),
    )
    places = _badge_places([[above], [block], [below]], (30.0, 20.0), (400, 400))
    assert places[1] == (202.0, 80.0)  # to the right, 2 points into the block below

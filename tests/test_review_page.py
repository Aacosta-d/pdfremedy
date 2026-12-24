"""The review page in a real browser. Skipped unless Playwright and its Chromium are there:
``uv run --with playwright pytest tests/test_review_page.py``."""

# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownParameterType=false
# pyright: reportUnknownArgumentType=false, reportUnknownLambdaType=false

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from builders import EN, StructDoc, add_page, new_pdf, paragraph, save, text_at, text_ops
from pikepdf import Array, Dictionary, Name
from test_review import draw, image, invoke

playwright = pytest.importorskip("playwright.sync_api")


@pytest.fixture
def review_page(tmp_path: Path) -> Path:
    """One question of each kind (title with a suggestion, language, two pictures), and a
    group of three identical pictures."""
    body = (
        text_at(60, 700, "Transit Plan", 30)
        + text_at(60, 660, "Draft")
        + text_at(60, 645, "2026 2027 2028 2029 2030 2031")
    )
    content = f"/P <</MCID 0>> BDC\n{body}EMC\n{draw(1, 60, 200)}{draw(2, 300, 400)}"
    doc = StructDoc(content, range(3), tags=["P", "Figure", "Figure"])
    doc.page.obj.Resources.XObject = Dictionary(
        Im0=image(doc.pdf, rgb=(10, 90, 200)),
    )
    # the two pictures differ, so they are two questions
    doc.page.obj.Contents = doc.pdf.make_stream(
        content.replace("100 0 0 80 300 400", "90 0 0 60 300 400").encode("latin-1")
    )
    doc.save(tmp_path / "a.pdf")

    pdf = new_pdf()
    shared = image(pdf)
    for _ in range(3):
        page = add_page(pdf, f"{text_ops(paragraph(EN, 1500)[:8])}\n{draw(0, 60, 200)}")
        page.Resources.XObject = Dictionary(Im0=shared)
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    root.K = Array(
        [
            pdf.make_indirect(
                Dictionary(Type=Name.StructElem, S=Name.Figure, P=root, Pg=p.obj, K=0)
            )
            for p in pdf.pages
        ]
    )
    pdf.Root.StructTreeRoot = root
    folder = tmp_path / "in"
    folder.mkdir()
    (tmp_path / "a.pdf").rename(folder / "a.pdf")
    save(pdf, folder / "b.pdf")
    out = tmp_path / "review.html"
    invoke("review", folder, "-o", out)
    return out


@pytest.fixture
def page(review_page: Path) -> Iterator[Any]:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 390, "height": 700}, accept_downloads=True)
        problems: list[str] = []
        tab.on("console", lambda m: problems.append(m.text))
        tab.on("pageerror", lambda e: problems.append(str(e)))
        tab.goto(review_page.as_uri())
        yield tab
        assert not problems
        browser.close()


def saved(tab: Any, how: Any) -> dict[str, Any]:
    with tab.expect_download() as info:
        how()
    return json.loads(Path(info.value.path()).read_text(encoding="utf-8"))


def test_a_draft_keeps_what_was_cleared_or_unchecked(page: Any) -> None:
    title = page.locator("fieldset[data-type=title] input").first
    box = page.locator("fieldset[data-type=figure] input[type=checkbox]").first
    text = page.locator("fieldset[data-type=figure] textarea").nth(1)
    title.fill("Something")
    box.check()
    text.fill("Words")
    title.fill("")
    box.uncheck()
    text.fill("")
    page.reload()
    assert title.input_value() == "" and text.input_value() == "" and not box.is_checked()


def test_an_unchecked_box_and_a_cleared_answer_stay_over_prefilled_ones(page: Any) -> None:
    # what the page starts with can be an earlier answer (review --answers)
    page.evaluate(
        "document.querySelector('fieldset[data-type=figure] textarea').defaultValue = 'old'"
    )
    text = page.locator("fieldset[data-type=figure] textarea").first
    text.fill("")
    assert page.evaluate(
        "Object.values(localStorage).some(v => Object.values(JSON.parse(v))"
        ".some(a => a.length === 2 && a[0] === ''))"
    )


def test_a_group_is_saved_once(page: Any) -> None:
    page.locator("fieldset[data-type=figure]").last.locator("textarea").fill("Logo")
    data = saved(page, lambda: page.click("#save"))
    (entry,) = [f for f in data["files"] if f["name"] == "b.pdf"]
    (figure,) = entry["figures"]
    assert len(figure["ids"]) == 3 and figure["alt"] == "Logo"


def test_save_says_what_it_left_out_and_goes_there(page: Any) -> None:
    page.locator("fieldset[data-type=lang] select").select_option("other")
    other = page.locator("fieldset[data-type=lang] input[type=text]")
    other.fill("not a code")
    page.evaluate(
        "document.querySelector('fieldset[data-type=figure] textarea').value = 'x'.repeat(2001)"
    )
    page.locator("fieldset[data-type=figure] textarea").nth(1).fill("‮")
    data = saved(page, lambda: page.click("#save"))
    assert data["files"] == []
    assert "2 answer(s) were left out" in page.locator("#status").inner_text()
    assert page.evaluate("document.activeElement.id") == other.get_attribute("id")


def test_a_lone_surrogate_never_reaches_the_file(page: Any) -> None:
    page.evaluate(
        "document.querySelector('fieldset[data-type=figure] textarea').value = 'a\\ud800b'"
    )
    data = saved(page, lambda: page.click("#save"))
    assert data["files"][0]["figures"][0]["alt"] == "ab"


def focused(tab: Any) -> str:
    return tab.evaluate(
        "(() => { const e = document.activeElement; const f = e.closest('fieldset');"
        "return [e.tagName, e.type || '', e.id || e.className,"
        " f ? f.dataset.type : ''].join(' ') })()"
    )


def visible_focus(tab: Any) -> None:
    """The focused control has an outline and the sticky toolbar does not cover it."""
    assert tab.evaluate(
        "(() => { let e = document.activeElement; if (e.type === 'file') e = e.closest('label');"
        "if (getComputedStyle(e).outlineStyle === 'none') return false;"
        "if (e.closest('.toolbar')) return true;"
        "const bar = document.querySelector('.toolbar').getBoundingClientRect();"
        "const r = e.getBoundingClientRect();"
        "return r.top >= bar.bottom - 1 && r.bottom <= window.innerHeight + 1 })()"
    ), focused(tab)


def tab_to(tab: Any, selector: str, back: bool = False) -> None:
    for _ in range(40):
        tab.keyboard.press("Shift+Tab" if back else "Tab")
        if tab.evaluate("s => document.activeElement.matches(s)", selector):
            visible_focus(tab)
            return
    raise AssertionError(f"the keyboard does not reach {selector}")


def test_every_control_works_from_the_keyboard(page: Any) -> None:
    tab_to(page, "#load")
    tab_to(page, "#save")
    tab_to(page, "fieldset[data-type=title] input")
    tab_to(page, "button.use")
    page.keyboard.press("Enter")
    assert page.locator("fieldset[data-type=title] input").first.input_value() == "Transit Plan"
    tab_to(page, "fieldset[data-type=lang] select")
    page.keyboard.type("Ano")  # "Another language"
    tab_to(page, "fieldset[data-type=lang] input[type=text]")
    page.keyboard.type("haw")
    tab_to(page, "textarea")
    page.keyboard.type("A square")
    tab_to(page, "input[type=checkbox]")
    tab_to(page, "textarea")
    tab_to(page, "input[type=checkbox]")
    page.keyboard.press("Space")
    assert page.locator("fieldset[data-type=figure] textarea").nth(1).is_disabled()
    tab_to(page, "#save", back=True)
    data = saved(page, lambda: page.keyboard.press("Enter"))
    (entry,) = data["files"]
    assert entry["title"] == "Transit Plan" and entry["lang"] == "haw"
    assert [set(f) - {"ids"} for f in entry["figures"]] == [{"alt"}, {"decorative"}]


def test_inside_the_app_the_answers_go_to_the_window_around_it(tmp_path: Path) -> None:
    from pdfremedy import review_html

    file = review_html.ReviewFile("a.pdf", "0" * 64, ask_title=True)
    html = review_html.render([file], "a.pdf", False, embedded=True)
    assert 'id="load"' not in html
    assert "<pre>" not in html
    (tmp_path / "form.html").write_text(html, encoding="utf-8")
    (tmp_path / "app.html").write_text(
        "<script>window.got = []; addEventListener('message', e => got.push(e.data));</script>"
        '<iframe width="900" height="700" sandbox="allow-scripts" src="form.html"></iframe>',
        encoding="utf-8",
    )
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        app = browser.new_page()
        app.goto((tmp_path / "app.html").as_uri())
        app.wait_for_function("got.length > 0")
        assert app.evaluate("got[0].type") == "pdfremedy-ready"
        answers = {"schema_version": 1, "files": [{"sha256": "0" * 64, "title": "Bus times"}]}
        app.evaluate(
            "a => frames[0].postMessage({type: 'pdfremedy-fill', answers: a}, '*')", answers
        )
        form = app.frames[1]
        form.wait_for_function("document.getElementById('count').textContent.startsWith('1')")
        form.fill("input[type=text]", "Bus timetable")
        form.click("#save")
        app.wait_for_function("got.some(m => m.type === 'pdfremedy-answers')")
        sent = app.evaluate("got.find(m => m.type === 'pdfremedy-answers').answers")
        assert sent["files"][0]["title"] == "Bus timetable"
        assert app.evaluate("got.some(m => m.type === 'pdfremedy-draft')")
        browser.close()

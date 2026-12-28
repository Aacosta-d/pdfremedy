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

import pikepdf
import pytest
from builders import (
    EN,
    StructDoc,
    add_page,
    new_pdf,
    paragraph,
    save,
    tagged_at,
    text_at,
    text_ops,
)
from forms import Form
from pikepdf import Array, Dictionary, Name, String
from test_review import draw, figure_doc, image, invoke
from test_review_same import with_pictures

from pdfremedy import review_html
from pdfremedy.core.model import Context
from pdfremedy.fixes._tagplan import plan_document
from pdfremedy.questions import FigureQuestion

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


# the reading-order question -----------------------------------------------------------


@pytest.fixture
def order_page(tmp_path: Path) -> Path:
    """One untagged page with eight short paragraphs, drawn from the bottom up."""
    pdf = new_pdf()
    add_page(pdf, "".join(text_at(60, 200 + 50 * i, f"Paragraph {8 - i} here") for i in range(8)))
    pdf.Root.Lang = String("en")
    src = save(pdf, tmp_path / "in.pdf")
    out = tmp_path / "order.html"
    invoke("review", src, "-o", out)
    return out


@pytest.fixture
def order_tab(order_page: Path) -> Iterator[Any]:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 390, "height": 700}, accept_downloads=True)
        problems: list[str] = []
        tab.on("console", lambda m: problems.append(m.text))
        tab.on("pageerror", lambda e: problems.append(str(e)))
        tab.goto(order_page.as_uri())
        yield tab
        assert not problems
        browser.close()


def blocks(tab: Any) -> list[int]:
    return tab.locator("ol.order > li").evaluate_all("x => x.map(l => +l.dataset.n)")


def test_moving_keeps_the_focus_says_where_it_went_and_unticks(order_tab: Any) -> None:
    order_tab.locator("input.confirm").check()
    up = order_tab.locator('li[data-n="3"] button.up')
    up.focus()
    up.press("Enter")
    up.press("Enter")
    assert blocks(order_tab)[:3] == [3, 1, 2]
    assert up.evaluate("e => e === document.activeElement")
    assert "position 1 of 8" in order_tab.locator("#status").inner_text()
    assert not order_tab.locator("input.confirm").is_checked()
    assert order_tab.locator("#count").inner_text() == "0 of 2 answered"
    up.press("Enter")  # already first
    assert blocks(order_tab)[0] == 3
    assert "already at position 1" in order_tab.locator("#status").inner_text()
    numbers = order_tab.locator('g.badge[data-n="3"] text').text_content()
    assert numbers == "1"


def test_a_position_can_be_typed(order_tab: Any) -> None:
    field = order_tab.locator('li[data-n="1"] input.to')
    field.fill("5")
    field.press("Enter")
    assert blocks(order_tab) == [2, 3, 4, 5, 1, 6, 7, 8]
    assert field.evaluate("e => e === document.activeElement")
    field.fill("99")
    field.press("Enter")
    assert "from 1 to 8" in order_tab.locator("#status").inner_text()


def test_no_tick_no_answer_and_a_tick_saves_the_order(order_tab: Any) -> None:
    order_tab.locator('li[data-n="8"] button.up').click()
    assert saved(order_tab, lambda: order_tab.click("#save"))["files"] == []
    order_tab.locator("input.confirm").check()
    (entry,) = saved(order_tab, lambda: order_tab.click("#save"))["files"]
    (order,) = entry["orders"]
    assert order["page"] == 1 and order["order"] == [1, 2, 3, 4, 5, 6, 8, 7]
    assert order_tab.locator("#count").inner_text() == "1 of 2 answered"


def test_the_order_is_kept_in_the_draft_and_loaded_from_a_file(
    order_tab: Any, tmp_path: Path
) -> None:
    order_tab.locator('li[data-n="2"] button.up').click()
    order_tab.locator("input.confirm").check()
    data = saved(order_tab, lambda: order_tab.click("#save"))
    order_tab.reload()
    assert blocks(order_tab)[:2] == [2, 1] and order_tab.locator("input.confirm").is_checked()
    order_tab.evaluate("localStorage.clear()")
    order_tab.reload()
    assert blocks(order_tab)[:2] == [1, 2] and not order_tab.locator("input.confirm").is_checked()
    file = tmp_path / "answers.json"
    file.write_text(json.dumps(data))
    order_tab.locator("#load").set_input_files(str(file))
    order_tab.wait_for_function("document.querySelector('input.confirm').checked")
    assert blocks(order_tab)[:2] == [2, 1]
    # an answer for another split of the page is not put in
    data["files"][0]["orders"][0]["id"] = "0" * 64
    file.write_text(json.dumps(data))
    order_tab.locator("#load").set_input_files(str(file))
    order_tab.wait_for_function("document.querySelector('#status').textContent.includes('not on')")


def test_order_controls_are_large_enough_and_fit_a_phone(order_tab: Any) -> None:
    small = order_tab.evaluate(
        "[...document.querySelectorAll('fieldset button, input.to, label.check')]"
        ".filter(e => e.offsetHeight < 44 || e.offsetWidth < 44).length"
    )
    assert small == 0
    assert order_tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
    order_tab.locator("button.zoom").click()
    assert order_tab.locator(".sheet.zoomed").count() == 1
    assert order_tab.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_the_embedded_page_drafts_fills_and_sends_an_order(
    order_page: Path, tmp_path: Path
) -> None:
    sha = order_page.read_text(encoding="utf-8").split('data-sha="')[1][:64]
    with pikepdf.open(order_page.parent / "in.pdf") as pdf:
        (q,) = plan_document(pdf, Context(order_page.parent / "in.pdf")).questions
    file = review_html.ReviewFile("in.pdf", sha, orders=(q,))
    frame = tmp_path / "frame.html"
    frame.write_text(review_html.render([file], "in.pdf", False, embedded=True), encoding="utf-8")
    host = tmp_path / "host.html"
    host.write_text(
        "<script>window.got=[];addEventListener('message',e=>got.push(e.data))</script>"
        '<iframe sandbox="allow-scripts" src="frame.html" width="390" height="700"></iframe>',
        encoding="utf-8",
    )
    order = {"page": 1, "id": q.id, "order": [2, 1, 3, 4, 5, 6, 7, 8]}
    fill = {"schema_version": 1, "files": [{"sha256": sha, "name": "in.pdf", "orders": [order]}]}
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page()
        tab.goto(host.as_uri())
        tab.wait_for_function("got.some(m => m.type === 'pdfremedy-ready')")
        tab.evaluate("a => frames[0].postMessage({type:'pdfremedy-fill', answers:a}, '*')", fill)
        inner = tab.frame_locator("iframe")
        inner.locator("#count", has_text="1 of 1 answered").wait_for()
        inner.locator('li[data-n="3"] button.up').click()
        tab.wait_for_function("got.some(m => m.type === 'pdfremedy-draft')")
        inner.locator("input.confirm").check()
        inner.locator("#save").click()
        tab.wait_for_function("got.some(m => m.type === 'pdfremedy-answers')")
        (sent,) = tab.evaluate("got.filter(m => m.type === 'pdfremedy-answers')[0].answers.files")
        assert sent["orders"][0]["order"] == [2, 3, 1, 4, 5, 6, 7, 8]
        browser.close()


# both colour schemes -------------------------------------------------------------------

CONTRAST = """() => {
  const rgb = (c) => c.match(/[\\d.]+/g).map(Number);
  const lum = (c) => {
    const [r, g, b] = rgb(c).map((v) => {
      v /= 255;
      return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
    });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  const ratio = (a, b) => {
    const [x, y] = [lum(a), lum(b)].sort((p, q) => q - p);
    return (x + 0.05) / (y + 0.05);
  };
  const behind = (el) => {
    for (; el; el = el.parentElement) {
      const c = getComputedStyle(el).backgroundColor;
      if (rgb(c)[3] !== 0) return c;
    }
    return "rgb(255, 255, 255)";
  };
  const bad = [];
  for (const el of document.querySelectorAll(
      "h1,h2,p,legend,label,button,.filebutton,li span,input,textarea,select")) {
    if (el.closest("svg, noscript") || !el.offsetParent) continue;
    const s = getComputedStyle(el);
    const text = ratio(s.color, behind(el));
    if (el.type !== "checkbox" && text < 4.5) bad.push([el.tagName, el.className, "text", text]);
    if (el.matches("button,.filebutton,input,textarea,select") && el.id !== "load") {
      const edge = ratio(s.borderTopColor, behind(el.parentElement));
      if (s.borderTopStyle === "none" || edge < 3) {
        bad.push([el.tagName, el.type, "border", edge, s.borderTopStyle]);
      }
    }
  }
  for (const box of document.querySelectorAll("input[type=checkbox]")) {
    const s = getComputedStyle(box);
    if (s.appearance !== "none" || parseFloat(s.borderTopWidth) < 2) bad.push(["native box"]);
  }
  return bad;
}"""


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_colours_have_enough_contrast(order_tab: Any, scheme: str) -> None:
    order_tab.emulate_media(color_scheme=scheme)
    assert order_tab.evaluate(CONTRAST) == []
    order_tab.locator("input.confirm").check()
    order_tab.locator("input.confirm").focus()
    assert order_tab.evaluate(CONTRAST) == []
    dark = order_tab.evaluate("getComputedStyle(document.querySelector('main')).backgroundColor")
    assert (dark == "rgb(255, 255, 255)") == (scheme == "light")
    # the picture of a page is paper in both
    paper = order_tab.evaluate("getComputedStyle(document.querySelector('.page')).backgroundColor")
    assert paper == "rgb(255, 255, 255)"


def test_the_buttons_are_named_with_the_new_position(order_tab: Any) -> None:
    # listed as drawn, from the bottom up: block 6 is "Paragraph 3 here"
    order_tab.locator('li[data-n="6"] button.up').click()
    assert order_tab.get_by_role("button", name="Move up, block 5: Paragraph 3 here").count() == 1
    assert order_tab.locator('li[data-n="5"] .pos').inner_text() == "6."


@pytest.fixture
def lines_tab(tmp_path: Path) -> Iterator[Any]:
    """Two lines and a picture."""
    rules = "".join(
        f"/Figure <</MCID {m}>> BDC 0.5 w 60 {y} m 400 {y} l S EMC\n"
        for m, y in [(2, 300), (3, 250)]
    )
    doc = figure_doc(3, content=draw(1, 60, 500) + rules)
    path = doc.save(tmp_path / "lines.pdf")
    out = tmp_path / "lines.html"
    invoke("review", path, "-o", out)
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 390, "height": 700}, accept_downloads=True)
        problems: list[str] = []
        tab.on("console", lambda m: problems.append(m.text))
        tab.on("pageerror", lambda e: problems.append(str(e)))
        tab.goto(out.as_uri())
        yield tab
        assert not problems
        browser.close()


def test_one_button_marks_the_lines_and_leaves_a_described_one(lines_tab: Any) -> None:
    group = lines_tab.locator("fieldset.lines")
    button = group.locator("button.all-lines")
    assert button.inner_text() == "Mark all 2 as decoration"
    assert lines_tab.inner_text("#count") == "0 of 3 answered"
    button.focus()
    lines_tab.keyboard.press("Enter")
    assert button.get_attribute("aria-pressed") == "true"
    assert lines_tab.inner_text("#count") == "2 of 3 answered"
    data = saved(lines_tab, lambda: lines_tab.click("#save"))
    figures = data["files"][0]["figures"]
    assert [f["decorative"] for f in figures] == [True, True] and len(figures[0]["ids"]) == 1
    button.click()
    assert lines_tab.inner_text("#count") == "0 of 3 answered"
    group.locator("textarea").first.fill("A rule with a meaning")
    button.click()
    assert group.locator("input[type=checkbox]").evaluate_all("l => l.map(c => c.checked)") == [
        False,
        True,
    ]
    assert "with a description left as before" in lines_tab.inner_text("#status")


def test_the_text_of_a_picture_is_used_only_when_asked(tmp_path: Path) -> None:
    words = "/Figure <</MCID 1>> BDC BT /F1 12 Tf 60 300 Td (Open house May 1) Tj ET EMC\n"
    path = figure_doc(1, content=words).save(tmp_path / "words.pdf")
    out = tmp_path / "words.html"
    invoke("review", path, "-o", out)
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 390, "height": 700})
        tab.goto(out.as_uri())
        field = tab.locator("textarea")
        assert field.input_value() == "" and tab.inner_text("#count") == "0 of 1 answered"
        tab.check("fieldset[data-type=figure] input[type=checkbox]")
        tab.locator("button.take").press("Enter")
        assert field.input_value() == "Open house May 1" and field.is_enabled()
        assert field.evaluate("e => e === document.activeElement")
        assert tab.inner_text("#count") == "1 of 1 answered"
        browser.close()


# the same picture in several files -----------------------------------------------------


@pytest.fixture
def same_page(tmp_path: Path) -> Path:
    """Three files with the same logo; a and b also have a picture of their own."""
    folder = tmp_path / "same"
    folder.mkdir()
    for name, seeds in [("a.pdf", (1, 2)), ("b.pdf", (1, 3)), ("c.pdf", (1,))]:
        with_pictures(folder / name, *seeds)
    out = tmp_path / "same.html"
    invoke("review", folder, "-o", out)
    return out


@pytest.fixture
def same_tab(same_page: Path) -> Iterator[Any]:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 390, "height": 700}, accept_downloads=True)
        problems: list[str] = []
        tab.on("console", lambda m: problems.append(m.text))
        tab.on("pageerror", lambda e: problems.append(str(e)))
        tab.goto(same_page.as_uri())
        yield tab
        assert not problems
        browser.close()


def logos(tab: Any) -> Any:
    return tab.locator("fieldset[data-same]")


def texts(tab: Any) -> list[str]:
    return logos(tab).locator("textarea").evaluate_all("x => x.map(t => t.value)")


def test_an_answer_is_copied_only_on_the_click(same_tab: Any) -> None:
    assert logos(same_tab).count() == 3
    assert "also in 2 other files" in logos(same_tab).first.inner_text()
    button = logos(same_tab).first.locator("button.everywhere")
    assert button.get_attribute("aria-disabled") == "true"
    button.focus()
    button.press("Enter")
    assert "Answer this picture first" in same_tab.inner_text("#status")
    logos(same_tab).first.locator("textarea").fill("University logo")
    assert texts(same_tab) == ["University logo", "", ""]
    assert button.get_attribute("aria-disabled") == "false"
    button.press("Enter")
    assert texts(same_tab) == ["University logo"] * 3
    assert same_tab.inner_text("#count") == "3 of 5 answered"
    assert "Filled 2 pictures in other files." in same_tab.inner_text("#status")
    assert button.evaluate("e => e === document.activeElement")
    visible_focus(same_tab)
    logos(same_tab).nth(1).locator("textarea").fill("Its own words")
    assert texts(same_tab)[2] == "University logo"
    same_tab.reload()  # the copies are in the draft
    assert texts(same_tab) == ["University logo", "Its own words", "University logo"]
    data = saved(same_tab, lambda: same_tab.click("#save"))
    assert [len(f["figures"]) for f in data["files"]] == [1, 1, 1]


def test_an_answer_the_person_gave_is_not_overwritten(same_tab: Any) -> None:
    logos(same_tab).nth(1).locator("textarea").fill("Mine")
    logos(same_tab).first.locator("textarea").fill("Theirs")
    logos(same_tab).first.locator("button.everywhere").click()
    assert texts(same_tab) == ["Theirs", "Mine", "Theirs"]
    said = same_tab.inner_text("#status")
    assert "Filled 1 picture in other files." in said
    assert "Left 1 that already had an answer." in said


def test_decorative_is_copied_too_and_never_over_a_description(same_tab: Any) -> None:
    logos(same_tab).nth(2).locator("textarea").fill("Mine")
    logos(same_tab).first.locator("input[type=checkbox]").check()
    logos(same_tab).first.locator("button.everywhere").click()
    checked = (
        logos(same_tab).locator("input[type=checkbox]").evaluate_all("x => x.map(c => c.checked)")
    )
    assert checked == [True, True, False]
    assert logos(same_tab).nth(1).locator("textarea").is_disabled()
    assert texts(same_tab)[2] == "Mine"


def test_next_unanswered_goes_on_wraps_and_stops(same_tab: Any) -> None:
    fields = same_tab.locator("fieldset.question textarea")
    button = same_tab.locator("#next")

    def at() -> int:
        return fields.evaluate_all("x => x.indexOf(document.activeElement)")

    def arrive(n: int) -> None:
        same_tab.wait_for_function(
            "n => [...document.querySelectorAll('textarea')].indexOf(document.activeElement) === n",
            arg=n,
        )
        same_tab.wait_for_timeout(600)  # the scroll is smooth
        visible_focus(same_tab)

    button.click()
    arrive(0)
    same_tab.keyboard.type("One")
    button.click()
    arrive(1)
    button.click()
    arrive(2)
    fields.nth(4).click()  # where the person is now
    button.click()
    arrive(1)  # round to the start, past the answered one
    button.focus()  # going back to the button does not move the place
    button.press("Enter")
    arrive(2)
    for n in range(1, 5):
        fields.nth(n).fill("Done")
    assert button.is_disabled() and same_tab.inner_text("#count") == "5 of 5 answered"
    button.focus()
    button.press("Enter")
    assert at() == -1 and "All questions are answered" in same_tab.inner_text("#status")


def test_next_unanswered_does_not_glide_when_motion_is_reduced(same_tab: Any) -> None:
    same_tab.emulate_media(reduced_motion="reduce")
    same_tab.evaluate("scrollTo(0, document.body.scrollHeight)")
    same_tab.click("#next")
    visible_focus(same_tab)  # at once, without waiting


def test_the_new_controls_are_large_enough_and_fit_a_phone(same_tab: Any) -> None:
    small = same_tab.evaluate(
        "[...document.querySelectorAll('#next, button.everywhere')]"
        ".filter(e => e.offsetHeight < 44 || e.offsetWidth < 44).length"
    )
    assert small == 0
    assert same_tab.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_the_new_controls_have_enough_contrast(same_tab: Any, scheme: str) -> None:
    same_tab.emulate_media(color_scheme=scheme)
    assert same_tab.evaluate(CONTRAST) == []
    logos(same_tab).first.locator("textarea").fill("Logo")
    assert same_tab.evaluate(CONTRAST) == []


def test_lines_marked_together_can_be_used_in_other_files(tmp_path: Path) -> None:
    folder = tmp_path / "lines"
    folder.mkdir()
    for name, y in [("a.pdf", 300), ("b.pdf", 300)]:
        rule = f"/Figure <</MCID 1>> BDC 0.5 w 60 {y} m 400 {y} l S EMC\n"
        extra = f"/Figure <</MCID 2>> BDC 60 100 {20 + 5 * len(name)} 20 re f EMC\n"
        own = extra if name == "a.pdf" else ""
        figure_doc(2 if own else 1, content=rule + own).save(folder / name)
    out = tmp_path / "lines.html"
    invoke("review", folder, "-o", out)
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        tab = browser.new_page(viewport={"width": 390, "height": 700})
        tab.goto(out.as_uri())
        groups = tab.locator("fieldset.lines")
        groups.first.locator("button.all-lines").click()
        groups.first.locator("button.everywhere").click()
        assert groups.nth(1).locator("input[type=checkbox]").is_checked()
        assert groups.nth(1).locator("button.all-lines").get_attribute("aria-pressed") == "true"
        browser.close()


def test_a_copied_answer_is_sent_as_a_draft_in_the_app(same_page: Path, tmp_path: Path) -> None:
    html = same_page.read_text(encoding="utf-8")
    assert "data-embedded" not in html
    files = [
        review_html.ReviewFile(
            f"{n}.pdf", str(n) * 64, figures=(FigureQuestion((f"f{n}",), (1,), cutout="k"),)
        )
        for n in (1, 2)
    ]
    (tmp_path / "form.html").write_text(
        review_html.render(files, "in", True, embedded=True), encoding="utf-8"
    )
    (tmp_path / "app.html").write_text(
        "<script>window.got=[];addEventListener('message',e=>got.push(e.data))</script>"
        '<iframe sandbox="allow-scripts" src="form.html" width="390" height="700"></iframe>',
        encoding="utf-8",
    )
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch()
        app = browser.new_page()
        app.goto((tmp_path / "app.html").as_uri())
        app.wait_for_function("got.some(m => m.type === 'pdfremedy-ready')")
        inner = app.frame_locator("iframe")
        inner.locator("textarea").first.fill("Logo")
        inner.locator("button.everywhere").first.click()
        app.wait_for_function(
            "got.some(m => m.type === 'pdfremedy-draft' && m.answers.files.length === 2)"
        )
        browser.close()


def test_a_field_name_is_used_saved_and_loaded(page: Any, tmp_path: Path) -> None:
    form = Form()
    form.page.obj.Contents = form.pdf.make_stream(
        f"/Artifact BMC\n{form.label(100, 604, 'First name:')}\nEMC".encode("latin-1")
    )
    form.field("Text1", (170, 600, 300, 618))
    form.field("Text2", (170, 500, 300, 518))
    form.pdf.save(tmp_path / "form.pdf")
    invoke("review", tmp_path / "form.pdf", "-o", tmp_path / "form.html")
    page.goto((tmp_path / "form.html").as_uri())
    fields = page.locator("fieldset[data-type=field] input[type=text]")
    assert fields.count() == 2 and fields.first.input_value() == ""
    page.locator("button.use").first.click()
    assert fields.first.input_value() == "First name"
    assert page.locator("#count").inner_text() == "1 of 2 answered"
    data = saved(page, lambda: page.click("#save"))
    ident = page.locator("fieldset[data-type=field]").first.get_attribute("data-id")
    assert data["files"][0]["fields"] == [{"id": ident, "name": "First name"}]
    page.reload()
    assert fields.first.input_value() == "First name"  # the draft
    fields.first.fill("")
    loaded = tmp_path / "answers.json"
    loaded.write_text(json.dumps(data), encoding="utf-8")
    page.set_input_files("#load", str(loaded))
    page.wait_for_function("document.getElementById('status').textContent.startsWith('Loaded')")
    assert fields.first.input_value() == "First name"
    zoom = page.locator("button.zoom").first
    zoom.click()
    assert zoom.get_attribute("aria-pressed") == "true"


def test_a_place_is_chosen_saved_and_loaded(page: Any, tmp_path: Path) -> None:
    content = tagged_at(0, 40, 700, "Name") + tagged_at(1, 40, 666, "Date")
    doc = StructDoc(content, [0, 1])
    doc.page.obj.Annots = Array(
        [
            doc.pdf.make_indirect(
                Dictionary(
                    Type=Name.Annot,
                    Subtype=Name.Widget,
                    FT=Name.Tx,
                    T=String("Text1"),
                    Rect=Array([40, 678, 300, 690]),
                )
            )
        ]
    )
    doc.pdf.Root.AcroForm = Dictionary(Fields=Array(list(doc.page.obj.Annots)))
    doc.pdf.Root.Lang = String("en")
    doc.save(tmp_path / "form.pdf")
    invoke("review", tmp_path / "form.pdf", "-o", tmp_path / "form.html")
    page.goto((tmp_path / "form.html").as_uri())
    question = page.locator("fieldset[data-type=place]")
    radios = question.get_by_role("radio")
    assert radios.count() == 3 and page.get_by_role("radiogroup").count() == 1
    before = page.locator("#count").inner_text()
    question.get_by_label("I do not know").check()
    assert page.locator("#count").inner_text() == before
    radios.first.focus()
    page.keyboard.press("Space")
    page.keyboard.press("ArrowDown")  # the keyboard moves the choice
    assert radios.nth(1).is_checked() and "done" in (question.get_attribute("class") or "")
    data = saved(page, lambda: page.click("#save"))
    ident = question.get_attribute("data-id")
    assert data["files"][0]["places"] == [
        {"id": ident, "after": radios.nth(1).get_attribute("value")}
    ]
    page.reload()
    assert radios.nth(1).is_checked()  # the draft
    radios.nth(2).check()
    assert "done" not in (question.get_attribute("class") or "")
    loaded = tmp_path / "answers.json"
    loaded.write_text(json.dumps(data), encoding="utf-8")
    page.set_input_files("#load", str(loaded))
    page.wait_for_function("document.getElementById('status').textContent.startsWith('Loaded')")
    assert radios.nth(1).is_checked()
    # a page that came with the answer: "I do not know" takes it back
    again = tmp_path / "again.html"
    invoke("review", tmp_path / "form.pdf", "-o", again, "--answers", loaded)
    page.goto(again.as_uri())
    assert radios.nth(1).is_checked()
    radios.nth(2).check()
    data = saved(page, lambda: page.click("#save"))
    assert data["files"][0]["places"] == [{"id": ident, "after": None}]

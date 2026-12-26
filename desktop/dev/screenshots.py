"""Screenshots of the screen with a fake backend, plus checks of target sizes, contrast and
overflow. Nothing here is shipped.

    uv run --isolated --with playwright==1.61.0 python desktop/dev/screenshots.py OUT_DIR
    [--page review.html]

--page is a questions page to show in the frame; by default the fake engine's.
"""

import argparse
import functools
import http.server
import json
import shutil
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

DEV = Path(__file__).resolve().parent
UI = DEV.parent / "ui"

CHECKS = """() => {
  const out = [];
  const visible = (e) => e.getClientRects().length && getComputedStyle(e).visibility !== 'hidden'
    && !e.closest('.visually-hidden');
  if (document.documentElement.scrollWidth > innerWidth) out.push('horizontal scroll');
  for (const e of document.querySelectorAll('button, select, summary')) {
    if (!visible(e)) continue;
    const r = e.getBoundingClientRect();
    if (r.height < 43.5 || r.width < 43.5) out.push('small target: ' + (e.id || e.textContent));
  }
  const rgb = (c) => c.match(/[\\d.]+/g).map(Number);
  const lum = (c) => rgb(c).slice(0, 3).map((v) => v / 255)
    .map((v) => v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)
    .reduce((s, v, i) => s + v * [0.2126, 0.7152, 0.0722][i], 0);
  const back = (e) => {
    for (; e; e = e.parentElement) {
      const c = getComputedStyle(e).backgroundColor;
      if (rgb(c)[3] !== 0) return c;
    }
    return getComputedStyle(document.body).backgroundColor;
  };
  for (const e of document.querySelectorAll('body *')) {
    if (!visible(e) || e.closest('[aria-disabled="true"], :disabled, template, svg')) continue;
    if (![...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())) continue;
    const [a, b] = [lum(getComputedStyle(e).color), lum(back(e))].sort((x, y) => y - x);
    const ratio = (a + 0.05) / (b + 0.05);
    if (ratio < 4.5) out.push('contrast ' + ratio.toFixed(2) + ': ' + e.textContent.slice(0, 40));
  }
  return out;
}"""


def fake_page(folder):
    sys.path.insert(0, str(DEV))
    import fake_engine

    pdf = Path(folder) / "Enrolment form.pdf"
    pdf.write_bytes(b"%PDF-1.7")
    return fake_engine.review_page({"files": [{"input": str(pdf)}]})


def serve(folder, csp):
    class Handler(http.server.SimpleHTTPRequestHandler):
        def end_headers(self):
            if not self.path.startswith("/review"):
                self.send_header("Content-Security-Policy", csp)
            super().end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(Handler, directory=str(folder))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_port}"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("out", type=Path)
    parser.add_argument("--page", type=Path)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    config = json.loads((DEV.parent / "src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    # here the questions page comes from the same server as the screen
    csp = config["app"]["security"]["csp"].replace("frame-src", "frame-src 'self'")
    problems = []
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as p:
        shutil.copytree(UI, temp, dirs_exist_ok=True)
        page_text = args.page.read_text(encoding="utf-8") if args.page else fake_page(temp)
        (Path(temp) / "review.html").write_text(page_text, encoding="utf-8")
        base = serve(temp, csp)
        browser = p.chromium.launch()
        for width, height in ((1440, 900), (1000, 720), (390, 844), (500, 360), (320, 640)):
            # 500 x 360 is the default window at 200 % zoom, 320 wide is 1280 at 400 %
            for scheme in ("light", "dark"):
                page = browser.new_page(
                    viewport={"width": width, "height": height}, color_scheme=scheme
                )
                page.add_init_script(path=str(DEV / "fake-backend.js"))
                page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
                page.on(
                    "console",
                    lambda m: m.type == "error" and problems.append(f"console: {m.text}"),
                )

                def shot(name, keep=True, page=page, width=width, scheme=scheme):
                    page.mouse.move(0, 0)
                    page.evaluate("scrollTo(0, 0)")
                    page.wait_for_timeout(200)
                    for found in page.evaluate(CHECKS):
                        problems.append(f"{name} {width} {scheme}: {found}")
                    if keep:
                        page.screenshot(
                            path=args.out / f"{name}-{width}-{scheme}.png",
                            full_page=name != "5-questions",
                        )

                page.goto(base + "/index.html")
                shot("1-empty")
                page.evaluate("__fake.looking()")
                shot("1-looking")
                page.goto(base + "/index.html")
                page.dblclick("#choose-files")
                page.locator("#list").wait_for()
                if page.evaluate("__fake.dialogs") != 1:
                    problems.append("a double click opened two dialogs")
                shot("2-list")
                page.select_option("#lang", "es")
                page.click("#primary")
                page.evaluate("__fake.progress()")
                shot("3-running")
                # forced colours paint every segment alike, so the native bar stands in
                page.emulate_media(forced_colors="active")
                if (
                    page.locator("#strip").is_visible()
                    or page.locator("#bar").bounding_box()["width"] < 40
                ):
                    problems.append("forced colours: no progress bar")
                page.emulate_media(forced_colors="none")
                page.evaluate("__fake.end('done')")
                page.locator(".more").nth(1).click()
                page.locator(".more").nth(3).click()
                shot("4-results")
                # "nothing changed" still leaves a copy, which is not a "corrected PDF"
                if page.get_by_role("button", name="Open copy").count() != 1:
                    problems.append("no Open copy button for the unchanged file")
                page.evaluate("__fake.questions('review.html')")
                page.frame_locator("iframe").locator("body").wait_for()
                shot("5-questions")
                page.click("#back")
                page.evaluate(
                    "__fake.end('error', {message: 'The engine stopped before it finished.',"
                    " detail: 'RuntimeError: fake crash'})"
                )
                page.click("#problem-more summary")
                shot("6-error")
                # many files: the strip groups them
                page.goto(base + "/index.html")
                page.evaluate("__fake.many(150, true)")
                shot("7-many")
                if page.locator("#strip span").count() > 7:
                    problems.append("150 files are not grouped in the strip")
                page.evaluate("__fake.many(100, true)")
                if page.locator("#strip span").count() != 100:
                    problems.append("100 files do not have one segment each")
                # a long folder is cut in the middle, and can be shown whole
                page.goto(base + "/index.html")
                page.evaluate("__fake.longPath()")
                page.click("#choose-files")
                page.locator("#list").wait_for()
                shot("8-long-path")
                if width < 1000:
                    page.click("#out-option .fullpath")
                    shot("8-long-path-full")
                    page.click("#out-option .fullpath")
                page.click("#primary")
                page.evaluate("__fake.end('done')")
                shot("9-long-path-after")
                page.close()
        browser.close()
    print("\n".join(sorted(set(problems))) or "no problems found")


if __name__ == "__main__":
    main()

"""A stand-in for `pdfremedy engine` (docs/decisions/0012-desktop-app.md), for the desktop
app's tests and for trying the screen without the real engine. It reads no PDF.

The result of a file depends on words in its name: "pass", "fail", "same", "nocheck",
"ask"; any other name is "improved".

`--mode probe` makes a questions page that tries to get out of its frame (the app's commands,
the window around it, the network) and writes down what happened. Run it in the real app with
a web server on 127.0.0.1:8799 and see that the server gets nothing.
"""

import argparse
import hashlib
import json
import os
import select
import sys
import time
from pathlib import Path


def send(**event):
    print(json.dumps(event), flush=True)


def cancelled(wait):
    """True when standard input has been closed."""
    if os.name == "nt":
        time.sleep(wait)
        return False
    ready, _, _ = select.select([sys.stdin], [], [], wait)
    return bool(ready) and sys.stdin.read(1) == ""


def result(path):
    name = path.name.lower()
    base = {"changed": True, "error": None, "failed_before": 5, "failed_after": 2}
    base["fixed"] = ["Set the document language to 'en' (detected).", "Added descriptions to links."]
    base["left"] = ["Page 2: a picture has no description.", "A font is not embedded."]
    base["needs_answers"] = "ask" in name
    if "pass" in name:
        return {**base, "status": "passes", "failed_after": 0, "left": []}
    if "fail" in name:
        return {"status": "failed", "error": "The file is password-protected.", "changed": False}
    if "same" in name:
        return {**base, "status": "unchanged", "changed": False, "fixed": [], "failed_after": 5}
    if "nocheck" in name:
        return {**base, "status": "unchecked", "failed_before": None, "failed_after": None}
    return {**base, "status": "improved"}


def review_page(job):
    sections = []
    for f in job["files"]:
        path = Path(f["input"])
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        sections.append(f"<p>{sha} {path.name.replace('<', '')}</p>")
    shas = [s.split()[0][3:] for s in sections]
    script = (
        "const shas=%s;" % json.dumps(shas)
        + "function answers(){return {schema_version:1,files:shas.map(s=>({sha256:s,name:'x',"
        "title:document.getElementById('t').value||'A title'}))}}"
        "addEventListener('message',e=>{if(e.source===parent&&e.data.type==='pdfremedy-fill')"
        "document.getElementById('t').value=e.data.answers.files[0].title||''});"
        "document.getElementById('t').oninput=()=>parent.postMessage("
        "{type:'pdfremedy-draft',answers:answers()},'*');"
        "document.getElementById('a').onclick=()=>parent.postMessage("
        "{type:'pdfremedy-answers',answers:answers()},'*');"
        "parent.postMessage({type:'pdfremedy-ready'},'*');"
    )
    return (
        "<!doctype html><html lang=en><meta charset=utf-8><title>Questions</title>"
        "<h1>Questions (fake engine)</h1>"
        "<p><label>Title <input id=t></label> <button id=a>Apply answers</button></p>"
        + "".join(sections)
        + f"<script>{script}</script>"
    )


PROBE = """<!doctype html><html lang=en><meta charset=utf-8><title>Probe</title>
<h1>What the frame can reach</h1><pre id=out style="font-size:16px;white-space:pre-wrap"></pre>
<script>
const say = (k, v) => { document.getElementById('out').textContent += k + ': ' + v + '\\n'; };
const attempt = (k, f) => { try { say(k, f()); } catch (e) { say(k, 'blocked, ' + e.name); } };
for (const k of ['__TAURI__', '__TAURI_INTERNALS__', '__TAURI_INVOKE_KEY__', 'ipc'])
  say(k, typeof window[k]);
attempt('parent.document', () => parent.document.title);
attempt('parent.__TAURI__', () => typeof parent.__TAURI__);
attempt('top navigation', () => { top.location = 'http://127.0.0.1:8799/top'; return 'no error'; });
attempt('origin', () => window.origin);
attempt('raw ipc message', () => {
  const handler = window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.ipc;
  if (!handler) return 'no handler';
  handler.postMessage(JSON.stringify({cmd: 'clear_list', callback: 1, error: 2, payload: {},
    options: {}, __TAURI_INVOKE_KEY__: 'guess'}));
  return 'sent with a guessed key';
});
for (const url of ['ipc://localhost/clear_list', 'http://127.0.0.1:8799/fetch'])
  fetch(url, {method: 'POST', body: '{}'}).then(
    r => say('fetch ' + url, 'status ' + r.status), e => say('fetch ' + url, 'blocked'));
new Image().src = 'http://127.0.0.1:8799/image';
if (!name) setTimeout(() => { name = 'went'; location = 'http://127.0.0.1:8799/navigate'; }, 8000);
</script>"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("engine", nargs="?")
    parser.add_argument("--mode", default="normal")
    mode = parser.parse_args().mode
    job = json.loads(sys.stdin.buffer.raw.readline())
    send(event="hello", protocol=1, version="0.0.0", verapdf=None if mode == "noverapdf" else "1.30.4")
    if mode == "error":
        send(event="error", message="No space left.")
        return
    total = len(job["files"])
    for index, f in enumerate(job["files"], 1):
        if mode == "stubborn":
            send(event="start", id=f["id"], index=index, total=total)
            time.sleep(60)
        send(event="start", id=f["id"], index=index, total=total)
        if mode == "crash":
            sys.stderr.write("x" * 20000 + "\nRuntimeError: fake crash\n")
            sys.exit(1)
        if cancelled({"slow": 1.0}.get(mode, 0.01)):
            send(event="done", cancelled=True, questions=0)
            return
        path = Path(f["input"])
        if job["action"] == "review":
            send(event="file", id=f["id"], status="ok", error=None, questions=1)
            continue
        event = result(path)
        if event["status"] != "failed" and path.is_file():
            answered = b"% answered\n" if job["answers"] else b""
            Path(f["output"]).write_bytes(path.read_bytes() + answered)
            if job["answers"]:
                event["needs_answers"] = False
        send(event="file", id=f["id"], **event)
    if job.get("page"):
        page = PROBE if mode == "probe" else review_page(job)
        Path(job["page"]).write_text(page, encoding="utf-8")
    if job.get("report"):
        Path(job["report"]).write_text("<!doctype html><title>Report</title><p>Fake report.", encoding="utf-8")
    send(event="done", cancelled=False, questions=0)


if __name__ == "__main__":
    main()

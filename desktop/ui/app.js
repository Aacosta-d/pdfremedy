"use strict";
(function () {
  const tauri = window.__TAURI__;
  const invoke = tauri.core.invoke;
  const $ = (id) => document.getElementById(id);

  let files = [];
  let report = null; // the id of a file in the latest report
  let job = null; // {action, done, total}; "look" and "apply" prepare one
  let output = null;
  let locked = false;
  let noChecker = false;
  let seq = 0;
  let stopped = false; // the last run was cancelled
  let cancelling = false;
  let gaveUp = false; // cancelled while still preparing
  let started = 0;
  let spoken = 0;
  let frame = null; // the questions page, kept until a file is fixed again
  const rows = new Map();
  const open = new Set(); // ids of the rows with details shown

  const plural = (n, one, many) => n + " " + (n === 1 ? one : many);
  const element = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (className) node.className = className;
    return node;
  };

  function announce(text) {
    const live = $("live");
    live.textContent = "";
    // set on the next frame, so that the same words are read again
    requestAnimationFrame(() => {
      live.textContent = text;
    });
  }

  function notice(text) {
    $("notice").textContent = text;
    $("notice").hidden = !text;
    if (text) announce(text);
  }

  function problem(text, detail) {
    $("problem").hidden = !text;
    $("problem-text").textContent = text || "";
    $("problem-more").hidden = !detail;
    $("problem-detail").textContent = detail || "";
  }

  // the icon and the strip show "improved" without a veraPDF result as "not checked"
  const kind = (file) => (file.state === "improved" && file.failed_after === null ? "unchecked" : file.state);

  /* ---------- words for a file ---------- */

  function stateText(file) {
    const failing = file.failed_after;
    switch (file.state) {
      case "waiting":
        // no label before a run, or after one that did not get to this file
        return job && !preparing() ? "Waiting" : "";
      case "working":
        return job && job.action === "review" ? "Reading" : "Working";
      case "passes":
        return "Passes the automatic checks";
      case "improved":
        if (failing === null) return "Not checked";
        return "Improved, " + plural(failing, "check still fails", "checks still fail");
      case "unchanged":
        return "Nothing to change automatically";
      case "failed":
        return "Could not be processed";
      default:
        return "Not checked";
    }
  }

  function list(title, items) {
    const part = document.createDocumentFragment();
    part.append(element("h2", title));
    const ul = element("ul");
    for (const item of items) ul.append(element("li", item));
    part.append(ul);
    return part;
  }

  function action(label, command, id) {
    const button = element("button", label, "button");
    button.type = "button";
    button.addEventListener("click", () => run(command, { id: id }));
    return button;
  }

  function fillDetails(box, file) {
    box.textContent = "";
    if (file.fixed.length) box.append(list("Fixed", file.fixed));
    else if (file.state !== "failed") box.append(element("p", "Nothing was changed."));
    if (file.left.length) box.append(list("Left to do", file.left));
    if (file.state === "unchecked") {
      box.append(element("p", "veraPDF gave no result, so nothing confirms this file."));
    } else if (file.failed_before !== null && file.failed_after !== null) {
      box.append(
        element(
          "p",
          "Automatic checks that fail: " + file.failed_before + " before, " + file.failed_after + " now."
        )
      );
    }
    const buttons = element("div", "", "buttons");
    if (file.has_copy) buttons.append(action(file.changed ? "Open corrected PDF" : "Open copy", "open_copy", file.id));
    if (buttons.children.length) box.append(buttons);
  }

  /* ---------- rows ---------- */

  function makeRow(id) {
    const row = $("row").content.firstElementChild.cloneNode(true);
    const more = row.querySelector(".more");
    const details = row.querySelector(".details");
    details.id = "details-" + id;
    more.setAttribute("aria-controls", details.id);
    more.addEventListener("click", () => {
      if (open.has(id)) open.delete(id);
      else open.add(id);
      paint(row, files.find((f) => f.id === id));
    });
    row.querySelector(".remove").addEventListener("click", () => remove(id));
    return row;
  }

  function paint(row, file) {
    row.dataset.state = file.state;
    row.querySelector(".line > .icon use").setAttribute("href", "#i-" + kind(file));
    row.querySelector(".name").textContent = file.name;
    const folder = row.querySelector(".folder");
    folder.textContent = file.folder ? "In " + file.folder : "";
    folder.hidden = !file.folder;
    const state = row.querySelector(".state");
    state.textContent = stateText(file);
    state.hidden = !state.textContent;
    row.querySelector(".asks").hidden = !file.needs_answers;
    const reason = row.querySelector(".reason");
    reason.textContent = file.state === "failed" ? file.error || "The reason is not known." : "";
    reason.hidden = !reason.textContent;

    const more = row.querySelector(".more");
    // a file that failed has nothing to open, unless an earlier copy of it exists
    const done =
      file.state !== "waiting" && file.state !== "working" && (file.state !== "failed" || file.has_copy);
    more.hidden = !done;
    const shown = done && open.has(file.id);
    more.setAttribute("aria-expanded", String(shown));
    more.setAttribute("aria-label", "Details of " + file.name);
    const details = row.querySelector(".details");
    details.hidden = !shown;
    if (shown) fillDetails(details, file);

    const removable = file.state === "waiting" && !job;
    const remove = row.querySelector(".remove");
    remove.hidden = !removable;
    remove.setAttribute("aria-label", "Remove " + file.name);
  }

  function paintList() {
    const ids = new Set(files.map((f) => f.id));
    for (const [id, row] of rows) {
      if (!ids.has(id)) {
        row.remove();
        rows.delete(id);
        open.delete(id);
      }
    }
    $("files").classList.toggle("long", files.length > 200);
    for (const file of files) {
      let row = rows.get(file.id);
      if (!row) {
        row = makeRow(file.id);
        rows.set(file.id, row);
        $("files").append(row);
      }
      paint(row, file);
    }
  }

  /* ---------- the line above the list ---------- */

  const waiting = () => files.filter((f) => f.state === "waiting").length;
  const asking = () => files.filter((f) => f.needs_answers).length;
  // what the next Fix takes: also the files whose copy found its name taken
  const toFix = () => files.filter((f) => f.state === "waiting" || f.retry).length;
  const preparing = () => Boolean(job) && (job.action === "look" || job.action === "apply");

  // The counts of a run, the most useful first: [icon, words].
  function summaryLines() {
    if (job || files.length === waiting()) return [];
    const count = (state) => files.filter((f) => f.state === state).length;
    const lines = [];
    const add = (n, icon, one, many) => {
      if (n) lines.push([icon, n + " " + (n === 1 ? one : many)]);
    };
    add(asking(), "questions", "has questions for you", "have questions for you");
    add(count("passes"), "passes", "passes the automatic checks", "pass the automatic checks");
    add(count("improved"), "improved", "improved but still fails some checks", "improved but still fail some checks");
    add(count("unchanged"), "unchanged", "had nothing to change automatically", "had nothing to change automatically");
    add(count("failed"), "failed", "could not be processed", "could not be processed");
    add(count("unchecked"), "unchecked", "not checked", "not checked");
    add(waiting(), "waiting", "not fixed yet", "not fixed yet");
    return lines;
  }

  const summaryTitle = () =>
    job ? "" : files.length === waiting()
      ? (stopped ? "Cancelled. " : "") + plural(files.length, "PDF", "PDFs") + " ready to fix."
      : stopped ? "Cancelled." : "";

  const spokenSummary = () =>
    [summaryTitle()].concat(summaryLines().map((line) => line[1] + ".")).join(" ");

  function paintSummary() {
    const title = summaryTitle();
    const lines = summaryLines();
    $("summary-title").textContent = title;
    $("summary-title").hidden = !title;
    $("counts").textContent = "";
    for (const [icon, words] of lines) {
      const item = element("li");
      const svg = $("row").content.querySelector(".line > .icon").cloneNode(true);
      svg.querySelector("use").setAttribute("href", "#i-" + icon);
      item.dataset.state = icon;
      item.append(svg, words);
      $("counts").append(item);
    }
    $("summary").hidden = !title && !lines.length;
  }

  /* ---------- the strip and the folder ---------- */

  const KINDS = ["passes", "improved", "unchanged", "unchecked", "failed", "working", "waiting"];
  const MAX_SEGMENTS = 120; // more files than this are grouped into one block per result

  // A picture of the list, one segment per file in its order. The words next to it are what a
  // screen reader gets.
  function paintStrip() {
    const strip = $("strip");
    const running = Boolean(job) && job.action === "fix";
    strip.hidden = !(running || (!job && files.length > waiting()));
    if (strip.hidden) return;
    const grouped = files.length > MAX_SEGMENTS;
    let parts = files.map((f) => [kind(f), 1]);
    if (grouped) {
      parts = KINDS.map((k) => [k, parts.filter((p) => p[0] === k).length]).filter((p) => p[1]);
    }
    strip.classList.toggle("grouped", grouped);
    strip.classList.toggle("dense", !grouped && files.length > 40);
    while (strip.children.length > parts.length) strip.lastChild.remove();
    while (strip.children.length < parts.length) strip.append(element("span"));
    parts.forEach(([state, n], i) => {
      strip.children[i].dataset.state = state;
      strip.children[i].style.flexGrow = n;
    });
  }

  // Two parts, so that a long path loses its middle and keeps its last folder. The whole text
  // stays in the page.
  function showPath(box, path) {
    if (box.textContent === path) return;
    const at = Math.max(path.lastIndexOf("/"), path.lastIndexOf("\\"));
    box.textContent = "";
    if (at > 0) box.append(element("span", path.slice(0, at), "lead"));
    box.append(element("span", at > 0 ? path.slice(at) : path, "end"));
    box.classList.remove("full");
  }

  // the button that shows the whole path is there only when some of it is cut off
  function fitPaths() {
    for (const button of document.querySelectorAll(".fullpath")) {
      const box = $(button.getAttribute("aria-controls"));
      const full = box.classList.contains("full");
      const cut = [...box.children].some((part) => part.scrollWidth > part.clientWidth);
      // not while it has the focus, which would be lost
      button.hidden = !full && !cut && button !== document.activeElement;
      button.textContent = full ? "Hide full path" : "Show full path";
      button.setAttribute("aria-expanded", String(full));
    }
  }

  // What cannot be changed any more is said in one line instead of shown as a disabled control.
  function paintOptions() {
    // one language for the whole list
    const ran = files.some((f) => f.state !== "waiting" && f.state !== "working");
    const running = Boolean(job) && job.action !== "look";
    const fixedOutput = running || locked;
    const fixedLang = running || ran;
    $("options").hidden = !files.length;
    $("lang").disabled = Boolean(job) || ran;
    $("lang-option").hidden = fixedLang;
    $("out-option").hidden = fixedOutput;
    $("change").setAttribute("aria-disabled", String(Boolean(job) || locked));
    showPath($("out"), output || "");
    $("saved").hidden = !fixedOutput || !output;
    const saving = Boolean(job) && (job.action === "fix" || job.action === "apply");
    const saved = files.some((f) => f.has_copy);
    $("saved-word").textContent = saving ? "Saving to" : saved ? "Saved in" : "Copies go to";
    $("out-hint").hidden = !locked || Boolean(job);
    showPath($("saved-path"), output || "");
    const picked = $("lang").value ? $("lang").selectedOptions[0].textContent : "";
    $("saved-lang").hidden = !fixedLang || !picked;
    $("saved-lang").textContent = "Language: " + picked;
    document.querySelector(".quietline").hidden = $("saved").hidden && $("saved-lang").hidden;
    fitPaths();
  }

  function primaryAction() {
    if (job) return { label: cancelling ? "Cancelling…" : "Cancel", run: cancel };
    const todo = toFix();
    if (todo) return { label: "Fix " + plural(todo, "PDF", "PDFs"), run: fix };
    if (asking()) return { label: "Answer questions", run: questions };
    return { label: "Open folder", run: () => run("open_folder") };
  }

  function paintBar() {
    const main = primaryAction();
    const primary = $("primary");
    primary.textContent = main.label;
    // stopping is not what the screen is for, so it does not look like the main action
    primary.classList.toggle("primary", !job);
    primary.setAttribute("aria-disabled", String(Boolean(job && cancelling)));

    $("progress").hidden = !job;
    // in a run the strip is the bar; <progress> stays for screen readers
    $("progress").classList.toggle("stripped", Boolean(job) && job.action === "fix");
    if (preparing()) {
      $("progress-text").textContent = job.action === "look" ? "Looking for PDFs" : "Reading your PDFs";
      $("bar").removeAttribute("value"); // how long it takes is not known
    } else if (job) {
      const label = job.action === "review" ? "Preparing questions, " : "";
      $("progress-text").textContent = label + job.done + " of " + job.total;
      $("bar").max = job.total;
      $("bar").value = job.done;
    }
    $("folder").hidden = Boolean(job) || main.label === "Open folder" || !files.some((f) => f.has_copy);
    $("report").hidden = Boolean(job) || !report;

    for (const id of ["add-files", "add-folder", "clear"]) {
      $(id).setAttribute("aria-disabled", String(Boolean(job)));
    }
    paintStrip();
    paintOptions();
    paintSummary();
    $("caveat").hidden = Boolean(job) || !files.some((f) => f.state === "passes");
    $("no-checker").hidden = !noChecker;
  }

  /* ---------- screens ---------- */

  function show(name) {
    for (const id of ["start", "list", "questions"]) $(id).hidden = id !== name;
  }

  const current = () => ["start", "list", "questions"].find((id) => !$(id).hidden);

  function apply(snapshot) {
    if (snapshot.seq < seq) return;
    seq = snapshot.seq;
    files = snapshot.files;
    report = snapshot.report_id;
    job = snapshot.job;
    output = snapshot.output;
    locked = snapshot.output_locked;
    noChecker = snapshot.no_verapdf;
    for (const node of document.querySelectorAll(".missing")) {
      node.textContent = snapshot.missing || "";
      node.hidden = !snapshot.missing;
    }
    if (!files.length) {
      frame = null;
      $("frame").textContent = "";
      $("lang").value = "";
    }
    if (current() !== "questions" || !files.length) {
      const was = current();
      const listed = files.length || job;
      show(listed ? "list" : "start");
      if (was !== current()) {
        if (listed) $("primary").focus();
        else $("choose-files").focus();
      }
    }
    paintList();
    paintBar();
  }

  /* ---------- commands ---------- */

  async function run(command, args) {
    problem("");
    try {
      return await invoke(command, args);
    } catch (error) {
      problem(String(error));
      return undefined;
    }
  }

  // a double click must not open a second dialog behind the first
  let choosing = false;
  async function choose(command) {
    if (job || choosing) return undefined;
    choosing = true;
    try {
      return await run(command);
    } finally {
      choosing = false;
    }
  }

  async function add(command) {
    const added = await choose(command);
    if (added) received(added);
  }

  // the app is at work on something that is not a run yet
  function busy(snapshot) {
    apply(snapshot);
    if (preparing() && snapshot.job.action === "look") announce("Looking for PDFs.");
  }

  function received(added) {
    stopped = false;
    apply(added.snapshot);
    notice(added.notice);
    if (!added.notice) announce(added.said);
    if (!added.snapshot.files.length) problem(added.notice);
  }

  async function remove(id) {
    const at = files.findIndex((f) => f.id === id);
    const snapshot = await run("remove_file", { id: id });
    if (!snapshot) return;
    notice("");
    apply(snapshot);
    const next = files[Math.min(at, files.length - 1)];
    if (next) {
      const button = rows.get(next.id).querySelector(".remove");
      (button.hidden ? $("primary") : button).focus();
    }
  }

  function begin(total, words) {
    stopped = false;
    cancelling = false;
    started = Date.now();
    spoken = started;
    notice("");
    problem("");
    announce(words + " " + plural(total, "PDF", "PDFs") + ".");
  }

  async function fix() {
    begin(toFix(), "Fixing");
    const snapshot = await run("start_fix", { lang: $("lang").value || null });
    if (snapshot) apply(snapshot);
  }

  async function cancel() {
    // the same button started the run: a double click must not stop it again
    if (cancelling || Date.now() - started < 600) return;
    // preparing stops at once; a run takes a moment and ends with "ended"
    const atOnce = preparing();
    if (atOnce) gaveUp = true;
    else cancelling = true;
    paintBar();
    announce("Cancelling.");
    const snapshot = await run("cancel");
    if (atOnce && snapshot) apply(snapshot);
  }

  async function questions() {
    if (frame) {
      enterQuestions();
      return;
    }
    begin(asking(), "Preparing questions for");
    const snapshot = await run("start_review");
    if (snapshot) apply(snapshot);
  }

  function enterQuestions() {
    show("questions");
    $("back").focus();
  }

  function leaveQuestions() {
    show(files.length ? "list" : "start");
    paintBar();
    $("primary").focus();
  }

  /* ---------- messages from the questions page ---------- */

  window.addEventListener("message", async (event) => {
    // only the page this screen opened is listened to
    if (!frame || event.source !== frame.contentWindow || !event.data) return;
    const { type, answers } = event.data;
    if (type === "pdfremedy-ready") {
      const draft = await run("get_draft");
      if (draft && frame) {
        frame.contentWindow.postMessage({ type: "pdfremedy-fill", answers: draft }, "*");
      }
    } else if (type === "pdfremedy-draft") {
      invoke("save_draft", { answers: JSON.stringify(answers) }).catch(() => {});
    } else if (type === "pdfremedy-answers") {
      leaveQuestions();
      begin(asking(), "Applying your answers to");
      gaveUp = false;
      const running = await run("apply_answers", { answers: JSON.stringify(answers) });
      apply(await invoke("snapshot"));
      if (running === false && !gaveUp) notice("There were no answers to apply.");
    }
  });

  /* ---------- events from the app ---------- */

  tauri.event.listen("progress", ({ payload }) => {
    if (payload.seq < seq) return;
    seq = payload.seq;
    job = { action: payload.action, done: payload.done, total: payload.total };
    const at = files.findIndex((f) => f.id === payload.file.id);
    if (at >= 0) {
      files[at] = payload.file;
      paint(rows.get(payload.file.id), payload.file);
    }
    paintBar();
    if (Date.now() - spoken > 5000 && job.done < job.total) {
      spoken = Date.now();
      announce(job.done + " of " + job.total + " done.");
    }
  });

  tauri.event.listen("ended", ({ payload }) => {
    cancelling = false;
    stopped = payload.outcome === "cancelled";
    if (payload.action === "fix") {
      // the questions page belongs to the results before this run
      frame = null;
      $("frame").textContent = "";
    }
    apply(payload.snapshot);
    if (payload.outcome === "error") {
      problem(payload.message, payload.detail);
    } else if (payload.page) {
      frame = element("iframe");
      frame.setAttribute("sandbox", "allow-scripts");
      frame.title = "Questions about your documents";
      frame.src = payload.page;
      $("frame").textContent = "";
      $("frame").append(frame);
      enterQuestions();
    } else {
      announce("Finished. " + spokenSummary());
    }
  });

  tauri.event.listen("busy", ({ payload }) => busy(payload));

  tauri.event.listen("added", ({ payload }) => {
    if (payload) received(payload);
  });

  tauri.event.listen("drag", ({ payload }) => {
    $("dropping").hidden = !payload.over || Boolean(job) || current() === "questions";
  });

  /* ---------- buttons ---------- */

  $("choose-files").addEventListener("click", () => add("choose_files"));
  $("start-folder").addEventListener("click", () => add("choose_folder"));
  $("add-files").addEventListener("click", () => add("choose_files"));
  $("add-folder").addEventListener("click", () => add("choose_folder"));
  $("clear").addEventListener("click", async () => {
    if (job) return;
    const snapshot = await run("clear_list");
    // files are still listed when the person chose to keep their answers
    if (!snapshot || snapshot.files.length) return;
    stopped = false;
    notice("");
    apply(snapshot);
  });
  $("change").addEventListener("click", async () => {
    if (locked) return;
    const snapshot = await choose("choose_output");
    if (snapshot) apply(snapshot);
  });
  $("primary").addEventListener("click", () => primaryAction().run());
  $("folder").addEventListener("click", () => run("open_folder"));
  $("report").addEventListener("click", () => run("open_report", { id: report }));
  $("back").addEventListener("click", leaveQuestions);
  for (const button of document.querySelectorAll(".fullpath")) {
    button.addEventListener("click", () => {
      $(button.getAttribute("aria-controls")).classList.toggle("full");
      fitPaths();
    });
  }
  new ResizeObserver(fitPaths).observe($("options"));
  document.fonts.ready.then(fitPaths);

  run("snapshot").then((snapshot) => snapshot && apply(snapshot));
})();

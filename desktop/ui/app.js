"use strict";
(function () {
  const tauri = window.__TAURI__;
  const invoke = tauri.core.invoke;
  const $ = (id) => document.getElementById(id);

  let files = [];
  let report = null; // the id of a file in the latest report
  let job = null; // {action, done, total}
  let output = null;
  let locked = false;
  let noChecker = false;
  let seq = 0;
  let stopped = false; // the last run was cancelled
  let cancelling = false;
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

  /* ---------- words for a file ---------- */

  function stateText(file) {
    const failing = file.failed_after;
    switch (file.state) {
      case "waiting":
        return "Not checked";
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
        return "Could not be processed: " + (file.error || "unknown reason");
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
    if (file.state === "failed") {
      box.append(element("p", file.error || "Unknown reason."));
      if (!file.has_copy) box.append(element("p", "No copy was written."));
    }
    if (file.fixed.length) box.append(list("Fixed", file.fixed));
    else if (file.state !== "failed") box.append(element("p", "Nothing was changed."));
    if (file.left.length) box.append(list("Left to do", file.left));
    if (file.needs_answers) {
      box.append(element("p", "This file has questions that only a person can answer."));
    }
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
    if (file.has_copy) buttons.append(action("Open corrected PDF", "open_copy", file.id));
    if (file.has_report) buttons.append(action("Open report", "open_report", file.id));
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
    row.querySelector("use").setAttribute("href", "#i-" + (file.state === "improved" && file.failed_after === null ? "unchecked" : file.state));
    row.querySelector(".name").textContent = file.name;
    const folder = row.querySelector(".folder");
    folder.textContent = file.folder ? "In " + file.folder : "";
    folder.hidden = !file.folder;
    row.querySelector(".state").textContent = stateText(file);

    const more = row.querySelector(".more");
    const done = file.state !== "waiting" && file.state !== "working";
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

  function summaryText() {
    if (job) return "";
    const count = (state) => files.filter((f) => f.state === state).length;
    const unchecked = count("unchecked");
    if (files.length === waiting()) {
      return plural(files.length, "PDF", "PDFs") + " ready to fix.";
    }
    const parts = [];
    const add = (n, one, many) => {
      if (n) parts.push(n + " " + (n === 1 ? one : many) + ".");
    };
    add(count("passes"), "passes the automatic checks", "pass the automatic checks");
    add(count("improved"), "improved but still fails some checks", "improved but still fail some checks");
    add(count("unchanged"), "had nothing to change automatically", "had nothing to change automatically");
    add(count("failed"), "could not be processed", "could not be processed");
    add(unchecked + waiting(), "not checked", "not checked");
    add(asking(), "has questions for you", "have questions for you");
    return (stopped ? "Cancelled. " : "") + parts.join(" ");
  }

  function primaryAction() {
    if (job) return { label: cancelling ? "Cancelling…" : "Cancel", run: cancel };
    const todo = waiting();
    if (todo) return { label: "Fix " + plural(todo, "PDF", "PDFs"), run: fix };
    if (asking()) return { label: "Answer questions", run: questions };
    return { label: "Open folder", run: () => run("open_folder") };
  }

  function paintBar() {
    const main = primaryAction();
    const primary = $("primary");
    primary.textContent = main.label;
    primary.setAttribute("aria-disabled", String(Boolean(job && cancelling)));

    $("progress").hidden = !job;
    if (job) {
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
    $("lang").disabled = Boolean(job) || locked;
    $("change").setAttribute("aria-disabled", String(Boolean(job) || locked));
    $("out").textContent = output || "";
    $("out-hint").hidden = !locked || Boolean(job);

    const summary = summaryText();
    $("summary").textContent = summary;
    $("summary").hidden = !summary;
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
    if (!files.length) {
      frame = null;
      $("frame").textContent = "";
      $("lang").value = "";
    }
    if (current() !== "questions" || !files.length) {
      const was = current();
      show(files.length ? "list" : "start");
      if (was !== current()) {
        if (files.length) $("primary").focus();
        else $("drop").focus();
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

  async function add(command) {
    if (job) return;
    const added = await run(command);
    if (added) received(added);
  }

  function received(added) {
    stopped = false;
    apply(added.snapshot);
    notice(added.notice);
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
    begin(waiting(), "Fixing");
    const snapshot = await run("start_fix", { lang: $("lang").value || null });
    if (snapshot) apply(snapshot);
  }

  function cancel() {
    // the same button started the run: a double click must not stop it again
    if (cancelling || Date.now() - started < 600) return;
    cancelling = true;
    paintBar();
    announce("Cancelling.");
    run("cancel");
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
      const running = await run("apply_answers", { answers: JSON.stringify(answers) });
      if (running === true) apply(await invoke("snapshot"));
      else if (running === false) notice("There were no answers to apply.");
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
      announce(payload.action === "fix" ? "Finished. " + summaryText() : summaryText());
    }
  });

  tauri.event.listen("added", ({ payload }) => {
    if (payload) received(payload);
  });

  tauri.event.listen("drag", ({ payload }) => {
    $("dropping").hidden = !payload.over || Boolean(job) || current() === "questions";
  });

  /* ---------- buttons ---------- */

  $("drop").addEventListener("click", () => add("choose_files"));
  $("start-folder").addEventListener("click", () => add("choose_folder"));
  $("add-files").addEventListener("click", () => add("choose_files"));
  $("add-folder").addEventListener("click", () => add("choose_folder"));
  $("clear").addEventListener("click", async () => {
    if (job) return;
    const snapshot = await run("clear_list");
    if (!snapshot) return;
    stopped = false;
    notice("");
    apply(snapshot);
  });
  $("change").addEventListener("click", async () => {
    if (job || locked) return;
    const snapshot = await run("choose_output");
    if (snapshot) apply(snapshot);
  });
  $("primary").addEventListener("click", () => primaryAction().run());
  $("folder").addEventListener("click", () => run("open_folder"));
  $("report").addEventListener("click", () => run("open_report", { id: report }));
  $("back").addEventListener("click", leaveQuestions);

  run("snapshot").then((snapshot) => snapshot && apply(snapshot));
})();

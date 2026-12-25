// Stands in for the Rust side so that the screen opens in an ordinary browser. Only
// screenshots.py loads it; it is not part of the app.
(function () {
  const listeners = {};
  let seq = 1;
  const file = (id, name, folder, state, more) =>
    Object.assign(
      {
        id: String(id), name, folder, state, error: null, changed: false, failed_before: null,
        failed_after: null, fixed: [], left: [], needs_answers: false, has_copy: false,
        retry: false,
      },
      more
    );
  const names = [
    ["Course syllabus spring 2027.pdf", ""],
    ["Enrolment form.pdf", ""],
    ["Minutes of the accessibility committee, third quarter, approved version with annexes.pdf", "minutes/2026"],
    ["scan_0042.pdf", "scans"],
    ["Budget.pdf", "finance"],
    ["Parking map.pdf", ""],
  ];
  const waiting = () => names.map(([n, f], i) => file(i + 1, n, f, "waiting"));
  const fixed = ["Set the document language to 'en' (detected).", "Page 1, page 2: Added descriptions to links."];
  const done = { changed: true, has_copy: true, fixed, failed_before: 5 };
  const results = () => [
    file(1, ...names[0], "passes", { ...done, failed_after: 0 }),
    file(2, ...names[1], "improved", {
      ...done, failed_after: 2, needs_answers: true,
      left: ["A table has rows with different numbers of columns. Correct the table in the original or in a PDF tag editor.", "Page 2: a picture has no description."],
    }),
    file(3, ...names[2], "improved", { ...done, failed_after: 1, left: ["A font is not embedded."] }),
    file(4, ...names[3], "unchanged", {
      has_copy: true, failed_before: 4, failed_after: 4,
      left: ["The document has no tags and its reading order could not be proven."],
    }),
    file(5, ...names[4], "failed", { error: "The file is password-protected." }),
    file(6, ...names[5], "unchecked", { changed: true, has_copy: true, fixed }),
  ];
  const state = { files: [], job: null, output: "/home/maria/Documents/Accessible copies" };
  const snapshot = () => ({
    seq: seq++,
    report_id: state.files.some((f) => !["waiting", "working"].includes(f.state)) ? "1" : null,
    files: state.files,
    output: state.files.length ? state.output : null,
    output_locked: state.files.some((f) => !["waiting", "working"].includes(f.state)),
    job: state.job,
    no_verapdf: false,
    missing: null,
  });
  const emit = (name, payload) => (listeners[name] || []).forEach((cb) => cb({ payload }));
  const commands = {
    snapshot,
    async choose_files() {
      window.__fake.dialogs += 1;
      await new Promise((done) => setTimeout(done, 100)); // the person is choosing
      state.files = waiting();
      return { said: "Added 6 PDFs.", notice: "", snapshot: snapshot() };
    },
    clear_list() {
      state.files = [];
      return snapshot();
    },
    start_fix() {
      state.job = { action: "fix", done: 0, total: state.files.length };
      return snapshot();
    },
    get_draft: () => null,
    save_draft: () => null,
  };
  window.__TAURI__ = {
    core: { invoke: async (command, args) => (commands[command] || snapshot)(args) },
    event: { listen: async (name, cb) => (listeners[name] = listeners[name] || []).push(cb) },
  };
  window.__fake = {
    dialogs: 0,
    longPath() {
      state.output =
        "/home/maria/Documents/Department of Student Services/Accessibility office/Spring term 2027/Accessible copies";
    },
    // "count" files of every result, or all waiting, as a long list
    many(count, finished) {
      const all = finished ? results() : waiting();
      state.files = Array.from({ length: count }, (_, i) => {
        const like = all[finished ? i % all.length : 0];
        return { ...like, id: String(i + 1), name: "Handout " + (i + 1) + ".pdf", folder: "", needs_answers: like.needs_answers };
      });
      state.job = null;
      emit("ended", { action: "fix", outcome: "done", message: null, detail: null, page: null, snapshot: snapshot() });
    },
    looking() {
      state.files = [];
      state.job = { action: "look", done: 0, total: 0 };
      emit("busy", snapshot());
    },
    progress() {
      const all = results();
      state.files = [all[0], all[1], file(3, ...names[2], "working"), ...waiting().slice(3)];
      state.job = { action: "fix", done: 2, total: 6 };
      state.files.forEach((f) => emit("progress", { seq: seq++, action: "fix", done: 2, total: 6, file: f }));
    },
    end(outcome, extra) {
      state.job = null;
      state.files = outcome === "done" ? results() : [results()[0], ...waiting().slice(1)];
      emit("ended", { action: "fix", outcome, message: null, detail: null, page: null, snapshot: snapshot(), ...extra });
    },
    questions(page) {
      emit("ended", { action: "review", outcome: "done", message: null, detail: null, page, snapshot: snapshot() });
    },
  };
})();

"use strict";
(function () {
  const questions = Array.from(document.querySelectorAll("fieldset.question"));
  const status = document.getElementById("status");
  const count = document.getElementById("count");
  const storeKey = "pdfremedy-answers-" + document.body.dataset.key;
  let timer = 0;
  let announced = "";

  function say(text) {
    status.textContent = text;
  }

  // one line of text: no control characters, no leading or trailing space
  function oneLine(text) {
    return text.replace(/[\u0000-\u001f\u007f-\u009f]+/g, " ").trim();
  }

  function langValue(q) {
    const select = q.querySelector("select");
    const other = q.querySelector("input[type=text]");
    const box = q.querySelector(".other");
    const error = q.querySelector(".error");
    box.hidden = select.value !== "other";
    let value = select.value;
    let bad = false;
    if (value === "other") {
      value = other.value.trim();
      const pattern = new RegExp("^(?:" + other.dataset.pattern + ")$", "i");
      bad = value !== "" && (value.length > 100 || !pattern.test(value));
    }
    error.hidden = !bad;
    other.setAttribute("aria-invalid", bad ? "true" : "false");
    return bad ? "" : value;
  }

  // What the person answered in one fieldset: null if nothing.
  function answerOf(q) {
    if (q.dataset.type === "title") {
      const title = oneLine(q.querySelector("input").value);
      return title ? { title: title } : null;
    }
    if (q.dataset.type === "lang") {
      const lang = langValue(q);
      return lang ? { lang: lang } : null;
    }
    const decorative = q.querySelector("input[type=checkbox]").checked;
    const text = q.querySelector("textarea");
    text.disabled = decorative;
    if (decorative) return { decorative: true };
    const alt = oneLine(text.value);
    return alt ? { alt: alt } : null;
  }

  function build() {
    const files = new Map();
    for (const q of questions) {
      const answer = answerOf(q);
      if (!answer) continue;
      const section = q.closest("section.file");
      const sha = section.dataset.sha;
      if (!files.has(sha)) files.set(sha, { sha256: sha, name: section.dataset.name });
      const file = files.get(sha);
      if (q.dataset.type === "figure") {
        file.figures = file.figures || [];
        for (const id of q.dataset.ids.split(" ")) {
          file.figures.push(Object.assign({ id: id }, answer));
        }
      } else {
        Object.assign(file, answer);
      }
    }
    return { schema_version: 1, files: Array.from(files.values()) };
  }

  function progress() {
    let done = 0;
    for (const q of questions) {
      const answered = answerOf(q) !== null;
      q.classList.toggle("done", answered);
      if (answered) done += 1;
    }
    const text = done + " of " + questions.length + " answered";
    count.textContent = text;
    return text;
  }

  function saveDraft() {
    try {
      localStorage.setItem(storeKey, JSON.stringify(build()));
      return true;
    } catch (e) {
      return false;
    }
  }

  function changed() {
    const text = progress();
    clearTimeout(timer);
    timer = setTimeout(function () {
      const kept = saveDraft();
      const note = kept
        ? "Draft kept in this browser."
        : "This browser cannot keep a draft. Press Save answers before you close the page.";
      if (text + note !== announced) {
        announced = text + note;
        say(text + ". " + note);
      }
    }, 800);
  }

  // Put answers (a draft or a loaded file) into the page. Returns [used, not found].
  function fill(data) {
    const used = new Set();
    let missed = 0;
    const byFile = new Map();
    for (const section of document.querySelectorAll("section.file")) {
      byFile.set(section.dataset.sha, section);
    }
    for (const file of data.files) {
      const section = byFile.get(file.sha256);
      const parts = [];
      if (typeof file.title === "string") parts.push(["title", file.title]);
      if (typeof file.lang === "string") parts.push(["lang", file.lang]);
      for (const figure of Array.isArray(file.figures) ? file.figures : []) {
        if (figure && typeof figure.id === "string") parts.push(["figure", figure]);
      }
      for (const [type, value] of parts) {
        const q = section && find(section, type, value);
        if (!q) {
          missed += 1;
          continue;
        }
        used.add(q);
        if (type === "title") {
          q.querySelector("input").value = value;
        } else if (type === "lang") {
          setLang(q, value);
        } else {
          q.querySelector("input[type=checkbox]").checked = value.decorative === true;
          if (typeof value.alt === "string") q.querySelector("textarea").value = value.alt;
        }
      }
    }
    return [used.size, missed];
  }

  function find(section, type, value) {
    for (const q of section.querySelectorAll("fieldset.question")) {
      if (q.dataset.type !== type) continue;
      if (type !== "figure" || q.dataset.ids.split(" ").includes(value.id)) return q;
    }
    return null;
  }

  function setLang(q, lang) {
    const select = q.querySelector("select");
    const known = Array.from(select.options).some(function (o) {
      return o.value === lang && lang !== "other";
    });
    select.value = known ? lang : "other";
    q.querySelector("input[type=text]").value = known ? "" : lang;
  }

  function parse(text) {
    const data = JSON.parse(text);
    if (!data || data.schema_version !== 1 || !Array.isArray(data.files)) {
      throw new Error("not an answers file");
    }
    data.files = data.files.filter(function (f) {
      return f && typeof f === "object";
    });
    return data;
  }

  document.addEventListener("input", function (e) {
    if (e.target.id !== "load") changed();
  });
  document.addEventListener("change", function (e) {
    if (e.target.id !== "load") changed();
  });

  for (const button of document.querySelectorAll("button.use")) {
    button.addEventListener("click", function () {
      const input = button.closest("fieldset").querySelector("input");
      input.value = button.dataset.title;
      input.focus();
      changed();
    });
  }

  document.getElementById("save").addEventListener("click", function () {
    const data = build();
    const blob = new Blob([JSON.stringify(data, null, 2) + "\n"], { type: "application/json" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = "answers.json";
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(function () {
      URL.revokeObjectURL(link.href);
    }, 1000);
    clearTimeout(timer);
    saveDraft();
    say(progress() + ". Saved answers.json. Look for it in your Downloads folder.");
  });

  document.getElementById("load").addEventListener("change", function (e) {
    const file = e.target.files[0];
    if (!file) return;
    const reader = new FileReader();
    reader.onload = function () {
      let result;
      try {
        if (file.size > 5 * 1024 * 1024) throw new Error("too large");
        result = fill(parse(String(reader.result)));
      } catch (err) {
        say("That file could not be read. Choose an answers.json saved from this page.");
        return;
      }
      progress();
      saveDraft();
      const [used, missed] = result;
      say(
        "Loaded the answers to " + used + " question(s)." +
          (missed ? " " + missed + " answer(s) are for questions that are not on this page." : "")
      );
    };
    reader.readAsText(file);
    e.target.value = "";
  });

  try {
    const draft = localStorage.getItem(storeKey);
    if (draft) {
      const [used] = fill(parse(draft));
      if (used) say("Your draft was restored.");
    }
  } catch (e) {
    // no storage, or a damaged draft: start from the page as it is
  }
  progress();
})();

"use strict";
(function () {
  const questions = Array.from(document.querySelectorAll("fieldset.question"));
  const status = document.getElementById("status");
  const count = document.getElementById("count");
  const next = document.getElementById("next");
  const storeKey = "pdfremedy-answers-" + document.body.dataset.key;
  // Inside the desktop app the page is in a sandboxed frame: no downloads and no storage. The
  // answers and the draft go to the window around it.
  const embedded = "embedded" in document.body.dataset;
  let timer = 0;
  let announced = "";
  let place = -1; // the question the person was last at
  const samePicture = new Map(); // key of a picture -> the questions that show it
  for (const q of questions) {
    const key = q.dataset.same;
    if (!key) continue;
    if (!samePicture.has(key)) samePicture.set(key, []);
    samePicture.get(key).push(q);
  }

  function say(text) {
    status.textContent = text;
  }

  const LIMITS = { title: 200, figure: 2000, field: 300 };

  // one line of text: no control characters or lone surrogates, no space at the ends
  function oneLine(text) {
    return text
      .replace(/\p{Surrogate}/gu, "")
      .replace(/[\u0000-\u001f\u007f-\u009f]+/g, " ")
      .trim();
  }

  // true for text with nothing a person could read in it
  function blank(text) {
    return text.replace(/[\s\p{Cc}\p{Cf}\p{Co}\p{Cn}\p{Z}]/gu, "") === "";
  }

  function textField(q) {
    return q.querySelector(q.dataset.type === "figure" ? "textarea" : "input[type=text]");
  }

  // The language chosen ("" if none) and whether what was typed is not a language code.
  function langOf(q) {
    const select = q.querySelector("select");
    const other = textField(q);
    if (select.value !== "other") return { value: select.value, bad: false };
    const value = other.value.trim();
    const pattern = new RegExp("^(?:" + other.dataset.pattern + ")$", "i");
    const bad = value !== "" && (value.length > 100 || !pattern.test(value));
    return { value: bad ? "" : value, bad: bad };
  }

  function itemsOf(q) {
    return Array.from(q.querySelectorAll("ol.order > li"));
  }

  function orderOf(q) {
    return itemsOf(q).map(function (li) {
      return Number(li.dataset.n);
    });
  }

  // True when "order" holds each block number of the question once.
  function fits(q, order) {
    if (!Array.isArray(order) || order.length !== itemsOf(q).length) return false;
    const sorted = order.slice().sort((a, b) => a - b);
    return sorted.every((n, i) => n === i + 1);
  }

  // Write the positions into the list and onto the picture.
  function number(q) {
    itemsOf(q).forEach(function (li, i) {
      const at = String(i + 1);
      li.querySelector(".pos").textContent = at + ".";
      const text = li.querySelector(".moves").dataset.name;
      const name = ", block " + at + ": " + text;
      li.querySelector(".up").setAttribute("aria-label", "Move up" + name);
      li.querySelector(".down").setAttribute("aria-label", "Move down" + name);
      const field = li.querySelector("input.to");
      if (field) {
        field.setAttribute("aria-label", "Move to position" + name);
        li.querySelector(".go").setAttribute("aria-label", "Move block " + at + ": " + text);
      }
      for (const label of q.querySelectorAll('g.badge[data-n="' + li.dataset.n + '"] text')) {
        label.textContent = String(i + 1);
      }
      li.querySelector(".up").setAttribute("aria-disabled", String(i === 0));
      const last = i === itemsOf(q).length - 1;
      li.querySelector(".down").setAttribute("aria-disabled", String(last));
    });
  }

  function arrange(q, order) {
    const list = q.querySelector("ol.order");
    for (const n of order) list.appendChild(list.querySelector(':scope > li[data-n="' + n + '"]'));
    number(q);
  }

  // Move one block to the position "to" (from 0), keep the focus on it and say where it is.
  function move(q, li, to, focus) {
    const items = itemsOf(q);
    const from = items.indexOf(li);
    const target = Math.max(0, Math.min(items.length - 1, to));
    if (target === from) {
      focus.focus();
      say("The block is already at position " + (from + 1) + " of " + items.length + ".");
      return;
    }
    // the others move around this one, so it stays in the page and keeps the focus
    const list = li.parentNode;
    const others = items.filter((x) => x !== li);
    others.slice(0, target).forEach((x) => list.insertBefore(x, li));
    others.slice(target).forEach((x) => list.appendChild(x));
    const tick = q.querySelector("input.confirm");
    const was = tick.checked;
    tick.checked = false; // the confirmation was about the order before
    number(q);
    focus.focus();
    focus.scrollIntoView({ block: "nearest" });
    clearTimeout(timer);
    progress();
    saveDraft();
    say(
      "Block moved to position " + (target + 1) + " of " + items.length + "." +
        (was ? " Tick the box again when the order is right." : "")
    );
  }

  function point(q, n) {
    for (const shape of q.querySelectorAll("svg [data-n]")) {
      shape.classList.toggle("current", shape.dataset.n === n);
    }
  }

  // Enlarge the picture of a question and bring its outline into view.
  for (const button of document.querySelectorAll("button.zoom")) {
    button.addEventListener("click", function () {
      const sheet = button.closest("fieldset").querySelector(".sheet");
      const big = sheet.classList.toggle("zoomed");
      button.setAttribute("aria-pressed", String(big));
      const mark = sheet.querySelector("rect.mark");
      if (big && mark) mark.scrollIntoView({ block: "nearest", inline: "center" });
    });
  }

  for (const q of questions.filter((x) => x.dataset.type === "order")) {
    number(q);
    q.addEventListener("click", function (e) {
      const button = e.target.closest("button");
      if (!button) return;
      const li = button.closest("li");
      if (!li) return; // the picture's own button
      const at = itemsOf(q).indexOf(li);
      if (button.classList.contains("up")) move(q, li, at - 1, button);
      if (button.classList.contains("down")) move(q, li, at + 1, button);
      if (button.classList.contains("go")) jump(q, li);
    });
    q.addEventListener("keydown", function (e) {
      if (e.key !== "Enter" || !e.target.classList.contains("to")) return;
      e.preventDefault();
      jump(q, e.target.closest("li"));
    });
    q.addEventListener("focusin", function (e) {
      const li = e.target.closest("li");
      point(q, li ? li.dataset.n : "");
    });
  }

  function jump(q, li) {
    const field = li.querySelector("input.to");
    const value = Number(field.value);
    if (!Number.isInteger(value) || value < 1 || value > itemsOf(q).length) {
      field.focus();
      say("Type a position from 1 to " + itemsOf(q).length + ".");
      return;
    }
    field.value = "";
    move(q, li, value - 1, field);
  }

  // "I do not know" where the page came with an earlier answer: that answer is taken back.
  function takenBack(q) {
    if (q.dataset.type !== "place") return false;
    const radio = chosen(q);
    return radio !== null && radio.value === "" && q.querySelector("input[checked]") !== null;
  }

  // The radio button chosen for where a field is read; "I do not know" has no value.
  function chosen(q) {
    return q.querySelector("input[type=radio]:checked");
  }

  // What the person answered in one fieldset: {answer}, {bad: field} or {}.
  function read(q) {
    if (q.dataset.type === "place") {
      const radio = chosen(q);
      return radio && radio.value !== "" ? { answer: { after: radio.value } } : {};
    }
    if (q.dataset.type === "order") {
      if (!q.querySelector("input.confirm").checked) return {};
      return {
        answer: { page: Number(q.dataset.page), id: q.dataset.id, order: orderOf(q) },
      };
    }
    if (q.dataset.type === "lang") {
      const lang = langOf(q);
      if (lang.bad) return { bad: textField(q) };
      return lang.value ? { answer: { lang: lang.value } } : {};
    }
    if (q.dataset.type === "figure" && q.querySelector("input[type=checkbox]").checked) {
      return { answer: { decorative: true } };
    }
    const value = oneLine(textField(q).value);
    if (blank(value)) return {};
    if (Array.from(value).length > LIMITS[q.dataset.type]) return { bad: textField(q) };
    if (q.dataset.type === "field") return { answer: { name: value } };
    return { answer: q.dataset.type === "title" ? { title: value } : { alt: value } };
  }

  // Show what the fieldset's state means: hidden parts, disabled field, error message.
  function refresh(q) {
    if (q.dataset.type === "order" || q.dataset.type === "place") return read(q);
    if (q.dataset.type === "lang") {
      q.querySelector(".other").hidden = q.querySelector("select").value !== "other";
    }
    if (q.dataset.type === "figure") {
      textField(q).disabled = q.querySelector("input[type=checkbox]").checked;
    }
    const result = read(q);
    q.querySelector(".error").hidden = !result.bad;
    textField(q).setAttribute("aria-invalid", result.bad ? "true" : "false");
    const everywhere = q.querySelector("button.everywhere");
    if (everywhere) everywhere.setAttribute("aria-disabled", String(!result.answer));
    return result;
  }

  function build() {
    const files = new Map();
    for (const q of questions) {
      const answer = takenBack(q) ? { after: null } : read(q).answer;
      if (!answer) continue;
      const section = q.closest("section.file");
      const sha = section.dataset.sha;
      if (!files.has(sha)) files.set(sha, { sha256: sha, name: section.dataset.name });
      const file = files.get(sha);
      if (q.dataset.type === "order") {
        file.orders = file.orders || [];
        file.orders.push(answer);
      } else if (q.dataset.type === "field") {
        file.fields = file.fields || [];
        file.fields.push({ id: q.dataset.id, name: answer.name });
      } else if (q.dataset.type === "place") {
        file.places = file.places || [];
        file.places.push({ id: q.dataset.id, after: answer.after });
      } else if (q.dataset.type === "figure") {
        file.figures = file.figures || [];
        file.figures.push(Object.assign({ ids: q.dataset.ids.split(" ") }, answer));
      } else {
        Object.assign(file, answer);
      }
    }
    return { schema_version: 1, files: Array.from(files.values()) };
  }

  // The lines of a group that its button may mark: those without a description.
  function free(group) {
    return Array.from(group.querySelectorAll("fieldset.question")).filter(function (q) {
      return blank(textField(q).value);
    });
  }

  function marked(q) {
    return q.querySelector("input[type=checkbox]").checked;
  }

  function progress() {
    for (const group of document.querySelectorAll("fieldset.lines")) {
      const lines = free(group);
      const all = lines.length > 0 && lines.every(marked);
      group.querySelector(".all-lines").setAttribute("aria-pressed", String(all));
    }
    let done = 0;
    for (const q of questions) {
      const answered = Boolean(refresh(q).answer);
      q.classList.toggle("done", answered);
      if (answered) done += 1;
    }
    const text = done + " of " + questions.length + " answered";
    count.textContent = text;
    if (next) next.setAttribute("aria-disabled", String(done === questions.length));
    return text;
  }

  // A draft holds every field, empty and unchecked ones too.
  function keyOf(q) {
    const which = q.dataset.ids || q.dataset.id || "";
    return [q.closest("section.file").dataset.sha, q.dataset.type, which].join("|");
  }

  function fieldsOf(q) {
    return Array.from(q.querySelectorAll("input, textarea, select"));
  }

  function ticked(field) {
    return field.type === "checkbox" || field.type === "radio";
  }

  function tell(type) {
    window.parent.postMessage({ type: type, answers: build() }, "*");
  }

  function saveDraft() {
    if (embedded) {
      tell("pdfremedy-draft");
      return true;
    }
    const draft = {};
    for (const q of questions) {
      if (q.dataset.type === "order") {
        const tick = q.querySelector("input.confirm").checked;
        draft[keyOf(q)] = { order: orderOf(q), confirmed: tick };
        continue;
      }
      draft[keyOf(q)] = fieldsOf(q).map(function (field) {
        return ticked(field) ? field.checked : field.value;
      });
    }
    try {
      localStorage.setItem(storeKey, JSON.stringify(draft));
      return true;
    } catch (e) {
      return false;
    }
  }

  function restoreDraft() {
    if (embedded) return false;
    const draft = JSON.parse(localStorage.getItem(storeKey) || "null");
    if (!draft) return false;
    for (const q of questions) {
      const values = draft[keyOf(q)];
      if (q.dataset.type === "order") {
        if (values && fits(q, values.order)) {
          arrange(q, values.order);
          q.querySelector("input.confirm").checked = values.confirmed === true;
        }
        continue;
      }
      if (!Array.isArray(values)) continue;
      fieldsOf(q).forEach(function (field, i) {
        if (ticked(field)) field.checked = values[i] === true;
        else if (typeof values[i] === "string") field.value = values[i];
      });
    }
    return true;
  }

  function changed() {
    const text = progress();
    const kept = saveDraft(); // at once: the page can be closed at any moment
    clearTimeout(timer);
    timer = setTimeout(function () {
      const note = kept
        ? embedded ? "Draft kept." : "Draft kept in this browser."
        : "This browser cannot keep a draft. Press Save answers before you close the page.";
      if (text + note !== announced) {
        announced = text + note;
        say(text + ". " + note);
      }
    }, 800);
  }

  // Put the answers of a loaded file into the page. Returns [used, not found].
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
        if (figure && Array.isArray(figure.ids)) parts.push(["figure", figure]);
      }
      for (const order of Array.isArray(file.orders) ? file.orders : []) {
        if (order && typeof order === "object") parts.push(["order", order]);
      }
      for (const field of Array.isArray(file.fields) ? file.fields : []) {
        if (field && typeof field.name === "string") parts.push(["field", field]);
      }
      for (const at of Array.isArray(file.places) ? file.places : []) {
        if (at && /^\d+-[0-9a-f]{8}$/.test(at.after)) parts.push(["place", at]);
      }
      for (const [type, value] of parts) {
        const found = section ? find(section, type, value) : [];
        if (!found.length) missed += 1;
        for (const q of found) {
          used.add(q);
          if (type === "title") {
            textField(q).value = value;
          } else if (type === "lang") {
            setLang(q, value);
          } else if (type === "field") {
            textField(q).value = value.name;
          } else if (type === "place") {
            choice(q, value.after).checked = true;
          } else if (type === "order") {
            arrange(q, value.order);
            q.querySelector("input.confirm").checked = true; // a saved answer was confirmed
          } else {
            q.querySelector("input[type=checkbox]").checked = value.decorative === true;
            textField(q).value = typeof value.alt === "string" ? value.alt : "";
          }
        }
      }
    }
    return [used.size, missed];
  }

  function choice(q, after) {
    return q.querySelector('input[type=radio][value="' + after + '"]');
  }

  function find(section, type, value) {
    return Array.from(section.querySelectorAll("fieldset.question")).filter(function (q) {
      if (q.dataset.type !== type) return false;
      if (type === "order") return q.dataset.id === value.id && fits(q, value.order);
      if (type === "field") return q.dataset.id === value.id;
      if (type === "place") return q.dataset.id === value.id && choice(q, value.after) !== null;
      if (type !== "figure") return true;
      return q.dataset.ids.split(" ").some(function (id) {
        return value.ids.includes(id);
      });
    });
  }

  function setLang(q, lang) {
    const select = q.querySelector("select");
    const known = Array.from(select.options).some(function (o) {
      return o.value === lang && lang !== "other";
    });
    select.value = known ? lang : "other";
    textField(q).value = known ? "" : lang;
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

  // typing a position to move to is not an answer yet
  function isAnswer(field) {
    return field.id !== "load" && !field.classList.contains("to");
  }

  document.addEventListener("input", function (e) {
    if (isAnswer(e.target)) changed();
  });
  document.addEventListener("change", function (e) {
    if (isAnswer(e.target)) changed();
  });

  // Mark every line of a group as decoration, or take the marks away again. A line the person
  // described is left as it is.
  for (const button of document.querySelectorAll("button.all-lines")) {
    button.addEventListener("click", function () {
      const group = button.closest("fieldset.lines");
      const lines = free(group);
      const on = button.getAttribute("aria-pressed") !== "true";
      for (const q of lines) q.querySelector("input[type=checkbox]").checked = on;
      clearTimeout(timer);
      const text = progress();
      saveDraft();
      const kept = group.querySelectorAll("fieldset.question").length - lines.length;
      const what = on ? "marked as decoration" : "no longer marked";
      say(
        lines.length + " " + what + "." +
          (kept ? " " + kept + " with a description left as before." : "") +
          " " + text + "."
      );
    });
  }

  for (const button of document.querySelectorAll("button.use")) {
    button.addEventListener("click", function () {
      const input = button.closest("fieldset").querySelector("input");
      input.value = button.dataset.title;
      input.focus();
      changed();
    });
  }

  // Put the words of a picture into its description, when the person asks for it.
  for (const button of document.querySelectorAll("button.take")) {
    button.addEventListener("click", function () {
      const q = button.closest("fieldset.question");
      q.querySelector("input[type=checkbox]").checked = false;
      textField(q).value = button.dataset.text;
      changed();
      textField(q).focus();
    });
  }

  // Copy the answer of a picture to the same picture in the other files, only where the
  // person has not answered.
  for (const button of document.querySelectorAll("button.everywhere")) {
    button.addEventListener("click", function () {
      const q = button.closest("fieldset.question");
      const answer = read(q).answer;
      if (!answer) {
        say("Answer this picture first.");
        return;
      }
      const section = q.closest("section.file");
      let filled = 0;
      let left = 0;
      for (const other of samePicture.get(q.dataset.same)) {
        if (other.closest("section.file") === section) continue;
        if (marked(other) || !blank(textField(other).value)) {
          left += 1;
          continue;
        }
        other.querySelector("input[type=checkbox]").checked = answer.decorative === true;
        textField(other).value = answer.alt || "";
        filled += 1;
      }
      clearTimeout(timer);
      const text = progress();
      saveDraft();
      say(
        "Filled " + filled + (filled === 1 ? " picture" : " pictures") + " in other files." +
          (left ? " Left " + left + " that already had an answer." : "") +
          " " + text + "."
      );
    });
  }

  // The control that answers a question.
  function answerField(q) {
    if (q.dataset.type === "order") return q.querySelector("input.confirm");
    if (q.dataset.type === "place") return chosen(q) || q.querySelector("input[type=radio]");
    if (q.dataset.type !== "lang") return textField(q);
    const select = q.querySelector("select");
    return select.value === "other" ? textField(q) : select;
  }

  // Focus a question's field and bring it below the toolbar, which stays on top: from the
  // start of the question when the field is still in view from there.
  function goTo(q) {
    const field = answerField(q);
    field.focus({ preventScroll: true, focusVisible: true });
    const top = document.querySelector(".toolbar").offsetHeight + 8;
    const start = q.getBoundingClientRect().top;
    const at = field.getBoundingClientRect();
    const whole = at.bottom - start <= window.innerHeight - top - 8;
    const still = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    window.scrollBy({
      top: whole ? start - top : Math.min(at.bottom - window.innerHeight + 8, at.top - top),
      behavior: still ? "instant" : "smooth",
    });
  }

  if (next) {
    const remember = function (e) {
      const q = e.target.closest("fieldset.question");
      if (q) place = questions.indexOf(q);
    };
    // not on focus: tabbing back to the button must not move the place
    for (const type of ["click", "input", "change"]) document.addEventListener(type, remember);
    next.addEventListener("click", function () {
      for (let step = 1; step <= questions.length; step += 1) {
        const at = (place + step) % questions.length;
        if (read(questions[at]).answer) continue;
        place = at;
        goTo(questions[at]);
        return;
      }
      say("All questions are answered.");
    });
  }

  function download(data) {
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
  }

  document.getElementById("save").addEventListener("click", function () {
    clearTimeout(timer);
    saveDraft();
    progress();
    const bad = questions.map((q) => read(q).bad).filter(Boolean);
    if (embedded) {
      if (!bad.length) {
        tell("pdfremedy-answers");
        return;
      }
      bad[0].focus();
      say(bad.length + " answer(s) are not valid. You are now at the first one.");
      return;
    }
    download(build());
    let message = "Saved answers.json. Look for it in your Downloads folder.";
    if (bad.length) {
      message +=
        " " + bad.length + " answer(s) were left out because they are not valid. " +
        "You are now at the first one; correct it and save again.";
      bad[0].focus();
    }
    say(message);
  });

  if (embedded) {
    window.addEventListener("message", function (e) {
      if (e.source !== window.parent || !e.data || e.data.type !== "pdfremedy-fill") return;
      try {
        fill(parse(JSON.stringify(e.data.answers)));
      } catch (err) {
        return;
      }
      progress();
    });
    tell("pdfremedy-ready");
  }

  const load = document.getElementById("load");
  if (load) load.addEventListener("change", function (e) {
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
    if (restoreDraft()) say("Your draft was restored.");
  } catch (e) {
    // no storage, or a damaged draft: start from the page as it is
  }
  progress();
})();

# 0012. A desktop app, and veraPDF without installing Java

Date: 2026-12-23. Status: accepted.

## Problem

`pdfremedy` is a terminal program. The people who hold the PDFs (office staff, teachers) do not use a terminal. The check that decides whether a file passes, veraPDF, also needs Java, which many people cannot install on a work computer. Without it no file gets the PDF/UA identifier (ADR 0009).

## Decision

1. **The app is written in Rust with Tauri 2** (the stable line; 3.0 is an alpha). Rust owns the window, the files, the processes and the packaging. The screen is plain HTML, CSS and JavaScript with no build step.
2. **The engine stays in Python** and ships inside the app as a standalone program made with PyInstaller. Nobody has to install Python.
3. **The terminal command stays as it is.** Both use the same engine.
4. **veraPDF and a trimmed Java 21 runtime ship inside the app.** This replaces the "never bundles" rule of ADR 0003 for the desktop app, on the terms that ADR set: we take veraPDF under MPL 2.0, run it as a separate process, keep its notices, and link to the source of the exact version.
5. **Terminal users get `pdfremedy setup-verapdf`.** It downloads the pinned Java runtime and veraPDF after asking, checks their SHA-256, and puts them in the user's data folder. No administrator rights are needed.

## Why not rewrite the engine in Rust

The engine is about 11,000 lines on top of pikepdf (qpdf), pdfminer.six and pdfium, and its behaviour was measured on 333 real PDFs with no regressions. A rewrite would start that evidence from zero, and there is no Rust equivalent of pdfminer's text positions, which the tagging rules were calibrated on. The cost of keeping it is size.

## Measured before deciding (Linux x86-64)

| Part | Size on disk |
| --- | --- |
| Engine built with PyInstaller | 158 MB |
| Java runtime made with `jlink` | 56 MB |
| veraPDF command-line jar | 16 MB |

The Linux package built from these is 135 MB to download.

- The packaged engine starts in 0.5 s and runs `fix` and `review`, child processes included.
- veraPDF on the trimmed runtime gave the same result as on the full JDK for 45 of 45 corpus files. A runtime with fewer modules failed, so the module list is fixed in the build script.

## How the app talks to the engine

The app starts `pdfremedy engine` once per job. The job is one line of JSON on standard input. The engine answers with one JSON object per line on standard output. Closing standard input cancels the job: the engine removes its temporary files and stops.

Jobs (`protocol` is 1; paths are absolute):

```json
{"protocol": 1, "action": "fix", "files": [{"id": "1", "input": "/a.pdf", "output": "/out/a.pdf"}], "lang": null, "answers": null, "report": "/out/report.html"}
{"protocol": 1, "action": "review", "files": [{"id": "1", "input": "/a.pdf"}], "page": "/tmp/x/review.html", "lang": null, "answers": null}
```

`answers` is the path of an answers file (ADR 0010) or null. `report` may be null. Each file of a `fix` job may carry `"replace": {"size": 1234, "modified_ns": 1798000000000000000}` (default null). It describes the copy the app wrote at `output` while the current list was open. The engine compares it with the file right before it replaces it, so a copy that a person edited is left alone, also when the edit happens while the job runs.

Apart from that copy the engine never replaces or removes a file it did not write, also one that appears while the job runs. It publishes the copy with a hard link and then removes the temporary name (on Windows, a rename, which fails if the name is taken). On a file system without hard links it first creates the name exclusively and then moves the copy onto it. The PDF/UA identifier is added later in the same job, only while the file is still the one the job wrote. The report follows the same rule.

Events:

```json
{"event": "hello", "protocol": 1, "version": "0.1.0", "verapdf": "1.30.4"}
{"event": "start", "id": "1", "index": 1, "total": 3}
{"event": "file", "id": "1", "status": "passes", "changed": true, "error": null, "failed_before": 5, "failed_after": 0, "fixed": ["Set the document language to 'en' (detected)."], "left": ["..."], "needs_answers": false}
{"event": "file", "id": "1", "status": "ok", "error": null, "questions": 3}
{"event": "done", "cancelled": false, "report": true}
{"event": "done", "cancelled": false, "questions": 3}
{"event": "error", "message": "..."}
```

`status` for `fix` is `passes` (every veraPDF check passes), `improved` (something changed and something is left), `unchanged` (nothing changed and something is left), `unchecked` (veraPDF gave no result) or `failed` (nothing was written; `error` says why). When the name of an output was taken, the file is `failed`, its event also has `"name_taken": true`, and the next Fix in the app includes it under another name. After a run with answers, `"answers_left": true` says that something the person answered is not in the copy, so the app still counts it as unapplied. `report` in `done` says that the job's report was written. `failed_before` and `failed_after` count failed rules, or are null without veraPDF. `verapdf` in `hello` is null when it was not found. `error` as an event ends the job.

A job cancelled at once can end with `done` and no `hello`. A cancelled job removes the copy it was working on when that copy is new; a copy that replaced an earlier one stays, and it is complete. The app cannot tell such a copy from one a person edited, so it does not replace it later: the next one gets another name.

veraPDF is found in this order: `PDFREMEDY_VERAPDF` (a launcher), `PDFREMEDY_VERAPDF_HOME` (a folder with `java/` and `verapdf-cli.jar`, which the app sets), the folder `setup-verapdf` fills, then `PATH`. For the two folders Java is started directly, with no shell script or `.bat` file in between.

## The questions form

The app shows the page of `pdfremedy review` in a frame with `sandbox="allow-scripts"`, served by a custom protocol. The frame has no access to the app, the disk or the network. It hands over its answers with `postMessage` (`pdfremedy-ready`, `pdfremedy-draft`, `pdfremedy-answers`, and `pdfremedy-fill` in the other direction).

## Rules for the app

- The original PDFs are never written to. Corrected copies go to a folder the person can see and change.
- Copies do not go inside a folder the person added. A whole drive is the exception, because it may leave no place outside: its default folder is in Documents, and another folder on that drive may be chosen.
- Clearing the list ends the right to replace its copies.
- No network access at all: no update check, no telemetry.
- The screen knows files by an id. Only Rust knows paths, and it opens only files that the person chose or that it wrote.
- "Passes" always reads as passing the automatic checks. Automatic checks do not prove that a document is accessible.

## Known limits

The installers are not signed, so Windows and macOS warn before the first start. Signing needs paid certificates.

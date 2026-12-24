# 0003. veraPDF license and how we use it

Date: 2026-12-13. Status: accepted.

## Question

What license does veraPDF have, and does it affect `pdfremedy` (Apache-2.0)?

## Findings

- veraPDF is dual-licensed: GPLv3 or later, **or** MPL 2.0 or later, at the user's choice. The developer docs say: "VeraPDF free software: you can redistribute it and/or modify it under the terms of either: The GNU General public license GPLv3+ [...] The Mozilla Public License MPLv2+" ([docs.verapdf.org/develop](https://docs.verapdf.org/develop/#license)).
- The library README says: "The veraPDF PDF/A Validation Library is dual-licensed, see: GPLv3+ / MPLv2+" ([veraPDF-library](https://github.com/veraPDF/veraPDF-library)). The greenfield validation repo, which is the engine in the 1.30 CLI, says the same: "The veraPDF Validation project is dual-licensed" ([veraPDF-validation](https://github.com/veraPDF/veraPDF-validation)).
- The documentation text itself is CC BY 4.0 ([docs.verapdf.org](https://docs.verapdf.org/)).
- The CLI docs describe it as "designed for integrating with scripted workflows, or for shell invocation from programs" ([docs.verapdf.org/cli](https://docs.verapdf.org/cli/)). No page says anything about licensing for callers that run it as a separate process.
- Not verified: the license text of each module and of the validation profiles one by one. The license notices cover whole repositories.

## Decision

- (Changed for the desktop app by ADR 0012.) `pdfremedy` never bundles, vendors or redistributes veraPDF. It runs the user's own installed `verapdf` as an external process and reads its JSON output. It does not link against veraPDF.
- veraPDF is optional at runtime: `check` uses it when it is installed. The bench and CI need it; CI downloads the official installer and verifies its sha256.
- If veraPDF were ever bundled (for example in a Docker image), we would take it under MPL 2.0, which is file-level copyleft and compatible with shipping alongside Apache-2.0 code, and keep its notices.

## Reasoning

The Apache-2.0 code calls a separate program through its command-line interface, and veraPDF is not distributed with it. If that arrangement were ever read as combining the two, the MPL 2.0 option would still be available. This is an engineering reading of the published license terms, not legal advice.

# 0002. Measurement bench design

Date: 2026-12-13. Status: accepted.

## Context

The project's central promise is that a fix never changes what a document looks like or what it says, and that every fix is measured with veraPDF (plan D8, D9). The bench comes before any fix. It has two jobs:

1. **Safety:** for each PDF, show that the output renders the same, extracts the same text, is still a valid PDF, and fails no veraPDF rule it passed before.
2. **Effect:** count what changed. That means PDFs passing PDF/UA-1, failed checks per rule, and PDFs left with only failures that need a person. Then compare these counts between runs.

The corpus is 334 PDFs from 41 US public universities (Phase 0), about 16,000 pages and 364 MB. We cannot redistribute those files.

## What similar projects do

| Project | What it compares | Criterion | Corpus | Where it runs | What we take |
|---|---|---|---|---|---|
| **pdf.js reftests** ([test.mjs](https://github.com/mozilla/pdf.js/blob/master/test/test.mjs), [downloadutils.mjs](https://github.com/mozilla/pdf.js/blob/master/test/downloadutils.mjs)) | Page renders against stored reference PNGs | Exact: `Buffer.compare(...) === 0` after stripping private PNG chunks. References are stored per OS and browser | External PDFs listed in `test_manifest.json` with `"link": true` and an `md5`; the URL lives in a `.link` file; a mismatched hash fails validation | Locally, plus test bots on PRs | Exact pixel equality; URL + hash manifest that fails on a mismatch; on failure, save both images for a person to look at |
| **OCRmyPDF** ([conftest.py](https://github.com/ocrmypdf/OCRmyPDF/blob/main/tests/conftest.py), [helpers.py](https://github.com/ocrmypdf/OCRmyPDF/blob/main/src/ocrmypdf/helpers.py)) | Output structure and text, no render comparison | veraPDF JSON gives the set of failed rules, asserted empty; `check_pdf` opens the file with pikepdf/QPDF, decodes streams, parses every content stream and fails on any warning; text through pdfminer (`LAParams`), with poppler `pdftotext` as an option | Small fixtures in the repo | CI | Failed-rule sets from veraPDF JSON; structural check through QPDF; pdfminer for text |
| **qpdf** ([README-developer.md](https://github.com/qpdf/qpdf/blob/main/README-developer.md)) | Output files against expected files | `qpdf-test-compare` ignores volatile fields (`/ID`, `/Length`, xref streams) and compares decompressed streams | Fixtures in the repo | CI | `qpdf --check` as a validity gate; "compare what matters, ignore what is volatile" |
| **veraPDF** ([veraPDF-corpus](https://github.com/veraPDF/veraPDF-corpus), [integration tests](https://github.com/veraPDF/veraPDF-integration-tests)) | Validator verdicts on atomic test files, one file per clause | Expected pass or fail per file, shown as a green/red HTML grid | Atomic synthetic files, CC BY 4.0 | Maven builds | Synthetic fixtures with one defect each, for the fast tests (plan §5) |
| **Arlington PDF Model** ([repo](https://github.com/pdf-association/arlington-pdf-model)) | Objects against a machine-readable model of ISO 32000-2 | Per-object rules (required keys, types, versions); it does not cover xref, file layout or content streams | n/a | TestGrammar (C++), veraPDF Arlington checker, Docker | Not now: it needs a C++ build or Docker and targets PDF 2.0. It is a candidate check for release runs later |
| **mypy_primer** ([README](https://github.com/hauntsaninja/mypy_primer)) | Old vs new type checker on the same real projects | Diff of outputs (`full`, `diff`, `concise`); sharding (`--num-shards`); runtime per project | Hard-coded project list; `--project-date` against bitrot | Per PR in mypy, typeshed, pyright and others | Old vs new over a fixed real corpus, reported as a diff; record time per item |
| **ruff ecosystem check** ([ruff-ecosystem](https://github.com/astral-sh/ruff/tree/main/python/ruff-ecosystem), [ci.yaml](https://github.com/astral-sh/ruff/blob/main/.github/workflows/ci.yaml)) | Baseline build (PR parent) vs PR build on real projects | Added and removed violations per rule; JSON, markdown and HTML outputs; the job fails on a "project error" | Projects pinned by ref, exact commit recorded | PRs that touch the linter, 20-minute limit | Per-rule added/removed counts; record exact inputs; a "project error" fails the run |
| **crater** ([README](https://github.com/rust-lang/crater), [report-triage.md](https://github.com/rust-lang/crater/blob/main/docs/report-triage.md)) | Two compilers over crates.io | Each crate is classified (regressed, fixed and others); flaky crates go to a blocklist, each with a written reason | Discovered from crates.io and GitHub | On demand, distributed | Classify each file into a category; flaky inputs go to a list with reasons, never silently dropped |

On image metrics: pixelmatch and Playwright use a perceptual threshold (Playwright's default `threshold` is 0.2) because browser renders "differ between browsers and platforms due to different rendering, fonts and more" ([Playwright](https://playwright.dev/docs/test-snapshots)). Playwright's own advice is to compare renders made in the same environment. SSIM ([scikit-image](https://scikit-image.org/docs/stable/api/skimage.metrics.html)) gives a single similarity score for the whole image.

On text: pdfminer.six orders text by layout analysis (`LAParams`). poppler's `pdftotext -raw` keeps content-stream order. Neither reads the structure tree. pdfminer's interpreter passes `BDC`/`EMC` marked content through to the device, so wrapping a header in `/Artifact` should not remove its text from extraction. Screen readers, though, follow the structure tree, so neither extractor checks what a screen reader reads.

## Options considered

**Visual equality**

| Option | For | Against |
|---|---|---|
| A. Exact equality of decoded pixels, both sides rendered in the same run by the same poppler | No false negatives; a missing glyph or moved line fails. No threshold to defend. pdf.js uses exact equality too | Only valid when both renders come from the same renderer and machine. That always holds here, because we compare input and output of the same run |
| B. Perceptual threshold (pixelmatch/Playwright) | Absorbs antialiasing noise across machines | Our renders are never cross-machine. A threshold of 0.1-0.2 can hide a deleted period, a thin rule line or a superscript, and those are exactly the damage we promise not to do |
| C. SSIM above a cutoff | One number per page | A global average. A missing word on a full page barely moves it. Needs a cutoff that is hard to justify |
| D. Compare the PDF bytes or content streams | Very fast | Our fixes must change bytes (Catalog, structure tree, marked content), so this proves nothing about what the reader sees |

**Text extraction**

| Option | For | Against |
|---|---|---|
| A. pdfminer.six per page, exact | Pure Python, already a dependency, layout-aware like copy and paste | Depends on layout thresholds; one implementation only |
| B. pdftotext `-raw` per page, exact | Independent implementation (poppler, already required for rendering); content-stream order; fast | The man page says raw mode is "no longer recommended" for reading. That does not matter here, since we only check for equality |
| C. Both | Two independent extractors; a ToUnicode or font change that one misses, the other may catch | Costs a bit more time |

**Where it runs**

| Option | For | Against |
|---|---|---|
| A. Full corpus on every PR in CI | Catches everything | 16,000 pages × 2 renders on every push, and CI would download 364 MB from 41 university servers |
| B. Synthetic fixtures on every PR, full corpus locally and in a manual or weekly CI job with the corpus cached | Fast PR feedback. Real data before each release. Universities are not hit on every run | Corpus regressions show up later than the PR |

## Decision

1. **Unit of comparison:** each PDF is compared with its own output from the same run. The input is the baseline; there are no stored reference images. Between runs, `bench diff A.json B.json` compares two result files, as mypy_primer and the ruff ecosystem check do.
2. **Render:** `pdftoppm` with default antialiasing, PPM output (raw pixels), **72 dpi for development runs and 150 dpi (pdftoppm's default) for release runs**. Equality is **exact on decoded pixels**, page by page, plus equal page count and page size. We store a sha256 per page in the results, so two runs can be compared without keeping images. When a page differs, the bench saves the before, after and diff PNGs under `bench/work/` for a person to inspect, as pdf.js does.
3. **Control run:** the zero-pass run is the bench's own control. Its output is a byte copy, so any reported difference is a bench bug. A test also renders one file twice and checks that the hashes match, which confirms that pdftoppm is deterministic on this machine. Without that check, exact equality would only be an assumption. In the other direction, tests inject a one-pixel change and a one-character text change and check that the bench reports each one.
4. **Text:** both pdfminer.six (fixed `LAParams`, recorded in the results) and `pdftotext -raw`, per page, exact after only one normalization: line endings to `\n`. Any difference in either extractor is a regression. pdfminer runs with `boxes_flow=None`. Its hierarchical box grouping breaks distance ties by `id()`, the memory address. In the first full run that made 11 byte-identical files extract with a different text order between runs, and it raised a `RecursionError` on one page. The bench only needs equality, so it does not need that grouping.
5. **Structure integrity (new):** text extraction does not check what a screen reader reads. The bench therefore counts, before and after, marked-content IDs (MCIDs) used on pages but missing from the structure tree, and structure-tree references to MCIDs that do not exist. A new orphan or dangling reference counts as a regression. Phase 3 needs this metric ("no orphan MCIDs"), and D9 says the measurement comes first.
6. **Validity:** `qpdf --check` on input and output. It is a regression only if the input passes and the output does not, or if the output has warnings the input did not have. Arlington stays as a candidate for release runs later.
7. **Rules:** veraPDF 1.30.4 with the `ua1` profile, JSON output, failed rules as `<clause>-<test>` with `failedChecks`. It runs in batches to amortize JVM startup, with `-Xmx2g` and timeouts. A file that fails in its batch is retried alone with `-Xmx4g`: one 2,008-page catalog runs out of heap at 2 GB and validates at 4 GB, and three 4 GB JVMs in parallel would not fit in a 13 GB laptop. Results are cached by (file sha256, veraPDF version, profile), so the unchanged input side is not revalidated on every run.
8. **Per-file category,** taken from crater: `unchanged`, `improved` (total failed checks went down and no rule's count went up), `fixed` (now passes UA-1), `regressed` (any visual, text, structure, qpdf or rule regression), `error` (the bench or a tool failed), `unavailable` (missing from disk or hash mismatch).
   - A rule regression is a new failing rule **or** a higher `failedChecks` count for a rule that already failed. A drop in one rule never offsets a rise in another.
   - A structure regression includes losing the structure tree (tagged input, untagged output).
   - A file counts as verified only if every check ran on both sides. If a render, a text extraction, `qpdf --check` or the content-stream parse fails on either side, or poppler and pikepdf disagree on the page count, the file is an `error` with the reason recorded. A failure that happens identically on both sides must never read as "equal".
   - On Linux, external tools run with their own memory limit (4 GiB), separate from the worker's, so hitting the cap shows up as an `error`. Every rate is reported with its denominator. Unavailable files are counted and excluded, never silently dropped. A file that is nondeterministic (renders differently twice) goes to `bench/corpus/quarantine.csv` with a reason.
9. **Corpus:** `bench/corpus/manifest.csv` holds id, URL, sha256, size and document type. A hash mismatch is an error and the file is never accepted. The PDFs live in `bench/corpus/pdfs/`, which git ignores. Reports do not name universities.
10. **Results:** `bench/results/<date>-<git sha>-<passes>.json` with `schema_version`, git commit and dirty flag, tool versions, manifest sha256, settings (dpi, LAParams), aggregate metrics and per-file results. Only runs worth keeping get committed: release candidates and milestones. `bench diff` prints a markdown summary: files that changed category, failed checks added and removed per rule, regressions, and time per page.
11. **Where it runs:** PR CI runs the same comparators over synthetic fixtures (one defect each, as in the veraPDF corpus). The full corpus runs locally and in a `workflow_dispatch` plus weekly CI job that restores the corpus from the Actions cache, keyed by the manifest hash, instead of downloading it again.
12. **Time:** each file runs in its own worker subprocess with a timeout and a memory limit, in parallel. The bench records time per file and per page. The target for a full 72-dpi run on a laptop with 8 cores was under 30 minutes. **The first complete run missed it: 77 minutes with 6 workers.** pdfminer.six is the slowest step, and one 2,008-page catalog alone takes about 66 minutes. The next thing to try is splitting pdfminer's work on large files by page range.

## Why this and not the alternatives

- **Exact equality, not a threshold:** thresholds exist for renders from different machines or browsers. Our two renders always come from the same binary on the same machine in the same run, and the control run plus the determinism test show that the bench's own noise is zero. Allowing tolerance would mean accepting small visible changes, and the plan promises none. pdf.js also compares its reference renders byte for byte.
- **Two text extractors:** poppler is already required for rendering, so `pdftotext` adds no dependency, and it is an independent implementation. With one extractor, a bug in that library could hide a text change.
- **The structure-integrity check:** D8 had no check for what a screen reader reads, so a change that broke the structure tree could pass the visual and text checks.
- **Corpus outside per-PR CI:** the cost is too high, and so is the load on university servers. Synthetic fixtures give the fast signal, and the full corpus gives the real one before release.
- **Per-rule diff between runs:** this is how the ruff ecosystem check reports changes, and it matches what the launch report needs: failed checks fixed per rule, with zero regressions.

## Changes to the plan

- D8: pixel comparison on decoded pixels, at 72 dpi for development and 150 dpi for releases, with a control run and a determinism test. pdftotext added as a second extractor. New structure-integrity check.
- D9: per-file categories, the `bench diff` command, unavailable files excluded and counted, results committed only for milestone runs.
- Plan §5: the weekly CI job restores the corpus from cache instead of downloading it.

## First complete run (2026-12-15)

`bench/results/2026-12-15-51d2f2c-none.json`, zero passes, 72 dpi: 334 of 334 files `unchanged`, no errors, 16,069 pages. 2 of 334 pass PDF/UA-1. `compare-phase0` reports no mismatch with the Phase 0 measurements, per file and per rule.

## Comparing qpdf warnings after a rewrite

Saving a PDF renumbers its objects, so object numbers are removed from `qpdf --check` warnings before they are compared. The number of warnings of each kind still counts. The first run with real passes rewrote most of the corpus and reported no qpdf regression.

## Corpus files that change (2026-12-21)

The first scheduled CI run (2026-12-21) failed: 39 of 334 files were unavailable, over the 5% limit. Downloading those 39 again from another network showed three causes.

- 19 files had really changed since the manifest was made. Most are catalog pages that the site generates again on a schedule. 15 of the 19 kept their exact size. We compared four of those 15: the text was identical and about 90 bytes differed. In the one inspected in detail, those were the dates and the document ID.
- 15 files failed to download: 502 errors, timeouts, an unreachable network and certificate errors. Ten of them downloaded correctly from the other network.
- 5 files were reported as changed but were not. The runner received different content from the server than the other network did.

The workflow saved its cache only after a complete download, and a complete download is no longer possible, so the cache would never have been saved.

Decisions:

- **The hash rule stays.** A changed file is never accepted, even if only its dates changed, because results are compared per file between runs.
- **The cache keeps every verified file**, and each run asks only for the ones it lacks. A file that was cached survives a later change at its URL. The job runs twice a week because GitHub deletes caches unused for 7 days.
- **Temporary failures get three attempts**, and a response that is not a PDF is reported as such.
- **The CI limit for unavailable files goes from 5% to 15%.** The 19 changed files are 5.7% on their own, so 5% could not be met again. This limit only guards the sample size. Regressions and errors still fail the job at one file. Local runs keep the limit at zero, and the published numbers come from local runs with the full corpus.

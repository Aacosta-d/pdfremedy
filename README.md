# pdfremedy

A deterministic (no AI) Python tool that fixes PDF/UA-1 accessibility failures that need no
human judgment.

**Status: pre-alpha.** `check` and `fix` work, with eleven passes. Not on PyPI yet.
Expect rough edges and changes.

## Install

```sh
uv tool install git+https://github.com/Aacosta-d/pdfremedy
# or: pipx install git+https://github.com/Aacosta-d/pdfremedy
```

veraPDF is optional. With it on `PATH` (or named in `PDFREMEDY_VERAPDF`), `check` lists the
failing PDF/UA-1 rules and `fix` compares failures before and after. It needs Java.

## The passes

Each pass runs alone, is safe to run twice, and does nothing when it is not sure. They run in
this order.

| Pass | What it does |
|---|---|
| `lang` | Sets the document language from `--lang`, an existing valid value, or detection. Detection abstains unless nearly all the text agrees. |
| `title` | Keeps a good title. Otherwise it writes the one you give with `--title`. A title that stands out on page 1 is only suggested in the report, never written. Keeps `dc:title` and `Info/Title` equal, keeps titles in other languages, and sets `DisplayDocTitle`. Needs a language. |
| `tag-basic` | Tags untagged PDFs, only when every page passes strict checks: text blocks must read top to bottom (or in clean columns) in the order the file draws them, with no overlapping or rotated text. It writes paragraphs, up to three heading levels, bulleted and numbered lists, figures (without inventing alternative text) and artifacts for repeated headers, footers, page numbers and rules. It adds only marked-content operators, checks that removing them gives back the original content, and leaves the whole file alone if any page is refused. Needs a document language. |
| `marked` | Sets `/Marked true` only when there is a structure tree and all page text is already in marked content. |
| `tabs-order` | Sets `/Tabs /S` on pages with annotations, in tagged documents only. |
| `cidset` | Removes `/CIDSet` from CID font descriptors. Files that claim PDF/A-1 are skipped. |
| `layer-names` | Names the layer (optional content) configurations that have no name (7.10-1). An `/AS` entry, which also fails 7.10, is reported and kept, because removing it can change which layers are shown. |
| `link-contents` | Adds `/Contents` to links that have none: the text under the link, else its URL. Takes whole words, gives the pieces of a link that wraps one shared description, and drops table-of-contents dots. Needs a language. Never replaces a description. |
| `link-struct` | Puts each link inside a `Link` structure element (7.18.5-1), in tagged documents with a `/ParentTree`. A link filed under another element, such as `Reference` in a Word table of contents, gets a `Link` around its annotation. A link missing from the tree is added next to the text under it, when all of that text belongs to one element. Links with no tagged text under them, or with text in several elements, are reported. If the `/ParentTree` is damaged, nothing is changed. Nothing is removed from the tree. |
| `table-scope` | Sets `/Scope` on table header cells (7.5-1): `/Column` in the rows of headers at the top, `/Row` for a header that starts a row of data. It changes a table only if the tags form a full grid with no nesting, `/Headers` or cell IDs, and the text on the page is laid out the same way. It leaves alone tables that look like something else, such as a list of labels and values or a table split by section rows. Never changes `TH` or `TD` or replaces a `/Scope`. |
| `artifacts-graphics` | In tagged documents, marks as artifacts the rules, borders and shading that sit outside any marked content: thin straight lines (at least 6 pt long, at most 2 pt thick counting the line width), thin line-like filled rectangles, and filled rectangles that hold only tagged text. Dots and squares, groups of 12 or more parallel lines (barcodes, patterns), lines through the middle of text (strikethrough), lines and rectangles within 3 pt of three or more paths that were left alone (QR codes, charts), charts, logos, images, untagged text and anything inside a form are left alone and counted in the report. |

Right-to-left link text is not used (the URL is), because the extracted text would be in visual
order. Links with no text and no URL are reported.

## Results so far

Run on 333 PDFs from 41 US public universities (one more was rejected because it is locked
against changes), with no `--lang` or `--title` given:

| | Before | After |
|---|---|---|
| PDFs with undescribed links (7.18.5-2) | 170 | 9 |
| PDFs with a wrong `CIDSet` (7.21.4.2-2) | 159 | 0 |
| PDFs with text in an unknown language (7.2-34) | 71 | 9 |
| PDFs that do not show their title (7.1-10) | 145 | 116 |
| PDFs with content neither tagged nor marked as an artifact (7.1-3) | 218 | 133 |
| PDFs with links outside a `Link` structure element (7.18.5-1) | 38 | 26 |
| PDFs that pass every automated PDF/UA-1 check | 2 | 16 |

288 of the 333 files improved. No file changed how it renders or what its text says, and no
rule or structure check got worse. Failed checks drop 40.2% without rule 7.2-34 (unknown
language), and 25.6% if the five files with the most pages are left out too. With 7.2-34 the drop
is 90.4%, but one file accounts for 40% of all the failed checks, so that number says little.

9 of the 16 files that pass do so because `fix` added the PDF/UA identifier, the only thing they
still lacked. Few files pass everything because most untagged text and images, fonts, missing
titles and alt text are not covered. `tag-basic` tags 11 of the 50 untagged PDFs that have text,
four of them copies of one calendar. The others are refused, mostly for reading order it cannot
prove, overlapping text or drawings it cannot tell apart from borders. Most links still outside a
`Link` element are in PDFs with no structure tree. The figures for two catalogs of more than 2,000
pages come from an earlier run. The full data is in `bench/results/`.

## Usage

```sh
pdfremedy check report.pdf               # never writes
pdfremedy fix report.pdf -o fixed.pdf    # input is never modified
pdfremedy fix report.pdf --dry-run       # show the changes only
```

Options for `fix`: `--lang TAG`, `--title TEXT` (up to 200 characters; `check` takes both too),
`--skip NAME` (repeatable), `--dry-run`, `--force` (overwrite an existing output), `--no-verify` (skip veraPDF), `--json`, `--max-pages N`, `--max-mb N`, `--timeout SECONDS`
(0 means no limit; it must be a finite number). `--answers FILE` applies what a person answered (see below). `--timeout` (also on `check`, and per file for a folder) stops a file that takes too long and rejects it, with nothing written. The default, `auto`, allows 120 seconds plus 5 seconds per page. Each file runs in a child process. A single file pays about half a second for its start; a folder shares one child between files, so the cost is paid once per 200 files. The output can never be the input file, also through a link. A new output file gets the permissions a new file normally gets. With `--force` the file keeps its old permissions.

Files with a signature that has a value are rejected, wherever it sits: in the form fields or in a widget on a page. An empty signature field is fine. If the form is too deep to search, the file is rejected too. Pages with an unusually large amount of content (many nested form draws, or content that inflates to hundreds of megabytes) are not read, and the report says so. A file whose fonts, CMaps or metadata inflate past 128 MB (512 MB together) is rejected as a decompression bomb; no real file comes close.

Output on a document made with LibreOffice (descriptions are cut here; the tool prints more):

```text
$ pdfremedy check doc.pdf
doc.pdf
Would change:
  link-contents (4)
    - page 1: Set /Contents to 'transport plan page' (from the link text).
    - page 1: Set /Contents to '+34 600 000 000' (from the link text).
    - page 1: Set /Contents to 'office@example.org' (from the link text).
    - page 1: Set /Contents to 'annual report for 2026' (from the link text).
veraPDF 1.30.4: 9 failed checks in 3 rules
  pdfremedy can fix:
    7.18.1-2  x4  An annotation (except Widget annotations or hidden annotations, or those ...
    7.18.5-2  x4  Links shall contain an alternate description via their Contents key as des...
  needs a person or is not covered yet:
    5-1  x1  The PDF/UA version and conformance level of a file shall be specified using ...
Automated checks do not cover everything. Alt text, reading order and table structure still need a person.
```

```text
$ pdfremedy fix doc.pdf -o fixed.pdf
doc.pdf
Changed:
  link-contents (4)
    - page 1: Set /Contents to 'transport plan page' (from the link text).
    ...
Wrote fixed.pdf.
veraPDF 1.30.4: failed checks 9 -> 1, failed rules 3 -> 1
  still failing:
    5-1  x1  The PDF/UA version and conformance level of a file shall be specified using ...
Automated checks do not cover everything. Alt text, reading order and table structure still need a person.
```

When veraPDF finds no failed checks and nothing is left for a person, the report says the file
passes the automated PDF/UA-1 checks. That is not a statement that the file is accessible.

If a rule has more failed checks after a fix, `fix` warns and exits 1. Some rules can only be
tested once another failure is fixed: without metadata, veraPDF has nothing to test for the
PDF/UA identifier (5-1). Those are listed apart, as tested for the first time.

With `--json`, stdout holds one JSON object and nothing else (`schema_version` 1); messages go
to stderr. Text that comes from the PDF is stripped of control and bidi characters before it
is printed.

### Exit codes

| Code | Meaning |
|---|---|
| 0 | Nothing left to fix or failing |
| 1 | Failures or items for a person remain |
| 2 | The command could not run: bad arguments, unreadable file, output exists, a directory |
| 3 | File rejected, nothing written: signed, password, locked against changes, over a limit |

Rule 5-1 asks for the PDF/UA identifier. Writing it declares that the document conforms, so
`fix` adds it only when it is the one thing veraPDF still reports. It is not added if any pass
left something for a person, if `tag-basic` made the tags, if the file is PDF/A, or if the file already
has an identifier. It needs veraPDF and a written output, so `--no-verify`, `--dry-run` and
`check` never add it. The new copy is validated again and replaces the output only if it passes
every check. The file then passes the automated PDF/UA-1 checks, and a person still has to
review alternative text and reading order. Any `--skip` turns this off.

## Fix a folder

```sh
pdfremedy fix reports/ -o fixed/ --recursive
```

This fixes every PDF in `reports/` (and its subfolders with `--recursive`) and writes the copies
to `fixed/` under the same relative names. The originals are never touched. The output folder
cannot be the input folder or inside it, and existing files need `--force`. Symbolic links are
skipped. One bad file does not stop the run: it is listed as not processed, and the exit code is
the highest of the per-file codes. `--title` and `--dry-run` do not work with a folder.

The command also writes `fixed/pdfremedy-report.html` (or the path given with `--report`), a
single page for people who are not technical. It has a summary (files processed, how many pass
the veraPDF PDF/UA-1 check, how many improved, how many still need a person, how many could not
be processed) and a section per file with what was fixed and what is left, with page numbers.
veraPDF rule numbers appear in small print. If veraPDF is missing or `--no-verify` is used, the
report says it did not check and does not count passes. It never says a file is accessible: a
person still has to check reading order and alternative text. With `--json`, stdout holds one
JSON document with an entry per file.

## Questions for a person

Some things only a person can decide: a title, the language when it cannot be detected, and what each picture tells the reader.

```sh
pdfremedy review reports/ -o review.html --recursive      # writes no PDF
# open review.html in a browser, answer, press "Save answers"
pdfremedy fix reports/ -o fixed/ --recursive --answers answers.json
```

`review` also takes a single PDF. It runs the same passes as `fix` and lists what is left in one HTML file that works from disk, makes no network request and shows a cut-out of each picture. A title found on page 1 is offered with a button; nothing is filled in for you. Identical pictures in a document are asked once. Options: `--recursive`, `--lang`, `--force`, `--max-pages`, `--max-mb`, `--timeout`, and `--answers`. Pictures are limited to 100 per file and 40 MB per page; the questions stay when a picture is left out.

`fix --answers` applies the answers and nothing else:

- An entry is used only for the file whose SHA-256 it holds. A file that changed since the review gets nothing from it, and this is reported.
- A description becomes the picture's alternative text. "Decorative" turns the picture into an artifact, only when its element holds nothing but page content of its own; otherwise it is left for you. The page looks the same and the text extracts the same.
- `--lang` and `--title` win over the answers.
- When an answered language lets `fix` tag an untagged document, new pictures appear. Run `review` again with `--answers answers.json`: the page keeps your earlier answers and adds the new questions.
- The PDF/UA identifier is added under the rules above. A file tagged by `tag-basic` never gets it.

## Scope

pdfremedy targets the automated PDF/UA-1 (ISO 14289-1) checks, as reported by veraPDF. It does
not claim WCAG or ADA compliance. Passing automated checks is not the same as being
accessible; many requirements (alt text, reading order, table semantics) need a human.

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

Some tests need external tools and are skipped when they are missing: `pdftoppm` (poppler),
`qpdf`, and veraPDF with Java (marker `verapdf`).

## Bench

The bench measures what a fix changes. It runs the pipeline over a corpus of PDFs and checks
that the output renders pixel-identically, extracts the same text, keeps the structure tree
consistent and stays a valid PDF, and counts veraPDF PDF/UA-1 failures before and after. See
`docs/decisions/0002-bench-design.md` for the design.

```sh
uv run python -m bench manifest build --from <phase0 manifest.csv>   # already committed
uv run python -m bench corpus download            # fetch PDFs listed in bench/corpus/manifest.csv
uv run python -m bench corpus link --from <dir>   # or reuse local copies, sha256-verified
uv run python -m bench run --passes all --jobs 6 [--dpi 150] [--limit N]   # or --passes none
uv run python -m bench compare-phase0 bench/results/<run>.json
uv run python -m bench diff A.json B.json         # markdown diff of two runs
```

The corpus PDFs are not committed. Needs `pdftoppm`, `pdftotext`, `pdfinfo`, `qpdf` and veraPDF on `PATH`.
`bench run` exits nonzero on any regression or error. CI runs it over generated fixtures
(`python -m bench.fixtures.make <dir>`); a separate workflow runs the full corpus twice a week.

## License

Apache-2.0. See `LICENSE`.

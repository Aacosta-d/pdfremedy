# Reference

Everything the README leaves out: each pass, all options, exit codes, folders and answers.

## The passes

Each pass runs alone, is safe to run twice, and does nothing when it is not sure. They run in
this order.

| Pass | What it does |
|---|---|
| `lang` | Sets the document language from `--lang`, an existing valid value, or detection. Detection abstains unless nearly all the text agrees. |
| `heading-levels` | Renumbers headings when a tagged document never uses some level, such as H2 and H3 with no H1: the levels in use become 1, 2, 3 in the same order (7.4.2-1). Nothing changes unless the headings then pass the rule and the first one shows text with a letter that is more than a web or e-mail address. It edits `/S` for H1 to H6 and `/RoleMap` for custom types. It leaves alone documents with `/H` headings, H7 or higher, a standard type mapped to another, a namespace other than the standard ones, or a tree it cannot read whole. It does not check that the headings are the right ones. See [ADR 0016](decisions/0016-heading-levels.md). |
| `heading-sections` | Gives each `/H` heading a section of its own when one `Document`, `Part`, `Art`, `Sect`, `Div` or the tree root holds several (7.4.4-1): the heading and what follows it, up to the next one, go into a new `Sect`. The content keeps its order and headings keep their levels relative to each other. It leaves the whole file alone if it also has numbered headings, if the headings sit in another kind of element, or if a level would change relative to another. See [ADR 0019](decisions/0019-nesting.md). |
| `title` | Keeps a good title. Otherwise it writes the one you give with `--title`. A title that stands out on page 1 is only suggested in the report. It is written in one case: the file's tags mark exactly one H1 or Title, with the same words, on page 1, in the largest font size of that page. The report then says the title came from the only main heading, so you can check it. Keeps `dc:title` and `Info/Title` equal, keeps titles in other languages, and sets `DisplayDocTitle`. Needs a language. |
| `tag-basic` | Tags untagged PDFs, only when every page passes strict checks: text blocks must read top to bottom (or in clean columns) in the order the file draws them, with no overlapping or rotated text. It writes paragraphs, up to three heading levels, bulleted and numbered lists, figures (without inventing alternative text) and artifacts for repeated headers, footers, page numbers and rules. It adds only marked-content operators, checks that removing them gives back the original content, and leaves the whole file alone if any page is refused. Needs a document language. When the reading order is the only doubt, a person can confirm it with `review` (below). |
| `marked` | Sets `/Marked true` only when there is a structure tree and all page text is already in marked content. |
| `unlisted` | Changes nothing. Reports text and drawings that are tagged on the page but missing from the structure tree, which a screen reader skips (7.1-3), with the page and an example. Drawings that the file calls decoration are left out. See [ADR 0021](decisions/0021-unlisted-content.md). |
| `tabs-order` | Sets `/Tabs /S` on pages with annotations, in tagged documents only. |
| `cidset` | Removes `/CIDSet` from CID font descriptors. Files that claim PDF/A-1 are skipped. |
| `layer-names` | Names the layer (optional content) configurations that have no name (7.10-1). An `/AS` entry, which also fails 7.10, is reported and kept, because removing it can change which layers are shown. |
| `link-contents` | Adds `/Contents` to links that have none: the text under the link, else its URL. Takes whole words, gives the pieces of a link that wraps one shared description, and drops table-of-contents dots. Needs a language. Never replaces a description. |
| `link-struct` | Puts each link inside a `Link` structure element (7.18.5-1), in tagged documents with a `/ParentTree`. A link filed under another element, such as `Reference` in a Word table of contents, gets a `Link` around its annotation. A link missing from the tree is added next to the text under it, when all of that text belongs to one element. Links with no tagged text under them, or with text in several elements, are reported. If the `/ParentTree` is damaged, nothing is changed. Nothing is removed from the tree. |
| `form-struct` | Puts each visible form field alone in a `Form` element (7.18.4-1, 7.18.4-2), in tagged documents with a `/ParentTree`. A `Form` shared by several fields is split, and text inside a `Form` moves beside it in the same order. A field missing from the tree is added next to the text under it or on its line, or else at the one caption above or below it. In a table, it goes into the empty cell beside that text only if the other rows show that it stands in that column. When the page does not show where it is read, it is reported and left out. When the field stands in the middle of one run of text, the run is cut in two in the page content; the page draws and reads as before. Empty `Form` elements are removed once every field is tagged. See [ADR 0017](decisions/0017-form-structure.md). |
| `field-names` | Gives form fields the name their widgets already carry (7.18.1-3). A screen reader reads `/TU` from the field, so a `/TU` that sits only on a widget below it is not heard. When the widgets that have a text agree, it is copied to the field. A group whose buttons carry different texts gets each as the `/Alt` of the `Form` element of its button, only if every button can. Needs a language. It makes no text up. Hidden widgets and widgets outside the crop box need no name. See [ADR 0018](decisions/0018-field-names.md). |
| `list-items` | Moves what a list item holds besides its `Lbl` and `LBody` into the `LBody` (7.2-20), or wraps it in a new one, without changing the order of the content. A list item is left alone and reported if that would take something across a label or marked content, or if it holds another `LI`, an unknown type, two bodies or a body with replacement text. See [ADR 0019](decisions/0019-nesting.md). |
| `note-ids` | Gives every footnote (`Note`) without an `/ID` one of its own (7.9-1) and lists it in the `/IDTree`. The identifier is a name for programs, and no reader shows it. An `/ID` that is already there is kept. See [ADR 0023](decisions/0023-decoration-and-content.md). |
| `artifact-tags` | Settles content that the document calls decoration and real content at once (7.1-1, 7.1-2, 7.1-5). PDF 1.7 has no element type `Artifact`, so what such an element lists counts as content. If it shows no text, the content becomes a real `/Artifact` and the element is removed. If it holds text, tags or a description, it is left alone and reported. In a background that the pages draw only as decoration, it takes out tags left over from another document, which no element lists. If that background holds text, the page is reported, because a screen reader does not read it. See [ADR 0023](decisions/0023-decoration-and-content.md). |
| `row-graphics` | Takes table lines and cell shading out of table rows in the structure tree (7.2-10): an element directly in a `TR` that is not a `TH` or `TD`, and holds only marked content that draws thin lines, borders, filled cell rectangles or nothing. That content becomes `/Artifact`, and the element is removed. The page looks the same. It leaves alone and reports anything with text, images, forms, shadings, patterns or other shapes, and elements with a description, replacement text, an identifier or an object reference. See [ADR 0019](decisions/0019-nesting.md). |
| `table-span` | Sets `/ColSpan` where the page shows it (7.2-42, 7.2-43). On a cell that is alone in its row, so that a title or divider row covers the whole table. It does this only if every other row covers the same two or more columns, there are at least two of those rows and they are half the table or more, and the table is then a full grid. A lone number is left alone, because it belongs to one column, and so is a lone cell that holds a form field or content inside a form, or a picture with no words beside it. So is one whose text starts inside the table without being centred or wider than its column, such as the second line of a wrapped title. A table nested with another is left alone too. In other irregular tables it uses the vertical ruling lines: every row with text must have one space between lines for each cell, with the text of each inside its own, and no cell may have a `/RowSpan` or another `/ColSpan`. It also removes a `TR` with nothing in it, which nothing else refers to, when the table is then regular and at least two rows are left, with no `/RowSpan` and no row of one cell with an unproven `/ColSpan`. Otherwise the table is reported. A table is also left alone if widening it would make it fail 7.5-1 and `table-scope` could not fix that. See [ADR 0011](decisions/0011-table-scope-and-layer-names.md). |
| `table-scope` | Sets `/Scope` on table header cells (7.5-1): `/Column` in the rows of headers at the top, `/Row` for a header that starts a row of data. It changes a table only if the tags form a full grid with no nesting, `/Headers` or cell IDs, and the text on the page is laid out the same way. It leaves alone tables that look like something else, such as a list of labels and values or a table split by section rows. Never changes `TH` or `TD` or replaces a `/Scope`. |
| `artifacts-graphics` | In tagged documents, marks as artifacts some painted shapes that sit outside any marked content. Rules and shading: thin straight lines (at least 6 pt long, at most 2 pt thick counting the line width), thin line-like filled rectangles, filled rectangles that hold only tagged text, and empty cells of shaded table rows. Corners: filled squares at most 2 pt across that cover or adjoin the end of one of those rules, or touch two of them (squares that touch each other count as one, up to 8). Invisible rectangles: filled with plain device white, with nothing painted under them (0.15 pt of overlap does not count), no graphics state that could make white show, and no text over them if anything was painted before. Frames: rectangles only outlined, more than 12 pt on both sides, around at least 3 characters that show something, all of them tagged. Left alone and counted in the report: other dots and squares, groups of 12 or more parallel lines (barcodes, patterns), lines through the middle of text (strikethrough), charts, logos, images, untagged text and anything inside a form. Lines, shading, corners and frames within 3 pt of three or more paths that were left alone (QR codes, charts) are left too; an invisible rectangle changes no pixel, so these checks do not apply to it. Corners, invisible rectangles and frames stop being marked once the document has used up its comparison budget. |
| `fonts` | Embeds a free font with the same letter widths in place of Helvetica or Arial, Times or Times New Roman, Courier or Courier New (four styles each) and ZapfDingbats, when the file did not include them (7.21.4.1-1). Only simple fonts with exactly those names, and only when every code the file shows has the same width in the new font (if the content cannot be read, every code the encoding has), so no text moves. The shape of the letters can change a little on a computer that has the original font. ZapfDingbats also gets the text value of each symbol. Other fonts are left alone, and reported if the file shows text in them. See [ADR 0015](decisions/0015-embed-standard-fonts.md). |

Right-to-left link text is not used (the URL is), because the extracted text would be in visual
order. Links with no text and no URL are reported.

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

Under each rule that still fails, a line such as `Where: pages 1, 3 and 7.` says where. veraPDF
lists the place of up to 100 failed checks of a rule; when some have no known page, the line ends
in "and others". With `--json` the same is in `pages`, by rule, with `complete` false in that case.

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

Some things only a person can decide: a title, the language when it cannot be detected, what each picture tells the reader, and sometimes the reading order of a page in an untagged file.

```sh
pdfremedy review reports/ -o review.html --recursive      # writes no PDF
# open review.html in a browser, answer, press "Save answers"
pdfremedy fix reports/ -o fixed/ --recursive --answers answers.json
```

`review` also takes a single PDF. It runs the same passes as `fix` and lists what is left in one HTML file that works from disk, makes no network request and shows a cut-out of each picture. A title found on page 1 is offered with a button; nothing is filled in for you. Identical pictures in a document are asked once. Options: `--recursive`, `--lang`, `--force`, `--max-pages`, `--max-mb`, `--timeout`, and `--answers`. Pictures are limited to 100 per file and 40 MB per page; the questions stay when a picture is left out.

`fix --answers` applies the answers and nothing else:

- An entry is used only for the file whose SHA-256 it holds. A file that changed since the review gets nothing from it, and this is reported.
- A description becomes the picture's alternative text. "Decorative" turns the picture into an artifact, only when its element holds nothing but page content of its own; otherwise it is left for you. The page looks the same and the text extracts the same.
- A field name becomes the `/TU` of the field. A field that already has a name keeps it, and this is reported.
- `--lang` and `--title` win over the answers.
- A confirmed reading order lets `tag-basic` tag the page in that order (see "Reading order" below).
- When an answered language lets `fix` tag an untagged document, new pictures appear. Run `review` again with `--answers answers.json`: the page keeps your earlier answers and adds the new questions.
- The PDF/UA identifier is added under the rules above. A file tagged by `tag-basic` never gets it.

### Pictures with no tag

In a tagged document `review` also asks about images, shadings and drawings (forms with no text) that have no tag and are not marked as artifacts. These are marked "(no tag)". The same object that looks the same is one question; when the tool cannot tell how it looks, each copy is asked. When it sits at the same place on several pages, a description is written once and the other copies are marked as decoration.

The answer uses the same `figures` entry as other pictures. A description adds a `Figure` element where the picture falls in the reading order, and it is refused when the tool cannot show where that is, for example when the tree does not read the page from top to bottom or the document has no language. A refused picture is left as it was and reported. See [ADR 0020](decisions/0020-untagged-pictures.md).

### Form fields

`review` asks for the name of each form field that `field-names` cannot name. A radio group, or a field shown in several places, is asked once. The question shows the page number, the kind of field and a cut-out of the page with the field outlined. The box starts empty. Beside it there may be a suggestion with a "Use" button: the printed label next to the field, the caption of a push button, or the field's internal name when it reads as words. There is no suggestion when the tool is not sure. A group of several radio buttons gets none from the page text, because the text beside one button names that button. A file lists at most 1,000 fields and 200 pictures of them.

In `answers.json` a file entry can hold:

```json
"fields": [{"id": "<64 hexadecimal characters>", "name": "First name"}]
```

A name is at most 300 characters. `id` comes from the field's full name, its type and where its widgets are, so an answer for a field that changed is reported and not applied. A field left unanswered stays in the report and the file gets no PDF/UA identifier.

### Where form fields are read

`fix` leaves a field out of the structure tree when the page does not show which text is its label. `review` then asks "Which text comes just before this field when the page is read aloud?", with a picture of the field and up to 8 pieces of text from the page. "I do not know" writes no answer, or takes back the one given before. Each button of a radio group is asked on its own. A file lists at most 1,000 such fields. Fields held for another reason, such as untagged text under them, are not asked.

In `answers.json` a file entry can hold:

```json
"places": [{"id": "<64 hexadecimal characters>", "after": "14-1f2e3d4c"}]
```

`after` is the text that the field is read after, as the question offered it: the number of its marked content and a check of its words. `null` takes back an earlier answer. An answer that does not fit the file any more is reported and not applied. See [ADR 0017](decisions/0017-form-structure.md).

### Reading order

Reading order is the order in which a screen reader reads the blocks of text on a page. `tag-basic` refuses a page when it cannot show that the order in the file is right. When that is the only thing wrong, `review` shows the page with numbered blocks and the same blocks as a list. The number of each block is drawn beside it on the page. Move the blocks until the list reads like the page, then tick "I checked this order against the page". Without the tick nothing is saved for that page.

A file is only asked about, and only tagged, if every refused page can be settled this way. Otherwise the report says which page and why. A page is not asked when it has more than 40 blocks or more than 10 drawings, text on top of text, a table or numbered lines that were split by column, or text that cannot be read. A file with more than 10 doubtful pages is not asked.

In `answers.json` a file entry can hold:

```json
"orders": [{"page": 1, "id": "<64 hexadecimal characters>", "order": [2, 3, 1]}]
```

`order` lists the block numbers of the question in reading order, each once. `id` ties the answer to the page as it was asked: if the page or the way it is split into blocks changes, the answer is reported and not applied. See [ADR 0013](decisions/0013-reading-order-from-a-person.md).

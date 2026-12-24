# 0013. Reading order from a person

Date: 2026-12-24. Status: accepted.

## Problem

`tag-basic` tags an untagged PDF only when the order of the content stream can be shown to be a sane reading order (ADR 0007). 39 of the 50 untagged corpus files with text are refused, many of them only for the order. A person can settle the order by looking at the page. No rule of the pass is relaxed: a page is asked only when the order gate is the one thing that refused it.

## Measured before building

Corpus: 54 untagged files, 50 with text, 39 of them refused (the other 11 are planned without refusals when the language is not counted). Refused pages by reason (the first reason of each page):

| Reason | Pages | Files |
| --- | ---: | ---: |
| interleaved columns | 160 | 6 |
| text overlaps other text | 159 | 15 |
| jumps back up the page | 81 | 11 |
| margin text drawn out of order | 69 | 8 |
| columns too close together | 56 | 2 |
| text of a form falls into more than one block | 31 | 3 |
| rotated text | 29 | 4 |
| column starts at a different height | 15 | 1 |
| more than three columns | 11 | 1 |
| tiny drawing pieces | 10 | 5 |
| content already has MCIDs | 6 | 4 |
| columns of different width | 3 | 3 |
| rotated text shares an operator with horizontal text | 1 | 1 |

In 13 files every refused page is refused for the order. In 22 files every refusal is for the order or for overlapping text.

The numbered blocks of those pages were drawn on the page images and looked at.

- **Overlapping text is not asked.** The pages refused for it have blocks that are wrong: a sentence cut in two, table cells joined, a line of a paragraph apart from the rest. No order of those blocks is right. Including them would add at most one file.
- **Forms, notices and agendas are fine.** Their blocks are whole rows and paragraphs. The usual defect is a footer drawn first.
- **A legislative bill with numbered lines** (`8026ad8f`) has the line numbers as blocks between the text, and one block holds the running header and the first line of text.
- **A table of labels and values** (`2cb96aec`) is split by column: all the labels, then all the values.
- **Organisation charts and a calendar** have 46 to 83 small blocks, with text too small to read on a page picture.

## Decision

A page is asked when all of this holds:

- The order gate is the only reason it was refused, and the gate reached the order (not overlapping text).
- It has 2 to 40 blocks.
- No block has text that cannot be read, and none lies outside the visible page.
- No drawing on it has an unknown place, and it would get at most 10 `Figure` elements. A logo drawn as outlines (`ce11c367`) would get 69, each announced on its own, so tagging it would mislead. This rule was added after looking at the output.
- It has no column of 3 or more blocks of bare numbers.
- It has no two blocks side by side that share 3 or more baselines where one of them is in short lines (under 25 characters). This is a table or a list of labels read by column.

A file is asked only if every refused page can be asked, at most 10 pages, and each of those pages can be written in the proposed order. Tagging is all or nothing (ADR 0007), so otherwise the answers could not help. The report then says which page and why.

### The question

- `review` shows the page with each block outlined and numbered, and the same blocks as a list with the start of their text. The order shown first is the order the file draws them in. Each item has "Move up" and "Move down"; lists of 7 or more also have a position field. Focus stays on the moved block and the status line says where it went.
- There is no answer without the tick "I checked this order against the page". Moving a block removes the tick. It is never set for the person. The one exception in appearance: an order the person confirmed earlier and saved is shown again with its tick, both with `review --answers` and with "Load answers", so that saving a second time does not drop it.
- A file with no language is asked the language and the order in the same round.

### The answer

`answers.json` gets `orders: [{"page": 1, "id": "<64 hex>", "order": [2, 1]}]` per file. `schema_version` stays 1, and older files are still valid. `order` holds each block number of the page once, 2 to 40 numbers, at most 10 pages, each page once.

`id` is a SHA-256 over the page's size and visible area, its content, each block's box, operators, pieces and text, the blocks taken as running headers or footers, and the figures. A change in the file or in the planner gives another value: the answer is reported and not applied.

### Applying it

The structure tree lists the page's blocks in the confirmed order, in one sequence. Headings and lists are worked out on that order, with the rules of ADR 0007, so they are not part of the question. Rotated lines keep their place in the confirmed order and take no part in headings or lists; a list ends at one. If headings and lists cannot be written in that order, the page gets paragraphs only and the report says so. Figures are placed by position, as on any other page. Content streams keep their drawing order; only marked-content operators are added, with the same checks as before. Pages that passed the gates are planned as before. The PDF/UA identifier is still not added (ADR 0009). Pictures `tag-basic` makes are asked in a second round (ADR 0010).

## Results

8 of the 13 files had an askable order. One of them, `ce11c367`, was then excluded by the drawing rule, so 7 files gain, with 8 asked pages. Adding the 22-file group with overlapping text would not change this.

The order of each asked page was read on the page picture and set with the controls of the form. 6 pages needed a correction and 2 were right as drawn (`741f1f89`, `c6d2a6e2`). Five of the corrections move a footer or running address from first to last. The sixth, a two-column table of meeting dates, was put column by column, which is a judgement: the table is not tagged as one.

veraPDF on the 7 files, with the language answered where it was not detected (`bfa49c20`) and nothing else answered:

- Failed checks: 3,057 before, 154 after. Without rule 7.2-34: 1,811 before, 154 after.
- Rule 7.1-3: 1,466 before, 0 after.
- None of the 7 passes PDF/UA-1. What is left is figures without a description, links and form fields outside the tree, the title and the identifier.

Pixels (pdfium, 144 dpi) and extracted text are identical to the input. `fix` without `--answers` gave byte-identical output before and after the change on 32 corpus files.

## Limits

- The table, numbered-line and drawing rules are thresholds chosen on these files. A page they miss is still shown to the person, who cannot repair a wrong block. There is no "this cannot be put in order" button; leaving the box empty keeps the file as it is.
- The person confirms the order of blocks, not headings or lists. In `e413f33b` one agenda line became `H2` and its siblings `P`, from the existing heading rules.
- A block can hold several paragraphs, or a heading and its paragraph. They are read in the right order but not told apart.
- Organisation charts, calendars and two-column documents with many blocks are over the limit and stay refused.
- Nobody has used the form with a screen reader yet.
- For a file with no `/Lang`, `review` plans the whole document to find out whether a page can be asked. On the largest such corpus file (`f67fa646`, 372 pages) planning alone took 103 s, 5% of the 1,980 s automatic timeout; on the four largest untagged files the worst was 14%. No page limit was added: the timeout grows with the page count, so a limit on pages would not guard against slow pages.

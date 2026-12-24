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
- No drawing on it has an unknown place.
- It has no column of 3 or more blocks of bare numbers.
- It has no two blocks side by side that share 3 or more baselines where one of them is in short lines (under 25 characters). This is a table or a list of labels read by column.

A file is asked only if every refused page can be asked, at most 10 pages, and each of those pages can be written in the proposed order. Tagging is all or nothing (ADR 0007), so otherwise the answers could not help. The report then says which page and why.

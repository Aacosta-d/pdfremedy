# 0011. Table header scope and layer configuration names

Date: 2026-12-23. Status: accepted.

## Context

Two veraPDF rules need little judgment in part of the corpus: 7.5-1, table headers with no
`/Scope` (21 PDFs), and 7.10-1, layer configurations with no name (11 PDFs).

## What veraPDF 1.30.4 checks

7.5-1 is a test on each `TD`. Its Java code (`GFSETable`) gives, for PDF/UA-1:

- If every `TH` of a table has a `/Scope` name, or the table has none, the table passes.
- Otherwise each `TD`, except one in the first slot, needs `/Headers` that all name the `/ID`
  of a `TH`. Unlike other flavours, PDF/UA-1 gives no default scope.
- A table that is not a regular grid is not tested.
- `NonStruct`, `Div` and `Part` are looked through, and attributes come from `/A`, then from the
  classes in `/C`.

So a table is fixed only when every header gets a scope. There is no partial fix.

7.10-1 wants a non-empty `/Name` in `/OCProperties /D` and in each entry of `/Configs`. 7.10-2
forbids `/AS` in them.

## `table-scope`

A table is changed only if all of this holds:

- it is a full grid once `/RowSpan` and `/ColSpan` are applied, with no overlap, no span across
  `THead`, `TBody` or `TFoot`, and no table inside or around it;
- it has no `/Headers` and no cell `/ID`;
- every `TH` is in the block of all-`TH` rows at the top (`/Column`), or is the first cell of a
  row whose other cells are all `TD` (`/Row`);
- no existing `/Scope` differs from the one it would get;
- the text of the cells on the page runs left to right along each row and top to bottom down
  each column.

A table is also left alone when it shows a pattern that made the first rule write something
wrong on real files:

| Pattern | Seen as |
|---|---|
| Two columns, a header row whose second cell has text, and row headers | A list of labels and values: "Subject / Personnel" over "Effective date / ..." |
| Under a header block, a row with one cell across the table, or a first cell followed by nothing | "Fall" over the columns, with a "Spring" section further down |
| One data row under the headers, starting with a `TH` | Weekdays over five dates, the first date tagged as a header |
| A header block with an empty cell, and gaps in the row below that later rows fill | A second header row tagged as data |

Attribute objects and `/A` arrays can be shared between elements, so the pass never edits one.
It appends a new `{/O /Table /Scope ...}` object to the header cell's `/A`.

### Data

Without the layout test and the four patterns, the rule planned 46 tables in the 21 files. Each
was drawn on its rendered page with the planned scopes. Eight were wrong: two lists of labels
and values, three tables with section rows under column headers, one row of dates, one
two-level header, and a form whose tags do not match any table on the page.

With them, the pass changes 35 tables. All 35 match what the page shows. The other 11 are the 8
wrong ones and 3 more that the patterns also catch. Two of them, on one
page of a fact sheet, have a title tagged as the only header and the real header row tagged as
data; `/Column` on the title is true and the real headers stay untagged. The patterns were
chosen after looking at these files, so 35 of 35 is not an estimate of accuracy on other files.

10 files have fewer failed checks and 7 of them none; the count of 7.5-1 failures in the 21
files goes from 82 to 47. Output renders and extracts the same text, no rule got worse, and a
second run changes nothing.

### Left alone, and why

- Irregular grids, mostly a title cell without `/ColSpan`.
- Cell IDs or `/Headers`. Several generators put an ID on every cell and no `/Headers` anywhere.
  Allowing IDs alone would reach more tables in at least two files. It is not done yet: those
  tables have not been looked at.
- A `TH` in the middle of the table, or a corner `TD` before the column headers.
- Cells that are not `TH` or `TD`, and nested tables.

## `layer-names`

Writes `Default` for `/D` and `Configuration N` for entries of `/Configs`, only where `/Name` is
missing or empty. A name that is not a string is reported. `/AS` is reported and kept: it
switches layers on view, print or export, so removing it can change what is shown. One corpus
file has it. All 11 files stop failing 7.10-1, with identical rendering and text.

## Limits

- The layout test reads page text with pdfminer. Text in a Form XObject has no MCID there, so
  such cells count as empty.
- A header that is wrong in the tags and still fits the grid, such as a data row tagged as the
  only header row of a wide table, gets a scope.
- A section row is noticed only if it is a single cell or has nothing after its first cell.
- The README figures from the full bench run do not include these two passes yet.

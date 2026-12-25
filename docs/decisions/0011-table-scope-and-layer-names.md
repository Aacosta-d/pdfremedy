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
- no header cell is used twice;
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
| A row with one cell across the table, or a first cell followed by nothing, under or inside the header block (titles above the column headers aside) | "Fall" over the columns, with a "Spring" section further down or right under them |
| A row header in a first row with no other row holding a `TH`, or in `THead` over `TD` cells | "Item / Qty / Price" with only "Item" tagged `TH` |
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

A review then found cases the corpus does not contain: the lone header in a first row, a section
row right under the headers or made of `TD` cells, and a header element used twice. Adding them
changed no `/Scope` in the 21 files.

10 files have fewer failed checks and 7 of them none; the count of 7.5-1 failures in the 21
files goes from 82 to 47. Output renders and extracts the same text, no rule got worse, and a
second run changes nothing.

### Left alone, and why

- Irregular grids, mostly a title cell without `/ColSpan`. A table that passes 7.5-1 gets no
  note, because a note stops the PDF/UA identifier (ADR 0009). An irregular one that does not
  pass gets the note: veraPDF rejects the file anyway, under 7.2-15, 7.2-41, 7.2-42 or 7.2-43,
  or under 7.5-1 when the only fault is a span past the last row, which veraPDF cuts short. On
  1500 random irregular grids, every one failed a 7.2 rule except 94 of the 994 with such a span.
- Cell IDs or `/Headers`. Several generators put an ID on every cell and no `/Headers` anywhere.
  Allowing IDs alone would reach more tables in at least two files. It is not done yet: those
  tables have not been looked at.
- A `TH` in the middle of the table, or a corner `TD` before the column headers.
- Cells that are not `TH` or `TD`, and nested tables.

### Time

The text of all candidate tables is read in one pass over the file, because pdfminer parses the
file again on each call. With one 2x2 table per page the pass takes 0.7 s for 250 pages, 2.9 s
for 1000 and 6.5 s for 2000.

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

## Rows of a single cell (2026-12-25)

Title and divider rows are often one cell that covers the whole width on the page and has no
`/ColSpan`. veraPDF then rejects the table under 7.2-42 or 7.2-43. The `table-span` pass runs
before `table-scope` and adds the `/ColSpan`.

It changes a table only if all of this holds:

- every row can be read: only `TH` and `TD` in it, no loose content, no table inside or around;
- every row other than the lone cells covers the same N columns, N is 2 or more, there are at
  least two such rows and they are half the table or more;
- each lone cell has content, all of it text of a page, no `/ColSpan` or `/RowSpan` above 1, no row span reaching into its
  row, and no `/ColSpan` from a class;
- with those cells widened to N the table is a full grid;
- the text of a lone cell has a letter, not counting `(cid:N)`, which stands for a code with no
  known character, or all its marked content shows blank text;
- the widened table passes 7.5-1 as veraPDF counts it, or `table-scope` gives it its scopes.

Otherwise nothing in the table changes. Attribute objects are copied before they are edited.

The rule about letters is there because of real files. Before it, the pass also widened totals and
counts such as `72` or `0` that stood under their own column, with the empty cells beside them
missing from the tags. Widening those says the number belongs to every column. So the pass needs
to read all of a lone cell: an object reference, content inside a form or content with no page
leaves the table as it is. Marked content that shows no text (a drawing, an image, the grey
background of a divider row) is accepted only beside text that has a letter.

The rule about 7.5-1 is there because veraPDF does not test it on an irregular table, so widening
one can make it start to fail. The project does not trade one failure for another. The pass does
not judge the headers itself: it runs the decision of `table-scope` with the cells widened and
nothing written. A table that needs those scopes is only repaired if `table-scope` runs after,
so skipping that pass while keeping this one can leave 7.5-1 failures.

### Data

325 PDFs of up to 400 pages: 22 cells in 17 tables of 6 files (727f1df5, 7fdc0665, 821f27be,
cd143a03, d827fca1, f449afe8). 727f1df5, 821f27be, cd143a03 and d827fca1 stop failing 7.2-42 and
7.2-43, and d827fca1 stops failing 7.5-1. 7fdc0665 and f449afe8 fail 7.2-42 or 7.2-43 less. No
rule fails more often in any of the six.

Without the rule about 7.5-1 and the rules about what a lone cell holds, it was 40 cells in 23
tables. Each of those 40 rows was drawn on its page and looked at on 2026-12-25; the cell covers
the row in all of them. The 22 are among them.

33a5e343, 896ce4bf and b4bf62f1 are left as they were. Their divider or footnote rows are tagged
`TH` where `table-scope` cannot give a scope.

### Limits

- A title with no letter, such as a bare year, is left alone.
- A lone word or a value with a unit (`12 kg`, `N/A`) that belongs to one column, with the other
  cells missing from the tags, would be widened. No such case was found.
- A drawing or an image in the same marked content as text is not seen.
- The pass reads the tags and the letters of the lone cells. It does not look for ruled lines.

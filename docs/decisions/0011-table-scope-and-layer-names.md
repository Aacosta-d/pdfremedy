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
- on each page, the visible text of a lone cell starts where the first column's text starts or
  before it, is wider than the column it starts in, or is centred on the table's text (and is not
  in line with a later column);
- the widened table passes 7.5-1 as veraPDF counts it, or `table-scope` gives it its scopes.

Otherwise nothing in the table changes. Attribute objects are copied before they are edited.

The rule about letters is there because of real files. Before it, the pass also widened totals and
counts such as `72` or `0` that stood under their own column, with the empty cells beside them
missing from the tags. Widening those says the number belongs to every column. So the pass needs
to read all of a lone cell: an object reference, content inside a form or content with no page
leaves the table as it is. Marked content that shows no text (a drawing, an image, the grey
background of a divider row) is accepted only beside text that has a letter.

The rule about where the text starts is there because of a course catalog (68d19a7e, 504
pages). Its tables have number, title and credits, and the second line of a long title is tagged
as a row of its own with the empty cells missing: "Learning", "Seminar", "Function". The text
starts where the second column does. The columns are placed from the other rows on the same
page. If the first column or every later one shows no text there, the table is left alone. Edges
up to 5 points apart count as in line.

The rule about 7.5-1 is there because veraPDF does not test it on an irregular table, so widening
one can make it start to fail. The project does not trade one failure for another. The pass does
not judge the headers itself: it runs the decision of `table-scope` with the cells widened and
nothing written. A table that needs those scopes is only repaired if `table-scope` runs after,
so skipping that pass while keeping this one can leave 7.5-1 failures.

### Data

All 334 PDFs of the corpus: 44 cells in 33 tables of 12 files (0f550678, db5b845b, 345eba6a,
99b37b27, 68d19a7e, d827fca1, f449afe8, 2bbaae3c, 821f27be, 7fdc0665, cd143a03, 727f1df5). Every
row with visible text was drawn on its page and looked at on 2026-12-25, and the cell covers the
row. A few of the 44 are blank.

The files of up to 400 pages were measured first, and that hid the wrapped lines. Before the rule
about where the text starts it was 56 cells in 45 tables; the 12 cells that it drops are all
wrapped lines of 68d19a7e.

727f1df5, 821f27be, cd143a03 and d827fca1 stop failing 7.2-42 and 7.2-43, and d827fca1 stops
failing 7.5-1. 7fdc0665 and f449afe8 fail 7.2-42 or 7.2-43 less, with no rule failing more often. In
68d19a7e, 7.2-42 goes from 8 to 4 and 7.2-43 stays at 10: the tables with a wrapped line are left
whole.

The bench run `2026-12-25-b2dacb4` is from before that rule and shows 1 and 1 for this file. It was
measured again alone with the rule: 4 and 10, every other rule as in the run, and no regression.

33a5e343, 896ce4bf and b4bf62f1 are left as they were. Their divider or footnote rows are tagged
`TH` where `table-scope` cannot give a scope.

### Limits

- A title with no letter, such as a bare year, is left alone.
- A lone word or a value with a unit (`12 kg`, `N/A`) that belongs to one column, with the other
  cells missing from the tags, would be widened. No such case was found.
- A drawing or an image in the same marked content as text is not seen.
- A wrapped line of the first column, tagged as a row of its own, starts where a title would and
  is widened. No such case was seen. The size and line spacing do not tell them apart: a real
  divider of f449afe8 sits as close to the row above as a wrapped line would.
- A title that is indented, or centred but in line with a later column, is left alone.
- The pass does not look for ruled lines or shading.

## Spans from ruling lines, and empty rows (2026-12-25)

Some tables draw their merged cells with borders, and the tags leave the `/ColSpan` out. The
drawing then says how wide each cell is. `table-span` uses it when the lone-cell way does not
apply.

The vertical lines of a page are read with the shape rules of `artifacts-graphics`, from every
painted path, tagged or not: thin lines and rectangles, corner squares, and the sides of stroked
rectangles. Pieces within 1 pt of each other that meet are one line. A line crosses a row when it
covers the box of the row's text, give or take 2 pt, because that box holds the whole font size.

A table gets spans only if all of this holds:

- the boundaries of all rows make one set of columns, and every row spans it from the first to
  the last;
- every row with text is on one page and has exactly one space between lines for each cell, with
  the text of each cell inside its own space;
- no line stops inside a row;
- a row with no text is already complete, or takes the spans of the nearest rows with as many
  cells above and below it, which must agree;
- no cell has a `/RowSpan`, and none has a `/ColSpan` that says something else;
- the table is then a full grid, is not nested, and passes the 7.5-1 check above;
- every cell holds only marked content of pages and object references.

Only `/ColSpan` is written. No cell is added or removed.

### Empty rows

Excel exports often start a table with a `TR` that has no cells, which veraPDF counts as a row of
zero columns. Such a row is removed when it has no kids, `/ID`, `/Alt` or `/ActualText`, the only
reference to it in the whole file is its parent's, and the table is then a full grid (with any
spans added).

The empty row may be the only reason veraPDF looks at a table whose tags are wrong in another
way, so removing it must not hide that. The row stays, and the table is reported, unless:

- at least two rows are left: in 99390040 and ac2467be calendar weeks are tables of two rows, the
  first empty, where one date has a `/ColSpan` of 5, and one row alone is always a full grid;
- no cell has a `/RowSpan`: it may cover the empty row, and without that row a cell below could
  slide into the gap;
- no row left is a single cell with a `/ColSpan` that neither this pass nor the ruling lines show.

### Data

The 41 corpus files that failed 7.2-42 or 7.2-43 in run `2307b5d`, with all passes and
`--declare`: no rule fails more often than in that run, and there is no visual, text, structure or
qpdf regression.

- Ruling lines: 04907e59, 206106ae, 612dd5ea, 1d2355b2 and 5b1f8150 get spans, in 16 tables.
  All five stop failing 7.2-42. Every table they changed was compared with its page on
  2026-12-25, and the spans match what is drawn.
- Empty rows: 28832ba9, 7fa52c71 and 89ffd74b fail 7.2-42 once less each. 99390040, ac2467be and
  d02ca8cc are reported and left as they were, because fewer than two rows would be left.

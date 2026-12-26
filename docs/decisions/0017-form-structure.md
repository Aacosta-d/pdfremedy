# 0017. Form fields in the structure tree

Date: 2026-12-25. Status: accepted.

## Problem

PDF/UA-1 wants every visible form field inside a `Form` element (7.18.4-1), and a `Form` with no `Role` attribute holding only the field's object reference (7.18.4-2). In the bench of 2026-12-25, 32 files failed one of the two. Three of them are untagged, so there is no tree to fix.

## Decision

A pass `form-struct`, after `link-struct`, with the same preconditions: a tagged document, a `/ParentTree` that reads completely, a `/RoleMap` that leaves `/Form` alone. The shared tree code moved from `link-struct` to `_structtree`; `link-struct` behaves as before. No page content, field data or `/Tabs` is written, so pages render as before. Hidden fields and fields outside the crop box are left alone.

It does five things, in this order.

### A field listed under something that is not a Form

- If exactly one `Form` element already holds the field's `/OBJR`, only the `/ParentTree` entry is wrong. It is pointed at that element. In one Word export (`51a13bcd`) 17 fields are listed twice, in a `Form` and in a table cell, and the entry names the cell.
- Otherwise a new `Form` takes the `/OBJR`'s place in its element. Directly in `Table`, `TR`, `THead`, `TBody`, `TFoot`, `L` or `LI` this would break the table or the list, so the field is reported.

### A field that is not in the tree

The page has to show where it is read. Glyph positions and MCIDs come from pdfminer, as in `link-struct`.

- Text under the field (blanks count), all of one element: the field goes there.
- Else the nearest text to its left on the same line (at least half of the glyph height within the field's height): right after that marked content. With nothing on the left, right before the nearest text on the right.
- Table cells: when the text is in a cell and the row has one cell with no content between it and the text on the other side of the line (or the row end), the field goes into that cell.
- An empty `Form` exactly at the place is filled.
- Word wraps the blank of a "Name: ____" line in an element whose `/ActualText` is a space. A field inside it would be hidden by that replacement text, so it goes right beside the element. Any other replacement text holds the field.

The field is reported and left out when the page does not settle it:

- the same marked content has text before and after the field, so the place is inside a sequence;
- no text on its line;
- a field already in the tree lies between it and the text;
- the text is untagged, or belongs to more than one element;
- the field is more than two lines tall and more than one line of text is beside it;
- more than one empty cell could be its own;
- it would end up read in the wrong order with another field of the same line.

A field with another field between it and the text on its left is held, even if text on its right could take it. Otherwise a second run, after that other field had been placed, could decide differently.

Captions above or below a field are not used in this version. Of the 66 fields held for having no text on their line, 16 have text of a single marked-content sequence directly below them and none above, 10 the same above and none below, 15 have text on both sides, 1 has several sequences on one side and 24 have none.

### A Form that holds more than one field, or content

Only fields: the element keeps the first and each other field gets a new `Form` after it. A `Form` with `/Alt`, `/ActualText` or `/E` is left alone, since one description cannot be shared out.

Fields and content: the content stays in the same order, beside the fields. Each run of marked content becomes a `P` (under the root, `Document`, `Part`, `Art`, `Sect`, `Div`) or a `Span`, each field gets its own `Form`, and child elements move out as they are. The `/ParentTree` follows every moved MCID and field.

The files with this shape (Word exports) have on the `Form` an empty `/T` and a layout `/A` whose `/BBox` is the area of the text, not of the field. So the old element is the one that goes on holding the first run of text: `/A`, `/T`, `/C` and `/ID` stay with it and nothing is lost. A `Form` with content and no field becomes a `P` or `Span`; one with only child elements becomes a `Div`.

### Empty Form elements

When every field of the document is in the tree, a `Form` with no `/K`, no `/Alt`, `/ActualText`, `/E` or title, and not named by the `/ParentTree`, stands for nothing. It is removed, and its `/ID` leaves the `/IDTree`. While a field is missing, empty elements stay, because one of them may be its place.

## How far the text may be

Text on the same line can belong to another column. Over the 25 fields placed beside text in the corpus, the distance from field to text, in line heights of that text, was at most 1.0 for 19. The others: a row of labels (Shipping, Tax, Tip, Total) 1.0 to 3.3 from their fields, a column of radio buttons 6.9 from the word "Other", and one field at 11.1 from the blank of another field, with its own caption right under it. That last one was wrong to place, although the order happened to come out right. So:

- text further than 8 line heights is not a label;
- text further than 1 line height is not one either when other text sits directly above or below the field (within 1.5 line heights);
- when the text on the left is further than 1 line height and the text on the right is not, the field goes before the right one.

One placement became a hold. The other 24 were compared with the page images and none is wrong. Rulings and boxes between field and text are not looked at.

## Limits

- A document with more than 10,000 fields, or more than 20 million field-by-character comparisons, has its loose fields reported.
- The reading order around a placed field is that of the source's own tags. Some sources order their tags unlike the page, and the field follows its text.

# 0017. Form fields in the structure tree

Date: 2026-12-25. Status: accepted.

## Problem

PDF/UA-1 wants every visible form field inside a `Form` element (7.18.4-1), and a `Form` with no `Role` attribute holding only the field's object reference (7.18.4-2). In the bench of 2026-12-25, 32 files failed one of the two. Three of them are untagged, so there is no tree to fix.

## Decision

A pass `form-struct`, after `link-struct`, with the same preconditions: a tagged document, a `/ParentTree` that reads completely, a `/RoleMap` that leaves `/Form` alone. The shared tree code moved from `link-struct` to `_structtree`; `link-struct` behaves as before. No field data or `/Tabs` is written, and page content only to cut a run of text at a field, so pages render as before. Hidden fields and fields outside the crop box are left alone.

It does five things, in this order.

### A field listed under something that is not a Form

- If exactly one `Form` element already holds the field's `/OBJR`, only the `/ParentTree` entry is wrong. It is pointed at that element. In one Word export (`51a13bcd`) 17 fields are listed twice, in a `Form` and in a table cell, and the entry names the cell.
- Otherwise a new `Form` takes the `/OBJR`'s place in its element. Directly in `Table`, `TR`, `THead`, `TBody`, `TFoot`, `L` or `LI` this would break the table or the list, so the field is reported.

### A field that is not in the tree

The page has to show where it is read. Glyph positions and MCIDs come from pdfminer, as in `link-struct`. pdfminer reads the source file. If an earlier pass rewrote the content of one of those pages (`tag-basic` does), it reads a copy of the document as it is now, saved once in memory. Before this, the first run after `tag-basic` found the text untagged and only a second run added the field.

- Text under the field (blanks count), all of one element: the field goes there.
- Else the nearest text to its left on the same line (at least half of the glyph height within the field's height): right after that marked content. With nothing on the left, right before the nearest text on the right.
- Table cells: when the text is in a cell and the row has one cell with no content between it and the text on the other side of the line (or the row end), the field may belong to that cell. See "An empty table cell" below.
- An empty `Form` exactly at the place is filled.
- Word wraps the blank of a "Name: ____" line in an element whose `/ActualText` is a space. A field inside it would be hidden by that replacement text, so it goes right beside the element. Any other replacement text holds the field.

The field is reported and left out when the page does not settle it:

- the same marked content has text before and after the field and cannot be cut (see below);
- no text on its line and no usable caption;
- a field already in the tree lies between it and the text;
- the text is untagged, or belongs to more than one element;
- the field is more than two lines tall and more than one line of text is beside it;
- more than one empty cell could be its own, or the table does not show whether the field is in the empty cell or in the cell with the text;
- it would end up read in the wrong order with another field of the same line.

A field with another field between it and the text on its left is held, even if text on its right could take it. Otherwise a second run, after that other field had been placed, could decide differently.

When there is no text on the line, or it is too far away, a caption above or below may settle it (see below).

### A Form that holds more than one field, or content

Only fields: the element keeps the first and each other field gets a new `Form` after it. A `Form` with `/Alt`, `/ActualText` or `/E` is left alone, since one description cannot be shared out.

Fields and content: the content stays in the same order, beside the fields. Each run of marked content becomes a `P` (under the root, `Document`, `Part`, `Art`, `Sect`, `Div`) or a `Span`, each field gets its own `Form`, and child elements move out as they are. The `/ParentTree` follows every moved MCID and field.

The files with this shape (Word exports) have on the `Form` an empty `/T` and a layout `/A` whose `/BBox` is the area of the text, not of the field. So the old element is the one that goes on holding the first run of text: `/A`, `/T`, `/C` and `/ID` stay with it and nothing is lost. A `Form` with content and no field becomes a `P` or `Span`; one with only child elements becomes a `Div`.

### Empty Form elements

When every field of the document is in the tree, a `Form` with no `/K`, no `/Alt`, `/ActualText`, `/E` or title, and not named by the `/ParentTree`, stands for nothing. It is removed, and its `/ID` leaves the `/IDTree`. While a field is missing, empty elements stay, because one of them may be its place.

## An empty table cell

Being the only empty cell of the row is not enough. In a row "Name | (empty)" whose second column starts far to the right, a field next to "Name" is in the first column. So the left and right edges of the text in the same two columns of the other rows decide. Only rows with as many columns count (`/ColSpan` included), and only cells that cover one column.

- The field is in the empty cell's column if it starts no more than a line height left of that column's text. If it is not the last column, it must also start before that text ends and stop before the next column's text.
- It is in the column of the text if it ends within the reach of other rows' text in that column, or if it starts there and ends before the empty column's text starts. Ending before that text alone shows nothing, because amounts are often right-aligned in a column that starts further left. For an empty cell left of the text, it starts at or after the left edge of other rows' text in the text's column.
- In the first case the field goes into the empty cell, in the second it stays with the text. If both or neither hold, it is reported.

This assumes that text in a column starts at or near its left edge. In a column of centred or right-aligned text a field can be reported that a person would place. None of the 29 corpus files measured has a field that uses this rule: the 20 fields that end up in a cell are all in a cell that has its own text.

## A field inside a run of text

"Name ____ Date ____" is often one marked-content sequence, so there is no place in the tree between "Name" and "Date". The sequence is cut in the page content: `EMC` and a new `BDC` with the same tag, the same properties and the next free MCID. The element lists the parts in order, with the `Form` between them, and the page's `/ParentTree` array gets the new MCIDs. This is the only thing the pass writes into a page.

- Characters left of the field's centre on its line, and all lines above, stay before it, as do blanks and underscores under it. The rest goes after. If the page does not draw them in that order, or the cut would fall inside a word, the field is held.
- A cut between two text-showing operators only adds marked content. A cut inside a `Tj` or `TJ` writes it as two operators that show the same bytes one after the other; this needs a simple font or `Identity-H`/`V`, so that a character is a known number of bytes. `'` and `"` are not cut.
- Exports from Word and Acrobat often open the sequence before `BT` and close it after painting the lines, `BDC BT .. ET re f EMC`, and a sequence may not cross a text object. Then each text object gets its own sequence inside it, and each stretch of painting between them one of its own, all listed in the same element in order.
- The `/ParentTree` array is padded up to the new MCIDs, so one large number must not decide its size: a page is not cut when its MCIDs run past 100,000, or more than 64 past the amount of marked content that the content, the tree and the array have.
- Held: replacement text (`/ActualText`, `/Alt`, `/E`) on the sequence or the element, a sequence the tree lists more than once (a second listing would keep pointing at the first part only), other marked content or XObjects inside it, a content stream shared with another page, a place where `q`/`Q` do not balance, and a page on which pdfminer and the content do not count the same characters.

In the 8 corpus files with a cut, 12 pages were rewritten. All render pixel for pixel as before (pdftoppm, 100 dpi), and `pdftotext` (with and without `-layout`) and pdfminer extract the same text.

## How far the text may be

Text on the same line can belong to another column. Over the 25 fields placed beside text in the corpus, the distance from field to text, in line heights of that text, was at most 1.0 for 19. The others: a row of labels (Shipping, Tax, Tip, Total) 1.0 to 3.3 from their fields, a column of radio buttons 6.9 from the word "Other", and one field at 11.1 from the blank of another field, with its own caption right under it. That last one was wrong to place, although the order happened to come out right. So:

- text further than 8 line heights is not a label;
- text further than 1 line height is not one either when other text sits directly above or below the field (within 1.5 line heights);
- when the text on the left is further than 1 line height and the text on the right is not, the field goes before the right one.

One placement became a hold. The other 24 were compared with the page images and none is wrong. Rulings and boxes between field and text are not looked at.

## A field over a drawn box

A check box is often drawn as a character of the page, with its label beside it, and the source does not always read the two together. In one corpus form (and its twin from another year) the tree reads the box of "Tuition statements" before the heading "2026 - 2027", so the field would be heard a line away from its label. When the text under a field is a mark with no letters or digits, and there is text right beside it, the tree must read no other words between the two; otherwise the field is held. In the corpus this holds one field in each of those two files and nothing else.

## A caption above or below

A signature line often has its label under it and nothing beside it. Such a field is read at its caption: right after a caption above it, right before a caption below it. All of this has to hold:

- the text above and below the field, within 1.5 line heights and overlapping its width, belongs to one marked-content sequence. With two sequences, either could be the caption;
- a caption below is within 1.0 line height. In the corpus such captions sit 0.3 to 0.4 away, and the one found at 1.3 was the next paragraph;
- the field's part of the caption line (parts are separated by gaps wider than a line height) has words and reaches at most half the field's width past either side of it;
- the fields of one line of the page take their captions from the same side. A single field whose sequence has one part above and the next one below goes between the two, which is the same place seen from either;
- no two fields take the same part;
- a caption above is not in a table cell, because a column heading names cells further down.

One sequence often holds the captions of several columns, or of the whole block ("Host Department Head     Date"). It is cut at the field's part, as described above, and the same reasons hold the cut.

In the corpus 11 fields are placed this way, 7 of them in one form where one sequence holds every label of the address block. All 11 were compared with the page images and none is wrong. Most signature blocks stay held: between two rows of fields, the label under one row is also the text above the next, and the distances (0.3 under, 1.0 over in one form, nearly 0 over in another) do not separate the two safely. A rule that lets the unambiguous rows of a page decide for the others would place more of them. It is not used, since it infers one field's caption from another's.

## Limits

- A document with more than 10,000 fields, or more than 20 million field-by-character comparisons, has its loose fields reported.
- The reading order around a placed field is that of the source's own tags. Some sources order their tags unlike the page, and the field follows its text.

## Asking a person (2026-12-27)

Some held fields are obvious to a person looking at the page. `review` asks about them: "Which text comes just before this field when the page is read aloud?"

A field is asked when it is held because the page does not show which text is its label: two pieces of text above or below could be its caption, the text there is not clearly a caption, the fields of its row have captions on different sides, there is no text on its line or it is too far away, the field is beside several lines, another field lies between it and the text, the text there belongs to two elements, the tree reads other text between a box and its label, or the field would be read in the wrong order with a neighbour. A field held for the structure itself (untagged text under it, replacement text that would hide it, marked content listed twice, no `/ParentTree` array) is not asked.

The choices are at most 8 tagged sequences of the page with words, the nearest to the field first picked, then listed in the order of the tags. A sequence is offered only if a `Form` can go right after it: one element owns it and lists it once, and the checks of the automatic placement pass. Two choices with the same text also say on which side of the field they are and, on the same side, which is closer.

An answer is the field's id and the text: its MCID and the first 8 hexadecimal digits of the SHA-256 of its words. The number alone could mean other text if another version of pdfremedy tags or cuts the file in another way. When the words do not match, the answer is not applied. The id is the field's fingerprint; a field with several widgets, such as a radio group, has one id per widget, because each button has its own label. The MCID is counted after the runs of text have been cut. The cuts do not depend on the answers, and an answers file belongs to one exact input, so `review` and `fix` see the same numbers.

`fix` places the answered fields first and then the others. A field that the program places after the same text goes before an answered field that is read later on the page, as in `Name [first] [last]`. A person's placement is not undone when it reads in the wrong order with another field of the line; an automatically placed neighbour is taken out instead, and the report says to check the answer. An answer that no longer fits is not guessed at: the field is held and reported.

On four corpus files (15 questions), answers chosen from the page pictures took 7.18.4-1 from 7 to 0, 3 to 0, 3 to 1 and 4 to 1 failed checks, with no other rule worse. In one of them, an answer that named a sequence which the tags read after the next label pushed two automatically placed neighbours out: the choice is about reading order, and the tags of the source can disagree with the page.

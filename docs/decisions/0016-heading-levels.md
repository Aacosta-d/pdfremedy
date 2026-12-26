# 0016. Heading levels that are never used

Date: 2026-12-25. Status: accepted.

## Context

veraPDF rule 7.4.2-1 fails in 36 of the 334 corpus files (run `2026-12-25-b2dacb4`). Most fixes
for it mean deciding which level a heading should have. One part does not: a document that never
uses some level, such as one with only H2 and H3.

## What veraPDF 1.30.4 checks

Read from its profile and Java classes, for PDF/UA-1:

- The rule is tested on every element whose standard type matches `H[1-9][0-9]*`, walking the
  structure tree depth first. A heading fails if its level is more than one above the level of
  the heading before it. Before the first heading the level is 0.
- The standard type comes from `/S` and `/RoleMap`. With a mapping, it is the first PDF 1.7
  standard type after the name, even if the name is standard itself. H1 to H6 are standard, so an
  `H7` is not a heading to this rule.
- `/NS` is not used for PDF/UA-1.

## Decision

The `heading-levels` pass takes the levels a document uses, in order, and calls them 1, 2, 3 and
so on. Headings of one level stay equal and a lower one stays lower, so the nesting the author
gave is kept. It changes a document only if:

- some level is missing from the ones in use;
- after renumbering, no heading fails 7.4.2-1;
- the first heading, the one that becomes H1, shows text on its page with at least one letter,
  and that text is not only web or e-mail addresses;
- there is no `/H`, `H0`, `H7` or higher;
- no standard type is mapped to another one in `/RoleMap`;
- every namespace is the standard one of PDF 1.7 or 2.0, with no role map of its own, and an
  element with `/NS` has a type that `/RoleMap` leaves as it is;
- the whole structure tree can be read: no element twice, no nested arrays, no unknown objects.

For a custom type, the pass changes the `/RoleMap` entry that names the level. For a standard
`H1` to `H6`, it changes `/S`. It touches nothing else. It adds no note when it does nothing,
because veraPDF reports the rule itself.

The rule about text is there because an H1 that says nothing would make veraPDF pass and hide a
true fault: the document still has no main heading. Only the first page the heading is on is read,
within the work limits of ADR 0008. A file can put one heading on hundreds of pages, and reading
them all took 442 MB for a 40 KB file with 200 pages. Text that cannot be read, is inside a form or
has no page counts as not proven. `/ActualText` and `/Alt` are not read.

It runs before `title`, which writes a title from the only H1 (ADR 0005), so that `title` sees
the final levels.

The standard namespaces have to be accepted because Office and Acrobat exports add a PDF 2.0 one to
PDF 1.7 files, and 2 of the 11 files below have one. `H1` to `H6` are headings in both, so both
readings agree.

### Other places that name a heading

- `/ClassMap` and attribute objects hold attributes by class and owner. A class can be called
  `H2`, but that is a class name, and it does not depend on the element's type.
- Bookmarks can point to an element (`/SE`). The element is the same object.
- The marked content in the page (`/H2 <</MCID 0>> BDC`) keeps its old tag. The level of an
  element comes from the structure tree, and the pass does not rewrite page content.
- PDF/A asks for nothing about which levels are used.

## Data

All 334 corpus files: 11 change. Of the other 25 that fail the rule, 19 use every level from 1
to their deepest, one still fails after renumbering, one is left because of an `/H` or a level
above 6, and four because of the rule about text:

| File | First heading |
|---|---|
| 7c65b2d9 | a single space, the only heading in 41 pages |
| 0b0ffe21 | empty, above the real title, which would have become H2 |
| 086725c4 | empty |
| 20c9d754 | the web address in the letterhead, its only heading |

With all passes run with and without this one, 7.4.2-1 goes from failing to passing in all 11 and
no rule fails more often. One of them (aaac3ba6) then passes every automated check.

One title is new, "Replacement Diploma Request" (e37a43f6), which is the heading at the top of
the page. Because of it, that file also stops failing 7.1-9 and 7.1-10.

The first pages of the 11 files, and pages with headings further in, were drawn and compared with
the tags on 2026-12-25. Renumbering made no file's outline worse. Two outlines were poor before
and still are, because the pass keeps what the author tagged:

- 3486b7ef had four headings at H4 and now has four at H1, although the first is the title of the
  other three.
- ff7ef92b tags a field label ("FEE PAID") as a heading.

## Limits

- A missing level can be meant. A file that is an extract of a longer document may start at H2
  on purpose. The standard still asks for H1 first.
- Skips in a document that uses every level (1, 2, 4, 3) are left alone.
- The pass cannot tell whether a heading is a heading. Only the first one is asked to have text,
  so a later heading can be empty (aaac3ba6 has two).

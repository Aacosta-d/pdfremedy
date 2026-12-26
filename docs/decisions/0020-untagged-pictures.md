# 0020. Pictures with no tag

Date: 2026-12-26. Status: accepted.

## Problem

veraPDF rule 7.1-3 wants all content to be tagged or marked as an artifact. 109 corpus files fail it. 43 of them have no structure tree, which this decision does not cover. Only 11 files are held back by this rule alone.

In a tagged document, `artifacts-graphics` leaves images, shadings and forms with no mark alone. A logo and a chart look the same to the tool, so a person decides: describe it, or mark it as decoration.

## What is asked

An item is one operator of a page's own content that is outside any marked content that covers it: `Do` of an image or of a form, an inline image, or `sh`. A form with text is not asked, because one answer would turn its text into a picture or hide it. The report counts those. A form that holds tags, or that cannot be read, is left alone.

One question covers the same object that looks the same wherever it is painted: same size and direction, same page rotation, same cut by the clipping path, same opacity and blend mode. A stencil and a drawing also have to be painted with the same colours, and a drawing with the same lines. A drawing with no resources of its own is compared with what it takes from the page.

When the look cannot be known, each copy is asked on its own: a shading, a clipping path that is not a plain rectangle or comes from text, a soft mask set by the page, a pattern as the colour, or content in an optional content layer. A clip that leaves the whole picture does not count, so a page-sized clip changes nothing. An object too large to compare is skipped and the report counts it. `review` and `--answers` run the same code, so the fingerprint a person answered is the one looked up again.

When the object is painted on several pages at the same place (within 1 point), it is page furniture. A description is written on the first of those pages and the other copies become artifacts. At different places, each copy gets its own `Figure`. Questions whose cut-outs render the same are joined into one, except page furniture, whose hint is only true of itself.

## Writing

Decorative wraps the operator in `/Artifact BMC ... EMC`. A description wraps it in `/Figure` marked content with a new MCID, adds a `Figure` element with `/Alt` and `/BBox`, and adds it to the `/ParentTree`. The new MCID is above every number used by the content, the `/ParentTree` array or the tree.

A picture is written everywhere it appears or not at all. The reasons for leaving it are reported.

## Where the figure goes in the tree

Only grouping elements (`Document`, `Part`, `Art`, `Sect`, `Div`, `NonStruct`) are opened. The figure goes after the last block that starts above the middle of the picture, or before the first block if none does. A page with no tagged content is placed between the pages around it.

A description is refused when:

- the tree does not read every block above the picture before every block below it;
- the content next to it continues on a later page or started on an earlier one;
- the picture has no known place (a shading with no clipping path);
- the document has no language;
- the picture holds artifact marks, which cannot sit inside tagged content;
- the structure tree is damaged, or the page numbers its marked content too far apart (the `/ParentTree` array would be padded up to that number).

Both answers are refused for a page that shares its content stream with another page, or that cannot be rewritten and read back the same.

## Limits

- Placing looks at vertical position. A layout in columns is refused when the tree does not read it from top to bottom, and can be placed one block off when it does.
- Paths (lines and curves) are not asked.
- Nobody has checked a described picture with a screen reader yet.

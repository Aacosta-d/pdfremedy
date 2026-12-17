# 0006. Decorative graphics and links in the structure tree

Date: 2026-12-17. Status: accepted.

## Context

Phase 3 targets two veraPDF rules in tagged PDFs:

- **7.1-3**, content that is neither tagged nor marked as an artifact. After Phase 2 it fails in 218 of 333 PDFs, 164 of them tagged.
- **7.18.5-1**, links that are not inside a `Link` structure element. It fails in 22 PDFs, 3,624 links.

The plan (D4) proposed three passes: `artifacts-running` for headers, footers and page numbers, `artifacts-graphics` for decoration, and `link-struct`. It also proposed taking the MCID of tagged headers out of the tree. Before writing code we measured the corpus. The scripts read the first 40 pages of each PDF and track, for every character, path and image, whether it sits inside marked content with an MCID, inside an artifact, or in neither.

## What the corpus shows

**Untagged content in the 280 tagged PDFs:**

| Kind | Items | PDFs |
|---|---|---|
| Straight lines at most 2 pt thick | 22,955 | 103 |
| Filled rectangles at most 2 pt thick | 13,153 | 43 |
| Filled rectangles whose area holds only tagged text | 5,364 | 108 |
| Filled rectangles with no text inside | 702 | 34 |
| Rectangles behind untagged text | 403 | 8 |
| Curves (not straight lines or rectangles) | about 850 | 13 |
| Images | 64 | 9 |
| Text lines in the header or footer band (top or bottom 8%) | 148 | 19 |
| Text lines in the body | 2,556 | 27 |

The first three rows are borders, rules, underlines and cell or box shading. They make up 95% of the untagged items.

Headers and footers are mostly solved already: 93 tagged PDFs mark them as artifacts and 35 tag them as content. Untagged header or footer text appears in 19 PDFs. In most of them it is the title block of a form ("Office of the Registrar", "Name Change Form"), which is content, not a running header. Repeated page numbers or running headers appear in about 4.

**Links that fail 7.18.5-1:**

| Case | Links |
|---|---|
| The link's structure parent is a `Reference` element, not `Link` (Word exports tables of contents this way) | about 2,574 |
| The link has no `/StructParent`, so it is not in the tree | about 568, 441 of them in one PDF |

## Decisions

### `artifacts-running` is not in v0.1

The corpus gives it about 4 PDFs to work on. Doing it safely means following text positions through the content stream (`Tm`, `Td`, `T*`, font sizes) to match each text operator with a header line. Header-looking text in this corpus is often content, such as a form's title block. The pass moves to v0.3, together with tagging untagged PDFs, where every header needs a decision anyway.

### Tagged content is never turned into an artifact

The plan proposed removing the MCID of tagged headers from the tree. That changes something a person or an authoring tool decided, and it removes text that a screen reader reads today. No pass does this. Phase 3 only marks content that is not tagged and not an artifact, which assistive technology following the tags does not read today, so nothing it reads changes.

### `artifacts-graphics`

Tagged documents only. In page content streams, a painted path that is outside any marked content becomes `/Artifact` marked content only when it is one of:

1. a straight line (two points), stroked, at most 2 pt across;
2. a filled rectangle at most 2 pt across;
3. a filled rectangle that has text inside its area, where all of that text is tagged.

Everything else stays as it is and is counted in the report: rectangles with no text (they can be chart bars or form boxes), curves (logos, charts, line plots), images, shadings, paths behind untagged text, and anything inside a Form XObject. A chart that is not tagged keeps failing 7.1-3, so its missing alternative text stays visible to whoever checks the file.

How the content is changed:

- `/Artifact BMC` goes right before the first operator that builds the path and `EMC` right after the operator that paints it. Neighbouring decorative paths share one sequence if only color or line-style operators sit between them. A sequence never contains `q`, `Q`, `BT`, `ET`, `Do`, `BI` or marked-content operators.
- Clipping paths (`W n`) and unpainted paths (`n`) are not content and are left alone.
- The page gets one new content stream, compressed. If its content was shared with another page, only this page's reference changes.
- Positions come from tracking `cm`, `q` and `Q`. Text positions for rule 3 come from pdfminer, moved into default user space with the same transform the `link-contents` pass uses. If the two cannot be matched for a page, that page is left alone.
- No `/Type /Pagination` subtype. These are layout artifacts.

### `link-struct`

Tagged documents with a `/ParentTree` only. For each link annotation:

- **Parent is not `Link` after role mapping**: a new `Link` element goes between the parent and the `OBJR`. It takes the `OBJR`'s place in the parent's `/K`, and the annotation's `/ParentTree` entry points to it. Nothing is removed.
- **No `/StructParent`**: the pass finds the structure element that owns the text under the link, through the MCIDs on that page and the page's `/ParentTree` array. It adds a `Link` element holding an `OBJR` right after the marked content of that text, gives the annotation a new `/StructParent`, adds it to the `/ParentTree` and raises `/ParentTreeNextKey`. If there is no tagged text under the link, or the text belongs to more than one element, the link is reported and left alone.
- **`/StructParent` missing from the `/ParentTree`, but an `OBJR` in the tree points to the annotation**: the entry is added.
- The link's text stays where it is: the new `Link` holds only the `OBJR`. Moving the text into the `Link` would often mean splitting marked content that also holds other text. That is a bigger change and is left for later.
- The `/ParentTree` is edited with pikepdf's `NumberTree`, so keys stay ordered and the tree stays balanced. If the tree cannot be read completely, the pass changes nothing.

### Changes to the bench

- **New structure check**: every annotation with a `/StructParent` must resolve, through the `/ParentTree`, to an element whose `/K` holds an `OBJR` for it. A higher count of broken ones after a pass is a regression, like orphan MCIDs.
- **Manual review**: the plan asks for 20 PDFs reviewed by hand with 0 false positives. For graphics, a script draws the paths each pass marked onto the rendered page, and a person looks for any that carry meaning. The screen reader check stays with the person (D9).

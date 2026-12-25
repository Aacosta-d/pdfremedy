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

## Results (2026-12-18)

`bench/results/2026-12-18-b31d87b-*.json`, all eight passes, 72 dpi, no `--lang` or `--title`. Compared with the six-pass run of 2026-12-16 (`bench diff`):

| | Six passes | Eight passes |
|---|---|---|
| PDFs failing 7.1-3 after the fix | 218 | 144 |
| 7.1-3 failed checks after the fix | 427,063 | 408,403 |
| PDFs failing 7.18.5-1 after the fix | 38 | 26 |
| 7.18.5-1 failed checks after the fix | 3,624 | 498 |
| Files improved or fixed | 262 | 279 |
| PDFs that pass every automated check | 7 | 7 |

No regression of any kind (visual, text, structure including `broken_annot_refs`, qpdf, rules) and no errors. Compared with the six-pass run, no rule gained a failed check; the 10 files that show rule 5-1 after the fix are the same unmasked files described in ADR 0005. 17 files went from unchanged to improved.

- **7.1-3:** `artifacts-graphics` changed 135 files. 74 PDFs no longer fail the rule. The count of failed checks falls only 4%, because the pass leaves untagged text, images and charts alone on purpose and veraPDF counts each of those too. The pass reported 76 files with paths left alone.
- **7.18.5-1:** `link-struct` changed 14 files; 12 no longer fail the rule and 2 still have links that fail it. Of the 498 links still failing, 482 are in 16 PDFs with no structure tree, where there is nothing to attach a `Link` to. The other 16 are in 10 tagged PDFs; the pass reports 15 of them (no tagged text under the link, or text in several elements).
- Before any fix the bench finds 38 PDFs failing 7.18.5-1, not the 22 in the survey above, because the survey looked only at tagged PDFs.
- No new file passes every check.
- The two slowest files, catalogs of 2,008 and 2,663 pages, took 72 and 76 minutes in the bench, within the 7,200 s limit. Most of that is the bench's own text extraction. The passes themselves took 6 and 30 minutes on them, 1 to 2 minutes more than with six passes.

## Empty cells of shaded rows (2026-12-23)

Rule 3 marks a filled rectangle that holds tagged text. In tables with shaded rows, the empty cells of those rows are rectangles of their own with no text, so they were left alone. In nine catalogs they were the last thing that failed besides the identifier. A rectangle with no text is now an artifact too when all of this holds:

- it belongs to a run of rectangles side by side (at most 0.1 pt apart), with the same top and bottom within 0.1 pt and the same colour space, colour and ExtGStates;
- every one of them is only filled. An outlined empty box can be a field to fill in or a checkbox;
- at least one of them holds tagged text and is an artifact by rule 3, after the other rules had their say;
- another such run of the same colour on the page has the same left and right ends, to the point. Tables with alternate rows shaded have this. Labelled bars of a schedule or a chart end where their value says.

The rule applies to 140 rectangles, all in those nine files. Drawn on their pages, the ones looked at were empty cells of a "Hours" column. Known limit: a schedule in which two labelled bars of the same colour have equal ends is taken for a table.

The bench run of 2026-12-24 (`bench/results/2026-12-24-8af03cc-*.json`: 0 regressions, 64 of 333 files pass) used a looser first version of this rule: no twin row, and gaps up to 1 pt. The nine files were then fixed again with the rule above. All nine still have no failed checks, and the same text and pixels as their originals.

The run `bench/results/2026-12-24-aceaca1-*.json` uses the final rule: still 0 regressions and 64 of 333 files. One other file differs from the looser version: `ce146166` keeps 406 failures of 7.1-3 instead of 337.

## Corners, invisible boxes and frames (2026-12-25)

In several files the only failures of 7.1-3 left were three shapes. `artifacts-graphics` now marks them:

- **Corners.** A filled `re` at most 2 pt on both sides that covers or adjoins (gap at most 0.1 pt) an end of a rule the pass marks, or of one already in `/Artifact`, or that touches two or more such rules. Squares touching each other count as one. It is kept only if the rules it hangs from are in the end. A square along the middle of a single rule stays, because it can be a point of a timeline or a dot plot; a first version marked those. A group of more than 8 different squares touching each other counts as a drawing. A dot with no line stays. The stricter condition loses none of the 160 corners in the corpus.
- **Invisible rectangles.** A `re` only filled with DeviceGray, DeviceRGB or DeviceCMYK white, with nothing painted under it (see the allowance below), and no ExtGState that changes blend mode, alpha, soft mask, overprint or transfer. ICC, Separation and remapped device spaces do not count as white. If anything was painted before it, no character may be over it. It changes no pixel, so the other guards do not apply and it is not a "path left alone" for its neighbours, nor a line of a pattern. When the pass cannot tell (a shading or an unreadable box earlier on the page, too many comparisons), the rectangle is treated as visible.
- **Frames.** One `re`, only stroked, more than 12 pt on both sides, with at least 3 non-blank characters inside, all tagged. A checkbox with one tagged mark stays.

Corners and frames are still left alone next to a graphic.

The comparisons these rules make (paint under white boxes, text over them, corners against rules) have a budget of 20 million for the whole document, on top of 2 million per page. Once it is spent, white boxes count as visible and no square is a corner; the other rules go on. The most any corpus file uses is 360,733. A hostile file of 60 pages that spends the whole budget takes about 10 s longer to analyse than before these rules (32 s against 23 s). `tag-basic` does not track paint and pays nothing.

The allowance for "nothing under it" is 0.15 pt in both directions. It started at 0.1 pt, which missed white cells that overlap the grey row beside them by 0.12 pt. A strip of 0.15 pt is 1/480 of an inch, it carries nothing, and marking a shape as an artifact never changes what is drawn. Corner contact stays at 0.1 pt.

Measured on the 271 tagged files of the corpus with at most 300 pages (of 334), old pass against new:

| Newly marked | Shapes | Files |
|---|---|---|
| Corners | 160 | 7 |
| Invisible rectangles | 114 | 12 |
| Frames | 4 | 4 |
| Rules and row shading the other guards no longer drop because of the above | 54 | 10 |

No shape the old pass marked is lost. The 105 pages with newly marked shapes, in 23 files, render pixel for pixel as before at 72 dpi.

Going from 0.1 to 0.15 pt added 24 invisible rectangles, all blank white cells, in 4 files.

Of 14 files chosen for these shapes, 12 have no untagged path left. One (`4938a6da`) has a 2.016 pt underline with no line to hang from, and one (`f6fabb17`) a 2.4 pt bar with no text.

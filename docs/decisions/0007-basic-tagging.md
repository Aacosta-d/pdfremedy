# 0007. Basic tagging of untagged PDFs

Date: 2026-12-18. Status: accepted (design); thresholds to be set from corpus measurements before release.

## Context

After the eight passes of v0.1 (`bench/results/2026-12-18-*.json`), failed checks other than rule 7.2-34 went from 517,881 to 424,109, an 18% drop. The plan's launch threshold is 30%. 7.2-34 is left out because it counts every piece of text in an unknown language and alone made the total drop 47%.

Of the 424,109 checks that remain, 309,855 (73%) are in the 54 PDFs that have no structure tree at all, 16% of the corpus. In those files rule 7.1-3 counts every text run and every drawing, because nothing is tagged. No pass that works on tagged files can reach the threshold. The user chose to bring part of v0.3 forward: tag untagged PDFs conservatively, so the tool helps with the files that need it most.

The 54 untagged PDFs:

- 50 have real text and 4 are scans or have no text. Scans need OCR, which stays out of scope (OCRmyPDF exists).
- Producers: Acrobat or Distiller 14, other 11, Word 10, LaTeX 9, InDesign 4, scanners 3, Google Docs 2, unknown 1.
- 35 have one or two pages (forms, notices). Five have more than 200 pages and hold most of the failed checks.

Separately, one 2,663-page tagged catalog (`d6f50d66`) still had 67,122 failed 7.1-3 checks because `artifacts-graphics` hit its per-document operator budget and skipped 2,639 pages. That is a performance bug, not a design question; it is fixed first, on its own.

## Why this is risky

A structure tree tells a screen reader what each piece of the page is and in what order to read it. A tree with the wrong order, or a heading that is really a bold sentence, misleads the reader more than having no tags, where the reader at least falls back to the visible text. Untagged PDFs come from many tools, with columns, sidebars, tables and forms. The design is built around refusing whenever the answer is not clear.

## Decisions

### What gets tagged

A new pass, `tag-basic`, runs only on PDFs that have no `/StructTreeRoot`, have real text, have a valid `/Lang` (from the file, detection or `--lang`), and pass every gate below. It builds, per page in page order:

- `P` for each text block.
- `H1` to `H6` only where a line is clearly a heading: larger or bolder than the body text by a measured margin, short, and followed by body text. Levels come from distinct heading sizes in the whole document, at most three levels, so a level is never skipped (rule 7.4.2-1). When in doubt, `P`.
- `L` / `LI` / `Lbl` / `LBody` only for consecutive lines that start with the same bullet character or with a number sequence that goes up by one.
- `Figure` for each image and for each drawing that is not decorative. No alternative text is invented: the report asks for it, and rule 7.3-1 keeps failing so the gap stays visible.
- Artifacts: running headers, footers and page numbers (the plan's D4 rules, now with a whole document to compare: same position and text on at least half the pages, page numbers that go up by one), and decorative paths under the `artifacts-graphics` rules.
- Tables are not tagged as `Table` in this version. A table tagged with wrong rows and columns is worse than none. Text inside a ruled grid becomes `P` per cell in reading order, and the report names the page as having a table that needs a person.
- Form fields and links are put in the tree as `Form` and `Link` elements next to the text they sit on, using the same approach as `link-struct`.

It then sets `/MarkInfo /Marked true`, the `/ParentTree`, `/StructParents` on each page and `/ParentTreeNextKey`.

### Reading order: content order, verified

The block order is the order of the text in the content stream, which is the order the authoring tool wrote it. Word, LibreOffice, Google Docs and LaTeX write single-column text in reading order. The pass checks that this order agrees with the page layout:

- Blocks must go top to bottom, left to right within a column, with no jump back up the page, except into a new column.
- Columns are accepted only when they are clean: two or three columns of similar width with a clear gutter, read fully one after the other.
- Anything else (text placed out of order, interleaved columns, text boxes over other text, rotated text) and the page is **not** tagged. If any page of a document is refused, the whole document is left untagged, since a half-tagged file fails anyway and confuses readers. The report says which pages and why.

### How the content is changed

- Each block's text operators are wrapped in `BDC` with an MCID. Text operators are matched with the characters pdfminer reports for them by recording, while pdfminer interprets the page, which operator produced each character. The operator sequence pikepdf parses must match the one pdfminer saw; if it does not, the page is refused.
- A text operator whose characters belong to two blocks cannot be split without rewriting the string, so the two blocks are merged into one `P`. If that would merge a heading into a paragraph, the page is refused.
- Nothing visible changes: only marked-content operators are added, and the bench checks pixels and text as for every other pass.

### Gates measured on the corpus before release

Each threshold (heading size margin, column gutter width, share of pages allowed to be refused) is set from measurements on the 50 untagged PDFs that have text, written into this ADR, and checked by:

- A review tool that draws each block on the rendered page with its order number and tag, for a person to look at. Every untagged corpus PDF the pass tags is reviewed this way before release.
- The user's screen-reader review (D9) on at least 10 of them.
- The bench: 0 regressions as before, plus the structure checks (no orphan or dangling MCID, every annotation reference resolves).

### Order of work

1. Performance: let `artifacts-graphics` finish large documents (a per-page budget instead of one per document, and a faster scan), then rerun the bench.
2. `tag-basic` with `P`, artifacts and `Figure` only; measure how many of the 50 files pass the reading-order gates and look at every result.
3. Headings and lists, each behind its own gate and review.
4. Forms and links inside newly tagged files.
5. Processing a folder (`fix dir/ -o out/`) with an HTML report for non-technical staff.

Launch when, measured honestly (without 7.2-34, and with every gate in place), failed checks are down at least 30% with 0 regressions. If the gates refuse too many files to get there, we report that and decide again; the gates are not loosened to hit the number.

## Changes after the first measurement (2026-12-18)

A read-only version of the plan (blocks, reading-order gates, figures and artifacts, nothing written) ran over the corpus. 11 of the 50 untagged files with text passed every gate, covering 60 of their 1,841 pages, and four of those 11 are copies of the same calendar. Two refusals made up most of the rest, and the review images showed a third problem. The user decided the three changes below.

1. **Margin text drawn first.** In 7 small files, the footer, date or page number is drawn before the body, so the content-order rule refused the page. A block can now be placed by its position on the page instead of its place in the content stream when it is a single line of at most 120 characters inside the top or bottom margin band. If that text repeats as a running header, footer or page number, it becomes an artifact as before. Body text keeps every order rule.
2. **Text inside a form XObject.** The two largest untagged files (452 and 449 pages, about 132,000 of the failed checks left) were refused only because Acrobat drew a small header or footer inside a form. Marked content around the operator that draws a form covers everything the form draws, so the whole form can be wrapped in one mark: one block, or an artifact when it repeats as a running header or footer. A form whose text would fall into more than one block still refuses the page. The same form object drawn on one page as a running artifact and on another as content also refuses those pages.
3. **Lines and shapes next to text.** Every path the `artifacts-graphics` rules did not call decorative became a `Figure`, which gave 82 empty figures on a ruled calendar and made a page frame a figure. Now these become artifacts:
   - straight lines and other line-like thin paths,
   - rectangles with text inside,
   - frames and borders that enclose text.

   The shape, pattern and neighbourhood rules of `artifacts-graphics` still apply. Curves, shapes made of several subpaths, and anything the neighbourhood rule groups with a graphic that was left alone stay `Figure`: chart bars, the axes next to them, QR codes, logos. A chart is never hidden, even when it has labels. The review tool checks this on the calendar and on at least one page with a chart before any tags are written.
4. **Two narrow path rules, found on the calendar.**
   - A filled strip thicker than 6 pt counts as a bar and stays `Figure`, so horizontal chart bars are never read as the strips of a frame.
   - A short straight piece, at most 2 pt thick, that lies on the same line as a border already marked as an artifact and within 1 pt of it joins that border. This is one round only: a piece that joined does not pull in others. The pattern and neighbourhood rules still win, so a QR code next to a table keeps its squares.

## Results of step 1 (2026-12-18, `bench/results/2026-12-18-372ae64-*.json`)

`artifacts-graphics` now has an operator budget per page (1,000,000) with a cap per document (60,000,000), builds operands only for the operators that read them, and checks the text of one page at a time. The pdfminer character cap per document went from 300,000 to 12,000,000. The 2,663-page catalog is read in full (2,663 pages instead of 24) in about 16 minutes, with a memory peak of 1.1 GB.

Full bench with the eight passes: 0 regressions of any kind, 0 errors, 274 files improve and 5 pass PDF/UA-1. Only 5 files changed compared with the previous run, and none got worse.

Failed checks without rule 7.2-34 go from 517,881 to 352,863, a 31.9% drop (it was 18.1%). That number passes the launch threshold, but it should not be read as success: one file does most of it. The catalog alone went from 67,122 failed 7.1-3 checks to 6,328. Leaving out the five largest files (1,849 to 2,663 pages), the drop is 14.8% (13.4% before step 1). The number of PDFs that fail 7.1-3 did not change (218 to 144, as before). So the work on untagged files continues: the threshold counts checks, and checks are dominated by a few long documents.

## Second measurement and the inline-fragment rule (2026-12-18)

With the changes above, 13 of the 50 untagged files with text pass every gate, covering 62 of 1,841 pages. Four of the 13 are copies of one calendar, so there are 10 distinct documents. Form text is no longer a reason to refuse (1,795 form blocks are planned now), but the two 450-page files are still refused, on about 520 pages, for "jumps back up the page" and "text overlaps other text". The cause is list labels ("a.", "b.") drawn after the item's text, in its hanging indent.

The reading order of a tagged PDF is the order of the structure tree, not the order of the content stream, and a block can list its marked-content pieces in any order. So:

- A fragment (at most 4 non-space characters on one line, contiguous in the content stream) that sits on a line of another block (overlapping the line's band by at least half its height) and covers no other glyph is attached to that line and ordered by its x position within the line. This covers list labels, superscripts and stray punctuation. A fragment that covers another glyph is text on text, and the page is still refused.
- A block whose pieces need reordering is split into one marked-content unit per line where needed. A unit never crosses BT or ET and never splits an operator; if it would have to, the page is refused.
- A single rotated line of at most 120 characters in the left or right margin, outside the body text, becomes a `P` at the end of the page. Any other rotated text still refuses the page.

Third measurement, with the fragment rule: 4,537 fragments attach on 700 pages and refused pages fall from 1,300 to 605 of 1,841, but the same 13 files are accepted. The two 450-page files now have 35 refused pages each (organisation charts set in rotated text, form text in more than one block, some overlap). The rule that one refused page leaves the whole document untagged stays: in a tagged PDF, screen readers read the structure tree and can skip content that is not in it, so tagging 415 of 450 pages would hide the other 35. Step 2 goes on with the 13 files.

## Writing the tags (step 2b, 2026-12-18)

The pass `tag-basic` runs after `lang` and `title`. When every page of an untagged file passes the plan, it adds only marked-content operators to each page and writes the structure tree. Before writing it checks each page: the sequences are balanced and nest with BT/ET and with marked content already in the file, no path is cut, every painting operator is inside one sequence, and removing the added operators gives back the original instructions exactly. If any page fails, the document is left as it was.

Decisions made while writing and reviewing the output:

- **Facing-page footers.** A footer that sits in one place on the odd pages and in another on the even pages (225 and 224 of 449 pages in one file) was half artifact, half `P`. A footer now counts as running furniture when it appears at one fixed place on at least 90% of the odd pages, or of the even pages, with at least 3 pages.
- **Existing marked content that does not nest.** One file (`a2961704`, 26 pages) already has marked content that interleaves with its text, so new sequences could not nest. It was refused until 2026-12-22; see "Existing marked content" below.
- **Tiny drawing pieces.** The four calendar copies would each have had 77 empty `Figure` elements: border pieces of 0.5 by 2.6 pt, 14 pt away from the border the join rule accepts. A page is now refused when a `Figure` would be a single path smaller than 6 pt in both directions. Marking them as artifacts would break the rule that only recognised shapes become artifacts; leaving them would make a screen reader announce 77 empty graphics. A QR code drawn as small squares also refuses its page.
- **Figures by position.** A logo at the top of a page was drawn last and came 38th in the reading order. A `Figure` now goes right before the first block whose top is below its own top.
- **Rules that grow when content is tagged.** Tagging makes veraPDF test `Figure` elements for alternative text (7.3-1, never evaluable before) and test a broken font at every use in tagged text (7.21.7-1 and 7.21.8-1, 1 to 15 checks in one file, with byte-identical glyph data). The bench counts these as unmasked, not as regressions: 7.3-1 only when 7.1-3 went from failing to passing, and the two font rules only when they already failed before. Their checks still count in the totals.

Corpus result: with the `/Lang` the files have or the `lang` pass detects, 5 of the 50 untagged files with text are tagged (6 with `--lang en`). 19 files lack a language the `lang` pass is confident about, and no language is guessed. Every tagged file keeps pixel and text identity, has no orphan or dangling MCID, and its 7.1-3 failures go to 0. Known limit: on `682de3c8` the double-line page frame is still a `Figure`, read first; why its pieces miss the frame rule is not yet known.

## Results of step 2 (2026-12-18, `bench/results/2026-12-18-6554444-*.json`)

Full bench with the nine passes: 0 regressions of any kind, 0 errors. `tag-basic` tags 5 of the 50 untagged files with text, and `link-struct` and `artifacts-graphics` then also work on 3 of them, because they now have a tree. The bench counts as unmasked, not as regressions: 7.3-1 in 3 files (6 checks, Figures without alternative text) and 7.21.7-1 and 7.21.8-1 in one file (15 checks each, see above).

Without rule 7.2-34, failed checks drop 32.5% (517,881 to 349,727); it was 31.9% after step 1. Without the five largest files, the drop is 15.6% (14.8% after step 1). PDFs that fail 7.1-3 go from 144 to 139 of 333.

Most untagged files are refused, and that is by design. The largest group (14 files by first reason, 1,045 pages) already has marked content around painted content, which a new tree cannot nest with safely. The two 450-page files are among them. The target is met on the total of checks, but on per-file counts tagging moves little, and that should be said whenever the 32.5% is quoted.

Marked content already present in untagged files (measured on the 54): `/Span` in 7 files (2,642 sequences, almost all around body text), `/Artifact` in 9 files (1,891 sequences; only 10 hold text, all in the top or bottom band), `/P`, `/H1`, `/Figure` and others in a few files, and no optional content (`/OC`) anywhere. Keeping the producer's `/Artifact` sequences as they are and tagging around them would be safe, but every file with them is refused anyway, by `/Span` around body text or by the reading-order gates (the two 450-page files keep 35 refused pages each). So the rule that refuses a page with marked content around painted content stays as it is. (Replaced on 2026-12-22, see "Existing marked content" below.)

## Headings and lists (step 3, 2026-12-18)

`tag-basic` now writes `H1` to `H3` and `L` > `LI` > `Lbl` + `LBody`. The rules as built, after two independent reviews and a look at every tagged page:

- A heading is at most 2 lines and 120 characters, does not end like a sentence, has one size, is the only block on its row (so a bold table header is not a heading), and is followed in reading order by a paragraph or list at the body size. It is at least 1.15 times the body size, or bold at the body size with a body that is not bold. A bold body-size heading needs space above it and must start at the column edge or be centred.
- In the top and bottom margin bands, text placed by position is never a heading, and body-size text is a heading only when it is centred in its column (a title). Repeated running headers are artifacts before this rule is reached.
- A block is split at a bold line only when that line starts the block or has extra space above it, so a bold sentence inside a paragraph does not become a heading.
- Levels come from the three largest heading sizes in the document; smaller ones stay `P`. Levels are clamped so none is skipped (rule 7.4.2-1). A title wrapped over two blocks of the same class and alignment is one heading, still within 2 lines and 120 characters.
- A list needs 2 or more items with the same bullet, or ordinals going up by one (`*` and `-` need 3 items and never in the bottom band), aligned labels, and continuation lines indented to the item text. A list never crosses a page. A label that shares an operator with its text gives an item with `LBody` only. Nested lists stay inside the outer item's body.
- If a page cannot be written with this structure, it is written with paragraphs only; if that fails too, the document is left alone.

On the tagged files: 11631f88 gets `H1`, six `H2`, one `H3` and a numbered list; 7b963da5 three `H1` and 8 lists with 31 items; 66332bb1 and b06f9a22 one `H1` and a list each. Two real titles stay `P` because a subtitle, not body text, follows them (682de3c8, the Appendix A title in 7b963da5). That is the cautious side. Checkbox lists (☐) are not recognised and stay `P`.

## Forms and links in newly tagged files (step 4, measured 2026-12-18)

`link-struct` needs a `/ParentTree`, which `tag-basic` now writes, so it already puts the links of newly tagged files into the tree: in the step 2 bench it changed 14 files instead of 11. Of the 5 tagged files, only one still fails an annotation rule (7.18.5-1, one link that `link-struct` reports as pending), and none has form fields. A new pass for forms and links in tagged files has nothing to work on in this corpus, so step 4 ends here; the one link stays in the report for a person.

Bench with headings and lists (`bench/results/2026-12-19-4a420e2-*.json`): 0 regressions, 0 errors, and the same failed-check totals as step 2 (32.5% fewer without 7.2-34; 15.6% without the five largest files). Headings and lists improve what a screen reader gets from the 5 tagged files, but veraPDF does not count them. PDFs that fail 7.4.2-1 stay at 36, so no heading level is skipped in the new trees.

## Existing marked content (2026-12-22)

Until now a page with marked content around anything painted was refused. That was the first reason for 14 of the 50 untagged files with text (1,045 pages). The rule is now narrower:

- Still refused: content with an MCID, optional content (`/OC`), sequences that are not balanced, and properties that cannot be read.
- `/Artifact` sequences stay as the producer wrote them. What they paint is left out of the plan, and no new sequence with an MCID may hold or cross one. Text in them is trusted only in the top and bottom 12% of the page, where headers and footers go; anywhere else the page is refused, so body text is never dropped in silence.
- A sequence that carries meaning (any standard structure type, such as `/Span` or `/P`, or any sequence with `/ActualText`, `/Alt`, `/E` or `/Lang`) must end up whole inside one new sequence, or hold the text of a single element. If it holds a drawing or image the plan would mark, or text of several elements, the page is refused.
- Other sequences (`/Layer`, `/PlacedPDF` and similar) are containers, and new sequences may sit inside them.
- Some producers open a sequence outside `BT` or `q` and close it inside. That is left as it was. Each new sequence must still nest with everything around it.

These rules read the page's own content. A form or image with an `/OC` entry is refused. Marks inside a form are not checked, as before.

An independent review of the first version found that it merged blocks held by one sequence before the reading-order check, which let a wrong order through. That merge was removed: existing marks never change how blocks are built or ordered.

No existing operator is removed, moved or changed, and no other gate was relaxed.

Result: with a language given, the plan accepts 7 of the 50 files instead of 6. The new one is `a2961704` (26 pages): failed checks go from 56,420 to 95 with `--lang en`, its text is identical, and its 88 ligatures with `/ActualText` sit inside their paragraphs. The reading order was checked by eye on all 26 pages. Of the other 13 files, 4 have MCIDs and 9 now stop at a later check: overlapping text, reading order, rotated text or tiny drawing pieces. The two 450-page files are among them, with 34 refused pages each. So this reason hid other reasons, and the gain is one file.

Bench (`bench/results/2026-12-23-f485100-*.json`): 0 regressions, 0 errors. It covers 332 of the 334 files. The other two are catalogs of 2,663 and 2,008 pages that are already tagged, so `tag-basic` does not touch them; their figures come from the 2026-12-19 run. With no `--lang`, 6 of the 50 files are tagged (5 before) and PDFs that fail 7.1-3 go from 139 to 138. Without rule 7.2-34, failed checks drop 37.9% (32.5% before), and 22.6% without the five files with the most pages (15.6% before). `a2961704` is the only file whose veraPDF result changed, so both jumps come from that one file.

Known limits seen in `a2961704`: strikethrough lines of tracked changes become `Figure` elements (6 in 26 pages), because lines through text are never taken for decoration, and on page 14 the white page background joins one of them. A bulleted list on page 1 stays inside one `P`.

## Splinters where table rules meet (2026-12-23)

Some calendars draw a table cell by cell and fill each junction of the rules with a separate piece, 0.5 to 0.7 pt wide and 0.5 to 2.6 pt long. Each was a "drawing too small to tell apart from a border", and the page was refused. A drawing is now part of a border when all of this holds:

- it is a single filled rectangle, at most 1 pt on its short side and 3 pt on its long side (strokes never count: their box leaves out the line width);
- its centre line is within 0.5 pt of the centre line of a border already taken as an artifact (a decorative path, or a line of an artifact drawing, longer than it is thick and at most 6 pt thick), and it does not run across that border;
- an end of the border lies inside the piece or within 1 pt of it.

The last condition matters for meaning. A point on a number line or a tiny bar on an axis sits in the middle of a line, and stays refused. A mark that small exactly at the end of a rule would be taken for part of it. Tests cover each limit from both sides, and QR modules, chart and map points, a drawn ellipsis, a full stop and an accent.

Result: with a language given, the plan accepts 11 of the 50 untagged files with text (7 before), and no file is lost. The four new ones are copies of one calendar. Their failed checks go from 876-905 to 1 each, the missing PDF/UA identifier, which is not added to tags made by a machine (ADR 0009). Known limit: a section header row and the first label under it become one `P`.

Bench (`bench/results/2026-12-23-16f9ce6-*-declare.json`, 332 files, the two largest catalogs from the 2026-12-19 run): 0 regressions, 0 errors. With no `--lang`, 11 of the 50 files are tagged (6 before), because the language of these five is now detected (ADR 0005). Together with that change and the identifier (ADR 0009), failed checks without rule 7.2-34 drop 40.2% (37.9% before), and 25.6% without the five files with the most pages (22.6% before). 19 files changed their veraPDF result and none got worse.

### Tried and not adopted

`31fd01b6` (452 pages) and `0e739d62` (449) hold 132,357 of the failed checks that remain, and each was refused for 34 pages. Three rules were built and measured on them:

- Comparing text on text by line instead of by block. It removed false overlaps, but those pages then failed the reading-order check.
- Tagging a form that draws an organisation chart as one `Figure`. 19 of the 27 charts passed.
- Keeping a list label ("h.") from absorbing the lines under it. With all three, `31fd01b6` still had 9 refused pages.

None of them made a file pass, and a wrong `Figure` hides its text from a screen reader. So none was added. Accepting these files would mean tagging pages whose order is not proven, which is what the pass exists to avoid.

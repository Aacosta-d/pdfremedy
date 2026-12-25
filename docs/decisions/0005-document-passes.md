# 0005. Document-level passes

Date: 2026-12-15. Status: accepted.

## Context

Phase 2 adds the first fixes: `lang`, `title`, `marked`, `tabs-order`, `cidset` and `link-contents`. Each one runs alone, is idempotent, and does nothing when it is not sure. The zero-pass baseline (`bench/results/2026-12-15-51d2f2c-none.json`) gives the numbers below: PDFs, out of 334, where the rule fails.

| Pass | veraPDF rules | PDFs failing |
|---|---|---|
| `lang` | 7.2-34, 7.2-33, 7.2-2, 7.2-22, 7.2-21, 7.2-30, 7.2-25 | 71 for 7.2-34 |
| `title` | 7.1-9, 7.1-10, 7.1-8 | 160, 145, 33 |
| `marked` | 6.2-1 | 62, of which 54 have no tags at all |
| `tabs-order` | 7.18.3-1 | 28 |
| `cidset` | 7.21.4.2-2 | 159 |
| `link-contents` | 7.18.5-2, 7.18.1-2 | 171 |

## Decisions

### Order and dependencies

Passes run in a fixed order: `lang`, `title`, `marked`, `tabs-order`, `cidset`, `link-contents`.

`lang` goes first because the others depend on it. PDF/UA-1 wants a known language for the document title and for annotation text (7.2). Adding a title or a link description to a document with no language trades one failure for another. So `title` writes metadata and `link-contents` writes descriptions only when the document has a valid `/Lang`. Otherwise they change nothing and the report says to run again with `--lang`.

### `lang`

- Order of preference: the user's `--lang`, then a valid existing `/Lang`, then detection.
- A valid existing `/Lang` is never replaced by detection. `--lang` does replace it, because a person decided.
- Detection splits the text into chunks, classifies each one with py3langid, and writes a language only if there is enough text and nearly all chunks agree. Mixed or short text is reported, not guessed. A wrong language makes a screen reader mispronounce the whole document.
- Lists, calendars and directories seldom reach that confidence, so a second rule covers them (below).
- Only the primary subtag is written (`en`, not `en-US`), since the text does not show the region.
- The thresholds are checked against the corpus files that already declare a language.

The second rule runs only when the first one abstains, and only for English and Spanish, the two languages with a word list. It accepts the language when all of this holds:

- every chunk votes for it (`pcm`, Nigerian Pidgin, counts as English, because the model often says it for English lists);
- the whole sample classified at once gives that language, with probability 0.6 or more;
- at least 5 different words of its list appear, they are 3% or more of all words, and each quarter of the text has one;
- words typical of French, German, Portuguese, Italian, Dutch, Catalan, Galician, Hmong, Haitian Creole, Somali, Tagalog, Vietnamese, Turkish, Polish and the other of the two number at most 2% of the list words;
- no more than 2% of 150-character windows are another language with probability 0.3 or more.

Data: 14 corpus files that declare nothing and were abstained on. Negatives were built from translated man pages and message catalogs in 20 other languages, generated calendars, lists of foreign names under English headings, English mixed with other languages, codes, source code and junk. The word, quarter, foreign-word and window conditions each removed wrong answers. The 0.6 floor removed none, and is kept as a margin below the lowest wanted case (0.66). The window threshold started at 0.8 and was lowered to 0.3 after a fresh set showed English mixed with Croatian and with Kinyarwanda getting through. On a last set of 6,086 negatives, not used for tuning, the rule was wrong once: Python source code was called English.

On the corpus, 224 of 259 declared files are now detected (192 before), all in agreement, and 10 of the 14 are detected as English. The other four still abstain: `248ce5dc` (job titles and names, two listed words), `34cab298` (times and dates), `8026ad8f` (too many words that look foreign) and `ed3c6f54` (a quarter with no listed word).

Limits:

- A pure calendar with no running words is often classified as `pcm` as a whole, and then it stays abstained.
- A language with no word list is noticed only through the windows. A small amount of it, or text the model is unsure about, can slip through.
- The negatives share sources and generators, so they are not independent samples.
- Both rules can still call a document English when up to about a third of its lines are in another language.

An independent review then tried about 8,000 texts and led to these changes, made after the 6,086 negatives above were run:

- The second rule called English some programs that were mostly in Hmong, which the model does not know. Words of seven languages common in US schools were added to the foreign list.
- The first rule wrote `pcm` for English calendars and for some bilingual ones. `pcm` is now never written.
- The first rule called lists of names Polish, Vietnamese or Turkish. A language other than English or Spanish now needs 30% of its cased words in lower case. Lists of names had 0 to 11%, and prose in French, German and Polish 55 to 91%. Mail and web addresses are left out of the count, since a school directory is full of them in lower case.

### `title`

- Keep a good existing title, from `dc:title` or `Info/Title`. Placeholders such as `Microsoft Word - doc1.docx`, `untitled` or a bare file name do not count.
- Otherwise the user can give one with `--title`. If one block of text at the top of page 1 clearly stands out, the report suggests it, but the tool does not write it, except in the case described under "A title from the only main heading".
- The first version did write it. Reading the 74 titles it took from page 1 in the corpus, about a quarter were wrong: "Texas", "AGENDA", "FLORIDA STATE UNIVERSITY", "Ripple Geometric Pattern". veraPDF accepts any of them, because it checks that a title exists and not that it fits. A wrong title also hides the problem from the next person who checks the file.
- If `dc:title` has entries in several languages, a good one written by a person is never ignored because the default entry is a placeholder.
- `dc:title` and `Info/Title` are kept equal, other XMP content is preserved, and `DisplayDocTitle` is set. Malformed XMP is left alone and reported.

### `marked`

Set `/MarkInfo /Marked true` only when the structure tree has content and all text on the pages is already inside marked content. `Marked` tells readers to trust the tags. If part of the text is untagged, setting it can hide that text from a screen reader. Being inside marked content is not enough: the structure tree must reference that MCID on that page.

### `tabs-order`

Set `/Tabs /S` on pages with annotations, only in tagged documents. Structure order means nothing without a structure tree.

### `cidset`

Remove `/CIDSet` from CID font descriptors. It is optional in PDF 1.7 and deprecated in PDF 2.0, and it does not affect rendering. A missing one passes and a wrong one fails. The exception is PDF/A-1, which requires it for subset fonts, so files that claim PDF/A-1 are skipped.

### `link-contents`

- Applies to link annotations with no `/Contents`. Existing descriptions are never replaced.
- Use the text under the link. If there is none, use the URL. If there is neither (an internal link over an image), report it.
- Text with unmapped glyphs is not used.
- Words are taken whole. A word belongs to the link if at least half of its letters are inside the link area.
- A link that wraps is often stored as several annotations with the same target. Adjacent pieces get the same, complete description. Otherwise one link reads as "schedule of deferred" and then "examinations".
- Leader dots from tables of contents are dropped, and ligatures such as "ﬁ" are written as letters.
- It runs on untagged documents too. The plan limited all link work to tagged ones, but only the `Link` structure element (Phase 3) needs a structure tree. The description does not.

### Files that are rejected

Exit code 3, nothing written: signed files, files that need a password, encrypted files whose permissions forbid changes, and files over the size or page limits. A signature counts only if it has a value. In the corpus, 16 files set `SigFlags` and none is signed, so the flag alone is not enough. Signature values are looked for in the form fields and in the page annotations. If the form is too deep to search completely, the file is rejected, since a signature could be hidden there.

### Hostile files

Work is bounded by counting, not by a clock: decoded stream size, operators, and how many times nested forms are drawn. A timeout would make the result depend on how fast the computer is. Over a limit, the passes that read page text change nothing and report it.

### Deterministic output

pikepdf writes a random `/ID` by default. The output is saved with `deterministic_id`, so the same input and options give the same bytes.

## Changes to the bench

- **Unmasked rules.** Some rules cannot be evaluated until another failure is fixed. A file with no metadata stream fails 7.1-8, and veraPDF then has no metadata to test for rule 5-1. Adding the metadata makes 5-1 fail for the first time, although the document got no worse. The bench lists these pairs explicitly and reports them as `unmasked`, separate from regressions and never hidden. A pair is added only with a written reason.
- **Rejected files** get their own category, `rejected`, and count in the denominators.
- **qpdf warnings** are compared without object numbers, since saving renumbers objects. The number of warnings of each kind still counts.
- **Input measurements are cached** by file hash, tool versions and settings. The input never changes between runs, and measuring it is about half of the 77 minutes. The zero-pass control never uses the cache.

## Results (2026-12-15)

`bench/results/2026-12-16-3941745-*.json`, all six passes, 72 dpi, no `--lang` or `--title`: 257 files improved, 5 now pass every automated check, 71 unchanged, 1 rejected. No regression of any kind and no errors.

- Failed checks went from 3.80 to 2.03 million, but **that total should not be used as a headline**. Rule 7.2-34 counts every piece of text in an unknown language, so it is most of the total. Without it the total goes from 518 to 446 thousand, 14% less. One 328-page catalog holds 1.5 million of the checks that remain. Counts of PDFs per rule describe the effect better.
- That catalog also holds 3,017 of the 3,041 links still without a description. It is a directory of people's names, and at this date the detector abstained on it. The second `lang` rule now detects it as English. These bench figures were measured before that rule.
- Language detection was compared with the language that 259 files already declare: 192 detected, all in agreement, and 67 abstentions (224 and 35 with the second rule, still all in agreement). Nearly all of the corpus is in English, so this says little about other languages.

## Titles in the wrong form (2026-12-23)

XMP asks for `dc:title` as a list of alternatives by language (`rdf:Alt`). In 74 of the 160 corpus files that still failed 7.1-9 it was plain text (`<dc:title>Academic Regulations</dc:title>`), with the same good title in Info. The pass read the text, found nothing to change and reported nothing. Now a good title in any other form (plain text, an attribute, another kind of list) is written again as an `rdf:Alt` with the same words, if it holds a single text. With several texts or unknown markup nothing is written, because a title could be lost, and the report asks for `--title`. On those 74 files, 37 pass every automated check after the change (none before), with 0 regressions. A placeholder in the wrong form is still reported, not kept.

## A title from the only main heading (2026-12-25)

The page-1 guess alone is wrong too often to write. A tagged file can hold a second witness: what its author marked as the main heading. `title` now writes the text that stands out on page 1 when all of this holds:

1. The structure tree has exactly one element whose role, after `/RoleMap`, is `H1` or `Title`, counting those with no text.
2. All of its content is on page 1 itself, not in a form, and some of it is in the largest font size of the page.
3. Its words are the words of the page-1 candidate, ignoring case and punctuation.

The spelling is the one of the page-1 candidate, and the report names the source. `--title`, a usable existing title and the need for a valid `/Lang` are as before. Tags written by `tag-basic` do not count, since they come from the same font sizes as the guess. A tree that is too large (200,000 items) or meets a node twice gives only a suggestion.

In the corpus all three hold in 64 files. 57 of them already have a title with the same text. In 3 more the existing title says the same in other words or is a file name. The other 4 have no title, and the text is right. None was wrong.

When there is exactly one such heading on page 1 and nothing stands out, its text is suggested, not written, if it passes the checks of a candidate. That adds 2 suggestions in the corpus.

Limit: in a catalog export the heading can be generic, such as "Policies". Those files' own titles are just as generic.

The answers form does not ask about a title written this way, the same as a title kept from the file, unless it looks wrong (ADR 0014).

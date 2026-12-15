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
- Only the primary subtag is written (`en`, not `en-US`), since the text does not show the region.
- The thresholds are checked against the corpus files that already declare a language.

### `title`

- Keep a good existing title, from `dc:title` or `Info/Title`. Placeholders such as `Microsoft Word - doc1.docx`, `untitled` or a bare file name do not count.
- Otherwise use the most prominent text at the top of page 1, only if one candidate clearly stands out. Otherwise report it.
- `dc:title` and `Info/Title` are kept equal, other XMP content is preserved, and `DisplayDocTitle` is set. Malformed XMP is left alone and reported.

### `marked`

Set `/MarkInfo /Marked true` only when the structure tree has content and all text on the pages is already inside marked content. `Marked` tells readers to trust the tags. If part of the text is untagged, setting it can hide that text from a screen reader.

### `tabs-order`

Set `/Tabs /S` on pages with annotations, only in tagged documents. Structure order means nothing without a structure tree.

### `cidset`

Remove `/CIDSet` from CID font descriptors. It is optional in PDF 1.7 and deprecated in PDF 2.0, and it does not affect rendering. A missing one passes and a wrong one fails. The exception is PDF/A-1, which requires it for subset fonts, so files that claim PDF/A-1 are skipped.

### `link-contents`

- Applies to link annotations with no `/Contents`. Existing descriptions are never replaced.
- Use the text under the link. If there is none, use the URL. If there is neither (an internal link over an image), report it.
- Text with unmapped glyphs is not used.
- It runs on untagged documents too. The plan limited all link work to tagged ones, but only the `Link` structure element (Phase 3) needs a structure tree. The description does not.

### Files that are rejected

Exit code 3, nothing written: signed files, files that need a password, encrypted files whose permissions forbid changes, and files over the size or page limits. A signature counts only if a signature field has a value. In the corpus, 16 files set `SigFlags` and none is signed, so the flag alone is not enough.

### Deterministic output

pikepdf writes a random `/ID` by default. The output is saved with `deterministic_id`, so the same input and options give the same bytes.

## Changes to the bench

- **Unmasked rules.** Some rules cannot be evaluated until another failure is fixed. A file with no metadata stream fails 7.1-8, and veraPDF then has no metadata to test for rule 5-1. Adding the metadata makes 5-1 fail for the first time, although the document got no worse. The bench lists these pairs explicitly and reports them as `unmasked`, separate from regressions and never hidden. A pair is added only with a written reason.
- **Rejected files** get their own category, `rejected`, and count in the denominators.
- **qpdf warnings** are compared without object numbers, since saving renumbers objects. The number of warnings of each kind still counts.
- **Input measurements are cached** by file hash, tool versions and settings. The input never changes between runs, and measuring it is about half of the 77 minutes. The zero-pass control never uses the cache.

# 0010. Answers from a person: `review` and `--answers`

Date: 2026-12-23. Status: accepted.

## Problem

After `fix`, 46 of the 333 corpus files fail only for a missing title and the PDF/UA identifier, and 84 have figures with no alternative text. Both need a person (ADR 0005, plan D6), and until now the only way to answer was `--title`, one file at a time. There was no way to give alternative text.

## Decision

`pdfremedy review INPUT -o review.html` runs the passes without writing any PDF and collects what is left for a person in one HTML file. The person fills it in with a browser and saves `answers.json`. `pdfremedy fix INPUT -o OUT --answers answers.json` applies the answers and nothing else.

- **One local file, no server.** It makes no network request, and a Content-Security-Policy in the page forbids them. The PDFs never leave the computer.
- **Nothing is filled in for the person.** A suggested title is shown next to an empty field with a button to use it. An empty answer changes nothing and stays reported.
- **Questions:** title, document language when it was not detected, and for each figure without alternative text a description or "decorative".
- **Answers are tied to the file.** Each entry holds the SHA-256 of the input, and each figure a fingerprint of its page and content. An answer that does not match exactly is reported and not applied.
- **Decorative** figures become artifacts, only when the element holds nothing but marked content.
- `--lang` and `--title` win over the answers file.

An answer counts as a person's decision, so a file with nothing else pending can get the identifier (ADR 0009). Tags made by `tag-basic` still never do.

## Details fixed while building

- `review` takes `--answers` too. Without it a second round could not show the pictures that appear once an answered language lets `tag-basic` run, and it would lose the earlier answers.
- Pictures are rendered with pdfium through pypdfium2 (BSD-3-Clause and Apache-2.0) in the isolated child, from the document as the passes left it, so figures made by `tag-basic` are found. The area is what the figure's marked content draws, then the `/BBox` of its Layout attributes, then the whole page, which the page says. A page with too much content, or an image over 100 million pixels, is not drawn.
- Limits: 100 pictures and 12 MB of PNG per file, 40 MB in the page, 5,000 pictures listed per file. A question never disappears because its picture does.
- The fingerprint is the element's position in the structure tree, its pages, each MCID with a digest of the instructions inside it, and the rectangles of its annotations.
- Decorative is also refused when the element has an `/ID`, when the page appears twice in the page tree, when the `/ParentTree` gives the content to another element, and when the content holds or sits inside other tagged content.
- Cut-outs are merged only when they are pixel-identical, not of one colour, and not whole pages.
- In a folder, an entry whose name matches a file with another hash is reported on that file; entries that match no file are reported in the summary, and the exit code is at least 1.

## After an independent review

- Decorative is refused under a `Link`, `Reference` or `Annot` element, and when the figure draws a form that holds tagged content or cannot be read. The question says when a picture contains text.
- A figure over several pages is never merged, and the page says that only its first page is shown.
- In `answers.json` a figure entry holds `ids`, a list, so a group of identical pictures is written once. Titles and descriptions keep U+200C and U+200D. Lone surrogates are refused.
- The image limit counts the declared pixels of everything a page can make pdfium decode (100 million per image, 200 million per page): images and their masks, inline images, tiling patterns, soft masks, Type 3 glyphs and annotation appearances. The size a JPX or JBIG2 stream declares inside itself is not read.
- If the child dies while reviewing a file, or takes longer than the time allowed, that file is asked again without pictures, once. The second try has the same time limit, so such a file can take twice as long.
- `tag-basic`'s note about figures without text is dropped once the answers have been applied; the answers step reports the figures that are left.

Known limit: when the second try takes too long as well, the file is listed as not processed and none of its questions are asked.

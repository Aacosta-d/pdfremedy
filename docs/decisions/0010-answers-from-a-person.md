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

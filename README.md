# pdfremedy

Fixes accessibility failures in PDF files from the command line. It changes only what can be
decided without guessing, and asks a person about the rest in a form that opens in the browser.

It targets PDF/UA-1, the ISO standard for accessible PDF. There is no AI and no upload: your files
stay on your computer.

**@@PASS_AFTER@@ of 333 real PDFs from 41 US public universities pass every automated PDF/UA-1 check after
`pdfremedy fix`. Before, 2 did.** No file changed how it looks or what its text says.

Status: pre-alpha. It is not on PyPI yet.

## Quick start

You need [uv](https://docs.astral.sh/uv/) (or pipx) and Python 3.11 or later.

```sh
uv tool install git+https://github.com/Aacosta-d/pdfremedy

pdfremedy check report.pdf               # what is wrong; writes nothing
pdfremedy fix report.pdf -o fixed.pdf    # writes a new file; the original stays as it is
```

Install [veraPDF](https://verapdf.org/) too if you can (it needs Java). With it, `check` lists the
failed rules and `fix` counts failures before and after. Without it `fix` still works, but nothing
confirms the result.

## A whole folder, with your answers

```sh
# 1. Collect what only a person can decide
pdfremedy review reports/ -o review.html --recursive

# 2. Open review.html, answer what you can, press "Save answers"

# 3. Fix everything and apply the answers
pdfremedy fix reports/ -o fixed/ --recursive --answers answers.json
```

The form asks for missing titles, for languages it could not detect, and for a description of each
picture that has none. You can leave questions empty. `fixed/pdfremedy-report.html` then lists, file
by file, what was fixed and what is left.

## What it fixes

- Links with no description
- Missing document language, when the text makes it clear
- Titles stored in the wrong place or in a form screen readers cannot use
- Table headers that do not say whether they belong to a column or a row
- Lines, borders and shading that a screen reader would announce as content
- Untagged documents, when the reading order can be proven on every page
- Font lists, tab order, layer names and other technical failures

When a pass is not sure, it changes nothing and says so. [The reference](docs/reference.md) explains
each pass, every option and the exit codes.

## Results

Run on 333 PDFs with no options given and no answers from a person:

| | Before | After |
|---|---|---|
@@TABLE@@

@@TEXT@@

## What it does not do

Passing the automated checks does not make a file accessible, and pdfremedy does not claim WCAG or
ADA compliance. A person still has to check the reading order, the tables and whether each
description says the right thing. It does not embed missing fonts, fix heading levels or repair
irregular tables. Signed and password-protected files are rejected.

## More

- [Reference](docs/reference.md): passes, options, folders, answers, exit codes
- [Development](docs/development.md): tests and the benchmark
- [Decisions](docs/decisions/): why each rule is the way it is, with the data
- [Security](SECURITY.md): how it handles hostile files

Apache-2.0. See [LICENSE](LICENSE).

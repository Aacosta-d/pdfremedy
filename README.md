# pdfremedy

Fixes accessibility failures in PDF files, with a desktop app or from the terminal. It changes only
what can be decided without guessing, and asks a person about the rest in a form.

It targets PDF/UA-1, the ISO standard for accessible PDF. There is no AI and no upload: your files
stay on your computer.

**93 of 333 real PDFs from 41 US public universities pass every automated PDF/UA-1 check after
`pdfremedy fix` (with veraPDF installed). Before, 2 did.** No text changed or moved out of place. In
files that did not include their fonts, letter shapes can change slightly.

Status: pre-alpha. It is not on PyPI yet, and there are no installers to download yet.

## Desktop app

Drop PDFs or a folder on the window, press Fix, answer the questions and open the corrected copies.
The app brings everything it needs, veraPDF included. You do not have to install Python or Java, and
it makes no network connections. The installer is about 135 MB and takes about 260 MB once installed.

Until there are installers, you can [build it](desktop/README.md). It has been run on Linux; the
Windows and macOS builds have not been tried by a person.

## Terminal

You need [uv](https://docs.astral.sh/uv/) (or pipx) and Python 3.11 or later.

```sh
uv tool install git+https://github.com/Aacosta-d/pdfremedy

pdfremedy check report.pdf               # what is wrong; writes nothing
pdfremedy fix report.pdf -o fixed.pdf    # writes a new file; the original stays as it is
```

Get [veraPDF](https://verapdf.org/) too if you can. With it, `check` lists the failed rules and
`fix` counts failures before and after. Without it `fix` still works, but nothing confirms the
result, and the PDF/UA identifier, which a file needs to pass, is not added.

```sh
pdfremedy setup-verapdf            # asks first; downloads veraPDF and the Java it needs
pdfremedy setup-verapdf --remove   # deletes them again
```

The files go into your own data folder, so no administrator rights are needed. If `verapdf` is
already on your `PATH`, you can skip this step.

## A whole folder, with your answers

```sh
# 1. Collect what only a person can decide
pdfremedy review reports/ -o review.html --recursive

# 2. Open review.html, answer what you can, press "Save answers"

# 3. Fix everything and apply the answers
pdfremedy fix reports/ -o fixed/ --recursive --answers answers.json
```

The form asks for missing titles, for languages it could not detect, for a description of each
picture that has none (you can also mark it as decoration), for the name of each form field that has
none, for the text a field is read after when the page does not show it, and for the reading order of
some untagged pages. You can leave questions empty.
`fixed/pdfremedy-report.html` then lists, file by file, what was fixed and what is left.

## What it fixes

- Links with no description
- Missing document language, when the text makes it clear
- Titles that are there but stored in the wrong place or in a form the standard rejects
- Title rows in a table that are not marked as covering the whole width
- Table headers that do not say whether they belong to a column or a row
- Form fields missing from the reading order, when the page shows where they belong, and field names
  stored where a screen reader does not look
- Footnotes without the identifier the standard asks for
- List items and headings nested in a way the standard rejects
- Lines, borders and shading that a screen reader would announce as content
- Missing standard fonts (Helvetica, Arial, Times, Courier, ZapfDingbats), replaced by free ones
  with the same letter widths
- Untagged documents, when the reading order can be proven, or a person confirms it, on every page
- Font lists, tab order, layer names and other technical failures

When a pass is not sure, it changes nothing and says so. [The reference](docs/reference.md) explains
each pass, every option and the exit codes.

## Results

Run on 333 PDFs with no options given and no answers from a person:

| PDFs | Before | After |
|---|---|---|
| **Pass every automated PDF/UA-1 check** | **2** | **93** |
| Links with no description | 170 | 9 |
| Text in an unknown language | 71 | 9 |
| No title in the form the standard asks for | 160 | 80 |
| Content neither tagged nor marked as decoration | 218 | 109 |
| Font lists (`CIDSet`) that do not match the font | 159 | 0 |
| Table headers with no scope | 22 | 14 |
| Fonts missing from the file | 111 | 4 |
| Skipped heading levels | 36 | 25 |
| Form fields missing from the reading order | 25 | 19 |
| Form fields with no name | 22 | 14 |

303 of the 333 files improved. In no file did the look, the text or the tag structure get worse, and
no rule failed more often. The look is compared pixel by pixel; where fonts were added, with the
original plus only those fonts.

In a test of the version before this one, which passed 92, answering every question of the form made
78 more files pass, 170 in all. It used filler
text and only files of up to 150 pages, so it shows what the checks accept, not how good the answers
are. The rest mostly need tags, or table and heading repairs that pdfremedy does not do.

Counting every failed check, the drop is 43.1% without the unknown-language rule, and 27.1% if the
five longest files are left out too. With that rule it is 90.8%, but one file accounts for 40% of
all failed checks. 11 of the 50 untagged PDFs that contain text get basic tags; the others are left
alone because their reading order cannot be proven. In 7 of those the form can ask a person for it.
The data of each run is in [bench/results](bench/results/).

## What it does not do

Passing the automated checks does not make a file accessible, and pdfremedy does not claim WCAG or
ADA compliance. A person still has to check the reading order, the tables and whether each
description says the right thing. It does not embed missing fonts other than the standard ones above
or repair irregular tables. It renumbers headings only when a document never uses some level (H2 and
H3 with no H1, say); other skipped levels stay. Signed and password-protected files are rejected.

## More

- [Reference](docs/reference.md): passes, options, folders, answers, exit codes
- [Development](docs/development.md): tests and the benchmark
- [Decisions](docs/decisions/): why each rule is the way it is, with the data
- [Security](SECURITY.md): how it handles hostile files

Apache-2.0. See [LICENSE](LICENSE). The fonts in `src/pdfremedy/fonts/` are subsets of Liberation
(SIL OFL 1.1) and Foxit Dingbats (BSD), with their licences next to them. The screens and reports use
Atkinson Hyperlegible Next (SIL OFL 1.1), made for readers with low vision.

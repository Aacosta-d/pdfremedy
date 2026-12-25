# 0015: Embed a font for the standard names

Date: 2026-12-24. Status: accepted; results of 2026-12-25 at the end.

## Why

PDF/UA-1 asks for every font to be inside the file (7.21.4.1-1). After all our fixes, 109 corpus files still fail it, more than any other rule that needs no person. In 12 of them it is the only thing left.

The missing fonts are nearly always the same few. Files by name: Helvetica 72, ZapfDingbats 38, Helvetica-Bold 34, Times-Roman 30, ArialMT 25, TimesNewRomanPSMT 23, then other styles of these and Courier. Only Trebuchet and Tahoma (4 files at most) have no free equivalent.

A file without its font has no fixed look. Each reader picks a substitute: Arial on Windows, Liberation or Nimbus on Linux, its own font in a browser. Embedding fixes one choice.

## Decision

A new pass, `fonts`, embeds a free font in place of a missing one when all of this holds:

1. The name, after normalising (`Arial,Bold`, `ArialMT`, `Times New Roman`), is on a closed list: the Helvetica/Arial, Times and Courier families in four styles, and ZapfDingbats. Nothing is guessed from flags or similar names.
2. The font is simple (Type1 or TrueType), not embedded, and its encoding is one we can reproduce code by code.
3. For every code the encoding can show, the embedded font has the glyph, and its width is the one the file declares, within one thousandth of the font size. For a standard font without declared widths, the Adobe metrics count. One code that is used and does not fit means the font is left alone. Only the codes the pages show have to fit. For the fonts of form fields, for fonts that show nothing yet and when the codes cannot be read, the whole encoding has to.

So no text moves. The shape of the letters can change a little on a computer that has the original font. The report says which font was put in place of which.

Sources: Liberation 2 (SIL OFL 1.1) for the three families, made to have the widths of Arial, Times New Roman and Courier New; Foxit Dingbats (BSD) as shipped in pdf.js. We ship subsets made by a script in `tools/`, renamed because the OFL reserves the name Liberation for the original files, with their licences. A form field can receive any text later, so the whole Latin set is embedded and not only the letters in use.

`--skip fonts` leaves fonts alone.

Not chosen:

- Fonts found on the computer: the result would depend on it, and Arial may not be redistributed.
- Subsetting while fixing: it needs fontTools at run time and gives little, because fields need the full set.
- Similar fonts with other widths for Trebuchet and Tahoma: text would overlap or leave gaps.

## Results (2026-12-25)

Bench run `bench/results/2026-12-25-b2dacb4-*.json`, which also holds the changes of that day described in ADRs 0005, 0006 and 0011:

- 7.21.4.1-1 fails in 4 of 333 files, down from 111. The four use Trebuchet or Tahoma.
- No rule fails more often. 7.21.7-1 (characters with no Unicode value) fails in fewer files too, because the embedded ZapfDingbats gets a ToUnicode map.
- With everything of that day, 81 files pass, 17 more than before.
- A file grows by 43 KB at the median and 151 KB at most.

How the pages compare:

- Of about 12 million characters, 23 move by more than 0.5 pt, 0.87 pt at most. All of them follow an "@" in two files, where the renderer's own substitute had another width.
- 613 pages of the 140 files that got a font were drawn before and after, and the ink compared in cells of 12 pixels at 60 dpi. One page has cells that differ clearly: large letters of another shape. No character is missing.

Two choices follow from this:

- **Ascent and descent are the Adobe ones.** Readers ignore the values in the file while a standard font is missing, and use them once it is there. With the values of the file, `pdftotext` read the lines of 13 files in another order. With Adobe's it gives the same text in every file. pdfminer still orders some lines differently in a few files, with the same words.
- **The bench compares with the original plus its fonts.** A new font cannot give the same pixels. For files where this pass changes something, the render and the pdfminer text of the output are compared with the input after only this pass, so any change by another pass still counts. `pdftotext` is compared with the untouched input. This leaves a gap: a wrong or blank glyph from this pass would be on both sides. That is why the characters and the ink were measured apart, and why a test of the font files is not enough on its own.

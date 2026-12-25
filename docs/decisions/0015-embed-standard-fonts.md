# 0015: Embed a font for the standard names

Date: 2026-12-24. Status: accepted; the results are added once they are measured.

## Why

PDF/UA-1 asks for every font to be inside the file (7.21.4.1-1). After all our fixes, 109 corpus files still fail it, more than any other rule that needs no person. In 12 of them it is the only thing left.

The missing fonts are nearly always the same few. Files by name: Helvetica 72, ZapfDingbats 38, Helvetica-Bold 34, Times-Roman 30, ArialMT 25, TimesNewRomanPSMT 23, then other styles of these and Courier. Only Trebuchet and Tahoma (4 files at most) have no free equivalent.

A file without its font has no fixed look. Each reader picks a substitute: Arial on Windows, Liberation or Nimbus on Linux, its own font in a browser. Embedding fixes one choice.

## Decision

A new pass, `fonts`, embeds a free font in place of a missing one when all of this holds:

1. The name, after normalising (`Arial,Bold`, `ArialMT`, `Times New Roman`), is on a closed list: the Helvetica/Arial, Times and Courier families in four styles, and ZapfDingbats. Nothing is guessed from flags or similar names.
2. The font is simple (Type1 or TrueType), not embedded, and its encoding is one we can reproduce code by code.
3. For every code the encoding can show, the embedded font has the glyph, and its width is the one the file declares, within one thousandth of the font size. For a standard font without declared widths, the Adobe metrics count. One code that is used and does not fit means the font is left alone.

So no text moves. The shape of the letters can change a little on a computer that has the original font. The report says which font was put in place of which.

Sources: Liberation 2 (SIL OFL 1.1) for the three families, made to have the widths of Arial, Times New Roman and Courier New; Foxit Dingbats (BSD) as shipped in pdf.js. We ship subsets made by a script in `tools/`, renamed because the OFL reserves the name Liberation for the original files, with their licences. A form field can receive any text later, so the whole Latin set is embedded and not only the letters in use.

`--skip fonts` leaves fonts alone.

Not chosen:

- Fonts found on the computer: the result would depend on it, and Arial may not be redistributed.
- Subsetting while fixing: it needs fontTools at run time and gives little, because fields need the full set.
- Similar fonts with other widths for Trebuchet and Tahoma: text would overlap or leave gaps.

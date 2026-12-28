# 0023. Decoration that is also content, footnotes, and where a rule fails

Date: 2026-12-27. Status: accepted.

## Problem

About 25 files of the corpus still failed veraPDF with no note from pdfremedy. The report named the rule in plain words but not the place, so a person had to look through the whole document. Some of these failures also had a fix that needs no judgment.

## Where a rule fails

veraPDF lists the place of up to 100 failed checks per rule: a page, or an element of the structure tree by its object number. We threw that away. Now the reports end each rule with a line such as "Where: pages 1, 3 and 7."

For an element, the file has to be opened to find its page. Only the isolated child opens files (ADR 0008), so a small pass, `where`, does it there after veraPDF. The page is the one the element says, or that of the first thing in it that has one, or that of the element it is in. An element without an object number gets no page, and the line then ends in "and others". The page of its parent could be wrong.

## Elements called Artifact

Acrobat and Office write structure elements of type `Artifact`. In PDF 1.7 there is no such type. The name means nothing in the tree, and what the element lists counts as real content. Often the page marks the same content as `/Artifact` too, so the document says both things at once (7.1-1, 7.1-2, 7.1-5).

A new pass, `artifact-tags`, found 208 such elements in 12 files and marked 176. When the content shows no text, the author has already said what it is, so it becomes a real artifact and the element goes. It stays, and is reported, when it holds text that is not only spaces, a form with text or tags, a description, an identifier, or other tagged content. 18 elements in the corpus hold text ("Pull the pin", in instructions for a fire extinguisher). Calling that decoration would hide it.

## Leftover tags in a background

Two forms of one university use a page of another document as their background. The page draws it as an artifact, but its content still has the numbers of the old document, and they are the same as numbers of the new page. No element lists them for the background, so no screen reader has ever read them. The pass takes the numbers out.

Our first idea was the opposite: take the background out of the artifact, since its content has tags. A check that the tree lists those tags stopped it. The elements belong to the page, not to the background.

These backgrounds hold a phone number and an address. veraPDF no longer finds anything in the two files, but nobody hears that text. The pass says so in a note, and a note keeps the PDF/UA identifier from being added (ADR 0009).

## Footnotes

PDF/UA-1 asks every `Note` for an `/ID` that no other element has (7.9-1). It is a name for programs, and no reader shows it. The pass `note-ids` adds `pdfremedy-note-1` and so on, and lists them in the `/IDTree`. An `/ID` that is there stays, even when two notes share it, because something may refer to it.

## Results

`bench/results/2026-12-28-39f7c02-all-declare.json`: 93 of 333 files pass (92 before). 22 outputs differ from the run before (`4dc8db2`), and no rule fails more often in any of them. No file fails 7.9-1 any more (10 before). 7.1-1 fails in 5 files (8 before), 7.1-2 in 5 (10 before) and 7.1-5 in 5 (7 before).

## Tables that stay irregular

We looked again at the tables that fail 7.2-42. Most come from automatic tagging: one row has 3 cells and the next 21. `/ColSpan` values that make the rows add up would pass the check and leave the table as hard to follow as before, so nothing is done. In one file (`896ce4bf`) the widths are clear, but the header cells would then need a scope, and ADR 0011 leaves section rows to a person.

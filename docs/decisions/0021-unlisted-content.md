# 0021. Tagged content that the tree does not list

Date: 2026-12-27. Status: accepted.

## Problem

Content on a page is tagged with a number (MCID), and the structure tree says what each number is. In 19 corpus files some numbers are on the page and in no element of the tree. A screen reader skips that content, 7.1-3 fails, and until now the report did not say what was missing or where.

Some of it is page furniture ("Page 1 of 30", repeated headers). Much of it is real: the last lines of a paragraph, link text, a list item.

## Decision

A new pass, `unlisted`, reports it by page, with a count and the longest of the texts. It changes nothing.

- **It is not marked as decoration.** That would pass the check and hide real text for good.
- **It is not put back in the tree.** In most of these files the `/ParentTree` still names the element, but the element is cut off: it has no parent, or its parent has none. Nothing says where in the reading order it belongs.
- **One figure for many pages** (`a1ac7705`): the element is in the tree, lists one number, and the `/ParentTree` gives it drawings on 27 other pages. Adding them would make one figure out of 28 drawings.

Text is always reported. A drawing is not reported when its element is an `Artifact` or a `Figure` with an empty description, or sits inside one: its author already called it decoration. Office writes `Artifact` and maps it to `Sect`, so the name counts before and after `/RoleMap`.

Content that paints nothing visible (blank text) is not reported. Text in a form counts for the sequence that draws the form; a form with tags of its own is not looked at. Beyond 512 MB of page content the pass stops and says so.

A note for a person also stops the PDF/UA identifier from being added (ADR 0009).

## Titles with no namespace

Equidox 7 writes `<title>` with no namespace in every block of the XMP. That is not valid, and veraPDF then reads none of the packet, so 7.1-9 failed even after `title` wrote a correct `dc:title`. `title` now takes those elements out when all they say is the title and they describe the document. A different text, or any other property with no namespace, stays and is reported. With `--title` all titles of the document go, since the person asked for that title; the title of a picture described in the packet stays.

One corpus file has this (`21daf80b`). It now passes every automated check.

## Results

`bench/results/2026-12-27-4dc8db2-all-declare.json`: 92 of 333 files pass (91 before). `unlisted` leaves a note in 18 files; the drawings of `a1ac7705` belong to a figure with an empty description. The output of every other file is the same, byte for byte, as in the run before (`afa29c7`).

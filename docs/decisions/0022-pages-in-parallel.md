# 0022. Read the pages of long files in several processes

Date: 2026-12-27. Status: accepted.

## Problem

The two largest catalogs in the corpus (2,663 and 2,008 pages) took over 20 minutes each. Files are fixed one at a time, so the rest of the processor sat idle. Most of the time went to reading the page text with pdfminer and parsing the page content, and several passes do that for every page.

## Decisions

1. **Less work for each character.** `_fastdevice.py` replaces pdfminer's page device. It looks up the text and width of a code once per font, and it does not build lines and shapes that no pass reads. Characters have the same values to the last bit. A test compares them with pdfminer's own, so a pdfminer release that changes them fails there.
2. **Pages in several processes.** `_pages.py` deals the pages out in runs of 24 to at most four helper processes, and never more than the processors minus one. The results come back in page order. Files under 40 pages do not use it, because starting the processes would cost more than it saves.
3. **Only the isolated child does this** (ADR 0008). A new process runs the main module again, which a program that uses pdfremedy as a library may not expect. `run_pipeline` on its own works as before.
4. **A helper reads the file the run started with.** A pass that asks about a page as it is now sends the object numbers of the page and its content streams. A helper that has other ones does not answer, and the page is read in the main process. Content that a pass wrote goes along with the question.
5. **If a process dies or cannot start,** the pages it had are read in the main process. Helpers end when the process that started them ends.

The limits per page and per document count the same as before.

## Results

Same output, byte for byte, for all 333 files of the corpus as in the run before (`4dc8db2`).

| File | Pages | Before | After |
|---|---|---|---|
| `d6f50d66` | 2,663 | 1,479 s | 545 s |
| `2bbaae3c` | 2,008 | 1,328 s | 480 s |
| `ce146166` | 328 | 341 s | 87 s |
| `0e739d62` | 449 | 176 s | 46 s |
| `f449afe8` | 21 | 47 s | 15 s |

Measured on a laptop with 8 processors, without veraPDF. `f449afe8` is short: there the gain is decision 1 and fewer lookups in the structure tree.

Each helper takes up to 250 MB. The main process needs no more than before (1.2 GB for the largest file).

## Not done

- Files of a folder are still fixed one at a time. Two large files at once would need twice the memory.
- veraPDF is a program of its own and takes the time it took.

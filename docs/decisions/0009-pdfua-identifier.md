# 0009. The PDF/UA identifier

Date: 2026-12-22. Status: accepted.

## Context

`pdfuaid:part=1` in XMP declares that a document conforms to PDF/UA-1, and rule 5-1 fails without it. Plan decision D7 says to add it only when veraPDF reports no other failure after the other passes, and never without veraPDF. It was not implemented until now. The tool never says a file "complies". It says the file passes the automated PDF/UA-1 checks.

## Decisions

`fix` adds the identifier only if all of these hold:

- veraPDF ran on the output, and 5-1 is the only rule that fails.
- No pass left a note for a person.
- `tag-basic` did not tag the file in this run, because nobody has reviewed machine-made tags.
- The file has an XMP stream with no DTD and no `pdfuaid:part`, and the XMP can be parsed.
- `--skip pdfua-id`, `--no-verify` and `--dry-run` are not set. `check` never writes.

The identifier is written to a copy in the output folder, by a pass that is not in the registry. It runs in the isolated child with the same time limit and the same save options as any other pass (ADR 0008), and the copy gets the output's permissions. veraPDF validates the copy, and only a copy with no failed rule replaces the output, with `os.replace`. Otherwise the copy is removed and the output stays as it was.

A packet that binds the PDF/UA namespace to a prefix other than `pdfuaid` keeps that prefix. veraPDF then rejects the copy, so nothing changes.

`python -m bench run --declare` applies the same conditions to the outputs, validates them again, and compares render, text, structure and qpdf of the declared files with their inputs. It is off by default, and its result files end in `-declare`.

## Limit

The `tag-basic` condition covers one run. Running `fix` again on an output that `tag-basic` tagged gives no note from `tag-basic`, so the identifier is added if 5-1 is the only failure. We reproduced this with one corpus file (`66332bb1c7ab745c`). Closing it needs a mark in the file that says the tags are machine-made, which is not decided.

## Results

On the 13 corpus files whose only failure after the fix was 5-1 (`bench/results/2026-12-23-f485100-*.json`), 9 are declared and pass every automated check. Three are not because `title` left a note for a person. One is not because `tag-basic` tagged it and left a note. The bench run with `--declare` over those 13 files reported no visual, text, structure, qpdf or rule regression.

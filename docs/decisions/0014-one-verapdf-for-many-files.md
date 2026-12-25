# 0014: One veraPDF for many files, and fewer questions

Date: 2026-12-24. Status: accepted.

## Why

A test of the whole workflow with 12 random PDFs took two minutes, nearly all of it Java starting. The form asked 81 questions, and some were about plain lines.

## Keeping veraPDF open

Every file needs two or three checks (the input, the copy, the copy with the PDF/UA identifier), and each one started Java. Measured on one laptop with 8 threads:

| Option | Four files, folder run | Verdict |
| --- | --- | --- |
| One start per check | 36 to 37 s | what we had |
| Input and copy at the same time | 33 s | two starts compete for the processor |
| Input and copy in one start | 28 s | still one or two starts per file |
| `--servermode` | 11 s | chosen |

In the app, the 12 PDFs of the test went from two minutes to 43 s. A check of 317 corpus files with veraPDF kept open gave the same failed rules and counts as the stored results of one run per file.

`--servermode` is what veraPDF uses for its own `--processes` option. It is not in the help text. After the files on the command line it reads one path per line and answers with the path of a report. We pin the version of veraPDF in the app and in `setup-verapdf`, so the mode cannot change without us noticing. A launcher found on `PATH` can be any version and is still started for each file.

The server never decides what an error means. If it gives no plain result for exactly the path we asked about, that file is checked with a start of its own, as before. A timeout is an error, as before. The process is replaced after 200 files, and given up for the rest of the run after three crashes.

Not chosen:

- `-XX:TieredStopAtLevel=1` makes small files about 30% faster, but `a1ac7705` went from about 20 s to no answer after 100 s. Nothing in the file says beforehand that this will happen.
- A class data archive (AppCDS) saves about half a second per start and adds 33 MB to the app.

## Pictures that are only a line

A picture is asked about in a group, with one button to mark all of them as decoration, when it has no text, is on one page, is made only of drawn paths, is at most 5 points thick, at least 20 times longer than thick and at least 72 points long. Nothing is marked without that click.

In 82 corpus files with 645 undescribed pictures, the rule without the minimum length caught 56, and none was a logo, a signature, an icon or a chart. One was a line through a deleted word, 41 points long, which is why there is a minimum length. A longer strikethrough would still be in the group, where the person can see it.

49 of 626 pictures were identical to one in another file. When a picture is asked in several files, a button copies the answer to the others. It never replaces an answer already given.

## Titles that look wrong

A title that looks like a file name, or names other years than the cover, is kept and written as before. The report and the form say so. It is a warning, not something pending: it changes neither the exit code nor the PDF/UA identifier. In 333 corpus files it flags 11 titles.

## Answers in the app

The app asks before it throws away answers that are in no copy yet, when the list is cleared or the window closed. The question has three buttons, with "Keep my answers" first: with two, Enter threw the answers away. They are not saved to disk outside the app's temporary folder, because they can be private. A crash still loses them.

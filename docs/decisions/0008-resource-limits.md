# 0008. Limits for hostile files

Date: 2026-12-21. Status: accepted.

## Context

pdfremedy opens PDFs that come from anyone, and staff will run it on their own laptops over folders of files they did not make. On 2026-12-21 we built 20 hostile PDFs and ran the installed tool on each, with a 7 GB memory limit:

| File | Result before this ADR |
|---|---|
| XXE in XMP (`file:///etc/passwd`), billion laughs | Not expanded |
| `<script>` and terminal escapes in the name and title | Cleaned in the terminal and the HTML report |
| Encrypted, password, empty, garbage, page-tree cycle, 200,000 nested arrays | Rejected or a clean error |
| 4 GB of zeros in page content (4 MB file) | Page skipped by `fixes._bounds`, 76 MB of memory |
| 4 GB in a ToUnicode map, a CMap, a font file or the XMP packet (4 MB files) | About 4 GB of memory, then `MemoryError` at the test's limit. Without the limit, a laptop can run out of memory |
| 5 pages with 1.5 million rectangles (26 MB) | 391 s |

Two more problems were not in the code:

- `pyproject.toml` allowed `pdfminer-six>=20240706`. Versions before 20251107 run code from a crafted PDF (CVE-2025-64512), and versions before 20251230 load pickles from a writable CMap path (CVE-2025-70559). The lock file had 20260107, so only installs that resolve other versions were exposed.
- pikepdf allows `lxml>=4.8`. Before 6.1, `iterparse()` and `ETCompatXMLParser()` resolve external entities by default (CVE-2026-41066). pdfremedy uses neither, but pikepdf might.

## Decisions

1. **Minimum versions:** `pdfminer-six>=20251230` and a direct `lxml>=6.1`.
2. **Inflating streams reject the file.** Before any pass runs, the guard measures how much each stream that is read whole would inflate, without keeping the result. Those are the streams that any object points to as `/Metadata`, `/ToUnicode`, `/Encoding`, `/FontFile`, `/FontFile2`, `/FontFile3`, `/CIDSet`, `/CIDToGIDMap` or `/UseCMap`. A stream over 128 MB, or more than 512 MB in total, rejects the file with exit code 3 and nothing written. So does a filter the guard cannot measure. Identity `/Crypt` filters count as no filter. In the 334 corpus files the largest such stream is 1.6 MB and the most in one file is 77 MB.

   The first version counted every stream except those that call themselves an image, a form, an attachment or page content. The independent review showed that a metadata bomb labelled `/Subtype /Form`, or also used as page content, got past it, and that an image filter or an identity `/Crypt` on harmless streams rejected valid files. The stream's own `/Type` and `/Subtype` come from the attacker, so the guard now goes by what points to the stream. Page content and forms stay out because `fixes._bounds` limits them per page and skips the page, not the file. Images, colour profiles and attachments stay out because no pass reads them whole. One `keys()` call per object keeps the scan at about 7 s for a million objects. Checking each key one by one took 51 s.
3. **XMP with a DTD is left alone,** in UTF-8 or UTF-16. XMP does not allow a DTD. With entities turned off, the title pass copied an unexpanded entity into `/Info/Title` as the text `&e;`. None of the 334 corpus files has a DTD in its XMP.
4. **A time limit per file, by page count.** `--timeout auto` (the default) allows 120 s plus 5 s per page. A number sets the limit in seconds, and `0` turns it off. The pipeline runs in a child process that is killed at the limit, and the file counts as rejected. The two largest real catalogs take 3,217 s (2,663 pages) and 2,668 s (2,008 pages). Their limits would be 13,435 s and 10,160 s. The hostile 5-page file would stop at 145 s. A fixed limit would have to choose between those two cases.

## Results

With decisions 1 to 3, the four inflating-stream files are rejected in about 1 s and use 76 MB of memory. No corpus file is newly rejected: of the 334, only the one locked against changes is refused, as before. The guard adds about 0.06 s per corpus file. A bomb in an object stream does no harm because qpdf reads it only when it is needed.

With decision 4, the 5-page file with 1.5 million rectangles is stopped at 145 s and nothing is written. Starting the child process adds about 0.4 s per file (median 1.13 s against 0.64 s for a one-page file without veraPDF), so a folder of 5,000 files takes about 35 minutes longer. The independent review found three more problems, fixed before the merge:

- If the parent was killed, the child kept running. The child now ends when its parent is gone, and the parent turns SIGTERM and SIGHUP into a normal exit that removes its temp folder. After `kill -9` the temp folder `.pdfremedy-*` can stay in the output folder.
- Counting pages for `auto` opened files over `--max-mb`. The size is now checked first.
- Without the pipeline's own check, a library caller could pass the input as the output. That check is back.

**One worker process for a whole folder.** A folder run starts one child and sends it the files one after another over two one-way pipes. The parent keeps the time limit, the private temp folder and the `os.replace` for each file, so nothing the guarantees above give is lost. If a file times out, fails with an unexpected error (out of memory, for example) or the child dies, that child is stopped and the next file gets a new one; the file is reported as before. A child that was killed while it waited is replaced before the next file is sent. A healthy child is also replaced after 200 files, so leaks in native libraries cannot add up. `check` and a single `fix` still use a child for one file. For 50 one-page PDFs with `--no-verify`, the median of three runs was 59 s before and 14 s after (about 1.2 s and 0.27 s per file). The machine was busy and the numbers moved by up to 40 percent between runs, but the gap was always about four times. A folder of 5,000 files no longer pays about 35 minutes for start-up.

**2026-12-27:** the two largest catalogs now take 545 s and 480 s (ADR 0022). The limits stay as they are.

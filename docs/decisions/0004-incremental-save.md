# 0004. pikepdf cannot save incrementally

Date: 2026-12-13. Status: accepted.

## Question

Can pikepdf append an incremental update (ISO 32000-1 §7.5.6) instead of rewriting the file? That is what would keep the signed bytes of a digitally signed PDF intact.

## Findings

- `pikepdf.Pdf.save` in pikepdf 10.18.4 (checked locally with `inspect.signature`) takes `preserve_pdfa, min_version, force_version, fix_metadata_version, compress_streams, stream_decode_level, object_stream_mode, normalize_content, linearize, qdf, progress, encryption, recompress_flate, deterministic_id, static_id`. None of these is an incremental or append mode. Every save writes a complete new file.
- The limit comes from qpdf. In [qpdf#22](https://github.com/qpdf/qpdf/issues/22) (2013, still open) the maintainer wrote: "qpdf doesn't internally track incremental updates or have the capability to write them." A contributor wrote in January 2026: "Realistically, I cannot see qpdf --qdf maintaining incremental updates anytime soon", and named [qpdf#339](https://github.com/qpdf/qpdf/issues/339) as a prerequisite.
- pyHanko (MIT) writes incremental updates, because signing needs them ("all modifications are executed using incremental updates to preserve cryptographic integrity", [pyHanko README](https://github.com/MatthiasValvekens/pyHanko)). Its README says it is "currently in beta, and not yet production-ready".

## Decision

- Signed PDFs are detected and rejected by default with exit code 3, as plan §4 already says. A rewrite through pikepdf would invalidate the signature, and the accessibility changes would usually break a certification signature's DocMDP permissions anyway.
- An explicit flag may let a person continue anyway. The output then carries a clear warning that the signature is no longer valid.
- Incremental saving is out of scope for v0.1. If users ask for it, pyHanko's incremental writer is the candidate to evaluate. Writing our own xref appender is not, because it would be a new parser and writer surface for untrusted input.

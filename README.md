# pdfremedy

A deterministic (no AI) Python tool that fixes PDF/UA-1 accessibility failures that need no
human judgment.

**Status: pre-alpha, measurement bench only.** The fix passes do not exist yet; `check` and
`fix` are stubs.

## Scope

pdfremedy targets the automated PDF/UA-1 (ISO 14289-1) checks, as reported by veraPDF. It does
not claim WCAG or ADA compliance. Passing automated checks is not the same as being
accessible; many requirements (alt text, reading order, table semantics) need a human.

## Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

Some tests need external tools and are skipped when they are missing: `pdftoppm` (poppler),
`qpdf`, and veraPDF with Java (marker `verapdf`).

## Bench

The bench measures what a fix changes. It runs the pipeline over a corpus of PDFs and checks
that the output renders pixel-identically, extracts the same text, keeps the structure tree
consistent and stays a valid PDF, and counts veraPDF PDF/UA-1 failures before and after. See
`docs/decisions/0002-bench-design.md` for the design.

```sh
uv run python -m bench manifest build --from <phase0 manifest.csv>   # already committed
uv run python -m bench corpus download            # fetch PDFs listed in bench/corpus/manifest.csv
uv run python -m bench corpus link --from <dir>   # or reuse local copies, sha256-verified
uv run python -m bench run --passes none --jobs 6 [--dpi 150] [--limit N]
uv run python -m bench compare-phase0 bench/results/<run>.json
uv run python -m bench diff A.json B.json         # markdown diff of two runs
```

The corpus PDFs are not committed. Needs `pdftoppm`, `pdftotext`, `pdfinfo`, `qpdf` and veraPDF on `PATH`.
`bench run` exits nonzero on any regression or error. CI runs it over generated fixtures
(`python -m bench.fixtures.make <dir>`); a separate weekly workflow runs the full corpus.

## License

Apache-2.0. See `LICENSE`.

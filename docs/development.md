# Development

```sh
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run pyright
```

Some tests need external tools and are skipped when they are missing: `pdftoppm` (poppler),
`qpdf`, and veraPDF with Java (marker `verapdf`).

## Fonts

The `fonts` pass uses the files in `src/pdfremedy/fonts/`. They are built from pinned releases,
and the same bytes come out on every run:

```sh
uv run --group fonts python tools/build_fonts.py
```

## Bench

The bench measures what a fix changes. It runs the pipeline over a corpus of PDFs and checks
that the output renders pixel-identically, extracts the same text, keeps the structure tree
consistent and stays a valid PDF, and counts veraPDF PDF/UA-1 failures before and after. See
[ADR 0002](decisions/0002-bench-design.md) for the design.

```sh
uv run python -m bench manifest build --from <phase0 manifest.csv>   # already committed
uv run python -m bench corpus download            # fetch PDFs listed in bench/corpus/manifest.csv
uv run python -m bench corpus link --from <dir>   # or reuse local copies, sha256-verified
uv run python -m bench run --passes all --jobs 6 [--dpi 150] [--limit N]   # or --passes none
uv run python -m bench compare-phase0 bench/results/<run>.json
uv run python -m bench diff A.json B.json         # markdown diff of two runs
```

The corpus PDFs are not committed. Needs `pdftoppm`, `pdftotext`, `pdfinfo`, `qpdf` and veraPDF on `PATH`.
`bench run` exits nonzero on any regression or error. CI runs it over generated fixtures
(`python -m bench.fixtures.make <dir>`); a separate workflow runs the full corpus twice a week.

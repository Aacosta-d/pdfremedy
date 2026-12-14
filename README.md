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

## License

Apache-2.0. See `LICENSE`.

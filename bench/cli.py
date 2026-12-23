"""Command line for the bench: ``python -m bench <command>``."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from bench import paths
from bench.manifest import build_from_phase0, read_manifest, write_manifest
from bench.runner import DEFAULT_TIMEOUT

app = typer.Typer(add_completion=False, no_args_is_help=True, help="pdfremedy measurement bench")
manifest_app = typer.Typer(no_args_is_help=True, help="Corpus manifest")
corpus_app = typer.Typer(no_args_is_help=True, help="Corpus files")
app.add_typer(manifest_app, name="manifest")
app.add_typer(corpus_app, name="corpus")


@manifest_app.command("build")
def manifest_build(
    from_: Path = typer.Option(..., "--from", help="Phase 0 manifest.csv"),
    out: Path = typer.Option(paths.MANIFEST, "--out"),
) -> None:
    """Write the committed manifest from a Phase 0 manifest."""
    entries = build_from_phase0(from_)
    write_manifest(out, entries)
    typer.echo(f"wrote {len(entries)} entries to {out}")


def _report(
    name: str, rep_ok: int, total: int, missing: dict[str, str], mismatch: dict[str, str]
) -> None:
    typer.echo(f"{name}: {rep_ok}/{total} verified")
    for k, v in sorted(missing.items()):
        typer.echo(f"  missing {k}: {v}")
    for k, v in sorted(mismatch.items()):
        typer.echo(f"  HASH MISMATCH {k}: {v}")
    if missing or mismatch:
        raise typer.Exit(1)


@corpus_app.command("download")
def corpus_download(
    manifest: Path = typer.Option(paths.MANIFEST, "--manifest"),
    pdf_dir: Path = typer.Option(paths.PDF_DIR, "--pdf-dir"),
    timeout: float = typer.Option(60.0, "--timeout"),
) -> None:
    """Download manifest URLs into the corpus directory, verifying sha256."""
    from bench import corpus

    entries = read_manifest(manifest)
    rep = corpus.download(entries, pdf_dir, timeout)
    _report("download", rep.verified, len(entries), rep.missing, rep.mismatch)


@corpus_app.command("link")
def corpus_link(
    from_: Path = typer.Option(..., "--from", help="Directory with local Phase 0 files"),
    manifest: Path = typer.Option(paths.MANIFEST, "--manifest"),
    pdf_dir: Path = typer.Option(paths.PDF_DIR, "--pdf-dir"),
) -> None:
    """Hardlink or copy already-downloaded files, verifying each sha256."""
    from bench import corpus

    entries = read_manifest(manifest)
    rep = corpus.link(entries, from_, pdf_dir)
    _report("link", rep.verified, len(entries), rep.missing, rep.mismatch)


@app.command("run")
def run(
    passes: str = typer.Option("none", "--passes", help="none or a comma list"),
    limit: int | None = typer.Option(None, "--limit"),
    jobs: int = typer.Option(4, "--jobs"),
    dpi: int = typer.Option(72, "--dpi", help="Render resolution (150 for release runs)"),
    out: Path = typer.Option(paths.RESULTS_DIR, "--out"),
    manifest: Path = typer.Option(paths.MANIFEST, "--manifest"),
    pdf_dir: Path = typer.Option(paths.PDF_DIR, "--pdf-dir"),
    timeout: float = typer.Option(
        DEFAULT_TIMEOUT, "--timeout", help="Per-file worker timeout, seconds"
    ),
    keep_outputs: bool = typer.Option(False, "--keep-outputs"),
    no_input_cache: bool = typer.Option(
        False,
        "--no-input-cache",
        help="Measure the input side of every file again (it is cached when passes run)",
    ),
    declare: bool = typer.Option(
        False,
        "--declare",
        help="Add the PDF/UA identifier to outputs that fail only 5-1, then measure them again",
    ),
    max_unavailable: float = typer.Option(
        0.0,
        "--max-unavailable",
        help="Fail if more than this fraction of the manifest is missing or changed (0.05 = 5%)",
    ),
) -> None:
    """Run the pipeline on each corpus PDF and measure what changed."""
    from bench import report, runner

    if declare and passes != "all":  # as in `pdfremedy fix`: every pass must have had its say
        raise typer.BadParameter("--declare needs --passes all")
    cfg = runner.RunConfig(
        passes=passes,
        limit=limit,
        jobs=jobs,
        dpi=dpi,
        out_dir=out,
        manifest=manifest,
        pdf_dir=pdf_dir,
        timeout=timeout,
        keep_outputs=keep_outputs,
        max_unavailable=max_unavailable,
        input_cache=not no_input_cache,
        declare=declare,
    )
    try:
        result, path = runner.run_bench(cfg, log=typer.echo)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(report.summary(result))
    typer.echo(f"results: {path}")
    code = runner.exit_code(result)
    if code:
        bad = runner.regression_files(result)
        if bad:
            typer.echo("files with regressions: " + ", ".join(bad[:50]))
    raise typer.Exit(code)


@app.command("compare-phase0")
def compare_phase0(
    results: Path = typer.Argument(..., help="Run results JSON"),
    phase0_dir: Path = typer.Option(paths.ROOT / "fase0", "--phase0-dir"),
    manifest: Path = typer.Option(paths.MANIFEST, "--manifest"),
) -> None:
    """Check a run against the Phase 0 numbers (the Phase 1 acceptance test)."""
    from bench import compare_phase0 as cf

    mism = cf.run_compare(results, read_manifest(manifest), phase0_dir)
    for m in mism:
        typer.echo(f"MISMATCH: {m}")
    typer.echo(f"{len(mism)} mismatch(es)")
    raise typer.Exit(1 if mism else 0)


@app.command("diff")
def diff(a: Path, b: Path) -> None:
    """Markdown diff of two result files."""
    from bench.diffcmd import diff_markdown

    typer.echo(
        diff_markdown(
            json.loads(a.read_text(encoding="utf-8")), json.loads(b.read_text(encoding="utf-8"))
        ),
        nl=False,
    )

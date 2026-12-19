"""Measure how many untagged PDFs the tag-basic plan accepts, and why it refuses the others.

    uv run python -I tools/measure_tagging.py [DIR_OR_FILE] [--out FILE.json] [--jobs N]
        [--ids ID ...]

Runs the read-only plan (``pdfremedy.fixes._tagplan``) over every PDF without a
``/StructTreeRoot`` and prints, for each, the pages, whether it is accepted, the refused pages
by reason and the counts of blocks, merges, figures, decorative paths and running artifacts.
Then it prints the totals. Nothing is written to the PDFs. The files are untrusted: they are only
read by pikepdf and pdfminer, never run. Default folder: bench/corpus/pdfs.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import sys
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import pikepdf

from pdfremedy.core.model import Context
from pdfremedy.fixes._tagplan import DocumentPlan, plan_document

PER_FILE_SECONDS = 900
_NUMBERS = re.compile(r"\d+")


class _Timeout(Exception):
    pass


def _alarm(_signum: int, _frame: Any) -> None:
    raise _Timeout


def reason_key(reason: str) -> str:
    """A refusal reason without the numbers, so the same kind groups together."""
    return _NUMBERS.sub("N", reason)


def summarise(path: Path, plan: DocumentPlan) -> dict[str, Any]:
    pages = plan.pages
    reasons = Counter(reason_key(p.refused) for p in pages if p.refused is not None)
    figures = Counter(f.kind for p in pages for f in p.figures)
    return {
        "file": path.name,
        "pages": len(pages),
        "accepted": plan.accepted,
        "reason": None if plan.reason is None else reason_key(plan.reason),
        "has_text": plan.has_text,
        "has_lang": plan.has_lang,
        "refused_pages": sum(reasons.values()),
        "refused_by_reason": dict(sorted(reasons.items())),
        "blocks": sum(len(p.blocks) for p in pages),
        "merges": sum(p.merges for p in pages),
        "figures": dict(sorted(figures.items())),
        "decorative": sum(len(p.decorative) for p in pages),
        "margin_placed": sum(p.placed for p in pages),
        "fragments": sum(p.fragments for p in pages),
        "pages_with_fragments": sum(1 for p in pages if p.fragments and p.refused is None),
        "rotated_lines": sum(p.rotated_lines for p in pages),
        "pages_with_rotated": sum(1 for p in pages if p.rotated_lines and p.refused is None),
        "pages_with_margin_placed": sum(1 for p in pages if p.placed and p.refused is None),
        "headings": dict(
            sorted(Counter(b.role for p in pages for b in p.blocks if b.role != "P").items())
        ),
        "rejected": [
            [p.index + 1, b.text[:50], b.rejected]
            for p in pages
            if p.refused is None
            for b in p.blocks
            if b.rejected and b.role == "P" and not b.absorbed
        ],
        "lists": sum(len(p.lists) for p in pages),
        "items": sum(len(lst.items) for p in pages for lst in p.lists),
        "clamps": plan.clamps,
        "form_blocks": sum(len(b.forms) for p in pages for b in p.blocks),
        "paths_left": sum(p.paths_left for p in pages),
        "running": plan.running,
        "max_columns": max((p.columns for p in pages), default=1),
    }


def measure(path: Path) -> dict[str, Any]:
    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(PER_FILE_SECONDS)
    try:
        with pikepdf.open(path) as pdf:
            plan = plan_document(pdf, Context(source=path))
        if plan.already_tagged:
            return {"file": path.name, "tagged": True}
        return summarise(path, plan)
    except _Timeout:
        return {"file": path.name, "error": "timeout"}
    except Exception as e:  # one broken file must not stop the run
        return {"file": path.name, "error": type(e).__name__}
    finally:
        signal.alarm(0)


def _line(r: dict[str, Any]) -> str:
    if r.get("tagged"):
        return f"{r['file']}: already tagged"
    if "error" in r:
        return f"{r['file']}: error {r['error']}"
    state = "ACCEPTED" if r["accepted"] else f"refused ({r['reason']})"
    parts = [f"{r['file']}: {r['pages']} p, {state}"]
    if r["refused_by_reason"]:
        parts.append(
            "pages refused " + ", ".join(f"{k}={v}" for k, v in r["refused_by_reason"].items())
        )
    figs = ", ".join(f"{k}={v}" for k, v in r["figures"].items()) or "none"
    parts.append(
        f"blocks={r['blocks']} merges={r['merges']} figures[{figs}] "
        f"decorative={r['decorative']} running={r['running']} columns<={r['max_columns']} "
        f"placed={r['margin_placed']} fragments={r['fragments']} rotated={r['rotated_lines']} "
        f"form_blocks={r['form_blocks']} "
        f"headings[{', '.join(f'{k}={v}' for k, v in r['headings'].items()) or 'none'}] "
        f"lists={r['lists']} items={r['items']} clamps={r['clamps']}"
    )
    return "; ".join(parts)


def totals(results: list[dict[str, Any]]) -> list[str]:
    plans = [r for r in results if "accepted" in r]
    text = [r for r in plans if r["has_text"]]
    accepted = [r for r in text if r["accepted"]]
    first = Counter(r["reason"] for r in text if not r["accepted"])
    pages = Counter[str]()
    for r in text:
        pages.update(r["refused_by_reason"])
    out = [
        f"files read: {len(results)}; already tagged: "
        f"{sum(1 for r in results if r.get('tagged'))}; "
        f"errors: {sum(1 for r in results if 'error' in r)}",
        f"untagged: {len(plans)}; with text: {len(text)}; without text: {len(plans) - len(text)}",
        f"ACCEPTED: {len(accepted)} of {len(text)} untagged files with text",
        f"  of them with /Lang already: {sum(1 for r in accepted if r['has_lang'])}",
        f"  pages: {sum(r['pages'] for r in accepted)}, "
        f"blocks: {sum(r['blocks'] for r in accepted)}, "
        f"merges: {sum(r['merges'] for r in accepted)}, running artifacts: "
        f"{sum(r['running'] for r in accepted)}",
        f"  accepted files that needed margin lines placed by position: "
        f"{sum(1 for r in accepted if r['margin_placed'])} "
        f"({sum(r['pages_with_margin_placed'] for r in accepted)} pages); "
        f"with form text: {sum(1 for r in accepted if r['form_blocks'])}; "
        f"with fragments: {sum(1 for r in accepted if r['fragments'])} "
        f"({sum(r['pages_with_fragments'] for r in accepted)} pages); "
        f"with a rotated margin line: {sum(1 for r in accepted if r['rotated_lines'])} "
        f"({sum(r['pages_with_rotated'] for r in accepted)} pages)",
        "  headings: "
        + ", ".join(
            f"{lvl}={sum(r['headings'].get(lvl, 0) for r in accepted)}"
            for lvl in ("H1", "H2", "H3")
        )
        + f"; lists: {sum(r['lists'] for r in accepted)}, items: "
        f"{sum(r['items'] for r in accepted)}, clamps: {sum(r['clamps'] for r in accepted)}",
        "refused files by first reason:",
    ]
    out += [f"  {n:4d}  {k}" for k, n in sorted(first.items(), key=lambda kv: (-kv[1], kv[0]))]
    out.append("refused pages by reason (files with text):")
    out += [f"  {n:5d}  {k}" for k, n in sorted(pages.items(), key=lambda kv: (-kv[1], kv[0]))]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("target", type=Path, nargs="?", default=Path("bench/corpus/pdfs"))
    ap.add_argument("--out", type=Path, help="write the results as JSON")
    ap.add_argument("--jobs", type=int, default=1)
    ap.add_argument(
        "--rejected", action="store_true", help="list blocks that looked like headings but are P"
    )
    ap.add_argument("--ids", nargs="+", default=[], help="only files whose name has one of these")
    args = ap.parse_args()
    files = (
        [args.target]
        if args.target.is_file()
        else sorted(args.target.rglob("*.pdf"), key=lambda p: (p.stat().st_size, str(p)))
    )
    if args.ids:
        files = [f for f in files if any(i in f.name for i in args.ids)]
    results: list[dict[str, Any]] = []
    if args.jobs > 1:
        with ProcessPoolExecutor(args.jobs) as pool:
            for r in pool.map(measure, files):
                results.append(r)
                print(_line(r), flush=True)
    else:
        for f in files:
            r = measure(f)
            results.append(r)
            print(_line(r), flush=True)
    results.sort(key=lambda r: r["file"])
    if args.rejected:
        for r in results:
            for page, text, why in r.get("rejected", []):
                print(f"REJECTED {r['file']} p{page}: {text!r}: {why}")
    print()
    print("\n".join(totals(results)))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(results, indent=1, sort_keys=True) + "\n")
        print(f"JSON in {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

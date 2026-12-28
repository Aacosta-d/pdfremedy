"""Turn a pipeline result into terminal text and JSON.

Anything that came from the PDF (notes, file names) goes through :func:`clean` before it is
printed, so a hostile title cannot send escape sequences to the terminal.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from pdfremedy import __version__, where
from pdfremedy.core.model import Note, PassResult
from pdfremedy.rules import increased_rules, unmasked_rules
from pdfremedy.verapdf import VeraResult

SCHEMA_VERSION = 1
SHOWN_NOTES = 5  # per pass and kind, in the terminal; JSON has all of them
SHOWN_RULES = 25
MAX_LINE = 200
PASSES = "veraPDF finds no failed checks: this passes the automated PDF/UA-1 checks."
FOOTER = (
    "Automated checks do not cover everything. Alt text, reading order and table "
    "structure still need a person."
)


JOINERS = "\u200c\u200d"
"""Zero width non-joiner and joiner: part of the spelling in Persian, Indic scripts and emoji."""


def clean(text: object, limit: int = MAX_LINE, keep: str = "") -> str:
    """Printable text only: control, format (including bidi overrides), surrogate, private-use
    and unassigned characters are dropped, other whitespace becomes a space. Cut at ``limit``.
    The characters in ``keep`` stay."""
    out: list[str] = []
    for ch in str(text):
        if ch.isspace():
            out.append(" ")
        elif ch in keep or unicodedata.category(ch) not in {
            "Cc",
            "Cf",
            "Cs",
            "Co",
            "Cn",
            "Zl",
            "Zp",
        }:
            out.append(ch)
    s = " ".join("".join(out).split())
    return s if len(s) <= limit else s[: limit - 3] + "..."


@dataclass(frozen=True)
class Verification:
    """What veraPDF said, if it was available."""

    available: bool
    version: str | None = None
    before: VeraResult | None = None
    after: VeraResult | None = None
    error: str | None = None

    @property
    def worse(self) -> list[str]:
        """Rules with more failed checks after than before, except unmasked ones."""
        if self.before is None or self.after is None:
            return []
        return increased_rules(self.before.rules, self.after.rules)

    @property
    def unmasked(self) -> list[str]:
        """Rules veraPDF could only test once another failure was fixed."""
        if self.before is None or self.after is None:
            return []
        return unmasked_rules(self.before.rules, self.after.rules)


def _vera_json(r: VeraResult | None) -> dict[str, Any] | None:
    if r is None:
        return None
    return {
        "failed_checks": r.failed_checks,
        "failed_rules": len(r.rules),
        "rules": r.rules,
        "pages": {
            rule: {"pages": sorted(p.pages), "complete": not (p.more or p.elements)}
            for rule, p in sorted(r.places.items())
        },
    }


def to_json(
    *,
    command: str,
    input_path: str,
    output_path: str | None,
    changed: bool,
    results: Mapping[str, PassResult],
    verification: Verification,
    fixable: Iterable[str] = (),
) -> dict[str, Any]:
    v = verification
    vera: dict[str, Any] = {
        "available": v.available,
        "version": v.version,
        "before": _vera_json(v.before),
        "after": _vera_json(v.after),
        "worse": v.worse,
        "unmasked": v.unmasked,
        "error": v.error,
    }
    if command == "check" and v.before is not None:
        fix = set(fixable)
        vera["fixable_rules"] = sorted(r for r in v.before.rules if r in fix)
        vera["other_rules"] = sorted(r for r in v.before.rules if r not in fix)
    return {
        "schema_version": SCHEMA_VERSION,
        "version": __version__,
        "command": command,
        "input": input_path,
        "output": output_path,
        "changed": changed,
        "passes": {
            name: {
                "changes": [{"message": n.message, "page": n.page} for n in res.changes],
                "pending": [{"message": n.message, "page": n.page} for n in res.pending],
            }
            for name, res in results.items()
        },
        "verapdf": vera,
    }


def _note_lines(notes: tuple[Note, ...]) -> list[str]:
    lines: list[str] = []
    for n in notes[:SHOWN_NOTES]:
        where = f"page {n.page}: " if n.page is not None else ""
        lines.append(f"    - {where}{clean(n.message)}")
    if len(notes) > SHOWN_NOTES:
        lines.append(f"    ... and {len(notes) - SHOWN_NOTES} more (see --json)")
    return lines


def render_passes(results: Mapping[str, PassResult], *, dry: bool) -> list[str]:
    """Changes and pending items, grouped by pass."""
    lines: list[str] = []
    changed = {n: r for n, r in results.items() if r.changes}
    pending = {n: r for n, r in results.items() if r.pending}
    head = "Would change" if dry else "Changed"
    if changed:
        lines.append(f"{head}:")
        for name, res in changed.items():
            lines.append(f"  {name} ({len(res.changes)})")
            lines.extend(_note_lines(res.changes))
    else:
        lines.append("Nothing to change.")
    if pending:
        lines.append("Left for a person:")
        for name, res in pending.items():
            lines.append(f"  {name} ({len(res.pending)})")
            lines.extend(_note_lines(res.pending))
    return lines


def _rule_lines(rules: Mapping[str, int], result: VeraResult, title: str) -> list[str]:
    if not rules:
        return []
    lines = [f"  {title}:"]
    for rule, count in sorted(rules.items())[:SHOWN_RULES]:
        desc = clean(result.descriptions.get(rule, ""), 110)
        lines.append(f"    {rule}  x{count}  {desc}".rstrip())
        found = where.sentence([result.places.get(rule)])
        if found:
            lines.append(f"      {found}")
    if len(rules) > SHOWN_RULES:
        lines.append(f"    ... and {len(rules) - SHOWN_RULES} more (see --json)")
    return lines


def render_check_rules(v: Verification, fixable: Iterable[str]) -> list[str]:
    if not v.available:
        return [
            "veraPDF was not found, so only pdfremedy's own checks ran. "
            "To also list the failing PDF/UA-1 rules, run: pdfremedy setup-verapdf"
        ]
    if v.error is not None or v.before is None:
        return [f"veraPDF could not check the file: {clean(v.error or 'no result')}"]
    fix = set(fixable)
    before = v.before
    lines = [
        f"veraPDF {clean(v.version or '')}: {before.failed_checks} failed checks "
        f"in {len(before.rules)} rules"
    ]
    mine = {r: n for r, n in before.rules.items() if r in fix}
    rest = {r: n for r, n in before.rules.items() if r not in fix}
    lines += _rule_lines(mine, before, "pdfremedy can fix")
    lines += _rule_lines(rest, before, "needs a person or is not covered yet")
    return lines


def render_verification(v: Verification) -> list[str]:
    if not v.available:
        return [
            "veraPDF was not found; the output was not verified. "
            "To install it, run: pdfremedy setup-verapdf"
        ]
    if v.error is not None or v.before is None:
        return [f"veraPDF could not verify the output: {clean(v.error or 'no result')}"]
    after = v.after or v.before
    lines = [
        f"veraPDF {clean(v.version or '')}: failed checks {v.before.failed_checks} -> "
        f"{after.failed_checks}, failed rules {len(v.before.rules)} -> {len(after.rules)}"
    ]
    lines += _rule_lines(after.rules, after, "still failing")
    if v.worse:
        lines.append("WARNING: more failed checks after the fix in these rules:")
        for rule in v.worse:
            was = v.before.rules.get(rule, 0)
            desc = clean(after.descriptions.get(rule, ""), 110)
            lines.append(f"  {rule}: {was} -> {after.rules[rule]}  {desc}")
    if v.unmasked:
        lines.append(
            f"Tested for the first time, not caused by the fix: {', '.join(v.unmasked)}. "
            "veraPDF could not test this while the document had no metadata."
        )
    return lines

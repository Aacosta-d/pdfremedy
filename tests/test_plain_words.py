"""What a failed rule means, and what the person can do about it, in plain words."""

from __future__ import annotations

from pdfremedy import folder, html_report, report, rules
from pdfremedy.core.pipeline import PipelineResult
from pdfremedy.verapdf import VeraResult

FAILING_IN_THE_CORPUS = [
    "7.2-20",
    "7.2-10",
    "7.18.1-1",
    "7.21.8-1",
    "7.2-19",
    "7.21.5-1",
    "7.21.3.2-1",
    "7.2-18",
    "7.1-12",
    "7.10-2",
    "7.21.6-3",
    "7.2-4",
    "7.21.7-2",
    "7.2-15",
    "7.2-41",
]


def test_every_rule_seen_in_the_corpus_has_words() -> None:
    assert not [r for r in FAILING_IN_THE_CORPUS if r not in rules.PLAIN]


def test_the_words_are_short() -> None:
    for rule, said in rules.PLAIN.items():
        assert said.count(". ") <= 1 and len(said) <= 220 and "\u2014" not in said, rule


def test_the_report_says_what_failed() -> None:
    after = VeraResult(False, {"7.21.8-1": 2, "9.9-9": 1}, {"9.9-9": "A <new> rule"})
    checked = report.Verification(True, "1.30", after, after)
    result = PipelineResult(None, None, False, {})  # pyright: ignore[reportArgumentType]
    html = html_report._file(1, folder.FileOutcome("a.pdf", 1, result, checked))  # pyright: ignore[reportPrivateUsage]
    person = html.split("What still needs a person")[1].split('class="tech"')[0]
    assert rules.PLAIN["7.21.8-1"].replace("'", "&#x27;") in person
    assert "A &lt;new&gt; rule (9.9-9)" in person
    assert "veraPDF still reports failed rules" not in html

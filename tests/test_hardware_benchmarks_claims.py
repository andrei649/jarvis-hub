"""What the public pages say about hardware agrees with what the project knows.

Benchmarks (DRA-62, FB4): some rows of the table in HARDWARE_BENCHMARKS.md are measured, the others
read `— to measure —` because they need a card the owner does not have. README and COMPATIBILITY
must name both halves as the table has them today: neither a promise for every tier, nor a claim
that nothing is measured. When the owner fills a row, these tests ask for the sentence to follow.
"""

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
BENCH = REPO / "docs/HARDWARE_BENCHMARKS.md"
PLACEHOLDER = "— to measure —"
CLAIM_PAGES = ("README.md", "docs/COMPATIBILITY.md")


def _flat(rel: str) -> str:
    """The page as a reader sees it: one line, no emphasis marks, no quote or list prefixes."""
    text = (REPO / rel).read_text(encoding="utf-8")
    text = re.sub(r"(?m)^\s*(?:>\s?|[-*]\s+)+", "", text)
    return re.sub(r"\s+", " ", re.sub(r"[*`]", "", text))


def _unmeasured() -> bool:
    return PLACEHOLDER in BENCH.read_text(encoding="utf-8")


def _tiers() -> tuple[set[str], set[str]]:
    """(measured, still to measure) tiers of the throughput table; a tier needs all its rows."""
    rows = re.findall(r"(?m)^\| \*\*(\d+ GB|CPU-only)\*\*(.*)$", BENCH.read_text(encoding="utf-8"))
    waiting = {tier for tier, rest in rows if PLACEHOLDER in rest}
    return {tier for tier, _ in rows} - waiting, waiting


def _named(clause: str) -> set[str]:
    return {t if t == "CPU-only" else f"{t} GB" for t in re.findall(r"\d+|CPU-only", clause)}


def test_benchmarks_page_states_its_own_status_honestly() -> None:
    text = BENCH.read_text(encoding="utf-8")
    if _unmeasured():
        assert "awaiting measured runs" in text or "skeleton" in text.lower()


def test_no_doc_claims_measured_throughput_while_the_table_is_empty() -> None:
    if not _unmeasured():
        return  # the owner filled the table; the claim is true now
    for rel in CLAIM_PAGES:
        text = (REPO / rel).read_text(encoding="utf-8")
        for line in text.splitlines():
            if "HARDWARE_BENCHMARKS.md" not in line:
                continue
            lowered = line.lower()
            assert "measured tokens/sec per tier live in" not in lowered, rel
            assert "measured per-tier throughput:" not in lowered, rel


@pytest.mark.parametrize("rel", CLAIM_PAGES)
def test_no_page_says_nothing_is_measured_once_a_row_is(rel: str) -> None:
    measured, _ = _tiers()
    if not measured:
        return  # an empty table makes those sentences true again
    text = _flat(rel).lower()
    for stale in ("not measured yet", "still unfilled", "no numbers measured yet", "stays blank"):
        assert stale not in text, f"{rel} says {stale!r}, but {sorted(measured)} are measured"


@pytest.mark.parametrize("rel", CLAIM_PAGES)
def test_the_page_names_the_measured_and_the_unmeasured_tiers_of_the_table(rel: str) -> None:
    measured, waiting = _tiers()
    assert measured | waiting, "the throughput table was not found"
    said = re.search(r"[Tt]he ([^.;]+) rows are measured(?:[^.;]*; the ([^.;]+) rows are not)?",
                     _flat(rel))
    assert said, f"{rel} does not say which rows are measured"
    assert _named(said[1]) == measured, rel
    assert _named(said[2] or "") == waiting, rel

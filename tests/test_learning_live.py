"""Tests for H3.4 — Learning Loop live: health-based routing + bench promotion."""

import sys
import time
from pathlib import Path

import pytest

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from core.learning.loop import LearningLoop  # noqa: E402


@pytest.fixture
def loop(tmp_path):
    return LearningLoop(db_path=str(tmp_path / "learning"))


def _seed(loop, agent_id, n, success):
    for _ in range(n):
        loop.record(agent_id=agent_id, task="t", response="r", success=success, latency=0.1)


# ── Reading the records back ───────────────────────────────────────────────
def test_the_memory_ledgers_journal_in_the_same_folder_is_not_read_as_an_agents_records(loop, caplog):
    """The proposal ledger keeps its journal beside the records (``….json.reasons.jsonl``):
    every start read it as interactions, failed on its first line and logged a warning."""
    from core.learning.memory_proposals import MemoryProposalStore

    _seed(loop, "jarvis", 3, True)
    ledger = MemoryProposalStore(loop.db_path / "memory_proposals.json")
    assert ledger.admit("chat-a") and ledger.revoke("chat-a", "undecidable")
    ledger.flush()
    assert ledger.journal_path.read_text(encoding="utf-8").strip()

    with caplog.at_level("WARNING"):
        again = LearningLoop(db_path=str(loop.db_path))
    assert [r.agent_id for r in again.interactions] == ["jarvis"] * 3
    assert not [r for r in caplog.records if "Failed to load" in r.getMessage()]


# ── Health scoring & ranking ───────────────────────────────────────────────
def test_success_rate_untracked_is_neutral(loop):
    assert loop.get_success_rate("nobody") == 1.0


def test_rank_candidates_prefers_healthier(loop):
    _seed(loop, "good", 10, success=True)
    _seed(loop, "bad", 10, success=False)
    assert loop.rank_candidates(["bad", "good"]) == ["good", "bad"]


def test_rank_is_stable_on_ties(loop):
    # No history → equal neutral score → input order preserved.
    assert loop.rank_candidates(["b", "a", "c"]) == ["b", "a", "c"]


def test_is_unhealthy_requires_min_sample(loop):
    _seed(loop, "x", 2, success=False)  # below UNHEALTHY_MIN_SAMPLE
    assert loop.is_unhealthy("x") is False


def test_is_unhealthy_flags_failing_agent(loop):
    _seed(loop, "x", 8, success=False)
    assert loop.is_unhealthy("x") is True


def test_healthy_agent_not_flagged(loop):
    _seed(loop, "x", 8, success=True)
    assert loop.is_unhealthy("x") is False


# ── Bench promotion suggestions ────────────────────────────────────────────
def test_no_promotion_below_threshold(loop):
    _seed(loop, "vision", 19, success=True)  # default rule: bruce <- vision @ 20
    assert loop.suggest_promotions() == []


def test_promotion_suggested_at_threshold(loop):
    _seed(loop, "vision", 20, success=True)
    sugg = loop.suggest_promotions()
    assert len(sugg) == 1
    assert sugg[0]["bench_agent"] == "bruce"
    assert sugg[0]["source_agent"] == "vision"
    assert sugg[0]["count"] == 20


def test_promotion_skipped_when_already_active(loop):
    _seed(loop, "vision", 25, success=True)
    assert loop.suggest_promotions(active_ids={"bruce"}) == []


def test_promotion_respects_time_window(loop):
    # Record 20 interactions but stamp them older than the 30d window.
    old = time.time() - (40 * 86400)
    for _ in range(20):
        loop.record(agent_id="vision", task="t", response="r", success=True, latency=0.1)
        loop.interactions[-1].timestamp = old
    assert loop.suggest_promotions() == []


def test_custom_promotion_rules(loop):
    loop.set_promotion_rules({"natasha": {"source": "ultron", "threshold": 3, "window_days": 7}})
    _seed(loop, "ultron", 3, success=True)
    sugg = loop.suggest_promotions()
    assert sugg[0]["bench_agent"] == "natasha"


def test_get_stats_includes_suggestions(loop):
    _seed(loop, "vision", 20, success=True)
    stats = loop.get_stats()
    assert stats["promotion_suggestions"][0]["bench_agent"] == "bruce"
    # active filter removes the suggestion
    assert loop.get_stats(active_ids={"bruce"})["promotion_suggestions"] == []


# ── Route tracking ──────────────────────────────────────────

def test_record_route_name_default(loop):
    """route_name defaults to empty string."""
    loop.record(agent_id="jarvis", task="t", response="r", success=True, latency=0.1)
    assert loop.interactions[0].route_name == ""


def test_record_route_name_custom(loop):
    """route_name is stored on InteractionRecord."""
    loop.record(agent_id="jarvis", task="t", response="r", success=True, latency=0.1, route_name="cloud-flash")
    assert loop.interactions[0].route_name == "cloud-flash"


def test_get_route_counts_empty(loop):
    """No interactions returns empty dict."""
    assert loop.get_route_counts() == {}


def test_get_route_counts_mixed(loop):
    """Route counts are aggregated correctly."""
    for route in ["local", "cloud-flash", "local", "cloud-pro", "local"]:
        loop.record(agent_id="jarvis", task="t", response="r", success=True, latency=0.1, route_name=route)
    counts = loop.get_route_counts()
    assert counts["local"] == 3
    assert counts["cloud-flash"] == 1
    assert counts["cloud-pro"] == 1

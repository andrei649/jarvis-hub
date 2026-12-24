"""The learning loop's state is readable: whether it is on, when it last reviewed a turn, and
why the last one was not reviewed (no local model, the daily limit, an answer cut off, …).

Driven through the real turn bookkeeping, reviewer, settings store and routes of the H443 hub;
only the local model's transport is a double.
"""

from __future__ import annotations

import asyncio
import time
from datetime import date

import pytest

from agents.core import estop
from agents.core.learning import background_review as br
from tests.test_h443_review_loop import (  # noqa: F401 — `hub` is the fixture
    ADMIN,
    CHAT_MODEL,
    GUEST_WEB,
    OWNER_WEB,
    _end_turn,
    _reply,
    _set,
    _turn_context,
    hub,
)

CUT_OFF = '{"user_facts": ["prefers gre'


class _NoLocalModel:
    """The router's fail-closed local property, with nothing behind it."""

    active_model = CHAT_MODEL

    @property
    def local_backend(self):
        raise RuntimeError("no local backend")


def _panel(hub):
    """What the Self-improvement panel is given about the learning loop."""
    reply = hub.client.get("/api/self-improvement/status", headers=ADMIN)
    assert reply.status_code == 200, reply.text
    return reply.json()["cognition"]


def _review(hub):
    """What the Cognition panel is given."""
    reply = hub.client.get("/api/cognition/learning", headers=ADMIN)
    assert reply.status_code == 200, reply.text
    return reply.json()["review"]


async def test_a_loop_that_is_on_and_has_reviewed_nothing_says_so(hub):
    assert _panel(hub) == {"enabled": True, "review_enabled": True, "available": True, "reviews_today": 0,
                           "cut_offs_today": 0, "daily_budget": 20, "last_review_at": None, "last_review": None}


@pytest.mark.parametrize("off,shown", [("cognition.enabled", (False, False)),
                                       ("cognition.review_enabled", (True, False))])
async def test_the_status_says_which_switch_keeps_the_loop_off(hub, off, shown):
    _set(hub, off, False)
    await _end_turn(hub, "tea", "Noted.")
    state = _panel(hub)
    assert (state["enabled"], state["review_enabled"]) == shown
    assert state["last_review"] is None and state["reviews_today"] == 0


def test_the_loop_reads_on_as_soon_as_the_bundle_has_answered(hub):
    _set(hub, "cognition.enabled", False)
    assert hub.client.post("/api/self-improvement/enable", headers=ADMIN).status_code == 200
    assert _panel(hub)["review_enabled"] is True


async def test_a_review_that_ran_says_when_and_how_much_it_kept_and_no_fact(hub):
    before = time.time()
    hub.model.replies.append(_reply(user=["prefers green tea"]))
    await _end_turn(hub, "I only drink green tea", "Noted.")
    reply = hub.client.get("/api/self-improvement/status", headers=ADMIN)
    state = reply.json()["cognition"]
    assert state["last_review"]["ran"] is True and state["last_review"]["reason"] == ""
    assert state["last_review"]["kept"] == 1 and state["last_review"]["trigger"] == "turn"
    assert before <= state["last_review_at"] == state["last_review"]["ts"] <= time.time()
    assert state["reviews_today"] == 1 and "green tea" not in reply.text


async def test_with_no_local_model_both_screens_are_told_why_and_when(hub):
    await _end_turn(hub, "first", "Noted.")
    reviewed = _panel(hub)["last_review_at"]
    hub.orch.llm_router = _NoLocalModel()
    before = time.time()
    await _end_turn(hub, "tea", "Noted.")
    for state in (_panel(hub), _review(hub)):
        outcome = state.get("last_review") or state["last_outcome"]
        assert (outcome["ran"], outcome["reason"]) == (False, "llm_error") and outcome["ts"] >= before
        assert state["last_review_at"] == reviewed            # the last one that did run is not lost


@pytest.mark.parametrize("budget,turns,reason,today", [(1, 2, "daily_budget", 1), (0, 1, "reviews_off", 0)])
async def test_a_turn_past_the_daily_limit_says_the_limit_stopped_it(hub, budget, turns, reason, today):
    _set(hub, "learning.review_daily_budget", budget)
    for n in range(turns):
        await _end_turn(hub, f"turn {n}", "Noted.")
    assert len(hub.model.prompts) == today
    for state in (_panel(hub), _review(hub)):
        assert (state["reviews_today"], state["daily_budget"]) == (today, budget)
        assert (state.get("last_review") or state["last_outcome"])["reason"] == reason


async def test_an_answer_cut_off_is_named_also_once_it_has_used_up_the_day(hub):
    _set(hub, "learning.review_daily_budget", 1)
    hub.model.replies.append(CUT_OFF)
    await _end_turn(hub, "tea", "Noted.")
    assert _panel(hub)["last_review"]["reason"] == "review_unparsed" and _panel(hub)["cut_offs_today"] == 1
    await _end_turn(hub, "more tea", "Noted.")
    assert _panel(hub)["last_review"]["reason"] == "daily_budget_cut_off"


async def test_a_message_that_stopped_the_review_is_named(hub):
    hub.model.gate = asyncio.Event()
    await _end_turn(hub, "one", "Noted.", wait=False)
    while not hub.model.prompts:
        await asyncio.sleep(0.005)
    await hub.orch.cancel_background_review("web-1")          # what the next message does first
    assert _panel(hub)["last_review"]["reason"] == "superseded" and _panel(hub)["reviews_today"] == 0


async def test_a_reply_that_was_an_error_message_is_named(hub):
    """With no model at all the reply itself is the hub's error text: there is nothing to review."""
    await _end_turn(hub, "tea", "[Error: no model is loaded]")
    assert not hub.model.prompts and _panel(hub)["last_review"]["reason"] == "reply_failed"


@pytest.mark.parametrize("key,value,reason", [("autonomy.mode", "off", "approvals_off"),
                                              ("learning.review_tools", [], "no_tools")])
async def test_a_setting_that_pauses_the_loop_is_named(hub, key, value, reason):
    _set(hub, key, value)
    await _end_turn(hub, "tea", "Noted.")
    assert not hub.model.prompts and _panel(hub)["last_review"]["reason"] == reason


async def test_the_emergency_stop_is_named(hub):
    estop.engage(reason="test")
    await _end_turn(hub, "tea", "Noted.")
    assert not hub.model.prompts and _panel(hub)["last_review"]["reason"] == "paused"


async def test_a_guest_turn_and_a_turn_that_only_waits_its_turn_leave_the_state_as_it_was(hub):
    hub.orch.llm_router, router = _NoLocalModel(), hub.orch.llm_router
    await _end_turn(hub, "tea", "Noted.")
    state = _panel(hub)
    hub.orch.llm_router = router
    await _end_turn(hub, "hello", "[Error: no model]", principal=GUEST_WEB, session="web-guest")
    _set(hub, "learning.review_cadence", "every_n_turns")
    await _end_turn(hub, "one", "Noted.")                     # counted toward the next pass, not refused
    assert not hub.model.prompts and _panel(hub) == state and state["last_review"]["reason"] == "llm_error"


async def test_yesterdays_count_is_not_shown_as_todays(hub, monkeypatch):
    await _end_turn(hub, "tea", "Noted.")
    assert _panel(hub)["reviews_today"] == 1

    class _Tomorrow(date):
        @classmethod
        def today(cls):
            return cls(2999, 1, 1)

    monkeypatch.setattr(br, "date", _Tomorrow)
    assert (_panel(hub)["reviews_today"], _review(hub)["reviews_today"]) == (0, 0)
    assert _panel(hub)["last_review"]["ran"] is True


async def test_a_review_the_owner_asked_for_is_told_apart(hub):
    with _turn_context(OWNER_WEB, "web", "web-1"):
        scope = hub.orch._review_scope("web", "web-1")
    assert (await hub.orch.reviewer.run_on_demand("user: I drink tea", scope=scope))["ran"] is True
    assert _panel(hub)["last_review"]["trigger"] == "refine"


def test_a_hub_without_its_cognition_says_unavailable_not_off_by_choice(hub, monkeypatch):
    monkeypatch.setattr(hub.orch, "cognition", None)
    assert _panel(hub) == {"enabled": False, "review_enabled": False, "available": False}

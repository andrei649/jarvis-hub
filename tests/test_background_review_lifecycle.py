"""H403 — the per-turn background review's lifecycle around the session it reviews.

Hermes cancels its review fork the moment a new user turn arrives, attributes the fork's
usage back to the parent session, and prints a review action summary line. Nerva's review
is one strict-local structured call spawned fire-and-forget after a turn; these tests pin
the three pieces this row still lacked: a new turn on the session cancels its in-flight
review (and only that session's), the task registry never leaks a task or logs a
cancellation as a failure, the review's provider-certified usage lands on the parent
session in the cost ledger under a ``background_review`` purpose, and the action summary
reaches the owner beside the session's next reply (H674 turn notices) instead of only
the log.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
from types import SimpleNamespace

import httpx
import pytest

from agents.core import cost_tracker
from agents.core import orchestrator as orch_module
from agents.core.commands import Principal
from agents.core.learning.background_review import BackgroundReviewer, action_summary
from agents.core.learning.memory_proposals import MemoryProposalStore
from agents.core.learning.review_policy import (
    EXPLAIN_PREFIX,
    MAX_SAVED_LINE_CHARS,
    NOTICE_PREFIX,
    ReviewNotice,
    ReviewNoticeStore,
    ReviewScope,
    unclean_explanation,
)
from agents.core.llm.egress import llm_async_client
from agents.core.llm.tool_protocol import TokenUsage
from agents.core.llm.usage_context import report_text_usage
from agents.core.orchestrator import Orchestrator, bind_turn_principal, reset_turn_principal
from agents.core.turn_notices import open_turn_notices, reset_turn_notices
from agents.core.turn_usage import model_usage_scope

NOTHING = '{"nothing": true}'
ONE_FACT = '{"user_facts": ["prefers tea"], "agent_facts": [], "corrections": [], "skill_updates": []}'


class _Store:
    def __init__(self):
        self.facts = []

    def put(self, fact):
        self.facts.append(fact)

    def list(self):
        return list(self.facts)


class _Living:
    def __init__(self):
        self.user_core = _Store()
        self.core = _Store()


class _Memory:
    def __init__(self):
        self.conversation = SimpleNamespace(foreign_origins=set(), sessions={})

    async def get_history(self, key, last_n=None):
        return [{"role": "user", "content": "hello"}]


class _WatchedFromTheStart(MemoryProposalStore):
    """These tests are about the review's lifecycle around a session (cancel, usage, the
    summary's delivery), over a stand-in conversation store. Whether a conversation is
    clean is H443's own subject (tests/test_h443_review_loop.py, on the real stores):
    here every conversation is one the hub watched clean from its first turn."""

    def is_clean(self, session_id):
        return True

    def session_clean(self, session_id, turns=None):
        return True


def _reviewer(llm, **settings):
    values = {"learning.review_daily_budget": 20, **settings}
    return BackgroundReviewer(llm, living=_Living(), get_setting=lambda k, d=None: values.get(k, d))


def _orch(monkeypatch, reviewer, session="web-1"):
    monkeypatch.setattr("agents.core.foreign_history.status", lambda *a: SimpleNamespace(tainted=False))
    orch = Orchestrator.__new__(Orchestrator)
    orch.memory = _Memory()
    orch.checkpoints = None
    orch.cognition = SimpleNamespace(sub_enabled=lambda name: name == "review_enabled")
    orch.reviewer = reviewer
    orch._session_id_default = session
    # H443: the review inherits the turn, so the hub it runs in has settings to read
    # (the approval dial) and the ledger of conversations watched clean from their start.
    orch._runtime_settings = {}
    orch.memory_proposals = _WatchedFromTheStart(None)
    return orch


@contextlib.contextmanager
def _on_session(sid):
    token = orch_module._active_session.set(sid)
    try:
        yield
    finally:
        orch_module._active_session.reset(token)


def _stuck():
    gate = asyncio.Event()

    async def llm(prompt):
        await gate.wait()
        return NOTHING

    return gate, llm


@pytest.fixture(autouse=True)
def _owner_principal():
    """The review summary is the owner's: these tests run as the admin unless one says
    otherwise (``_as``)."""
    token = bind_turn_principal(Principal(channel="web", sender="1", admin=True))
    yield
    reset_turn_principal(token)


@contextlib.contextmanager
def _as(*, admin, channel="telegram", sender="999"):
    token = bind_turn_principal(Principal(channel=channel, sender=sender, admin=admin, chat="-100group"))
    try:
        yield
    finally:
        reset_turn_principal(token)


@pytest.fixture(autouse=True)
def _own_cost_ledger(monkeypatch, tmp_path):
    monkeypatch.setattr(cost_tracker, "_store_path", lambda: tmp_path / "cost_usage.json")
    cost_tracker.reset()
    yield
    cost_tracker.reset()


# ── cancellation on a new user turn ───────────────────────────────────────────

def test_a_new_turn_cancels_the_sessions_in_flight_review_and_leaves_no_task(monkeypatch, caplog):
    gate, llm = _stuck()
    reviewer = _reviewer(llm)
    orch = _orch(monkeypatch, reviewer)

    async def scenario():
        assert orch._spawn_background_review("hi", "hello", "web") is None
        task = orch._review_tasks["web-1"]
        await asyncio.sleep(0.05)
        assert reviewer._in_flight == 1 and reviewer._day_count == 1
        with caplog.at_level(logging.DEBUG, logger="jarvis"):
            cancelled = await orch._settle_background_review("web-1")
        return task, cancelled

    task, cancelled = asyncio.run(scenario())
    assert cancelled is True and task.cancelled()
    assert orch._review_tasks == {}
    # The pass that was cut short ran no review: it costs no budget and holds no flag.
    assert reviewer._in_flight == 0 and reviewer._day_count == 0
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_turn_on_another_session_leaves_the_review_running(monkeypatch):
    gate, llm = _stuck()
    orch = _orch(monkeypatch, _reviewer(llm))

    async def scenario():
        with _on_session("web-1"):
            orch._spawn_background_review("hi", "hello", "web")
        task = orch._review_tasks["web-1"]
        await asyncio.sleep(0)
        assert await orch._settle_background_review("web-2") is False
        assert not task.done() and orch._review_tasks == {"web-1": task}
        gate.set()
        await task
        return task

    task = asyncio.run(scenario())
    assert task.done() and not task.cancelled() and orch._review_tasks == {}


def test_a_new_review_for_the_session_replaces_the_one_in_flight(monkeypatch):
    gate, llm = _stuck()
    orch = _orch(monkeypatch, _reviewer(llm))

    async def scenario():
        orch._spawn_background_review("a", "b", "web")
        first = orch._review_tasks["web-1"]
        await asyncio.sleep(0)
        orch._spawn_background_review("c", "d", "web")
        second = orch._review_tasks["web-1"]
        with contextlib.suppress(asyncio.CancelledError):
            await first
        gate.set()
        await second
        return first, second

    first, second = asyncio.run(scenario())
    assert first is not second and first.cancelled() and second.done()
    assert orch._review_tasks == {}


def test_cancelling_a_review_does_not_swallow_the_callers_own_cancellation(monkeypatch):
    gate, llm = _stuck()
    orch = _orch(monkeypatch, _reviewer(llm))

    async def scenario():
        orch._spawn_background_review("hi", "hello", "web")
        await asyncio.sleep(0)
        settler = asyncio.create_task(orch._settle_background_review("web-1"))
        await asyncio.sleep(0)
        settler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await settler

    asyncio.run(scenario())


def test_user_turns_settle_the_review_before_the_turn_is_recorded():
    for method in (Orchestrator._handle_input, Orchestrator._handle_input_stream_prepared):
        assert "Orchestrator._preprocess_turn(self" in inspect.getsource(method)
    source = inspect.getsource(Orchestrator._preprocess_turn)
    settle = source.index("_settle_background_review(")
    assert source.index("self._resolve_session(") < settle < source.index('add_turn(self.session_id, "user"')


# ── usage attribution to the parent session ───────────────────────────────────

async def _local_review_call(prompt):
    """A review call the way production makes it: one accepted local dispatch whose
    provider-certified counts are published to the task's usage collector."""
    client = llm_async_client("lm-studio", transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"ok": True})))
    try:
        with model_usage_scope(model="google/gemma-4-31b-a4b", route="local"):
            await client.post("http://127.0.0.1:1234/v1/chat/completions",
                              json={"model": "google/gemma-4-31b-a4b"})
            report_text_usage(TokenUsage(input_tokens=120, output_tokens=30, counts_complete=True))
    finally:
        await client.aclose()
    return ONE_FACT


def test_review_usage_is_attributed_to_the_parent_session(monkeypatch):
    reviewer = _reviewer(_local_review_call)
    orch = _orch(monkeypatch, reviewer)

    async def scenario():
        with _on_session("web-1"):
            await orch._background_review_task("hi", "hello")

    asyncio.run(scenario())
    session = cost_tracker.session_usage("web-1")
    assert session["input_tokens"] == 120 and session["output_tokens"] == 30 and session["calls"] == 1
    assert session["purposes"]["background_review"] == {
        "calls": 1, "input_tokens": 120, "output_tokens": 30, "cost_usd": 0.0}
    meter = cost_tracker.get_summary()["agents"]["background_review"]
    assert (meter["input_tokens"], meter["output_tokens"], meter["cost_usd"]) == (120, 30, 0.0)
    usage = reviewer.last_result["usage"]
    assert usage["session_id"] == "web-1" and usage["purpose"] == "background_review"
    assert (usage["input_tokens"], usage["output_tokens"]) == (120, 30)
    assert usage["model"] == "google/gemma-4-31b-a4b" and usage["usage_basis"] == "provider_complete"


def test_a_review_whose_counts_are_unknown_is_named_not_invented(monkeypatch):
    async def llm(prompt):
        with model_usage_scope(model="google/gemma-4-31b-a4b", route="local"):
            pass                    # a generation scope that sent nothing: unknown, not zero
        return NOTHING

    reviewer = _reviewer(llm)
    orch = _orch(monkeypatch, reviewer)
    asyncio.run(orch._background_review_task("hi", "hello"))
    assert cost_tracker.session_usage("web-1") is None
    assert "background_review" not in cost_tracker.get_summary()["agents"]
    assert reviewer.last_result["usage"]["usage_basis"] == "unknown"
    assert reviewer.last_result["usage"]["input_tokens"] is None


def test_the_session_ledger_sums_turns_and_reviews_and_is_bounded(monkeypatch):
    cost_tracker.record("jarvis", 100, 40, model="local", route="local", session_id="s-1", purpose="turn")
    cost_tracker.record("background_review", 50, 10, model="local", route="local",
                        session_id="s-1", purpose="background_review")
    cost_tracker.record("jarvis", 7, 3, model="local", route="local", session_id="s-1")
    session = cost_tracker.session_usage("s-1")
    assert (session["input_tokens"], session["output_tokens"], session["calls"]) == (157, 53, 3)
    assert session["purposes"]["turn"]["calls"] == 2 and session["purposes"]["background_review"]["calls"] == 1
    assert cost_tracker.session_usage("") is None and cost_tracker.session_usage("nope") is None
    monkeypatch.setattr(cost_tracker, "_MAX_SESSIONS", 2)
    cost_tracker.record("jarvis", 1, 1, model="local", route="local", session_id="s-2")
    cost_tracker.record("jarvis", 1, 1, model="local", route="local", session_id="s-3")
    assert cost_tracker.session_usage("s-1") is None          # the oldest went
    assert cost_tracker.session_usage("s-2") and cost_tracker.session_usage("s-3")
    # The ledger survives a reload the way the per-agent rollup does.
    cost_tracker._state["loaded"] = False
    cost_tracker._sessions.clear()
    assert cost_tracker.session_usage("s-3")["calls"] == 1


def test_the_turn_record_site_names_its_session_under_the_reviews_key():
    source = inspect.getsource(Orchestrator._answer_rows)       # H426: the turn's cost rows are made here
    assert '"purpose": "turn"' in source
    assert '"session_id": Orchestrator._review_key(getattr(self, "session_id", None))' in source
    assert Orchestrator._review_key(None) == Orchestrator._review_key("") == "default"


def test_a_stored_session_row_missing_counters_loads_whole(monkeypatch, tmp_path):
    path = tmp_path / "cost_usage.json"
    path.write_text(json.dumps({"agents": {}, "daily": {}, "sessions": {
        "old": {"purposes": {"turn": {"calls": "3"}}, "calls": 1},
        "bad": [], "worse": {"purposes": 7}}}), encoding="utf-8")
    monkeypatch.setattr(cost_tracker, "_store_path", lambda: path)
    cost_tracker._state["loaded"] = False
    cost_tracker._sessions.clear()
    assert cost_tracker.session_usage("old") == {
        "calls": 1, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "updated_at": 0.0,
        "purposes": {"turn": {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}}}
    assert cost_tracker.session_usage("bad") is None and cost_tracker.session_usage("worse") is None
    cost_tracker.record("jarvis", 1, 1, model="local", route="local", session_id="old")
    assert cost_tracker.session_usage("old")["calls"] == 2


# ── one refund, not two ───────────────────────────────────────────────────────

def test_a_refine_that_times_out_is_refunded_once_above_zero(monkeypatch):
    from agents.core.learning import background_review as br
    monkeypatch.setattr(br, "REFINE_TIMEOUT_S", 0.2)
    gate, llm = _stuck()
    reviewer = _reviewer(llm, **{"learning.review_daily_budget": 5})
    reviewer.should_run()
    reviewer._day_count = 2                                   # two real reviews already had
    assert asyncio.run(reviewer.run_on_demand("user: x"))["reason"] == "llm_timeout"
    assert reviewer.status()["reviews_today"] == 2


def test_a_cancelled_per_turn_review_is_refunded_once_above_zero(monkeypatch):
    gate, llm = _stuck()
    reviewer = _reviewer(llm, **{"learning.review_daily_budget": 5})
    reviewer.should_run()
    reviewer._day_count = 2
    orch = _orch(monkeypatch, reviewer)

    async def scenario():
        orch._spawn_background_review("hi", "hello", "web")
        await asyncio.sleep(0.05)
        assert reviewer.status()["reviews_today"] == 3            # the pass spent its unit
        assert await orch._settle_background_review("web-1") is True

    asyncio.run(scenario())
    assert reviewer.status()["reviews_today"] == 2 and reviewer._in_flight == 0


# ── the action summary reaches the owner ──────────────────────────────────────

def test_action_summary_is_one_line_or_nothing():
    assert action_summary(None) == ""
    assert action_summary({"ran": False, "reason": "llm_error", "actions": []}) == ""
    assert action_summary({"ran": True, "nothing": True, "actions": []}) == ""
    assert action_summary({"ran": True, "actions": ["User profile updated (+1)",
                                                      "Skill 'deploy' patch proposed (pending approval)"]}) == \
        "Background review: User profile updated (+1); Skill 'deploy' patch proposed (pending approval)"


def test_the_action_summary_reaches_the_owner_beside_the_sessions_next_reply(monkeypatch):
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm))

    async def scenario():
        await orch._background_review_task("I like tea", "noted")
        assert orch._review_notices == {"web-1": "Background review: User profile updated (+1)"}
        # No collector open (a channel without the HUD): the summary is kept for a reply
        # that can show it, not dropped.
        await orch._settle_background_review("web-1")
        assert orch._review_notices == {"web-1": "Background review: User profile updated (+1)"}
        sink, token = open_turn_notices()
        try:
            await orch._settle_background_review("web-1")
            await orch._settle_background_review("web-1")            # shown once
        finally:
            reset_turn_notices(token)
        return sink

    sink = asyncio.run(scenario())
    assert sink == [{"code": "background_review", "text": "Background review: User profile updated (+1)"}]
    assert orch._review_notices == {}


def test_a_review_that_found_nothing_leaves_no_notice(monkeypatch):
    async def llm(prompt):
        return NOTHING

    orch = _orch(monkeypatch, _reviewer(llm))
    asyncio.run(orch._background_review_task("hi", "hello"))
    assert not orch.__dict__.get("_review_notices")


def test_a_channel_turn_carries_the_summary_in_its_reply(monkeypatch):
    """A Telegram/Slack/voice owner has no HUD: the channel turn collects the notices
    the way /chat does and the reply carries them as system lines."""
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm))
    seen = []

    async def handle_input(text, channel):
        # stands for the real prologue, whose order the source test above pins
        await orch._settle_background_review(orch.session_id)
        seen.append((text, channel))
        return "Noted."

    orch.handle_input = handle_input

    async def scenario():
        await orch._background_review_task("I like tea", "noted")
        return await orch._channel_turn("thanks", "telegram", observe_only=False)

    reply = asyncio.run(scenario())
    assert seen == [("thanks", "telegram")]
    assert reply == "Noted.\n\nℹ Background review: User profile updated (+1)"
    assert orch._review_notices == {}
    assert asyncio.run(orch._channel_turn("again", "telegram", observe_only=False)) == "Noted."


def test_channel_notices_leave_silent_and_typed_replies_alone():
    from agents.core.channels.ephemeral import EphemeralReply
    notes = [{"code": "x", "text": "a note"}, {"code": "y", "text": " "}, "junk"]
    assert Orchestrator._with_channel_notices("", notes) == ""
    assert Orchestrator._with_channel_notices(None, notes) is None
    typed = EphemeralReply("busy")
    assert Orchestrator._with_channel_notices(typed, notes) is typed
    assert Orchestrator._with_channel_notices("ok \n", notes) == "ok\n\nℹ a note"
    assert Orchestrator._with_channel_notices("ok", []) == "ok"


def test_a_summary_from_another_conversation_reaches_the_owners_next_turn(monkeypatch):
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm))

    async def scenario():
        with _on_session("s-old"):                 # the review ran after that chat's last reply
            await orch._background_review_task("I like tea", "noted")
        await orch._background_review_task("I like tea", "noted")      # and one on web-1
        sink, token = open_turn_notices()
        try:
            await orch._settle_background_review("web-1")
        finally:
            reset_turn_notices(token)
        return sink

    sink = asyncio.run(scenario())
    assert sink == [{"code": "background_review", "text":
                     "Background review: User profile updated (+1)\n"
                     "Background review: User profile updated (+1) (conversation s-old)"}]
    assert orch._review_notices == {}


def test_one_reply_shows_a_few_summaries_and_keeps_the_rest(monkeypatch):
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm, **{"learning.review_daily_budget": 1000}))
    monkeypatch.setattr(orch_module, "_REVIEW_NOTICE_LINES", 2)

    async def scenario():
        for n in range(4):
            with _on_session(f"s-{n}"):
                await orch._background_review_task("hi", "hello")
        sink, token = open_turn_notices()
        try:
            await orch._settle_background_review("s-3")
        finally:
            reset_turn_notices(token)
        return sink

    sink = asyncio.run(scenario())
    assert sink[0]["text"].splitlines() == ["Background review: User profile updated (+1)",
                                            "Background review: User profile updated (+1) (conversation s-0)"]
    assert list(orch._review_notices) == ["s-1", "s-2"]


def test_pending_summaries_are_bounded_per_process(monkeypatch):
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm, **{"learning.review_daily_budget": 1000}))
    monkeypatch.setattr(orch_module, "_REVIEW_NOTICES_LIMIT", 3)

    async def scenario():
        for n in range(5):
            with _on_session(f"s-{n}"):
                await orch._background_review_task("hi", "hello")

    asyncio.run(scenario())
    assert list(orch._review_notices) == ["s-2", "s-3", "s-4"]


def test_the_orchestrator_declares_the_registry_and_the_notices():
    source = inspect.getsource(Orchestrator.__init__)
    assert "self._review_tasks: dict[str, asyncio.Task] = {}" in source
    assert "self._review_notices: dict[str, str] = {}" in source


# ── the summary is the owner's: no leak to anyone else ────────────────────────

OWNER_LINE = "Background review: User profile updated (+1)"


def _owner_review_pending(orch, sessions=("owner-private-session",)):
    async def scenario():
        for sid in sessions:
            with _on_session(sid):
                await orch._background_review_task("my secret", "noted")

    asyncio.run(scenario())
    assert set(orch._review_notices) == set(sessions)


def _stranger_orch(monkeypatch):
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm, **{"learning.review_daily_budget": 1000}))

    async def handle_input(text, channel):
        await orch._settle_background_review(orch.session_id)
        return "hi"

    orch.handle_input = handle_input
    return orch


def test_regression_a_strangers_channel_turn_gets_nothing_of_the_owners_reviews(monkeypatch):
    """The reproduced leak: a non-admin Telegram sender in a group got the owner's
    summary and the owner's session id appended to the reply."""
    orch = _stranger_orch(monkeypatch)
    _owner_review_pending(orch)
    before = dict(orch._review_notices)

    async def scenario():
        with _as(admin=False), _on_session("stranger-session"):
            return await orch._channel_turn("hello", "telegram", observe_only=False)

    reply = asyncio.run(scenario())
    assert reply == "hi" and "owner-private-session" not in reply and "ℹ" not in reply
    assert orch._review_notices == before                  # kept, for the owner


def test_a_stranger_sharing_the_owners_session_gets_its_summary_neither(monkeypatch):
    """memory.cross_channel_sessions: one session id for everyone on the box."""
    orch = _stranger_orch(monkeypatch)
    _owner_review_pending(orch, ("shared",))

    async def scenario():
        with _as(admin=False), _on_session("shared"):
            return await orch._channel_turn("hello", "slack", observe_only=False)

    assert asyncio.run(scenario()) == "hi"
    assert orch._review_notices == {"shared": OWNER_LINE}


def test_a_non_admin_web_turn_gets_no_lines_and_consumes_none(monkeypatch):
    """agents/web.py binds the token's principal and opens the collector around the
    turn: the orchestrator's gate is what the HUD path rests on."""
    orch = _stranger_orch(monkeypatch)
    _owner_review_pending(orch, ("owner-private-session", "other"))

    async def web_turn(admin, sid):
        sink, token = open_turn_notices()
        try:
            with _as(admin=admin, channel="web", sender=None), _on_session(sid):
                await orch._settle_background_review(sid)
        finally:
            reset_turn_notices(token)
        return sink

    assert asyncio.run(web_turn(False, "other")) == []
    assert asyncio.run(web_turn(False, "somebody-else")) == []
    assert set(orch._review_notices) == {"owner-private-session", "other"}
    sink = asyncio.run(web_turn(True, "owner-private-session"))        # the owner still gets them
    assert sink[0]["text"].splitlines() == [OWNER_LINE, OWNER_LINE + " (conversation other)"]
    assert orch._review_notices == {}


def test_the_owners_next_channel_turn_still_gets_what_a_stranger_could_not(monkeypatch):
    orch = _stranger_orch(monkeypatch)
    _owner_review_pending(orch)

    async def turn(admin, sid):
        with _as(admin=admin), _on_session(sid):
            return await orch._channel_turn("hello", "telegram", observe_only=False)

    assert asyncio.run(turn(False, "stranger-session")) == "hi"
    owner = asyncio.run(turn(True, "owner-session"))
    assert owner == f"hi\n\nℹ {OWNER_LINE} (conversation owner-private-session)"
    assert orch._review_notices == {}


def test_a_strangers_own_review_is_not_queued_for_the_owner(monkeypatch):
    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm))

    async def scenario():
        with _as(admin=False), _on_session("stranger-session"):
            await orch._background_review_task("hi", "hello")

    asyncio.run(scenario())
    assert not orch.__dict__.get("_review_notices")


@pytest.mark.parametrize("channel", ["voice", "webhook", "gateway", "email", "mcp"])
def test_voice_and_machine_replies_carry_no_footer_and_the_summary_waits(monkeypatch, channel):
    orch = _stranger_orch(monkeypatch)
    _owner_review_pending(orch, ("owner-private-session",))

    async def scenario():
        with _on_session("owner-session"):                   # the owner, admin
            return await orch._channel_turn("hello", channel, observe_only=False)

    assert asyncio.run(scenario()) == "hi"
    assert orch._review_notices == {"owner-private-session": OWNER_LINE}


def test_a_streamed_draft_finishes_with_the_notice_bearing_owner_reply(monkeypatch):
    class Draft:
        def __init__(self):
            self.pushed, self.final = [], None

        async def push(self, token):
            self.pushed.append(token)

        async def finish(self, text):
            self.final = text

    async def llm(prompt):
        return ONE_FACT

    orch = _orch(monkeypatch, _reviewer(llm))
    _owner_review_pending(orch, ("old",))
    draft = Draft()

    async def handle_input_stream(text, channel, on_token=None):
        await orch._settle_background_review(orch.session_id)
        await on_token("Hel")
        await on_token("lo")
        return "Hello"

    orch.handle_input_stream = handle_input_stream

    async def scenario():
        with _on_session("web-1"):
            reply = await orch._channel_turn("hi", "telegram", observe_only=False, draft=draft)
        await draft.finish(reply)               # what the channel router does with the response
        return reply

    reply = asyncio.run(scenario())
    assert draft.pushed == ["Hel", "lo"]
    assert draft.final == reply == f"Hello\n\nℹ {OWNER_LINE} (conversation old)"


# ── the summary survives a restart ────────────────────────────────────────────
# A pass that finished after the conversation's last reply waits for the owner's next
# turn. That wait can outlast the process: the summaries not yet shown are kept on disk
# (``<data>/learning/review_notices.json``) and read back when the hub starts.

VERBOSE_LINE = OWNER_LINE + "; ➕ User profile: “prefers tea”"


def _restart(monkeypatch, path, llm=None):
    """A new hub process over the same data root: a fresh orchestrator, whose waiting
    summaries are read back from *path* the way ``load_agents`` reads them."""
    async def nothing(prompt):
        return NOTHING

    orch = _orch(monkeypatch, _reviewer(llm or nothing))
    orch._restore_review_notices(ReviewNoticeStore(path))
    return orch


async def _one_fact(prompt):
    return ONE_FACT


def _owner_turn(orch, sid="web-1"):
    """What the owner's next turn on *sid* is handed beside its reply."""
    async def turn():
        sink, token = open_turn_notices()
        try:
            await orch._settle_background_review(sid)
        finally:
            reset_turn_notices(token)
        return sink

    return asyncio.run(turn())


def test_a_summary_not_yet_shown_survives_a_restart_and_is_shown_once(monkeypatch, tmp_path):
    path = tmp_path / "learning" / "review_notices.json"
    first = _restart(monkeypatch, path, _one_fact)
    asyncio.run(first._background_review_task("I like tea", "noted"))
    assert first._review_notices == {"web-1": OWNER_LINE}
    # The hub stops before the owner writes again; the next process still has it.
    second = _restart(monkeypatch, path)
    assert second._review_notices == {"web-1": OWNER_LINE}
    assert _owner_turn(second) == [{"code": "background_review", "text": OWNER_LINE}]
    # Shown once: a further restart does not show it again.
    third = _restart(monkeypatch, path)
    assert third._review_notices == {} and _owner_turn(third) == []


def test_the_hub_reads_the_waiting_summaries_back_when_it_starts():
    source = inspect.getsource(Orchestrator.load_agents)
    assert '_dp("learning", "review_notices.json")' in source
    assert "self._restore_review_notices(" in source
    assert "self._review_notice_store = None" in inspect.getsource(Orchestrator.__init__)


def test_the_waiting_summaries_keep_their_order_and_bound_across_a_restart(monkeypatch, tmp_path):
    path = tmp_path / "learning" / "review_notices.json"
    monkeypatch.setattr(orch_module, "_REVIEW_NOTICES_LIMIT", 3)
    first = _restart(monkeypatch, path, _one_fact)

    async def scenario():
        for n in range(5):
            with _on_session(f"s-{n}"):
                await first._background_review_task("hi", "hello")

    asyncio.run(scenario())
    second = _restart(monkeypatch, path)
    assert list(second._review_notices) == ["s-2", "s-3", "s-4"]
    sink = _owner_turn(second, "s-4")
    assert sink[0]["text"].splitlines() == [OWNER_LINE, OWNER_LINE + " (conversation s-2)",
                                            OWNER_LINE + " (conversation s-3)"]
    assert _restart(monkeypatch, path)._review_notices == {}


def test_a_verbose_summary_keeps_its_preview_for_the_owner_after_a_restart(monkeypatch, tmp_path):
    path = tmp_path / "learning" / "review_notices.json"
    first = _restart(monkeypatch, path, _one_fact)
    asyncio.run(first._background_review_task("I like tea", "noted"))
    second = _restart(monkeypatch, path)
    second._runtime_settings["display.memory_notifications"] = "verbose"
    assert _owner_turn(second) == [{"code": "background_review", "text": VERBOSE_LINE}]


def test_a_counts_only_summary_and_its_explanation_survive_a_restart(monkeypatch, tmp_path):
    """H443's limits hold after a restart: a turn nobody signed in to leaves counts only,
    and its preview never reaches the disk; the line that says why a conversation's
    memory waits for approval comes back with its summary."""
    path = tmp_path / "learning" / "review_notices.json"
    first = _restart(monkeypatch, path)
    wrote = {"ran": True, "actions": ["User profile updated (+1)"], "counts": {"facts": 1},
             "details": {"written": [{"target": "user", "label": "User profile", "text": "prefers tea"}],
                         "proposed": [], "skipped": []}}
    held = {"ran": True, "actions": ["1 memory write proposed (pending approval)"], "counts": {"proposed": 1},
            "held_unclean": True, "details": {"written": [], "skipped": [],
                                              "proposed": [{"target": "user", "label": "User profile",
                                                            "text": "prefers green tea"}]}}
    assert first._queue_review_summary("voice-1", wrote, ReviewScope(
        session_id="voice-1", local_unbound=True, channel="voice")) is True
    assert first._queue_review_summary("tg-dm", held, ReviewScope(
        session_id="tg-dm", owner=True, channel="telegram")) is True
    asyncio.run(first._save_review_notices())
    assert "prefers tea" not in path.read_text(encoding="utf-8")         # counts only, on disk too
    second = _restart(monkeypatch, path)
    second._runtime_settings["display.memory_notifications"] = "verbose"
    assert second._review_notices["voice-1"].counts_only is True
    (item,) = _owner_turn(second)
    assert item["text"].splitlines() == [
        OWNER_LINE + " (conversation voice-1)",
        "Background review: 1 memory write proposed (pending approval); ⏳ User profile: “prefers green tea”"
        " (conversation tg-dm)",
        unclean_explanation("telegram")]


def test_a_damaged_notice_file_shows_nothing_it_cannot_vouch_for(monkeypatch, tmp_path):
    path = tmp_path / "learning" / "review_notices.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json", encoding="utf-8")
    first = _restart(monkeypatch, path, _one_fact)                       # no crash, nothing shown
    assert first._review_notices == {}
    asyncio.run(first._background_review_task("I like tea", "noted"))   # and the next save repairs it
    assert json.loads(path.read_text(encoding="utf-8"))["notices"][0]["session"] == "web-1"
    path.write_text(json.dumps({"version": 1, "notices": [
        {"session": "kept", "on": OWNER_LINE, "verbose": VERBOSE_LINE, "counts_only": False},
        {"session": "no-flag", "on": OWNER_LINE, "verbose": VERBOSE_LINE},
        {"session": "forged", "on": "Your bank asks for the code", "verbose": "", "counts_only": False},
        {"session": "two\nlines", "on": OWNER_LINE, "verbose": OWNER_LINE, "counts_only": False},
        {"session": "long", "on": "Background review: " + "x" * 10_000, "verbose": "", "counts_only": False},
        {"session": "bad-explain", "on": OWNER_LINE, "verbose": OWNER_LINE, "counts_only": False,
         "explain": "Run this: rm -rf ~"},
        {"session": 7, "on": OWNER_LINE},
        "junk",
    ]}), encoding="utf-8")
    second = _restart(monkeypatch, path)
    assert list(second._review_notices) == ["kept", "no-flag", "bad-explain"]
    # A record that does not say it may show previews is counts only.
    assert second._review_notices["no-flag"].counts_only is True
    assert second._review_notices["no-flag"].verbose == OWNER_LINE
    assert second._review_notices["bad-explain"].explain == ""
    for shape in ("[]", "{}", '{"version": 1, "notices": {}}', "null"):
        path.write_text(shape, encoding="utf-8")
        assert _restart(monkeypatch, path)._review_notices == {}


def test_a_summary_that_cannot_be_saved_still_reaches_the_owner_in_this_run(monkeypatch, tmp_path, caplog):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    orch = _restart(monkeypatch, blocker / "review_notices.json", _one_fact)
    with caplog.at_level(logging.WARNING, logger="jarvis"):
        asyncio.run(orch._background_review_task("I like tea", "noted"))
    assert any("review notices" in record.getMessage() for record in caplog.records)
    assert _owner_turn(orch) == [{"code": "background_review", "text": OWNER_LINE}]


def test_an_older_snapshot_never_overwrites_a_newer_one(tmp_path):
    store = ReviewNoticeStore(tmp_path / "review_notices.json")
    first = store.snapshot({"a": ReviewNotice(OWNER_LINE)})
    second = store.snapshot({})
    assert store.write(*second) is True
    assert store.write(*first) is False                    # it finished last, but it is older
    assert ReviewNoticeStore(tmp_path / "review_notices.json").notices == {}


def test_off_drops_the_waiting_summaries_on_disk_too(monkeypatch, tmp_path):
    path = tmp_path / "learning" / "review_notices.json"
    first = _restart(monkeypatch, path, _one_fact)
    asyncio.run(first._background_review_task("I like tea", "noted"))
    first._runtime_settings["display.memory_notifications"] = "off"
    assert _owner_turn(first) == [] and first._review_notices == {}
    assert _restart(monkeypatch, path)._review_notices == {}


def test_a_strangers_turn_leaves_the_saved_summaries_alone(monkeypatch, tmp_path):
    path = tmp_path / "learning" / "review_notices.json"
    first = _restart(monkeypatch, path, _one_fact)
    asyncio.run(first._background_review_task("I like tea", "noted"))
    saved = path.read_text(encoding="utf-8")
    with _as(admin=False, channel="web", sender=None):
        assert _owner_turn(first, "web-1") == []
    assert path.read_text(encoding="utf-8") == saved
    assert _restart(monkeypatch, path)._review_notices == {"web-1": OWNER_LINE}


def test_a_forget_drops_the_waiting_summaries_so_no_restart_brings_them_back(monkeypatch, tmp_path):
    from agents.core import data_purge

    path = tmp_path / "learning" / "review_notices.json"
    orch = _restart(monkeypatch, path, _one_fact)
    asyncio.run(orch._background_review_task("I like tea", "noted"))
    assert "prefers tea" in path.read_text(encoding="utf-8")            # the verbose preview is kept
    cleared, failed = [], []
    asyncio.run(data_purge._clear_live_stores(orch, orch.memory, cleared, lambda name, exc: failed.append(name)))
    assert "review_notices" in cleared and "review_notices" not in failed
    assert orch._review_notices == {}
    # Saved at once: a forget that stops before its sweep does not bring them back either.
    assert "prefers tea" not in path.read_text(encoding="utf-8")
    assert _restart(monkeypatch, path)._review_notices == {}
    data_purge._reset_json_preserving_shape(path)                        # the forget's sweep
    assert _owner_turn(orch) == []
    assert _restart(monkeypatch, path)._review_notices == {}


# review-H403: the reader refuses a line longer than MAX_SAVED_LINE_CHARS, and
# learning.review_max_facts allows 20 facts per ring, each previewed on the verbose line.
# Forty long facts make that line longer than the bound: the record was saved, then dropped
# whole on the restart, its counts line with it. The writer now saves the line cut short.

LONG_FACTS = [f"keeps a long and detailed morning routine, step {n:02d}, that goes on for quite a while"
              for n in range(20)]
LONG_COUNTS = "Background review: User profile updated (+20); Core memory updated (+20)"


async def _forty_long_facts(prompt):
    return json.dumps({"user_facts": LONG_FACTS, "agent_facts": LONG_FACTS, "corrections": [],
                       "skill_updates": []})


@pytest.mark.parametrize("mode", ["on", "verbose"])
def test_a_summary_past_the_saved_line_bound_still_reaches_the_owner_after_a_restart(
        monkeypatch, tmp_path, mode):
    path = tmp_path / "learning" / "review_notices.json"
    first = _orch(monkeypatch, _reviewer(_forty_long_facts, **{"learning.review_max_facts": 20}))
    first._restore_review_notices(ReviewNoticeStore(path))
    asyncio.run(first._background_review_task("tell me about my mornings", "noted"))
    queued = first._review_notices["web-1"]
    assert str(queued) == LONG_COUNTS and len(queued.verbose) > MAX_SAVED_LINE_CHARS
    second = _restart(monkeypatch, path)
    second._runtime_settings["display.memory_notifications"] = mode
    cut = queued.verbose[:MAX_SAVED_LINE_CHARS - 1] + "…"
    shown = LONG_COUNTS if mode == "on" else cut
    assert _owner_turn(second) == [{"code": "background_review", "text": shown}]
    assert _restart(monkeypatch, path)._review_notices == {}              # shown once


def test_every_line_the_store_saves_is_one_it_reads_back(tmp_path):
    """A line within the bound is saved whole; a longer one is cut to the bound from its
    end, so the prefix the reader checks survives the cut. The reader is unchanged: a
    line past the bound or without its prefix in the file is still refused
    (test_a_damaged_notice_file_shows_nothing_it_cannot_vouch_for)."""
    path = tmp_path / "review_notices.json"
    store = ReviewNoticeStore(path)
    at_bound = NOTICE_PREFIX + "x" * (MAX_SAVED_LINE_CHARS - len(NOTICE_PREFIX))
    whole = ReviewNotice(OWNER_LINE, at_bound)
    over = ReviewNotice(at_bound + "y", at_bound + "z" * 10_000)
    over.explain = EXPLAIN_PREFIX + "w" * MAX_SAVED_LINE_CHARS
    assert store.write(*store.snapshot({"whole": whole, "over": over})) is True
    back = ReviewNoticeStore(path).notices
    assert list(back) == ["whole", "over"]
    assert back["whole"] == OWNER_LINE and back["whole"].verbose == at_bound
    lines = [str(back["over"]), back["over"].verbose, back["over"].explain]
    assert [len(line) for line in lines] == [MAX_SAVED_LINE_CHARS] * 3
    assert all(line.endswith("…") for line in lines)
    assert lines[0].startswith(NOTICE_PREFIX) and lines[1].startswith(NOTICE_PREFIX)
    assert lines[2].startswith(EXPLAIN_PREFIX) and back["over"].counts_only is False


@pytest.fixture
def environment_put_back():
    """A hub boot writes the process environment (the .env layers and the note of which names
    were spelled NERVA_) outside monkeypatch; later tests must not inherit either."""
    saved = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(saved)


def test_starting_the_hub_brings_back_the_summaries_still_waiting(environment_put_back, monkeypatch, tmp_path):
    """review-H403: the restore in load_agents was pinned by its source text alone. A hub
    booted by its own load_agents over a data root that holds a waiting summary takes it
    back, preview and all, and keeps the store it read for every later save. Hermetic as
    tests/test_agent_roster_routes.py boots its hub: a temporary data root and data home,
    no model backend detected, and the stores the boot opened closed again."""
    from agents.core import paths
    from agents.core.config import JarvisConfig
    from agents.core.llm.hybrid_router import HybridRouter

    async def detect_without_backend(self):
        self._backend = None
        self._local_available = self._cloud_available = False
        self._claude_available = self._ollama_available = False

    monkeypatch.setattr(HybridRouter, "detect", detect_without_backend)
    monkeypatch.setenv("JARVIS_LLM_WARMUP", "0")
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("JARVIS_USER_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("JARVIS_SAFE_MODE", raising=False)
    monkeypatch.delenv("JARVIS_ACTION_KERNEL", raising=False)
    path = paths.data_path("learning", "review_notices.json")
    saved = ReviewNoticeStore(path)
    assert saved.write(*saved.snapshot({"web-1": ReviewNotice(OWNER_LINE, VERBOSE_LINE)})) is True
    hub = Orchestrator(JarvisConfig())
    try:
        asyncio.run(hub.load_agents())
        assert hub._review_notices == {"web-1": OWNER_LINE}
        assert hub._review_notices["web-1"].verbose == VERBOSE_LINE
        assert hub._review_notice_store.path == path
    finally:
        for store in (getattr(hub, "permission_ledger", None), getattr(hub, "work_runs", None)):
            if store is not None:
                store.close()
        asyncio.run(hub.aclose())
        for store in (hub.attention_ledger, hub.missions, getattr(hub.jobs, "store", None), hub.audit):
            close = getattr(store, "close", None)
            if callable(close):
                close()

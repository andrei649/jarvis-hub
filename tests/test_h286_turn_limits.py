"""H286 — what one answer may spend is shown as it is enforced, and what outruns it is stopped and explained.

Cost and limits go through the real chat routes, ledgers and adapters (the rig of
``test_h374_provider_chain``); the sub-agents through the coordinator's own wiring, the real tool
loop and the real manager (the rig of ``test_h400_delegation``).
"""
import asyncio
import sqlite3
from contextlib import closing

import httpx
import pytest

from agents.core import settings_db, subagents
from agents.core.llm import cloud_ledger, turn_cost
from agents.core.llm.data_handling import DailyLimitRefused
from agents.core.turn_usage import turn_usage_scope
from tests.test_h374_provider_chain import CLAUDE, booted, claude_reply, hub, notices  # noqa: F401
from tests.test_h400_delegation import GOAL, _delegate, _Hub, _payload

LIMITS = "/api/analytics/turn-limits"


def _cap(usd):
    settings_db.put_category("llm", {"turn_cost_cap_usd": usd})


def _bounds():
    with closing(sqlite3.connect(cloud_ledger._path())) as conn:
        return [row[0] for row in conn.execute("SELECT bound_usd FROM requests ORDER BY at")]


@pytest.fixture
def ledger(tmp_path):
    cloud_ledger.set_path(tmp_path / "cloud_requests.db")
    yield
    cloud_ledger.set_path(None)


# ── money ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
async def test_a_request_past_the_limit_of_one_answer_is_not_sent_and_the_answer_says_so(hub, ledger, path):  # noqa: F811
    hub.answers = {"anthropic": lambda row: claude_reply()}
    _cap(0.000001)
    payload = await hub.ask(path=path)
    assert hub.sent == [], "nothing left this computer"
    assert payload["said"].startswith(DailyLimitRefused.PREFIX)
    assert "that one answer may spend is left. Raise that limit in Settings" in payload["said"]
    assert "daily" not in payload["said"] and "one answer may spend" in notices(payload)
    _cap(0)
    assert (await hub.ask())["said"] == "claude answer"


async def test_an_answer_that_spent_its_money_ends_with_what_ran(hub, ledger):  # noqa: F811
    effect = []
    hub.tools(effect)
    hub.answers = {"anthropic": lambda row: claude_reply(call=(f"call-{len(hub.sent)}", "stamp"))
                   if row.body.get("tools") and len(hub.sent) == 1 else claude_reply("stamped")}
    assert (await hub.ask())["said"] == "stamped"
    first, second = _bounds()
    assert second > first > 0
    _cap(first)                       # room for the first request, and what it leaves is less than the second
    hub.sent.clear()
    payload = await hub.ask()
    assert len(hub.sent) == 1 and effect == ["stamp", "stamp"]
    assert payload["said"].startswith(DailyLimitRefused.PREFIX) and "- stamp: 1 done" in payload["said"]
    assert payload["runtime_stops"] == ["cost_limit"]
    # The next message is another answer: it has the whole amount again.
    hub.sent.clear()
    await hub.ask()
    assert len(hub.sent) == 1


async def test_two_requests_of_one_answer_at_the_same_time_share_its_limit(hub, ledger):  # noqa: F811
    async def slow(_row):
        await asyncio.sleep(0.05)
        return claude_reply()

    hub.answers = {"anthropic": slow}
    claude = hub.clients[0]

    async def ask():
        return await claude.generate(CLAUDE, "two plus two", max_tokens=1000)

    with turn_usage_scope():
        await ask()
    only = _bounds()[0]
    _cap(only * 1.5)
    hub.sent.clear()
    with turn_usage_scope():
        answers = await asyncio.gather(ask(), ask(), return_exceptions=True)
        assert len(hub.sent) == 1, answers
        assert 0 < turn_cost.spent_usd() < only, "what it really cost, not the most it could have"
    with turn_usage_scope():          # an answer of its own
        await ask()
    assert len(hub.sent) == 2


async def test_a_limit_that_cannot_be_read_sends_no_paid_request(hub, ledger, monkeypatch):  # noqa: F811
    from agents.core.llm import cloud_spend

    monkeypatch.setattr(cloud_spend, "turn_cap", lambda: None)
    hub.answers = {"anthropic": lambda row: claude_reply()}
    payload = await hub.ask()
    assert hub.sent == [] and "Cannot verify the cloud limit for one answer" in payload["said"]


def test_the_limit_is_an_amount_and_ships_off():
    row = next(r for r in settings_db.DEFAULTS if (r["category"], r["key"]) == ("llm", "turn_cost_cap_usd"))
    assert row["value"] == 0
    assert not settings_db.validate_category("llm", {"turn_cost_cap_usd": 0.25})
    for bad in (-1, True, "1", float("nan")):
        assert settings_db.validate_category("llm", {"turn_cost_cap_usd": bad}), bad


# ── the limits, as they are ──────────────────────────────────────────────────

@pytest.fixture
def limits(hub, tmp_path, monkeypatch):  # noqa: F811
    """The real route over the hub, with the tool loop and the sub-agents as the coordinator wires them."""
    wired = _Hub(tmp_path, monkeypatch)
    hub.orch.agent_tool_runtime, hub.orch.subagents = wired.runtime, wired.manager
    given, get = {}, hub.orch.get_setting
    hub.orch.get_setting = lambda key, default=None: given.get(key, get(key, default))

    async def ask(headers=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
            got = await http.get(LIMITS, headers=headers or {"X-Admin-Token": "owner-value"})
        return got.status_code, {row["id"]: row for row in got.json().get("limits", [])}

    def put(**values):
        for key, value in values.items():
            given[key.replace("__", ".")] = wired.settings[key.replace("__", ".")] = value

    ask.put, ask.wired = put, wired
    return ask


async def test_every_limit_of_an_answer_is_shown_with_the_value_that_is_enforced(limits):
    status, rows = await limits()
    assert status == 200
    assert {name: rows[name]["value"] for name in (
        "time", "time_thinking", "model_turns", "tool_call", "retries", "retry_wait", "empty_replies", "cost", "cost_today",
        "sub_agent_time", "sub_agents_at_once", "sub_agent_depth", "sub_agent_stall", "sub_agent_cost")} == {
        "time": 120, "time_thinking": 600, "model_turns": 8, "tool_call": 30, "retries": 2, "retry_wait": 20,
        "empty_replies": 2, "cost": 0, "cost_today": 0, "sub_agent_time": 300, "sub_agents_at_once": 3,
        "sub_agent_depth": 8, "sub_agent_stall": 120, "sub_agent_cost": 0}
    assert rows["cost"]["none"] == "only the daily limit" and rows["time"]["source"] == "default"
    assert rows["retries"]["source"] == "fixed" and rows["retries"]["setting"] is None
    assert "sub-agents" in rows["tool_call"]["then"], "that tool, and two of a goal card, have a longer limit"
    assert all(row["then"] and row["source"] != "unknown" for row in rows.values()), rows


async def test_a_setting_that_is_held_to_its_bounds_is_shown_as_what_it_is_held_to(limits):
    limits.put(agents__agent_timeout_seconds=99_999, llm__tool_loop_max_iterations=99, autonomy__subagent_timeout_seconds=1)
    _cap(0.5)
    _status, rows = await limits()
    assert (rows["time"]["value"], rows["time"]["set_to"], rows["time"]["source"]) == (3600, 99_999, "setting")
    assert (rows["model_turns"]["value"], rows["model_turns"]["set_to"]) == (32, 99)
    assert (rows["sub_agent_time"]["value"], rows["sub_agent_time"]["set_to"]) == (5, 1)
    assert rows["cost"]["value"] == 0.5


async def test_a_limit_that_cannot_be_read_is_unknown_and_never_none(limits):
    def broken():
        raise RuntimeError("gone")

    limits.wired.manager.child_timeout = broken
    _status, rows = await limits()
    assert rows["sub_agent_time"]["source"] == "unknown" and rows["sub_agent_time"]["value"] is None
    assert rows["sub_agent_time"]["none"] == "" and rows["sub_agents_at_once"]["value"] == 3


async def test_what_a_sub_agent_may_spend_and_what_ends_a_silent_one_is_shown_as_it_is_held(limits):
    manager = limits.wired.manager
    manager._cost_limit, manager._stall_action = lambda: 0.4, lambda: "stop"
    _status, rows = await limits()
    assert rows["sub_agent_cost"]["value"] == 0.4 and rows["sub_agent_cost"]["none"] == ""
    assert "stopped after as long a silence again" in rows["sub_agent_stall"]["then"]
    manager._cost_limit = lambda: "much"                 # then a sub-agent may ask no paid model
    _status, rows = await limits()
    assert rows["sub_agent_cost"]["source"] == "unknown" and rows["sub_agent_cost"]["none"] == ""


async def test_a_guest_does_not_read_the_limits(limits):
    status, rows = await limits({"X-User-Token": "guest-value"})
    assert status in (401, 403) and rows == {}


async def test_the_terminal_shows_the_same_limits(limits):
    from tests.test_nerva_oneshot import _FakeHub, _run

    limits.put(agents__agent_timeout_seconds=99_999)
    _status, rows = await limits()
    fake = _FakeHub({f"GET {LIMITS}": {"limits": list(rows.values())}})
    code, out, err, _ = await asyncio.to_thread(_run, ["limits"], hub=fake)
    assert code == 0 and err == ""
    assert "Time for one answer: 3,600 seconds" in out
    assert "[agents.agent_timeout_seconds, set by you, set to 99999]" in out
    assert "Money for one answer on cloud models: only the daily limit" in out
    rows["time"].update(value=None, source="unknown", set_to=None)
    fake = _FakeHub({f"GET {LIMITS}": {"limits": list(rows.values())}})
    code, out, _err, _ = await asyncio.to_thread(_run, ["limits"], hub=fake)
    assert code == 1 and "Time for one answer: unknown: it could not be read" in out


# ── a stalled sub-agent ──────────────────────────────────────────────────────

@pytest.fixture
def delegating(tmp_path, monkeypatch, action_kernel_off):     # with it on delegate_task is refused
    monkeypatch.setattr(subagents, "UNWIND_GRACE_SECONDS", 0.2)
    rig = _Hub(tmp_path, monkeypatch)
    rig.child_gate = asyncio.Event()                     # the child never does anything
    return rig


async def test_a_silent_sub_agent_is_stopped_before_the_answer_that_waits_for_it_and_both_say_why(delegating):
    delegating.runtime._max_wall_seconds = 4.0           # the answer has less than the sub-agent's own 300 s
    reply, model = await asyncio.wait_for(delegating.turn([_delegate(GOAL)], final="It did not answer in time."), 20)
    assert reply == "It did not answer in time.", "the answer that waited still has time to be written"
    child = _payload(delegating, model)["result"]["children"][0]
    assert child["status"] == "failed" and child["error"] == "timeout" and child["timeout_seconds"] < 3.2
    assert "all that the answer waiting for it had left; its own limit is 300 s" in child["detail"]
    assert "it was silent for the last" in child["detail"] and "had called no tool" in child["detail"]
    record = delegating.manager.list()[0]
    assert record["stop_reason"] == "timeout" and record["failure"]["detail"] == child["detail"][:200]
    assert delegating.manager.stats()["active"] == 0, "its place is free again"


async def test_a_sub_agent_that_outruns_its_own_limit_names_the_setting(delegating, monkeypatch):
    monkeypatch.setattr(subagents, "CHILD_TIMEOUT_MIN_SECONDS", 0.01)
    delegating.settings["autonomy.subagent_timeout_seconds"] = 0.2
    _reply, model = await asyncio.wait_for(delegating.turn([_delegate(GOAL)]), 10)
    child = _payload(delegating, model)["result"]["children"][0]
    assert "within 0.2 s and was cancelled (autonomy.subagent_timeout_seconds)" in child["detail"]


async def test_a_sub_agent_is_asked_to_finish_within_its_own_time(delegating):
    """The time of a sub-agent is the budget of its own turn, so it is not cut off in the middle of its work."""
    from agents.core.iteration_budget import active_budget

    seen = []

    async def child(prompt, agent="jarvis", channel="internal"):
        seen.append(active_budget().wall_seconds)
        return "ok", None

    delegating.orch.process_detailed = child
    delegating.runtime._max_wall_seconds = 10.0
    await delegating.turn([_delegate(GOAL)])
    assert 5.0 < seen[0] < 8.0
    seen.clear()
    started = await delegating.manager.spawn_background(GOAL)
    assert started["ok"] is True
    for _ in range(200):
        await asyncio.sleep(0.01)
        if seen:
            break
    assert seen == [300.0], "one in the background has its own time"

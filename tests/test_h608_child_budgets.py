"""H608 — a sub-agent has limits and a bill of its own.

The rig is the one of ``test_h370_daily_cloud_limit``: the real app and orchestrator, whose adapters reach
in-process providers that keep their own counters and write their own invoice. The children are started over
the route and run through the production sub-agent runner."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from agents.core import cost_tracker, estop, settings_db
from agents.core.autonomy.queue import TaskQueue
from agents.core.autonomy_coordinator import make_subagent_runner
from agents.core.delegate_tool import _child_view
from agents.core.llm import cloud_ledger
from agents.core.subagent_delivery import _block, was_interrupted
from agents.core.subagents import SubAgentManager
from agents.core.turn_usage import turn_usage_scope
from tests import test_h374_provider_chain as chain
from tests.test_h363_cached_rate import RECORD, REPORT, Anthropic
from tests.test_h374_provider_chain import local_reply

hub, booted = chain.hub, chain.booted
OWNER = {"X-Admin-Token": "owner-value"}


@pytest.fixture
def children(hub, monkeypatch, tmp_path):  # noqa: F811
    """The provider, the real ledgers, and the sub-agents of this hub on a queue of their own."""
    estop.disengage()
    monkeypatch.setattr(cost_tracker, "record", RECORD)
    monkeypatch.setattr(cost_tracker, "daily_report", REPORT)
    cost_tracker.reset()
    hub.claude = hub.answers["anthropic"] = Anthropic()
    hub.answers["lm-studio"] = lambda row: local_reply(stream=row.stream)
    hub.queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()

    def boot():
        hub.manager = hub.orch.subagents = SubAgentManager(
            make_subagent_runner(hub.orch), store=hub.queue, state_dir=tmp_path / "children",
            pause_path=tmp_path / "PAUSED", tool_registry=lambda agent: ["stamp"],
            loop_turns=8, cost_limit=lambda: hub.default_cost)
        return hub.manager

    hub.default_cost, hub.boot = 0, boot
    monkeypatch.setattr(hub.orch, "autonomy_queue", hub.queue, raising=False)
    boot()

    async def call(method, path, body=None):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=hub.web.app), base_url="http://testserver") as http:
            return await http.request(method, path, json=body, headers=OWNER)

    hub.call = call
    yield hub
    hub.queue.close()
    hub.orch.__dict__.pop("subagents", None)
    cost_tracker.reset()


async def _batch(hub, *tasks):  # noqa: F811
    answer = await hub.call("POST", "/api/subagents/batch", {"tasks": [{"agent": "steve", **task} for task in tasks]})
    assert answer.status_code == 200, answer.text
    return answer.json()["children"]


async def _rows(hub):  # noqa: F811
    return {row["id"]: row for row in (await hub.call("GET", "/api/subagents")).json()["spawns"]}


async def test_children_that_run_at_the_same_time_have_their_own_turn_limit_and_their_own_bill(children):
    effect = []
    children.tools(effect)
    together, asked = asyncio.Event(), []
    provider = children.claude

    async def answer(row):
        # Nobody gets an answer before both have asked, so each request of one falls into the run of the other.
        said = json.dumps(row.body["messages"])
        asked.append("short" if "SHORT" in said else "long")
        if len(set(asked)) == 2:
            together.set()
        await together.wait()
        rounds = asked.count(asked[-1])
        provider.calls = ["call"] if ("SHORT" in said or rounds == 1) else []
        return provider(row)

    children.answers["anthropic"] = answer
    with turn_usage_scope() as parent:
        short, long = await _batch(children, {"task": "SHORT stamp until told to stop", "limits": {"max_turns": 1}},
                                   {"task": "LONG stamp once and answer"})
    assert (short["status"], short["result"]["error"]) == ("failed", "budget_turns")
    assert "the 1 model turn it was allowed" in short["result"]["detail"]
    assert long["status"] == "done" and long["result"]["output"] == "paid answer"
    assert asked.count("short") == 1 and asked.count("long") == 2 and effect == ["stamp"] * 2
    rows = await _rows(children)
    assert rows[short["id"]]["limits"] == {"timeout_seconds": 300.0, "max_turns": 1, "max_cost_usd": None}
    assert (rows[short["id"]]["used"]["turns"], rows[long["id"]]["used"]["turns"]) == (1, 2)
    # Together they are what the provider wrote on its invoice, and neither has the other's part.
    bills = [rows[c["id"]]["cost"] for c in (short, long)]
    assert {bill["source"] for bill in bills} == {"child_meter"} and all(bill["complete"] for bill in bills)
    assert [bill["output_tokens"] for bill in bills] == [7, 14]
    assert sum(bill["cost_usd"] for bill in bills) == pytest.approx(children.claude.invoice(), abs=1e-5)
    assert bills[0]["cost_usd"] < bills[1]["cost_usd"]
    # The turn that delegated still has all of it on its receipt.
    assert parent.snapshot()["estimated_cost_usd"] == pytest.approx(children.claude.invoice(), abs=1e-6)


async def test_a_child_that_uses_up_the_hubs_own_rounds_fails_and_keeps_its_last_word(children):
    children.tools([])
    asked, provider = [], children.claude

    async def answer(row):
        asked.append(row.body["tool_choice"]["type"] != "none")
        provider.calls = ["call"] if asked[-1] else []
        return provider(row)

    children.answers["anthropic"] = answer
    (child,) = await _batch(children, {"task": "Stamp until told to stop"})
    assert asked == [True] * 8 + [False], "and one request in which it may call nothing"
    assert (child["status"], child["result"]["error"]) == ("failed", "budget_turns")
    assert "the 8 model turns it was allowed" in child["result"]["detail"]
    assert child["result"]["output"].startswith("paid answer") and "model turns (8)" in child["result"]["output"]
    assert _child_view(child, "Stamp until told to stop")["output"] == child["result"]["output"]
    (row,) = (await _rows(children)).values()
    assert row["used"]["turns"] == 8 and row["used"]["model_calls"] == 9
    assert "> paid answer" in _block({"spawn_id": child["id"], "goal": "Stamp", **child}, 1000)


# ── money ────────────────────────────────────────────────────────────────────────


def _today():
    (row,) = [row for row in cloud_ledger.day_report(cost_tracker._today())["rows"] if row["provider"] == "anthropic"]
    return row


@pytest.fixture
async def request_bound(children):
    """The most that one request of these children can cost, as the ledger sets it aside."""
    arrived, go = asyncio.Event(), asyncio.Event()
    provider = children.claude

    async def answer(row):
        arrived.set()
        await go.wait()
        return provider(row)

    children.tools([])
    children.answers["anthropic"] = answer
    run = asyncio.create_task(_batch(children, {"task": "Say hello"}))
    await asyncio.wait_for(arrived.wait(), 10)
    most = _today()["unconfirmed_usd"]
    go.set()
    await run
    children.answers["anthropic"] = provider
    provider.counters.clear()
    children.sent.clear()
    return most


async def test_a_cost_limit_ends_the_child_before_the_request_that_does_not_fit_and_only_that_child(children, request_bound):
    spent_before = _today()["cost_usd"]
    provider = children.claude

    def answer(row):
        # Every round of the poor one asks for a tool: it would go on until its turns are used.
        provider.calls = ["call"] if "POOR" in json.dumps(row.body["messages"]) else []
        return provider(row)

    children.answers["anthropic"] = answer
    limit = request_bound * 1.02                                  # one request, and not a second one after it
    poor, other = await _batch(children, {"task": "POOR stamp for ever", "limits": {"max_cost_usd": limit}}, {"task": "Say hello"})
    assert (poor["status"], poor["result"]["error"]) == ("failed", "budget_cost")
    assert "could cost up to $" in poor["result"]["detail"] and other["status"] == "done"
    rows = await _rows(children)
    used = rows[poor["id"]]["used"]
    assert used["model_calls"] == used["turns"] - 1 >= 1 and 0 < used["spent_usd"] <= limit
    assert len(provider.counters) == used["model_calls"] + 1       # what was refused never reached the provider
    # What the daily ledger had set aside for the refused request is free again.
    assert _today()["unconfirmed_requests"] == 0
    assert _today()["cost_usd"] - spent_before == pytest.approx(provider.invoice(), abs=1e-6)


async def test_no_money_means_no_cloud_model_and_a_model_on_this_computer_still_works(children):
    children.default_cost = 0.0
    refused, local = await _batch(children, {"task": "Say hello", "limits": {"max_cost_usd": 0}},
                                  {"task": "Say hello", "agent": "ultron", "limits": {"max_cost_usd": 0}})
    assert refused["result"]["error"] == "budget_cost" and children.claude.counters == []
    assert local["status"] == "done" and local["result"]["output"] == "local answer"
    assert local["cost"]["cost_usd"] == 0 and local["cost"]["complete"] in (True, False)


async def test_a_model_without_a_known_price_is_refused_under_a_limit_and_the_reason_says_so(children, monkeypatch):
    monkeypatch.setattr(cloud_ledger, "_bound", lambda *a, **kw: None)
    (child,) = await _batch(children, {"task": "Say hello", "limits": {"max_cost_usd": 5}})
    assert child["result"]["error"] == "budget_cost" and "has no known price" in child["result"]["detail"]
    assert children.claude.counters == []


async def test_a_task_that_goes_on_after_a_crash_has_what_is_left_of_its_money(children, request_bound):
    """The hub dies while the provider still works on a request: that one counts whole."""
    arrived, never = asyncio.Event(), asyncio.Event()

    async def silent(row):
        arrived.set()
        await never.wait()

    children.answers["anthropic"] = silent
    first = asyncio.create_task(_batch(children, {"task": "Say hello", "limits": {"max_cost_usd": request_bound * 1.5, "max_turns": 3}}))
    await asyncio.wait_for(arrived.wait(), 10)
    (child,) = [row["id"] for row in (await _rows(children)).values() if row["status"] == "running"]
    assert children.queue.delegation_by_spawn(child)["meter"]["used"]["spent_usd"] == pytest.approx(request_bound, abs=1e-5)

    children.boot()                                               # the hub that comes after
    assert [row["spawn_id"] for row in children.manager.recover(now=cloud_ledger.time.time() + 3600)] == [child]
    children.answers["anthropic"] = children.claude
    went_on = await children.call("POST", f"/api/subagents/{child}/resume")
    assert went_on.status_code == 202, went_on.text
    row = await _ended(children, went_on.json()["id"])
    assert row["result"]["error"] == "budget_cost" and row["meter"]["limits"]["max_turns"] == 3
    assert children.claude.counters == []
    first.cancel()
    await asyncio.gather(first, return_exceptions=True)


async def _ended(hub, spawn_id):  # noqa: F811
    for _ in range(600):
        row = hub.queue.delegation_by_spawn(spawn_id)
        if row and row["status"] not in ("running", "waiting"):
            return row
        await asyncio.sleep(0.005)
    raise AssertionError("it did not end")


# ── what a limit can be ──────────────────────────────────────────────────────────


async def test_a_limit_only_lowers_what_the_hub_allows(children):
    children.default_cost = 0.5
    (child,) = await _batch(children, {"task": "Say hello", "limits": {"timeout_seconds": 3600, "max_turns": 32, "max_cost_usd": 900}})
    assert (await _rows(children))[child["id"]]["limits"] == {"timeout_seconds": 300.0, "max_turns": 8, "max_cost_usd": 0.5}


async def test_a_cost_setting_that_cannot_be_read_pays_for_nothing(children):
    children.default_cost = "lots"
    (child,) = await _batch(children, {"task": "Say hello"})
    assert child["result"]["error"] == "budget_cost" and children.claude.counters == []


async def test_a_child_is_stopped_at_its_own_time_limit(children):
    async def silent(row):
        await asyncio.Event().wait()

    children.answers["anthropic"] = silent
    slow, quick = await _batch(children, {"task": "Say hello", "limits": {"timeout_seconds": 1}}, {"task": "Say hello", "agent": "ultron"})
    assert (slow["result"]["error"], slow["result"]["timeout_seconds"]) == ("timeout", 1) and quick["status"] == "done"


async def test_a_child_that_ran_a_tool_before_its_time_was_over_was_stopped_at_its_limit_and_says_what_ran(children):
    children.tools([])
    asked = []

    async def answer(row):
        asked.append(row)
        if len(asked) > 1:
            await asyncio.Event().wait()
        children.claude.calls = ["call"]
        return children.claude(row)

    children.answers["anthropic"] = answer
    (child,) = await _batch(children, {"task": "Stamp once", "limits": {"timeout_seconds": 3}})
    assert (child["status"], child["result"]["error"], child["result"]["timeout_seconds"]) == ("failed", "timeout", 3)
    assert "the time it was given" in child["result"]["detail"] and "- stamp: 1 done" in child["result"]["output"]
    assert was_interrupted(child["status"], child["result"]), "so it can go on once"


@pytest.mark.parametrize("limits", [
    {"timeout_seconds": 0}, {"timeout_seconds": 1.5}, {"max_turns": True}, {"max_turns": 33}, {"max_cost_usd": -1},
    {"max_cost_usd": "1"}, {"max_cost_usd": 1e9}, {"steps": 3}])
async def test_a_limit_that_means_nothing_is_refused_before_anything_starts(children, limits):
    for path, body in (("spawn", {"task": "Say hello", "limits": limits}),
                       ("batch", {"tasks": [{"task": "Say hello"}, {"task": "Say hello", "limits": limits}]})):
        answer = await children.call("POST", f"/api/subagents/{path}", body)
        assert answer.status_code == 422 and answer.json()["reason"] == "invalid_limits", answer.text
        assert next(iter(limits)) in answer.json()["detail"] or "only" in answer.json()["detail"]
    assert await _rows(children) == {} and children.sent == []


def test_the_owner_can_store_the_two_settings_and_no_nonsense_in_them(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_db, "DB_PATH", tmp_path / "settings.db")
    monkeypatch.setattr(settings_db, "_initialized", False)
    settings_db.init_db(force=True)
    assert settings_db.put_category("autonomy", {"subagent_stall_action": "stop", "subagent_max_cost_usd": 0.25}) == (2, [])
    for wrong in ({"subagent_stall_action": "restart"}, {"subagent_max_cost_usd": -1}, {"subagent_max_cost_usd": True}):
        assert next(iter(wrong)) in settings_db.validate_category("autonomy", wrong)[0]
    assert settings_db.validate_category("autonomy", {"subagent_stall_action": "warn", "subagent_max_cost_usd": 0}) == []
    kept = {row["key"]: row["value"] for row in settings_db.get_category("autonomy")}
    assert (kept["subagent_stall_action"], kept["subagent_max_cost_usd"]) in (("stop", 0.25), ('"stop"', "0.25"))

"""H400 — one child is cancelled while it works, the hub restarts, and each sibling is still what it was.

The parts as the hub wires them (``tests.test_h400_delegation._Hub``): both tool loops, ``delegate_task``, the
ToolRPC server, the spawn gate and the production runner. The queue is on disk, and a restart is a second
hub on the same file. The process that is really killed is in ``test_h401_exactly_once_delivery.py``."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException

from agents import web
from agents.core import estop
from agents.core.autonomy.queue import TaskQueue
from agents.core.routers import mesh as mesh_routes
from agents.core.routers._deps import admin_guard, user_guard
from agents.core.security.taint import is_untrusted_source
from agents.core.subagents import SubAgentManager
from tests.test_h400_delegation import OWNER, TOOL, _Backend, _Hub, _payload

LATER = 3600.0
SCHEMA = {"type": "object", "required": ["count"], "properties": {"count": {"type": "integer"}}}
GOALS = [f"Count the {thing} in the folder and say how many" for thing in ("letters", "invoices", "photographs")]


@pytest.fixture(autouse=True)
def _running():
    estop.disengage()
    yield
    estop.disengage()


@pytest.fixture
def boot(tmp_path, monkeypatch, action_kernel_off):      # with it on delegate_task is refused (docs/FLAGS.md)
    made = []

    def _boot():
        hub = _Hub(tmp_path, monkeypatch)
        hub.queue = hub.orch.autonomy_queue = TaskQueue(db_path=str(tmp_path / "autonomy.db")).initialize()
        hub.orch.autonomy = SimpleNamespace(policy=SimpleNamespace(effective_mode=lambda agent: hub.mode))
        hub.mode = "ask"
        hub.manager._state_dir = tmp_path / "children"
        made.append(hub)
        return hub

    yield _boot
    for hub in made:
        hub.queue.close()


async def _http(hub, monkeypatch, method, path, as_owner=True):
    monkeypatch.setattr(web, "orch", hub.orch, raising=False)
    app = FastAPI()
    app.include_router(mesh_routes.router)
    app.dependency_overrides[user_guard] = lambda: None
    if as_owner:
        app.dependency_overrides[admin_guard] = lambda: None
    else:
        async def nobody(request):
            raise HTTPException(status_code=401)

        monkeypatch.setattr(web, "_admin_guard", nobody)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as client:
        return await client.request(method, path, json={} if method == "POST" else None)


async def _until(look):
    for _ in range(600):
        if look():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("it did not come to that")


async def test_stop_one_child_restart_and_its_siblings_keep_their_tools_their_schema_and_their_depth(boot, monkeypatch):
    old = boot()
    gates = {goal: asyncio.Event() for goal in GOALS}
    turn = old._child_turn

    async def child(prompt, agent="jarvis", channel="internal"):
        await gates[next(goal for goal in GOALS if goal in prompt)].wait()
        return await turn(prompt, agent, channel)

    # The production runner was built around the double's own completion: put the gate in front of it.
    monkeypatch.setattr(old.orch, "process_detailed", child)
    old.children = [_Backend([("echo", {"value": "x"})], final='{"count": 12}')]
    _reply, parent = await old.turn([(TOOL, {"background": True, "tasks": [
        {"goal": goal, "context": f"the folder of {goal.split()[2]}", "output_schema": SCHEMA} for goal in GOALS]})])
    letters, invoices, photographs = _payload(old, parent)["result"]["children"]
    assert [row["status"] for row in (letters, invoices, photographs)] == ["running"] * 3

    # Cancelled while it works: that one ends, its place is free, and the others do not notice.
    assert (await _http(old, monkeypatch, "POST", f"/api/subagents/{letters['id']}/stop")).status_code == 200
    await _until(lambda: old.manager.get(letters["id"])["status"] == "stopped")
    assert old.manager.stats()["active"] == 2
    gates[GOALS[1]].set()
    await _until(lambda: (old.queue.delegation_by_spawn(invoices["id"]) or {}).get("status") == "done")
    assert old.manager.get(photographs["id"])["status"] == "running"
    first_tools = old.manager.get(photographs["id"])["tools"]
    assert TOOL not in first_tools and "memory" not in first_tools and "echo" in first_tools

    # The hub restarts under the third one. The other two are what they were.
    new = boot()
    (lost,) = new.manager.recover(now=time.time() + LATER)
    assert lost["spawn_id"] == photographs["id"]
    kept = {row["spawn_id"]: row for row in new.queue.delegation_list()}
    assert kept[letters["id"]]["status"] == "stopped" and kept[invoices["id"]]["result"]["structured"] == {"count": 12}

    # Only the owner continues it, and once.
    assert (await _http(new, monkeypatch, "POST", f"/api/subagents/{photographs['id']}/resume", as_owner=False)).status_code == 401
    new.children = [_Backend([[(TOOL, {"tasks": [{"goal": "Start one more"}]}), ("memory", {"action": "add", "target": "user", "content": "x"})],
                              ("echo", {"value": "x"})], final='{"count": 31}')]
    answers = await asyncio.gather(*(_http(new, monkeypatch, "POST", f"/api/subagents/{photographs['id']}/resume") for _ in range(3)))
    assert sorted(answer.status_code for answer in answers) == [202, 409, 409]
    again = next(answer.json() for answer in answers if answer.status_code == 202)
    await _until(lambda: not new.manager._background)

    # The same brief and contract for the same person, no more tools, and the blocked ones refused by the server.
    (seen,) = new.child_seen
    assert f"TASK:\n{GOALS[2]}" in seen["prompt"] and "the folder of photographs" in seen["prompt"]
    assert "OUTPUT CONTRACT" in seen["prompt"] and "YOU ALREADY STARTED THIS TASK" in seen["prompt"]
    assert seen["principal"] == OWNER and is_untrusted_source(seen["origin"])
    rec = new.manager.get(again["id"])
    assert set(rec["tools"]) == set(first_tools) and set(seen["backend"].offers[0]) <= set(first_tools)
    refused = [r for r in new.tool_results(seen["backend"]) if r.get("ok") is False]
    assert len(refused) == 2 and all(r["reason"] in ("tool_not_allowed", "job_toolset_not_allowed") for r in refused)
    assert rec["status"] == "done" and rec["result"]["structured"] == {"count": 31} and len(new.manager.list()) == 1


async def test_an_answer_that_breaks_the_schema_still_fails_after_the_restart(boot):
    new = boot()
    new.queue.delegation_start({"delegation_id": "d", "spawn_id": "sub-x", "boot_id": "gone", "parent": "jarvis", "agent": "jarvis",
                                "goal": GOALS[0], "background": True, "contract": {
                                    "task": GOALS[0], "focused": True, "answer_schema": SCHEMA, "tools": ["echo"], "read_only": False,
                                    "standing": {"principal": None, "inbound": False}}})
    new.manager.recover(now=time.time() + LATER)
    new.children = [_Backend([], final="about a dozen")]
    out = await new.manager.resume_lost("d")
    assert out["status"] == "failed" and out["result"]["error"] == "output_schema_violation"
    assert new.manager.get(out["id"])["tools"] == ["echo"]


@pytest.mark.parametrize("contract", [
    None, "not an object", {"tools": ["echo", "file_write"]},
    {"tools": None, "standing": {"principal": None}, "read_only": True},
])
async def test_a_lost_child_whose_rights_are_not_known_goes_on_without_any_tool(boot, contract):
    new = boot()
    new.queue.delegation_start({"delegation_id": "d", "spawn_id": "sub-x", "boot_id": "gone", "parent": "review", "agent": "jarvis",
                                "goal": GOALS[0], "kind": "review", "background": True, "contract": contract})
    new.manager.recover(now=time.time() + LATER)
    out = await new.manager.resume_lost("d")
    assert new.manager.get(out["id"])["tools"] == [] and new.manager.get(out["id"])["read_only"] is True
    assert new.child_seen[0]["backend"].offers in ([], [[]])


async def test_a_lost_reviewer_goes_on_as_a_reader_of_the_same_folder_or_not_at_all(boot, tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    old = boot()
    old.child_gate = asyncio.Event()
    started = await old.manager.spawn_background("Review the change", agent="jarvis", parent="review", kind="review",
                                                 read_only=True, confine=str(folder))
    first = old.manager.get(started["id"])["tools"]
    assert first and set(first) <= {"file_read", "file_list", "file_search"}
    new = boot()
    new.manager.recover(now=time.time() + LATER)
    folder.rename(tmp_path / "moved")
    assert (await new.manager.resume_lost(started["id"]))["reason"] == "folder_gone"
    (tmp_path / "moved").rename(folder)
    out = await new.manager.resume_lost(started["id"])
    rec = new.manager.get(out["id"])
    assert rec["tools"] == first and rec["read_only"] is True and rec["kind"] == "review"


async def test_depth_is_counted_over_a_restart(tmp_path):
    """A child at the bottom that goes on after a restart is still at the bottom: its parents are only on disk."""
    queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()
    refused, hold = [], asyncio.Event()

    def manager(runner):
        return SubAgentManager(runner=runner, store=queue, state_dir=tmp_path / "s", pause_path=tmp_path / "P", max_depth=2)

    async def nests(task, session, agent):
        if task == "bottom":
            await hold.wait()
        elif task == "top":
            await old.spawn("bottom")
        return {"output": task}

    old = manager(nests)
    running = asyncio.ensure_future(old.spawn("top"))
    try:
        await _until(lambda: len(queue.delegation_list()) == 2)
        bottom = next(row for row in queue.delegation_list() if row["goal"] == "bottom")

        async def one_more(task, session, agent):
            refused.append(await new.spawn("one below"))
            return {"output": task}

        new = manager(one_more)
        assert len(new.recover(now=time.time() + LATER)) == 2
        assert (await new.resume_lost(bottom["delegation_id"]))["ok"] is True
        assert refused == [{"ok": False, "reason": "recursion_depth_cap", "depth": 2, "max_depth": 2}]
    finally:
        hold.set()
        await running
        queue.close()


@pytest.mark.parametrize("mode,agents,reason", [("off", None, "approval_mode_off"), ("ask", {}, "agent_no_longer_here")])
async def test_a_lost_child_does_not_go_on_while_nothing_may_or_for_an_agent_that_is_gone(boot, monkeypatch, mode, agents, reason):
    new = boot()
    new.queue.delegation_start({"delegation_id": "d", "spawn_id": "sub-x", "boot_id": "gone", "agent": "jarvis", "goal": GOALS[0]})
    new.manager.recover(now=time.time() + LATER)
    new.mode = mode
    if agents is not None:
        new.orch.agents = agents
    answer = await _http(new, monkeypatch, "POST", "/api/subagents/sub-x/resume")
    assert answer.status_code == 409 and answer.json()["reason"] == reason and new.child_seen == []
    assert (await _http(new, monkeypatch, "POST", "/api/subagents/nobody/resume")).status_code == 404


async def test_the_agent_reads_the_whole_answer_of_its_own_child_again_after_a_restart_and_of_no_other(boot):
    old = boot()
    old.children = [_Backend([], final="Twelve letters. " * 900)]
    _reply, parent = await old.turn([(TOOL, {"tasks": [{"goal": GOALS[0]}]})])
    child = _payload(old, parent)["result"]["children"][0]
    new = boot()
    _reply, parent = await new.turn([(TOOL, {"action": "result", "spawn_id": child["id"]})])
    again = _payload(new, parent)["result"]
    assert again["ok"] is True and again["child"]["output"].count("Twelve letters.") == 900 and again["tainted"] is True
    _reply, parent = await new.turn([(TOOL, {"action": "result", "spawn_id": child["id"]})], agent="athena")
    assert _payload(new, parent)["result"]["reason"] == "unknown_or_foreign_child"

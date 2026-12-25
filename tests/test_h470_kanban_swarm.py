"""H470 — one command writes workers, a verifier and a synthesizer as cards of the board, and the board
carries them to the end.

The real terminal verb, board routes, signed queue, decision route, worker tick and board tools. Only the
turn of a worker is a stand-in.
"""
from __future__ import annotations

import asyncio
import json
from collections import Counter
from types import SimpleNamespace

import pytest

from agents.core.commands import Principal
from agents.core.kanban import swarm, task_creation
from agents.core.kanban.context import KanbanContext, current_context, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from tests.fake_local_model import closed_local_url
from tests.test_h167_kanban_board_journey import Board

pytestmark = pytest.mark.asyncio

GOAL = "Compare two routers for a flat of 90 m2"
TEAM = ("--worker", "vision:Read about router A", "--worker", "veronica:Read about router B",
        "--verifier", "athena", "--synthesizer", "jarvis")
BODY = {"goal": GOAL, "workers": [{"profile": "vision", "title": "Read about router A"},
                                  {"profile": "veronica", "title": "Read about router B"}],
        "verifier": "athena", "synthesizer": "jarvis"}


class Desk(Board):
    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch, closed_local_url())
        self.orch.agents = {name: SimpleNamespace() for name in ("jarvis", "veronica", "vision", "athena")}
        self.order, self.prompts = [], {}

    async def swarm(self, *more):
        return json.loads(await self.says("swarm", GOAL, *TEAM, "--json", *more))

    async def view(self, root):
        return (await self.ok(await self.client.get(f"/api/kanban/swarm/{root}")))["swarm"]

    async def use(self, name, **args):
        """A board tool, called by the agent whose turn this is."""
        answer = await self.orch.tool_rpc.handle({"tool": name, "args": args}, actor=current_context().profile)
        return answer.get("result", answer)

    def turns(self, **by_agent):
        """What each agent does in its turn; without a word it hands its card in."""
        async def runner(_orch, *, prompt, agent_id, session_id):
            card = current_context().task_id
            self.order.append(card)
            self.prompts[card] = prompt
            if agent_id in by_agent:
                await by_agent[agent_id](card)
            else:
                done = await self.use("kanban_complete", summary=f"{agent_id} found it, page 3",
                                      metadata={"verified": True})
                assert done["ok"], done
            return "done"

        self.controller.runner = runner

    async def go(self, rounds=8):
        """Dispatch, approve and work until the board has nothing left to start."""
        for _round in range(rounds):
            if not await self.dispatch():
                return
        raise AssertionError("the board never came to rest")

    def graph(self):
        links = self.rows("SELECT parent_id, child_id FROM task_links")
        return {(row["parent_id"], row["child_id"]) for row in links}


@pytest.fixture
def desk(tmp_path, monkeypatch):
    return Desk(tmp_path, monkeypatch)


def steps(view):
    return {step: [card["id"] for card in view["cards"] if card["step"] == step]
            for step in ("worker", "verifier", "synthesizer")}


async def test_one_command_writes_the_graph_and_the_board_carries_it_to_the_answer(desk):
    made = await desk.swarm("--tenant", "home", "--priority", "3")
    root, ids = made["root"], steps(made)
    (first, second), (check,), (last,) = ids["worker"], ids["verifier"], ids["synthesizer"]
    assert desk.graph() == {(root, first), (root, second), (first, check), (second, check), (check, last)}
    assert [desk.status(tid) for tid in (root, first, second, check, last)] == ["done", "ready", "ready", "todo", "todo"]
    rows = [desk.card(tid) for tid in (root, first, second, check, last)]
    assert {(row["tenant"], row["priority"], row["workflow_template_id"], row["created_by"]) for row in rows} == {
        ("home", 3, f"swarm:{root}", "owner")}
    assert made["state"] == "open" and desk.queue.list() == [], "a swarm starts nothing by itself"
    assert GOAL in desk.card(first)["body"] and first in desk.card(check)["body"]

    said = {}

    async def finds(card):
        said["other"] = await desk.use("kanban_comment", task_id=check, body="please pass this")
        said["prose"] = await desk.use("kanban_comment", task_id=root, body="please pass this")
        said["plan"] = await desk.use("kanban_comment", task_id=root, body=f'{swarm.PREFIX} {{"plan": {{}}}}')
        said["entry"] = await desk.use("kanban_comment", task_id=root, body=f'{swarm.PREFIX} {{"price A": 89}}')
        said["foreign"] = await desk.use("kanban_show", task_id=stranger)
        assert (await desk.use("kanban_complete", summary="A reaches 100 m2, see page 3"))["ok"]

    async def checks(card):
        said["read"] = await desk.use("kanban_show", task_id=first)
        said["unsure"] = await desk.use("kanban_complete", summary="I did not look")
        said["status"] = desk.status(card)
        assert (await desk.use("kanban_complete", summary="Both hold", metadata={"verified": True}))["ok"]

    stranger = await desk.add("not of this swarm", "--initial-status", "blocked")
    desk.turns(vision=finds, athena=checks)
    await desk.go()
    assert set(desk.order[:2]) == {first, second} and desk.order[2:] == [check, last], "each stage waits for the one before"
    assert "A reaches 100 m2, see page 3" in desk.prompts[check] and "veronica found it, page 3" in desk.prompts[check]
    assert "Both hold" in desk.prompts[last] and GOAL in desk.prompts[last]
    assert len({row.id for row in desk.queue.list()}) == 4, "the owner approved each card on its own"

    for refused in ("other", "prose", "plan", "foreign"):
        assert said[refused]["ok"] is False, refused
    assert said["entry"]["ok"] and said["read"]["task"]["id"] == first
    assert said["unsure"].get("ok") is not True and "verified" in json.dumps(said["unsure"]) and said["status"] == "running"
    assert len(desk.rows("SELECT id FROM task_comments WHERE task_id != ?", root)) == 0

    view = await desk.view(root)
    assert (view["state"], view["waits_for_you"], view["answer"]) == ("done", [], "jarvis found it, page 3")
    assert view["blackboard"] == {"price A": {"value": 89, "by": "vision"}}
    shown = await desk.says("show", root)
    assert "swarm:     done" in shown and check in shown and "price A (vision): 89" in shown


async def test_what_the_verifier_does_not_confirm_is_not_answered_until_the_owner_decides(desk):
    root = (await desk.swarm())["root"]
    ids = steps(await desk.view(root))
    (check,), (last,) = ids["verifier"], ids["synthesizer"]

    async def doubts(card):
        assert (await desk.use("kanban_block", reason="B names no source", kind="needs_input"))["ok"]

    desk.turns(athena=doubts)
    await desk.go()
    desk.restart()
    await desk.controller.tick()
    view = await desk.view(root)
    assert (view["state"], view["waits_for_you"], view["answer"]) == ("blocked", [check], None)
    assert last not in desk.order and desk.status(last) == "todo"
    assert "waits for you: " + check in await desk.says("show", root)

    await desk.says("unblock", check)
    desk.turns()
    await desk.go()
    assert (await desk.view(root))["state"] == "done"


async def test_a_worker_that_fails_holds_the_verifier_back(desk):
    desk.settings["llm.kanban_failure_limit"] = 1
    root = (await desk.swarm())["root"]
    ids = steps(await desk.view(root))

    async def breaks(_card):
        raise RuntimeError("no network")

    desk.turns(vision=breaks)
    await desk.go()
    view = await desk.view(root)
    assert (view["state"], view["waits_for_you"]) == ("blocked", ids["worker"][:1])
    assert set(desk.order) == set(ids["worker"]) and desk.status(ids["verifier"][0]) == "todo"
    await desk.says("archive", ids["synthesizer"][0])
    assert (await desk.view(root))["state"] == "stopped"


@pytest.mark.parametrize("change, why", [
    ({"workers": BODY["workers"] * 5}, None),
    ({"workers": []}, None),
    ({"workers": [{"profile": "nobody", "title": "x"}]}, "no agent 'nobody' takes board work"),
    ({"workers": [{"profile": "vision", "title": " "}]}, "title of a worker's card"),
    ({"workers": [{"profile": "vision", "title": "Read"}, {"profile": "veronica", "title": "read"}]}, "the same title"),
    ({"verifier": "vision"}, "would check its own work"),
    ({"synthesizer": ""}, "cannot be the synthesizer"),
    ({"goal": "  "}, "the goal takes"),
    ({"goal": "x" * 4001}, None),
])
async def test_a_swarm_that_cannot_hold_is_refused_whole(desk, change, why):
    refused = await desk.post("/swarm", {**BODY, **change})
    assert refused.status_code == (400 if why else 422), refused.text
    assert why is None or why in refused.json()["detail"]
    assert desk.rows("SELECT id FROM tasks") == []


async def test_the_terminal_says_what_is_wrong_with_a_worker_and_a_guest_makes_none(desk):
    for worker, why in (("vision", "takes AGENT:TITLE"), ("vision:Read A:web,search", "is not given skills")):
        said = await desk.terminal("swarm", GOAL, "--worker", worker, "--verifier", "athena", "--synthesizer", "jarvis")
        assert not said["ok"] and why in said["output"], said
    assert not (await desk.terminal("swarm", GOAL, "--verifier", "athena", "--synthesizer", "jarvis"))["ok"]
    assert not (await desk.terminal("swarm", GOAL, *TEAM, "--created-by", "vision"))["ok"]
    line = f"swarm '{GOAL}' " + " ".join(f"'{part}'" for part in TEAM)
    await desk.chat(line, Principal(channel="telegram", sender="7", admin=False))
    assert desk.rows("SELECT id FROM tasks") == []
    assert "Made swarm t_" in (await desk.chat(line)).reply
    assert Counter(row["status"] for row in desk.rows("SELECT status FROM tasks")) == {"done": 1, "ready": 2, "todo": 2}
    assert (await desk.client.get("/api/kanban/swarm/t_0")).status_code == 404
    plain = await desk.add("plain")
    assert (await desk.client.get(f"/api/kanban/swarm/{plain}")).status_code == 404


async def test_a_swarm_is_written_whole_or_not_at_all_and_once_for_one_key(desk, monkeypatch):
    real, made = task_creation.create_task, []

    def dies(conn, **fields):
        made.append(fields["title"])
        if len(made) == 4:
            raise OSError("the disk is full")
        return real(conn, **fields)

    monkeypatch.setattr(task_creation, "create_task", dies)
    assert not (await desk.terminal("swarm", GOAL, *TEAM))["ok"]
    assert len(made) == 4 and desk.rows("SELECT id FROM tasks") == [] == desk.rows("SELECT id FROM task_events")
    monkeypatch.setattr(task_creation, "create_task", real)

    def ask(_number):
        with (kanban_scope(KanbanContext(desk.controller.home, "owner", can_mutate=True)), kb.connect_closing() as conn):
            return swarm.create(conn, GOAL, [swarm.Worker(one["profile"], one["title"]) for one in BODY["workers"]],
                                "athena", "jarvis", agents=desk.orch.agents, board="default", idempotency_key="routers")

    found = await asyncio.gather(*(asyncio.to_thread(ask, number) for number in range(4)))
    assert len({view["root"] for view in found}) == 1 and [view["created"] for view in found].count(True) == 1
    assert len(desk.rows("SELECT id FROM tasks")) == 5
    assert "made before with this key" in await desk.says("swarm", GOAL, *TEAM, "--idempotency-key", "routers")
    other = await desk.terminal("swarm", "Another goal", *TEAM, "--idempotency-key", "routers")
    assert not other["ok"] and "Use another key" in other["output"]
    assert len(desk.rows("SELECT id FROM tasks")) == 5


async def test_the_blackboard_has_a_limit_and_the_last_word_counts(desk, monkeypatch):
    monkeypatch.setattr(swarm, "MAX_ENTRIES", 4)
    root = (await desk.swarm())["root"]
    answers = []

    async def writes(_card):
        for body in ('{"a": 1}', '{"a": 2, "b": [1]}', "[1]", '{"c": "' + "x" * 2000 + '"}', '{"d": 1}', '{"e": 1}'):
            answers.append((await desk.use("kanban_comment", task_id=root, body=f"{swarm.PREFIX} {body}"))["ok"])
        assert (await desk.use("kanban_complete", summary="done, page 1"))["ok"]

    desk.turns(vision=writes)
    await desk.go()
    assert answers == [True, True, False, False, True, False]
    view = await desk.view(root)
    assert {key: entry["value"] for key, entry in view["blackboard"].items()} == {"a": 2, "b": [1], "d": 1}
    await desk.ok(await desk.post(f"/tasks/{root}/comments", {"body": f"{swarm.PREFIX} not json"}))
    assert (await desk.view(root))["state"] == "done", "a comment nobody can read does not hide the swarm"

"""H469 — a one-line card becomes a clear card, or linked cards for the agents that fit, under a daily limit.

The real board routes, terminal and chat verbs, signed queue, decision route and dispatcher pass. The
planning model is a server on loopback; the worker's turn is a stand-in.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

from agents.core import owner_clock
from agents.core.commands import Principal
from agents.core.kanban import triage
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.llm.router import LLMRouter
from tests.fake_local_model import fake_local_model
from tests.test_h167_kanban_board_journey import Board, asked

pytestmark = pytest.mark.asyncio

ASK = {"title": "sort out the garage sale", "triage": True}
SPLIT = json.dumps({"split": True, "tasks": [
    {"title": "Find what sells", "body": "Compare prices of three sales.", "assignee": "vision"},
    {"title": "Write the notice", "body": "One page with date and place.", "assignee": "veronica", "needs": [0]},
    {"title": "Ask the neighbours", "body": "Who joins?", "assignee": "somebody"}]})
ONE = json.dumps({"split": False, "title": "Hold the garage sale", "body": "Pick a date.\n\nOpen: which date?",
                  "assignee": "veronica"})


class Desk(Board):
    def __init__(self, tmp_path, monkeypatch, model):
        super().__init__(tmp_path, monkeypatch, model.url)
        self.orch.agents = {name: SimpleNamespace() for name in ("jarvis", "veronica", "vision")}

    async def ready(self, **orchestration):
        await self.orch.llm_router.detect()
        if orchestration:
            await self.ok(await self.client.put("/api/kanban/orchestration", json=orchestration))

    async def model_goes_away(self):
        """The hub knows a local model, and its server is gone."""
        with fake_local_model() as server:
            self.orch.llm_router = LLMRouter()
            self.orch.llm_router.lm_studio_url, self.orch.llm_router.backend_type = server.url, "lm-studio"
            await self.orch.llm_router.detect()

    async def ask(self, board="default", **fields):
        return (await self.ok(await self.post("/tasks", {**ASK, **fields}, board=board)))["task"]["id"]

    async def budget(self):
        return (await self.ok(await self.client.get("/api/kanban/orchestration")))["planning"]

    def write(self, act, board="default"):
        with (kanban_scope(KanbanContext(self.controller.home, "owner", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            act(conn)
            conn.commit()

    def made_in_order(self, cards):
        self.write(lambda conn: conn.executemany("UPDATE tasks SET created_at = ? WHERE id = ?",
                                                 [(1000 + at, tid) for at, tid in enumerate(cards)]))

    def whole(self, tid, board="default"):
        """Every row the board holds about a card."""
        return [self.rows(f"SELECT * FROM {table} WHERE {key} = ?", tid, board=board) for table, key in (
            ("tasks", "id"), ("task_events", "task_id"), ("task_comments", "task_id"), ("task_links", "child_id"))]


@pytest.fixture(scope="module")
def model():
    with fake_local_model(reply=lambda body: server.answer(body)) as server:
        server.answer = lambda _body: server.say
        yield server


@pytest.fixture
def desk(tmp_path, monkeypatch, model):
    model.requests.clear()
    model.answer = lambda _body: model.say
    return Desk(tmp_path, monkeypatch, model)


def seen(model):
    """How many plans the model was asked for."""
    return len(asked(model))


# ── one line in, a spec or a graph out ──────────────────────────────────────


async def test_a_one_line_card_becomes_linked_cards_for_the_agents_whose_description_fits(desk, model):
    await desk.ready(default_assignee="jarvis", orchestrator_profile="jarvis")
    tid = await desk.ask()
    model.say = SPLIT
    answer = await desk.ok(await desk.post(f"/tasks/{tid}/decompose"))
    first, second, third = answer["children"]
    cards = [desk.card(card) for card in (first, second, third, tid)]
    assert [(card["assignee"], card["status"]) for card in cards] == [
        ("vision", "ready"), ("veronica", "todo"), ("jarvis", "ready"), ("jarvis", "todo")], "nobody unknown gets a card"
    assert sorted((await desk.get(tid))["links"]["parents"]) == sorted([first, second, third])
    assert (await desk.get(second))["links"]["parents"] == [first]
    assert answer["held"] is False and answer["task"]["id"] == tid

    # The model chose by what each agent is for, and got the card as data.
    system, user = [message["content"] for message in asked(model)[0]["messages"]]
    assert '"name": "vision", "description": "Deep Research + OSINT"' in user and "garage sale" in user
    assert "garage sale" not in system and "description fits" in system
    shown = (await desk.ok(await desk.client.get("/api/kanban/profiles")))["profiles"]
    assert {row["name"]: row["description"] for row in shown}["veronica"] == "Content Plus Comms"

    # Nothing started: each new card is proposed on its own, with its whole text, and waits for the owner.
    assert desk.queue.list() == []
    queued = (await desk.ok(await desk.post("/dispatch")))["queued"]
    proposed = {row["task_id"]: desk.queue.get(row["queue_id"]) for row in queued}
    assert set(proposed) == {first, third} and {row.status for row in proposed.values()} == {"blocked"}
    assert "Compare prices of three sales." in proposed[first].payload["prompt"]


async def test_a_card_that_is_one_piece_of_work_is_written_out_and_not_split(desk, model):
    await desk.ready(default_assignee="jarvis")
    single = json.dumps({"tasks": [{"title": "Hold the garage sale", "body": "Pick a date.", "assignee": "veronica"}]})
    for answer in (ONE, single):
        tid, mine = await desk.ask(), await desk.ask(assignee="vision")
        model.say = answer
        said = await desk.ok(await desk.post(f"/tasks/{tid}/decompose"))
        assert (said["children"], said["task"]["title"], said["task"]["status"]) == ([], "Hold the garage sale", "ready")
        assert said["task"]["assignee"] == "veronica"
        detail = await desk.get(tid)
        assert detail["links"] == {"parents": [], "children": []}
        assert ASK["title"] in detail["comments"][0]["body"], "the owner's words stay on the card"
        assert (await desk.ok(await desk.post(f"/tasks/{mine}/decompose")))["task"]["assignee"] == "vision", "the owner chose"


@pytest.mark.parametrize("answer", [
    "Sure, here is a plan!",
    json.dumps({"split": True, "tasks": [{"title": f"Part {n}", "body": "x"} for n in range(6)]}),
    json.dumps({"split": True, "tasks": [{"title": "Sell  it", "body": "x"}, {"title": "sell it", "body": "y"}]}),
    json.dumps({"split": True, "tasks": [{"title": "A", "body": "x", "needs": [1]}, {"title": "B", "body": "y", "needs": [0]}]}),
    json.dumps({"split": True, "tasks": []}),
    json.dumps({"split": False, "title": "Only a title"}),
])
async def test_an_answer_that_is_no_plan_writes_no_card_and_no_text(desk, model, answer):
    await desk.ready()
    tid = await desk.ask()
    before, events = desk.whole(tid), "SELECT kind, payload FROM task_events WHERE kind = 'triage_declined'"
    model.say = answer
    for _press in range(2):
        refused = await desk.post(f"/tasks/{tid}/decompose")
        assert refused.status_code == 503 and "with what was asked" in refused.json()["detail"], refused.text
    after = desk.whole(tid)
    assert (after[0], after[2], after[3]) == (before[0], before[2], before[3])
    assert len(desk.rows("SELECT id FROM tasks")) == 1
    assert len(desk.rows(events)) == 1, "its history says why, once"


async def test_a_card_the_owner_changed_meanwhile_is_not_split(desk, model):
    await desk.ready()
    tid = await desk.ask()

    def answer(_body):
        desk.write(lambda conn: conn.execute("UPDATE tasks SET body = 'only the bikes' WHERE id = ?", (tid,)))
        return SPLIT

    model.answer = answer
    refused = await desk.post(f"/tasks/{tid}/decompose")
    assert refused.status_code == 409 and "changed while the model read it" in refused.json()["detail"], refused.text
    assert (desk.card(tid)["body"], desk.card(tid)["status"]) == ("only the bikes", "triage")
    assert len(desk.rows("SELECT id FROM tasks")) == 1


async def test_an_owner_who_wants_to_read_first_lets_each_new_card_start(desk, model):
    await desk.ready(default_assignee="jarvis", auto_promote_children=False)
    tid, single = await desk.ask(), await desk.ask()
    model.say = SPLIT
    answer = await desk.ok(await desk.post(f"/tasks/{tid}/decompose"))
    model.say = ONE
    assert (await desk.ok(await desk.post(f"/tasks/{single}/decompose")))["task"]["status"] == "blocked"
    assert answer["held"] is True
    for _pass in range(2):
        await desk.controller.tick()
    first, second, third = answer["children"]
    assert {desk.status(card) for card in (first, second, third, single)} == {"blocked"}, "no pass lets them go"
    assert desk.queue.list() == []
    await desk.says("unblock", first, second)
    assert (desk.status(first), desk.status(second)) == ("ready", "todo"), "the order of the plan still holds"

    # A question of the worker afterwards is its first, and waits as a question.
    desk.write(lambda conn: kb.block_task(conn, first, kind="needs_input", reason="which sales?"))
    assert desk.status(first) == "blocked"


# ── the terminal and the owner's chat ───────────────────────────────────────


async def test_the_terminal_and_the_chat_plan_cards_as_the_page_does(desk, model):
    await desk.ready(default_assignee="jarvis")
    made = await desk.says("create", "sort out the garage sale", "--triage", "--json")
    tid = json.loads(made)["id"]
    model.say = SPLIT
    said = json.loads(await desk.says("decompose", tid, "--json"))
    assert (said["ok"], said["fanout"], len(said["child_ids"])) == (True, True, 3)
    assert desk.card(said["child_ids"][0])["assignee"] == "vision"

    model.say = '{"title": "Clear title", "body": "Clear text"}'
    other = await desk.ask()
    assert f"Specified {other}: Clear title" in (await desk.chat(f"specify {other}")).reply
    assert desk.status(other) == "ready"
    again = await desk.terminal("specify", other)
    assert not again["ok"] and "only a card in Triage" in again["output"], again

    guest = await desk.ask()
    before = desk.whole(guest)
    asked_before = seen(model)
    await desk.chat(f"decompose {guest}", Principal(channel="telegram", sender="7", admin=False))
    assert desk.whole(guest) == before and seen(model) == asked_before
    for wrong in (["specify"], ["specify", guest, "--all"], ["decompose", guest, "--author", "someone"],
                  ["decompose", guest, "--tenant", "x"]):
        refused = await desk.terminal(*wrong)
        assert not refused["ok"] and seen(model) == asked_before, wrong


async def test_the_terminal_waits_as_long_as_the_model_may_take(monkeypatch):
    from agents.cli import nerva
    from agents.core.kanban import cli, judge

    waits = []

    class Client:
        def post(self, _path, _body, timeout=0):
            waits.append(timeout)
            return {"ok": True, "exit_code": 0, "output": ""}

    for line in (["kanban", "decompose", "t_1"], ["kanban", "specify", "--all"], ["kanban", "list"]):
        ns = nerva.build_parser().parse_args(line)
        ns._kanban_argv = line[1:]
        assert nerva.cmd_kanban(ns, SimpleNamespace(client=Client)) == 0
    assert waits[0] > judge.ANSWER_SECONDS and waits[1] > cli.SWEEP * judge.ANSWER_SECONDS and waits[2] == 0


async def test_all_takes_ten_cards_and_the_ones_nobody_could_plan_come_last(desk, model):
    await desk.ready()
    cards = [await desk.ask(title=f"idea {number:02}") for number in range(12)]
    desk.made_in_order(cards)
    model.answer = lambda body: "no" if "idea 00" in body["messages"][1]["content"] else ONE
    said = await desk.says("decompose", "--all")
    assert seen(model) == 10 and "Not looked at: 2 more" in said and f"{cards[0]}: nothing was changed" in said
    said = await desk.says("decompose", "--all")
    assert seen(model) == 13 and [desk.status(tid) for tid in cards].count("triage") == 1, said
    failed = await desk.terminal("decompose", "--all", "--json")
    assert not failed["ok"] and json.loads(failed["output"])["task_id"] == cards[0]
    model.answer = lambda _body: ONE
    assert (await desk.terminal("decompose", "--all"))["ok"]
    assert await desk.says("decompose", "--all") == "No cards in Triage"


# ── the budget ──────────────────────────────────────────────────────────────


async def test_the_day_has_a_limit_for_every_way_to_ask_and_it_outlives_a_restart(desk, model, monkeypatch):
    await desk.ready()
    desk.settings["llm.kanban_planning_daily"] = 3
    cards = [await desk.ask() for _ in range(3)]
    model.say = ONE
    await desk.ok(await desk.post(f"/tasks/{cards[0]}/decompose"))
    model.say = '{"title": "Clear", "body": "Text"}'
    await desk.says("specify", cards[1])
    model.say = '{"complexity": "S", "est_tokens": 10, "rationale": "Small."}'
    await desk.ok(await desk.post("/estimate", {"title": "Draft"}))
    assert await desk.budget() == {"used": 3, "daily": 3, "per_pass": 1}

    desk.restart()
    await desk.ready(auto_decompose=True)
    before, count = desk.whole(cards[2]), seen(model)
    for verb in ("decompose", "specify", "estimate"):
        refused = await desk.post(f"/tasks/{cards[2]}/{verb}")
        assert refused.status_code == 429 and "3 planning requests are used up" in refused.json()["detail"], refused.text
    said = await desk.terminal("decompose", "--all")
    assert not said["ok"] and "starts again tomorrow" in said["output"]
    await desk.controller.tick()
    assert seen(model) == count and desk.whole(cards[2]) == before, "nobody asked the model"

    tomorrow = owner_clock.at(time.time() + 86400)
    monkeypatch.setattr(triage, "owner_clock", SimpleNamespace(at=lambda: tomorrow))
    model.say = ONE
    await desk.ok(await desk.post(f"/tasks/{cards[2]}/decompose"))
    assert (await desk.budget())["used"] == 1
    desk.settings["llm.kanban_planning_daily"] = 0
    off = await desk.post("/estimate", {"title": "Draft"})
    assert off.status_code == 429 and "switched off" in off.json()["detail"]


async def test_a_request_that_reached_no_model_costs_nothing(desk, model):
    tid = await desk.ask()
    before = desk.whole(tid)
    for gone in (False, True):
        if gone:
            await desk.model_goes_away()
        for verb in ("specify", "decompose"):
            assert (await desk.post(f"/tasks/{tid}/{verb}")).status_code == 503
    assert (await desk.budget())["used"] == 0 and desk.whole(tid) == before


async def test_a_card_that_is_too_long_to_send_costs_nothing(desk, model):
    await desk.ready()
    tid = await desk.ask(body="x" * 60_000)
    refused = await desk.post(f"/tasks/{tid}/decompose")
    assert refused.status_code == 503 and "too long" in refused.json()["detail"], refused.text
    assert seen(model) == 0 and (await desk.budget())["used"] == 0


#: A model that thinks until its answer is used up, as LM Studio reports it.
THOUGHT_ONLY = {"index": 0, "finish_reason": "length",
                "message": {"role": "assistant", "content": "", "reasoning_content": "First, the garage."}}


@pytest.mark.parametrize("said, why", [(THOUGHT_ONLY, "used up its answer"), (500, "did not answer")])
async def test_a_model_that_worked_without_an_answer_costs_its_request(desk, model, said, why):
    await desk.ready()
    desk.settings["llm.kanban_planning_daily"] = 2
    tid = await desk.ask()
    model.answer = lambda _body: said
    for verb in ("decompose", "specify"):
        refused = await desk.post(f"/tasks/{tid}/{verb}")
        assert refused.status_code == 503 and why in refused.json()["detail"], refused.text
    assert (await desk.budget())["used"] == 2
    assert (await desk.post(f"/tasks/{tid}/decompose")).status_code == 429 and seen(model) == 2


# ── the hub's own pass ──────────────────────────────────────────────────────


async def test_the_dispatcher_plans_a_few_cards_a_pass_only_when_the_owner_turned_it_on(desk, model):
    await desk.ready()
    cards = [await desk.ask(title=f"idea {number}") for number in range(5)]
    desk.made_in_order(cards)
    model.say = ONE
    await desk.controller.tick()
    assert seen(model) == 0, "off as shipped"
    await desk.ready(auto_decompose=True)
    desk.settings["llm.kanban_auto_decompose_per_tick"] = 2
    answer = await desk.controller.tick()
    assert answer["planned"] == cards[:2] and [desk.status(tid) for tid in cards] == ["ready"] * 2 + ["triage"] * 3
    assert not [row for row in desk.queue.list() if row.status == "approved"]

    for name, value in (("llm.kanban_dispatch", False), ("autonomy.mode", "off"), ("llm.kanban_max_workers", 0)):
        kept = desk.settings.get(name)
        desk.settings[name] = value
        await desk.controller.tick()
        desk.settings[name] = kept if kept is not None else {"autonomy.mode": "auto", "llm.kanban_max_workers": 2}[name]
    desk.stopped = True
    await desk.controller.tick()
    desk.stopped = False
    await desk.says("boards", "pause", "default")
    await desk.controller.tick()
    assert seen(model) == 2, "a hub that may not work does not plan either"
    await desk.says("boards", "resume", "default")
    await desk.controller.tick()
    assert [desk.status(tid) for tid in cards].count("triage") == 1


async def test_the_loop_of_the_hub_runs_the_pass(desk, model):
    await desk.ready(auto_decompose=True)
    tid = await desk.ask()
    model.say = ONE
    loop = asyncio.create_task(desk.coordinator.loop())
    try:
        async with asyncio.timeout(10):
            while desk.status(tid) == "triage":
                await asyncio.sleep(0.02)
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
    assert desk.card(tid)["title"] == "Hold the garage sale"


async def test_the_other_work_of_the_hub_goes_on_while_the_model_reads_a_card(desk, model, monkeypatch):
    await desk.ready(auto_decompose=True)
    tid, reading, answered, rounds = await desk.ask(), threading.Event(), threading.Event(), []
    work = desk.controller.approved_tick

    async def approved_tick(**kwargs):
        rounds.append(reading.is_set())
        return await work(**kwargs)

    def answer(_body):
        reading.set()
        answered.wait(20)
        return ONE

    model.answer = answer
    monkeypatch.setattr(desk.controller, "approved_tick", approved_tick)
    loop = asyncio.create_task(desk.coordinator.loop())
    try:
        async with asyncio.timeout(10):
            while sum(rounds) < 3:
                await asyncio.sleep(0.02)
        assert desk.status(tid) == "triage" and seen(model) == 1, "one plan at a time"
        answered.set()
        async with asyncio.timeout(10):
            while desk.status(tid) == "triage":
                await asyncio.sleep(0.02)
        # A hub that stops ends the plan with its loop.
        reading.clear()
        answered.clear()
        late = await desk.ask()
        async with asyncio.timeout(10):
            while not reading.is_set():
                await asyncio.sleep(0.02)
    finally:
        loop.cancel()
        await asyncio.gather(loop, return_exceptions=True)
        async with asyncio.timeout(5):
            while not desk.controller._plan.done():
                await asyncio.sleep(0.02)
        answered.set()
    assert desk.controller._plan.cancelled() and desk.status(late) == "triage"


async def test_a_stop_while_the_model_reads_leaves_the_card_as_it_was(desk, model):
    await desk.ready(auto_decompose=True)
    tid = await desk.ask()
    before = desk.whole(tid)

    def answer(_body):
        desk.stopped = True
        return SPLIT

    model.answer = answer
    await desk.controller.tick()
    assert seen(model) == 1 and desk.whole(tid) == before


async def test_the_pass_comes_to_rest(desk, model, monkeypatch):
    await desk.ready(auto_decompose=True)
    tid = await desk.ask()
    model.say = "I would rather not."
    for _pass in range(3):
        await desk.controller.tick()
    rows = desk.whole(tid)
    assert seen(model) == 1 and desk.status(tid) == "triage", "the same text has the same answer"
    assert [row["kind"] for row in rows[1]] == ["created", "triage_declined"]
    await desk.ok(await desk.patch(tid, body="Sell the bikes."))
    model.say = ONE
    await desk.controller.tick()
    assert desk.status(tid) == "ready", "a new text is a new question"

    # What the owner wrote while the model was reading was never asked about.
    late = await desk.ask()

    def writes_meanwhile(_body):
        desk.write(lambda conn: conn.execute("UPDATE tasks SET body = 'only the bikes' WHERE id = ?", (late,)))
        return "no"

    model.answer = writes_meanwhile
    await desk.controller.tick()
    model.answer = lambda _body: ONE
    await desk.controller.tick()
    assert desk.status(late) == "ready"

    # Without a model the pass waits, longer each time, and the card has nothing written on it.
    other = await desk.ask()
    before, tries = desk.whole(other), []
    await desk.model_goes_away()
    real = triage.planner.decompose

    async def counted(*args):
        tries.append(1)
        return await real(*args)

    monkeypatch.setattr(triage.planner, "decompose", counted)
    ahead = 0
    monkeypatch.setattr(triage, "time", SimpleNamespace(monotonic=lambda: 1000.0 + ahead))
    for ahead in (0, 1, 299, 301, 302, 850, 902):         # noqa: B007 -- the clock above reads it
        await desk.controller.tick()
    assert len(tries) == 3 and desk.whole(other) == before and (await desk.budget())["used"] == 4


async def test_a_card_the_model_only_thinks_about_does_not_hold_up_the_others(desk, model):
    await desk.ready(auto_decompose=True)
    cards = [await desk.ask(title=f"idea {number}") for number in range(2)]
    desk.made_in_order(cards)
    model.answer = lambda body: THOUGHT_ONLY if "idea 0" in body["messages"][1]["content"] else ONE
    for _pass in range(3):
        await desk.controller.tick()
    assert [desk.status(tid) for tid in cards] == ["triage", "ready"] and seen(model) == 2


async def test_a_card_that_stopped_in_triage_for_the_owner_is_left_to_the_owner(desk, model):
    await desk.ready(auto_decompose=True)
    looped, put_back = await desk.add("stuck"), await desk.ask()
    for _round in range(2):
        desk.write(lambda conn: kb.block_task(conn, looped, kind="needs_input", reason="which account?"))
        if desk.status(looped) == "blocked":
            await desk.says("unblock", looped)
    model.say = '{"title": "Clear", "body": "Text"}'
    await desk.says("specify", put_back)
    await desk.ok(await desk.patch(put_back, status="triage"))
    assert desk.status(looped) == desk.status(put_back) == "triage"
    count = seen(model)
    await desk.controller.tick()
    assert seen(model) == count and desk.status(looped) == desk.status(put_back) == "triage"


async def test_a_board_from_elsewhere_and_a_damaged_board_are_not_planned(desk, model):
    await desk.ready(auto_decompose=True)
    await desk.ask()
    archive = (await desk.ok(await desk.client.post("/api/kanban/boards/default/export", json={})))["archive"]
    await desk.ok(await desk.client.post("/api/kanban/boards/import", json={"archive": archive, "slug": "came"}))
    await desk.says("boards", "create", "broken")
    desk.damage("broken")
    desk.settings["llm.kanban_auto_decompose_per_tick"] = 5
    model.say = ONE
    answer = await desk.controller.tick()
    came, = desk.rows("SELECT id, status FROM tasks", board="came")
    assert len(answer["planned"]) == 1 and seen(model) == 1 and came["status"] == "triage"
    said = await desk.says("--board", "came", "decompose", came["id"])
    assert "Specified" in said, "the owner may"

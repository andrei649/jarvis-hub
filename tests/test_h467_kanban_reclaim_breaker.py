"""H467 — a card is taken back from its worker once, and what that worker does later no longer
counts; a card that keeps failing stops by itself and waits for the owner.

The real signed queue, board database, worker tick, board tools, HTTP routes and terminal verbs.
Only the model turn is a stand-in.
"""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core.autonomy.queue import TaskStatus
from agents.core.kanban import dashboard_api, dispatch_store
from agents.core.kanban import dispatcher as dispatching
from agents.core.kanban.context import KanbanContext, current_context, kanban_scope
from agents.core.kanban.dispatcher import KanbanDispatcher
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.routers import kanban as kanban_routes
from agents.core.routers._deps import admin_guard
from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime
from tests.test_hermes_kanban_tools_port import call, server_for
from tests.test_kanban_restart_recovery import claimed_attempt

pytestmark = pytest.mark.asyncio


class Hub:
    """One owner, one board home, and the ways an owner reaches it."""

    def __init__(self, controller, orch, settings, monkeypatch):
        self.controller, self.orch, self.settings = controller, orch, settings
        self.queue = orch.autonomy_queue
        orch._autonomy = SimpleNamespace(kanban_dispatcher=lambda: self.controller)
        app = FastAPI()
        app.include_router(kanban_routes.router)
        app.dependency_overrides[admin_guard] = lambda: None
        monkeypatch.setattr(kanban_routes, "get_orch", lambda: orch)
        monkeypatch.setattr(dashboard_api, "get_orch", lambda: orch)
        monkeypatch.setattr(kanban_routes, "data_path", lambda _name: controller.home)
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1")

    def restart(self):
        """What a new process has: nothing but the files."""
        self.controller = KanbanDispatcher(self.orch, home=self.controller.home, runner=self.controller.runner)
        self.orch.autonomy.executor = _executor(self.orch, self.controller)

    async def post(self, path, body=None, board="default"):
        return await self.client.post(f"/api/kanban{path}", params={"board": board}, json=body or {})

    async def terminal(self, *argv):
        return (await self.client.post("/api/kanban/command", json={"argv": list(argv)})).json()

    async def propose(self, board="default"):
        return (await self.controller.request(OWNER, board=board, limit=16))["queued"]

    async def attempt(self, tid):
        """One approved dispatch of *tid*, run to its end."""
        qid = next(row["queue_id"] for row in await self.propose() if row["task_id"] == tid)
        self.queue.transition(qid, TaskStatus.APPROVED, decided_by="owner", decision="approve")
        await self.orch.autonomy.tick()
        return self.queue.get(qid)

    @asynccontextmanager
    async def at_work(self, tid):
        """A worker in the middle of *tid*: its scope and the tick it runs in."""
        started, own = asyncio.Event(), self.controller.runner

        async def runner(*_args, **_kwargs):
            started.scope = current_context()
            started.set()
            await asyncio.Event().wait()

        self.controller.runner = runner
        qid = next(row["queue_id"] for row in await self.propose() if row["task_id"] == tid)
        self.queue.transition(qid, TaskStatus.APPROVED, decided_by="owner", decision="approve")
        tick = asyncio.create_task(self.orch.autonomy.tick())
        await asyncio.wait_for(started.wait(), 5)
        self.controller.runner = own
        try:
            yield SimpleNamespace(scope=started.scope, tick=tick, qid=qid)
        finally:
            tick.cancel()
            await asyncio.gather(tick, return_exceptions=True)

    async def recover(self, tid, run_id, **options):
        with kanban_scope(KanbanContext(self.controller.home, "owner", can_mutate=True)):
            return await self.controller.recover_interrupted(tid, expected_run_id=run_id, **options)

    def rows(self, sql, *args, board="default"):
        with (kanban_scope(KanbanContext(self.controller.home, "owner", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            found = [dict(row) for row in conn.execute(sql, args)]
            conn.commit()
        return found

    def card(self, tid, board="default"):
        return self.rows("SELECT * FROM tasks WHERE id = ?", tid, board=board)[0]

    def events(self, tid, kind):
        return [json.loads(row["payload"] or "{}") for row in
                self.rows("SELECT payload FROM task_events WHERE task_id = ? AND kind = ? ORDER BY id", tid, kind)]


def _executor(orch, controller):
    from agents.core.autonomy.executor import TaskExecutor

    executor = TaskExecutor(execution_guard=orch.autonomy.execution_allowed)
    executor.register(controller.KIND, controller.execute)
    return executor.execute


@pytest.fixture
def hub(tmp_path, monkeypatch):
    controller, orch, settings, _seen, _calls = fixture_runtime(tmp_path, monkeypatch)
    return Hub(controller, orch, settings, monkeypatch)


async def _fails(*_args, **_kwargs):
    raise RuntimeError("the build broke")


# ── reclaim ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("way", ["page", "terminal"])
async def test_a_worker_that_was_stopped_cannot_write_into_its_successor(hub, way):
    tid = create(hub.controller)
    async with hub.at_work(tid) as first:
        refused = await hub.post(f"/tasks/{tid}/reclaim", {"expected_run_id": first.scope.run_id})
        assert refused.status_code == 409 and "still active" in refused.json()["detail"], "recover is for a lost worker"
        if way == "page":
            answer = await hub.post(f"/runs/{first.scope.run_id}/terminate", {"reason": "wrong folder"})
            assert answer.status_code == 200 and answer.json()["status"] == "stopped", answer.text
        else:
            answer = await hub.terminal("reclaim", tid, "--reason", "wrong folder")
            assert answer["ok"] and f"run #{first.scope.run_id}" in answer["output"], answer
        await asyncio.wait_for(first.tick, 5)                    # the turn itself ends, nobody waits for it
    card = hub.card(tid)
    assert (card["status"], card["block_kind"], card["claim_lock"]) == ("blocked", "needs_input", None)
    assert card["consecutive_failures"] == 0, "the owner's stop is not a failure of the card"
    row = hub.queue.get(first.qid)
    assert row.status == "failed" and "reclaimed" in str(row.result)
    assert [event["reason"] for event in hub.events(tid, "blocked")] == ["wrong folder"]
    assert await hub.propose() == [], "nothing starts until the owner lets it"

    assert (await hub.terminal("unblock", tid))["ok"]
    async with hub.at_work(tid) as second:
        before = hub.card(tid), hub.rows("SELECT * FROM task_runs WHERE id = ?", second.scope.run_id)
        tools = server_for(hub.controller.home)
        # A thread the first worker left behind still has its scope; the card is the second one's now.
        for tool, args in (
            ("kanban_complete", {"summary": "done"}), ("kanban_block", {"reason": "stuck"}),
            ("kanban_request_review", {"summary": "look"}), ("kanban_request_changes", {"reason": "redo"}),
            ("kanban_heartbeat", {}), ("kanban_comment", {"task_id": tid, "body": "late"}),
            ("kanban_attach", {"filename": "late.txt", "content_base64": "bGF0ZQ=="}),
        ):
            with kanban_scope(first.scope):
                said = await call(tools, tool, args)
            assert said["ok"] is False and "no longer owns" in said["error"], (tool, said)
        with kanban_scope(first.scope), kb.connect_closing() as conn:      # and below the tools, the same
            assert not kb.complete_task(conn, tid, result="late", expected_run_id=first.scope.run_id)
            assert not kb.block_task(conn, tid, reason="late", expected_run_id=first.scope.run_id)
        assert before == (hub.card(tid), hub.rows("SELECT * FROM task_runs WHERE id = ?", second.scope.run_id))
        assert hub.queue.get(second.qid).status == "running"
        again = await hub.recover(tid, first.scope.run_id)
        assert again["status"] == "already_recovered" and hub.card(tid)["current_run_id"] == second.scope.run_id


async def test_two_owners_pages_take_a_card_back_once(hub):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        answers = await asyncio.gather(*(hub.post(f"/runs/{worker.scope.run_id}/terminate") for _ in range(3)))
        await asyncio.wait_for(worker.tick, 5)
    codes = sorted(answer.status_code for answer in answers)
    assert codes[0] == 200 and set(codes) <= {200, 409}
    assert sum(answer.json().get("status") == "stopped" for answer in answers) == 1
    assert len(hub.events(tid, "nerva_hub_recovery")) == len(hub.events(tid, "blocked")) == 1


async def test_a_result_saved_before_the_owner_stops_the_worker_is_kept(hub):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        with kanban_scope(worker.scope), kb.connect_closing() as conn:
            assert kb.complete_task(conn, tid, result="finished", expected_run_id=worker.scope.run_id)
        assert (await hub.post(f"/runs/{worker.scope.run_id}/terminate")).status_code == 409
        said = await hub.recover(tid, worker.scope.run_id, stop_active=True)
        assert said["ok"] is False and said["reason"] == "already_ended"
    assert hub.card(tid)["status"] == "done"


async def test_a_worker_in_another_process_stops_at_its_next_heartbeat(hub, monkeypatch):
    monkeypatch.setattr(hub.controller, "_HEARTBEAT_SECONDS", 0.02)
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        monkeypatch.setattr(dispatching, "_ACTIVE", {})            # its stop signal is not in this process
        assert (await hub.recover(tid, worker.scope.run_id, stop_active=True))["status"] == "stopped"
        await asyncio.wait_for(worker.tick, 5)
    assert "reclaimed" in str(hub.queue.get(worker.qid).result) and hub.card(tid)["consecutive_failures"] == 0


async def test_a_lost_worker_is_recovered_from_the_terminal_even_with_dispatch_off(tmp_path, monkeypatch):
    controller, orch, tid, q, run_id = await claimed_attempt(tmp_path, monkeypatch)
    settings = {"llm.kanban": True}                                # the owner turned the workers off, not the board
    orch.get_setting = lambda key, default=None: settings.get(key, default)
    hub = Hub(controller, orch, settings, monkeypatch)
    hub.restart()
    wrong = await hub.terminal("reclaim", tid, "--run-id", str(run_id + 7))
    assert not wrong["ok"] and hub.card(tid)["status"] == "running"
    said = await hub.terminal("reclaim", tid)
    assert said["ok"] and f"run #{run_id}" in said["output"] and "unblock" in said["output"]
    assert hub.card(tid)["status"] == "blocked" and hub.queue.get(q.id).status == "failed"
    again = await hub.terminal("reclaim", tid, "--run-id", str(run_id))
    assert again["ok"] and "before" in again["output"] and len(hub.events(tid, "nerva_hub_recovery")) == 1
    none = await hub.terminal("reclaim", tid)
    assert not none["ok"] and "no worker" in none["output"]
    settings["llm.kanban"] = False
    assert (await hub.recover(tid, run_id))["reason"] == "governed_worker_unavailable"


async def test_a_card_moves_to_another_agent_only_after_its_worker_let_go(hub):
    first, second, third = (create(hub.controller, title=title) for title in ("one", "two", "three"))
    async with hub.at_work(first) as worker:
        for path, body in ((f"/tasks/{first}/reassign", {"profile": "reviewer"}),):
            refused = await hub.post(path, body)
            assert refused.status_code == 409 and "reclaim_first" in refused.json()["detail"]
        moved = await hub.post(f"/tasks/{first}/reassign", {"profile": "reviewer", "reclaim_first": True,
                                                            "expected_run_id": worker.scope.run_id + 1})
        assert moved.status_code == 409 and hub.card(first)["assignee"] == "jarvis", "another run than the one reviewed"
        moved = await hub.post(f"/tasks/{first}/reassign", {"profile": "reviewer", "reclaim_first": True,
                                                            "expected_run_id": worker.scope.run_id})
        assert moved.status_code == 200 and moved.json()["reclaimed_run_id"] == worker.scope.run_id, moved.text
        await asyncio.wait_for(worker.tick, 5)
    assert (hub.card(first)["assignee"], hub.card(first)["status"]) == ("reviewer", "blocked")

    async with hub.at_work(second) as worker:
        said = await hub.terminal("reassign", second, "reviewer", "--reclaim")
        assert said["ok"] and f"run #{worker.scope.run_id}" in said["output"], said
        await asyncio.wait_for(worker.tick, 5)
    assert (hub.card(second)["assignee"], hub.card(second)["status"]) == ("reviewer", "blocked")

    async with hub.at_work(third) as worker:
        plain = await hub.post("/tasks/bulk", {"ids": [third], "priority": 3})
        assert plain.json()["results"][0]["ok"] is False
        bulk = await hub.post("/tasks/bulk", {"ids": [third, "t_missing", first], "assignee": "reviewer",
                                              "reclaim_first": True})
        await asyncio.wait_for(worker.tick, 5)
    results = {row["id"]: row["ok"] for row in bulk.json()["results"]}
    assert results == {third: True, "t_missing": False, first: True}
    assert (hub.card(third)["assignee"], hub.card(third)["status"]) == ("reviewer", "blocked")


def _claim_left_behind(hub, board, title, *, expires_in, heartbeat_ago=None):
    """A card some earlier version claimed: no receipt says whether its worker lives."""
    with (kanban_scope(KanbanContext(hub.controller.home, "owner", board=board, can_mutate=True)),
          kb.connect_closing(board=board) as conn):
        tid = kb.create_task(conn, title=title, assignee="jarvis")
        now = int(time.time())
        with kb.write_txn(conn):
            run_id = kb._claim_and_open_run(conn, tid, "ready", "old:1", now + expires_in, now - 7200)
            if heartbeat_ago is not None:
                conn.execute("UPDATE tasks SET last_heartbeat_at = ? WHERE id = ?", (now - heartbeat_ago, tid))
    return tid, run_id


async def test_a_claim_nobody_can_vouch_for_is_released_on_every_board_when_it_runs_out(hub):
    with kanban_scope(KanbanContext(hub.controller.home, "owner", can_mutate=True)):
        kb.create_board("attic")
    dead = {board: _claim_left_behind(hub, board, "dead", expires_in=-60) for board in ("default", "attic")}
    beating, beat_run = _claim_left_behind(hub, "attic", "beating", expires_in=-60, heartbeat_ago=30)
    fresh, fresh_run = _claim_left_behind(hub, "attic", "fresh", expires_in=1800)

    early = await hub.post(f"/tasks/{fresh}/reclaim", {"expected_run_id": fresh_run}, board="attic")
    assert early.status_code == 409 and "30 minutes" in early.json()["detail"], early.text
    await hub.controller.tick()
    for board, (tid, run_id) in dead.items():
        assert (hub.card(tid, board)["status"], hub.card(tid, board)["block_kind"]) == ("blocked", "needs_input"), board
        run = hub.rows("SELECT * FROM task_runs WHERE id = ?", run_id, board=board)[0]
        assert run["ended_at"] is not None
    assert hub.card(beating, "attic")["status"] == hub.card(fresh, "attic")["status"] == "running"

    marks = [hub.rows("SELECT MAX(id) AS n FROM task_events", board=board) for board in dead]
    await hub.controller.tick()
    assert marks == [hub.rows("SELECT MAX(id) AS n FROM task_events", board=board) for board in dead], "it is at rest"
    hub.rows("UPDATE tasks SET claim_expires = 1, last_heartbeat_at = 1 WHERE id = ? RETURNING id", beating, board="attic")
    assert (await hub.post(f"/tasks/{beating}/reclaim", {"expected_run_id": beat_run}, board="attic")).is_success


async def test_a_card_whose_queue_row_is_gone_is_released_when_its_claim_runs_out(tmp_path, monkeypatch):
    controller, orch, tid, _q, run_id = await claimed_attempt(tmp_path / "board", monkeypatch)
    (tmp_path / "restored").mkdir()
    _controller, other, *_ = fixture_runtime(tmp_path / "restored", monkeypatch)
    orch.autonomy_queue = other.autonomy_queue                      # restored without this approval
    hub = Hub(controller, orch, {"llm.kanban": True}, monkeypatch)
    early = await hub.terminal("reclaim", tid)
    assert not early["ok"] and "60 minutes" in early["output"], early
    long = await hub.terminal("reclaim", tid, "--reason", "x" * 501)
    assert not long["ok"] and "500 characters" in long["output"]
    hub.rows("UPDATE tasks SET claim_expires = 1 WHERE id = ? RETURNING id", tid)
    said = await hub.terminal("reclaim", tid)
    assert said["ok"] and "claim ran out" in said["output"] and hub.card(tid)["status"] == "blocked"
    assert (await hub.recover(tid, run_id))["status"] == "already_recovered"


async def test_a_lost_worker_on_another_board_is_let_go_without_a_dispatch_there(hub):
    with kanban_scope(KanbanContext(hub.controller.home, "owner", can_mutate=True)):
        kb.create_board("attic")
    with (kanban_scope(KanbanContext(hub.controller.home, "dispatcher", board="attic", can_mutate=True)),
          kb.connect_closing(board="attic") as conn):
        tid = kb.create_task(conn, title="far", assignee="jarvis")
    row = (await hub.propose("attic"))[0]
    hub.queue.transition(row["queue_id"], TaskStatus.APPROVED, decided_by="owner", decision="approve")
    task = hub.queue.claim_mediated(row["queue_id"], execution_id="00000000-0000-4000-8000-000000000009")
    with (kanban_scope(KanbanContext(hub.controller.home, "dispatcher", board="attic", can_mutate=True)),
          kb.connect_closing(board="attic") as conn):
        record = dispatch_store.submissions(conn)[0]
        with hub.controller._attempt_lock(record["id"]) as identity:
            dispatch_store.claim(conn, record, task, ttl_seconds=3600, recovery_identity=identity)
    hub.restart()
    answer = await hub.controller.tick()
    assert [(item["board"], item["task_id"]) for item in answer["reclaimed"]] == [("attic", tid)]
    assert hub.card(tid, "attic")["status"] == "blocked" and hub.queue.get(row["queue_id"]).status == "failed"
    assert "reclaimed" not in await hub.controller.tick()


# ── circuit breaker ─────────────────────────────────────────────────────────


async def test_a_card_that_keeps_failing_stops_and_waits_for_the_owner(hub):
    works, hub.controller.runner = hub.controller.runner, _fails
    tid = create(hub.controller, max_retries=2)
    assert (await hub.attempt(tid)).status == "failed" and hub.card(tid)["status"] == "ready"
    assert hub.events(tid, "gave_up") == []
    assert (await hub.attempt(tid)).status == "failed"
    card = hub.card(tid)
    assert (card["status"], card["consecutive_failures"], card["claim_lock"]) == ("blocked", 2, None)
    trip, = hub.events(tid, "gave_up")
    assert (trip["failures"], trip["effective_limit"], trip["limit_source"]) == (2, 2, "task")
    assert await hub.propose() == []
    hub.restart()
    assert await hub.propose() == [] and hub.card(tid)["status"] == "blocked", "a restart does not let it go on"

    shown = await hub.terminal("show", tid)
    assert "stopped after 2 failed attempts (this card's own limit)" in shown["output"]
    assert f"nerva kanban unblock {tid}" in shown["output"]
    assert (await hub.terminal("unblock", tid))["ok"] and hub.card(tid)["consecutive_failures"] == 0
    hub.controller.runner = works
    hub.restart()
    assert (await hub.attempt(tid)).status == "done" and hub.card(tid)["status"] == "done"


async def test_the_owners_limit_holds_against_every_other_card(hub):
    works, hub.controller.runner = hub.controller.runner, _fails
    hub.settings["llm.kanban_failure_limit"] = 1
    hub.settings["llm.kanban_max_workers_per_agent"] = 2
    broken, other = create(hub.controller, title="broken"), create(hub.controller, title="other", assignee="reviewer")
    await hub.attempt(broken)
    trip, = hub.events(broken, "gave_up")
    assert (trip["failures"], trip["effective_limit"], trip["limit_source"]) == (1, 1, "dispatcher")
    hub.controller.runner = works
    hub.restart()
    assert (await hub.attempt(other)).status == "done"             # finishing a card looks at every waiting one
    assert (await hub.terminal("list"))["ok"]                       # and so does a listing
    hub.settings["llm.kanban_failure_limit"] = 5
    assert await hub.propose() == [] and hub.card(broken)["status"] == "blocked", "a card that stopped waits for you"
    board = (await hub.client.get("/api/kanban/board")).json()
    shown = next(card for column in board["columns"] for card in column["tasks"] if card["id"] == broken)
    assert "1 failed attempt (the limit for every card)" in shown["diagnostics"][0]["detail"]
    assert (await hub.post(f"/tasks/{broken}/reassign", {"profile": "reviewer"})).is_success, "another agent may try"
    assert [row["task_id"] for row in await hub.propose()] == [broken]


async def test_a_success_starts_the_count_again(hub):
    works = hub.controller.runner
    tid = create(hub.controller)
    hub.controller.runner = _fails
    await hub.attempt(tid)
    assert hub.card(tid)["consecutive_failures"] == 1
    hub.controller.runner = works
    await hub.attempt(tid)
    assert (hub.card(tid)["status"], hub.card(tid)["consecutive_failures"]) == ("done", 0)
    reopened = await hub.client.patch(f"/api/kanban/tasks/{tid}", json={"status": "ready"})
    assert reopened.is_success, reopened.text
    hub.controller.runner = _fails
    await hub.attempt(tid)
    assert (hub.card(tid)["status"], hub.card(tid)["consecutive_failures"]) == ("ready", 1)


async def test_one_dispatch_can_carry_its_own_limit(hub):
    hub.controller.runner = _fails
    tid = create(hub.controller)
    for bad in ("0", "21", "-1"):
        assert not (await hub.terminal("dispatch", "--failure-limit", bad))["ok"], bad
    assert hub.queue.list() == []
    said = await hub.terminal("dispatch", "--failure-limit", "1", "--json")
    row, = json.loads(said["output"])["queued"]
    hub.restart()                                                   # approved and run later, by another process
    hub.queue.transition(row["queue_id"], TaskStatus.APPROVED, decided_by="owner", decision="approve")
    await hub.orch.autonomy.tick()
    assert hub.events(tid, "gave_up")[0]["effective_limit"] == 1 and hub.card(tid)["status"] == "blocked"


async def test_stopping_the_hub_is_not_a_failure_of_the_card(hub):
    tid = create(hub.controller, max_retries=1)
    async with hub.at_work(tid) as worker:
        pass                                                        # leaving cancels the tick, as a shutdown does
    card = hub.card(tid)
    assert (card["status"], card["consecutive_failures"], card["claim_lock"]) == ("ready", 0, None)
    assert hub.queue.get(worker.qid).status == "failed" and hub.events(tid, "gave_up") == []


@pytest.mark.parametrize("stored, used", [(3, 3), (0, 2), (21, 2), ("x", 2), (True, 2), (None, 2)])
async def test_a_limit_that_makes_no_sense_never_switches_the_breaker_off(hub, stored, used):
    from agents.core import settings_db

    hub.settings["llm.kanban_failure_limit"] = stored
    assert dispatching.failure_limit(hub.orch) == used
    assert (await hub.client.get("/api/kanban/config")).json()["failure_limit"] == used
    refused = settings_db.validate_category("llm", {"kanban_failure_limit": stored})
    assert bool(refused) is (used != stored), refused

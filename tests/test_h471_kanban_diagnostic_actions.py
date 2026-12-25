"""H471 — a stuck card says what is wrong and what to press, and what is pressed is what is done.

The real board, signed queue, worker tick, HTTP routes and terminal verbs; only the model turn is a
stand-in. Each test takes the card into its trouble the way it happens, reads what the page is given,
presses one of its buttons and looks at the board.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import settings_db
from agents.core.autonomy.queue import TaskStatus
from agents.core.kanban import dashboard_api
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.routers import kanban as kanban_routes
from tests.test_h467_kanban_reclaim_breaker import Hub, _fails
from tests.test_hermes_kanban_dispatcher import create, fixture_runtime

pytestmark = pytest.mark.asyncio

PRESS = "/tasks/{}/diagnostic-action"


class Page(Hub):
    """The board's page: what it is given about a card, and its buttons."""

    async def card_view(self, tid, board="default"):
        answer = await self.client.get(f"/api/kanban/tasks/{tid}", params={"board": board})
        assert answer.status_code == 200, answer.text
        return answer.json()["task"]

    async def troubles(self, tid, board="default"):
        return {d["kind"]: d for d in (await self.card_view(tid, board)).get("diagnostics", [])}

    async def press(self, tid, trouble, kind, board="default", **more):
        action = next(a for a in trouble["actions"] if a["kind"] == kind)
        return await self.post(PRESS.format(tid), {
            "diagnostic": trouble["kind"], "action": action["id"], "state": trouble["state"], **more}, board=board)

    def write(self, act, board="default"):
        with (kanban_scope(KanbanContext(self.controller.home, "owner", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            return act(conn)

    def age(self, tid, seconds, board="default"):
        """Everything that happened to the card happened *seconds* earlier."""
        self.rows("UPDATE task_events SET created_at = created_at - ? WHERE task_id = ? RETURNING id", seconds, tid,
                  board=board)


def offered(trouble):
    return {action["kind"]: action for action in trouble["actions"]}


@pytest.fixture
def page(tmp_path, monkeypatch):
    controller, orch, settings, _seen, _calls = fixture_runtime(tmp_path, monkeypatch)
    return Page(controller, orch, settings, monkeypatch)


async def _stopped_by_the_breaker(page):
    page.controller.runner = _fails
    tid = create(page.controller, title="build")
    for _ in range(2):
        await page.attempt(tid)
    assert page.card(tid)["status"] == "blocked"
    return tid


async def test_a_card_that_kept_failing_goes_on_with_one_press_and_the_warning_goes(page):
    tid = await _stopped_by_the_breaker(page)
    trouble = (await page.troubles(tid))["repeated_failures"]
    assert offered(trouble)["unblock"]["enabled"] and offered(trouble)["unblock"]["does"] == "run"
    history = next(a for a in trouble["actions"] if a["kind"] == "cli_hint")
    assert (history["does"], history["tab"]) == ("open", "runs"), "the attempts are on the page, not in a command"

    pressed = await page.press(tid, trouble, "unblock")
    assert pressed.status_code == 200 and pressed.json()["said"], pressed.text
    assert page.card(tid)["status"] == "ready" and page.card(tid)["consecutive_failures"] == 0
    assert "repeated_failures" not in await page.troubles(tid)

    again = await page.press(tid, trouble, "unblock")
    assert again.status_code == 409 and page.card(tid)["status"] == "ready", "the same press from an old page"


async def test_a_press_from_an_old_page_never_lets_go_of_a_newer_block(page):
    tid = await _stopped_by_the_breaker(page)
    seen = (await page.troubles(tid))["repeated_failures"]
    page.write(lambda conn: kb.unblock_task(conn, tid))
    page.write(lambda conn: kb.block_task(conn, tid, reason="wait for the invoice"))
    page.rows("UPDATE tasks SET consecutive_failures = 2 WHERE id = ? RETURNING id", tid)
    for kind, more in (("unblock", {}), ("reassign", {"profile": "reviewer"})):
        stale = await page.press(tid, seen, kind, **more)
        assert stale.status_code == 409 and "Refresh" in stale.json()["detail"], stale.text
    assert (page.card(tid)["status"], page.card(tid)["assignee"]) == ("blocked", "jarvis")


async def test_two_presses_at_once_are_one(page):
    tid = await _stopped_by_the_breaker(page)
    trouble = (await page.troubles(tid))["repeated_failures"]
    answers = await asyncio.gather(*(page.press(tid, trouble, "unblock") for _ in range(4)))
    assert sorted(a.status_code for a in answers) == [200, 409, 409, 409]
    assert len(page.events(tid, "unblocked")) == 1


async def test_a_card_goes_to_another_agent_only_when_one_was_chosen(page):
    tid = await _stopped_by_the_breaker(page)
    trouble = (await page.troubles(tid))["repeated_failures"]
    choice = offered(trouble)["reassign"]
    assert choice["needs"] == "profile" and choice["choices"] == ["reviewer"], "never the agent that has it"
    for profile in ({}, {"profile": ""}, {"profile": "jarvis"}, {"profile": "nobody"}):
        refused = await page.press(tid, trouble, "reassign", **profile)
        assert refused.status_code == 400 and "reviewer" in refused.json()["detail"], refused.text
        assert page.card(tid)["assignee"] == "jarvis"
    moved = await page.press(tid, trouble, "reassign", profile="reviewer")
    assert moved.status_code == 200 and "blocked" in moved.json()["said"], "it says what is left to do"
    assert page.card(tid)["assignee"] == "reviewer" and "repeated_failures" not in await page.troubles(tid)


async def _claims_a_card_that_is_not_there(page, tid, scope):
    with kanban_scope(scope), kb.connect_closing() as conn, pytest.raises(kb.HallucinatedCardsError):
        kb.complete_task(conn, tid, result="done", created_cards=["t_deadbeef"], expected_run_id=scope.run_id)


async def test_the_worker_of_a_running_card_is_stopped_by_the_button_that_says_so(page):
    first, second = create(page.controller, title="one"), create(page.controller, title="two")
    async with page.at_work(first) as worker:
        await _claims_a_card_that_is_not_there(page, first, worker.scope)
        trouble = (await page.troubles(first))["hallucinated_cards"]
        stop = offered(trouble)["reclaim"]
        assert stop["enabled"] and f"#{worker.scope.run_id}" in stop["label"] and "Stop" in stop["label"]
        assert offered(trouble)["comment"] | {"does": "open", "tab": "comments"} == offered(trouble)["comment"]
        pressed = await page.press(first, trouble, "reclaim", reason="made-up cards")
        assert pressed.status_code == 200 and f"#{worker.scope.run_id}" in pressed.json()["said"], pressed.text
        await asyncio.wait_for(worker.tick, 5)
    assert page.card(first)["status"] == "blocked"
    late = await page.press(first, trouble, "reclaim")
    assert late.status_code == 409

    async with page.at_work(second) as worker:
        await _claims_a_card_that_is_not_there(page, second, worker.scope)
        trouble = (await page.troubles(second))["hallucinated_cards"]
        moved = await page.press(second, trouble, "reassign", profile="reviewer")
        assert moved.status_code == 200 and f"#{worker.scope.run_id}" in moved.json()["said"], moved.text
        await asyncio.wait_for(worker.tick, 5)
    assert (page.card(second)["assignee"], page.card(second)["status"]) == ("reviewer", "blocked")


async def test_a_button_that_cannot_work_now_is_off_and_says_why(page):
    now = int(time.time())

    def left_behind(conn):
        tid = kb.create_task(conn, title="old claim", assignee="jarvis")
        with kb.write_txn(conn):
            run_id = kb._claim_and_open_run(conn, tid, "ready", "old:1", now + 1800, now)
        kb._append_event(conn, tid, "completion_blocked_hallucination", {"phantom_cards": ["t_deadbeef"]}, run_id=run_id)
        conn.commit()
        return tid

    tid = page.write(left_behind)
    trouble = (await page.troubles(tid))["hallucinated_cards"]
    for kind in ("reclaim", "reassign"):
        assert offered(trouble)[kind]["enabled"] is False and "30 minutes" in offered(trouble)[kind]["disabled_reason"]
    refused = await page.press(tid, trouble, "reclaim")
    assert refused.status_code == 409 and "30 minutes" in refused.json()["detail"]

    page.orch.agents = {"jarvis": object()}
    page.rows("UPDATE tasks SET claim_expires = 1 WHERE id = ? RETURNING id", tid)
    trouble = (await page.troubles(tid))["hallucinated_cards"]
    assert offered(trouble)["reclaim"]["enabled"]
    assert "no other agent" in offered(trouble)["reassign"]["disabled_reason"]
    page.orch.autonomy_queue = None
    trouble = (await page.troubles(tid))["hallucinated_cards"]
    assert "one of them is off" in offered(trouble)["reclaim"]["disabled_reason"]


async def test_a_ready_card_nobody_started_is_proposed_and_the_button_then_names_the_approval(page):
    tid = create(page.controller, title="waits")
    page.age(tid, 7200)
    trouble = (await page.troubles(tid))["stranded_in_ready"]
    pressed = await page.press(tid, trouble, "cli_hint")
    assert pressed.status_code == 200, pressed.text
    row = page.rows("SELECT * FROM nerva_dispatches WHERE task_id = ?", tid)[0]
    assert page.queue.get(row["queue_id"]).status == "blocked", "proposed, not started: the owner still approves it"
    assert f"item {row['queue_id']}" in pressed.json()["said"]

    trouble = (await page.troubles(tid))["stranded_in_ready"]
    reason = offered(trouble)["cli_hint"]["disabled_reason"]
    assert f"item {row['queue_id']}" in reason and "approval" in reason

    # Given to another agent, the question about the old one is taken back and the card can be proposed again.
    moved = await page.press(tid, trouble, "reassign", profile="reviewer")
    assert moved.status_code == 200, moved.text
    assert page.queue.get(row["queue_id"]).status == "rejected"
    page.age(tid, 7200)
    trouble = (await page.troubles(tid))["stranded_in_ready"]
    assert (await page.press(tid, trouble, "cli_hint")).status_code == 200
    assert [r["profile"] for r in page.rows("SELECT * FROM nerva_dispatches WHERE state = 'queued'")] == ["reviewer"]


async def test_another_agent_takes_back_the_question_about_the_old_one_wherever_it_is_named(page):
    page.settings["llm.kanban_max_workers_per_agent"] = page.settings["llm.kanban_max_workers"] = 4
    cards = [create(page.controller, title=str(n)) for n in range(4)]
    asked = {row["task_id"]: row["queue_id"] for row in await page.propose()}
    one, two, three, same = cards
    assert (await page.client.patch(f"/api/kanban/tasks/{one}", params={"board": "default"},
                                    json={"assignee": "reviewer"})).status_code == 200
    assert (await page.post("/tasks/bulk", {"ids": [two], "assignee": "reviewer"})).json()["results"][0]["ok"]
    assert (await page.terminal("assign", three, "reviewer"))["ok"]
    assert (await page.post(f"/tasks/{same}/reassign", {"profile": "jarvis"})).status_code == 200
    assert [page.queue.get(asked[tid]).status for tid in cards] == ["rejected"] * 3 + ["blocked"]


@pytest.mark.parametrize("why", ["paused", "dispatch off", "unknown agent", "no place"])
async def test_a_ready_card_that_cannot_be_proposed_says_what_stands_in_the_way(page, why):
    tid = create(page.controller, title="waits", assignee="ghost" if why == "unknown agent" else "jarvis")
    page.age(tid, 7200)
    if why == "paused":
        assert (await page.terminal("boards", "pause"))["ok"]
    if why == "dispatch off":
        page.settings["llm.kanban_dispatch"] = False
    if why == "no place":
        page.settings["llm.kanban_max_workers"] = 0
    trouble = (await page.troubles(tid))["stranded_in_ready"]
    action = offered(trouble)["cli_hint"]
    said = {"paused": "paused", "dispatch off": "dispatch", "unknown agent": "ghost", "no place": "place"}[why]
    assert action["enabled"] is False and said in action["disabled_reason"], action
    assert (await page.press(tid, trouble, "cli_hint")).status_code == 409
    assert page.queue.list() == []


async def _waits_for_review(page):
    parent = create(page.controller, title="implementation")
    child = page.write(lambda conn: kb.create_task(conn, title="review it", assignee="reviewer", parents=[parent]))
    page.write(lambda conn: kb.block_task(conn, parent, reason="review-required: please look"))
    trouble = (await page.troubles(parent))["review_dependency_deadlock"]
    return parent, child, trouble


async def test_a_deadlock_is_ended_by_either_of_its_buttons(page):
    parent, child, trouble = await _waits_for_review(page)
    done = next(a for a in trouble["actions"] if a["id"] == "complete")
    unlink = next(a for a in trouble["actions"] if a["id"].startswith("unlink"))
    assert done["does"] == unlink["does"] == "run"
    body = {"diagnostic": trouble["kind"], "state": trouble["state"]}
    pressed = await page.post(PRESS.format(parent), {**body, "action": unlink["id"]})
    assert pressed.status_code == 200, pressed.text
    assert page.card(child)["status"] == "ready" and page.card(parent)["status"] == "blocked"
    assert "review_dependency_deadlock" not in await page.troubles(parent)

    parent, child, trouble = await _waits_for_review(page)
    press = {"diagnostic": trouble["kind"], "state": trouble["state"], "action": "complete"}
    silent = await page.post(PRESS.format(parent), press)
    assert silent.status_code == 400 and page.card(parent)["status"] == "blocked", "it is not done without saying what"
    pressed = await page.post(PRESS.format(parent), {**press, "text": "built and tested"})
    assert pressed.status_code == 200, pressed.text
    assert page.card(parent)["status"] == "done" and page.card(child)["status"] == "ready"


async def test_a_dependency_can_be_cut_under_a_worker_that_then_finishes(page):
    tid, other = create(page.controller, title="runs"), create(page.controller, title="parent", assignee=None)
    async with page.at_work(tid) as worker:
        page.rows("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?) RETURNING parent_id", other, tid)
        trouble = (await page.troubles(tid))["running_with_open_parents"]
        unlink = trouble["actions"][0]
        pressed = await page.post(PRESS.format(tid), {
            "diagnostic": trouble["kind"], "state": trouble["state"], "action": unlink["id"]})
        assert pressed.status_code == 200, pressed.text
        assert await page.troubles(tid) == {}
        with kanban_scope(worker.scope), kb.connect_closing() as conn:
            assert kb.complete_task(conn, tid, result="finished", expected_run_id=worker.scope.run_id)
    assert page.card(tid)["status"] == "done"


async def test_a_summary_that_names_a_missing_card_is_corrected_in_place(page):
    tid = create(page.controller, title="report")
    page.write(lambda conn: kb.complete_task(conn, tid, result="see t_deadbeef", summary="split into t_deadbeef"))
    trouble = (await page.troubles(tid))["prose_phantom_refs"]
    assert [a["kind"] for a in trouble["actions"]] == ["correct"], "a finished card is given to nobody"
    correct = trouble["actions"][0]
    assert correct["needs"] == "text" and correct["current"] == "split into t_deadbeef"
    empty = await page.press(tid, trouble, "correct", text="  ")
    assert empty.status_code == 400
    assert (await page.press(tid, trouble, "correct", text="nothing was split")).status_code == 200
    view = await page.card_view(tid)
    assert view["latest_summary"] == "nothing was split" and "diagnostics" not in view
    assert view["result"] == "see t_deadbeef", "only the text on the page was changed"


async def test_a_corrected_summary_keeps_what_the_page_had_masked(page):
    secret = "sk-proj-" + "a1B2c3D4" * 5
    tid = create(page.controller, title="report")
    page.write(lambda conn: kb.complete_task(conn, tid, result="done", summary=f"key {secret} in t_deadbeef"))
    trouble = (await page.troubles(tid))["prose_phantom_refs"]
    shown = trouble["actions"][0]["current"]
    assert secret not in json.dumps(trouble) and shown.startswith("key ")
    pressed = await page.press(tid, trouble, "correct", text=shown.replace("t_deadbeef", "the archive"))
    assert pressed.status_code == 200, pressed.text
    assert page.write(lambda conn: kb.latest_summary(conn, tid)) == f"key {secret} in the archive"


async def test_a_card_in_triage_is_not_called_stuck_while_a_local_model_can_plan_it(page):
    tid = page.write(lambda conn: kb.create_task(conn, title="idea", triage=True))
    page.orch.llm_router = SimpleNamespace(active_model="small")
    assert await page.troubles(tid) == {}

    page.orch.llm_router = None                                  # this hub has no local model
    trouble = (await page.troubles(tid))["triage_aux_unavailable"]
    text = json.dumps(trouble) + (await page.terminal("diagnostics"))["output"]
    assert "auxiliary." not in text and "kanban specify" not in text, "neither exists here"
    pressed = await page.press(tid, trouble, "to_todo")
    assert pressed.status_code == 200 and page.card(tid)["status"] in {"todo", "ready"}, pressed.text


async def test_a_silent_blocked_card_offers_the_answer_and_the_way_on(page):
    tid = create(page.controller, title="asks")
    page.write(lambda conn: kb.block_task(conn, tid, reason="which account?"))
    page.age(tid, 25 * 3600)
    trouble = (await page.troubles(tid))["stuck_in_blocked"]
    assert offered(trouble)["comment"]["tab"] == "comments"
    assert (await page.press(tid, trouble, "unblock")).status_code == 200 and page.card(tid)["status"] == "ready"
    refused = await page.post(PRESS.format(tid), {"diagnostic": trouble["kind"], "state": trouble["state"], "action": "comment"})
    assert refused.status_code == 409, "it is not stuck any more"


async def test_a_round_trip_of_blocks_is_told_until_the_card_is_done(page):
    tid = create(page.controller, title="loops")
    for kind in ("needs_input", "capability", "needs_input", "capability"):
        page.write(lambda conn, kind=kind: kb.block_task(conn, tid, reason="again", kind=kind))
        page.write(lambda conn: kb.unblock_task(conn, tid))
    trouble = (await page.troubles(tid))["block_unblock_cycling"]
    assert {a.get("tab") for a in trouble["actions"]} >= {"activity"}
    page.write(lambda conn: kb.complete_task(conn, tid, result="fixed"))
    assert await page.troubles(tid) == {}


async def test_every_place_that_shows_a_warning_carries_the_same_buttons(page):
    tid = await _stopped_by_the_breaker(page)
    one = (await page.card_view(tid))["diagnostics"]
    listed = (await page.client.get("/api/kanban/diagnostics", params={"board": "default"})).json()["diagnostics"][0]
    board = (await page.client.get("/api/kanban/board", params={"board": "default"})).json()
    card = next(t for column in board["columns"] for t in column["tasks"] if t["id"] == tid)
    for shown in (listed["diagnostics"], card["diagnostics"]):
        assert [(a["id"], a["enabled"], a["does"]) for a in shown[0]["actions"]] == \
               [(a["id"], a["enabled"], a["does"]) for a in one[0]["actions"]]
        assert shown[0]["state"] == one[0]["state"]


async def test_looking_at_the_warnings_writes_nothing(page):
    tid = await _stopped_by_the_breaker(page)
    waiting = create(page.controller, title="waits", assignee="reviewer")
    page.age(waiting, 7200)
    before = page.write(lambda conn: "\n".join(conn.iterdump()))
    for _ in range(2):
        for path in ("/board", "/diagnostics", f"/tasks/{tid}", f"/tasks/{waiting}"):
            assert (await page.client.get(f"/api/kanban{path}", params={"board": "default"})).status_code == 200
    assert page.write(lambda conn: "\n".join(conn.iterdump())) == before


async def test_only_the_owner_presses(page, monkeypatch):
    tid = await _stopped_by_the_breaker(page)
    trouble = (await page.troubles(tid))["repeated_failures"]
    body = {"diagnostic": trouble["kind"], "action": "unblock", "state": trouble["state"]}
    app = FastAPI()                                             # with the real guard
    app.include_router(kanban_routes.router)
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "x" * 32)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as stranger:
        answer = await stranger.post(f"/api/kanban{PRESS.format(tid)}", json=body)
    assert answer.status_code in {401, 403}
    home = page.controller.home
    for scope in (KanbanContext(home, "owner", can_mutate=False),
                  KanbanContext(home, "jarvis", can_mutate=True, task_id=tid, run_id=1),
                  KanbanContext(home, "owner", can_mutate=True, delegated=True)):
        with kanban_scope(scope), pytest.raises(dashboard_api.HTTPException) as refused:
            await dashboard_api.press_diagnostic_action(tid, dashboard_api.DiagnosticActionBody(**body))
        assert refused.value.status_code == 403
    assert page.card(tid)["status"] == "blocked"


async def test_what_is_not_offered_is_not_done(page):
    tid = await _stopped_by_the_breaker(page)
    trouble = (await page.troubles(tid))["repeated_failures"]
    for action in ("reclaim", "complete", "unlink:a:b", "cli_hint", "", "delete"):
        answer = await page.post(PRESS.format(tid), {"diagnostic": trouble["kind"], "state": trouble["state"], "action": action})
        assert answer.status_code == 409, (action, answer.text)
    history = next(a for a in trouble["actions"] if a["does"] == "open")
    opened = await page.post(PRESS.format(tid), {"diagnostic": trouble["kind"], "state": trouble["state"], "action": history["id"]})
    assert opened.status_code == 400
    assert (await page.post(PRESS.format("t_missing"), {"diagnostic": "x", "state": "x", "action": "x"})).status_code == 404
    assert (await page.post(PRESS.format(tid), {"action": "unblock"})).status_code == 422
    assert page.card(tid)["status"] == "blocked"


async def test_a_press_lands_on_the_board_of_the_card(page):
    with kanban_scope(KanbanContext(page.controller.home, "owner", can_mutate=True)):
        kb.create_board("attic")
    tid = page.write(lambda conn: kb.create_task(conn, title="far", assignee="jarvis"), board="attic")
    page.write(lambda conn: kb.block_task(conn, tid, reason="?"), board="attic")
    page.age(tid, 25 * 3600, board="attic")
    trouble = (await page.troubles(tid, "attic"))["stuck_in_blocked"]
    assert (await page.press(tid, trouble, "unblock", board="attic")).status_code == 200
    assert page.card(tid, "attic")["status"] == "ready"


async def test_the_owner_sets_when_a_card_counts_as_stuck(page):
    blocked, ready = create(page.controller, title="blocked"), create(page.controller, title="ready")
    page.write(lambda conn: kb.block_task(conn, blocked, reason="?"))
    for tid in (blocked, ready):
        page.age(tid, 5 * 3600)
    assert await page.troubles(blocked) == {} and "stranded_in_ready" in await page.troubles(ready)
    page.settings.update({"llm.kanban_diag_blocked_hours": 4, "llm.kanban_diag_ready_minutes": 600})
    assert set(await page.troubles(blocked)) == {"stuck_in_blocked"} and await page.troubles(ready) == {}
    said = (await page.terminal("diagnostics"))["output"]
    assert "stuck_in_blocked" in said and "stranded_in_ready" not in said, "the terminal goes by the same settings"
    page.settings.update({"llm.kanban_diag_blocked_hours": "soon", "llm.kanban_diag_ready_minutes": 0})
    assert await page.troubles(blocked) == {} and "stranded_in_ready" in await page.troubles(ready)

    for key, bad in (("kanban_diag_blocked_hours", 0), ("kanban_diag_ready_minutes", 1.5), ("kanban_diag_block_cycles", 1)):
        assert settings_db.validate_category("llm", {key: bad}), key
    assert not settings_db.validate_category("llm", {"kanban_diag_blocked_hours": 48, "kanban_diag_ready_minutes": 60,
                                                     "kanban_diag_block_cycles": 5})


async def test_the_terminal_names_the_command_for_every_way_out_and_it_works(page):
    tid = await _stopped_by_the_breaker(page)
    said = (await page.terminal("diagnostics", "--task", tid))["output"]
    for command in (f"nerva kanban unblock {tid}", f"nerva kanban reassign {tid} <agent>", f"nerva kanban runs {tid}"):
        assert command in said, said
    assert (await page.terminal("runs", tid))["ok"]
    assert (await page.terminal("unblock", tid))["ok"] and page.card(tid)["status"] == "ready"
    page.age(tid, 7200)
    assert "nerva kanban dispatch" in (await page.terminal("diagnostics"))["output"]
    assert (await page.terminal("dispatch"))["ok"]
    assert [q.status for q in page.queue.list()].count("blocked") == 1, "it waits for the owner's approval"
    with kanban_scope(KanbanContext(page.controller.home, "owner", can_mutate=True)):
        kb.create_board("attic")
    far = page.write(lambda conn: kb.create_task(conn, title="far", assignee="jarvis"), board="attic")
    page.age(far, 7200, board="attic")
    said = (await page.terminal("--board", "attic", "diagnostics"))["output"]
    assert f"nerva kanban --board attic reassign {far} <agent>" in said, "a command that finds the card"
    assert (await page.terminal("--board", "attic", "reassign", far, "reviewer"))["ok"]
    assert page.card(far, "attic")["assignee"] == "reviewer"


async def test_attempts_that_crashed_on_an_imported_board_have_their_buttons_too(page):
    """Nerva's own workers end otherwise; a board brought from Hermes has such attempts in its history."""
    tid = create(page.controller, title="from elsewhere")
    for n in (1, 2):
        page.rows("INSERT INTO task_runs (task_id, profile, status, outcome, error, started_at, ended_at) "
                  "VALUES (?, 'jarvis', 'crashed', 'crashed', 'killed', ?, ?) RETURNING id", tid, n, n)
    trouble = (await page.troubles(tid))["repeated_crashes"]
    assert {(a["does"], a.get("tab")) for a in trouble["actions"]} == {("open", "runs"), ("run", None)}
    assert (await page.press(tid, trouble, "reassign", profile="reviewer")).status_code == 200
    assert page.card(tid)["assignee"] == "reviewer"


async def test_a_start_that_has_to_wait_names_what_it_waits_for(page):
    """One agent takes one card at a time, on all boards together, and a card may wait for its own reasons."""
    first, second = create(page.controller, title="first"), create(page.controller, title="second")
    for tid in (first, second):
        page.age(tid, 7200)

    async def start(tid):
        return offered((await page.troubles(tid))["stranded_in_ready"])["cli_hint"]

    assert (await start(first))["enabled"]
    waits = (await start(second))["disabled_reason"]
    assert "come first" in waits and "works on" not in waits, "nobody is at work here"
    assert (await page.press(first, (await page.troubles(first))["stranded_in_ready"], "cli_hint")).status_code == 200
    waits = (await start(second))["disabled_reason"]
    assert "jarvis" in waits and "approval" in waits and "come first" not in waits

    with kanban_scope(KanbanContext(page.controller.home, "owner", can_mutate=True)):
        kb.create_board("attic")
    far = page.write(lambda conn: kb.create_task(conn, title="far", assignee="jarvis"), board="attic")
    page.age(far, 7200, board="attic")
    elsewhere = offered((await page.troubles(far, "attic"))["stranded_in_ready"])["cli_hint"]
    assert elsewhere["enabled"] is False and "jarvis" in elsewhere["disabled_reason"], "the place is taken on the other board"


async def test_a_card_held_for_its_own_reason_says_so_and_lets_the_next_one_start(page):
    held, following = create(page.controller, title="held"), create(page.controller, title="next")
    page.write(lambda conn: kb.add_comment(conn, held, "owner", "see https://github.com/acme/app/pull/7"))
    for tid in (held, following):
        page.age(tid, 7200)
    page.rows("UPDATE task_comments SET created_at = created_at - 60 WHERE task_id = ? RETURNING id", held)
    trouble = (await page.troubles(held))["stranded_in_ready"]
    action = offered(trouble)["cli_hint"]
    assert action["enabled"] is False and "pull request" in action["disabled_reason"], action
    pressed = await page.press(following, (await page.troubles(following))["stranded_in_ready"], "cli_hint")
    assert pressed.status_code == 200, "the held card does not take its place"
    page.queue.transition(page.queue.list()[0].id, TaskStatus.REJECTED, decided_by="owner", decision="reject")
    # The way out that the reason names works.
    assert (await page.press(held, trouble, "reassign", profile="reviewer")).status_code == 200
    assert held in {row["task_id"] for row in await page.propose()}


async def test_a_start_that_was_not_asked_for_after_all_says_why(page, monkeypatch):
    tid = create(page.controller, title="waits")
    page.age(tid, 7200)
    trouble = (await page.troubles(tid))["stranded_in_ready"]
    other = create(page.controller, title="urgent", priority=9)
    refused = await page.press(tid, trouble, "cli_hint")
    assert refused.status_code == 409 and "come first" in refused.json()["detail"], refused.text
    page.rows("UPDATE tasks SET status = 'blocked' WHERE id = ? RETURNING id", other)
    assert offered((await page.troubles(tid))["stranded_in_ready"])["cli_hint"]["enabled"]
    real = page.controller.request

    async def overtaken(*args, **options):                      # the other card gets the place in between
        page.rows("UPDATE tasks SET status = 'ready' WHERE id = ? RETURNING id", other)
        return await real(*args, **options)

    monkeypatch.setattr(page.controller, "request", overtaken)
    refused = await page.press(tid, trouble, "cli_hint")
    assert refused.status_code == 409 and "jarvis takes 1 at a time" in refused.json()["detail"], refused.text

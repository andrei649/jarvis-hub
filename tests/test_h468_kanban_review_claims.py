"""H468 — review is a state the owner and the agents move a card through. A worker that holds the card
keeps it, unless the owner forces the card to review; that leaves a trace of who did it and why.

The real signed queue, board database, worker tick, board tools, HTTP routes and terminal verbs.
Only the model turn is a stand-in.
"""
from __future__ import annotations

import asyncio
import sqlite3
import threading

import pytest

from agents.core.autonomy.queue import TaskStatus
from agents.core.commands import Principal, build_default_registry
from agents.core.kanban import cli, dispatch_store, schemas
from agents.core.kanban.context import KanbanContext, current_context, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from tests.test_h467_kanban_reclaim_breaker import Hub, _claim_left_behind
from tests.test_hermes_kanban_dispatcher import create, fixture_runtime
from tests.test_hermes_kanban_tools_port import call, server_for


def aio(function):
    return pytest.mark.asyncio(function)


@pytest.fixture
def hub(tmp_path, monkeypatch):
    controller, orch, settings, _seen, _calls = fixture_runtime(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "data_path", lambda *_: controller.home)
    return Hub(controller, orch, settings, monkeypatch)


def handed_in(hub, tid, summary="First draft", **fields):
    """*tid* waits for a review of what jarvis made."""
    with kanban_scope(KanbanContext(hub.controller.home, "jarvis", can_mutate=True)), kb.connect_closing() as conn:
        task = kb.claim_task(conn, tid)
        assert kb.request_review(conn, tid, summary=summary, expected_run_id=task.current_run_id, **fields)


def comments(hub, tid):
    return [(row["author"], row["body"]) for row in
            hub.rows("SELECT author, body FROM task_comments WHERE task_id = ? ORDER BY id", tid)]


def outcomes(hub, tid):
    return [row["outcome"] for row in hub.rows("SELECT outcome FROM task_runs WHERE task_id = ? ORDER BY id", tid)]


async def owner(hub, way, tid, action, reason=None, **fields):
    """The same decision on the page, in the terminal and in the owner's chat: (accepted, what was said)."""
    if way == "page":
        answer = await hub.post(f"/tasks/{tid}/review", {"action": action, "reason": reason, **fields})
        return answer.status_code == 200, answer.json().get("detail") or answer.json()
    verb = {"request_review": ["request-review", tid], "request_changes": ["request-changes", tid, reason],
            "reopen": ["reopen-review", tid]}[action]
    if action != "request_changes" and reason:
        verb += ["--reason", reason]
    verb += [*(["--force"] if fields.get("force") else []),
             *(["--reviewer", fields["reviewer"]] if fields.get("reviewer") else [])]
    if way == "terminal":
        said = await hub.terminal(*verb)
        return said["ok"], said["output"]
    line = "/kanban " + " ".join(f"'{word}'" for word in verb)
    said = await build_default_registry().dispatch(line, orch=hub.orch, principal=Principal(channel="telegram", sender="42", admin=True))
    return "cannot" not in str(said) and "kanban request" not in str(said), str(said)


# ── force ───────────────────────────────────────────────────────────────────


@aio
@pytest.mark.parametrize("way", ["page", "terminal", "chat"])
async def test_a_forced_review_stops_the_live_worker_and_records_who_forced_it_and_why(hub, way):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        ok, said = await owner(hub, way, tid, "request_review")
        assert not ok and "worker is on" in said and "force" in said, said
        assert hub.card(tid)["current_run_id"] == worker.scope.run_id and not worker.tick.done()
        ok, said = await owner(hub, way, tid, "request_review", "I need it \x67hp_abcdefghijklmnopqrstuvwxyz0123456789",
                               force=True, reviewer="reviewer")
        assert ok, said
        assert f"run #{worker.scope.run_id}" in str(said) or said["ended_run_id"] == worker.scope.run_id
        await asyncio.wait_for(worker.tick, 5)
    card = hub.card(tid)
    assert (card["status"], card["assignee"], card["claim_lock"], card["current_run_id"]) == ("review", "reviewer", None, None)
    assert card["consecutive_failures"] == card["block_recurrences"] == 0
    row = hub.queue.get(worker.qid)
    assert row.status == "failed" and "reclaimed" in str(row.result)
    [trace] = hub.events(tid, "review_forced")
    assert trace["by"] == "owner" and trace["run_id"] == worker.scope.run_id and trace["worker"] == "jarvis"
    assert trace["reason"].startswith("I need it")
    assert "abcdefghij" not in str(hub.rows("SELECT payload FROM task_events WHERE task_id = ?", tid))
    assert trace["submission_id"] == worker.scope.session_id.removeprefix("kanban::")
    [asked] = hub.events(tid, "review_requested")
    assert (asked["implementer"], asked["reviewer"]) == ("jarvis", "reviewer")
    assert outcomes(hub, tid) == ["review_requested"]
    # What the stopped worker still tries is not written on the card.
    with kanban_scope(worker.scope):
        late = await call(server_for(hub.controller.home), "kanban_complete", {"summary": "done"})
    assert late["ok"] is False
    with kanban_scope(worker.scope), kb.connect_closing() as conn:
        assert not kb.complete_task(conn, tid, result="late", expected_run_id=worker.scope.run_id)
    assert hub.card(tid) == card


@aio
async def test_a_worker_that_was_not_forced_off_finishes_its_card(hub):
    tid, go_on = create(hub.controller), asyncio.Event()

    async def runner(_orch, *, prompt, agent_id, session_id):
        scope = current_context()
        go_on.scope = scope
        await go_on.wait()
        with kb.connect_closing() as conn:
            assert kb.complete_task(conn, tid, result="made it", expected_run_id=scope.run_id)
        return "made it"

    hub.controller.runner = runner
    attempt = asyncio.create_task(hub.attempt(tid))
    async with asyncio.timeout(5):
        while hub.card(tid)["status"] != "running":
            await asyncio.sleep(0.01)
    run_id = hub.card(tid)["current_run_id"]
    before = hub.card(tid)
    for body, code in (
        ({"action": "request_review"}, 409),
        ({"action": "request_review", "force": True}, 400),                                  # no reason
        ({"action": "request_review", "force": True, "reason": "  "}, 400),
        ({"action": "request_review", "force": True, "reason": "x", "expected_run_id": run_id + 1}, 409),
        ({"action": "request_review", "force": True, "reason": "x" * 501}, 422),
        ({"action": "request_changes", "reason": "x"}, 409), ({"action": "reopen"}, 409), ({"action": "accept"}, 409),
        ({"action": "request_changes", "reason": "x", "force": True}, 400),
        ({"action": "request_review", "force": True, "reason": "x", "by": "somebody"}, 422),
    ):
        answer = await hub.post(f"/tasks/{tid}/review", body)
        assert answer.status_code == code, (body, answer.text)
    assert not (await hub.terminal("request-review", tid, "--force"))["ok"], "a forced move says why"
    assert hub.card(tid) == before and not hub.events(tid, "review_forced")
    go_on.set()
    assert (await asyncio.wait_for(attempt, 5)).status == "done"
    assert hub.card(tid)["status"] == "done"


@aio
async def test_only_the_owner_forces_and_a_worker_nobody_can_see_keeps_its_card(hub):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        guest = Principal(channel="telegram", sender="7", admin=False)
        said = await cli.execute_command(hub.orch, ["request-review", tid, "--force", "--reason", "mine"], guest)
        assert said["reason"] == "owner_required"
        with kanban_scope(worker.scope):
            said = await cli.execute_command(hub.orch, ["request-review", tid, "--force", "--reason", "mine"],
                                             Principal(channel="web", admin=True))
        assert said["reason"] == "worker_scope"
        assert hub.card(tid)["current_run_id"] == worker.scope.run_id
    other, _run = _claim_left_behind(hub, "default", "held elsewhere", expires_in=3000, heartbeat_ago=1)
    answer = await hub.post(f"/tasks/{other}/review", {"action": "request_review", "force": True, "reason": "now"})
    assert answer.status_code == 409 and "minutes" in answer.json()["detail"], answer.text
    assert hub.card(other)["status"] == "running" and not hub.events(other, "review_forced")


@aio
async def test_two_forced_moves_at_once_leave_one_trace(hub):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        body = {"action": "request_review", "force": True, "reason": "now", "expected_run_id": worker.scope.run_id}
        answers = await asyncio.gather(*(hub.post(f"/tasks/{tid}/review", body) for _ in range(3)))
        await asyncio.wait_for(worker.tick, 5)
    assert sorted(answer.status_code for answer in answers)[0] == 200
    assert sum(answer.status_code == 200 for answer in answers) == 1, [a.text for a in answers]
    assert len(hub.events(tid, "review_forced")) == len(hub.events(tid, "review_requested")) == 1


@aio
async def test_a_forced_move_that_the_board_refuses_leaves_the_worker_at_work(hub, monkeypatch):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        before = hub.card(tid)
        real = kb._append_event

        def no_trace(conn, task_id, kind, *args, **kwargs):
            if kind == "review_forced":
                raise ValueError("the disk is full")
            return real(conn, task_id, kind, *args, **kwargs)

        monkeypatch.setattr(kb, "_append_event", no_trace)
        answer = await hub.post(f"/tasks/{tid}/review", {"action": "request_review", "force": True, "reason": "now"})
        monkeypatch.setattr(kb, "_append_event", real)
        assert answer.status_code == 409, answer.text
        await asyncio.sleep(0.05)
        assert not worker.tick.done() and hub.card(tid) == before, "no trace, no move"
        assert not hub.events(tid, "review_requested")


# ── the board itself, below every surface ───────────────────────────────────


def test_the_board_refuses_to_clear_the_claim_of_a_nerva_worker(tmp_path):
    with kanban_scope(KanbanContext(tmp_path, "builder", can_mutate=True)), kb.connect_closing() as conn:
        tid = kb.create_task(conn, title="Card", assignee="builder")
        run = kb.claim_task(conn, tid, claimer="nerva:" + "a" * 32).current_run_id
        for force in (False, True):                          # nobody clears it here, where the worker is not stopped
            ok, why = kb.request_review(conn, tid, summary="mine now", with_reason=True, force=force)
            assert not ok and "live claim" in why
            with pytest.raises(kb.LiveClaimError):
                kb.complete_task(conn, tid, result="mine now", force=force)
        assert not kb.reopen_review_task(conn, tid) and kb.get_task(conn, tid).current_run_id == run
        assert not kb.request_review(conn, tid, summary="stale", expected_run_id=run + 1)
        assert kb.request_review(conn, tid, summary="Built and tried", metadata={"tests": 3}, reviewer="checker",
                                 expected_run_id=run)
        ended = kb.get_run(conn, run)
        assert (ended.outcome, ended.summary, ended.metadata) == ("review_requested", "Built and tried", {"tests": 3})
        review = kb.claim_review_task(conn, tid, claimer="nerva:" + "b" * 32).current_run_id
        for owner_name in (None, "owner"):
            ok, why = kb.request_changes(conn, tid, reason="no", owner=owner_name)
            assert not ok and "reviewer" in why, why
        assert not kb.request_changes(conn, tid, reason="no", expected_run_id=run)[0], "the run that handed it in"
        assert kb.get_task(conn, tid).current_run_id == review
        assert kb.request_changes(conn, tid, reason="Add totals", expected_run_id=review) == (True, "builder")
        task = kb.get_task(conn, tid)
        assert (task.status, task.assignee, task.claim_lock) == ("ready", "builder", None)
        event = next(e for e in kb.list_events(conn, tid) if e.kind == "changes_requested")
        assert event.run_id == review and event.payload == {
            "reason": "Add totals", "implementer": "builder", "reviewer": "checker", "status": "ready"}
        assert [(c.author, c.body) for c in kb.list_comments(conn, tid)] == [("checker", "CHANGES REQUESTED: Add totals")]
        assert "Add totals" in kb.build_worker_context(conn, tid)


@pytest.mark.parametrize("verdict", ["changes", "reopen"])
def test_a_verdict_and_a_reviewer_that_takes_the_card_have_one_winner(tmp_path, verdict):
    with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)), kb.connect_closing() as conn:
        kb.create_task(conn, title="open the board")
    for _round in range(6):
        with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)), kb.connect_closing() as conn:
            tid = kb.create_task(conn, title="Card", assignee="builder")
            assert kb.request_review(conn, tid, summary="here", reviewer="checker")
        start, answers = threading.Barrier(2), {}

        def run(name, change, tid=tid, start=start, answers=answers):
            with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)), kb.connect_closing() as conn:
                start.wait(5)
                answers[name] = change(conn, tid)

        def decide(conn, tid):
            return (kb.request_changes(conn, tid, reason="Add totals", owner="owner")[0] if verdict == "changes"
                    else kb.reopen_review_task(conn, tid, reason="Add totals", author="owner"))

        threads = [threading.Thread(target=run, args=("reviewer", lambda conn, tid: kb.claim_review_task(conn, tid) is not None)),
                   threading.Thread(target=run, args=("owner", decide))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert sorted(answers.values()) == [False, True], answers
        with kanban_scope(KanbanContext(tmp_path, "owner")), kb.connect_closing() as conn:
            task = kb.get_task(conn, tid)
            assert (task.status, task.assignee) == (("running", "checker") if answers["reviewer"] else ("ready", "builder"))
            assert len(kb.list_comments(conn, tid)) == int(answers["owner"])


# ── the owner's verdict ─────────────────────────────────────────────────────


@aio
@pytest.mark.parametrize("way", ["page", "terminal", "chat"])
async def test_the_owner_sends_a_card_back_and_the_implementer_reads_why(hub, way):
    tid = create(hub.controller)
    handed_in(hub, tid, reviewer="reviewer")
    before = hub.card(tid)
    ok, said = await owner(hub, way, tid, "request_changes", "Add the totals")
    assert ok, said
    card = hub.card(tid)
    assert (card["status"], card["assignee"]) == ("ready", "jarvis")
    assert (card["consecutive_failures"], card["block_recurrences"], card["block_kind"]) == (
        before["consecutive_failures"], 0, None), "a review is not a block"
    [event] = hub.events(tid, "changes_requested")
    assert event == {"reason": "Add the totals", "implementer": "jarvis", "reviewer": "reviewer", "status": "ready",
                     "by": "owner"}
    assert comments(hub, tid) == [("owner", "CHANGES REQUESTED: Add the totals")]
    assert outcomes(hub, tid) == ["review_requested", "changes_requested"]
    # The second time it goes to the same reviewer without anybody naming one.
    handed_in(hub, tid, "Second draft")
    assert hub.card(tid)["assignee"] == "reviewer"
    ok, said = await owner(hub, way, tid, "reopen", "Not this one either")
    assert ok, said
    assert hub.card(tid)["assignee"] == "jarvis" and hub.card(tid)["status"] == "ready"
    assert hub.events(tid, "review_reopened") == [
        {"status": "ready", "implementer": "jarvis", "reason": "Not this one either", "by": "owner"}]
    assert comments(hub, tid)[-1] == ("owner", "CHANGES REQUESTED: Not this one either")
    ok, said = await owner(hub, way, tid, "request_changes", "Again")
    assert not ok and "not in review" in str(said), said


@aio
async def test_a_reviewer_at_work_keeps_the_card_and_the_way_out_that_is_named_works(hub):
    tid = create(hub.controller)
    handed_in(hub, tid, reviewer="reviewer")
    async with hub.at_work(tid) as reviewer:
        for argv in (["request-changes", tid, "Add totals"], ["reopen-review", tid, "--reason", "Add totals"]):
            said = await hub.terminal(*argv)
            assert not said["ok"] and f"nerva kanban reclaim {tid}" in said["output"], said
        ok, said = await owner(hub, "page", tid, "request_review", "I do it", force=True)
        assert not ok and "a reviewer is at work" in said, said
        assert hub.card(tid)["current_run_id"] == reviewer.scope.run_id and comments(hub, tid) == []
        assert (await hub.terminal("reclaim", tid))["ok"]
        await asyncio.wait_for(reviewer.tick, 5)
    assert (await hub.terminal("unblock", tid))["ok"]
    assert hub.card(tid)["status"] == "review", "it goes on where it was"
    assert (await hub.terminal("request-changes", tid, "Add totals"))["ok"]
    assert hub.card(tid)["assignee"] == "jarvis"


@aio
async def test_a_verdict_on_an_older_hand_in_is_refused(hub):
    tid = create(hub.controller)
    handed_in(hub, tid)
    seen = hub.rows("SELECT MAX(id) AS id FROM task_events WHERE kind = 'review_requested'")[0]["id"]
    assert (await hub.post(f"/tasks/{tid}/review", {"action": "reopen", "reviewed_event": seen})).status_code == 200
    handed_in(hub, tid, "Another draft")
    for action in ("accept", "request_changes", "reopen"):
        stale = await hub.post(f"/tasks/{tid}/review", {"action": action, "reason": "x", "reviewed_event": seen})
        assert stale.status_code == 409 and "handed in again" in stale.json()["detail"], stale.text
    # The same in the write itself, for a hand-in that arrives after the page's look at the card.
    with kanban_scope(KanbanContext(hub.controller.home, "owner", can_mutate=True)), kb.connect_closing() as conn:
        assert not kb.complete_task(conn, tid, reviewed_event=seen)
        assert not kb.request_changes(conn, tid, reason="x", owner="owner", reviewed_event=seen)[0]
        assert not kb.reopen_review_task(conn, tid, reviewed_event=seen)
    assert hub.card(tid)["status"] == "review"


@aio
async def test_a_question_to_the_owner_that_the_verdict_answers_is_taken_back(hub):
    """The watcher had already asked whether the reviewer may start; the card does not wait for that answer."""
    tid = create(hub.controller)
    handed_in(hub, tid, reviewer="reviewer")
    [asked] = await hub.propose()
    assert (await hub.post(f"/tasks/{tid}/review", {"action": "request_changes", "reason": "Add totals"})).status_code == 200
    assert hub.queue.get(asked["queue_id"]).status == "rejected"
    [again] = await hub.propose()
    assert again["queue_id"] != asked["queue_id"] and hub.queue.get(again["queue_id"]).agent == "jarvis"
    assert [row["queue_id"] for row in await hub.propose()] == [again["queue_id"]], "and it comes to rest"
    # An approval that is still about the card as it is stays.
    assert (await hub.post(f"/tasks/{tid}/review", {"action": "reopen"})).status_code == 409
    assert hub.queue.get(again["queue_id"]).status == "blocked"


def test_a_worker_and_a_reviewer_grade_each_other_through_the_board_tools(tmp_path):
    """No tool can force, and the reviewer's verdict leaves both an event and a comment."""
    for schema in (schemas.KANBAN_REQUEST_REVIEW_SCHEMA, schemas.KANBAN_REQUEST_CHANGES_SCHEMA):
        assert not {"force", "owner", "by"} & set(schema["parameters"]["properties"])
    tools = server_for(tmp_path)
    with kanban_scope(KanbanContext(tmp_path, "jarvis", can_mutate=True)), kb.connect_closing() as conn:
        dispatch_store.initialize(conn)
        tid = kb.create_task(conn, title="Card", assignee="jarvis")
        run = kb.claim_task(conn, tid, claimer="nerva:" + "a" * 32).current_run_id

    async def journey():
        with kanban_scope(KanbanContext(tmp_path, "jarvis", task_id=tid, run_id=run, can_mutate=True)):
            said = await call(tools, "kanban_request_review", {"summary": "made", "metadata": {"tests": 3}})
            assert said["ok"], said
        with kanban_scope(KanbanContext(tmp_path, "jarvis", can_mutate=True)), kb.connect_closing() as conn:
            review = kb.claim_review_task(conn, tid, claimer="nerva:" + "b" * 32).current_run_id
        with kanban_scope(KanbanContext(tmp_path, "jarvis", task_id=tid, run_id=review, can_mutate=True)):
            assert (await call(tools, "kanban_request_changes", {"reason": "Add totals"}))["ok"]

    asyncio.run(journey())
    with kanban_scope(KanbanContext(tmp_path, "jarvis")), kb.connect_closing() as conn:
        assert [c.body for c in kb.list_comments(conn, tid)] == ["CHANGES REQUESTED: Add totals"]
        assert kb.get_run(conn, run).metadata["tests"] == 3
        assert "changes_requested" in {event.kind for event in kb.list_events(conn, tid)}


@aio
async def test_a_refusal_names_the_card_that_is_not_done_yet(hub):
    """Not "it changed at the same moment", which sends the owner in a circle."""
    before, tid = create(hub.controller), create(hub.controller)
    handed_in(hub, tid)
    hub.rows("INSERT INTO task_links (parent_id, child_id) VALUES (?, ?)", before, tid)
    refused = await hub.post(f"/tasks/{tid}/review", {"action": "accept"})
    assert refused.status_code == 409 and refused.json()["detail"] == (
        f"The card did not move: it waits for a card that is not done yet ({before}).")
    assert hub.card(tid)["status"] == "review"


@aio
@pytest.mark.parametrize("way", ["page", "terminal"])
async def test_a_decision_that_was_written_is_not_reported_as_failed(hub, monkeypatch, way):
    """The questions that are left over are tidying up; an approval of one is refused when it is claimed."""
    tid = create(hub.controller)
    handed_in(hub, tid, reviewer="reviewer")
    [asked] = await hub.propose()

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(hub.queue, "transition", locked)
        ok, said = await owner(hub, way, tid, "request_changes", "Add totals")
    assert ok, said
    assert hub.card(tid)["status"] == "ready" and hub.queue.get(asked["queue_id"]).status == "blocked"
    hub.queue.transition(asked["queue_id"], TaskStatus.APPROVED, decided_by="owner", decision="approve")
    await hub.orch.autonomy.tick()
    assert hub.queue.get(asked["queue_id"]).status == "failed" and hub.card(tid)["status"] == "ready"


@aio
async def test_a_board_tool_that_may_not_finish_a_held_card_names_a_way_that_works(hub):
    tid = create(hub.controller)
    async with hub.at_work(tid) as worker:
        with kanban_scope(KanbanContext(hub.controller.home, "jarvis", can_mutate=True)):
            said = await call(server_for(hub.controller.home), "kanban_complete", {"task_id": tid, "summary": "done"})
        assert said["ok"] is False and hub.card(tid)["current_run_id"] == worker.scope.run_id
        assert f"nerva kanban reclaim {tid}" in str(said) and "--force" not in str(said), said
        assert (await hub.terminal("reclaim", tid))["ok"]
        await asyncio.wait_for(worker.tick, 5)
    assert (await hub.terminal("complete", tid, "--summary", "done"))["ok"]


@aio
async def test_without_a_named_reviewer_the_agent_of_the_card_is_proposed(hub):
    """What the page and the guide say about a card that names nobody."""
    tid = create(hub.controller)
    assert (await hub.post(f"/tasks/{tid}/review", {"action": "request_review", "summary": "Look"})).status_code == 200
    [asked] = await hub.propose()
    row = hub.queue.get(asked["queue_id"])
    assert (row.agent, row.status) == ("jarvis", "blocked"), "and only after the owner approves it"

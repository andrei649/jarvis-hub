"""H194: what a turn did is read in the order it happened, and a message can be edited or its
answer made again without losing the first one.

One booted hub and a loopback model server that thinks, reads a file and asks to write one. The
turns go through ``POST /chat/stream`` and ``POST /chat`` as the desktop, the terminal and an API
client send them, and are read back through ``GET /sessions/{id}/view``.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from agents.core import settings_db, turn_events
from agents.core.memory.manager import MemoryManager
from agents.core.turn_approvals import child_approvals
from tests.test_h066_chat_edit_permission import OWNER, USER, WEB_OWNER, _call, booted, hub  # noqa: F401

FIRST, SECOND, LAST = "I should look at the note first.", "It is old, so I will write a new one.", "Nothing is left to do."


def _read(hub, name="note.txt"):  # noqa: F811
    return {"tool_calls": [{"index": 0, "id": f"call-{name}", "type": "function", "function": {
        "name": "file_read", "arguments": json.dumps({"path": str(hub.folder / name)})}}]}


def stream(hub, text, session, headers=OWNER, **more):  # noqa: F811
    answer = hub.client.post("/chat/stream", headers=headers,
                             json={"message": text, "turn_events": True,
                                   **({"session_id": session} if session else {}), **more})
    assert answer.status_code == 200, answer.text
    return [json.loads(line[6:]) for line in answer.text.splitlines() if line.startswith("data: ")]


def told(frames):
    """The rows a page holds when the reply ends: each row as it was last said, by its number."""
    rows = {}
    for frame in frames:
        if frame["type"] == "turn_event":
            rows[frame["event"]["seq"]] = frame["event"]
    return [rows[seq] for seq in sorted(rows)]


def view(hub, session, headers=OWNER):  # noqa: F811
    answer = hub.client.get(f"/sessions/{session}/view", headers=headers)
    assert answer.status_code == 200, answer.text
    return answer.json()["turns"]


def short(rows):
    return [(row["kind"], row.get("tool") or row.get("text") or row["task_id"], row.get("state")) for row in rows]


def after_a_restart(hub, monkeypatch):  # noqa: F811
    """The hub holds no conversation in memory: what it shows next it reads from its files."""
    memory = MemoryManager()
    memory.set_checkpoint_manager(hub.orch.checkpoints)
    monkeypatch.setattr(hub.orch, "memory", memory)


@pytest.fixture
def worked(hub, request):  # noqa: F811
    """A chat with one turn that thought, read a file, thought again and asked to write one."""
    session = hub.new_chat("h194-" + str(abs(hash(request.node.name))))
    (hub.folder / "note.txt").write_text("the old words", encoding="utf-8")
    hub.model.script[:] = [{**_read(hub), "reasoning_content": FIRST},
                           {**_call(hub, "new.txt", "new words"), "reasoning_content": SECOND}]
    hub.model.requests.clear()
    frames = stream(hub, "bring the note up to date", session)
    assert hub.model.script == []
    return hub, session, frames


def test_tool_thought_and_approval_come_back_in_the_order_they_happened(worked, monkeypatch):
    hub, session, frames = worked  # noqa: F811
    end = frames[-1]
    (task,) = end["pending_approvals"]
    expected = [("thought", FIRST, None), ("tool", "file_read", "done"),
                ("thought", SECOND, None), ("tool", "file_write", "waiting"), ("approval", task, None)]
    assert short(told(frames)) == expected
    # The page was told of the first thought before the tool it led to, and of that before the approval.
    assert [f["event"]["kind"] for f in frames if f["type"] == "turn_event"][:2] == ["thought", "tool"]

    after_a_restart(hub, monkeypatch)
    asked, reply = view(hub, session)[-2:]
    assert "events" not in asked and asked["exchange"] == reply["exchange"] == end["exchange"]
    assert short(reply["events"]) == expected
    card = reply["events"][-1]
    assert (card["status"], card["action"], card["reversible"]) == ("blocked", "toolrpc.file_write", False)
    assert card["title"] == "Tool 'file_write' via RPC"

    # The same place in the transcript says what became of it once it is decided.
    assert hub.client.post(f"/autonomy/tasks/{task}/decision", headers=OWNER,
                           json={"action": "reject"}).status_code == 200
    assert view(hub, session)[-1]["events"][-1]["status"] == "rejected"
    one = hub.client.get(f"/sessions/{session}/turns/{end['exchange']}/events", headers=OWNER)
    assert one.json()["events"] == view(hub, session)[-1]["events"]


def test_a_thought_never_enters_the_reply_the_conversation_or_the_next_question(worked):
    hub, session, frames = worked  # noqa: F811
    said = "".join(f.get("text", "") for f in frames if f["type"] in ("token", "end"))
    assert FIRST not in said and SECOND not in said
    history = hub.client.portal.call(hub.orch.memory.get_history, session)
    assert FIRST not in json.dumps(history) and "events" not in history[-1]
    hub.model.requests.clear()
    stream(hub, "and then?", session)
    assert FIRST not in json.dumps(hub.model.requests) and SECOND not in json.dumps(hub.model.requests)
    found = hub.client.post("/sessions/find", headers=OWNER, json={"query": "look at the note first"})
    assert FIRST not in found.text


def test_no_argument_and_no_result_of_a_tool_is_in_the_record(worked):
    hub, session, frames = worked  # noqa: F811
    for text in (json.dumps(told(frames)), json.dumps(view(hub, session)[-1]["events"])):
        assert "the old words" not in text and "new words" not in text and str(hub.folder) not in text


@pytest.fixture
def doors(hub, monkeypatch):  # noqa: F811
    """The real doors: a guest's message goes to the guests' own conversation."""
    from agents import web
    from agents.core.routers import _deps

    for guard in (web._user_guard, _deps.user_guard, web._admin_guard, _deps.admin_guard):
        if guard in web.app.dependency_overrides:
            monkeypatch.delitem(web.app.dependency_overrides, guard)
    return hub


def test_a_guest_is_shown_no_thought_and_no_approval(doors):
    hub = doors  # noqa: F811
    hub.model.script[:] = [{"content": "hello", "reasoning_content": "PRIVATE to the owner"}]
    answer = hub.client.post("/chat/stream", headers=USER, json={"message": "hi", "turn_events": True})
    session = json.loads(answer.text.splitlines()[-2][6:])["session_id"]
    assert answer.status_code == 200 and "turn_event" not in answer.text and "PRIVATE" not in answer.text
    guest = hub.client.get(f"/sessions/{session}/view", headers=USER)
    assert guest.status_code == 200 and "PRIVATE" not in guest.text and '"events"' not in guest.text
    mark = guest.json()["turns"][-1]["exchange"]
    assert hub.client.get(f"/sessions/{session}/turns/{mark}/events", headers=USER).status_code in (401, 403)
    assert [row["text"] for row in view(hub, session)[-1]["events"]] == ["PRIVATE to the owner"]


@pytest.mark.parametrize("path", ["/chat", "/chat/stream"])
def test_a_client_that_asks_for_nothing_gets_the_old_frames_and_the_turn_is_still_kept(hub, path):  # noqa: F811
    session = hub.new_chat("h194-quiet" + path.replace("/", "-"))
    hub.model.script[:] = [{**_read(hub), "reasoning_content": FIRST}, {"content": "read", "reasoning_content": LAST}]
    answer = hub.client.post(path, headers=OWNER, json={"message": "read it", "session_id": session})
    assert "turn_event" not in answer.text and FIRST not in answer.text
    assert short(view(hub, session)[-1]["events"]) == [
        ("thought", FIRST, None), ("tool", "file_read", "failed"), ("thought", LAST, None)]


def test_the_owner_can_keep_thoughts_out_of_the_record_and_still_see_them_live(hub):  # noqa: F811
    session = hub.new_chat("h194-unkept")
    settings_db.put_category("channels", {"keep_model_thinking": False})
    hub.orch.load_runtime_settings()
    try:
        hub.model.script[:] = [{**_read(hub), "reasoning_content": FIRST}, {"content": "done"}]
        assert short(told(stream(hub, "read it", session)))[0] == ("thought", FIRST, None)
        assert short(view(hub, session)[-1]["events"]) == [("tool", "file_read", "failed")]
    finally:
        settings_db.put_category("channels", {"keep_model_thinking": True})
        hub.orch.load_runtime_settings()


def test_a_credential_in_a_thought_is_masked_live_and_on_disk(hub):  # noqa: F811
    session, key = hub.new_chat("h194-key"), "sk-" + "A1b2" * 11
    hub.model.script[:] = [{"content": "ok", "reasoning_content": f"The key is {key}, use it."}]
    frames = stream(hub, "go", session)
    assert key not in json.dumps(frames) and "The key is" in told(frames)[0]["text"]
    with sqlite3.connect(hub.orch.checkpoints.db_path) as db:
        kept = "".join(row[0] for row in db.execute("SELECT events FROM session_turn_events"))
    assert key not in kept and "The key is" in kept


def kept(hub, session):  # noqa: F811
    with hub.orch.checkpoints._lock:
        return [row[0] for row in hub.orch.checkpoints._conn.execute(
            "SELECT events FROM session_turn_events WHERE session_id=?", (session,))]


def test_clearing_or_deleting_a_chat_erases_its_events_and_restoring_it_brings_them_back(worked):
    hub, session, _frames = worked  # noqa: F811
    before = kept(hub, session)
    assert len(before) == 1
    hub.client.portal.call(hub.orch.new_session, "h194-elsewhere")      # the one in use is never deleted
    gone = hub.client.delete(f"/sessions/{session}?confirm=DELETE", headers=OWNER)
    assert gone.status_code == 200 and kept(hub, session) == [], gone.text
    (one,) = hub.client.get("/sessions/deleted", headers=OWNER).json()["sets"][:1]
    back = hub.client.post(f"/sessions/deleted/{one['set_id']}/restore", headers=OWNER)
    assert back.status_code == 200 and kept(hub, session) == before, back.text
    hub.client.portal.call(hub.orch.memory.clear, session)
    assert kept(hub, session) == []


def test_a_turn_that_broke_off_keeps_its_steps_under_the_question(hub, monkeypatch):  # noqa: F811
    session = hub.new_chat("h194-broken")

    async def breaks(*_args, **_kwargs):
        raise RuntimeError("the reply could not be put together")

    monkeypatch.setattr(hub.orch, "_complete_llm_turn", breaks)
    hub.model.script[:] = [{**_read(hub), "reasoning_content": FIRST}, {"content": "read"}]
    stream(hub, "read it", session)
    question = view(hub, session)[-1]
    assert (question["role"], question["content"]) == ("user", "read it")
    assert short(question["events"]) == [("thought", FIRST, None), ("tool", "file_read", "failed")]


def test_a_turn_over_bank_figures_keeps_its_steps_and_none_of_its_thinking(hub, monkeypatch):  # noqa: F811
    from agents.core.llm import local_turn

    session = hub.new_chat("h194-figures")
    monkeypatch.setattr(local_turn, "held", lambda: True)
    hub.model.script[:] = [{**_read(hub), "reasoning_content": "The balance is 4,200."}, {"content": "done"}]
    stream(hub, "what is in the account?", session)
    assert "4,200" not in "".join(kept(hub, session))
    assert short(view(hub, session)[-2]["events"]) == [("tool", "file_read", "failed")]


def test_every_way_the_page_opens_a_chat_brings_its_events(worked, monkeypatch):
    hub, session, _frames = worked  # noqa: F811
    monkeypatch.setattr(hub.orch, "_session_id_default", session)
    expected = view(hub, session)[-1]["events"]
    assert hub.client.get("/memory", headers=OWNER).json()["turns"][-1]["events"] == expected
    resumed = hub.client.post("/sessions/resume", headers=OWNER, json={"session_id": session})
    assert resumed.json()["turns"][-1]["events"] == expected
    # A reviewed copy (Sessions, "Continue from here") takes them along too.
    review = hub.client.get(f"/sessions/{session}/branch", headers=OWNER).json()
    copy = hub.client.post(f"/sessions/{session}/branch", headers=OWNER, json={
        "revision": review["revision"], "through_turn": review["turns"][-1]["turn"], "project_id": None,
        "request_id": "00000000-0000-4000-8000-000000000194"})
    assert copy.status_code == 201, copy.text
    assert view(hub, copy.json()["session_id"])[-1]["events"] == expected


def test_a_copy_lets_go_of_its_oldest_steps_first(hub, monkeypatch):  # noqa: F811
    session = hub.new_chat("h194-oldest")
    for number in range(8):
        hub.model.script[:] = [{"content": "ok", "reasoning_content": f"thought {number}"}]
        stream(hub, f"question {number}", session)
    copy = hub.client.post("/chat", headers=OWNER, json={"message": "/branch", "session_id": session}).json()["session_id"]
    assert len(kept(hub, copy)) == 8
    monkeypatch.setattr(turn_events, "MAX_TURNS", 8)
    hub.model.script[:] = [{"content": "ok", "reasoning_content": "thought 8"}]
    stream(hub, "question 8", copy)
    left = "".join(kept(hub, copy))
    assert [number for number in range(9) if f"thought {number}" in left] == list(range(1, 9))


def test_a_long_turn_is_cut_and_says_so():
    log = turn_events.TurnLog()
    for number in range(turn_events.MAX_ROWS + 5):
        log.tool({"event": "tool_started", "tool": "echo", "call_id": f"c{number}", "status": "running"})
    log.thought("x" * (turn_events.MAX_THOUGHTS + 10))
    assert len(log.rows) == turn_events.MAX_ROWS and log.left_out == 6
    log = turn_events.TurnLog()
    log.thought("x" * (turn_events.MAX_THOUGHTS + 10))
    log.thought("another")
    assert len(log.rows[0]["text"]) == turn_events.MAX_THOUGHTS and log.rows[0]["cut"] is True
    assert log.rows[1] == {**log.rows[1], "text": "", "cut": True}


def test_a_call_id_used_again_is_another_row_and_a_late_beat_changes_nothing():
    log = turn_events.TurnLog()
    for event, status in (("tool_started", "running"), ("tool_result", "ok"), ("tool_heartbeat", "running"),
                          ("tool_requested", "requested"), ("tool_failed", "tool_error")):
        log.tool({"event": event, "tool": "echo", "call_id": "same", "status": status})
    assert [(row["seq"], row["state"]) for row in log.rows] == [(1, "done"), (2, "failed")]


def test_what_a_sub_agent_did_is_marked_and_its_thoughts_stay_its_own():
    log = turn_events.TurnLog()
    with child_approvals([]):
        log.tool({"event": "tool_started", "tool": "echo", "call_id": "c", "status": "running"})
        log.thought("the child's plan")
    assert [(row["kind"], row.get("sub_agent")) for row in log.rows] == [("tool", True)]


def test_a_listener_that_fails_does_not_end_the_turn():
    def broken(_row):
        raise RuntimeError("the page is gone")

    with turn_events.listening(broken):
        turn_events.note_approval(7)
        turn_events.note_thought("still kept")
        assert [row["kind"] for row in turn_events._log.get().rows] == ["approval", "thought"]


# ── edit a message, make an answer again ─────────────────────────────────────────────────────


def three(hub, name):  # noqa: F811
    """A chat with three answered questions, and the mark of each."""
    session = name
    hub.client.portal.call(hub.orch.new_session, session)
    for number in ("one", "two", "three"):
        hub.model.script[:] = [{"content": f"answer {number}"}]
        stream(hub, f"question {number}", session)
    marks = [turn["exchange"] for turn in view(hub, session) if turn["role"] == "user"]
    assert len(set(marks)) == 3
    return session, marks


def said(turns):
    return [turn["content"] for turn in turns]


def revise(hub, session, mark, headers=OWNER, **body):  # noqa: F811
    return hub.client.post(f"/sessions/{session}/revise", headers=headers, json={"exchange": mark, **body})


@pytest.mark.parametrize("at", [0, 1, 2])
def test_an_edited_message_goes_on_in_a_copy_and_the_original_is_as_it_was(hub, at):  # noqa: F811
    session, marks = three(hub, f"h194-edit-{at}")
    before = view(hub, session)
    answer = revise(hub, session, marks[at], text="question, put better")
    assert answer.status_code == 201, answer.text
    copy = answer.json()
    assert copy["text"] == "question, put better" and copy["session_id"] != session
    assert said(view(hub, copy["session_id"])) == said(before)[:2 * at]
    hub.model.script[:] = [{"content": "a better answer"}]
    end = stream(hub, copy["text"], copy["session_id"], expected_session_instance=copy["session_instance"])[-1]
    assert (end["text"], end["session_id"]) == ("a better answer", copy["session_id"])
    assert said(view(hub, copy["session_id"])) == [*said(before)[:2 * at], "question, put better", "a better answer"]
    assert view(hub, session) == before


def test_an_answer_is_made_again_from_the_stored_question_and_earlier_events_go_along(worked):
    hub, session, _ = worked  # noqa: F811
    hub.model.script[:] = [{"content": "a first answer"}]
    stream(hub, "what now?", session)
    before = view(hub, session)
    answer = revise(hub, session, before[-1]["exchange"])
    assert answer.status_code == 201 and answer.json()["text"] == "what now?"
    copy = view(hub, answer.json()["session_id"])
    assert said(copy) == said(before)[:-2]
    assert short(copy[-1]["events"]) == short(before[-3]["events"]) and copy[-1]["events"][-1]["status"] == "blocked"
    assert view(hub, session) == before


def test_a_chat_that_stop_paused_goes_on_with_the_revised_message(hub):  # noqa: F811
    from agents.core import held_input

    session, marks = three(hub, "h194-paused")
    scope = held_input.scope_for(WEB_OWNER)
    held_input.pause(hub.orch, session, scope, surface="web")
    assert held_input.paused(hub.orch, session, scope)
    copy = revise(hub, session, marks[2]).json()
    hub.model.script[:] = [{"content": "said again"}]
    assert stream(hub, copy["text"], copy["session_id"])[-1]["text"] == "said again"


def test_what_cannot_be_revised_is_refused_and_nothing_is_made(doors):
    hub = doors  # noqa: F811
    session, marks = three(hub, "h194-refused")
    count = lambda: hub.orch.checkpoints._conn.execute("SELECT count(*) FROM sessions").fetchone()[0]  # noqa: E731
    sessions = count()
    assert revise(hub, session, marks[0], headers=USER).status_code in (401, 403)
    assert revise(hub, session, "0" * 16).json()["error"] == "message_not_found"
    assert revise(hub, session, "nothex").status_code == 422
    assert revise(hub, session, marks[0], text="  ").status_code == 422
    assert revise(hub, session, marks[0], text="/new").json()["error"] == "command"
    assert revise(hub, session, marks[0], expected_session_instance="other").json()["error"] == "session_replaced"
    assert revise(hub, "h194-none", marks[0]).status_code == 404
    # A question somebody else wrote is not sent again as the owner's.
    assert count() == sessions
    hub.model.script[:] = [{"content": "hello"}]
    end = stream(hub, "a guest asks", None, headers=USER)[-1]
    sessions = count()
    refused = revise(hub, end["session_id"], end["exchange"])
    assert refused.status_code == 409 and "not one you sent" in refused.json()["detail"], refused.text
    assert count() == sessions

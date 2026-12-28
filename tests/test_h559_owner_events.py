"""H559 — an MCP client follows the owner's approvals and conversations, and may lose its connection.

* cursors: a client that comes back reads every event once, in order, or is told that some are gone;
* waiting: a waiting call is answered when something happens, ends in time and holds nobody up;
* answers: the same answer sent again, for whatever reason, decides nothing a second time.

The hub is the real app over its HTTP MCP route; a restart is in ``test_h558_client_scopes.py``.
"""

import asyncio
import json
import shutil
import sqlite3
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))
sys.path.insert(0, str(repo_root / "agents"))

from agents.core.autonomy.queue import TaskQueue, TaskStatus  # noqa: E402

ADMIN, USER = "h559-admin", "h559-user"
OWNER_H, USER_H = {"X-Admin-Token": ADMIN}, {"X-User-Token": USER}


@pytest.fixture(scope="module")
def hub():
    import agents.web as web

    mp = pytest.MonkeyPatch()
    mp.setattr(web, "ADMIN_TOKEN", ADMIN)
    mp.setattr(web, "USER_TOKEN", USER)
    mp.setenv("JARVIS_MCP_ROUTE_TOOLS", "1")
    mp.setenv("JARVIS_MCP_MUTATING_TOOLS", "1")
    with TestClient(web.app) as client:
        settings, original = {"mcp.server_enabled": True, "mcp.oauth_required": False}, web.orch.get_setting
        mp.setattr(web.orch, "get_setting", lambda key, default=None: settings.get(key, original(key, default)))
        client.mcp = settings
        yield client, web
    mp.undo()


@pytest.fixture(autouse=True)
def fresh_quota(monkeypatch):
    from agents.core.mcp import write_quota

    monkeypatch.setattr(write_quota, "_SHARED", {})


def rpc(client, name, arguments=None, headers=OWNER_H):
    return client.post("/api/mcp/server/rpc", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments or {}}})


def call(client, name, arguments=None, headers=OWNER_H, *, refused=False):
    reply = rpc(client, name, arguments, headers)
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    text = result["content"][0]["text"]
    assert result["isError"] is refused, text
    return text if refused else json.loads(text)


def cursor_of(client):
    return call(client, "events_poll")["cursor"]


def new_card(client, kind="delete_file"):
    task = client.post("/autonomy/tasks", headers=OWNER_H,
                       json={"agent": "jarvis", "kind": kind, "title": "h559 the secret plan"}).json()["task"]
    assert task["status"] == "blocked", task
    return task["id"]


def say(client, web, sid, text="the secret words"):
    if web.orch.checkpoints.session_row(sid) is None:
        web.orch.checkpoints.create_session_record(sid, "jarvis")
    web.orch.memory_proposals.admit(sid)
    client.portal.call(web.orch.memory.add_turn, sid, "user", text)


def short(events):
    return [(e["event"], e.get("card_id") or e["session_id"], e.get("status")) for e in events]


# ── cursors ──────────────────────────────────────────────────────────────────

def test_a_client_that_comes_back_reads_every_event_once_and_in_order(hub):
    client, web = hub
    start = call(client, "events_poll")
    assert start["events"] == [] and start["reset"] is False
    # All of this happens while the client is away, and is answered by somebody else.
    first, second = new_card(client), new_card(client)
    assert client.post(f"/autonomy/tasks/{first}/decision", headers=OWNER_H, json={"action": "reject"}).status_code == 200
    say(client, web, "h559_mine")
    client.post(f"/autonomy/tasks/{second}/decision", headers=OWNER_H, json={"action": "defer"})
    expected = [("approval.queued", first, "blocked"), ("approval.queued", second, "blocked"),
                ("approval.resolved", first, "rejected"), ("conversation.updated", "h559_mine", None),
                ("approval.postponed", second, "deferred")]

    seen, cursor, more = [], start["cursor"], True
    while more:                               # in pages of two, each from the cursor before
        page = call(client, "events_poll", {"cursor": cursor, "limit": 2})
        assert len(page["events"]) <= 2
        seen, cursor, more = seen + page["events"], page["cursor"], page["more"]
    assert short(seen) == expected
    assert len({e["id"] for e in seen}) == len(seen)
    assert call(client, "events_poll", {"cursor": cursor})["events"] == []
    # The reply was lost: the same cursor gives the same events, by the same ids.
    assert call(client, "events_poll", {"cursor": start["cursor"]})["events"] == seen
    # Numbers, states and times; not what a card or a message says.
    assert "secret" not in json.dumps(seen)


def test_events_tell_of_nobody_elses_conversation_and_of_no_task_that_never_waited(hub):
    client, web = hub
    cursor = cursor_of(client)
    say(client, web, "ch_telegram_dm_h559guest")
    task = client.post("/autonomy/tasks", headers=OWNER_H,
                       json={"agent": "jarvis", "kind": "summarize", "title": "x"}).json()["task"]
    assert task["status"] == "approved", task      # the policy let it through at once
    page = call(client, "events_poll", {"cursor": cursor})
    assert page["events"] == [] and page["more"] is False
    for name in ("events_poll", "events_wait"):
        said = call(client, name, {"cursor": cursor}, USER_H, refused=True)
        assert "owner" in said and "mcp:events" in said      # both ways in are named


@pytest.mark.parametrize("cursor", ["", "x", 7, "1.1.zz.0.-", "1.1.-.0.-' OR 1=1", "2.0.-.0.-", "9" * 5000])
def test_what_is_no_cursor_is_refused_and_not_taken_for_the_beginning(hub, cursor):
    client, _ = hub
    for name in ("events_poll", "events_wait"):
        assert "not a cursor" in call(client, name, {"cursor": cursor}, refused=True)


@pytest.fixture
def queue(tmp_path):
    made = TaskQueue(str(tmp_path / "autonomy.db")).initialize()
    yield made
    made.close()


def _page(queue, cursor, limit=50):
    from agents.core import owner_events

    talks = sqlite3.connect(":memory:")
    talks.execute("CREATE TABLE sessions (id TEXT, turn_count INTEGER)")
    owner_events.initialize_conversations(talks)
    try:
        return owner_events.read_page(queue.read_card_events, lambda work: work(talks), cursor, limit,
                                      owners=lambda _sid: True)
    finally:
        talks.close()


def _wait_for_owner(queue):
    task = queue.enqueue("jarvis", "delete_file", "t")
    queue.transition(task, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
    return task


def test_a_cursor_from_before_a_restored_backup_is_refused_when_the_numbers_have_run_again(queue, tmp_path):
    _wait_for_owner(queue)
    with closing(sqlite3.connect(queue.db_path)) as copy:
        copy.execute("VACUUM INTO ?", (str(tmp_path / "backup.db"),))
    _wait_for_owner(queue)
    cursor = _page(queue, None).cursor                 # the client is ahead of the backup
    queue.close()
    for suffix in ("-wal", "-shm"):
        Path(queue.db_path + suffix).unlink(missing_ok=True)
    shutil.copy(tmp_path / "backup.db", queue.db_path)
    queue.initialize()
    assert _page(queue, cursor).reset is True          # its number does not exist yet
    missed = [_wait_for_owner(queue) for _ in range(3)]
    page = _page(queue, cursor)                        # its number exists, over another event
    assert page.reset is True and page.events == ()
    # From the cursor that came with the reset nothing is lost any more.
    last = _wait_for_owner(queue)
    assert short(_page(queue, page.cursor).events) == [("approval.queued", last, "blocked")] and last not in missed


@pytest.mark.parametrize("cursor_at_nothing", [True, False])
def test_an_erased_hub_says_so_to_an_old_cursor(queue, cursor_at_nothing):
    from agents.core.data_purge import _purge_db

    start = _page(queue, None).cursor
    _wait_for_owner(queue)
    cursor = start if cursor_at_nothing else _page(queue, None).cursor
    assert _page(queue, start).reset is False
    _purge_db(Path(queue.db_path))
    assert _page(queue, cursor).reset is True
    fresh = _page(queue, None).cursor
    after = _wait_for_owner(queue)
    assert short(_page(queue, fresh).events) == [("approval.queued", after, "blocked")]


def test_a_client_that_stays_away_too_long_is_told_and_the_log_stays_small(tmp_path, monkeypatch):
    from agents.core import owner_events

    monkeypatch.setattr(owner_events, "KEEP", 6)
    queue = TaskQueue(str(tmp_path / "small.db")).initialize()
    try:
        cursor = _page(queue, None).cursor
        cards = [_wait_for_owner(queue) for _ in range(3)]            # two rows each: all six are kept
        assert [e["card_id"] for e in _page(queue, cursor).events] == cards
        _wait_for_owner(queue)
        assert _page(queue, cursor).reset is True
        for _ in range(20):
            _wait_for_owner(queue)
        assert queue.read_card_events(
            lambda c: c.execute("SELECT COUNT(*) FROM owner_card_events").fetchone()[0]) == 6
    finally:
        queue.close()


def test_a_proposal_that_nobody_decides_on_is_announced_once_it_really_waits(queue, monkeypatch):
    from agents.core import owner_events

    monkeypatch.setattr(owner_events, "SETTLE_S", 0.3)
    cursor = _page(queue, None).cursor
    proposal = queue.enqueue("jarvis", "delete_file", "t")
    other = _wait_for_owner(queue)
    held = _page(queue, cursor)
    assert held.events == () and held.cursor == cursor     # not passed over either
    time.sleep(0.35)
    assert short(_page(queue, cursor).events) == [("approval.queued", proposal, "proposed"),
                                                  ("approval.queued", other, "blocked")]


def test_a_proposal_that_waited_and_was_answered_while_the_client_was_away_is_still_announced(queue, monkeypatch):
    from agents.core import owner_events

    monkeypatch.setattr(owner_events, "SETTLE_S", 0.5)
    cursor = _page(queue, None).cursor
    waited = queue.enqueue("jarvis", "delete_file", "t")
    time.sleep(0.55)
    seen = _page(queue, cursor).events
    queue.transition(waited, TaskStatus.REJECTED, decided_by="policy", decision="lapsed")
    quick = queue.enqueue("jarvis", "delete_file", "t")
    queue.transition(quick, TaskStatus.REJECTED, decided_by="admin", decision="reject", human_reason=None)
    let_through = queue.enqueue("jarvis", "summarize", "t")
    queue.transition(let_through, TaskStatus.APPROVED, decided_by="policy", decision="auto-act")
    # One that stayed and one that comes back now read the same events, by the same ids.
    again = _page(queue, cursor).events
    assert again[:1] == seen
    assert short(again) == [("approval.queued", waited, "proposed"), ("approval.resolved", waited, "rejected"),
                            ("approval.queued", quick, "proposed"), ("approval.resolved", quick, "rejected")]


def test_a_deleted_conversation_leaves_no_name_in_the_log(tmp_path):
    from agents.core import owner_events
    from agents.core.checkpoint import CheckpointManager

    store = CheckpointManager(str(tmp_path / "checkpoints.db"))
    store.initialize()
    try:
        for sid in ("gone", "stays"):
            store.create_session_record(sid, "jarvis")
            store.update_session(sid, turn_count=1)
        rows = lambda: owner_events.conversation_rows(store._conn, (0, "-"), 10)  # noqa: E731
        place = rows()[0].place
        store.delete_session_rows("gone")
        assert [row.session_id for row in rows()] == [None, "stays"]
        assert owner_events.stands(store._conn, owner_events.CONVERSATIONS, place)
    finally:
        store.close()


# ── waiting ──────────────────────────────────────────────────────────────────

def test_a_waiting_call_is_answered_by_a_new_card_and_holds_nobody_up(hub):
    client, _ = hub
    cursor = cursor_of(client)
    with ThreadPoolExecutor(1) as pool:
        began = time.monotonic()
        waiting = pool.submit(call, client, "events_wait", {"cursor": cursor, "timeout_s": 60})
        time.sleep(0.2)
        call(client, "approvals_list")
        assert not waiting.done()
        card = new_card(client)
        page = waiting.result(20)
    assert short(page["events"]) == [("approval.queued", card, "blocked")]
    assert time.monotonic() - began < 20
    # What happened before the call began is answered at once: no gap between two waits.
    assert call(client, "events_wait", {"cursor": cursor, "timeout_s": 60})["events"] == page["events"]


def test_a_wait_in_which_nothing_happens_ends_in_time_and_goes_on_from_there(hub):
    client, _ = hub
    began = time.monotonic()
    page = call(client, "events_wait", {"cursor": cursor_of(client), "timeout_s": 1})
    assert page["events"] == [] and page["reset"] is False and 0.9 <= time.monotonic() - began < 15
    card = new_card(client)
    assert short(call(client, "events_wait", {"cursor": page["cursor"], "timeout_s": 1})["events"]) == [
        ("approval.queued", card, "blocked")]


@pytest.mark.parametrize("seconds", [0, -1, 301, "5", True, None, float(10 ** 9)])
def test_no_client_may_wait_longer_than_five_minutes(hub, seconds):
    client, _ = hub
    if seconds is None:
        assert "needs a cursor" in call(client, "events_wait", {}, refused=True)
    else:
        assert "1 to 300" in call(client, "events_wait", {"cursor": cursor_of(client), "timeout_s": seconds},
                                  refused=True)


def test_a_client_shut_out_while_it_waits_is_told_nothing_more(hub, monkeypatch):
    client, _ = hub
    monkeypatch.setitem(client.mcp, "mcp.oauth_required", True)
    made = client.post("/api/mcp/token", headers=OWNER_H, json={"scopes": ["mcp:events"], "subject": "watcher"}).json()
    bearer = {"Authorization": f"Bearer {made['token']}"}
    cursor = call(client, "events_poll", headers=bearer)["cursor"]
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(rpc, client, "events_wait", {"cursor": cursor, "timeout_s": 60}, bearer)
        time.sleep(0.2)
        assert client.delete(f"/api/mcp/tokens/{made['token_id']}", headers=OWNER_H).status_code == 200
        new_card(client)
        reply = waiting.result(20)
    assert reply.status_code == 401 and "events" not in reply.text


def test_a_client_that_hangs_up_leaves_no_wait_behind(hub):
    client, web = hub
    from agents.core.mcp import event_waits

    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "events_wait", "arguments": {"cursor": cursor_of(client), "timeout_s": 200}}}).encode()

    async def visit():
        sent, open_then = iter([{"type": "http.request", "body": body, "more_body": False}]), []

        async def receive():
            message = next(sent, None)
            if message is None:
                await asyncio.sleep(0.3)
                open_then.append(len(event_waits._OPEN))
                return {"type": "http.disconnect"}
            return message

        async def send(_message):
            pass

        await asyncio.wait_for(web.app({
            "type": "http", "method": "POST", "path": "/api/mcp/server/rpc", "raw_path": b"/api/mcp/server/rpc",
            "query_string": b"", "root_path": "", "scheme": "http", "http_version": "1.1", "asgi": {"version": "3.0"},
            "server": ("testserver", 80), "client": ("127.0.0.1", 1), "state": {},
            "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                        (b"x-admin-token", ADMIN.encode())]}, receive, send), 20)
        return open_then

    assert client.portal.call(visit)[0] == 1
    assert event_waits._OPEN == []


async def test_waits_are_few_and_a_newer_one_of_the_same_client_ends_its_oldest(monkeypatch):
    from agents.core.mcp import event_waits
    from agents.core.owner_events import Page

    monkeypatch.setattr(event_waits, "LOOK_EVERY_S", 0.01)

    async def nothing(cursor):
        return Page((), cursor)

    def wait(caller):
        return asyncio.create_task(event_waits.wait_for_events(nothing, "c", seconds=60, caller=caller))

    # A client that lost its connection four times is let in a fifth time.
    mine = [wait("a") for _ in range(event_waits.PER_CALLER + 1)]
    done, open_ = await asyncio.wait(mine, timeout=0.3)
    assert done == {mine[0]} and mine[0].result() == Page((), "c")
    others = [wait(f"b{n}") for n in range(event_waits.TOTAL - event_waits.PER_CALLER)]
    await asyncio.sleep(0.05)
    with pytest.raises(event_waits.TooManyWaits):
        await wait("one too many")
    # The hub stops: it does not wait for them.
    event_waits.end_all()
    await asyncio.wait_for(asyncio.gather(*open_, *others), 5)
    assert event_waits._OPEN == []


def test_the_hub_ends_the_waits_before_it_drains_its_requests(monkeypatch):
    from agents.core import hub_update, sd_notify
    from agents.core.mcp import event_waits

    order = []

    class Drained(Exception):
        pass

    async def drain(_self, sockets=None):
        order.append("drain")
        raise Drained

    async def told(**_kwargs):
        pass

    monkeypatch.setattr(sd_notify.uvicorn.Server, "shutdown", drain)
    monkeypatch.setattr(sd_notify.NOTIFIER, "stopping", told)
    monkeypatch.setattr(sd_notify.lifecycle_ledger, "stopping", lambda *_a, **_k: None)
    monkeypatch.setattr(hub_update, "stop_followers", lambda: None)
    monkeypatch.setattr(event_waits, "end_all", lambda: order.append("waits"))
    with pytest.raises(Drained):
        asyncio.run(sd_notify.NotifyingServer.shutdown(object.__new__(sd_notify.NotifyingServer)))
    assert order == ["waits", "drain"]


# ── the stdio bridge ─────────────────────────────────────────────────────────

class _Out:
    def __init__(self):
        self.frames = []

    def write(self, data):
        self.frames += [json.loads(line) for line in data.splitlines()]


async def test_a_waiting_call_over_stdio_lets_the_calls_after_it_through():
    from agents.core.mcp.server import run_stdio_loop

    reader, out, answer = asyncio.StreamReader(), _Out(), asyncio.Event()

    async def handler(message):
        if (message.get("params") or {}).get("name") == "events_wait":
            await answer.wait()
        return {"jsonrpc": "2.0", "id": message["id"], "result": {}} if "id" in message else None

    def send(number, name, method="tools/call", **params):
        reader.feed_data(json.dumps({"jsonrpc": "2.0", **({"id": number} if number else {}), "method": method,
                                     "params": {"name": name, **params}}).encode() + b"\n")

    async def until(count):
        async with asyncio.timeout(5):
            while len(out.frames) < count:
                await asyncio.sleep(0.005)

    loop = asyncio.create_task(run_stdio_loop(handler, reader, out))
    send(1, "events_wait")
    send("two", "events_wait")
    send(3, "approvals_list")
    await until(1)
    assert [f["id"] for f in out.frames] == [3]
    send(None, "", method="notifications/cancelled", requestId="two")      # given up: it gets no answer
    send(4, "approval_respond")
    await until(2)
    answer.set()
    await until(3)
    assert [f["id"] for f in out.frames] == [3, 4, 1]
    # The client leaves while a call still waits.
    answer.clear()
    send(5, "events_wait")
    reader.feed_eof()
    assert await asyncio.wait_for(loop, 5) == 6
    assert len(out.frames) == 3


async def test_the_bridge_gives_a_waiting_call_a_connection_of_its_own_and_the_time_it_asked_for():
    from scripts.nerva_mcp_stdio import make_forwarder

    class Way:
        last_failure = None

        def __init__(self, seconds):
            self.seconds, self.asked, self.closed = seconds, [], False

        async def request(self, method, params):
            self.asked.append(params["name"])
            return {"jsonrpc": "2.0", "id": 99, "result": {}}

        async def close(self):
            self.closed = True

    common, made = Way(30), []
    forward = make_forwarder(common, lambda seconds: made.append(Way(seconds)) or made[-1])
    for name, arguments in (("events_wait", {"timeout_s": 300}), ("events_wait", {}), ("events_poll", {}),
                            ("events_wait", {"timeout_s": 10 ** 9})):
        reply = await forward({"id": "x", "method": "tools/call", "params": {"name": name, "arguments": arguments}})
        assert reply["id"] == "x"
    assert common.asked == ["events_poll"] and common.closed is False
    assert [way.seconds for way in made] == [310, 35, 35] and all(way.closed for way in made)


# ── answers ──────────────────────────────────────────────────────────────────

@pytest.fixture
def audited(hub, monkeypatch):
    """What the hub's audit log is told about answers over MCP."""
    _, web = hub
    rows, log = [], web.orch.audit.log

    def spy(event, *args, **kwargs):
        action = getattr(event, "action_taken", "")
        if "approval_respond" in str(action):
            rows.append(action)
        return log(event, *args, **kwargs)

    monkeypatch.setattr(web.orch.audit, "log", spy)
    return rows


def decision(web, card):
    return web.orch.autonomy_queue.get(card).human_decision


def test_an_answer_whose_reply_was_lost_is_not_given_twice(hub, audited):
    client, web = hub
    cursor = cursor_of(client)
    card = new_card(client)
    answer = {"card_id": card, "decision": "deny", "reason": "not now", "request_id": "h559-lost-reply"}
    first = call(client, "approval_respond", answer)
    assert "replayed" not in first and first["task"]["status"] == "rejected"
    kept = decision(web, card)
    # The client never got that reply. It connects again and sends the same.
    for _ in range(3):
        again = call(client, "approval_respond", answer)
        assert (again["ok"], again["replayed"], again["task"]["id"], again["task"]["status"]) == (True, True, card, "rejected")
    assert decision(web, card) == kept
    assert audited.count("mcp approval_respond (authorized)") == 1
    assert short(call(client, "events_poll", {"cursor": cursor})["events"]) == [
        ("approval.queued", card, "blocked"), ("approval.resolved", card, "rejected")]
    # Another client's answer to it is not this one's success, and it reads what became of the card.
    assert "it is rejected now" in call(client, "approval_respond", {**answer, "request_id": "h559-another-one"}, refused=True)
    assert "it is rejected now" in call(client, "approval_respond", {"card_id": card, "decision": "deny"}, refused=True)


def test_a_request_id_stands_for_one_answer_only(hub):
    client, web = hub
    one, other = new_card(client), new_card(client)
    call(client, "approval_respond", {"card_id": one, "decision": "deny", "request_id": "h559-used-once"})
    for wrong in ({"card_id": one, "decision": "approve"}, {"card_id": other, "decision": "deny"},
                  {"card_id": one, "decision": "deny", "reason": "because"}):
        assert "already used" in call(client, "approval_respond", {**wrong, "request_id": "h559-used-once"}, refused=True)
    assert web.orch.autonomy_queue.get(other).status == "blocked"
    for bad in ("short", "x" * 65, "with space 1", 12345678, "ünïcödé-id"):
        assert "request_id" in call(client, "approval_respond",
                                    {"card_id": other, "decision": "deny", "request_id": bad}, refused=True)
    assert web.orch.autonomy_queue.get(other).status == "blocked"


def test_many_copies_of_one_answer_at_once_decide_once(hub, monkeypatch):
    client, web = hub
    card = new_card(client)
    decided, transition = [], web.orch.autonomy_queue.transition_with_group
    together = threading.Barrier(5)

    def counted(*args, **kwargs):
        done = transition(*args, **kwargs)
        decided.append(done[0].id)
        return done

    def send():
        together.wait(10)
        return call(client, "approval_respond", {"card_id": card, "decision": "deny", "request_id": "h559-at-once"})

    monkeypatch.setattr(web.orch.autonomy_queue, "transition_with_group", counted)
    with ThreadPoolExecutor(5) as pool:
        replies = [f.result(30) for f in [pool.submit(send) for _ in range(5)]]
    assert decided == [card]
    assert all(r["ok"] and r["task"]["status"] == "rejected" for r in replies)
    assert sum("replayed" not in r for r in replies) == 1


def test_an_old_answer_does_not_approve_a_card_that_waits_a_second_time(hub):
    client, web = hub
    before = client.get("/autonomy/policy", headers=OWNER_H).json().get("global") or "auto"
    client.post("/autonomy/mode", headers=OWNER_H, json={"mode": "ask"})
    try:
        card = new_card(client, "draft_email")
        answer = {"card_id": card, "decision": "approve", "request_id": "h559-first-time"}
        assert call(client, "approval_respond", answer)["task"]["status"] == "approved"
        queue = web.orch.autonomy_queue
        # The worker looked again and asks again; then the owner answers something else in between.
        queue.transition(card, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
        client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER_H, json={"action": "defer"})
        queue.transition(card, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval")
        again = call(client, "approval_respond", answer)
        assert again["replayed"] is True and again["task"]["status"] == "blocked"
        assert queue.get(card).status == "blocked"
        # A new answer is a new id.
        assert call(client, "approval_respond", {**answer, "request_id": "h559-second-time"})["task"]["status"] == "approved"
    finally:
        client.post("/autonomy/mode", headers=OWNER_H, json={"mode": before})


def test_a_failure_after_the_decision_is_not_reported_as_no_decision(hub, monkeypatch):
    client, web = hub

    async def broken(_group):
        raise RuntimeError("the push failed")

    monkeypatch.setattr(web.orch.autonomy, "_push_promoted_group", broken)
    card = new_card(client)
    reply = call(client, "approval_respond", {"card_id": card, "decision": "deny", "request_id": "h559-half-way"})
    assert reply["ok"] is True and reply["task"]["status"] == "rejected"


def test_refused_calls_of_one_client_do_not_fill_the_audit_log(hub, monkeypatch):
    client, web = hub
    from agents.core.mcp import inbox_tools

    monkeypatch.setattr(inbox_tools, "HUB_REFUSALS", {})
    rows, log = [], web.orch.audit.log
    monkeypatch.setattr(web.orch.audit, "log", lambda event, *a, **k: (
        rows.append(event.action_taken) if "refused" in str(getattr(event, "action_taken", "")) else None,
        log(event, *a, **k))[1])
    for _ in range(5):
        call(client, "events_poll", headers=USER_H, refused=True)
    assert rows == ["mcp events_poll (refused-identity)"]

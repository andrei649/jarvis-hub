"""H409: lifecycle events as signed POSTs to the addresses the owner registered.

One booted hub and one real HTTP receiver on loopback. Subscribers are made through the admin
routes, the events come from real commands and from the hub's own tool log, and what is asserted
is what the receiver got. Time is the feed's clock moved forward, so no test waits for a retry.
"""
from __future__ import annotations

import http.server
import io
import json
import logging
import os
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import estop, outbound_webhooks
from agents.core.outbound_webhooks import BACKOFF_SECONDS, MAX_ATTEMPTS, OUTBOUND, PING
from agents.core.webhooks import compute_signature

ADMIN = {"X-Admin-Token": "h409-admin"}
PATH = "/api/outbound-webhooks"


class _Receiver:
    """A real server. ``answers`` are given out in order, then 200 for ever."""

    def __init__(self) -> None:
        self.got: list[SimpleNamespace] = []
        self.answers: list = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _any(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.got.append(SimpleNamespace(method=self.command, path=self.path, headers=self.headers, body=body))
                answer = outer.answers.pop(0) if outer.answers else 200
                if answer == "slow":
                    time.sleep(0.6)
                    answer = 200
                status, headers = answer if isinstance(answer, tuple) else (answer, {})
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_POST = do_GET = _any

            def log_message(self, *_args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}/hook/path-key-7788"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _until(what, *, seconds: float = 10.0):
    deadline = time.monotonic() + seconds
    while not (found := what()):
        assert time.monotonic() < deadline, "it did not happen in time"
        time.sleep(0.01)
    return found


@pytest.fixture(scope="module")
def hub():
    import agents.web as web

    before = dict(os.environ)
    patch = pytest.MonkeyPatch()
    patch.setattr(web, "ADMIN_TOKEN", ADMIN["X-Admin-Token"])
    for name in ("JARVIS_SAFE_MODE", "NERVA_SAFE_MODE", "JARVIS_ACTION_KERNEL", "NERVA_ACTION_KERNEL"):
        patch.delenv(name, raising=False)
    try:
        with TestClient(web.app, headers=ADMIN) as client:
            client.orch = web.orch
            yield client
    finally:
        patch.undo()
        os.environ.clear()
        os.environ.update(before)


@pytest.fixture()
def feed(hub, monkeypatch):
    """The hub's feed with an empty registry, a clock to move, and a receiver."""
    receiver = _Receiver()
    ahead = [0.0]
    monkeypatch.setattr(OUTBOUND, "clock", lambda: time.time() + ahead[0])

    def add(*events, url=None, **more):
        reply = hub.post(PATH, json={"url": url or receiver.url, "events": list(events), **more})
        assert reply.status_code == 201, reply.text
        return reply.json()

    def later(seconds):
        ahead[0] += seconds
        OUTBOUND.poke()

    def row(made):
        return next(r for r in hub.get(PATH).json()["webhooks"] if r["id"] == made["id"])

    def sent(made):
        return hub.get(f"{PATH}/{made['id']}/deliveries").json()["deliveries"]

    def tried(made, times):
        """The answer to try number *times* is written down, and no other try is on its way."""
        # In this order: a try is counted when it begins, and its lane is there until it is settled.
        _until(lambda: (row(made)["last"] or {}).get("attempts") == times and not OUTBOUND._lanes)

    yield SimpleNamespace(receiver=receiver, got=receiver.got, add=add, later=later, row=row, sent=sent, tried=tried)
    for left in hub.get(PATH).json()["webhooks"]:
        hub.delete(f"{PATH}/{left['id']}")
    receiver.close()


def _command(hub, text="/help"):
    reply = hub.post("/chat", json={"message": text})
    assert reply.status_code == 200, reply.text


def _tool(name="web_search", event="tool_result", status="ok"):
    """A tool call ends, in a worker thread, the way the tool loop writes it down."""
    from agents.core.observability.tool_events import TOOL_EVENTS

    thread = threading.Thread(target=lambda: TOOL_EVENTS.record({"event": event, "tool": name, "status": status}))
    thread.start()
    thread.join()


def _verified(request, secret) -> dict:
    assert request.headers["X-Signature-256"] == compute_signature(secret, request.body)
    body = json.loads(request.body)
    assert body["id"] == request.headers["X-Nerva-Delivery"] and body["event"] == request.headers["X-Nerva-Event"]
    return body


def test_a_hub_without_webhooks_makes_no_file_and_takes_no_event(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))

    async def run():
        feed = outbound_webhooks.OutboundWebhooks(lambda: tmp_path / "x.db")
        await feed.start(SimpleNamespace())
        feed.publish("tool.completed", {"tool": "t", "status": "ok"})
        await asyncio.sleep(0.05)
        assert feed.running and not feed._new and feed.store.everyone() == []
        await feed.stop()
        feed.close()

    asyncio.run(run())
    assert not (tmp_path / "x.db").exists()


# ── register, sign, retry ──────────────────────────────────────────────────────

def test_a_subscriber_gets_one_signed_event_after_two_failures(hub, feed):
    feed.receiver.answers = [503, 503]
    made = feed.add("command.completed", name="ci")
    _command(hub)
    feed.tried(made, 1)
    waits = feed.sent(made)[0]
    assert waits["state"] == "waiting" and waits["status"] == 503 and waits["attempts"] == 1
    feed.later(BACKOFF_SECONDS[0] - 1)
    time.sleep(0.1)
    assert len(feed.got) == 1, "a repeat came before its time"
    feed.later(2)
    feed.tried(made, 2)
    feed.later(BACKOFF_SECONDS[1] * 1.1)
    _until(lambda: feed.row(made)["delivered"] == 1)

    assert [r.method for r in feed.got] == ["POST"] * 3
    assert len({r.body for r in feed.got}) == 1, "a repeat is the same delivery, byte for byte"
    body = _verified(feed.got[0], made["signing_secret"])
    assert body["data"] == {"command": "help", "status": "answered"}
    assert body["occurred_at"].endswith("Z") and set(body) == {"id", "event", "occurred_at", "data"}
    assert [d["state"] for d in feed.sent(made)] == ["delivered"]


def test_five_failures_end_the_delivery_and_the_next_event_still_goes_out(hub, feed):
    feed.receiver.answers = [500] * MAX_ATTEMPTS
    made = feed.add("command.completed")
    _command(hub)
    for tries in range(1, MAX_ATTEMPTS + 1):
        feed.tried(made, tries)
        feed.later(700)
    assert feed.row(made)["failed"] == 1
    feed.later(100_000)
    _command(hub)
    _until(lambda: feed.row(made)["delivered"] == 1)
    assert len(feed.got) == MAX_ATTEMPTS + 1


@pytest.mark.parametrize("answer, reason", [((302, {"Location": "http://127.0.0.1:1/elsewhere"}), "redirect"),
                                            ((307, {"Location": "/other"}), "redirect"), (400, "rejected"), (410, "rejected")])
def test_a_redirect_is_not_followed_and_a_refusal_is_final(hub, feed, answer, reason):
    feed.receiver.answers = [answer]
    made = feed.add("command.completed")
    _command(hub)
    _until(lambda: feed.row(made)["failed"] == 1)
    feed.later(100_000)
    time.sleep(0.1)
    [only] = feed.sent(made)
    assert only["reason"] == reason and only["attempts"] == 1 and len(feed.got) == 1


def test_the_receivers_retry_after_is_kept_up_to_ten_minutes(hub, feed):
    feed.receiver.answers = [(429, {"Retry-After": "90"}), (503, {"Retry-After": "999999"})]
    made = feed.add("command.completed")
    _command(hub)
    feed.tried(made, 1)
    feed.later(80)
    time.sleep(0.1)
    assert len(feed.got) == 1
    feed.later(11)
    feed.tried(made, 2)
    feed.later(661)
    _until(lambda: feed.row(made)["delivered"] == 1)


def test_an_address_where_nobody_listens_is_tried_again_and_delays_no_other(hub, feed):
    dead = _Receiver()
    dead.close()
    gone = feed.add("command.completed", url=dead.url, name="dead")
    alive = feed.add("command.completed", name="alive")
    _command(hub)
    _until(lambda: feed.row(alive)["delivered"] == 1 and feed.row(gone)["last"])
    assert feed.row(gone)["last"]["reason"] == "unreachable" and feed.row(gone)["last"]["state"] == "waiting"


def test_a_receiver_that_does_not_answer_in_time_is_tried_again(hub, feed, monkeypatch):
    monkeypatch.setattr(outbound_webhooks, "REQUEST_TIMEOUT", 0.2)
    feed.receiver.answers = ["slow"]
    made = feed.add("command.completed")
    _command(hub)
    feed.tried(made, 1)
    assert feed.row(made)["last"]["reason"] == "timeout" and feed.row(made)["last"]["state"] == "waiting"


def test_a_restart_goes_on_where_the_delivery_was(hub, feed):
    feed.receiver.answers = [503]
    made = feed.add("command.completed")
    _command(hub)
    feed.tried(made, 1)
    hub.portal.call(OUTBOUND.stop)
    outbound_webhooks.publish("command.completed", {"command": "status", "status": "ok"})   # while it closes
    OUTBOUND.close()
    outbound_webhooks.publish("command.completed", {"command": "lost", "status": "ok"})     # no hub any more
    hub.portal.call(OUTBOUND.start, hub.orch)
    feed.later(6)
    _until(lambda: feed.row(made)["delivered"] == 2)
    bodies = [_verified(r, made["signing_secret"]) for r in feed.got]
    assert sorted(b["data"]["command"] for b in bodies) == ["help", "help", "status"]
    assert len({b["id"] for b in bodies}) == 2


def test_a_hub_that_dies_in_every_try_does_not_repeat_it_without_an_end(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "home"))
    store = outbound_webhooks.SubscriberStore(tmp_path / "x.db")
    row, _key = store.create(url="https://ci.example.test/x", events=["tool.completed"], now=0)
    store.queue([("tool.completed", {"tool": "t", "status": "ok"}, 0)], now=0)
    now, tries = 0.0, 0
    while store.begin(row["id"], now) is not None:         # begun, never settled
        tries, now = tries + 1, now + 1000
    assert tries == MAX_ATTEMPTS and store.shown(row["id"])["last"]["reason"] == "interrupted"
    store.close()


# ── governed egress ────────────────────────────────────────────────────────────

def _stop_by_switch(hub):
    hub.orch.kill_switch.engage(reason="h409")
    return hub.orch.kill_switch.disengage


def _stop_by_sentinel(_hub):
    estop.engage("h409")
    return estop.disengage


def _stop_by_budget(hub):
    from agents.core.kernel.binding import make_budget_ledger

    before = hub.orch.budget_ledger
    hub.orch.budget_ledger = make_budget_ledger({"max_tokens": 1})
    hub.orch.budget_ledger.add_tokens(5)
    return lambda: setattr(hub.orch, "budget_ledger", before)


def _stop_by_mode(hub):
    policy = hub.orch.autonomy.policy
    before = policy.mode
    policy.mode = "off"
    return lambda: setattr(policy, "mode", before)


def _stop_by_plugin(hub):
    hub.orch.permission_gate.disable("outbound-webhooks")
    return lambda: hub.orch.permission_gate.enable("outbound-webhooks")


@pytest.mark.parametrize("stop", [_stop_by_switch, _stop_by_sentinel, _stop_by_budget, _stop_by_mode, _stop_by_plugin])
def test_a_stop_silences_the_feed_and_what_waited_goes_out_afterwards(hub, feed, stop):
    made = feed.add("tool.completed")
    release = stop(hub)
    try:
        _tool()
        _until(lambda: feed.row(made)["waiting"] == 1)
        said = hub.get(PATH).json()
        assert said["hold"] and said["hold_text"]
        rows = len(hub.orch.intent_log.list(5000))
        for _ in range(5):
            feed.later(60)
        refused = hub.post(f"{PATH}/{made['id']}/test").json()
        assert refused["ok"] is False and refused["hold"] == said["hold"] and refused["delivery"] is None
        assert feed.got == [] and feed.sent(made)[0]["attempts"] == 0
        assert len(hub.orch.intent_log.list(5000)) == rows, "a long stop writes no row on each pass"
    finally:
        release()
    feed.later(10)
    _until(lambda: feed.row(made)["delivered"] == 1)
    assert hub.get(PATH).json()["hold"] is None


def test_a_stop_between_the_look_and_the_request_costs_no_try(hub, feed, monkeypatch):
    """The live decision at the socket, not the look before it, is what holds."""
    made = feed.add("tool.completed")
    real, looks = OUTBOUND.stopped, []

    def stopped():
        looks.append(1)
        return real() if len(looks) != 2 else "emergency_stop"

    monkeypatch.setattr(OUTBOUND, "stopped", stopped)
    _tool()
    _until(lambda: len(looks) >= 2 and feed.sent(made) and feed.sent(made)[0]["attempts"] == 0)
    assert feed.got == []
    feed.later(10)
    _until(lambda: feed.row(made)["delivered"] == 1)
    assert feed.sent(made)[0]["attempts"] == 1


def test_a_kernel_that_cannot_answer_sends_nothing(hub, feed, monkeypatch):
    made = feed.add("tool.completed")

    def broken():
        raise RuntimeError("no kernel")

    monkeypatch.setattr(OUTBOUND, "_kernel", broken)
    _tool()
    _until(lambda: feed.row(made)["waiting"] == 1)
    feed.later(60)
    time.sleep(0.1)
    assert feed.got == [] and hub.get(PATH).json()["hold"] == "governance_unavailable"


def test_each_request_is_in_the_egress_ledger_and_the_kernels_record(hub, feed):
    from agents.core.observability.egress_monitor import EGRESS_MONITOR

    made = feed.add("tool.completed")
    _tool()
    _until(lambda: feed.row(made)["delivered"] == 1)
    ledger = json.dumps(EGRESS_MONITOR.snapshot(), default=str)
    assert "outbound-webhooks" in ledger and "path-key-7788" not in ledger
    record = json.dumps(hub.orch.intent_log.list(20), default=str)
    assert "plugin.egress" in record and "path-key-7788" not in record


def test_a_name_that_leads_into_the_network_is_not_reached(hub, feed, monkeypatch):
    from agents.core.security import ssrf

    made = feed.add("tool.completed", url=f"https://ci.example.test:{feed.receiver.port}/x")
    monkeypatch.setattr(ssrf.socket, "getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("127.0.0.1", 0))])
    _tool()
    _until(lambda: feed.row(made)["failed"] == 1)
    assert feed.sent(made)[0]["reason"] == "not_allowed" and feed.got == []


# ── what leaves ────────────────────────────────────────────────────────────────

def test_a_planted_key_is_masked_before_it_is_stored_and_sent(hub, feed):
    planted = "sk-proj-" + "Ab3dEf6hIj9kLm2nOp5q" * 2
    made = feed.add("tool.completed")
    _tool(name=f"tool {planted}")
    _tool(name="x" * 180 + " " + planted)           # cut in the middle, it would be no key any more
    _until(lambda: feed.row(made)["delivered"] == 2)
    for request in feed.got:
        body = _verified(request, made["signing_secret"])
        assert planted[:16] not in request.body.decode() and len(body["data"]["tool"]) <= 200
        assert len(request.body) < outbound_webhooks.MAX_BODY_BYTES


def test_only_chosen_events_arrive_and_command_text_only_when_it_was_ticked(hub, feed):
    from agents.core.extensions.events import EXTENSION_EVENTS

    plain = feed.add("command.completed")
    ticked = feed.add("approval.smart.requested", url=feed.receiver.url + "/ticked")
    EXTENSION_EVENTS.emit("approval.smart.requested", request_id="0" * 12 + "4" + "0" * 3 + "8" + "0" * 15,
                          surface="smart", command="rm -r build", description="clean")
    _tool()
    _command(hub)
    _until(lambda: feed.row(plain)["delivered"] and feed.row(ticked)["delivered"])
    assert sorted((r.path.endswith("ticked"), json.loads(r.body)["event"]) for r in feed.got) == [
        (False, "command.completed"), (True, "approval.smart.requested")]
    told = {row["event"]: row["carries_command_text"] for row in hub.get(PATH).json()["events"]}
    assert [name for name, text in told.items() if text] == ["approval.smart.requested", "approval.smart.decided"]


def test_every_event_of_the_shared_catalogue_can_be_heard(hub, feed):
    from agents.core.extensions.events import EXTENSION_EVENTS, FIELDS

    made = feed.add(*[row["event"] for row in hub.get(PATH).json()["events"]])
    ident = "0" * 12 + "4" + "0" * 3 + "8" + "0" * 15
    smart = {"request_id": ident, "surface": "smart", "command": "ls", "description": "", "choice": "smart_deny",
             "decided_by": "aux_llm"}
    turn = {"message.received", "turn.completed"}                 # these come from the message below
    for event, names in FIELDS.items():
        if event in turn:
            continue
        EXTENSION_EVENTS.emit(event, **{name: smart.get(name, "x") for name in names})
    hub.post("/chat", json={"message": "hello"})
    _until(lambda: {json.loads(r.body)["event"] for r in feed.got} == set(FIELDS))
    # A turn of an earlier test may still be ending on this worker: find ours among what was heard.
    turns = [json.loads(r.body)["data"] for r in feed.got if json.loads(r.body)["event"] == "message.received"]
    assert 5 in [turn["chars"] for turn in turns] and "hello" not in " ".join(r.body.decode() for r in feed.got)
    assert made["events"] == [row["event"] for row in hub.get(PATH).json()["events"]]


# ── the registry ───────────────────────────────────────────────────────────────

def test_the_secret_is_shown_once_and_is_in_no_list_log_audit_or_file(hub, feed, caplog):
    caplog.set_level(logging.DEBUG)
    made = feed.add("command.completed", name="ci")
    new = hub.post(f"{PATH}/{made['id']}/rotate").json()["signing_secret"]
    assert new != made["signing_secret"]
    _command(hub)
    _until(lambda: feed.row(made)["delivered"] == 1)
    _verified(feed.got[0], new)
    hub.patch(f"{PATH}/{made['id']}", json={"enabled": False})
    audit = " ".join(row.content_preview for row in hub.orch.audit.query(limit=200))
    stored = b"".join(p.read_bytes() for p in OUTBOUND.store.path.parent.glob("outbound_webhooks.db*"))
    listed = hub.get(PATH).text + hub.get(f"{PATH}/{made['id']}/deliveries").text
    for private in (made["signing_secret"], new, "path-key-7788"):
        assert private not in listed and private not in caplog.text and private not in audit
        assert private.encode() not in stored
    assert feed.row(made)["url"] == f"http://127.0.0.1:{feed.receiver.port}/…"
    for action in ("create", "rotate", "change"):
        assert f"outbound webhook {action}: id={made['id']}" in audit


def test_the_test_button_sends_a_signed_ping_and_says_what_came_back(hub, feed):
    made = feed.add("session.ended")
    good = hub.post(f"{PATH}/{made['id']}/test").json()
    assert good["ok"] is True and good["delivery"]["status"] == 200
    assert _verified(feed.got[0], made["signing_secret"])["event"] == PING
    feed.receiver.answers = [404]
    bad = hub.post(f"{PATH}/{made['id']}/test").json()
    assert bad["ok"] is False and bad["delivery"]["status"] == 404 and bad["delivery"]["detail"]
    hub.patch(f"{PATH}/{made['id']}", json={"enabled": False})
    assert hub.post(f"{PATH}/{made['id']}/test").status_code == 409


def test_off_sends_nothing_and_deleted_is_forgotten_with_what_waited(hub, feed):
    feed.receiver.answers = [503]
    made = feed.add("command.completed")
    _command(hub)
    feed.tried(made, 1)
    assert hub.patch(f"{PATH}/{made['id']}", json={"enabled": False}).json()["webhook"]["enabled"] is False
    _command(hub)
    feed.later(700)
    time.sleep(0.1)
    assert len(feed.got) == 1 and feed.row(made)["waiting"] == 1
    assert hub.delete(f"{PATH}/{made['id']}").status_code == 200
    assert hub.delete(f"{PATH}/{made['id']}").status_code == 404
    with sqlite3.connect(OUTBOUND.store.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM deliveries WHERE subscriber = ?", (made["id"],)).fetchone()[0] == 0
    conn.close()


@pytest.mark.parametrize("url", [
    "", "ftp://ci.example.test/x", "http://ci.example.test/x", "https://user:pw@ci.example.test/x",
    "https://ci.example.test/x#part", "https://169.254.169.254/latest", "http://169.254.169.254/latest",
    "http://localhost:8080/api/webhooks/x", "http://127.0.0.1:8080/", "https://", "https://ci.example.test/a b",
    "https://ci.example.test:99999/x", "https://" + "a" * 2100, "https://ci.exämple.test/x"])
def test_an_address_that_cannot_be_right_is_refused_with_a_reason(hub, feed, monkeypatch, url):
    monkeypatch.delenv("JARVIS_PORT", raising=False)
    monkeypatch.delenv("NERVA_PORT", raising=False)
    reply = hub.post(PATH, json={"url": url, "events": ["tool.completed"]})
    assert reply.status_code == 422, reply.text
    assert hub.get(PATH).json()["webhooks"] == []


def test_unknown_events_a_full_list_and_a_guest_are_refused(hub, feed):
    assert hub.post(PATH, json={"url": feed.receiver.url, "events": ["tool.before"]}).status_code == 422
    assert hub.post(PATH, json={"url": feed.receiver.url, "events": []}).status_code == 422
    for _ in range(outbound_webhooks.MAX_SUBSCRIBERS):
        feed.add("tool.completed")
    assert hub.post(PATH, json={"url": feed.receiver.url, "events": ["tool.completed"]}).status_code == 409
    for method, path in (("GET", PATH), ("POST", PATH), ("DELETE", f"{PATH}/whs_{'0' * 16}")):
        assert hub.request(method, path, headers={"X-Admin-Token": "wrong"}).status_code in (401, 403)


def test_a_flood_is_bounded_and_counted(hub, feed, monkeypatch):
    monkeypatch.setattr(outbound_webhooks, "MAX_WAITING_EACH", 3)
    monkeypatch.setattr(OUTBOUND, "stopped", lambda: "emergency_stop")
    made = feed.add("tool.completed")
    for _ in range(8):
        _tool()
    _until(lambda: feed.row(made)["dropped"] == 5)
    assert feed.row(made)["waiting"] == 3


def test_what_waits_for_a_week_is_given_up_and_old_rows_go(hub, feed, monkeypatch):
    monkeypatch.setattr(OUTBOUND, "stopped", lambda: "emergency_stop")
    made = feed.add("tool.completed")
    _tool()
    _until(lambda: feed.row(made)["waiting"] == 1)
    feed.later(8 * 86400)
    _until(lambda: feed.row(made)["failed"] == 1)
    assert feed.sent(made)[0]["reason"] == "expired"
    feed.later(8 * 86400)
    _until(lambda: feed.sent(made) == [])


def test_a_key_of_another_hub_is_said_and_mended_with_a_new_address_and_secret(hub, feed, monkeypatch):
    made = feed.add("tool.completed")
    with sqlite3.connect(OUTBOUND.store.path) as conn:
        conn.execute("UPDATE subscribers SET url = 'gAAAAbroken', secret = 'gAAAAbroken' WHERE id = ?", (made["id"],))
    conn.close()
    assert feed.row(made)["readable"] is False and feed.row(made)["url"] == ""
    assert hub.patch(f"{PATH}/{made['id']}", json={"url": feed.receiver.url}).status_code == 200
    new = hub.post(f"{PATH}/{made['id']}/rotate").json()
    assert new["readable"] is True
    _tool()
    _until(lambda: feed.row(made)["delivered"] == 1)
    _verified(feed.got[0], new["signing_secret"])


def test_a_paused_copy_of_the_profile_sends_nothing(tmp_path, monkeypatch):
    """`nerva backup restore-clone` promises a copy that sends nothing by itself."""
    from agents.core import paused_clone

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    store = outbound_webhooks.SubscriberStore(tmp_path / outbound_webhooks.DB_NAME)
    made, _key = store.create(url="https://ci.example.test/x", events=["tool.completed"], now=0)
    store.queue([("tool.completed", {"tool": "t", "status": "ok"}, 0)], now=0)
    store.close()
    report, moved = paused_clone.Report(), lambda text: text
    moved.of_named_profile = True
    paused_clone._hold(tmp_path, report, moved)
    assert "1 outbound webhook" in report.paused
    assert store.shown(made["id"])["enabled"] is False and store.shown(made["id"])["waiting"] == 0
    store.close()


def test_safe_mode_starts_no_feed(monkeypatch, tmp_path):
    import asyncio

    from agents.core import safe_mode

    monkeypatch.setattr(safe_mode, "enabled", lambda: True)
    feed = outbound_webhooks.OutboundWebhooks(lambda: tmp_path / "x.db")
    asyncio.run(feed.start(SimpleNamespace()))
    assert feed.running is False and feed.status()["hold"] == "safe_mode"
    feed.close()


# ── when something is broken or happens at once ────────────────────────────────

def test_a_disk_that_takes_no_write_does_not_spin_the_worker(hub, feed, monkeypatch):
    begun = []

    def full(*_args):
        begun.append(1)
        raise sqlite3.OperationalError("database or disk is full")

    made = feed.add("tool.completed")
    with monkeypatch.context() as broken:
        broken.setattr(outbound_webhooks.SubscriberStore, "begin", full)
        broken.setattr(outbound_webhooks, "FAULT_SECONDS", 0.4)
        _tool()
        _until(lambda: begun)
        time.sleep(0.2)
        assert len(begun) == 1, "a fault is not tried again at once"
    _until(lambda: feed.row(made)["delivered"] == 1)


def test_a_damaged_file_does_not_keep_the_hub_from_starting(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    (tmp_path / "x.db").write_bytes(b"this is no database" * 100)

    async def run():
        feed = outbound_webhooks.OutboundWebhooks(lambda: tmp_path / "x.db")
        await feed.start(SimpleNamespace())
        await asyncio.sleep(0.05)
        assert feed.running
        await feed.stop()
        feed.close()

    asyncio.run(run())


def test_two_changes_at_once_both_count(hub, feed, monkeypatch):
    real, read, go_on = outbound_webhooks.SubscriberStore.reach, threading.Event(), threading.Event()

    def reach(store):
        found = real(store)
        if not read.is_set():               # the first one has read, and is slow to say so
            read.set()
            go_on.wait(5)
        return found

    monkeypatch.setattr(outbound_webhooks.SubscriberStore, "reach", reach)
    first = threading.Thread(target=feed.add, args=("session.ended",))
    second = threading.Thread(target=feed.add, args=("tool.completed",))
    first.start()
    assert read.wait(5)
    second.start()
    second.join(0.5)
    go_on.set()
    first.join(5)
    second.join(5)
    _tool()
    _until(lambda: len(feed.got) == 1)


def test_an_address_taken_away_while_its_request_begins_costs_no_try(hub, feed, monkeypatch):
    """Switched off or changed between the look and the request: the delivery waits, it is not lost."""
    from agents.core.plugin_gate import set_dynamic_domains

    made, real = feed.add("tool.completed"), outbound_webhooks.SubscriberStore.target

    def target(store, ident):
        found = real(store, ident)
        set_dynamic_domains(outbound_webhooks.PLUGIN, [])
        return found

    with monkeypatch.context() as moving:
        moving.setenv("JARVIS_STRICT_EGRESS", "1")          # as delivered; the suite runs with 0
        moving.setattr(outbound_webhooks.SubscriberStore, "target", target)
        _tool()
        _until(lambda: feed.sent(made) and feed.sent(made)[0]["next_at"] and not OUTBOUND._lanes
               and feed.sent(made)[0]["next_at"] > feed.sent(made)[0]["created_at"])
    assert feed.sent(made)[0]["state"] == "waiting" and feed.sent(made)[0]["attempts"] == 0
    OUTBOUND.refresh()
    feed.later(10)
    _until(lambda: feed.row(made)["delivered"] == 1)


# ── the terminal ───────────────────────────────────────────────────────────────

def test_the_terminal_adds_tests_lists_and_takes_away_a_webhook(hub, feed):
    from agents.cli.nerva import Context, main

    class Client:
        base_url = "http://hub.test"

        def request(self, method, path, body=None, **_kw):
            from agents.cli.client import HubError

            reply = hub.request(method, path, json=body)
            if reply.status_code >= 400:
                raise HubError(reply.status_code, reply.text)
            return reply.json()

        def get(self, path, **kw):
            return self.request("GET", path)

        def post(self, path, body=None, **kw):
            return self.request("POST", path, body)

    def nerva(*argv):
        out, err = io.StringIO(), io.StringIO()
        code = main(["webhook", "outbound", *argv], context=Context(
            environ={}, out=out, err=err, inp=io.StringIO(), client_factory=lambda env: Client()))
        return code, out.getvalue() + err.getvalue()

    code, said = nerva("add", feed.receiver.url, "--events", "command.completed", "--name", "ci")
    assert code == 0 and "shown once" in said, said
    ident = said.split()[1]
    assert nerva("test", ident)[0] == 0 and len(feed.got) == 1
    code, listed = nerva("list")
    assert code == 0 and ident in listed and "path-key-7788" not in listed and "command.completed" in listed
    assert nerva("off", ident)[0] == 0 and "off" in nerva("list")[1]
    assert nerva("on", ident)[0] == 0
    assert "webhook.ping" in nerva("log", ident)[1]
    assert "shown once" in nerva("rotate", ident)[1]
    assert nerva("remove", ident)[0] == 0 and nerva("remove", ident)[0] != 0
    assert nerva("list")[1].startswith("no outbound webhooks")

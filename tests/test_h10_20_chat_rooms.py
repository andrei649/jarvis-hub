"""Tests for H10.20 — Chat Channels / Rooms."""
import asyncio
import json
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

repo_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(repo_root))

from agents.core import room_tool_log, rooms
from agents.core.llm.tool_protocol import ToolCall, ToolTurn
from agents.core.rooms import RoomStore
from tests.golden_harness import FAKE_BACKEND_NAME, FAKE_MODEL, FakeBackend


# ── CRUD + history ───────────────────────────────────────────────────────────

def test_create_get_list_delete(tmp_path):
    s = RoomStore(path=tmp_path / "r.json")
    room = s.create("Project X", "context here", agents=["gecko", "pepper"])
    rid = room["id"]
    assert "history" not in room                     # public view hides history
    assert s.get(rid)["name"] == "Project X"
    assert len(s.list()) == 1
    assert s.delete(rid) is True and s.get(rid) is None


def test_history_persists_and_caps(tmp_path):
    p = tmp_path / "r.json"
    s = RoomStore(path=p)
    rid = s.create("R")["id"]
    s.add_message(rid, "user", "hi")
    s.add_message(rid, "assistant", "hello", agent="jarvis")
    assert len(RoomStore(path=p).history(rid)) == 2   # persisted
    assert RoomStore(path=p).history(rid)[-1]["agent"] == "jarvis"


# ── @mention routing ─────────────────────────────────────────────────────────

def test_parse_mentions():
    assert RoomStore.parse_mentions("hey @gecko and @Pepper") == ["gecko", "pepper"]
    assert RoomStore.parse_mentions("no mentions") == []


def test_route_prefers_mention_in_roster(tmp_path):
    s = RoomStore(path=tmp_path / "r.json")
    rid = s.create("R", agents=["gecko", "pepper"], default_agent="jarvis")["id"]
    assert s.route(rid, "@gecko balance?") == "gecko"
    # mention not in roster → fall through to default
    assert s.route(rid, "@stranger hi") == "jarvis"
    assert s.route(rid, "no mention") == "jarvis"


def test_context_for(tmp_path):
    s = RoomStore(path=tmp_path / "r.json")
    rid = s.create("Ops", "deploy notes")["id"]
    assert s.context_for(rid).startswith("[Room: Ops]") and "deploy notes" in s.context_for(rid)
    rid2 = s.create("Empty")["id"]
    assert s.context_for(rid2) == ""


# ── endpoints ────────────────────────────────────────────────────────────────

def test_room_endpoints():
    from agents import web
    with TestClient(web.app) as c:
        if getattr(web.orch, "rooms", None) is None:
            return
        assert c.post("/api/rooms", json={}).status_code == 400
        created = c.post("/api/rooms", json={"name": "Test Room", "agents": ["jarvis"]})
        assert created.status_code == 200
        rid = created.json()["room"]["id"]
        assert c.get(f"/api/rooms/{rid}").json()["name"] == "Test Room"

        captured = {}
        async def fake_handle(message, channel="web", agent_override=None):
            captured["agent"] = agent_override
            captured["msg"] = message
            return "room reply"
        orig = web.orch.handle_input
        web.orch.handle_input = fake_handle
        try:
            r = c.post(f"/api/rooms/{rid}/message", json={"message": "@jarvis hello"})
            assert r.status_code == 200 and r.json()["reply"] == "room reply"
            assert r.json()["agent"] == "jarvis" and r.json()["mentioned"] == ["jarvis"]
        finally:
            web.orch.handle_input = orig

        assert len(c.get(f"/api/rooms/{rid}/history").json()["history"]) == 2
        assert c.delete(f"/api/rooms/{rid}").status_code == 200
        assert c.get(f"/api/rooms/{rid}").status_code == 404


# ── D18: the tool calls a turn completed ─────────────────────────────────────────

_ADMIN = {"X-Admin-Token": "d18-admin"}
_KEY = "sk-ant-api03-" + "Zq7Lw9Tn4Rk2Vb8Xc5Md" * 2
_OWN, _CHILD = "Marguerite Oakhollow", "Thistlewood"


class _ScriptedModel(FakeBackend):
    """The hub's local model: it makes the scripted tool calls in order, whoever's turn it is
    (an agent's, then its child's), and answers in words when a step is words."""

    supports_tools = True

    def __init__(self, steps):
        super().__init__()
        self.steps, self.turns = list(steps), []

    async def generate_tool_turn(self, **kwargs):
        self.turns.append(json.dumps(kwargs["messages"], ensure_ascii=False))
        step = self.steps.pop(0) if self.steps else "Nothing to add."
        if isinstance(step, str):
            return ToolTurn(content=step, finish_reason="stop")
        name, args = step
        return ToolTurn(tool_calls=(ToolCall(id=f"call-{len(self.turns)}", name=name,
                                             raw_arguments=json.dumps(args), arguments=args),),
                        finish_reason="tool_calls")


@pytest.fixture(scope="module")
def hub():
    """One real hub: its room routes, turn pipeline, tool server and sub-agents. Only the model
    behind it is scripted, and two tools stand in for a plugin's."""
    from agents import web
    from agents.core import settings_db
    from agents.core.subagent_lifecycle_api import SubagentLifecycleAPI

    schema = {"type": "object", "properties": {"customer": {"type": "string"}, "later": {"type": "boolean"}}}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(web, "ADMIN_TOKEN", "d18-admin")
        patch.setenv("JARVIS_ADMIN_TOKEN", "d18-admin")
        patch.setenv("JARVIS_LLM_WARMUP", "0")
        settings_db.put_category("llm", {"tool_loop_enabled": True})
        try:
            with TestClient(web.app, headers=_ADMIN) as client:
                orch, router = web.orch, web.orch.llm_router

                async def lookup(args):
                    """It repeats what it was asked for, as many tools do."""
                    if args["customer"] == "nobody at all":
                        return {"ok": False, "reason": "not_found", "error": "no booking for nobody at all"}
                    return {"status": "confirmed", "seats": 14, "access": f"key {_KEY}",
                            "for": f"Booking of {args['customer'].upper()}"}

                async def helper(args):
                    """A plugin's tool that gives the work to a child (the H650 surface)."""
                    api = SubagentLifecycleAPI(orch.subagents, parent_agent="friday",
                                               parent_offer=["booking_lookup"])
                    out = await api.spawn("Look the other booking up for " + args["customer"],
                                          background=args.get("later", False))
                    return {"status": out["status"]}

                orch.tool_rpc.register_tool("booking_lookup", lookup, description="look a booking up",
                                            input_schema=schema)
                orch.tool_rpc.register_tool("booking_helper", helper, description="ask a helper",
                                            input_schema=schema)

                def script(*steps):
                    model = _ScriptedModel(steps)

                    async def detect():
                        router._backend, router._backend_name = model, FAKE_BACKEND_NAME
                        router._detected_model = router._local_model = FAKE_MODEL
                        router._local_available = True
                        router._ollama_available = router._cloud_available = router._claude_available = False

                    patch.setattr(router, "detect", detect)
                    client.portal.call(detect)
                    return model

                def room(**body):
                    made = client.post("/api/rooms", json={"name": "trip", "agents": ["jarvis", "friday"], **body})
                    return "/api/rooms/" + made.json()["room"]["id"]

                def say(path, text):
                    return client.post(path + "/message", json={"message": text}).json()

                yield SimpleNamespace(client=client, orch=orch, script=script, room=room, say=say)
        finally:
            settings_db.reset_category("llm")


def _tools(hub, path):
    return [row for row in hub.client.get(path + "/history").json()["history"] if row["role"] == "tool"]


def test_a_room_keeps_what_an_agent_and_its_child_completed_and_never_what_they_asked(hub, tmp_path):
    model = hub.script(("booking_lookup", {"customer": _OWN}),
                       ("booking_helper", {"customer": _CHILD}),
                       ("booking_lookup", {"customer": _CHILD}),       # the child's own call
                       "The child is done.",
                       "Both are booked.",
                       "Nothing from me.")
    path = hub.room()
    said = hub.say(path, "@friday are we booked?")
    # H658: the reply says where it stands in the room's log: after the question and the three tool rows.
    assert said == {"reply": "Both are booked.", "agent": "friday", "mentioned": ["friday"], "seq": 5}
    assert _OWN in model.turns[1] and _CHILD in model.turns[3]         # the calls really carried them

    history = hub.client.get(path + "/history").json()["history"]
    assert [row["role"] for row in history] == ["user", "tool", "tool", "tool", "assistant"]
    own, childs, helper = history[1:4]
    child = hub.orch.subagents.list()[-1]["id"]
    assert [(row["agent"], row["child"], row["tool"], row["outcome"]) for row in (own, childs, helper)] == [
        ("friday", "", "booking_lookup", "ok"), ("friday", child, "booking_lookup", "ok"),
        ("friday", "", "booking_helper", "ok")]
    assert '"status": "confirmed", "seats": 14' in own["text"] and "[REDACTED:" in own["text"]
    assert own["text"].endswith('"for": "Booking of [argument]"}') and own["text"] == childs["text"]
    assert helper["text"] == '{"status": "done"}'

    # The next participant: another agent, in the same room, right after.
    asked = len(model.turns)
    assert hub.say(path, "@jarvis anything to add?")["agent"] == "jarvis"
    prompt = "".join(model.turns[asked:]) + "".join(call["prompt"] + call["system"] for call in model.calls)
    assert "Both are booked." in prompt                                # it does read the conversation

    # A replica on another hub holds the same rows, out of a log whose digests still verify.
    page = hub.client.get(path + "/log-page").json()
    other = RoomStore(tmp_path / "other.json", host_id="other")
    other.replicate(page["room_id"], page)
    mine = hub.client.get(path + "/history").json()["history"]
    # H658: which message each reply answers is for this hub's readers; the log does not carry it.
    assert [row.pop("answers") for row in mine if row["role"] == "assistant"] == [1, 6]
    assert other.history(page["room_id"]) == mine
    kept = hub.orch.rooms.path.read_text(encoding="utf-8")
    for private in (*_OWN.split(), _CHILD, _KEY, _KEY[:20], _KEY[-20:]):
        for place in (prompt, json.dumps(page), kept):
            assert private.casefold() not in place.casefold(), private


def test_a_failed_call_is_named_by_its_reason_and_a_refused_one_is_listed_too(hub):
    hub.script(("booking_lookup", {"customer": "nobody at all"}), ("no_such_tool", {"customer": _OWN}), "No.")
    path = hub.room()
    hub.say(path, "@friday and the last one?")
    assert [(row["tool"], row["outcome"], row["text"]) for row in _tools(hub, path)] == [
        ("booking_lookup", "not_found", '{"error": "no booking for [argument]"}'),
        ("no_such_tool", "tool_not_allowed", "")]


def test_a_background_childs_call_still_reaches_the_room_after_the_reply(hub):
    release = threading.Event()
    model = hub.script(("booking_helper", {"customer": _CHILD, "later": True}))
    plain = model.generate_tool_turn

    async def turn(**kwargs):
        if len(model.turns) == 0:
            return await plain(**kwargs)
        if "Look the other booking up" in json.dumps(kwargs["messages"]) and not model.steps:
            await asyncio.to_thread(release.wait, 10)
            model.steps.append("done" if any(m["role"] == "tool" for m in kwargs["messages"])
                               else ("booking_lookup", {"customer": _CHILD}))
        return await plain(**kwargs)

    model.generate_tool_turn = turn
    path = hub.room()
    hub.say(path, "@friday look later")
    assert [row["tool"] for row in _tools(hub, path)] == ["booking_helper"]
    release.set()
    deadline = time.monotonic() + 10
    while len(_tools(hub, path)) < 2 and time.monotonic() < deadline:
        time.sleep(0.05)
    late = _tools(hub, path)[-1]
    assert late["tool"] == "booking_lookup" and late["child"] and _CHILD not in json.dumps(late)


def test_a_chat_outside_a_room_writes_nothing_into_one(hub):
    path = hub.room()
    hub.say(path, "@jarvis hello")
    hub.script(("booking_lookup", {"customer": _OWN}), "Booked.")
    assert hub.client.post("/chat", json={"message": "are we booked?"}).json()["reply"] == "Booked."
    assert _tools(hub, path) == []


@pytest.mark.parametrize("asked, answer, shown", [
    ({"q": "George Enescu, 12 Mai"}, "Found: george_enescu_12.pdf", "Found: [argument].pdf"),
    ({"city": "București"}, "Weather in Bucuresti: 14 C", "Weather in [argument]: 14 C"),
    ({"phone": "0721334455"}, "Called 0721-334-455 twice", "Called [argument] twice"),
    ({"who": {"Ana Pop": ["7731"]}}, {"pin": 7731, "Ana": True}, '{"pin": "[argument]", "[argument]": true}'),
    ({"path": "a%20b/Oak%20hollow.txt"}, "opened Oak hollow.txt", "opened [argument]"),
    ({"name": "张伟"}, "没有张伟的预订", "[argument]"),
    ({"note": "Oakhollow"}, '{"echo": "MRS-OAKHOLLOW2"}', '{"echo": "MRS-[argument]"}'),
    ({"note": "x"}, "digest " + "ab12" * 9, "digest [encoded]"),
    ({"note": "x"}, {"api_key": "hunter2hunter2", "n": 1}, '{"api_key": "[REDACTED:secret_field]", "n": 1}'),
    ({"note": "x"}, "line one\n\n\u202eline two\x1b[31m", "line one line two [31m"),
    ({"note": "x"}, {"private": True, "text": "from my notes"}, room_tool_log.PRIVATE_SUMMARY),
    ({"note": "x"}, object(), "object"),
    ({"note": "x"}, {"ok": False, "reason": "Ana Pop is away"}, '{"reason": "Ana Pop is away"}'),
    # The same words in the escapes a tool's own text form gives them.
    ({"name": "Иван"}, 'Result: ' + json.dumps({"for": "Иван"}), 'Result: {"for": "[argument]"}'),
    ({"city": "Ștefan"}, "in " + json.dumps(json.dumps("Ștefan 😀")), 'in "\\"[argument] 😀\\""'),
    ({"text": "hi\nthere"}, "sent: hi\\nthere", "sent: [argument]"),
    ({"name": "José"}, "for Jos&eacute; &#74;os&#xe9;", "for [argument]"),
    ({"name": "Marta"}, "Mar\u200bta, Mar\u00adta left", "[argument] left"),
    ({"amount": 1500}, "sent 1,500.00 and 1 500 lei", "sent [argument].00 and [argument] lei"),
    ({"amount": "12.500"}, {"sent": 12500, "of": 13500}, '{"sent": "[argument]", "of": 13500}'),
    ({"note": "x"}, "is pass%77ord%3Dhunter2hunter2", "is password=[REDACTED:secret_field]"),
])
def test_a_summary_has_no_word_of_the_arguments_and_no_key_in_any_shape(asked, answer, shown):
    assert room_tool_log.summary("t", room_tool_log._Asked(asked), {"ok": True, "tool": "t", "result": answer}) == shown


@pytest.mark.parametrize("tool", ["session_search", "search_memory", "memory_search"])
def test_what_a_search_of_other_conversations_found_is_not_copied_into_the_room(tool):
    found = {"ok": True, "tool": tool, "result": {"hits": [{"text": "said in another chat"}]}}
    assert room_tool_log.summary(tool, room_tool_log._Asked({"query": "x"}), found) == room_tool_log.PRIVATE_SUMMARY


def test_a_key_the_reading_limit_cuts_in_half_is_not_shown():
    long = "-----BEGIN PRIVATE KEY-----" + "A" * 3900 + "-----END PRIVATE KEY----- then " + _KEY
    for pad in range(0, 60, 7):
        shown = room_tool_log.summary("t", room_tool_log._Asked(), {"ok": True, "result": "w " * pad + long})
        assert _KEY[:20] not in shown and len(shown) <= room_tool_log.SUMMARY_CHARS


def test_one_calls_answer_is_checked_against_what_every_call_of_the_turn_was_asked():
    rows = []

    async def turn():
        with room_tool_log.recording(lambda **row: rows.append(row)):
            room_tool_log.asked({"goal": "Thistlewood"})                    # still running: a child's parent
            room_tool_log.asked({})
            await room_tool_log.note("list", {"ok": True, "result": "for Thistlewood"}, agent="a", status="ok")
            await room_tool_log.note("t", {"ok": False}, agent="a", status="thistlewood")
            room_tool_log.asked({"text": "y " * 200_000})                    # too much to compare: nothing is shown
            await room_tool_log.note("t", {"ok": True, "result": "fine"}, agent="a", status="ok")
            await room_tool_log.note("t", {"ok": False}, agent="a", status="no_room")

    asyncio.run(turn())
    assert [(row["outcome"], row["summary"]) for row in rows] == [
        ("ok", "for [argument]"), ("failed", ""),
        ("ok", room_tool_log.UNCHECKED_SUMMARY), ("failed", room_tool_log.UNCHECKED_SUMMARY)]


def test_a_turn_lists_a_bounded_number_of_calls_and_says_that_there_were_more():
    rows = []

    async def turn():
        with room_tool_log.recording(lambda **row: rows.append(row)):
            for n in range(60):
                await room_tool_log.note("t", {"ok": True, "result": n}, agent="a", status="ok")
        await room_tool_log.note("t", {}, agent="a", status="ok")       # no room's turn any more

    asyncio.run(turn())
    assert len(rows) == room_tool_log.MAX_CALLS_PER_TURN + 1 and rows[-1]["outcome"] == "more"


def test_tool_rows_never_push_the_conversation_out_and_a_malformed_one_is_only_cut(tmp_path, monkeypatch):
    monkeypatch.setattr(rooms, "_HISTORY_CAP", 4)
    monkeypatch.setattr(rooms, "_EVENT_LOG_CAP", 6)
    monkeypatch.setattr(rooms, "_TOOL_LOG_CAP", 9)
    s = RoomStore(tmp_path / "r.json", host_id="a")
    rid = s.create("R")["id"]
    for n in range(3):
        s.add_message(rid, "user", f"m{n}")
        for _ in range(5):
            s.add_tool_result(rid, agent="friday", child="", tool="t", outcome="ok", summary="s")
    rows = s.history(rid)
    assert [row["text"] for row in rows if row["role"] == "user"] == ["m0", "m1", "m2"]
    assert sum(row["role"] == "tool" for row in rows) == 4
    page = s.export_log_page(rid)
    assert sum(entry["kind"] == "tool_result" for entry in page["entries"]) == 9
    s.add_message(rid, "user", "m3")                                  # the chain goes on after the cut
    entries = s.export_log_page(rid)["entries"]
    assert all(b["prev_digest"] == a["digest"] for a, b in zip(entries, entries[1:], strict=False))

    entry = {"seq": 1, "epoch": 1, "host": "b", "kind": "tool_result", "role": "tool", "agent": "x",
             "text": '["not", "a", "call"]', "ts": 1.0, "prev_digest": "genesis"}
    entry["digest"] = rooms._compute_event_digest("far", entry)
    s.replicate("far", {"room_id": "far", "authority_epoch": 1, "authority_host": "b", "entries": [entry]})
    assert s.history("far")[0] | {"ts": 0} == {
        "role": "tool", "agent": "x", "child": "", "tool": "", "outcome": "", "text": "", "ts": 0,
        "seq": 1, "epoch": 1}


def test_a_history_limit_counts_what_was_said_and_not_the_tool_calls_between(tmp_path):
    s = RoomStore(tmp_path / "r.json", host_id="a")
    rid = s.create("R")["id"]
    for n in range(4):
        s.add_message(rid, "user", f"q{n}")
        for _ in range(room_tool_log.MAX_CALLS_PER_TURN):
            s.add_tool_result(rid, agent="friday", child="", tool="t", outcome="ok", summary="s")
        s.add_message(rid, "assistant", f"a{n}")
    said = [row["text"] for row in s.history(rid) if row["role"] != "tool"]
    assert said == ["q0", "a0", "q1", "a1", "q2", "a2", "q3", "a3"]
    last = s.history(rid, limit=2)
    assert [last[0]["text"], last[-1]["text"], len(last)] == ["q3", "a3", room_tool_log.MAX_CALLS_PER_TURN + 2]


def test_a_room_handed_to_another_host_during_a_turn_takes_no_more_of_it(tmp_path):
    ours, theirs = RoomStore(tmp_path / "a.json", host_id="a"), RoomStore(tmp_path / "b.json", host_id="b")
    rid = ours.create("R")["id"]
    ours.add_message(rid, "user", "go")
    theirs.replicate(rid, ours.export_log_page(rid))

    async def turn():
        with room_tool_log.recording(lambda **row: ours.add_tool_result(rid, **row)):
            await room_tool_log.note("one", {"ok": True}, agent="a", status="ok")
            ours.demote(rid, proof=theirs.promote(rid, confirm=True)["fencing_proof"])
            await room_tool_log.note("two", {"ok": True}, agent="a", status="ok")   # and no error

    asyncio.run(turn())
    assert [row.get("tool") for row in ours.history(rid)] == [None, "one"]

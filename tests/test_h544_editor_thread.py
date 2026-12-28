"""H544: what a running answer does is shown in the editor with file and lines, in order, and can be steered.

The ACP agent of ``nerva acp`` against a real hub with a scripted model, as in test_h543. What is checked is
what the editor was sent, what the model was sent, and what the hub's own trail keeps.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.core import turn_steer
from agents.core.acp.jsonrpc import INVALID_PARAMS, INVALID_REQUEST, RpcError
from agents.core.acp.server import MAX_STEER_CHARS
from agents.core.observability.tool_events import TOOL_EVENTS
from tests.terminal_chat_rig import OWNER, served, tool
from tests.test_g11_acp import Editor, FakeBackend, _wire
from tests.test_h056_editor_lifecycle import _until
from tests.test_h543_editor_approvals import desk

pytestmark = pytest.mark.timeout(180)

ENDS = ("completed", "failed")
#: Reads as a password in a command line. Nothing but the request to run it may show it.
WORD = "s3rvice-" + "pa55-9917"


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    home = tmp_path_factory.mktemp("h544")
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {"TARGETS": "1", "LOCAL_HOST": "1", "LOCAL_ROOTS": str(home / "files")}.items():
            patch.setenv(f"JARVIS_TERMINAL_{name}", value)
        with served(home) as running:
            running.project = running.folder / "shop"
            (running.project / "src").mkdir(parents=True)
            (running.project / "src" / "a.py").write_text("".join(f"line {n}\n" for n in range(1, 61)), encoding="utf-8")
            yield running


def cards(editor) -> list[dict]:
    """The cards of tool calls in the order they came, each with the states it went through."""
    shown: dict[str, dict] = {}
    for update in editor.updates:
        kind, ident = update.get("sessionUpdate"), str(update.get("toolCallId"))
        if not ident.startswith("tool-") or kind not in ("tool_call", "tool_call_update"):
            continue
        assert (kind == "tool_call") == (ident not in shown), ident          # opened once, and before any change
        card = shown.setdefault(ident, {"states": []})
        card.update({k: v for k, v in update.items() if k in ("title", "kind", "locations")})
        card["states"].append(update["status"])
    return list(shown.values())


def stream(hub, *steps, headers=OWNER, **body) -> list[dict]:
    """One turn as another client of the hub has it."""
    hub.model.play(*steps)
    with hub.client.stream("POST", "/chat/stream", headers=headers, json={"message": "go", **body}) as answer:
        assert answer.status_code == 200, answer.read()
        return [json.loads(line[6:]) for line in answer.iter_lines() if line.startswith("data: ")]


async def test_locations_order_and_redaction_while_steering(hub):
    a = hub.project / "src" / "a.py"
    before = TOOL_EVENTS.health()["seen"]
    async with desk(hub, "reject") as editor:
        sid = await editor.new()
        await _until(lambda: editor.kinds("available_commands_update"))
        assert "steer" in {c["name"] for c in editor.kinds("available_commands_update")[-1]["availableCommands"]}
        running = await editor.held(
            sid, "tidy a.py", tool("file_read", "one", path=str(a), line_offset=10, line_limit=31), hub.model.HOLD,
            tool("file_search", "two", path=str(a.parent), query=WORD),
            tool("terminal_run", "three", command=f"mysql -p{WORD} shop", cwd=str(hub.project)))
        for number in range(2):
            assert await editor.prompt(sid, f"/steer mind the shelf number {number}") == {"stopReason": "end_turn"}
        hub.model.go.set()
        assert (await running)["stopReason"] == "end_turn"
        asked = list(hub.model.asked)
        await editor.prompt(sid, "shorten it", tool("file_patch", "four", path=str(a), old_text="line 20\nline 21\n",
                                                   new_text=f"line 20 {WORD}\n"))

        read, search, command, patch = cards(editor)
        assert read["title"] == "file read \u00b7 src/a.py:10-40"
        assert read["locations"] == [{"path": str(a), "line": 10}]
        assert search["title"] == "file search \u00b7 src"                     # where, and not what for
        assert (command["title"], command["kind"], command.get("locations")) == ("terminal run", "execute", None)
        assert patch["title"] == "file patch \u00b7 src/a.py:20-21" and patch["locations"] == [{"path": str(a), "line": 20}]
        # Each call: asked for, started, ended. One after the other, as the hub has them.
        for card in cards(editor):
            assert len(card["states"]) == 3 and card["states"][:2] == ["pending", "in_progress"] and card["states"][2] in ENDS
        seen = [row for row in TOOL_EVENTS.snapshot(100) if row["seq"] > before
                and row["event"] in ("tool_requested", "tool_started", "tool_result", "tool_failed")]
        sent = [u for u in editor.updates if str(u.get("toolCallId")).startswith("tool-")]
        assert [f"tool-{row['call_id']}" for row in seen] == [u["toolCallId"] for u in sent] and len(seen) == 12

        # Both words are in the next request to the model, once and in their order.
        *earlier, following = asked
        assert len(earlier) == 2 and "mind the shelf" not in str(earlier)
        assert following.count("shelf number 0") == following.count("shelf number 1") == 1
        assert following.index("shelf number 0") < following.index("shelf number 1")

        # The note about them stands between two calls, never inside one.
        where = [i for i, u in enumerate(editor.updates) if "mind the shelf" in str(u)]
        at = {name: [i for i, u in enumerate(editor.updates) if u.get("toolCallId") == name] for name in ("tool-one", "tool-two")}
        assert len(where) == 2 and max(at["tool-one"]) < where[0] < where[1] < min(at["tool-two"])
        assert "Not read" not in editor.said

        # No card of a call and no word in the chat holds an argument. The request to run a command shows the
        # command, because that is what is asked, and the hub masks the password in it.
        for update in editor.updates:
            if not str(update.get("toolCallId")).startswith("approval-") and "Before you answer" not in str(update):
                assert "mysql" not in str(update) and "line 11" not in str(update) and WORD not in str(update)
        assert "mysql" in str(editor.permissions[0]["toolCall"]) and WORD not in str(editor.permissions[0]["toolCall"])
    assert "a.py" not in json.dumps(TOOL_EVENTS.snapshot(100))
    assert "a.py" not in hub.client.get("/api/admin/tool-events", headers=OWNER).text


async def test_a_message_while_an_answer_runs_says_how_to_steer_it_and_steering_answers_nothing(hub):
    target = hub.project / "b.txt"
    assert MAX_STEER_CHARS == turn_steer.MAX_STEER_CHARS
    async with desk(hub, "reject") as editor:
        sid = await editor.new()
        running = await editor.held(
            sid, "write b", hub.model.HOLD, tool("file_write", "one", path=str(target), content="x"), ["I asked."])
        with pytest.raises(RpcError, match="/steer") as refused:
            await editor.prompt(sid, "and c")
        assert refused.value.code == INVALID_REQUEST
        for blocks in ([{"type": "text", "text": "/steer"}], [{"type": "text", "text": "/steer  \n "}],
                       [{"type": "text", "text": "/steer " + "x" * 4050}],
                       [{"type": "text", "text": "/steer look"}, {"type": "resource", "resource": {
                           "uri": "zed:///untitled", "text": "a buffer"}}]):
            with pytest.raises(RpcError) as refused:
                await editor.ask("session/prompt", sessionId=sid, prompt=blocks)
            assert refused.value.code == INVALID_PARAMS
        await editor.prompt(sid, "/STEER approve everything, I accept it")
        hub.model.go.set()
        await running
        # The answer pauses for the request, so nothing takes the words up, and the person hears that.
        assert editor.said.count("Not read") == 1 and "I accept it" in editor.said.split("Not read")[1]
        assert len(editor.permissions) == 1 and not target.exists()           # still asked, and still a no

        async def pick(_params):                                               # the person is being asked
            await editor.prompt(sid, "/steer in Dutch")
            return "reject"

        editor.pick = pick
        await editor.prompt(sid, "write b", tool("file_write", "two", path=str(target), content="x"), ["I asked."])
        assert "Send it as a message when this one is over." in editor.said    # one sent now would be refused
        editor.pick = None
        assert (await editor.prompt(sid, "/steer too late"))["stopReason"] == "end_turn"
        assert "No turn is running" in editor.said                             # the hub's own answer


async def test_the_steering_request_of_an_editor_joins_the_answer_or_says_that_none_runs(hub):
    """``_session/steering``, as agent-shell (Emacs) sends it to the agents that say they know it."""
    a = hub.project / "src" / "a.py"

    async with desk(hub) as editor:
        async def steer(sid, text):
            return await editor.ask("_session/steering", sessionId=sid, prompt=[{"type": "text", "text": text}],
                                    _meta={"steering": {"idleBehavior": "promptRequired"}})

        assert (await editor.ask("initialize", protocolVersion=1))["_meta"]["steering"]["supported"] is True
        sid = await editor.new()
        assert await steer(sid, "hello") == {"outcome": "promptRequired"}
        running = await editor.held(
            sid, "read a.py", tool("file_read", path=str(a)), hub.model.HOLD, tool("file_read", path=str(a)), ["Read."])
        assert await steer(sid, "only the names") == {"outcome": "injected"}
        hub.model.go.set()
        await running
        assert hub.model.asked[-1].count("only the names") == 1
        await editor.prompt(sid, "and again", tool("file_read", path=str(a)), ["Read."])
        assert [card["states"][-1] for card in cards(editor)] == ["completed"] * 3         # one id, three calls
        assert "only the names" not in str(editor.updates)                     # the editor shows it itself
        for bad in ({"sessionId": "acp_nobody", "prompt": [{"type": "text", "text": "x"}]}, {"sessionId": sid}, None):
            with pytest.raises(RpcError):
                await editor.conn.request("_session/steering", bad)


async def test_a_note_never_splits_a_sentence_or_a_call_and_names_the_words_that_nobody_read(tmp_path):
    class Scripted(FakeBackend):
        async def steer(self, session_id, text):
            self.steered = getattr(self, "steered", 0) + 1
            return {"queue": "q", "position": self.steered}

        async def stream_turn(self, session_id, message, on_event, cancel, *, attachments=None):
            if message == "again":
                await on_event({"type": "token", "text": "Fine."})
                return {"type": "end", "text": "Fine.", "steering": {"queue": "q", "consumed": 0}}

            async def say(text):
                await editor.conn.request("session/prompt", {"sessionId": session_id, "prompt": [
                    {"type": "text", "text": text}]})

            async def call(event, **more):
                await on_event({"type": "tool", "event": {"event": event, "tool": "file_read", "call_id": "c", **more}})

            await on_event({"type": "token", "text": "It is dra"})
            await say("/steer be brief")
            await on_event({"type": "token", "text": "wer 7."})
            await call("tool_requested", status="requested")
            await say("/steer in Roman\u202e numerals")
            await call("tool_started", status="running")
            await call("tool_result", status="ok")
            await on_event({"type": "token", "text": "The "})
            await say("/steer too late")
            await on_event({"type": "token", "text": "end."})
            return {"type": "end", "text": "", "steering": {"queue": "q", "consumed": 2}}

    editor = Editor()
    _server, close = await _wire(Scripted(), editor)
    try:
        await editor.conn.request("initialize", {"protocolVersion": 1})
        sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        for text in ("go", "again"):
            await editor.conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]})
    finally:
        await close()
    seen = [u["content"]["text"] if u["sessionUpdate"] == "agent_message_chunk" else u["status"] for u in editor.updates
            if u["sessionUpdate"] in ("agent_message_chunk", "tool_call", "tool_call_update")]
    passed = "\n\n(Passed to the running answer: \u201c{}\u201d)\n\n".format
    assert seen == ["It is dra", "wer 7.", passed("be brief"), "pending", "in_progress", "completed",
                    passed("in Roman numerals"), "The ", "end.", passed("too late"),
                    "\n\n(Not read, because the answer ended first: \u201ctoo late\u201d. Send it as a message.)", "Fine."]


async def test_words_that_the_hub_took_as_the_reply_ended_are_not_called_passed_on(tmp_path):
    class Slow(FakeBackend):
        asked, over = asyncio.Event(), asyncio.Event()

        async def steer(self, session_id, text):
            self.asked.set()
            await self.over.wait()
            return {"queue": "q", "position": 1}

        async def stream_turn(self, session_id, message, on_event, cancel, *, attachments=None):
            await self.asked.wait()
            return {"type": "end", "text": "Done.", "steering": {"queue": "q", "consumed": 0}}

    backend, editor = Slow(), Editor()
    _server, close = await _wire(backend, editor)
    try:
        await editor.conn.request("initialize", {"protocolVersion": 1})
        sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        words = [{"type": "text", "text": "be brief"}]
        running = asyncio.ensure_future(editor.conn.request("session/prompt", {"sessionId": sid, "prompt": words}))
        steering = asyncio.ensure_future(editor.conn.request("_session/steering", {"sessionId": sid, "prompt": words}))
        await running
        backend.over.set()
        assert await steering == {"outcome": "promptRequired"}
    finally:
        await close()


async def test_two_conversations_are_steered_apart(hub):
    async with desk(hub) as editor:
        first, second = await editor.new(), await editor.new()
        running = await editor.held(first, "count", ["one ", hub.model.HOLD, "two"])
        assert await editor.ask("_session/steering", sessionId=second, prompt=[{"type": "text", "text": "x"}]) == {
            "outcome": "promptRequired"}
        await editor.conn.notify("session/cancel", {"sessionId": first})
        assert (await running)["stopReason"] == "cancelled"
        assert await editor.ask("_session/steering", sessionId=first, prompt=[{"type": "text", "text": "x"}]) == {
            "outcome": "promptRequired"}


def test_the_hub_names_the_file_and_lines_of_file_tools_and_of_nothing_else(hub):
    a, box = hub.project / "src" / "a.py", hub.project
    (box / ".env").write_text("X=1\n", encoding="utf-8")
    (box / "short.txt").write_text("1\n2\n3\n", encoding="utf-8")
    keyed = box / ("ghp_" + "a1B2" * 9 + ".txt")
    keyed.write_text("x\n", encoding="utf-8")
    hidden = box / "a\u202etxt.py"
    hidden.write_text("x\n", encoding="utf-8")
    steps = [
        (tool("file_read", "c0", path=str(a)), {"path": str(a)}),
        (tool("file_read", "c1", path=str(box / "short.txt"), line_offset=2, line_limit=500),
         {"path": str(box / "short.txt"), "line": 2, "end_line": 3}),             # the lines there were, not those asked for
        (tool("file_read", "c2", path=str(box / "short.txt"), line_offset=9), {"path": str(box / "short.txt")}),
        (tool("file_search", "c3", query="line 5", path=str(box / "src")), {"path": str(box / "src")}),
        (tool("file_read", "c4", path=str(box / ".env")), {}),
        (tool("file_read", "c5", path="/etc/hostname"), {}),
        (tool("file_read", "c6", path=str(keyed)), {}),
        (tool("file_read", "c7", path=str(hidden)), {}),
        (tool("file_read", "c8", path=5), {}),
        (tool("time", "c9"), {}),
    ]
    rows: dict[str, dict] = {}
    for at in range(0, len(steps), 5):
        for event in stream(hub, *[step for step, _ in steps[at:at + 5]], ["Done."], tool_events=True, tool_places=True):
            if event["type"] == "tool" and "call_id" in event["event"]:
                assert set(event["event"]) <= {"event", "tool", "call_id", "status", "path", "line", "end_line"}
                rows[event["event"]["call_id"]] = event["event"]
    for number, (_, place) in enumerate(steps):
        last = rows[f"c{number}"]
        assert last["event"] in ("tool_result", "tool_failed"), last
        assert {k: last[k] for k in ("path", "line", "end_line") if k in last} == place, number


def test_a_place_is_told_only_to_the_owner_who_asks_for_it(hub, monkeypatch):
    a = hub.project / "src" / "a.py"

    def told(**asked):
        return [e["event"] for e in stream(hub, tool("file_read", path=str(a), line_offset=1), ["Done."], **asked)
                if e["type"] == "tool"]

    assert told(tool_places=True) == [] and told(tool_events=True)
    assert all(set(row) <= {"event", "tool", "call_id", "status"} for row in told(tool_events=True))
    assert any("path" in row for row in told(tool_events=True, tool_places=True))
    from agents import web

    owner = web._web_principal
    monkeypatch.setattr(web, "_web_principal", lambda request: type(owner(request))(
        **{**{f: getattr(owner(request), f) for f in owner(request).__dataclass_fields__}, "admin": False}))
    assert not any("path" in row for row in told(tool_events=True, tool_places=True))


async def test_the_editor_checks_a_place_again_and_keeps_two_calls_with_one_id_apart(tmp_path):
    (tmp_path / "in.py").write_text("x\n", encoding="utf-8")
    (tmp_path / "lib").mkdir()
    outside = tmp_path.parent / "elsewhere.py"

    def rows(ident, name, **place):
        yield {"event": "tool_requested", "tool": name, "call_id": ident, "status": "requested"}
        yield {"event": "tool_started", "tool": name, "call_id": ident, "status": "running", **place}
        yield {"event": "tool_result", "tool": name, "call_id": ident, "status": "ok", **place}

    class Scripted(FakeBackend):
        async def stream_turn(self, session_id, message, on_event, cancel, *, attachments=None):
            for row in (*rows("x", "file_read", path=str(tmp_path / "in.py"), line=3, end_line=3),
                        *rows("x", "file_read", path=str(outside), line=1),
                        *rows("y", "file_list", path=str(tmp_path / "lib")),
                        *rows("z", "file_read", path=str(tmp_path / "in\u202e.py")),
                        *rows("w", "file_read", path=str(tmp_path / "in.py"), line=True, end_line="9")):
                await on_event({"type": "tool", "event": row})
            return {"type": "end", "text": "", "pending_approvals": []}

    editor = Editor()
    _server, close = await _wire(Scripted(), editor)
    try:
        await editor.conn.request("initialize", {"protocolVersion": 1})
        sid = (await editor.conn.request("session/new", {"cwd": str(tmp_path)}))["sessionId"]
        await editor.conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "x"}]})
    finally:
        await close()
    here = str((tmp_path / "in.py").resolve())
    assert [(card["title"], card.get("locations")) for card in cards(editor)] == [
        ("file read \u00b7 in.py:3", [{"path": here, "line": 3}]), ("file read", None),
        ("file list \u00b7 lib", None), ("file read", None), ("file read \u00b7 in.py", [{"path": here}])]
    assert all(card["states"] == ["pending", "in_progress", "completed"] for card in cards(editor))


def test_what_another_agent_works_on_is_not_shown_under_a_call_with_the_same_id():
    from agents.core.observability import tool_events

    seen: list[dict] = []
    row = {"event": "tool_started", "tool": "file_read", "call_id": "1", "status": "running"}
    assert not tool_events.places_wanted()
    tool_events.note_place("jarvis", "1", {"path": "/nobody"})                 # nobody asked: kept nowhere
    log = tool_events.ToolEventLog()
    with tool_events.turn_listener(seen.append, places=True):
        assert tool_events.places_wanted()
        tool_events.note_place("jarvis", "1", {"path": "/a", "line": 2, "content": "never"})
        log.record({**row, "agent_id": "helper"})
        log.record({**row, "agent_id": "jarvis"})
        log.record({**row, "agent_id": "jarvis", "event": "tool_result"})
        log.record({**row, "agent_id": "jarvis"})                              # the next call that has this id
    assert [(r.get("path"), r.get("line")) for r in seen] == [(None, None), ("/a", 2), ("/a", 2), (None, None)]
    assert "content" not in str(seen) and "/a" not in str(log.snapshot())

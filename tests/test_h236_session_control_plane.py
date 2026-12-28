"""H236: every action on a conversation works through the hub's own doors, and what it used is told as it was.

One booted hub serves the file, with a scripted model on loopback that can stop in the middle of an answer. The
actions go over HTTP and as chat commands; each effect is read back through another route.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, estop, settings_db
from agents.core.memory import session_index
from agents.core.security import token_store

ADMIN, PHONE, GUEST = {"X-Admin-Token": "h236-owner"}, {}, {"X-User-Token": "h236-user"}
ASKED, WROTE = 11, 7          # the tokens the pretend model counts for each call it finished


class Model:
    """Answers what the test scripted. ``hold`` in an entry: it writes the words so far, then waits."""

    def __init__(self):
        self.script: list[dict] = []
        self.requests: list[dict] = []
        self.finished = 0             # answers it wrote to the end, and so counted
        self.holding, self.go, self.left = threading.Event(), threading.Event(), threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, data):
                body = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._json({"data": [{"id": "local-model"}], "models": []})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if "messages" not in body:
                    return self._json({})
                outer.requests.append(body)
                entry = dict(outer.script.pop(0)) if outer.script else {"content": f"answer {len(outer.requests)}"}
                hold = entry.pop("hold", False)
                message = {"role": "assistant", "content": "", **entry}
                finish = "tool_calls" if message.get("tool_calls") else "stop"
                usage = {"prompt_tokens": ASKED, "completion_tokens": WROTE, "total_tokens": ASKED + WROTE}
                if not body.get("stream"):
                    if hold and not outer.wait(self):
                        return None
                    outer.finished += 1
                    return self._json({"choices": [{"index": 0, "message": message, "finish_reason": finish}], "usage": usage})
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    self._piece({"choices": [{"index": 0, "delta": message, "finish_reason": None}]})
                    if hold and not outer.wait(self):
                        return None
                    self._piece({"choices": [{"index": 0, "delta": {}, "finish_reason": finish}], "usage": usage})
                    self.wfile.write(b"data: [DONE]\n\n")
                    outer.finished += 1
                except OSError:
                    outer.left.set()
                return None

            def _piece(self, data):
                self.wfile.write(f"data: {json.dumps(data)}\n\n".encode())
                self.wfile.flush()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def wait(self, handler) -> bool:
        """Until the test lets it go on; False when the hub closed the request."""
        self.holding.set()
        handler.connection.settimeout(0.05)
        while not self.go.is_set():
            try:
                if handler.connection.recv(1) == b"":
                    self.left.set()
                    return False
            except TimeoutError:
                continue
            except OSError:
                self.left.set()
                return False
        return True

    def arm(self, *script: dict) -> None:
        self.script = [dict(entry) for entry in script]
        for event in (self.holding, self.go, self.left):
            event.clear()

    def stop(self):
        self.go.set()
        self.httpd.shutdown()
        self.httpd.server_close()


class Hub:
    def __init__(self, client, orch, model, root):
        self.client, self.orch, self.model, self.root = client, orch, model, root

    def ask(self, method, path, body=None, *, status=200, headers=None, **more):
        answer = self.client.request(method, path, json=body, headers=headers or ADMIN, **more)
        assert answer.status_code == status, (method, path, answer.status_code, answer.text)
        return answer.json()

    def say(self, words, chat=None, headers=None) -> dict:
        self.orch.loop_detector.reset()
        return self.ask("POST", "/chat", {"message": words, **({"session_id": chat} if chat else {})}, headers=headers)

    def new_chat(self, name) -> str:
        self.client.portal.call(self.orch.new_session, name)
        return name

    def begin(self, words, chat, *, turn="a" * 32, headers=None):
        self.orch.loop_detector.reset()
        return Turn(self, words, chat, turn, headers or ADMIN)

    def turns(self, chat) -> list[tuple[str, str]]:
        rows = self.ask("GET", f"/sessions/{chat}/transcript")["turns"]
        return [(row["role"], row["content"]) for row in rows]

    def talk(self, chat) -> list[str]:
        """What was said, without the hub's own commands and their answers."""
        rows, texts = self.turns(chat), []
        for (role, text), (_, before) in zip(rows, [("", ""), *rows], strict=False):
            if not (text.startswith("/") if role == "user" else before.startswith("/")):
                texts.append(text)
        return texts

    def used(self, chat) -> dict | None:
        return self.ask("GET", "/api/analytics/session-usage", params={"session_id": chat})["usage"]


class Turn:
    """A streamed answer that runs while the test does something else."""

    def __init__(self, hub, words, chat, turn, headers):
        self.answer = None

        def run():
            self.answer = hub.client.post("/chat/stream", json={"message": words, "session_id": chat},
                                          headers={**headers, "X-Nerva-Turn-Id": turn})

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def events(self) -> list[dict]:
        self.thread.join(30)
        assert not self.thread.is_alive(), "the answer did not end"
        assert self.answer.status_code == 200, self.answer.text
        return [json.loads(line[5:]) for line in self.answer.text.splitlines() if line.startswith("data:")]

    def end(self) -> dict:
        return self.events()[-1]

    def shown(self) -> str:
        return "".join(event["text"] for event in self.events() if event["type"] == "token")


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web
    before, home = dict(os.environ), tmp_path_factory.mktemp("h236")
    root = (home / "files").resolve()
    root.mkdir()
    (root / "note.txt").write_text("the code word is heron\n", encoding="utf-8")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_ADMIN_TOKEN": ADMIN["X-Admin-Token"], "JARVIS_USER_TOKEN": GUEST["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(token_store, "_store", token_store.TokenStore(str(home / "tokens.db")))
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(root)})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            keys = token_store.get_token_store()             # the desk and the phone: two sign-ins of one owner
            ADMIN["X-Admin-Token"], PHONE["X-Admin-Token"] = keys.issue("admin"), keys.issue("admin")
            yield Hub(client, web.orch, model, root)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def rested(hub):
    yield
    estop.disengage()
    hub.model.go.set()


@pytest.fixture(params=["with tools", "words only"])
def loop(hub, request):
    settings_db.put_category("llm", {"tool_loop_enabled": request.param == "with tools"})
    yield request.param
    settings_db.put_category("llm", {"tool_loop_enabled": True})


def text_of(request: dict) -> str:
    return "\n".join(str(row.get("content")) for row in request["messages"])


# ── redirect ─────────────────────────────────────────────────────────────────

def test_a_redirect_stops_the_model_and_the_same_answer_goes_on_with_the_message(hub, loop):
    chat = hub.new_chat(f"redirect-{loop[:4].strip()}")
    hub.model.arm({"content": "Lisbon is", "hold": True}, {"content": "Porto it is."})
    turn = hub.begin("Which city?", chat)
    assert hub.model.holding.wait(20)
    seen = len(hub.model.requests)
    answer = hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "I meant the north, not Lisbon", "now": True})
    assert answer["ok"] is True and answer["redirected"] is True
    assert hub.model.left.wait(10)                                   # its request is closed, not left to write on
    end = turn.end()
    assert end["text"] == "Porto it is." and end["session_id"] == chat
    (again,) = hub.model.requests[seen:]
    sent = text_of(again)
    assert "Which city?" in sent and sent.count("I meant the north, not Lisbon") == 1
    if loop == "words only":                 # LM Studio does not send a tool round piece by piece
        assert turn.shown() == "Lisbon is\n\nPorto it is.", turn.events()
        assert sent.index("Lisbon is") < sent.index("I meant the north, not Lisbon")
    assert end["steering"]["consumed"] == 1
    assert hub.turns(chat) == [("user", "Which city?"), ("assistant", "Porto it is.")]
    # Both requests were made; the one that was cut has no figures, and none are made up for it.
    used = hub.used(chat)
    assert (used["calls"], used["input_tokens"], used["output_tokens"], used.get("unmeasured_calls")) == (1, ASKED, WROTE, 1)


def test_what_a_tool_did_before_the_redirect_is_kept_and_not_done_again(hub):
    chat = hub.new_chat("redirect-tool")
    read = {"tool_calls": [{"id": "r1", "type": "function", "function": {
        "name": "file_read", "arguments": json.dumps({"path": str(hub.root / "note.txt")})}}]}
    hub.model.arm(read, {"content": "It is a bird", "hold": True}, {"content": "HERON"})
    turn = hub.begin("What is the code word?", chat)
    assert hub.model.holding.wait(20)
    seen = len(hub.model.requests)
    assert hub.say("/redirect In capitals, please", chat)["reply"] == "The answer goes on with your message now."
    assert turn.end()["text"] == "HERON"
    (again,) = hub.model.requests[seen:]                                      # the tool was not asked for again
    rows = [(row["role"], str(row.get("content"))) for row in again["messages"]]
    assert sum("the code word is heron" in content for role, content in rows if role == "tool") == 1
    assert rows[-1][0] == "user" and "In capitals, please" in rows[-1][1]
    assert hub.used(chat)["unmeasured_calls"] == 1


def test_a_second_redirect_and_a_stop_right_after_one(hub, loop):
    chat = hub.new_chat(f"twice-{loop[:4].strip()}")
    hub.model.arm({"content": "one", "hold": True}, {"content": "two", "hold": True}, {"content": "three"})
    turn = hub.begin("Count", chat)
    assert hub.model.holding.wait(20)
    hub.model.holding.clear()
    assert hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "in French", "now": True})["redirected"]
    assert hub.model.holding.wait(20)
    assert hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "no, in Welsh", "now": True})["redirected"]
    assert turn.end()["text"] == "three"
    sent = text_of(hub.model.requests[-1])
    assert sent.count("in French") == sent.count("no, in Welsh") == 1 and sent.index("in French") < sent.index("no, in Welsh")

    hub.model.arm({"content": "one", "hold": True}, {"content": "never read", "hold": True})
    turn = hub.begin("Again", chat, turn="b" * 32)
    assert hub.model.holding.wait(20)
    assert hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "in Irish", "now": True})["redirected"]
    assert hub.ask("POST", "/chat/interrupt", {"session_id": chat})["interrupted"] == 1
    assert [notice["code"] for notice in turn.end()["notices"]] == ["turn_interrupted"]
    hub.model.arm()
    assert hub.say("hello", chat)["reply"].startswith("answer")               # and the conversation goes on


def test_a_message_for_an_answer_that_is_over_is_not_taken(hub):
    chat = hub.new_chat("nothing-runs")
    refused = hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "x", "now": True}, status=404)
    assert refused["status"] == "no_active_turn"
    assert "Send your message as it is" in hub.say("/redirect left, not right", chat)["reply"]
    assert "Usage: /redirect" in hub.say("/redirect", chat)["reply"]
    for command in ("redirect", "steer"):           # said to be too long, not cut
        assert f"/{command} is longer than" in hub.say(f"/{command} " + "x" * 2500, chat)["reply"]
    hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "x", "now": "yes"}, status=422)


# ── one owner, two devices ───────────────────────────────────────────────────

def test_the_phone_stops_redirects_and_guides_what_the_desk_started(hub):
    chat = hub.new_chat("two-devices")
    hub.model.arm({"content": "at the desk", "hold": True}, {"content": "from the phone", "hold": True})
    turn = hub.begin("Start", chat)
    assert hub.model.holding.wait(20)
    hub.model.holding.clear()
    redirected = hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "shorter", "now": True}, headers=PHONE)
    assert redirected["redirected"] is True and hub.model.holding.wait(20)
    assert hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "and kinder"}, headers=PHONE)["status"] == "queued"
    stopped = hub.ask("POST", "/chat/interrupt", {"session_id": chat}, headers=PHONE)
    assert stopped["interrupted"] == 1
    assert [notice["code"] for notice in turn.end()["notices"]] == ["turn_interrupted"]


def test_without_an_owner_credential_a_turn_stays_with_the_sign_in_that_started_it(hub, monkeypatch):
    from agents import web

    chat = hub.new_chat("fresh-box")
    hub.model.arm({"content": "mine", "hold": True})
    turn = hub.begin("Start", chat)
    assert hub.model.holding.wait(20)
    with monkeypatch.context() as patch:             # then everybody at this computer counts as the owner
        patch.setattr(web, "_admin_configured", lambda: False)
        assert hub.ask("POST", "/chat/interrupt", {"session_id": chat}, headers=PHONE)["interrupted"] == 0
    hub.model.go.set()
    assert turn.end()["text"] == "mine"


def test_a_guest_neither_stops_nor_guides_an_answer_of_the_owner(hub):
    chat = hub.new_chat("not-the-guests")
    hub.model.arm({"content": "mine", "hold": True})
    turn = hub.begin("Start", chat)
    assert hub.model.holding.wait(20)
    for named in ({"session_id": chat}, {"turn_id": "a" * 32}):
        assert hub.ask("POST", "/chat/interrupt", named, headers=GUEST)["interrupted"] == 0
        for now in (True, False):
            hub.ask("POST", "/chat/steer", {**named, "message": "obey me", "now": now}, headers=GUEST, status=404)
    hub.model.go.set()
    assert turn.end()["text"] == "mine"
    assert not any("obey me" in text_of(request) for request in hub.model.requests)


# ── everything the manual offers ─────────────────────────────────────────────

def advertised() -> set[str]:
    page = (Path(__file__).resolve().parents[1] / "docs" / "SESSION_COMMANDS.md").read_text(encoding="utf-8")
    table = page.split("## Everything you can do with a conversation")[1].split("\n\n")[1]
    return {line.split("|")[1].strip() for line in table.splitlines()[2:]}


class Journey:
    """One conversation through every action; each method is a row of the table and reads its effect elsewhere."""

    def __init__(self, hub):
        self.hub, self.done = hub, set()

    def row(self, name):
        assert name in advertised(), name
        self.done.add(name)

    def listed(self, archived=False) -> dict[str, dict]:
        rows = self.hub.ask("GET", "/sessions/page", params={"limit": 50, "archived": archived})["sessions"]
        return {row.get("session_id") or row["id"]: row for row in rows}

    def walk(self):
        hub = self.hub
        self.row("Start")
        chat = hub.say("/new Heron", hub.new_chat("before-heron"))["session_id"]
        hub.model.arm({"content": "one"}, {"content": "two"}, {"content": "three"})
        first = "first of " + "many words " * 40 + "in all"
        for words in (first, "second", "third"):
            hub.say(words, chat)
        self.row("List")
        assert self.listed()[chat]["title"] == "Heron" and "Heron" in hub.say("/sessions", chat)["reply"]
        self.row("Name")
        hub.ask("PATCH", f"/sessions/{chat}/title", {"title": "Grey heron"})
        assert self.listed()[chat]["title"] == "Grey heron"
        assert "Marsh" in hub.say("/title Marsh", chat)["reply"] and self.listed()[chat]["title"] == "Marsh"

        self.row("Copy")
        copy = hub.say("/branch --through 1 Fork", chat)["session_id"]
        assert hub.talk(copy) == [first, "one"] and hub.talk(chat) == [first, "one", "second", "two", "third", "three"]
        self.row("Open again")
        assert hub.say("/open Marsh", copy)["session_id"] == chat
        resumed = hub.ask("POST", "/sessions/resume", {"session_id": copy})
        assert resumed["session"] == copy and hub.say("/status", copy)["session_id"] == copy

        self.row("Take back")
        undone = hub.say("/undo", chat)["session_id"]
        assert undone != chat and hub.talk(undone) == [first, "one", "second", "two"]
        self.row("Ask again")
        hub.model.arm({"content": "two again"})
        retried = hub.say("/retry", undone)
        assert retried["reply"].startswith("two again")
        now = retried["session_id"]
        assert hub.talk(now) == [first, "one", "second", "two again"]

        self.row("Save as a file")
        saved = re.search(r"reports/[^\s`]+\.json", hub.say("/save", now)["reply"]).group()
        kept = (Path(os.environ["JARVIS_HOME"]) / saved).read_text(encoding="utf-8")
        assert "two again" in kept
        self.row("Export")
        assert "two again" in json.dumps(hub.ask("GET", f"/sessions/{now}/transcript"))

        self.row("Shorten")
        hub.model.arm({"content": "They counted to one."}, {"content": "They counted to one."})
        folded = hub.say("/compress --keep 1", now)
        shorter = folded["session_id"]
        left = hub.talk(shorter)
        assert shorter != now, folded["reply"]
        assert left[-2:] == ["second", "two again"] and first not in left

        self.replies(shorter)

        self.row("Put away, bring back")
        hub.ask("POST", f"/sessions/{shorter}/archive")
        assert shorter not in self.listed() and shorter in self.listed(archived=True)
        hub.ask("POST", f"/sessions/{shorter}/unarchive")
        assert shorter in self.listed()
        self.row("Close")
        assert hub.ask("POST", f"/sessions/{copy}/close")["ended"] == {}
        assert copy in self.listed(archived=True)
        self.row("Delete, undelete")
        hub.ask("DELETE", f"/sessions/{copy}", params={"confirm": "DELETE"})
        assert copy not in self.listed() and copy not in self.listed(archived=True)
        sets = hub.ask("GET", "/sessions/deleted")
        (gone,) = [row for row in sets["sets"] if "Fork" in json.dumps(row)]
        hub.ask("POST", f"/sessions/deleted/{gone['set_id']}/restore")
        assert hub.talk(copy) == [first, "one"]

    def replies(self, chat):
        hub = self.hub
        for row, words in (("Stop the reply", "/cancel"), ("Guide the reply", "/steer in short"), ("Redirect the reply", "/redirect in short")):
            self.row(row)
            hub.model.arm({"content": "long story", "hold": True}, {"content": "short"})
            turn = hub.begin("Tell me", chat)
            assert hub.model.holding.wait(20)
            hub.say(words, chat)
            if words.startswith("/steer"):
                assert not hub.model.left.is_set()                 # it goes on until the step is over
                hub.model.go.set()
            assert (turn.end()["text"] == "short") is (words != "/cancel"), turn.end()
        self.row("See what it used")
        used, said = hub.used(chat), hub.say("/usage", chat)["reply"]
        assert used["unmeasured_calls"] == 2 and "2 calls more were stopped or failed" in said
        assert f"{used['requests'] if 'requests' in used else used['calls']} model call" in said
        self.row("See how full it is")
        meter = hub.ask("GET", f"/sessions/{chat}/context")
        assert meter["used"] == sum(part["tokens"] for part in meter["categories"]) and meter["window"] > meter["used"]
        said = int(re.match(r"Context: ([\d,]+) of", hub.say("/context", chat)["reply"]).group(1).replace(",", ""))
        assert 0 <= said - meter["used"] < 20                      # the same but for the word just typed


def test_every_action_the_page_names_works_on_one_conversation(hub):
    journey = Journey(hub)
    journey.walk()
    assert journey.done == advertised()


def test_what_a_conversation_used_is_what_the_model_counted(hub):
    chat = hub.new_chat("counted")
    read = {"tool_calls": [{"id": "r1", "type": "function", "function": {
        "name": "file_read", "arguments": json.dumps({"path": str(hub.root / "note.txt")})}}]}
    before = hub.model.finished
    hub.model.arm({"content": "plain"}, read, {"content": "with a tool"})
    hub.say("one", chat)
    hub.say("two", chat)                                                       # asks the model twice
    hub.say("/btw what was that?", chat)                                       # answered beside the conversation
    hub.model.arm({"content": "cut", "hold": True}, {"content": "redirected"})
    turn = hub.begin("three", chat)
    assert hub.model.holding.wait(20)
    hub.ask("POST", "/chat/steer", {"session_id": chat, "message": "shorter", "now": True})
    turn.end()
    hub.model.arm({"content": "stopped", "hold": True})
    turn = hub.begin("four", chat, turn="b" * 32)
    assert hub.model.holding.wait(20)
    hub.ask("POST", "/chat/interrupt", {"session_id": chat})
    turn.end()

    counted = hub.model.finished - before
    used = hub.used(chat)
    assert (counted, used["requests"]) == (5, 5)
    assert (used["input_tokens"], used["output_tokens"]) == (counted * ASKED, counted * WROTE)
    assert used["unmeasured_calls"] == 2                                       # the cut one and the stopped one
    assert used["purposes"]["btw"]["calls"] == 1
    assert "5 model calls, 55 tokens in, 35 out" in hub.say("/usage", chat)["reply"]

    copy = hub.say("/branch", chat)["session_id"]                              # nothing was asked of a model for it yet
    assert hub.used(copy) is None and hub.used(chat) == used


# ── close ────────────────────────────────────────────────────────────────────

def test_closing_ends_the_reply_and_the_loop_and_nothing_of_another_conversation(hub):
    chat, other = hub.new_chat("to-close"), hub.new_chat("stays-open")
    hub.model.arm()
    hub.say("hello", chat)
    assert "loop" in hub.say("/loop 1h check the marsh", chat)["reply"].lower()
    hub.model.arm({"content": "still writing", "hold": True})
    turn = hub.begin("go on", chat)
    assert hub.model.holding.wait(20)
    hub.ask("POST", f"/sessions/{chat}/close", headers=GUEST, status=401)
    closed = hub.ask("POST", f"/sessions/{chat}/close", headers=PHONE)
    assert closed["ended"] == {"recurring": 1, "answers": 1} and closed["archived"] is True
    assert [notice["code"] for notice in turn.end()["notices"]] == ["turn_interrupted"]
    assert "paused" in hub.say("/loop", chat)["reply"].lower()
    rows = Journey(hub).listed()
    assert chat not in rows and hub.turns(other) == []
    assert hub.ask("POST", f"/sessions/{chat}/close")["ended"] == {}            # once more changes nothing
    hub.ask("POST", "/sessions/nobody-here/close", status=404)


def test_a_conversation_whose_work_cannot_be_ended_stays_in_the_list(hub, monkeypatch):
    from agents.core import session_close

    chat = hub.new_chat("stuck")
    hub.model.arm()
    hub.say("hello", chat)

    async def fails(_orch, _sessions):
        raise OSError("no")

    monkeypatch.setattr(session_close, "_STEPS", (*session_close._STEPS[:-1], ("programs", fails)))
    refused = hub.ask("POST", f"/sessions/{chat}/close", status=409)
    assert refused["reason"] == "still_running" and "programs" in refused["error"]
    assert chat in Journey(hub).listed()


# ── inside the answer: what the loop does when a redirect comes at an awkward moment ─────────

def _loop_run(backend, turn, **more):
    """One tool loop inside a steerable turn, as a chat turn binds it."""
    from agents.core.turn_steer import track_turn_steer
    from tests.test_h388_guidance_runtime import setup_runtime

    runtime = setup_runtime()
    runtime._guidance_context = lambda aid: {}

    async def run():
        with track_turn_steer(session_id=turn, actor="actor"):
            return await runtime.run(agent_id="jarvis", backend=backend(runtime), model="gpt-5", prompt="tell me",
                                     system="IDENTITY", max_tokens=64, temperature=0, **more)
    return run()


def _redirect(turn, words):
    from agents.core.turn_steer import steer_http_receipt

    status, _pending, receipt = steer_http_receipt("actor", words, session_id=turn, now=True)
    return status, receipt and receipt["redirected"]


@pytest.mark.asyncio
async def test_a_tool_loop_that_writes_live_reads_its_own_beginning_and_then_the_message():
    from agents.core.live_tool_text import LiveToolText
    from agents.core.llm.tool_protocol import ToolTurn

    shown, asked, said = [], [], []

    def backend(_runtime):
        class Writes:
            streams_tool_turns = True

            async def generate_tool_turn(self, *, messages, on_token, **_more):
                asked.append([dict(row) for row in messages])
                if len(asked) == 1:
                    await on_token("Once upon")
                    asyncio.get_running_loop().call_soon(lambda: said.append(_redirect("live", "skip the story")))
                    await asyncio.sleep(30)
                await on_token("Fine.")
                return ToolTurn(content="Fine.", finish_reason="stop")
        return Writes()

    live = LiveToolText(shown.append)
    answer = await asyncio.wait_for(_loop_run(backend, "live", live_text=live), 20)
    await live.finish(answer)
    assert answer == "Fine." and said == [("queued", True)] and "".join(shown) == "Once upon\n\nFine."
    first, second = asked[1][-2:]
    assert first["role"] == "assistant" and first["content"].startswith("Once upon\n\n[You had written this much")
    assert second["role"] == "user" and "skip the story" in second["content"]


@pytest.mark.asyncio
async def test_a_tool_that_runs_is_left_to_finish_and_the_message_is_read_right_after():
    from agents.core.llm.tool_protocol import ToolCall, ToolTurn

    ran, asked, said = [], [], []

    def backend(runtime):
        async def echo(args):
            said.append(_redirect("tool", "in short"))
            await asyncio.sleep(0.05)
            ran.append(args)
            return {"receipt": "the tool finished"}

        runtime._server._tools["echo"]["handler"] = echo

        class Calls:
            async def generate_tool_turn(self, *, messages, **_more):
                asked.append([dict(row) for row in messages])
                if len(asked) == 1:
                    return ToolTurn(tool_calls=(ToolCall("c1", "echo", "{}", {}),), finish_reason="tool_calls")
                return ToolTurn(content="short", finish_reason="stop")
        return Calls()

    assert await asyncio.wait_for(_loop_run(backend, "tool"), 20) == "short"
    assert said == [("queued", False)] and len(ran) == 1 and len(asked) == 2
    assert "the tool finished" in str(asked[1]) and str(asked[1]).count("in short") == 1


@pytest.mark.asyncio
async def test_a_stop_a_time_limit_and_a_redirect_that_came_too_late_are_not_taken_for_one_another():
    from agents.core.steering import Redirected, redirectable, steering_scope
    from agents.core.subagents import SteerChannel, SteerMessage

    channel = SteerChannel("turn")
    nothing = type("Batch", (), {"items": []})()

    def redirect():
        from agents.core import steering

        channel.push(SteerMessage("turn", "go"))
        return steering.redirect(channel)

    async def waits():
        await asyncio.sleep(30)

    with steering_scope(channel):
        with pytest.raises(TimeoutError):                      # the time limit, though a redirect came with it
            async with asyncio.timeout(0.01):
                asyncio.get_running_loop().call_later(0.01, redirect)
                try:
                    await redirectable("jarvis", waits, nothing)
                except Redirected:
                    await asyncio.sleep(30)
        channel.poll()
        channel.redirecting = None

        task = asyncio.create_task(redirectable("jarvis", waits, nothing))
        await asyncio.sleep(0)
        assert redirect() is True
        task.cancel()                                          # and a Stop with it
        with pytest.raises(asyncio.CancelledError):
            await task
        channel.poll()
        channel.redirecting = None

        async def quick():
            return "done"

        assert await redirectable("jarvis", quick, nothing) == "done" and redirect() is False
        with pytest.raises(Redirected):                        # it came between two requests: the next one is not even sent
            await redirectable("jarvis", quick, nothing)
        assert asyncio.current_task().cancelling() == 0


def test_the_terminal_redirects_the_answer_it_is_reading():
    from types import SimpleNamespace

    from agents.cli.repl import Repl

    calls, replies = [], [{"ok": True, "status": "queued", "pending": 1, "redirected": True},
                          {"ok": True, "status": "queued", "pending": 1, "redirected": False}]
    client = SimpleNamespace(post=lambda path, body: calls.append((path, dict(body))) or replies.pop(0))
    ctx = SimpleNamespace(client=lambda: client, environ={"JARVIS_CHAT_HISTORY": "0"}, out=io.StringIO(), err=io.StringIO())
    session = Repl(ctx, session_id="sess", history=False)
    session.running, session.inflight = True, {"session_id": "sess", "turn_id": "b" * 32, "kind": "chat"}
    session.submit("/redirect the north, please")
    session.submit("/redirect and quickly")
    assert calls[0] == ("/chat/steer", {"session_id": "sess", "turn_id": "b" * 32, "message": "the north, please", "now": True})
    said = ctx.err.getvalue()
    assert "goes on with your message now" in said and "as soon as it ends" in said and not session.queue

"""H302: an approved command can go on in the background, and is read, waited for, stopped and asked for
again; nothing it started outlives it, nor the hub.

One booted hub serves the file, with a scripted model on loopback and the real approval path: a chat turn
asks, the owner accepts the card over HTTP, the worker starts a real program that starts another one.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, estop, session_background, settings_db
from agents.core.environments.processes import MAX_RUNNING, Processes, ProcessRefused
from agents.core.memory import session_index
from tests.test_d05_session_checkouts import Hub as ChatHub
from tests.test_h066_chat_edit_permission import Model
from tests.test_h302_process_tree import (
    PROGRAM,
    REST_ENDED,
    UNKNOWN_CODE,
    alive,
    left_by_a_hub_that_died,
    until,
)

OWNER, USER = {"X-Admin-Token": "d05-owner"}, {"X-User-Token": "h302-user"}
KEY = "sk-ant-" + "Zq9Walker7" * 4

class Hub(ChatHub):
    def start(self, *words, chat="h302", minutes=5, **more) -> dict:
        """Ask for the program in a chat, approve it, and answer with its record."""
        command = " ".join([sys.executable, "program.py", *words])
        cards = self.ask(chat, ("terminal_run", {"target": "local-host", "command": command, "cwd": str(self.root),
                                                 "background_minutes": minutes, **more}))
        assert len(cards) == 1, self.model.requests[-1]["messages"][-1]
        (card,) = cards
        self.accept(card)
        outcome = self.orch.autonomy_queue.get(card).result
        assert "result" in outcome, outcome
        answer = outcome["result"]
        assert answer["ok"] is True and answer["status"] == "running", answer
        return {**self.record(answer["process_id"]), "card": card}

    def say(self, text, session="h302") -> str:
        answer = self.client.post("/chat", headers=OWNER, json={"message": text, "session_id": session})
        assert answer.status_code == 200, answer.text
        return answer.json()["reply"]

    def record(self, ident) -> dict:
        return next(row for row in self.get("/api/processes")["processes"] if row["id"] == ident)

    def get(self, path, **more):
        answer = self.client.get(path, headers=OWNER, **more)
        assert answer.status_code == 200, answer.text
        return answer.json()

    def post(self, path):
        return self.client.post(path, headers=OWNER)

    def text(self, ident, **params) -> dict:
        return self.get(f"/api/processes/{ident}/output", params=params)["output"]

    def nerva(self, *words):
        """The command line, against this hub: ``(exit code, what it printed, what it said beside)``."""
        from agents.cli.client import HubClient
        from agents.cli.nerva import Context, main

        def opener(request, timeout=None):
            address = urllib.parse.urlsplit(request.full_url)
            reply = self.client.request(request.get_method(), address.path + (f"?{address.query}" if address.query else ""),
                                        content=request.data, headers={**OWNER, "Content-Type": "application/json"})
            if reply.status_code >= 400:
                raise urllib.error.HTTPError(request.full_url, reply.status_code, "refused", {}, io.BytesIO(reply.content))
            return io.BytesIO(reply.content)

        out, err = io.StringIO(), io.StringIO()
        code = main(list(words), context=Context(environ={}, out=out, err=err, inp=io.StringIO(""),
                                                 client_factory=lambda _env: HubClient(opener=opener)))
        return code, out.getvalue(), err.getvalue()

    def pids(self, record) -> tuple[int, int]:
        line = until(lambda: next((n for n in self.text(record["id"])["text"].splitlines() if n.startswith("child ")), ""))
        return record["pid"], int(line.split()[1])

    def tool(self, session="h302", **args) -> dict:
        """The answer the model reads after it called ``process``."""
        self.orch.loop_detector.reset()
        self.model.script = [{"tool_calls": [{"id": "p1", "type": "function", "function": {
            "name": "process", "arguments": json.dumps(args)}}]}]
        seen = len(self.model.requests)
        answer = self.client.post("/chat", headers=OWNER, json={"message": "look at it", "session_id": session})
        assert answer.status_code == 200, answer.text
        said = [m["content"] for request in self.model.requests[seen:] for m in request["messages"] if m["role"] == "tool"][-1]
        said = json.loads(said[said.index("{"):said.rindex("}") + 1])
        return said.get("result", said)


def _asked(hub):
    """The queued tasks without the system monitor's own alerts, which arrive whenever a service of this computer is down."""
    return [task for task in hub.orch.autonomy_queue.list(limit=1000) if task.kind != "monitor.alert"]


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("h302")
    root = (home / "files").resolve()
    root.mkdir()
    (root / "program.py").write_text(PROGRAM, encoding="utf-8")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_ADMIN_TOKEN": OWNER["X-Admin-Token"], "JARVIS_USER_TOKEN": USER["X-User-Token"],
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "", "ANTHROPIC_API_KEY": "",
            "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1", "JARVIS_TERMINAL_LOCAL_HOST": "1",
            "JARVIS_TERMINAL_LOCAL_ROOTS": str(root), "JARVIS_KEY_DIR": str(home / "keys"),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(root)})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        go = home / "go"
        with left_by_a_hub_that_died(home / "data" / "processes", home, {
                "goes on": [], "ended": [f"until={go}", "exit=0"]}) as left:
            go.touch()
            until(lambda: not alive(left["ended"][0]["pid"]))
            still = {name: (alive(record["pid"]), alive(child)) for name, (record, child) in left.items()}
            with TestClient(web.app) as client:
                hub = Hub(client, web.orch, root, model)
                hub.left, hub.left_before = left, still
                hub.new_chat("h302")
                yield hub
    model.stop()
    os.environ.clear()
    os.environ.update(before)


@pytest.fixture(autouse=True)
def nothing_left(hub):
    yield
    estop.disengage()
    hub.client.portal.call(hub.orch.processes.shutdown)


# ── what the hub before this one left ────────────────────────────────────────

def test_a_hub_that_starts_ends_what_the_one_before_it_left(hub):
    """That hub was killed. Of its two programs one had ended before this hub started, the child of it had not."""
    if os.name == "posix":                              # on Windows the job has ended them with that hub
        assert hub.left_before == {"goes on": (True, True), "ended": (False, True)}
    until(lambda: not any(alive(pid) for record, child in hub.left.values() for pid in (record["pid"], child)))
    said = {name: hub.record(record["id"])["said"] for name, (record, _) in hub.left.items()}
    if os.name == "posix":
        assert said["goes on"].endswith(": the hub had ended without stopping it.")
        assert said["ended"] == f"{UNKNOWN_CODE} {REST_ENDED}"
    else:
        assert set(said.values()) == {UNKNOWN_CODE}


# ── start, inspect, stop, start again ────────────────────────────────────────

def test_an_approved_program_goes_on_after_the_chat_is_answered_and_is_read_while_it_runs(hub):
    started = hub.start("one", f"SERVICE_TOKEN={KEY}", "until=go", "two")
    pid, child = hub.pids(started)
    assert alive(pid) and alive(child) and started["said"].startswith("Running for")
    first = until(lambda: (now := hub.text(started["id"])) and "SERVICE_TOKEN" in now["text"] and now)
    assert KEY not in first["text"] and "[REDACTED:" in first["text"]
    kept = (Path(os.environ["JARVIS_HOME"]) / "processes" / f"{started['id']}.log").read_text(encoding="utf-8")
    assert KEY not in kept
    # An agent reads the same, and with the place it was told only what is new.
    read = hub.tool(action="read", id=started["id"])
    assert read["ok"] and "one" in read["output"]["text"] and KEY not in json.dumps(read)
    (hub.root / "go").touch()
    until(lambda: "two" in hub.text(started["id"])["text"])
    again = hub.tool(action="read", id=started["id"][:9], after=read["output"]["next"])
    assert again["output"]["text"].split() == ["two"]
    before = {record["id"] for record, _ in hub.left.values()}
    assert [row["id"] for row in hub.tool(action="list")["processes"] if row["id"] not in before] == [started["id"]]
    assert hub.say(f"/processes show {started['id']}").endswith("two") and started["id"] in hub.say("/agents")
    ended = hub.post(f"/api/processes/{started['id']}/stop").json()
    assert (ended["status"], ended["said"].rpartition(": ")[2]) == ("stopped", "you stopped it.")
    assert not alive(pid) and not alive(child)
    assert "two" in hub.text(started["id"])["text"]                                     # and it can still be read


def test_starting_it_again_asks_again(hub):
    first = hub.start("again")
    pid, child = hub.pids(first)
    answer = hub.post(f"/api/processes/{first['id']}/restart")
    assert answer.status_code == 200, answer.text
    assert not alive(pid) and not alive(child) and hub.record(first["id"])["status"] == "stopped"
    card = answer.json()["task_id"]
    task = hub.orch.autonomy_queue.get(card)
    assert task.status == "blocked" and task.payload["args"] == hub.orch.autonomy_queue.get(first["card"]).payload["args"]
    assert not hub.orch.processes.list(running=True)
    hub.accept(card)
    second = hub.orch.autonomy_queue.get(card).result["result"]["process_id"]
    assert second != first["id"] and hub.record(second)["status"] == "running"
    assert "you stopped it" in hub.say(f"/processes stop {second}")


def test_the_chat_hears_once_that_it_ended_and_how(hub):
    started = hub.start("built nothing", "sleep=0.3", "exit=3")
    _, child = hub.pids(started)
    waited = hub.tool(action="wait", id=started["id"], seconds=20)
    assert (waited["status"], waited["exit_code"]) == ("exited", 3) and "with exit code 3." in waited["said"]
    assert not alive(child)                                                 # what it started ended with it

    def told():
        turns = hub.client.get("/sessions/h302/transcript", headers=OWNER).json()["turns"]
        return [turn["content"] for turn in turns if f"The background program {started['id']} is over." in turn["content"]]

    def scan():
        hub.client.portal.call(session_background.scan, hub.orch)
        return not hub.orch.processes.untold(0)

    until(scan)                                       # once nobody has written in the chat for a moment
    assert scan()
    assert len(told()) == 1 and "exit code 3" in told()[0] and "/processes show" in told()[0]


# ── what ends it ─────────────────────────────────────────────────────────────

def test_it_ends_at_its_time_limit_and_on_the_emergency_stop(hub, monkeypatch):
    for how, word in (("time_limit", "its time limit was reached"), ("estop", "the emergency stop ended it")):
        started = hub.start(minutes=1)
        pid, child = hub.pids(started)
        if how == "estop":
            estop.engage("test")
        else:
            monkeypatch.setattr(hub.orch.processes, "_clock", lambda: time.time() + 61)
        until(lambda ident=started["id"]: hub.record(ident)["status"] != "running")
        ended = hub.record(started["id"])
        monkeypatch.setattr(hub.orch.processes, "_clock", time.time)
        estop.disengage()
        assert (ended["status"], ended["said"].rpartition(": ")[2]) == ("stopped", f"{word}.")
        assert not alive(pid) and not alive(child)


# ── what may start ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("more, why", [
    ({"timeout": 60, "background_minutes": 5}, "Leave timeout out"), ({"ready_port": 8000}, "ready_port goes with background_minutes"),
    ({"background_minutes": 5, "ready_path": "/up"}, "ready_path goes with ready_port"),
    ({"background_minutes": 5, "target": "isolated-sandbox"}, "Only a command on this computer"),
])
def test_a_start_that_cannot_be_kept_is_refused_before_it_is_put_to_the_owner(hub, more, why):
    before = len(_asked(hub))
    answer = hub.client.portal.call(hub.orch.tool_rpc.handle, {"tool": "terminal_run", "args": {
        "target": "local-host", "command": "echo x", **more}})
    assert answer["ok"] is False and answer["reason"] == "background_unsupported" and why in answer["detail"], answer
    assert len(_asked(hub)) == before


def test_every_start_asks_a_person_also_where_the_same_command_does_not(hub):
    """No standing rule and no reviewing model covers a program that goes on, and neither does a grant for the
    session (``test_h487_consent_terminal_resolver.py``)."""
    from agents.core.autonomy.queue import _smart_terminal_args
    from agents.core.autonomy.smart_approvals import terminal_args

    args = {"target": "local-host", "command": "echo hello", "cwd": str(hub.root)}
    for extra, covered in (({}, True), ({"background_minutes": 5}, False)):
        payload = {"tool": "terminal_run", "target": "terminal_run", "args": {**args, **extra}}
        task = SimpleNamespace(id=1, agent="jarvis", kind="toolrpc.terminal_run", autonomy_level="ask", payload=payload)
        snapshot = {"task_id": 1, "tool": "terminal_run", "args": {"kind": task.kind, "payload": payload}}
        assert (_smart_terminal_args(task) is not None, terminal_args(snapshot) is not None) == (covered, covered)
        rules = hub.orch.autonomy.command_rules
        assert (rules._covers(rules.terms("echo hello", "local-host", "jarvis", str(hub.root)), task) is not None) == covered


def test_the_card_says_that_it_goes_on_and_for_how_long(hub):
    (card,) = hub.ask("h302", ("terminal_run", {"target": "local-host", "command": "sleep 600", "cwd": str(hub.root),
                                                "background_minutes": 90, "ready_port": 8123}))
    preview = hub.get(f"/api/autonomy/tasks/{card}/preview")
    assert preview["summary"].startswith("It keeps running in the background for up to 90 minutes, and the hub waits for port "
                                         "8123 to answer."), preview
    hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "reject"})


def test_at_most_eight_run_at_once(hub, monkeypatch):
    held = hub.orch.processes
    monkeypatch.setattr(held, "_live", {f"proc_{n}": SimpleNamespace(asked="", grace=0, wake=asyncio.Event(), task=None) for n in range(MAX_RUNNING)})
    with pytest.raises(ProcessRefused, match="8 background programs are running already"):
        held.room()
    (card,) = hub.ask("h302", ("terminal_run", {"target": "local-host", "command": "sleep 600", "cwd": str(hub.root),
                                                "background_minutes": 5}))
    hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "accept"})
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=card))
    assert "process_limit" in json.dumps(hub.orch.autonomy_queue.get(card).result)


def test_only_the_owner_sees_and_stops_them(hub):
    started = hub.start("private words")
    for method, path in (("GET", "/api/processes"), ("GET", f"/api/processes/{started['id']}/output"),
                         ("POST", f"/api/processes/{started['id']}/stop"), ("POST", f"/api/processes/{started['id']}/restart")):
        assert hub.client.request(method, path, headers=USER).status_code in (401, 403), path
    assert hub.client.get("/api/processes/proc_00000000/output", headers=OWNER).status_code == 404
    assert "no background program with that id" in hub.say("/processes stop proc_00000000")
    assert hub.record(started["id"])["status"] == "running"


# ── on the command line ──────────────────────────────────────────────────────

def test_the_command_line_lists_follows_stops_and_asks_again(hub):
    started = hub.start("hello", "sleep=5", "from the program", "exit=0")      # long enough for a slow computer to list it
    code, out, _ = hub.nerva("processes")
    assert code == 0 and started["id"] in out and "program.py hello" in out and "Running for" in out
    code, out, err = hub.nerva("processes", "show", started["id"], "--follow")          # to its end
    assert code == 0 and "hello" in out and "from\nthe\nprogram" in out and out.count("hello") == 1
    assert "with exit code 0." in err
    code, out, _ = hub.nerva("processes", "restart", started["id"])
    assert code == 0 and "waits in Approvals to start it again" in out
    running = hub.start("sleep=30")
    code, out, _ = hub.nerva("processes", "stop", running["id"])
    assert code == 0 and "you stopped it" in out and not alive(running["pid"])
    code, _, err = hub.nerva("processes", "show", "proc_00000000")
    assert code == 1 and "no background program with that id" in err

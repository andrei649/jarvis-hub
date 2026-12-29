"""H023: the server found from a project's files, or named by its saved recipe, is started, is known to answer,
and is stopped with all it started, each start approved by the owner.

The hub is the booted one of ``test_h302_background_processes``: ``/verify start`` files the card, the owner
accepts it over HTTP, the hub polls the port the recipe names, and the evidence ledger says what it found.
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from agents.core.environments import processes
from agents.core.verify import evidence
from tests.test_h302_background_processes import (  # noqa: F401
    OWNER,
    Hub,
    alive,
    nothing_left,  # noqa: F401 — autouse here too
    until,
)
from tests.test_h302_background_processes import hub as _hub_of_h302

hub = _hub_of_h302

#: A server with a child of its own. It listens after a moment, and its pages are ready later still. The place it
#: listens on is its last word, a port or an address and a port, as ``manage.py runserver`` takes it.
SERVER = '''\
import socket, socketserver, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
print("child", child.pid, flush=True)
begun = time.monotonic()

class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        ready = self.path in ("/", "/health") and time.monotonic() - begun > 1.5
        self.send_response(200 if ready else 503)
        self.end_headers()

    def log_message(self, *_args):
        print("asked for", self.path, flush=True)

place, _, port = sys.argv[-1].rpartition(":")

class Server(HTTPServer):
    address_family = socket.AF_INET6 if place == "::1" else socket.AF_INET
    server_bind = socketserver.TCPServer.server_bind      # its own asks for this computer's name, which takes a Mac half a minute

time.sleep(0.5)
Server(("::1" if place == "::1" else "127.0.0.1", int(port)), Page).serve_forever()
'''


def free_port() -> int:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        return taken.getsockname()[1]


class Project:
    def __init__(self, root):
        self.folder, self.port = root / f"shop-{time.monotonic_ns()}", free_port()
        (self.folder / ".hermes").mkdir(parents=True)
        (self.folder / "package.json").write_text('{"name": "shop"}', encoding="utf-8")
        (self.folder / "server.py").write_text(SERVER, encoding="utf-8")
        self.recipe(f"{sys.executable} server.py {self.port}")

    def recipe(self, start, **more):
        (self.folder / ".hermes" / "environment.json").write_text(json.dumps({
            "name": "shop", "kind": "node", "start": start, "port": self.port, "readinessPath": "/health", **more}), encoding="utf-8")

    def evidence(self):
        return [row for row in evidence.recent(limit=50) if row["root"] == str(self.folder) and row["kind"] == "start"]


def _asked(hub):
    """The queued tasks without the system monitor's own alerts, which arrive whenever a service of this computer is down."""
    return [task for task in hub.orch.autonomy_queue.list(limit=1000) if task.kind != "monitor.alert"]


@pytest.fixture(autouse=True)
def not_a_loop(hub):
    """The guard against an agent that repeats itself counts the starts of all these tests together."""
    hub.orch.loop_detector.reset()


@pytest.fixture
def project(hub):
    return Project(hub.root)


def card_in(said) -> int:
    assert "waits for your approval" in said, said
    return int(said.split("(task ")[1].split(")")[0])


def accepted(hub, card) -> dict:
    hub.accept(card)
    return hub.record(hub.orch.autonomy_queue.get(card).result["result"]["process_id"])


def start(hub, project) -> dict:
    said = hub.say(f"/verify start {project.folder}")
    assert f"port {project.port}" in said, said
    card = card_in(said)
    assert not hub.orch.processes.list(running=True)                   # nothing starts before the yes
    return accepted(hub, card)


def ready(hub, record) -> dict:
    return until(lambda: (row := hub.record(record["id"]))["ready_at"] and row)


def ask(hub, project, command) -> int:
    """The card of a start that an agent asks for, not ``/verify start``."""
    answer = hub.client.portal.call(hub.orch.tool_rpc.handle, {"tool": "terminal_run", "args": {
        "target": "local-host", "command": command, "cwd": str(project.folder), "background_minutes": 5,
        "ready_port": project.port, "ready_path": "/health"}})
    assert answer["reason"] == "approval_required", answer
    return answer["task_id"]


def test_a_projects_server_is_started_known_to_answer_and_stopped_with_all_it_started(hub, project):
    evidence.note_task(999_999, "h302")
    evidence.mark_edited(999_999, project.folder / "server.py")        # an edit that no check has proved yet
    started = start(hub, project)
    pid, child = hub.pids(started)
    assert started["ready_at"] is None and f"does not answer on port {project.port} yet" in started["said"]
    up = ready(hub, started)
    assert up["ready_at"] - started["started_at"] >= 1.4               # its own health page said so, not an open port
    assert "asked for /health" in hub.text(started["id"])["text"] and f"answers on port {project.port};" in up["said"]

    (row,) = until(project.evidence)
    assert (row["status"], row["exit_code"], row["scope"], row["task_id"]) == ("passed", 0, "start", started["task_id"])
    assert evidence.verify_chain(hub.orch.intent_log)["ok"] is True
    # It says that the project starts. It does not stand for its tests: the edit still waits for them.
    assert str(project.folder) in [waiting["root"] for waiting in evidence.pending("h302")]
    again = hub.say(f"/verify start {project.folder}")
    assert started["id"] in again and "/verify stop ends it" in again and len(hub.orch.processes.list(running=True)) == 1
    assert f"Running: {started['id']}" in hub.say(f"/verify status {project.folder}")

    stopped = hub.say(f"/verify stop {project.folder}")
    assert started["id"] in stopped and "you stopped it" in stopped
    assert not alive(pid) and not alive(child)
    assert len(project.evidence()) == 1                                 # a stop says nothing about the project
    assert "No app of" in hub.say(f"/verify stop {project.folder}")


def test_a_project_that_ends_before_it_answers_is_recorded_as_not_starting(hub, project):
    (project.folder / "server.py").write_text("print('no module named shop')\nraise SystemExit(7)\n", encoding="utf-8")
    started = start(hub, project)
    until(lambda: hub.record(started["id"])["status"] == "exited")
    (row,) = until(project.evidence)
    assert (row["status"], row["exit_code"]) == ("failed", 7) and "no module named shop" in row["output_tail"]


# ── a server that was found, not written down ────────────────────────────────

def test_a_server_found_from_the_projects_files_is_started_answers_and_is_stopped_after_the_files_say_another(hub, project):
    """No saved recipe: ``manage.py`` makes it a Django project, whose detected server listens on port 8000."""
    (project.folder / ".hermes" / "environment.json").unlink()
    (project.folder / "package.json").unlink()
    (project.folder / "manage.py").write_text(SERVER, encoding="utf-8")
    project.port = 8000
    until(lambda: not hub.client.portal.call(processes.port_taken, 8000))    # another run of this test may have it
    started = start(hub, project)
    assert started["command"] == "python manage.py runserver 0.0.0.0:8000"
    pid, child = hub.pids(started)
    ready(hub, started)
    (row,) = until(project.evidence)
    assert (row["status"], row["canonical"], row["scope"]) == ("passed", started["command"], "start")

    (project.folder / "package.json").write_text('{"scripts": {"dev": "vite"}}', encoding="utf-8")
    assert "npm run dev" in hub.say(f"/verify detect {project.folder}")
    assert started["id"] in hub.say(f"/verify stop {project.folder}")
    assert not alive(pid) and not alive(child)


# ── the project changes while its app runs ───────────────────────────────────

def test_the_app_that_runs_is_found_whatever_became_of_the_recipe(hub):
    area = hub.root / f"area-{time.monotonic_ns()}"
    project = Project(area)
    started = start(hub, project)
    pid, child = hub.pids(started)
    # Changed before it answered: what was started is what is recorded.
    project.recipe(f"{sys.executable} server.py --new {project.port}")
    ready(hub, started)
    (row,) = until(project.evidence)
    assert (row["status"], row["command"]) == ("passed", started["command"])

    manifest = project.folder / ".hermes" / "environment.json"
    cards = len(_asked(hub))
    for change in (lambda: None, manifest.unlink, (area / ".git").mkdir, (area / ".git").rmdir,
                   (project.folder / "package.json").unlink):
        change()
        assert f"Running: {started['id']}" in hub.say(f"/verify status {project.folder}")
        again = hub.say(f"/verify start {project.folder}")
        assert started["id"] in again and "/verify stop ends it" in again, again
    assert len(_asked(hub)) == cards
    assert started["id"] in hub.say(f"/verify stop {project.folder}")
    assert not alive(pid) and not alive(child)
    assert "No project found" in hub.say(f"/verify stop {project.folder}")


def test_an_agents_start_and_a_second_start_of_the_app_are_the_projects_app_too(hub, project):
    first = accepted(hub, ask(hub, project, f"{sys.executable} server.py {project.port}"))
    project.recipe(f"{sys.executable} server.py --new {project.port}")
    assert "waits in Approvals" in hub.say(f"/processes restart {first['id']}")
    waits = hub.say(f"/verify start {project.folder}")
    assert "--new" in waits.split("\n")[-1] and "reject" in waits, waits          # the card asks for the old command
    assert "can still start" in hub.say(f"/verify stop {project.folder}")
    second = accepted(hub, card_in(waits))
    assert second["command"] == first["command"] and second["id"] != first["id"]
    assert second["id"] in hub.say(f"/verify stop {project.folder}") and not alive(second["pid"])


def test_another_program_in_the_folder_is_named_and_left_alone(hub, project):
    (project.folder / "watch.py").write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    other = accepted(hub, ask(hub, project, f"{sys.executable} watch.py"))
    said = hub.say(f"/verify stop {project.folder}")
    assert f"No app of {project.folder} runs" in said and other["id"] in said and "/processes stop" in said
    assert alive(other["pid"])


# ── one app, one port ────────────────────────────────────────────────────────

def test_a_start_that_still_waits_is_not_asked_for_twice(hub, project):
    hub.new_chat("h023-b")
    with ThreadPoolExecutor(2) as both:
        said = list(both.map(lambda chat: hub.say(f"/verify start {project.folder}", chat), ("h302", "h023-b")))
    (card,) = {card_in(text) for text in said}
    again = hub.say(f"/verify start {project.folder}")
    assert card_in(again) == card and "reject" not in again            # nothing changed since
    assert f"(task {card})" in hub.say(f"/verify status {project.folder}")
    hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "reject"})
    assert card_in(hub.say(f"/verify start {project.folder}")) != card            # and after a no it can be asked again


def test_a_port_written_while_the_start_waits_is_said_not_to_be_in_it(hub, project):
    port, project.port = project.port, None
    project.recipe(f"{sys.executable} server.py {port}")
    said = hub.say(f"/verify start {project.folder}")
    card = card_in(said)
    assert "write `port`" in said and "reject" not in hub.say(f"/verify start {project.folder}")
    project.port = port
    project.recipe(f"{sys.executable} server.py {port}")
    again = hub.say(f"/verify start {project.folder}")
    assert card_in(again) == card and f"names port {port}" in again and f"reject task {card}" in again, again
    hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "reject"})
    assert ready(hub, start(hub, project))["ready_port"] == port
    assert "you stopped it" in hub.say(f"/verify stop {project.folder}")


@pytest.mark.parametrize("package", ['{"scripts": {"dev": ["vite"]}}', "[" * 200_000])
def test_project_files_that_cannot_be_read_do_not_break_an_agents_start(hub, project, package):
    (project.folder / ".hermes" / "environment.json").unlink()
    (project.folder / "package.json").write_text(package, encoding="utf-8")
    assert accepted(hub, ask(hub, project, f"{sys.executable} server.py {project.port}"))["status"] == "running"


def test_a_second_program_for_the_same_port_does_not_start_before_the_first_one_listens(hub, project):
    command = f"{sys.executable} server.py {project.port}"
    cards = [ask(hub, project, command), ask(hub, project, f"{command} {project.port}")]
    first = accepted(hub, cards[0])
    assert first["ready_at"] is None
    hub.client.post(f"/autonomy/tasks/{cards[1]}/decision", headers=OWNER, json={"action": "accept"})
    hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=cards[1]))
    refused = json.dumps(hub.orch.autonomy_queue.get(cards[1]).result)
    assert "port_in_use" in refused and first["id"] in refused, refused
    ready(hub, first)
    assert [row["status"] for row in until(project.evidence)] == ["passed"]
    hub.say(f"/verify stop {project.folder}")
    assert accepted(hub, ask(hub, project, command))["status"] == "running"       # its port is free again


@pytest.fixture
def second_loopback(monkeypatch):
    """``::1`` for one port: the real one, or, on a computer without IPv6, a stand-in behind that name."""
    try:
        with socket.socket(socket.AF_INET6) as probe:
            probe.bind(("::1", 0))
        return "::1"
    except OSError:
        connect = asyncio.open_connection

        async def only_there(host, port, **more):
            if host == "127.0.0.1":
                raise ConnectionRefusedError
            return await connect("127.0.0.1" if host == "::1" else host, port, **more)

        monkeypatch.setattr(asyncio, "open_connection", only_there)
        return ""


def test_a_server_that_listens_on_the_other_loopback_address_only_is_known_to_answer(hub, project, second_loopback):
    project.recipe(f"{sys.executable} server.py {second_loopback}:{project.port}")
    started = start(hub, project)
    assert f"answers on port {project.port};" in ready(hub, started)["said"]
    assert hub.client.portal.call(processes.port_taken, project.port) is True


# ── what does not start, and what it says ────────────────────────────────────

def test_a_port_that_is_taken_is_not_mistaken_for_the_project(hub, project):
    with socket.socket() as other:
        other.bind(("127.0.0.1", project.port))
        other.listen()
        card = card_in(hub.say(f"/verify start {project.folder}"))
        hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "accept"})
        hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=card))
    outcome = json.dumps(hub.orch.autonomy_queue.get(card).result)
    assert "port_in_use" in outcome and not hub.orch.processes.list(running=True) and project.evidence() == []


@pytest.mark.parametrize("command, why", [
    ("npm run build && npm start", "needs a shell"), (None, "has no start command"),
])
def test_what_cannot_be_started_says_why_and_asks_nothing(hub, project, command, why):
    project.recipe(command)
    before = len(_asked(hub))
    said = hub.say(f"/verify start {project.folder}")
    assert why in said and "refused" in said or "nothing" in said, said
    assert len(_asked(hub)) == before


def test_verify_run_still_never_starts_the_server(hub, project):
    project.recipe(f"{sys.executable} server.py {project.port}", test=[f"{sys.executable} -c pass"])
    said = hub.say(f"/verify run {project.folder}")
    assert "-c pass" in said and "server.py" not in said
    assert "asks to run it in the background" in hub.say(f"/verify status {project.folder}")

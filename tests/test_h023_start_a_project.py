"""H023: the server a project's own recipe names is started, is known to answer, and is stopped with all it
started, each start approved by the owner.

The hub is the booted one of ``test_h302_background_processes``: ``/verify start`` files the card, the owner
accepts it over HTTP, the hub polls the port the recipe names, and the evidence ledger says what it found.
"""
from __future__ import annotations

import json
import os
import socket
import sys
import time

import pytest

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

#: A server with a child of its own. It listens after a moment, and its health page is ready later still.
SERVER = '''\
import socketserver, subprocess, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
print("child", child.pid, flush=True)
begun = time.monotonic()

class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        ready = self.path == "/health" and time.monotonic() - begun > 1.5
        self.send_response(200 if ready else 503)
        self.end_headers()

    def log_message(self, *_args):
        print("asked for", self.path, flush=True)

class Server(HTTPServer):
    server_bind = socketserver.TCPServer.server_bind      # its own asks for this computer's name, which takes a Mac half a minute

time.sleep(0.5)
Server(("127.0.0.1", int(sys.argv[1])), Page).serve_forever()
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


@pytest.fixture
def project(hub):
    return Project(hub.root)


def start(hub, project) -> dict:
    said = hub.say(f"/verify start {project.folder}")
    assert "waits for your approval" in said and f"port {project.port}" in said, said
    card = int(said.split("(task ")[1].split(")")[0])
    assert not hub.orch.processes.list(running=True)                   # nothing starts before the yes
    hub.accept(card)
    return hub.record(hub.orch.autonomy_queue.get(card).result["result"]["process_id"])


def test_a_projects_server_is_started_known_to_answer_and_stopped_with_all_it_started(hub, project):
    evidence.note_task(999_999, "h302")
    evidence.mark_edited(999_999, project.folder / "server.py")        # an edit that no check has proved yet
    started = start(hub, project)
    pid, child = hub.pids(started)
    assert started["ready_at"] is None and f"does not answer on port {project.port} yet" in started["said"]
    ready = until(lambda: (row := hub.record(started["id"]))["ready_at"] and row)
    assert ready["ready_at"] - started["started_at"] >= 1.4            # its own health page said so, not an open port
    assert "asked for /health" in hub.text(started["id"])["text"] and f"answers on port {project.port};" in ready["said"]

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


def test_a_port_that_is_taken_is_not_mistaken_for_the_project(hub, project):
    with socket.socket() as other:
        other.bind(("127.0.0.1", project.port))
        other.listen()
        said = hub.say(f"/verify start {project.folder}")
        card = int(said.split("(task ")[1].split(")")[0])
        hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "accept"})
        hub.client.portal.call(lambda: hub.orch.autonomy.tick(limit=5, task_id=card))
    outcome = json.dumps(hub.orch.autonomy_queue.get(card).result)
    assert "port_in_use" in outcome and not hub.orch.processes.list(running=True) and project.evidence() == []


@pytest.mark.parametrize("command, why", [
    ("npm run build && npm start", "needs a shell"), (None, "has no start command"),
])
def test_what_cannot_be_started_says_why_and_asks_nothing(hub, project, command, why):
    project.recipe(command)
    before = len(hub.orch.autonomy_queue.list(limit=1000))
    said = hub.say(f"/verify start {project.folder}")
    assert why in said and "refused" in said or "nothing" in said, said
    assert len(hub.orch.autonomy_queue.list(limit=1000)) == before


def test_verify_run_still_never_starts_the_server(hub, project):
    project.recipe(f"{sys.executable} server.py {project.port}", test=[f"{sys.executable} -c pass"])
    said = hub.say(f"/verify run {project.folder}")
    assert "-c pass" in said and "server.py" not in said
    assert "asks to run it in the background" in hub.say(f"/verify status {project.folder}")

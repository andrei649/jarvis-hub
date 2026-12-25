"""H581 — two workers on one board: each keeps to its own card and folder, whoever watches sees both in
order and nothing of another board, and one that is lost is let go without the other one noticing. A
card that was parked until a date goes through the checks and is asked for, or says why not.

The real coordinator loop, boards on disk, signed queue, worker tick, board and file tools, HTTP routes,
event socket, terminal verbs, Telegram adapter, and a hub process that is killed. The model turn, the Bot
API and the clock are stand-ins.
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from agents.cli import kanban_watch
from agents.cli.client import HubUnavailable
from agents.cli.nerva import Context, main
from agents.core import profile_endpoint
from agents.core.autonomy.queue import TaskQueueError, TaskStatus
from agents.core.file_tools import FileScope, FileTools, SnapshotStore, register_file_tools
from agents.core.kanban import dashboard_api
from agents.core.kanban.context import KanbanContext, current_context, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.kanban.upstream import projects_db as pdb
from agents.core.kanban.workspace_context import current_workspace
from agents.core.routers import kanban as kanban_routes
from tests.fake_local_model import closed_local_url
from tests.test_h037_h075_kanban_watch_wake import House
from tests.test_h323_kanban_judge_updates import Desk
from tests.test_h466_kanban_across_restarts import FileHead, _hub
from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime
from tests.test_hermes_kanban_surfaces_wiring import OWNER as OWNER_HEADERS
from tests.test_hermes_kanban_surfaces_wiring import active, http  # noqa: F401 - fixtures
from tests.test_hermes_kanban_tools_port import call, server_for

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def house(tmp_path, monkeypatch):
    return House(tmp_path, monkeypatch)


@pytest.fixture
def desk(tmp_path, monkeypatch):
    return Desk(tmp_path, monkeypatch, closed_local_url())


@pytest.fixture
def work(tmp_path, monkeypatch):
    """The one folder that agents may work in, with a folder for each card."""
    root = tmp_path / "work"
    for name in ("one", "two"):
        (root / name).mkdir(parents=True)
        (root / name / "note.txt").write_text(name, encoding="utf-8")
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(root))
    return root


def held(house, tid, board="default"):
    return [json.loads(row["payload"])["reason"] for row in house.rows(
        "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'start_held' ORDER BY id", tid, board=board)]


# ── a parked card, through the checks ───────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("board", ["default", "alpha"])
async def test_a_parked_card_is_asked_for_on_its_date_only_when_it_can_start(house, work, monkeypatch, board):
    house.settings.update({"llm.kanban_max_workers": 8, "llm.kanban_max_workers_per_agent": 8})
    if board != "default":
        await house.says("boards", "create", board)
        await house.says("boards", "create", "quiet")                # a board without dates is left to its owner
        await house.add("someday", board="quiet")
    fine = await house.add("sweep", board=board)
    after = await house.add("paint", "--parent", fine, board=board)
    folder = await house.add("build", "--workspace", f"dir:{work / 'one'}", "--priority", "9", board=board)
    nobody = json.loads(await house.says("--board", board, "create", "whose", "--json"))["id"]
    stranger = json.loads(await house.says("--board", board, "create", "guest", "--assignee", "zed", "--json"))["id"]
    cards = [folder, fine, after, nobody, stranger]
    await house.says("--board", board, "schedule", cards[0], "--ids", *cards[1:], "--at", "+1h")
    await house.controller.tick()
    assert house.queue.list() == [], "before its date nobody is asked"

    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(work / "two"))       # the owner took the folder of one card away
    house.ahead = 3700
    for _ in range(3):
        await house.controller.tick()
    row, = house.queue.list()
    assert (row.payload["board"], row.payload["task_id"], row.status) == (board, fine, "blocked"), "it waits for a yes"
    assert house.status(after, board) == "todo", "the card it depends on is open"
    assert {tid: held(house, tid, board) for tid in cards} == {
        folder: ["cannot_prepare"], fine: [], after: [], nobody: ["unassigned"], stranger: ["unknown_profile"]}
    history = await house.says("--board", board, "show", folder)
    assert "start_held" in history and "JARVIS_FILE_ROOTS" in history
    preview = await house.says("--board", board, "dispatch", "--dry-run")
    assert f"skip {folder}: cannot_prepare" in preview and "JARVIS_FILE_ROOTS" in preview
    house.rows("UPDATE tasks SET created_at = created_at - 7200 WHERE id = ? RETURNING id", folder, board=board)
    house.rows("UPDATE task_events SET created_at = created_at - 7200 WHERE task_id = ? RETURNING id", folder, board=board)
    page = (await house.client.get(f"/api/kanban/tasks/{folder}?board={board}")).json()["task"]
    start = [action for trouble in page["diagnostics"] for action in trouble["actions"] if action["kind"] == "cli_hint"]
    assert start and "JARVIS_FILE_ROOTS" in start[0]["disabled_reason"], "nor does its button promise a start"

    house.restart()
    house.approve(row.id)
    await house.controller.approved_tick()
    assert house.status(fine, board) == "done"
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(work))
    await house.says("--board", board, "assign", nobody, "reviewer")
    for _ in range(2):
        await house.controller.tick()
    asked = [task.payload["task_id"] for task in house.queue.list()]
    assert sorted(asked) == sorted([fine, folder, nobody, after]), "each once, and the card that waited for another too"


@pytest.mark.asyncio
async def test_a_date_on_one_board_is_kept_though_another_board_cannot_be_read_or_is_paused(house):
    for board in ("alpha", "beta"):
        await house.says("boards", "create", board)
        tid = await house.add("sweep", board=board)
        await house.says("--board", board, "schedule", tid, "--at", "+1h")
    await house.says("boards", "pause", "beta")
    default = house.controller.home / "kanban.db"
    default.write_bytes(b"not a database" * 100)
    kb._INITIALIZED_PATHS.discard(str(default.resolve()))
    house.restart()
    house.ahead = 3700
    for _ in range(2):
        with pytest.raises(sqlite3.DatabaseError):                   # the coordinator's loop logs it and goes on
            await house.controller.tick()
    assert [task.payload["board"] for task in house.queue.list()] == ["alpha"]


@pytest.mark.asyncio
async def test_a_card_that_cannot_start_keeps_no_other_card_waiting(house, work, monkeypatch):
    house.settings.update({"llm.kanban_max_workers": 4, "llm.kanban_max_workers_per_agent": 4})
    with kanban_scope(KanbanContext(house.controller.home, "owner", can_mutate=True)), pdb.connect_closing() as conn:
        project = pdb.create_project(conn, name="Old", folders=[str(work / "one")])
    stale = await house.add("old", "--project", project, "--workspace", f"dir:{work / 'one'}", "--priority", "9")
    asked = await house.add("asked before", "--workspace", f"dir:{work / 'one'}", "--priority", "8")
    assert len(await house.propose()) == 2
    fine = await house.add("sweep")
    with kanban_scope(KanbanContext(house.controller.home, "owner", can_mutate=True)), pdb.connect_closing() as conn:
        assert pdb.archive_project(conn, project)
    said = await house.says("dispatch")
    assert "2 queued" in said and f"{fine}: blocked" in said and f"{asked}: blocked" in said
    assert f"{stale}: not started." in said and "archived" in said, said
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(work / "two"))
    later = await house.add("mop")
    said = await house.says("dispatch")
    assert f"{later}: blocked" in said and f"{asked}: not started." in said and "JARVIS_FILE_ROOTS" in said, said
    assert held(house, stale) == [], "only a card that a date let go on has it written down"


@pytest.mark.asyncio
async def test_a_refused_question_and_a_review_without_its_agent_are_written_on_the_card_too(house, monkeypatch):
    refused, reviewed = await house.add("sweep"), await house.add("mop")
    await house.says("schedule", refused, "--ids", reviewed, "--at", "+1h")
    with kanban_scope(KanbanContext(house.controller.home, "owner", can_mutate=True)), kb.connect_closing() as conn:
        kb._append_event(conn, reviewed, "blocked", {"source_status": "review"})     # it was parked out of its review
        conn.execute("UPDATE tasks SET assignee = 'gone' WHERE id = ?", (reviewed,))
        conn.commit()

    def refuse(**_kwargs):
        raise TaskQueueError("kernel denied classified task: not this agent")

    monkeypatch.setattr(house.orch.autonomy, "govern_enqueue", refuse)
    house.ahead = 3700
    for _ in range(3):
        await house.controller.tick()
    assert house.status(reviewed) == "review" and house.queue.list() == []
    assert (held(house, refused), held(house, reviewed)) == (["kernel_or_policy_refused"], ["unknown_profile"])
    assert f"{refused}: not started. Nerva's rules for actions refused" in await house.says("dispatch")


@pytest.mark.asyncio
async def test_the_hub_does_not_ask_again_for_a_card_the_owner_turned_down(house):
    tid = await house.add("sweep")
    await house.controller.tick()
    first, = house.queue.list()

    def refuse(qid):
        house.queue.transition(qid, TaskStatus.REJECTED, decided_by="owner", decision="reject")

    refuse(first.id)
    house.restart()
    for _ in range(3):
        await house.controller.tick()
    assert len(house.queue.list()) == 1
    again, = await house.propose()                                   # the owner asks for it
    refuse(again["queue_id"])
    await house.controller.tick()
    assert len(house.queue.list()) == 2
    # A no for today is not one for the date it is parked until.
    await house.says("schedule", tid, "--at", "+1h")
    house.rows("UPDATE task_events SET created_at = created_at + 5 WHERE kind = 'scheduled' RETURNING id")
    house.ahead = 3700
    await house.controller.tick()
    assert len(house.queue.list()) == 3 and house.queue.list()[0].payload["task_id"] == tid
    refuse(max(task.id for task in house.queue.list()))
    house.rows("UPDATE task_events SET created_at = created_at - 60 RETURNING id")
    await house.controller.tick()
    assert len(house.queue.list()) == 3
    await house.says("comment", tid, "use the wide broom")
    await house.controller.tick()
    assert len(house.queue.list()) == 4, "the card changed, so the question is another one"


# ── two at work, and who watches them ───────────────────────────────────────


def _follow(app, board, since, enough):
    """The event socket, as the board page opens it, until *enough* holds; a page that goes away then."""
    seen, cursor = [], since
    with TestClient(app, base_url="http://127.0.0.1").websocket_connect(
            f"/api/kanban/events?board={board}&since={since}") as ws:
        while not enough(seen):
            message = ws.receive_json()
            seen += message["events"]
            cursor = message["cursor"]
    return seen, cursor


@pytest.mark.asyncio
async def test_two_workers_keep_apart_and_a_watcher_sees_both_and_only_their_board(desk, work, monkeypatch):
    async def owner(*_args):
        return None

    monkeypatch.setattr(kanban_routes, "admin_guard", owner)         # the socket asks it directly
    app = desk.client._transport.app
    for board in ("alpha", "beta"):
        await desk.says("boards", "create", board)
    one = await desk.add("first job", "--workspace", f"dir:{work / 'one'}", board="alpha")
    two = json.loads(await desk.says("--board", "alpha", "create", "second job", "--assignee", "reviewer", "--json",
                                     "--workspace", f"dir:{work / 'two'}"))["id"]
    await desk.says("--board", "alpha", "notify-subscribe", one)     # the owner's chat hears of this one only
    start = desk.rows("SELECT MAX(id) AS n FROM task_events", board="alpha")[0]["n"]

    files = server_for(desk.controller.home)
    register_file_tools(files, FileTools(FileScope([work]), snapshots=SnapshotStore(work.parent / "snapshots")), enabled=True)
    seats, both, go, refused = {}, asyncio.Event(), asyncio.Event(), []

    async def runner(_orch, *, agent_id, **_kwargs):
        context, own = current_context(), "one" if agent_id == "jarvis" else "two"
        seats[agent_id] = (context, current_workspace().cwd)
        if len(seats) == 2:
            both.set()
        await asyncio.wait_for(both.wait(), 10)
        other, folder = seats["reviewer" if agent_id == "jarvis" else "jarvis"]
        mine = await files.handle({"tool": "file_read", "args": {"path": "note.txt"}})
        assert mine["ok"] and mine["result"]["content"] == own
        for path in (str(folder / "note.txt"), f"../{folder.name}/note.txt"):
            answer = await files.handle({"tool": "file_read", "args": {"path": path}})
            refused.append(not answer["ok"])
        for tool, args in (("kanban_complete", {"summary": "taken over"}), ("kanban_block", {"reason": "stop"}),
                           ("kanban_heartbeat", {}), ("kanban_comment", {"body": "x"}),
                           ("kanban_attach", {"filename": "x.txt", "content_base64": "eA=="})):
            answer = await call(files, tool, {"task_id": other.task_id, **args}, actor=agent_id)
            refused.append(answer["ok"] is False and "another task" in answer["error"])
        await go.wait()
        assert (await call(files, "kanban_complete", {"summary": f"{own} is built"}, actor=agent_id))["ok"]

    desk.controller.runner = runner
    for row in await desk.propose("alpha"):
        desk.approve(row["queue_id"])
    first = asyncio.create_task(asyncio.to_thread(
        _follow, app, "alpha", start, lambda seen: [e["kind"] for e in seen].count("claimed") == 2))
    tick = asyncio.create_task(desk.controller.approved_tick())
    try:
        await asyncio.wait_for(both.wait(), 20)
        elsewhere = await desk.add("not for them", board="beta")     # beta has events with the same numbers
        await desk.says("--board", "beta", "comment", elsewhere, "hello")
        seen, cursor = await asyncio.wait_for(first, 20)
        assert {seats[name][0].task_id for name in seats} == {one, two}
        assert len({seats[name][0].run_id for name in seats}) == 2
        go.set()
        await asyncio.wait_for(tick, 20)
    finally:
        go.set()
        tick.cancel()
        await asyncio.gather(tick, first, return_exceptions=True)
    assert len(refused) == 14 and all(refused), refused
    assert desk.status(one, "alpha") == desk.status(two, "alpha") == "done"
    # The page comes back with its cursor: together it saw every event of alpha, each once and in order.
    later, _ = await asyncio.wait_for(asyncio.to_thread(
        _follow, app, "alpha", cursor, lambda seen: [e["kind"] for e in seen].count("completed") == 2), 20)
    written = desk.rows("SELECT id, task_id, kind FROM task_events WHERE id > ? ORDER BY id", start, board="alpha")
    assert [(e["id"], e["task_id"], e["kind"]) for e in seen + later] == [(e["id"], e["task_id"], e["kind"]) for e in written]
    assert {e["task_id"] for e in seen + later} == {one, two}
    summaries = {row["task_id"]: row["summary"] for row in desk.rows("SELECT task_id, summary FROM task_runs", board="alpha")}
    assert summaries == {one: "one is built", two: "two is built"}
    await desk.look()
    assert len(desk.posts) == 1 and "first job" in desk.posts[0][1], desk.posts


# ── one of two is lost ──────────────────────────────────────────────────────


def _two_until_killed(home: str) -> None:
    """A hub with two workers: the reviewer has handed its card in, the other one is still on its own."""
    async def runner(_orch, *, agent_id, **_kwargs):
        context = current_context()
        if agent_id == "reviewer":
            with kb.connect_closing() as conn:
                assert kb.complete_task(conn, context.task_id, result="read", expected_run_id=context.run_id)
        print("working", flush=True)
        await asyncio.Event().wait()

    async def work():
        controller, orch, *_ = fixture_runtime(Path(home), pytest.MonkeyPatch(), head=FileHead(Path(home) / "head"))
        controller.runner = runner
        for row in (await controller.request(OWNER))["queued"]:
            orch.autonomy_queue.transition(row["queue_id"], TaskStatus.APPROVED, decided_by="owner", decision="approve")
        await controller.approved_tick()

    asyncio.run(work())


@contextmanager
def _other_hub(home):
    code = "import sys; from tests.test_h581_kanban_two_workers import _two_until_killed as f; f(sys.argv[1])"
    process = subprocess.Popen([sys.executable, "-c", code, str(home)], cwd=ROOT, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, encoding="utf-8", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    try:
        for _ in range(2):
            line = process.stdout.readline().strip()
            assert line == "working", line + process.stderr.read()
        yield process
    finally:
        process.kill()
        process.communicate()


@pytest.mark.asyncio
async def test_a_lost_worker_is_let_go_once_while_the_other_one_keeps_its_card(tmp_path, monkeypatch):
    hub = _hub(tmp_path, monkeypatch)
    lost, handed_in = create(hub.controller, title="build"), create(hub.controller, title="read", assignee="reviewer")
    hub.settings.update({"llm.kanban_max_workers": 4, "llm.kanban_max_workers_per_agent": 4})
    with _other_hub(tmp_path) as process:
        kept = create(hub.controller, title="paint")
        async with hub.at_work(kept) as worker:
            run = worker.scope.run_id
            assert (await hub.controller.watch())["reclaimed"] == [], "both are at work"
            assert hub.card(lost)["status"] == hub.card(kept)["status"] == "running"
            process.kill()
            process.wait()
            gone = hub.card(lost)["current_run_id"]
            answer = await hub.controller.watch()
            assert [(row["task_id"], row["run_id"]) for row in answer["reclaimed"]] == [(lost, gone)]
            assert (await hub.controller.watch())["reclaimed"] == [], "once"
            assert (hub.card(lost)["status"], hub.card(lost)["block_kind"]) == ("blocked", "needs_input")
            assert (hub.card(kept)["status"], hub.card(kept)["current_run_id"]) == ("running", run)
            assert hub.card(handed_in)["status"] == "done"
            assert await hub.propose() == [], "nothing starts a second time by itself"
            with kanban_scope(worker.scope):                         # the one that stayed goes on and hands in
                said = await call(server_for(hub.controller.home), "kanban_complete", {"summary": "painted"})
            assert said["ok"], said
    assert (await hub.terminal("unblock", lost))["ok"]
    assert (await hub.attempt(lost)).status == "done"
    runs = hub.rows("SELECT task_id, outcome FROM task_runs ORDER BY id")
    assert [(row["task_id"], row["outcome"]) for row in runs if row["task_id"] == lost] == [
        (lost, "blocked"), (lost, "completed")]
    assert sorted(row["task_id"] for row in runs if row["task_id"] != lost) == sorted([handed_in, kept])


# ── the terminal follows ────────────────────────────────────────────────────


class _Line:
    """The owner's terminal on a real hub. *between* runs before each page is asked for."""

    def __init__(self, client, between):
        self.client, self.between, self.asked = client, list(between), []

    def get(self, path):
        if not self.between:
            raise KeyboardInterrupt
        step = self.between.pop(0)
        if step is not None:
            step()
        self.asked.append(path)
        answer = self.client.get(path, headers=OWNER_HEADERS)
        assert answer.status_code == 200, answer.text
        return answer.json()


def _run(line, *argv):
    out, err = io.StringIO(), io.StringIO()
    code = main(["kanban", *argv], context=Context(environ={}, out=out, err=err, client_factory=lambda _: line))
    return code, out.getvalue().splitlines(), err.getvalue()


def test_the_terminal_follows_one_board_over_a_restart_without_a_gap_or_a_repeat(active, monkeypatch):  # noqa: F811
    client, _ = active
    waited = []
    monkeypatch.setattr(kanban_watch.time, "sleep", waited.append)
    monkeypatch.setattr(dashboard_api, "_EVENT_PAGE", 5)

    def tell(*argv):
        answer = client.post("/api/kanban/command", headers=OWNER_HEADERS, json={"argv": list(argv)}).json()
        assert answer["ok"], answer
        return answer["output"]

    def add(board, title, *more):
        return json.loads(tell("--board", board, "create", title, "--json", *more))["id"]

    for board in ("alpha", "beta"):
        tell("boards", "create", board)
    tell("boards", "switch", "alpha")
    old = add("alpha", "old")
    made = {}

    def busy():
        made["a"] = add("alpha", "build \x1b[31mred", "--assignee", "jarvis")
        made["b"] = add("beta", "elsewhere")
        tell("boards", "switch", "beta")                             # what is followed does not change with it
        for number in range(12):                                    # more than one page
            tell("--board", "alpha", "comment", made["a"], f"note {number}")

    def away():
        if "gone" not in made:
            made["gone"] = tell("--board", "alpha", "block", made["a"], "which one?")
        raise HubUnavailable("http://127.0.0.1:1", "refused")

    code, lines, err = _run(_Line(client, [None, busy, None, away, away, None, None]), "watch", "--interval", "0.2")
    assert code == 0 and "Following board alpha" in err
    assert err.count("does not answer") == err.count("answers again") == 1, err
    assert [line.split("  ")[2] for line in lines] == ["created"] + ["commented"] * 13 + ["blocked"]
    assert all(made["a"] in line for line in lines) and "\x1b" not in "".join(lines) and "@jarvis" in lines[0]
    assert old not in "".join(lines), "it starts at now"

    code, lines, _ = _run(_Line(client, [None, None]), "--board", "alpha", "tail", old)
    assert code == 0 and [line.split("  ")[2] for line in lines] == ["created"], "the history of the card comes first"
    line = _Line(client, [None, lambda: tell("--board", "alpha", "comment", old, "x"),
                          lambda: tell("--board", "alpha", "assign", old, "reviewer"), None])
    code, lines, _ = _run(line, "--board", "alpha", "watch", "--assignee", "Reviewer", "--kinds", "assigned, blocked")
    assert [one.split("  ")[2] for one in lines] == ["assigned"], lines
    for bad in ("nan", "0", "-1", "inf"):
        code, _, err = _run(_Line(client, [None]), "watch", f"--interval={bad}")
        assert code == 2 and "seconds" in err


@pytest.mark.parametrize("same_port", [True, False])
def test_the_terminal_finds_a_named_profile_again_after_its_restart(tmp_path, monkeypatch, same_port):
    """Its hub is a new run then, perhaps on another port, and has no address while it is away."""
    environ = {"JARVIS_PROFILE": "work", "JARVIS_HOME": str(tmp_path)}
    profile_endpoint.data_root(environ).mkdir(parents=True)
    state, up, asked = SimpleNamespace(), [], []

    class Hub(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            return

        def do_GET(self):
            answer = {}
            if self.path != "/healthz":
                asked.append(parse_qs(urlsplit(self.path).query).get("since"))
                answer = {"board": "default", "cursor": len(asked), "more": False, "events": []}
            self.send_response(502 if answer and len(asked) == 4 else 200)              # a proxy whose hub is gone
            self.send_header(profile_endpoint.HEADER, state.profile_run)
            self.end_headers()
            self.wfile.write(json.dumps(answer).encode())

    def start(port=0):
        server = ThreadingHTTPServer(("127.0.0.1", port), Hub)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        record = profile_endpoint.publish(state, environ, server.server_address[1])
        record.__enter__()
        up.append((server, record))

    def stop():
        server, record = up.pop()
        record.__exit__(None, None, None)
        server.shutdown()
        server.server_close()
        return server.server_address[1]

    def pause(_seconds):
        if not steps:
            raise KeyboardInterrupt
        steps.pop(0)()

    steps = [lambda: ports.append(stop()), lambda: None, lambda: start(ports[0] if same_port else 0),
             lambda: None, lambda: None, lambda: None]
    ports, err = [], io.StringIO()
    monkeypatch.setattr(kanban_watch.time, "sleep", pause)
    start()
    try:
        code = main(["kanban", "watch"], context=Context(environ=environ, out=io.StringIO(), err=err))
    finally:
        stop()
    assert code == 0 and err.getvalue().count("answers again") == 2, err.getvalue()
    assert asked == [None, ["1"], ["2"], ["3"], ["3"]], "it goes on from where it was"


def test_a_page_of_events_is_the_owners_and_of_one_board_that_exists(active):  # noqa: F811
    client, orch = active
    path = "/api/kanban/events"
    assert client.get(path).status_code == 401
    client.post("/api/kanban/command", headers=OWNER_HEADERS, json={"argv": ["init"]})
    for query, code in (("?since=-1", 422), ("?since=x", 422), (f"?since={2**63}", 422), ("?board=../../etc", 400),
                        ("?board=nowhere", 404), ("?task_id=t_none", 404), ("?since=999", 200)):
        assert client.get(path + query, headers=OWNER_HEADERS).status_code == code, query
    assert client.get(path + "?since=999", headers=OWNER_HEADERS).json() == {
        "board": "default", "cursor": 0, "more": False, "events": []}, "a board that was made anew is followed from there"
    orch.get_setting = lambda key, default=None: False
    assert client.get(path, headers=OWNER_HEADERS).status_code == 503

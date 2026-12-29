"""H037, H075 — a parked card goes on by itself on its date, on every board and after a restart; the
cards it depends on are looked at again; a board the owner paused stays paused.

The real coordinator loop, boards on disk, signed queue, worker tick, HTTP routes, terminal verbs and
owner chat command. Only the model turn and the clock are stand-ins.
"""
from __future__ import annotations

import asyncio
import io
import json
import sqlite3
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import autonomy_coordinator, estop
from agents.core.autonomy.queue import TaskStatus
from agents.core.autonomy.schedule_timezone import app_schedule_timezone
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.commands import Principal, build_default_registry
from agents.core.kanban import cli, wakes
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.dispatcher import KanbanDispatcher
from agents.core.kanban.upstream import kanban_db as kb
from tests.test_h467_kanban_reclaim_breaker import Hub, _claim_left_behind
from tests.test_hermes_kanban_dispatcher import fixture_runtime
from tests.test_web_tools_wiring import _coordinator

pytestmark = pytest.mark.asyncio
OWNER_CHAT = Principal(channel="telegram", sender="42", admin=True)


class House(Hub):
    """The hub of the tests beside this one, with the coordinator a real hub runs."""

    def __init__(self, tmp_path, monkeypatch):
        controller, orch, settings, self.seen, _calls = fixture_runtime(tmp_path, monkeypatch)
        super().__init__(controller, orch, settings, monkeypatch)
        for name, value in vars(_coordinator({})._orch).items():         # what else the wiring of a hub reads
            vars(orch).setdefault(name, value)
        orch.agents = {name: SimpleNamespace() for name in orch.agents}
        monkeypatch.setattr(cli, "data_path", lambda *_: controller.home)
        monkeypatch.setattr(autonomy_coordinator, "autonomy_tick_seconds", lambda _orch: 0.01)
        self.stopped = False
        monkeypatch.setattr(estop, "check_paused", lambda *_: self.stopped)
        self.ahead = 0
        monkeypatch.setattr(wakes, "time", SimpleNamespace(time=lambda: time.time() + self.ahead))
        self.restart()

    def restart(self):
        """What a new process has: nothing but the files, and the wiring of a hub."""
        own = self.controller
        self.controller = KanbanDispatcher(self.orch, home=own.home, runner=own.runner)
        self.coordinator = self.orch._autonomy = AutonomyCoordinator(self.orch)
        self.coordinator._kanban_dispatcher = self.controller
        worker = self.orch.autonomy
        worker._kind_holds.clear()
        kernel, signer = worker._mediation_kernel, worker._mediation_signer
        worker.executor = self.coordinator.build_executor().execute
        worker._mediation_kernel, worker._mediation_signer = kernel, signer      # the wiring binds the hub's own

    async def look(self, until=None, passes=3):
        """Run the watcher loop of the hub until *until* holds, or for a few whole passes."""
        done, watch = 0, self.controller.watch

        async def counted():
            nonlocal done
            answer = await watch()
            done += 1
            return answer

        self.controller.watch = counted
        loop = asyncio.create_task(self.coordinator.watch_boards())
        try:
            async with asyncio.timeout(10):
                while not (until() if until else done >= passes):
                    await asyncio.sleep(0.01)
        finally:
            self.controller.watch = watch
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)

    async def says(self, *argv):
        said = await self.terminal(*argv)
        assert said["ok"], said
        return said["output"]

    async def add(self, title, *options, board="default"):
        out = await self.says("--board", board, "create", title, "--assignee", "jarvis", "--json", *options)
        return json.loads(out)["id"]

    def status(self, tid, board="default"):
        return self.card(tid, board)["status"]

    def woken(self, tid, board="default"):
        return [json.loads(row["payload"]) for row in self.rows(
            "SELECT payload FROM task_events WHERE task_id = ? AND kind = 'deadline_woken'", tid, board=board)]

    def damage(self, board, left=b"not a database" * 100):
        """Leave *left* in the place of the board's database."""
        folder = self.controller.home / "kanban" / "boards" / board
        for file in folder.glob("kanban.db*"):
            file.unlink()
        (folder / "kanban.db").write_bytes(left)
        kb._INITIALIZED_PATHS.discard(str((folder / "kanban.db").resolve()))

    def approve(self, qid):
        self.queue.transition(qid, TaskStatus.APPROVED, decided_by="owner", decision="approve")

    async def chat(self, line, principal=OWNER_CHAT):
        return await build_default_registry().dispatch("/kanban " + line, orch=self.orch, principal=principal)


@pytest.fixture
def house(tmp_path, monkeypatch):
    return House(tmp_path, monkeypatch)


# ── the date ────────────────────────────────────────────────────────────────


async def test_a_parked_card_wakes_after_a_restart_and_waits_for_the_card_it_depends_on(house):
    house.settings.update({"llm.kanban_dispatch": False})           # nothing may start work, and it wakes all the same
    parent = await house.add("measure")
    child = await house.add("cut", "--parent", parent)
    free = await house.add("sweep")
    said = await house.says("schedule", child, "the wood comes first", "--at", "+2h", "--ids", free)
    due = wakes.shown(int(time.time()) + 7200)[:13]
    assert f"Scheduled {child} until {due}" in said and f"Scheduled {free} until {due}" in said
    assert f"wakes:     {due}" in await house.says("show", child)

    house.restart()
    await house.look()
    assert house.status(child) == house.status(free) == "scheduled", "before its date nothing happens"
    house.ahead = 7200 + 300
    await house.look(until=lambda: house.woken(child) and house.woken(free))
    assert (house.status(child), house.status(free)) == ("todo", "ready"), "the open card still holds it back"
    event, = house.woken(child)
    assert event["status"] == "todo" and 299 <= event["late_seconds"] <= 310, event

    marks = house.rows("SELECT MAX(id) AS n FROM task_events")
    await house.look()
    assert marks == house.rows("SELECT MAX(id) AS n FROM task_events"), "it is at rest"
    await house.says("complete", parent, "--summary", "measured")
    await house.look()
    assert house.status(child) == "ready" and len(house.woken(child)) == 1
    assert house.queue.list() == [], "waking proposes nothing"


async def test_only_the_newest_date_counts_and_a_card_the_owner_took_back_has_none(house):
    moved, taken, plain = [await house.add(title) for title in ("moved", "taken", "plain")]
    await house.says("schedule", moved, "--ids", taken, "--at", "in 1 hour")
    refused = await house.terminal("schedule", moved)
    assert not refused["ok"] and "`--at` gives it a new date" in refused["output"]
    await house.says("schedule", moved, "--at", "in 3 days")
    await house.says("unblock", taken)
    await house.says("schedule", taken)                              # parked again, this time without a date
    await house.says("schedule", plain)
    house.ahead = 2 * 86400
    await house.look()
    assert {house.status(tid) for tid in (moved, taken, plain)} == {"scheduled"}
    house.ahead = 3 * 86400 + 60
    await house.look(until=lambda: house.woken(moved))
    assert [house.status(tid) for tid in (moved, taken, plain)] == ["ready", "scheduled", "scheduled"]


async def test_two_hubs_that_look_at_once_wake_a_card_once(house):
    cards = [await house.add(f"card {number}") for number in range(5)]
    await house.says("schedule", cards[0], "--ids", *cards[1:], "--at", "+1h")
    house.ahead = 3700
    other = KanbanDispatcher(house.orch, home=house.controller.home)

    def wake(_):
        with (kanban_scope(KanbanContext(other.home, "dispatcher", can_mutate=True)), kb.connect_closing() as conn):
            return wakes.wake_due(conn)

    found = await asyncio.gather(house.controller.watch(), other.watch(), *(asyncio.to_thread(wake, n) for n in range(4)))
    assert all(len(house.woken(tid)) == 1 for tid in cards), found


async def test_a_date_the_owner_moves_while_the_watcher_looks_is_kept(house, monkeypatch):
    tid = await house.add("sweep")
    await house.says("schedule", tid, "--at", "+1h")
    house.ahead, read = 3700, wakes.dates

    def moved_meanwhile(conn, task_id=None):
        found = read(conn, task_id)
        if task_id is None:                                          # listed as due, not yet woken
            assert kb.schedule_task(conn, tid, wake_at=int(time.time()) + 90_000)
        return found

    monkeypatch.setattr(wakes, "dates", moved_meanwhile)
    await house.controller.watch()
    assert house.status(tid) == "scheduled" and house.woken(tid) == []


async def test_a_card_in_review_that_was_blocked_and_parked_wakes_for_its_reviewer(house):
    tid = await house.add("read it")
    await house.says("request-review", tid)
    archive = (await house.post("/boards/default/export")).json()["archive"]
    await house.says("boards", "import", archive, "--as", "copy")
    assert house.status(tid, "copy") == "blocked", "a board that arrives holds its cards"
    await house.says("--board", "copy", "schedule", tid, "--at", "+1h")
    house.ahead = 3700
    await house.look(until=lambda: house.woken(tid, "copy"))
    assert house.status(tid, "copy") == house.woken(tid, "copy")[0]["status"] == "review"


async def test_a_date_comes_while_a_worker_is_busy_and_after_an_emergency_stop(house):
    busy, late = await house.add("long work"), await house.add("later")
    await house.says("schedule", late, "--at", "+1h")
    async with house.at_work(busy):
        house.ahead, house.stopped = 3700, True
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.2):
                await house.look()
        assert house.status(late) == "scheduled", "under the emergency stop nothing moves"
        house.stopped = False
        await house.look(until=lambda: house.woken(late))
        assert (house.status(busy), house.status(late)) == ("running", "ready")
    house.settings["llm.kanban"] = False                             # also what safe mode does
    assert (await house.controller.watch())["status"] == "refused"


async def test_a_running_hub_watches_its_boards_until_it_stops(house, monkeypatch):
    from agents.core.orchestrator import Orchestrator

    tid = await house.add("sweep")
    await house.says("schedule", tid, "--at", "+1h")
    house.ahead = 3700

    async def nothing(*_args, **_kwargs):
        return None

    hub = Orchestrator.__new__(Orchestrator)
    hub.__dict__.update(
        _autonomy=house.coordinator, memory=None, oracle_bridge=None,
        channel_manager=SimpleNamespace(channels={}, start_all=nothing, stop_all=nothing),
        heartbeat_scheduler=SimpleNamespace(start=lambda _orch: None, stop=lambda: None),
        plugin_manager=SimpleNamespace(close_all=nothing), _settings_watcher_loop=nothing,
        _scheduler=SimpleNamespace(schedule_all=lambda: None), components=SimpleNamespace(summary=dict),
        get_setting=house.orch.get_setting)
    monkeypatch.setattr(house.coordinator, "wire", lambda: None)
    monkeypatch.setattr(house.coordinator, "loop", nothing)
    monkeypatch.setattr("agents.core.channels.outbound_safety.install_known_secret_redactor", lambda *_a, **_k: None)
    await hub.start_channels()
    try:
        async with asyncio.timeout(10):
            while not house.woken(tid):
                await asyncio.sleep(0.01)
    finally:
        watcher = hub._board_watch_task
        await hub.stop_channels()
    assert watcher.done() and house.status(tid) == "ready"


async def test_a_date_that_is_none_is_refused_with_a_reason_and_the_card_stays(house):
    tid = await house.add("sweep")
    for said, why in (("yesterday", "could not find a time"), ("2020-01-01 09:00", "has already passed"),
                      ("every 2 hours", "repeating time"), ("at 9", "repeating time"), ("", "no date given"),
                      ("2026-02-30 09:00", "not a real date"), ("+0m", "at least one minute"),
                      ("in 900 days", "within a year"), ("2h; rm", "say the delay alone")):
        refused = await house.terminal("schedule", tid, f"--at={said}")
        assert not refused["ok"] and why in refused["output"] and "tomorrow at 9" in refused["output"], (said, refused)
        answer = await house.client.patch(f"/api/kanban/tasks/{tid}", json={"status": "scheduled", "wake_at": said})
        assert answer.status_code == 400 and why in answer.json()["detail"], (said, answer.text)
        assert house.status(tid) == "ready"


async def test_the_board_page_parks_shows_and_moves_a_date_on_the_owners_clock(house):
    tid = await house.add("sweep")
    day = f"{time.gmtime().tm_year + (time.gmtime().tm_mon > 5)}-06-01"
    path = f"/api/kanban/tasks/{tid}"
    parked = await house.client.patch(path, json={"status": "scheduled", "wake_at": f"{day}T09:00", "block_reason": "rest"})
    assert parked.is_success, parked.text
    shown = (await house.client.get(path)).json()["task"]["wake_at"]
    zone = app_schedule_timezone()
    assert wakes.shown(shown) == f"{day} 09:00 ({zone})"
    column = next(c for c in (await house.client.get("/api/kanban/board")).json()["columns"] if c["name"] == "scheduled")
    assert [(card["id"], card["wake_at"]) for card in column["tasks"]] == [(tid, shown)]
    moved = await house.client.patch(path, json={"status": "scheduled", "wake_at": f"{day}T09:00:00+00:00"})
    assert moved.is_success and (await house.client.get(path)).json()["task"]["wake_at"] != shown
    assert (await house.client.patch(path, json={"title": "x", "wake_at": "+2h"})).status_code == 400
    assert (await house.client.patch(path, json={"status": "ready"})).is_success
    assert (await house.client.get(path)).json()["task"]["wake_at"] is None


# ── every board ─────────────────────────────────────────────────────────────


async def test_the_watcher_recovers_every_board_though_one_cannot_be_read(house, caplog):
    house.settings.update({"llm.kanban_dispatch": False, "llm.tool_loop_enabled": False})
    for slug in ("alpha", "broken", "zeta"):
        await house.says("boards", "create", slug)
    lost, run_id = _claim_left_behind(house, "alpha", "lost", expires_in=-60)
    parked = await house.add("later", board="zeta")
    await house.says("--board", "zeta", "schedule", parked, "--at", "+1h")
    house.damage("broken")
    house.restart()
    house.ahead = 3700
    await house.look()
    card = house.card(lost, "alpha")
    assert (card["status"], card["block_kind"]) == ("blocked", "needs_input")
    assert house.rows("SELECT outcome FROM task_runs WHERE id = ?", run_id, board="alpha") == [{"outcome": "blocked"}]
    assert house.status(parked, "zeta") == "ready"
    assert len([r for r in caplog.records if "broken could not be read" in r.getMessage()]) == 1, "said once, not each minute"


@pytest.mark.parametrize("damage", [b"\xff\xfe{[", b"[" * 200_000, b'{"created_at": ' + b"9" * 6000 + b"}"],
                         ids=["not text", "nested without end", "a number no program reads"])
async def test_a_board_description_that_cannot_be_read_keeps_no_other_board_waiting(house, damage):
    await house.says("boards", "create", "alpha")
    parked = await house.add("later")
    await house.says("schedule", parked, "--at", "+1h")
    (house.controller.home / "kanban" / "boards" / "alpha" / "board.json").write_bytes(damage)
    house.ahead = 3700
    await house.look(until=lambda: house.woken(parked))
    assert house.status(parked) == "ready"


async def test_a_board_in_a_folder_without_rights_keeps_no_other_board_waiting_or_off_the_page(house):
    await house.says("boards", "create", "alpha")
    parked = await house.add("later")
    await house.says("schedule", parked, "--at", "+1h")
    folder = house.controller.home / "kanban" / "boards" / "alpha"
    folder.chmod(0)
    house.ahead = 3700
    try:
        await house.look(until=lambda: house.woken(parked))
        assert house.status(parked) == "ready"
        assert "alpha" in await house.says("boards", "list")
        page = await house.client.get("/api/kanban/boards")
        assert page.is_success and [board["slug"] for board in page.json()["boards"]] == ["default", "alpha"]
    finally:
        folder.chmod(0o700)


async def test_a_damaged_board_is_still_listed_and_shown(house):
    for slug in ("broken", "torn"):
        await house.says("boards", "create", slug)
    await house.says("boards", "switch", "broken")
    await house.says("boards", "pause", "default")
    whole = (house.controller.home / "kanban" / "boards" / "torn" / "kanban.db").read_bytes()
    house.damage("broken")
    house.damage("torn", whole[:100] + b"\xff" * (len(whole) - 100))       # its head still says what it was
    listed = json.loads(await house.says("boards", "list", "--json"))
    assert {board["slug"]: board["dispatch_paused"] for board in listed} == {
        "default": True, "broken": None, "torn": None}
    assert (await house.says("boards", "list")).count("[paused]") == 1
    assert "Current board: broken" in await house.says("boards", "show")
    config = await house.client.get("/api/kanban/config")
    assert config.is_success and config.json()["dispatch_paused"] is None
    page = await house.client.get("/api/kanban/boards")
    assert page.is_success and {b["slug"]: (b["dispatch_paused"], b["total"]) for b in page.json()["boards"]} == {
        "default": (True, 0), "broken": (None, None), "torn": (None, None)}, "no number for the cards nobody can count"
    for verb, board, why in (("pause", "broken", "not a database"), ("export", "broken", "not a database"),
                             ("pause", "torn", "corrupt kanban DB")):
        said = await house.terminal("boards", verb, board)
        assert not said["ok"] and why in said["output"], said


# ── a paused board ──────────────────────────────────────────────────────────


async def test_owner_chat_parks_moves_and_wakes_a_card_and_its_board_stays_paused(house):
    tid = await house.add("sweep")
    guest = await house.chat("boards pause", Principal(channel="telegram", sender="7"))
    assert guest.status == "refused" and not (await house.client.get("/api/kanban/config")).json()["dispatch_paused"]
    assert "is paused" in (await house.chat("boards pause default")).reply
    assert "Scheduled" in (await house.chat(f"schedule {tid} --at 'in 2 hours'")).reply
    archive = json.loads((await house.chat("boards export --json")).reply)["archive"]
    got = json.loads((await house.chat(f"boards import {archive} --as copy --json")).reply)
    assert got["dispatch_paused"] and [note for note in got["warnings"] if "keeps its date" in note], got
    assert [note for note in got["warnings"] if "boards resume copy" in note]

    house.restart()
    house.ahead = 7300
    await house.look(until=lambda: house.woken(tid) and house.woken(tid, "copy"))
    assert house.status(tid) == house.status(tid, "copy") == "ready"
    await house.controller.tick()                                    # the whole pass, with every switch on
    for board in ("default", "copy"):
        said = await house.chat(f"--board {board} dispatch")
        assert f"boards resume {board}" in said.reply, said.reply
        preview = (await house.client.post(f"/api/kanban/dispatch?dry_run=true&board={board}")).json()
        assert preview["would_queue"] == [] and preview["skipped"][0]["reason"] == "board_paused"
    assert house.queue.list() == []
    listed = (await house.client.get("/api/kanban/boards")).json()["boards"]
    assert {board["slug"]: board["dispatch_paused"] for board in listed} == {"default": True, "copy": True}
    assert (await house.chat("boards list")).reply.count("[paused]") == 2

    assert "goes on" in (await house.chat("boards resume default")).reply
    await house.controller.tick()
    row, = house.queue.list()
    assert (row.payload["board"], row.payload["task_id"], row.status) == ("default", tid, "blocked"), "it waits for a yes"
    assert "--board" not in row.payload and house.seen == []


async def test_a_change_to_a_board_that_is_refused_does_not_pause_it(house):
    path = "/api/kanban/boards/default"
    refused = await house.client.patch(path, json={"dispatch_paused": True, "default_workdir": "relative"})
    assert refused.status_code in (400, 403), refused.text
    assert (await house.client.get("/api/kanban/config")).json()["dispatch_paused"] is False
    both = await house.client.patch(path, json={"dispatch_paused": True, "name": "Home"})
    assert both.is_success and both.json()["board"]["dispatch_paused"] is True and both.json()["board"]["name"] == "Home"


async def test_a_pause_and_an_export_are_for_the_board_that_is_named_either_way(house):
    for slug in ("alpha", "beta"):
        await house.says("boards", "create", slug)
    await house.says("boards", "switch", "alpha")
    await house.says("--board", "beta", "boards", "pause")
    listed = json.loads(await house.says("boards", "list", "--json"))
    assert {board["slug"] for board in listed if board["dispatch_paused"]} == {"beta"}
    assert "'beta' goes on" in await house.says("--board", "beta", "boards", "resume")
    for argv, board in ((("--board", "beta", "boards", "export"), "beta"), (("boards", "export"), "alpha"),
                        (("--board", "beta", "boards", "export", "default"), "default")):
        assert json.loads(await house.says(*argv, "--json"))["board"] == board, argv


async def test_what_the_owner_approved_waits_while_its_board_is_paused_and_holds_nobody_up(house):
    house.settings.update({"llm.kanban_max_workers": 1})
    await house.says("boards", "create", "other")
    first, second = await house.add("first"), await house.add("second", board="other")
    row, = await house.propose()
    house.approve(row["queue_id"])
    paused = await house.client.patch("/api/kanban/boards/default", json={"dispatch_paused": True})
    assert paused.is_success and paused.json()["board"]["dispatch_paused"] is True, paused.text
    await house.controller.approved_tick()
    await house.orch.autonomy.tick()                                 # the way a hub with dispatch off, or in Off, takes
    assert house.queue.get(row["queue_id"]).status == "approved" and house.status(first) == "ready"
    theirs, = await house.propose("other")                           # the only place is free for the other board
    house.approve(theirs["queue_id"])
    await house.controller.approved_tick()
    assert house.status(second, "other") == "done" and house.queue.get(row["queue_id"]).status == "approved"

    house.restart()
    await house.controller.approved_tick()
    assert house.status(first) == "ready", "a restart does not start it"
    assert (await house.client.patch("/api/kanban/boards/default", json={"dispatch_paused": False})).is_success
    await house.controller.approved_tick()
    assert house.status(first) == "done", "the same approval, untouched by the pause"


async def test_a_worker_at_work_finishes_on_a_board_that_is_paused_meanwhile(house):
    one, two = await house.add("one"), await house.add("two")
    house.settings.update({"llm.kanban_max_workers": 2, "llm.kanban_max_workers_per_agent": 2})
    rows = await house.propose()
    go, own = asyncio.Event(), house.controller.runner

    async def runner(*args, **kwargs):
        go.set()
        await asyncio.sleep(0.05)
        return await own(*args, **kwargs)

    house.controller.runner = runner
    house.approve(rows[0]["queue_id"])
    tick = asyncio.create_task(house.controller.approved_tick())
    await asyncio.wait_for(go.wait(), 5)
    await house.says("boards", "pause")
    house.approve(rows[1]["queue_id"])                               # there is room for it in this very tick
    await tick
    assert sorted(house.status(tid) for tid in (one, two)) == ["done", "ready"]
    assert "was paused already" in await house.says("boards", "pause")


async def test_a_pause_stops_the_row_that_was_already_picked_to_run_next(house):
    house.settings.update({"llm.kanban_max_workers": 2, "llm.kanban_max_workers_per_agent": 2})
    for title in ("one", "two"):
        await house.add(title)
    first, second = await house.propose()
    own = house.controller.runner

    async def runner(*args, **kwargs):
        with (kanban_scope(KanbanContext(house.controller.home, "owner", can_mutate=True)), kb.connect_closing() as conn):
            wakes.set_paused(conn, True)
        return await own(*args, **kwargs)

    house.controller.runner = runner
    for row in (first, second):
        house.approve(row["queue_id"])
    await house.orch.autonomy.tick()                                 # one after the other
    assert [house.queue.get(row["queue_id"]).status for row in (first, second)] == ["done", "approved"]


async def test_an_archive_cannot_wake_a_card_that_the_owner_here_has_not_seen(house):
    past, odd = await house.add("past"), await house.add("odd")
    await house.says("schedule", past, "--ids", odd, "--at", "+1h")
    archive = Path((await house.post("/boards/default/export")).json()["archive"])
    work = house.controller.home / "made"
    work.mkdir()
    with tarfile.open(archive) as tar:
        meta = json.loads(tar.extractfile("board.json").read())
        (work / "kanban.db").write_bytes(tar.extractfile("kanban.db").read())
    assert "dispatch_paused" not in meta
    with sqlite3.connect(work / "kanban.db") as conn:
        for tid, value in ((past, 1000), (odd, 10 ** 40)):
            conn.execute("UPDATE task_events SET payload = ? WHERE task_id = ? AND kind = 'scheduled'",
                         (json.dumps({"wake_at": value}), tid))
    conn.close()
    with tarfile.open(work / "evil.tar.gz", "w:gz") as tar:
        tar.add(work / "kanban.db", "kanban.db")
        data = json.dumps({**meta, "dispatch_paused": "no"}).encode()
        info = tarfile.TarInfo("board.json")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    got = await house.post("/boards/import", {"archive": str(work / "evil.tar.gz"), "slug": "evil"})
    assert got.is_success and got.json()["dispatch_paused"] is True, got.text     # not a clear "no": paused
    await house.look()
    assert (house.status(past, "evil"), house.status(odd, "evil")) == ("blocked", "scheduled")
    assert (await house.client.get("/api/kanban/board?board=evil")).is_success


async def test_an_endless_verb_says_what_to_use_instead(house):
    for verb, instead in (("watch", "updates itself"), ("daemon", "by itself"), ("tail t_1", "kanban runs")):
        said = await house.chat(verb)
        assert "would not end" in said.reply and instead in said.reply, said.reply

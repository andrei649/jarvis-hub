"""H466 — a board goes to another computer whole or not at all, and a card whose worker died with
its hub is recovered by the next hub, on the computer the board was made on or on the one it went to.

Real processes that are killed, the real archive, board database and signed queue, and the routes
and terminal verbs the owner uses. Only the model turn is a stand-in.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

import pytest

from agents.core.autonomy.mediation import MediationHead
from agents.core.autonomy.queue import TaskStatus
from agents.core.kanban import transfer
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from tests.test_f41_writeback_mcp_and_kanban_adapters import _kanban_client
from tests.test_h467_kanban_reclaim_breaker import Hub
from tests.test_hermes_kanban_dispatcher import OWNER, create, fixture_runtime

ROOT = Path(__file__).resolve().parents[1]


class FileHead(list):
    """The queue's anchor, in a file: what a real hub keeps outside the queue database."""

    def __init__(self, path):
        super().__init__([None])
        self.path = path

    def __getitem__(self, _index):
        return MediationHead(**json.loads(self.path.read_text(encoding="utf-8"))) if self.path.exists() else None

    def __setitem__(self, _index, value):
        self.path.write_text(json.dumps(asdict(value)), encoding="utf-8")


def _hub(home: Path, monkeypatch) -> Hub:
    home.mkdir(parents=True, exist_ok=True)
    controller, orch, settings, _seen, _calls = fixture_runtime(home, monkeypatch, head=FileHead(home / "head"))
    return Hub(controller, orch, settings, monkeypatch)


# ── what the processes that get killed run ──────────────────────────────────


def _work_until_killed(home: str) -> None:
    async def runner(*_args, **_kwargs):
        print("working", flush=True)
        await asyncio.Event().wait()

    async def main():
        controller, orch, *_ = fixture_runtime(Path(home), pytest.MonkeyPatch(), head=FileHead(Path(home) / "head"))
        controller.runner = runner
        row, = (await controller.request(OWNER))["queued"]
        orch.autonomy_queue.transition(row["queue_id"], TaskStatus.APPROVED, decided_by="owner", decision="approve")
        await orch.autonomy.tick()

    asyncio.run(main())


def _import_until_killed(home: str, archive: str) -> None:
    def stuck(*_args):
        print("made", flush=True)
        time.sleep(60)

    transfer._hold = stuck                                    # the cards are in, and none is held yet
    with kanban_scope(KanbanContext(Path(home), "owner", can_mutate=True)):
        transfer.import_board_archive(archive, "autumn")


def _kill_when(said: str, function: str, *args) -> None:
    code = f"import sys; from tests.test_h466_kanban_across_restarts import {function} as f; f(*sys.argv[1:])"
    process = subprocess.Popen([sys.executable, "-c", code, *map(str, args)], cwd=ROOT, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, encoding="utf-8")
    try:
        line = process.stdout.readline().strip()
        assert line == said, line + process.stderr.read()
    finally:
        process.kill()
        process.communicate()


@pytest.mark.asyncio
async def test_a_board_survives_a_killed_worker_a_move_and_a_killed_import(tmp_path, monkeypatch):
    old = _hub(tmp_path / "old", monkeypatch)
    build = create(old.controller, title="build")
    paint = create(old.controller, title="paint", parents=[build])
    # 1. The hub dies while a worker is on the card. The next one sees what it left and lets go of it once.
    _kill_when("working", "_work_until_killed", tmp_path / "old")
    lost = old.card(build)
    assert lost["status"] == "running" and lost["claim_lock"]
    page = (await old.client.get(f"/api/kanban/tasks/{build}")).json()["task"]
    assert page["recoverable_run_id"] == lost["current_run_id"], "the page offers the recovery"
    said = await old.terminal("reclaim", build)
    assert said["ok"] and f"run #{lost['current_run_id']}" in said["output"], said
    again = await old.post(f"/tasks/{build}/reclaim", {"expected_run_id": lost["current_run_id"]})
    assert again.json()["status"] == "already_recovered"
    assert (old.card(build)["status"], old.card(paint)["status"]) == ("blocked", "todo")

    # 2. The board goes to another computer, whose first import is killed before its cards are held.
    archive = Path((await old.post("/boards/default/export")).json()["archive"])
    new = _hub(tmp_path / "new", monkeypatch)
    inbox = new.controller.home / "inbox" / archive.name
    inbox.parent.mkdir(parents=True)
    inbox.write_bytes(archive.read_bytes())
    _kill_when("made", "_import_until_killed", new.controller.home, inbox)
    listed = (await new.client.get("/api/kanban/boards")).json()["boards"]
    assert [board["slug"] for board in listed] == ["default"], "there is no half board"
    assert (await new.post("/boards/autumn/export")).status_code == 404
    got = await new.terminal("boards", "import", str(inbox), "--as", "autumn")
    assert got["ok"] and "autumn" in got["output"], got
    assert not list((new.controller.home / "kanban" / "importing").glob("*")), "and nothing of it stays on the disk"

    # 3. There the card goes on where it was left, its history with it, and what waited for it follows.
    assert (new.card(build, "autumn")["status"], new.card(paint, "autumn")["status"]) == ("blocked", "todo")
    history = new.rows("SELECT outcome FROM task_runs WHERE task_id = ?", build, board="autumn")
    assert history == [{"outcome": "blocked"}]
    assert (await new.terminal("--board", "autumn", "unblock", build))["ok"]
    for card in (build, paint):
        row, = await new.propose("autumn")
        assert row["task_id"] == card
        new.queue.transition(row["queue_id"], TaskStatus.APPROVED, decided_by="owner", decision="approve")
        await new.orch.autonomy.tick()
        assert new.card(card, "autumn")["status"] == "done"
    assert old.card(build)["status"] == "blocked", "the board it was made from is as it was"


@pytest.mark.asyncio
async def test_a_card_that_stopped_after_its_failures_is_still_stopped_on_the_other_computer(tmp_path, monkeypatch):
    async def fails(*_args, **_kwargs):
        raise RuntimeError("no")

    old = _hub(tmp_path / "old", monkeypatch)
    old.settings["llm.kanban_failure_limit"] = 1
    old.controller.runner = fails
    tid = create(old.controller)
    await old.attempt(tid)
    archive = (await old.post("/boards/default/export")).json()["archive"]
    new = _hub(tmp_path / "new", monkeypatch)
    inbox = new.controller.home / Path(archive).name
    inbox.parent.mkdir(parents=True, exist_ok=True)
    inbox.write_bytes(Path(archive).read_bytes())
    got = await new.terminal("boards", "import", str(inbox), "--as", "autumn")
    assert got["ok"] and "for you, blocked" not in got["output"], "it is stopped already, not held as a card that could start"
    assert await new.propose("autumn") == [] and new.card(tid, "autumn")["status"] == "blocked"
    shown = await new.terminal("--board", "autumn", "show", tid)
    assert "stopped after 1 failed attempt (the limit for every card)" in shown["output"], shown


def test_a_damaged_archive_leaves_nothing_and_the_whole_one_takes_the_same_name(tmp_path):
    home = tmp_path / "home"
    client = _kanban_client(home)
    card = client.post("/api/kanban/tasks", json={"title": "Paint"}).json()["task"]["id"]
    for data in (b"first", b"second"):                        # the same name twice: two files, two rows
        client.post(f"/api/kanban/tasks/{card}/attachments", files={"file": ("plan.txt", data)})
    whole = Path(client.post("/api/kanban/boards/default/export", json={}).json()["archive"])
    data = whole.read_bytes()
    flipped = bytearray(data)
    flipped[len(data) // 2] ^= 0xFF
    for name, content in (("cut", data[: len(data) // 2]), ("flipped", bytes(flipped)), ("empty", b""), ("text", b"hello")):
        (home / f"{name}.tar.gz").write_bytes(content)
        answer = client.post("/api/kanban/boards/import", json={"archive": f"{name}.tar.gz", "slug": "autumn"})
        assert answer.status_code == 400, (name, answer.status_code, answer.text)
        assert [board["slug"] for board in client.get("/api/kanban/boards").json()["boards"]] == ["default"], name
    assert client.post("/api/kanban/boards/import", json={"archive": str(whole), "slug": "autumn"}).status_code == 200
    files = client.get(f"/api/kanban/tasks/{card}/attachments?board=autumn").json()["attachments"]
    got = {client.get(f"/api/kanban/attachments/{file['id']}?board=autumn").content for file in files}
    assert got == {b"first", b"second"}
    # The name is free again once the board is put away, and a second import there is as whole as the first.
    assert client.delete("/api/kanban/boards/autumn").is_success
    again = client.post("/api/kanban/boards/import", json={"archive": str(whole), "slug": "autumn"}).json()
    assert again["counts"]["attachments"] == 2 and not again["renamed"]


def test_two_imports_at_once_make_two_whole_boards(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    home = tmp_path / "home"
    client = _kanban_client(home)
    for number in range(3):
        client.post("/api/kanban/tasks", json={"title": f"card {number}"})
    archive = client.post("/api/kanban/boards/default/export", json={}).json()["archive"]

    def bring(_):
        with kanban_scope(KanbanContext(home, "owner", can_mutate=True)):
            return transfer.import_board_archive(archive, "same", allow_rename=True)["board"]

    with ThreadPoolExecutor(3) as pool:
        assert sorted(pool.map(bring, range(3))) == ["same", "same-2", "same-3"]
    for board in ("same", "same-2", "same-3"):
        with (kanban_scope(KanbanContext(home, "owner", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            assert len(kb.list_tasks(conn)) == 3

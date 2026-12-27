"""H197 — the owner watches each sub-agent in a tree and sees the files it touched.

The real parts as the hub wires them (``tests.test_h491_child_waits_for_the_owner``): the batch route, the
production sub-agent runner, the tool loop, the file tools on a folder of this test, the approval queue on disk
and the worker that runs an approved edit. Only the models are scripted."""

from __future__ import annotations

import asyncio

import pytest

from agents.core import estop
from agents.core.checkpoint import CheckpointManager
from agents.core.llm.tool_protocol import ToolTurn
from agents.core.observability.tool_events import TOOL_EVENTS
from agents.core.subagent_files import MAX_FILES, ChildFiles
from agents.core.subagents import Transcript
from tests.test_h400_delegation import _Backend
from tests.test_h491_child_waits_for_the_owner import _http, boot  # noqa: F401 — a fixture


@pytest.fixture(autouse=True)
def _running():
    estop.disengage()
    yield
    estop.disengage()


@pytest.fixture
def hub(boot):  # noqa: F811
    hub = boot()
    hub.settings["llm.internal_actuation"] = True       # the panel's own children may ask for an edit
    return hub


async def _batch(hub, monkeypatch, *goals):
    answer = await _http(hub, monkeypatch, "POST", "/api/subagents/batch", {"tasks": [{"task": g} for g in goals]})
    assert answer.status_code == 200, answer.text
    return answer.json()["children"]


async def _listed(hub, monkeypatch):
    return {row["id"]: row for row in (await _http(hub, monkeypatch, "GET", "/api/subagents")).json()["spawns"]}


async def _files(hub, monkeypatch, child):
    body = (await _http(hub, monkeypatch, "GET", f"/api/subagents/{child['id']}/transcript")).json()
    return sorted(({k: v for k, v in row.items() if k != "at"} for row in body["files"]), key=lambda row: row["path"])


async def test_each_child_lists_only_the_files_it_touched_and_an_edit_when_it_has_run(hub, boot, tmp_path, monkeypatch):
    read, found, new = tmp_path / "a.txt", tmp_path / "notes.md", tmp_path / "b.txt"
    read.write_text("alpha", encoding="utf-8")
    found.write_text("the word heron is here", encoding="utf-8")
    hub.children = [_Backend([[("file_read", {"path": str(read)}), ("file_search", {"path": str(tmp_path), "pattern": "heron"}),
                               ("file_read", {"path": str(tmp_path / "absent.txt")})]]),
                    _Backend([("file_write", {"path": str(new), "content": "beta"})])]
    reader, writer = await _batch(hub, monkeypatch, "Read the notes", "Write the summary")
    rows = await _listed(hub, monkeypatch)
    # One batch, one parent, and only the number of files for whoever holds the user token.
    assert len({rows[c["id"]]["batch_id"] for c in (reader, writer)}) == 1
    assert {(rows[c["id"]]["parent"], rows[c["id"]]["batch_size"]) for c in (reader, writer)} == {("jarvis", 2)}
    assert [rows[c["id"]]["files_total"] for c in (reader, writer)] == [2, 1]
    assert str(tmp_path) not in str([{k: v for k, v in row.items() if k not in ("transcript", "result")} for row in rows.values()])

    # What the reader opened and what a search showed it; not the file that is not there.
    assert await _files(hub, monkeypatch, reader) == [{"path": str(read), "op": "read", "state": "read"},
                                                       {"path": str(found), "op": "search", "state": "read"}]
    # The writer has only asked: nothing is written, and the row says which request it waits for.
    task = hub.queue.list(limit=5)[0]
    asked = {"path": str(new), "op": "write", "task_id": task.id}
    assert await _files(hub, monkeypatch, writer) == [{**asked, "state": "waiting"}] and not new.exists()
    decided = await _http(hub, monkeypatch, "POST", f"/autonomy/tasks/{task.id}/decision", {"action": "accept"})
    assert decided.status_code == 200
    assert await _files(hub, monkeypatch, writer) == [{**asked, "state": "running"}]     # approved, not run yet
    await hub.orch.autonomy.tick()
    assert new.read_text(encoding="utf-8") == "beta"
    assert await _files(hub, monkeypatch, writer) == [{**asked, "state": "ran"}]

    # The one that goes on after the answer stands under the one that asked, in the same batch.
    (went_on,) = await hub.manager.resume_decided()
    row = (await _listed(hub, monkeypatch))[went_on]
    assert row["resumed_from"] == writer["delegation_id"] and row["batch_id"] == rows[writer["id"]]["batch_id"]
    await _idle(hub)

    # After a restart the lists are read from the durable rows.
    again = boot()
    assert await _listed(again, monkeypatch) == {}
    assert len(await _files(again, monkeypatch, reader)) == 2
    assert await _files(again, monkeypatch, writer) == [{**asked, "state": "ran"}]


async def _idle(hub):
    for _ in range(400):
        if not hub.manager._background and hub.manager.stats()["active"] == 0:
            return
        await asyncio.sleep(0.005)
    raise AssertionError("a sub-agent is still at work")


async def test_a_refused_edit_is_not_listed_as_a_change(hub, tmp_path, monkeypatch):
    hub.children = [_Backend([("file_write", {"path": str(tmp_path / "b.txt"), "content": "beta"})])]
    (writer,) = await _batch(hub, monkeypatch, "Write the summary")
    task = hub.queue.list(limit=5)[0]
    await _http(hub, monkeypatch, "POST", f"/autonomy/tasks/{task.id}/decision", {"action": "reject"})
    assert [row["state"] for row in await _files(hub, monkeypatch, writer)] == ["refused"]


async def test_a_running_child_shows_its_step_and_the_end_of_what_it_is_writing(hub, tmp_path, monkeypatch):
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    writing, go_on = asyncio.Event(), asyncio.Event()

    class Streaming(_Backend):
        streams_tool_turns = True

        async def generate_tool_turn(self, on_token=None, **kwargs):
            if self.script:
                return await super().generate_tool_turn(**kwargs)
            assert on_token is not None, "the text of a sub-agent is not followed as it is written"
            for piece in ("The file ", "says alpha", ", key ", "sk-ant-api03-" + "A" * 40, " and mo"):
                await on_token(piece)
            writing.set()
            await go_on.wait()
            return ToolTurn(content="The file says alpha", finish_reason="stop")

    # As ``Agent.generate_response`` runs it: the loop's events go to the hub's tool log.
    run_loop = hub.runtime.run
    monkeypatch.setattr(hub.runtime, "run", lambda **kwargs: run_loop(**{"event_sink": TOOL_EVENTS.record, **kwargs}))
    hub.children = [Streaming([("file_read", {"path": str(tmp_path / "a.txt")})])]
    run = asyncio.create_task(_batch(hub, monkeypatch, "Read the file"))
    await asyncio.wait_for(writing.wait(), 10)
    (row,) = (await _listed(hub, monkeypatch)).values()
    assert row["status"] == "running" and row["live"]["type"] == "turn" and row["live"]["turn"] == 2
    assert row["live_text"].startswith("The file says alpha") and row["live_text"].endswith("and")
    assert "sk-ant" not in row["live_text"] and row["files_total"] == 1
    go_on.set()
    await run
    (row,) = (await _listed(hub, monkeypatch)).values()
    assert "live" not in row and "live_text" not in row
    text = (hub.manager.state_dir() / "transcripts").glob("*.jsonl").__next__().read_text(encoding="utf-8")
    assert "key" not in text.split('"type": "end"')[0].split("file_read")[-1]      # the draft is not on disk


async def test_a_job_from_before_the_list_was_kept_does_not_claim_that_it_touched_nothing(hub, tmp_path, monkeypatch):
    (new,) = await _batch(hub, monkeypatch, "Look around")
    hub.queue.delegation_start({"delegation_id": "old", "spawn_id": "sub-old", "boot_id": "b",
                                "transcript_path": str(tmp_path / "gone.jsonl")})
    for child, unknown in ((new, False), ({"id": "old"}, True)):
        body = (await _http(hub, monkeypatch, "GET", f"/api/subagents/{child['id']}/transcript")).json()
        assert body["files"] == [] and body.get("files_unknown", False) is unknown


def test_a_word_still_being_written_is_not_shown(tmp_path):
    transcript = Transcript(None)
    transcript.says("the key is sk-ant-api03-AAAA")
    assert transcript.live()["live_text"] == "the key is"


def test_the_list_keeps_the_edits_and_says_that_more_was_read(tmp_path):
    files = ChildFiles()
    files.note("/x/asked", "write", 7)
    for i in range(MAX_FILES + 5):
        files.note(f"/x/{i}", "read")
        files.note(f"/x/{i}", "read")                 # the same file again is the same row
    kept = files.kept()
    assert len(kept["rows"]) == MAX_FILES and kept["more"] is True
    assert kept["rows"][0]["path"] == "/x/asked" and kept["rows"][-1]["path"] == f"/x/{MAX_FILES + 4}"


async def test_the_folders_an_approved_command_changed_are_listed_for_the_child_that_asked(hub, tmp_path, monkeypatch):
    """The checkout record (D05) names the sub-agent; the files page reads it."""
    from agents.core.session_checkouts import SessionCheckouts

    store = CheckpointManager(str(tmp_path / "checkpoints.db"))
    store.initialize()
    hub.orch.checkpoints = store
    hub.server.checkouts = SessionCheckouts(hub.orch)
    (child,) = await _batch(hub, monkeypatch, "Look around")
    with store._conn as conn:
        conn.execute("INSERT INTO session_checkouts VALUES('s','/repo','main',?,'/repo','','[\"src\"]','[\"command\"]',1,2)",
                     (child["id"],))
        conn.execute("INSERT INTO session_checkouts VALUES('s','/other','main','somebody','/other','','[\"x\"]','[\"command\"]',1,2)")
    try:
        assert await _files(hub, monkeypatch, child) == [{"path": "/repo/src", "op": "folder", "state": "changed"}]
    finally:
        store.close()


def test_a_hub_that_closes_its_queue_waits_for_the_note_that_is_being_written(tmp_path):
    """The list is written off the loop. SQLite does not survive a close under a running statement."""
    import threading

    from agents.core.autonomy.queue import TaskQueue

    queue = TaskQueue(str(tmp_path / "autonomy.db")).initialize()
    queue.delegation_start({"delegation_id": "d", "spawn_id": "s", "boot_id": "b"})
    inside, let_go, closed = threading.Event(), threading.Event(), threading.Event()

    def writing(_statement):
        inside.set()
        let_go.wait(5)

    queue._conn.set_trace_callback(writing)
    writer = threading.Thread(target=queue.delegation_files, args=("d", {"rows": [], "more": False}))
    closer = threading.Thread(target=lambda: (inside.wait(5), queue.close(), closed.set()))
    writer.start()
    closer.start()
    assert inside.wait(5) and not closed.wait(0.1)
    let_go.set()
    writer.join(5)
    closer.join(5)
    assert closed.is_set() and queue._conn is None

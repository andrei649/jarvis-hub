"""Completed child effects propose a fresh permit instead of restarting a worker."""

import asyncio
import base64
import io
import re
import sys
from contextvars import copy_context
from pathlib import Path

import pytest
from PIL import Image

from agents.core.kanban import child_store
from agents.core.kanban.context import KanbanContext, current_context, kanban_scope
from agents.core.kanban.dispatcher import KanbanDispatcher
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.kanban.workspace_context import current_workspace
from tests.test_hermes_file_coordinator_intake import wire
from tests.test_hermes_kanban_child_effects import propose_child
from tests.test_hermes_kanban_dashboard import _client
from tests.test_hermes_kanban_dispatcher import OWNER, read


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", [
    "file_write", "file_delete",
    pytest.param("terminal_run", marks=pytest.mark.skipif(
        sys.platform == "win32", reason="the child runs /bin/pwd, a Unix executable")),
])
async def test_successful_child_proposes_one_independently_approved_parent_resume(tmp_path, monkeypatch, tool):
    coordinator, orch, root, cwd, tid, child = await propose_child(tmp_path, monkeypatch, tool)
    original_run = child.payload["kanban_child"]["run_id"]
    await orch.autonomy.apply_decision(child.id, "accept", "owner")
    assert (await orch.autonomy.tick())["done"] == 1
    completed = orch.autonomy_queue.get(child.id)
    assert completed.result["status"] == "ok" and completed.result["result"]["ok"] is True
    controller = coordinator.kanban_dispatcher()
    proposal = await controller.tick()
    assert len(proposal["queued"]) == 1, proposal
    resume_id = proposal["queued"][0]["queue_id"]
    resume = orch.autonomy_queue.get(resume_id)
    assert resume.kind == "kanban.worker" and resume_id != child.id
    assert resume.payload["resume"]["child_id"] == child.payload["kanban_child"]["child_id"]
    assert resume.payload["resume"]["source_run_id"] == original_run
    assert resume.status in {"proposed", "blocked"}
    assert read(controller, tid).status == "blocked"
    assert (await orch.autonomy.tick())["ran"] == 0

    # Reopening the controller must recover the same durable proposal. A
    # proposal is not permission to run another model turn or replay its child.
    reopened = KanbanDispatcher(orch, home=controller.home)
    again = await reopened.tick()
    assert [item["queue_id"] for item in again["queued"]] == [resume_id]
    assert len(orch.autonomy_queue.active_kind_tasks("kanban.worker")) == 1
    turns = []

    async def finish(_orch, *, prompt, agent_id, session_id):
        context = current_context()
        assert context.task_id == tid and context.run_id != original_run
        assert context.profile == agent_id == "jarvis"
        assert current_workspace().cwd == cwd.resolve()
        assert session_id != child.payload["kanban_child"]["session_id"]
        assert "already completed" in prompt
        with kb.connect_closing() as conn:
            assert kb.complete_task(conn, tid, result="continued after the approved child",
                                    expected_run_id=context.run_id)
        turns.append(context.run_id)
        return "continued after the approved child"

    controller.runner = finish
    await orch.autonomy.apply_decision(resume_id, "accept", "owner")
    assert (await orch.autonomy.tick())["done"] == 1
    assert len(turns) == 1 and read(controller, tid).status == "done"
    assert (root / "note.txt").read_text() == "owner"
    assert (await controller.tick())["queued"] == []
    assert (await orch.autonomy.tick())["ran"] == 0
    assert len(turns) == 1


@pytest.mark.asyncio
async def test_dispatcher_reconciles_rejected_child_without_resume_or_effect(tmp_path, monkeypatch):
    coordinator, orch, root, cwd, tid, child = await propose_child(tmp_path, monkeypatch)
    controller = coordinator.kanban_dispatcher()
    await orch.autonomy.apply_decision(child.id, "reject", "owner")
    assert (await controller.tick())["queued"] == []
    with kanban_scope(KanbanContext(controller.home, "dispatcher", can_mutate=True)), kb.connect_closing() as conn:
        record = child_store.get(conn, child.payload["kanban_child"]["child_id"])
        assert record["state"] == "failed"
        assert not child_store.active(conn, tid)
    assert read(controller, tid).status == "blocked"
    assert (cwd / "note.txt").read_text() == "worker before"
    assert (root / "note.txt").read_text() == "owner"
    assert (await controller.tick())["queued"] == []
    assert (await orch.autonomy.tick())["ran"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", ["board", "cwd-replaced", "assignee", "dependency"])
async def test_waiting_resume_cannot_claim_changed_authority(tmp_path, monkeypatch, drift):
    coordinator, orch, root, cwd, tid, child = await propose_child(tmp_path, monkeypatch)
    await orch.autonomy.apply_decision(child.id, "accept", "owner")
    assert (await orch.autonomy.tick())["done"] == 1
    controller = coordinator.kanban_dispatcher()
    proposal = await controller.tick()
    resume_id = proposal["queued"][0]["queue_id"]
    original_run = child.payload["kanban_child"]["run_id"]
    if drift == "cwd-replaced":
        cwd.rename(root / "old-worker")
        cwd.mkdir()
        (cwd / "note.txt").write_text("replacement")
    else:
        with kanban_scope(KanbanContext(controller.home, "owner", can_mutate=True)), kb.connect_closing() as conn:
            if drift == "board":
                kb.write_board_metadata("default", default_workdir=str(root))
            elif drift == "assignee":
                with kb.write_txn(conn):
                    conn.execute("UPDATE tasks SET assignee='reviewer' WHERE id=?", (tid,))
            else:
                dependency = kb.create_task(conn, title="new prerequisite", assignee="reviewer")
                kb.link_tasks(conn, dependency, tid)
    turns = []

    async def forbidden_turn(*_args, **_kwargs):
        turns.append(True)
        raise AssertionError("changed resume must not reach the worker")

    controller.runner = forbidden_turn
    await orch.autonomy.apply_decision(resume_id, "accept", "owner")
    outcome = await orch.autonomy.tick()
    assert outcome["failed"] == 1 and turns == []
    with kanban_scope(KanbanContext(controller.home, "dispatcher", can_mutate=True)), kb.connect_closing() as conn:
        task = kb.get_task(conn, tid)
        assert task.current_run_id is None and kb.latest_run(conn, tid).id == original_run
    assert (root / "note.txt").read_text() == "owner"
    assert (cwd / "note.txt").read_text() == ("replacement" if drift == "cwd-replaced" else "worker after")


def scene_png(colour):
    out = io.BytesIO()
    Image.new("RGB", (4, 3), colour).save(out, "PNG")
    return out.getvalue()


@pytest.mark.asyncio
async def test_a_planned_scene_assigned_to_a_child_card_resumes_with_the_assets_attached_to_it(
        tmp_path, monkeypatch):
    """Plan card -> scene card -> attached image -> approved step -> resume, through the real
    dispatcher, queue, board API and registered tools; only the model's turn is scripted."""
    coordinator, orch, _root, _calls = wire(tmp_path, monkeypatch)
    controller = coordinator.kanban_dispatcher()
    board = _client(controller.home)
    executor = orch.autonomy.executor.__self__
    executor.register("toolrpc.file_write", coordinator._approved_desktop_tool_rpc_execute)

    def card(title):
        made = board.post("/api/kanban/tasks", json={"title": title, "assignee": "jarvis"})
        return made.json()["task"]["id"]

    def attach(tid, name, data):
        sent = board.post(f"/api/kanban/tasks/{tid}/attachments", files={"file": (name, data)})
        assert sent.status_code == 200, sent.text
        with kanban_scope(KanbanContext(controller.home, "owner")), kb.connect_closing() as conn:
            return kb.list_attachments(conn, tid)[-1].stored_path

    async def call(tool, actor="reviewer", **args):
        return await orch.tool_rpc.handle({"tool": tool, "args": args}, actor=actor)

    failed = []

    def scripted(turn):
        async def run(*args, **kwargs):
            try:
                return await turn(*args, **kwargs)
            except BaseException as exc:    # the queue keeps only the error's class name
                failed.append(exc)
                raise
        return run

    async def approve_and_run(queue_id):
        await orch.autonomy.apply_decision(queue_id, "accept", "owner")
        summary = await orch.autonomy.tick()
        if failed:
            raise failed[0]
        assert summary["done"] == 1, orch.autonomy_queue.get(queue_id).result

    # 1. The plan's own worker hands one scene to another agent as a child card.
    plan, scenes = card("Plan the film"), []

    async def plan_turn(_orch, **_kwargs):
        made = await call("kanban_create", actor="jarvis", title="Scene 1: the harbour",
                          body="Use the attached still.", assignee="reviewer", parents=[plan])
        scenes.append(made["result"]["task_id"])
        done = await call("kanban_complete", actor="jarvis", summary="one scene planned")
        assert done["result"]["ok"], done
        return "planned"

    controller.runner = scripted(plan_turn)
    await approve_and_run((await controller.request(OWNER))["queued"][0]["queue_id"])
    scene = scenes[0]
    assert read(controller, scene).assignee == "reviewer"

    # 2. The owner attaches the scene's still and shot list; another card has its own still.
    still, foreign_still = scene_png("navy"), scene_png("red")
    asset = attach(scene, "harbour.png", still)
    shots = attach(scene, "shots.txt", b"wide, then close")
    named_secret = attach(scene, "id_rsa.txt", b"not for a worker")
    other = card("Another film")
    board.patch(f"/api/kanban/tasks/{other}", json={"status": "blocked", "block_reason": "later"})
    foreign = attach(other, "harbour.png", foreign_still)
    folder = Path(asset).parent
    unlisted = folder / "unlisted.txt"
    unlisted.write_text("on disk, never attached", encoding="utf-8")

    async def reads_only_its_own_assets(prompt):
        paths = re.findall(r"→ `([^`]+)`", prompt)
        assert paths == [asset, shots, named_secret]
        seen = await call("file_read", path=paths[0])
        assert seen["ok"], seen
        image = next(part for part in seen["content"] if part["type"] == "image")
        assert base64.b64decode(image["data"]) == still
        text = await call("file_read", path=paths[1])
        assert text["ok"] and text["result"]["content"] == "wide, then close"
        # An attachment may come from the web, so the turn that reads it is marked.
        assert seen["result"]["tainted"] is text["result"]["tainted"] is True
        for path, reason in (
                (named_secret, "secret_path"), (foreign, "outside_scope"),
                (str(unlisted), "outside_scope"), (str(folder), "outside_scope"),
                (f"{folder}/../{scene}/harbour.png", "outside_scope"),
                (str(controller.home / "kanban.db"), "outside_scope")):
            refused = await call("file_read", path=path)
            assert not refused["ok"] and refused["reason"] == reason, (path, refused)
        # Read-only: the door is for file_read and for nothing else.
        for tool, args in (("file_list", {"path": str(folder)}),
                           ("file_search", {"path": str(folder), "pattern": "wide"}),
                           ("file_write", {"path": shots, "content": "changed"}),
                           ("file_delete", {"path": shots})):
            refused = await call(tool, **args)
            assert not refused["ok"] and refused["reason"] == "outside_scope", (tool, refused)

    # 3. The scene's worker opens its still, then waits on a step that needs approval.
    steps = []

    async def first_turn(_orch, *, prompt, **_kwargs):
        await reads_only_its_own_assets(prompt)
        steps.append(await call("file_write", path="scene.txt", content="harbour, dusk"))
        return "waiting for approval"

    controller.runner = scripted(first_turn)
    queued = (await controller.request(OWNER))["queued"]
    assert [item["task_id"] for item in queued] == [scene]
    await approve_and_run(queued[0]["queue_id"])
    assert steps[0]["reason"] == "approval_required", steps
    assert read(controller, scene).status == "blocked"

    # 4. The step is approved; the resumed worker still has the still.
    await approve_and_run(steps[0]["task_id"])
    resume = (await controller.tick())["queued"]
    assert [item["task_id"] for item in resume] == [scene]
    late = []

    async def resumed_turn(_orch, *, prompt, **_kwargs):
        assert "already completed" in prompt
        await reads_only_its_own_assets(prompt)
        assert (await call("file_read", path="scene.txt"))["result"]["content"] == "harbour, dusk"
        late.append(copy_context())
        done = await call("kanban_complete", summary="scene rendered")
        assert done["result"]["ok"], done
        ended = await call("file_read", path=asset)
        assert not ended["ok"] and ended["reason"] == "outside_scope"
        return "scene rendered"

    controller.runner = scripted(resumed_turn)
    await approve_and_run(resume[0]["queue_id"])
    assert late and read(controller, scene).status == "done"
    after = await late[0].run(asyncio.create_task, call("file_read", path=asset))
    assert not after["ok"] and after["reason"] == "outside_scope"
    assert Path(asset).read_bytes() == still and Path(shots).read_bytes() == b"wide, then close"

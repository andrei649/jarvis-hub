"""Two worktrees of one project, worked in at the same time, are undone each on its own.

The model's calls go through the real ToolRPC intake, approval queue, worker and coordinator;
the owner's undo through ``/checkpoints`` and ``/rollback``, a signed card and the real kernel.
The command is a real ``git`` process. Nothing here is specific to one platform.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import subprocess
import uuid
from contextlib import closing

import pytest

from agents.core import worktrees
from agents.core.approval_outcomes import (
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
)
from agents.core.autonomy_coordinator import AutonomyCoordinator
from agents.core.commands import Principal
from agents.core.file_checkpoint_history import FileCheckpointHistory
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from agents.core.session_checkouts import child_scope
from agents.core.turn_outcome import FileExecutionOrigin, file_execution_scope
from tests.platform_marks import checkpoint_history_posix
from tests.test_h011_checkpoint_owner_pipeline import make_pipeline, request
from tests.test_h011_owner_checkpoint_commands import command

pytestmark = [checkpoint_history_posix,
              pytest.mark.skipif(shutil.which("git") is None, reason="needs git")]

FILES = {"app.py": "app = 'base'\n", "util.py": "util = 'base'\n", "old.txt": "keep me\n"}


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                    "-c", "core.autocrlf=false", *args], cwd=cwd, check=True, capture_output=True)


def content(folder):
    """Every file of *folder*, as bytes, without git's own and without the trees below it."""
    return {path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*"))
            if path.is_file() and not {".git", ".worktrees"} & set(path.relative_to(folder).parts)}


def switch_on(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "no-global-config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in ("FILE_TOOLS", "TERMINAL_TARGETS", "TERMINAL_LOCAL_HOST", "TERMINAL_CHECKPOINTS"):
        monkeypatch.setenv("JARVIS_" + name, "1")


def wire_tools(orch):
    """Give the hub its real tools; each card waits for the owner."""
    orch.agents, orch.sandbox = {}, None
    coordinator = AutonomyCoordinator(orch)
    coordinator._wire_agent_tool_runtime(action_kernel=orch.autonomy.kernel_gate)
    executor = orch.autonomy.executor.__self__
    for tool in ("file_write", "file_patch", "file_delete", "terminal_run"):
        orch.tool_rpc._tools[tool]["gated_review"] = None
        executor.register("toolrpc." + tool, coordinator._approved_desktop_tool_rpc_execute)


@pytest.fixture
async def project(tmp_path, monkeypatch):
    """``(orch, root, tree one, tree two)``: a hub with the file tools and the terminal, and a project with two trees."""
    switch_on(tmp_path, monkeypatch)
    async with make_pipeline(tmp_path, monkeypatch) as (orch, root, _snapshots, _sid):
        for name, text in FILES.items():
            (root / name).write_bytes(text.encode())
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "core.autocrlf", "false")
        git(root, "add", "."), git(root, "commit", "-qm", "base")
        trees = [root / ".worktrees" / name for name in ("one", "two")]
        for tree in trees:
            worktrees.create(root, tree, f"nerva/{tree.name}")
            (tree / "scratch.txt").write_bytes(f"notes of {tree.name}\n".encode())      # never committed
        wire_tools(orch)
        yield orch, root, *trees


async def ask(orch, tree, calls):
    """One chat turn, confined to *tree*, asks for *calls*. Returns the turn and the cards."""
    turn = open_approval_turn(session_id="chat-" + tree.name, session_instance="instance",
                              principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True)
    token = bind_approval_turn(turn)
    cards = []
    try:
        with worktrees.tree_scope(tree):
            for tool, args in calls:
                answer = await orch.tool_rpc.handle({"tool": tool, "args": args}, actor="jarvis")
                assert answer.get("task_id"), answer
                cards.append(answer["task_id"])
                await asyncio.sleep(0)              # the other branch's turn asks in between
    finally:
        close_approval_turn(turn, token)
    return str(uuid.UUID(hex=turn.turn_id)), cards


async def approve(orch, *cards):
    async def owner_and_worker():
        for card in cards:
            await orch.autonomy.apply_decision(card, "accept", "user")
        for _ in range(len(cards) + 1):
            await orch.autonomy.tick()

    await asyncio.create_task(owner_and_worker())           # a context of its own, as in the hub
    return [orch.autonomy_queue.get(card).result for card in cards]


def edits(name):
    return [("file_write", {"path": "app.py", "content": f"app = '{name} draft'\n"}),
            ("file_write", {"path": "new.py", "content": f"new = '{name}'\n"}),
            ("file_delete", {"path": "old.txt"}),
            ("file_write", {"path": "app.py", "content": f"app = '{name}'\n"}),
            ("file_patch", {"path": "util.py", "old_text": "base", "new_text": name})]


async def two_turns(orch, one, two):
    """Both branches are worked in at the same time: asked for together, approved in turns."""
    (turn_one, first), (turn_two, second) = await asyncio.gather(
        ask(orch, one, edits("one")), ask(orch, two, edits("two")))
    results = await approve(orch, *[card for pair in zip(first, second, strict=True) for card in pair])
    assert all(item["status"] == "ok" and item["result"]["ok"] for item in results), results
    assert turn_one != turn_two


async def listed(orch, tree):
    outcome, _notices = await command(orch, f'/checkpoints list --limit 100 --project "{tree.as_posix()}"'
                                      if "\\" not in str(tree) else f"/checkpoints list --limit 100 --project '{tree}'")
    answer = json.loads(outcome.reply)
    assert answer["ok"] is True, answer
    return answer["items"]


async def group_of(orch, tree, covers="file changes of one turn"):
    rows = [row for row in await listed(orch, tree) if row.get("covers") == covers]
    assert len(rows) == 1, rows
    return rows[0]


@pytest.mark.asyncio
async def test_two_live_branches_roll_back_on_their_own_and_a_later_edit_is_kept_and_named(project):
    orch, root, one, two = project
    fresh = content(one)
    await two_turns(orch, one, two)
    assert content(one)["app.py"] == b"app = 'one'\n" and content(two)["app.py"] == b"app = 'two'\n"
    main, other = content(root), content(two)
    assert main == {name: text.encode() for name, text in FILES.items()}

    # Each branch has a history of its own, and the project's own folder has none.
    for tree in (one, two):
        rows = await listed(orch, tree)
        assert {row["root"] for row in rows} == {str(tree)} and {row["branch"] for row in rows} == {f"nerva/{tree.name}"}
        assert {row["root_state"] for row in rows} == {"live"}
        assert [row["type"] for row in rows].count("file") == 5 and rows[0]["type"] == "file"
    assert await listed(orch, root) == []

    # The owner changes one file of branch one after the turn; the rest of that turn is undone.
    (one / "app.py").write_bytes(b"app = 'the owner'\n")
    group = await group_of(orch, one)
    assert group["files"] == 4
    task = await request(orch, f"/rollback {group['id']} --execute")
    preview = orch.autonomy_queue.get(task).payload["preview"]
    assert preview["skipped_paths"] == ["app.py"] and preview["branch"] == "nerva/one" and preview["root"] == str(one)
    [result] = await approve(orch, task)
    assert result["status"] == "partial"
    assert result["filesystem"]["skipped_paths"] == [{"path": "app.py", "reason": "changed_since_checkpoint"}]
    assert content(one) == {**fresh, "app.py": b"app = 'the owner'\n"}
    assert content(two) == other and content(root) == main

    # Branch two is untouched by that, and its whole turn is still there to take back.
    task = await request(orch, f"/rollback {(await group_of(orch, two))['id']} --execute")
    [result] = await approve(orch, task)
    assert result["status"] == "ok", result
    assert content(two) == {**fresh, "scratch.txt": b"notes of two\n"}
    assert content(one)["app.py"] == b"app = 'the owner'\n" and content(root) == main


@pytest.mark.asyncio
async def test_all_that_a_sub_agent_changed_in_its_own_tree_is_undone_at_once(project):
    orch, _root, one, two = project
    fresh = content(one)

    async def child(tree):
        """A background sub-agent: the chat turn that started it is over, so no chat turn asks."""
        cards = []
        with child_scope("chat", "spawn-" + tree.name), \
                worktrees.child_tree_scope({"path": str(tree), "branch": f"nerva/{tree.name}"}):
            for tool, args in edits(tree.name):
                cards.append((await orch.tool_rpc.handle({"tool": tool, "args": args}, actor="jarvis"))["task_id"])
                await asyncio.sleep(0)
        return cards

    first, second = await asyncio.gather(child(one), child(two))
    await approve(orch, *[card for pair in zip(first, second, strict=True) for card in pair])
    done, other = content(one), content(two)
    assert done["app.py"] == b"app = 'one'\n"
    [result] = await approve(orch, await request(orch, f"/rollback {(await group_of(orch, one))['id']} --execute"))
    assert result["status"] == "ok", result
    assert content(one) == fresh and content(two) == other


@pytest.mark.asyncio
async def test_what_a_command_deleted_on_two_branches_comes_back_on_the_asked_one_only(project):
    orch, root, one, two = project
    before = content(one)
    asked = [await ask(orch, tree, [("terminal_run", {"target": "local-host", "cwd": str(tree),
                                                      "command": "git clean -f scratch.txt"})]) for tree in (one, two)]
    results = await approve(orch, *[card for _turn, cards in asked for card in cards])
    assert all(item["status"] == "ok" and item["result"]["exit_code"] == 0 for item in results), results
    assert "scratch.txt" not in content(one) and "scratch.txt" not in content(two)
    group = await group_of(orch, one, "commands")
    assert group["files"] == 1 and group["branch"] == "nerva/one"
    [result] = await approve(orch, await request(orch, f"/rollback {group['id']} --execute"))
    assert result["filesystem"]["restored"] == 1 and result["filesystem"]["skipped"] == 0
    assert content(one) == before and "scratch.txt" not in content(two)


@pytest.mark.asyncio
async def test_a_rollback_whose_files_all_changed_since_is_refused_and_force_holds_to_the_bytes_shown(project):
    orch, _root, one, two = project
    await two_turns(orch, one, two)
    group = await group_of(orch, one)
    for name in ("app.py", "new.py", "old.txt", "util.py"):
        (one / name).write_bytes(b"mine now\n")
    mine, other = content(one), content(two)
    outcome, notices = await command(orch, f"/rollback {group['id']} --execute")
    answer = json.loads(outcome.reply)
    assert [notice["code"] for notice in notices] == ["checkpoint.refused"]
    assert answer["reason"] == "changed_since_checkpoint" and answer["skipped"] == 4
    assert answer["paths"] == ["app.py", "new.py", "old.txt", "util.py"] and "--force" in answer["detail"]

    task = await request(orch, f"/rollback {group['id']} --force --execute")
    assert orch.autonomy_queue.get(task).risk_tier == 3
    (one / "util.py").write_bytes(b"and once more\n")
    [result] = await approve(orch, task)
    assert result["status"] == "refused", result
    assert content(one) == {**mine, "util.py": b"and once more\n"} and content(two) == other


@pytest.mark.asyncio
async def test_a_tree_made_again_under_the_same_name_does_not_inherit_the_history(project):
    orch, root, one, two = project
    await two_turns(orch, one, two)
    group = await group_of(orch, one)
    git(root, "worktree", "remove", "--force", str(one))
    assert {row["root_state"] for row in await listed(orch, one)} == {"unreachable"}
    main = content(root)
    outcome, _ = await command(orch, f"/rollback {group['id']} --execute")
    assert json.loads(outcome.reply)["reason"] == "root_untrusted" and content(root) == main

    worktrees.create(root, one, "nerva/again")
    # The same folder identity, which a file system may well hand out again.
    info = one.stat()
    with closing(sqlite3.connect(SnapshotStore().directory / "history.sqlite3")) as db, db:
        for table in ("entries", "groups"):
            db.execute(f"UPDATE {table} SET root_dev=?, root_ino=? WHERE root=?", (*_ids(info), str(one)))
    new = content(one)
    assert {row["root_state"] for row in await listed(orch, one)} == {"changed"}
    outcome, _ = await command(orch, f"/rollback {group['id']} --execute")
    assert json.loads(outcome.reply)["reason"] == "root_untrusted" and content(one) == new


def _ids(info):
    from agents.core.checkpoint_inventory import stored_file_ids

    return stored_file_ids(info.st_dev, info.st_ino)


def _turn(name):
    return file_execution_scope(FileExecutionOrigin(uuid.uuid5(uuid.NAMESPACE_DNS, name).hex[:12] + "4" + "0" * 3
                                                    + "8" + "0" * 15, lambda *_: True))


@pytest.mark.asyncio
async def test_writes_that_run_at_the_same_moment_in_two_trees_stay_apart(tmp_path):
    trees = [tmp_path / name for name in ("one", "two")]
    store = SnapshotStore(tmp_path / "snapshots")

    async def work(tree):
        tree.mkdir()
        tools = FileTools(FileScope([tree]), snapshots=store)
        with _turn("the same turn"):
            await asyncio.gather(*[tools.write_file({"path": f"{n}.txt", "content": tree.name}, approved=True)
                                   for n in range(8)])

    await asyncio.gather(*map(work, trees))
    for tree, other in (trees, trees[::-1]):
        history = FileCheckpointHistory(store, FileScope([tree]))
        [group] = history.list_groups()
        held = content(other)
        assert history.restore_group(group["id"])["restored"] == 8
        assert content(tree) == {} and content(other) == held


@pytest.mark.asyncio
async def test_an_owner_edit_between_two_changes_of_one_turn_is_never_undone_with_them(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    note = root / "note.txt"
    note.write_bytes(b"v0")
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(tmp_path / "snapshots"))
    with _turn("turn"):
        await tools.write_file({"path": "note.txt", "content": "v1"}, approved=True)
        await tools.write_file({"path": "other.txt", "content": "x"}, approved=True)
        note.write_bytes(b"the owner's")
        await tools.write_file({"path": "note.txt", "content": "v2"}, approved=True)
        await tools.write_file({"path": "third.txt", "content": "x"}, approved=True)
    newer, older = tools.history.list_groups()
    # The older one first: its own change is no longer there, so the note stays and is named.
    assert tools.history.restore_group(older["id"])["skipped_paths"] == [
        {"path": "note.txt", "reason": "changed_since_checkpoint"}]
    assert content(root) == {"note.txt": b"v2", "third.txt": b"x"}
    assert tools.history.restore_group(newer["id"])["status"] == "restored"
    assert content(root) == {"note.txt": b"the owner's"}


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["owner", "file tools"])
async def test_two_commands_of_one_turn_share_a_checkpoint_unless_somebody_else_wrote_in_between(tmp_path, who):
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.txt").write_bytes(b"a0")
    (root / "b.txt").write_bytes(b"b0")
    tools = FileTools(FileScope([root]), snapshots=SnapshotStore(tmp_path / "snapshots"))
    history = tools.history
    with _turn("turn"):
        from agents.core.turn_outcome import file_execution_turn

        key = file_execution_turn()
        first = history.begin_scope(root, source_kind="terminal_turn", source_key=key)
        (root / "a.txt").unlink()
        history.finish_scope(first["id"], reaped=True)
        if who == "owner":
            (root / "b.txt").write_bytes(b"mine")
        else:
            await tools.write_file({"path": "b.txt", "content": "agent"}, approved=True)
        second = history.begin_scope(root, source_kind="terminal_turn", source_key=key)
        (root / "c.txt").write_bytes(b"c")
        history.finish_scope(second["id"], reaped=True)
    assert (second["id"] == first["id"]) is (who == "file tools")
    for group in dict.fromkeys((second["id"], first["id"])):
        assert history.restore_group(group)["skipped"] == 0
    assert content(root) == {"a.txt": b"a0", "b.txt": b"mine" if who == "owner" else b"b0"}


def test_an_index_from_before_this_version_still_lists_and_restores(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "a.txt").write_bytes(b"old")
    store = SnapshotStore(tmp_path / "snapshots")
    history = FileCheckpointHistory(store, FileScope([root]))
    group = history.begin_scope(root, source_kind="terminal_invocation", source_key="x")
    (root / "a.txt").write_bytes(b"new")
    history.finish_scope(group["id"], reaped=True)
    with closing(sqlite3.connect(store.directory / "history.sqlite3")) as db, db:
        for table in ("entries", "groups"):
            for column in ("branch", "tree_mark"):
                db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    from agents.core.checkpoint_inventory import CheckpointInventory

    [row] = CheckpointInventory(store, FileScope([root])).list(Principal(channel="web", admin=True))["items"]
    assert row["root_state"] == "live" and row["files"] == 1
    assert history.restore_group(group["id"])["status"] == "restored" and content(root) == {"a.txt": b"old"}


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["file", "group"])
async def test_the_first_undo_after_the_update_works_on_the_index_from_before_it(project, kind):
    orch, root, *_trees = project
    (root / "scratch.txt").write_bytes(b"notes\n")
    before = content(root)
    _turn_id, cards = await ask(orch, root, [
        ("file_write", {"path": "app.py", "content": "changed\n"}),
        ("terminal_run", {"target": "local-host", "cwd": str(root), "command": "git clean -f scratch.txt"})])
    await approve(orch, *cards)
    [chosen] = [row["id"] for row in await listed(orch, root) if row["type"] == kind]
    with closing(sqlite3.connect(SnapshotStore().directory / "history.sqlite3")) as db, db:
        for table in ("entries", "groups"):
            for column in ("branch", "tree_mark"):
                db.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    [result] = await approve(orch, await request(orch, f"/rollback {chosen} --execute"))
    assert result["filesystem"]["ok"] is True, result
    name = "app.py" if kind == "file" else "scratch.txt"
    assert content(root)[name] == before[name]

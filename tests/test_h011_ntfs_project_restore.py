"""A turn of several file edits and a deleting command, a restart, a preview, an undo.

One body for every platform, driven through the real tools, the owner's commands, the signed
queue and the kernel. ``.github/workflows/h011-windows-native.yml`` runs it on a Windows NTFS
volume, where the test itself checks that it stands on one.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from contextlib import asynccontextmanager, closing

import pytest

from agents.core.commands import Principal
from agents.core.file_checkpoint_history import FileCheckpointHistory
from agents.core.file_tools import FileScope, SnapshotStore
from tests.platform_marks import checkpoint_history_posix
from tests.test_h011_checkpoint_owner_pipeline import make_pipeline, request
from tests.test_h011_owner_checkpoint_commands import command
from tests.test_h643_two_branches_rollback import (
    approve,
    ask,
    content,
    git,
    group_of,
    listed,
    switch_on,
    wire_tools,
)

pytestmark = [checkpoint_history_posix,
              pytest.mark.skipif(shutil.which("git") is None, reason="needs git")]

BEFORE = {"a.txt": b"a before\r\n", "sub/b.txt": b"b before\n", "gone.txt": b"\xc8\x9bine-m\xc4\x83\n", "scratch.txt": b"notes\r\n"}


def on_ntfs(root):
    import ctypes

    name = ctypes.create_unicode_buffer(64)
    assert ctypes.windll.kernel32.GetVolumeInformationW(root.anchor, None, 0, None, None, None, name, 64)
    return name.value == "NTFS" and not os.lstat(root).st_file_attributes & 0x400        # no reparse point


@asynccontextmanager
async def hub(tmp_path, monkeypatch, sid=None):
    switch_on(tmp_path, monkeypatch)
    async with make_pipeline(tmp_path, monkeypatch, sid) as (orch, root, _snapshots, sid):
        wire_tools(orch)
        yield orch, root, sid


async def reply(orch, text, code):
    outcome, notices = await command(orch, text)
    assert [notice["code"] for notice in notices] == [code], outcome.reply
    return json.loads(outcome.reply)


@pytest.mark.asyncio
async def test_a_multi_file_edit_survives_a_restart_and_is_undone_except_the_owners_later_edit(tmp_path, monkeypatch):
    async with hub(tmp_path, monkeypatch) as (orch, root, sid):
        if os.name == "nt":
            assert on_ntfs(root)
        (root / "sub").mkdir()
        for name, data in BEFORE.items():
            (root / name).write_bytes(data)
        git(root, "init", "-q", "-b", "main"), git(root, "add", "a.txt", "sub", "gone.txt"), git(root, "commit", "-qm", "base")
        _turn, cards = await ask(orch, root, [
            ("file_write", {"path": "a.txt", "content": "a after\r\n"}),
            ("file_patch", {"path": "sub/b.txt", "old_text": "before", "new_text": "after"}),
            ("file_write", {"path": "sub/new.txt", "content": "created\n"}),
            ("file_delete", {"path": "gone.txt"}),
            ("terminal_run", {"target": "local-host", "cwd": str(root), "command": "git clean -f scratch.txt"})])
        results = await approve(orch, *cards)
        assert all(item["status"] == "ok" for item in results), results
    after = {"a.txt": b"a after\r\n", "sub/b.txt": b"b after\n", "sub/new.txt": b"created\n"}
    assert content(root) == after

    async with hub(tmp_path, monkeypatch, sid) as (orch, root, sid):              # the hub, started again
        edits, deleting = await group_of(orch, root), await group_of(orch, root, "commands")
        shown = (await reply(orch, f"/checkpoints diff {edits['id']}", "checkpoint.complete"))["storage_diff"]["diff"]
        for line in ("-a before", "+a after", "-b before", "+b after", "+created", "-\u021bine-m\u0103"):
            assert line in shown
        (root / "sub" / "b.txt").write_bytes(b"the owner's\r\n")
        plan = (await reply(orch, f"/checkpoints restore {edits['id']} --dry-run", "checkpoint.preview"))["storage_plan"]
        assert {item["path"]: item["reason"] for item in plan["paths"]} == {
            "a.txt": "ready", "gone.txt": "ready", "sub/new.txt": "ready", "sub/b.txt": "changed_since_checkpoint"}
        assert content(root) == {**after, "sub/b.txt": b"the owner's\r\n"}               # a preview changes nothing
        asked = await request(orch, f"/rollback {edits['id']} --execute")
        assert orch.autonomy_queue.get(asked).payload["preview"]["skipped_paths"] == ["sub/b.txt"]

    async with hub(tmp_path, monkeypatch, sid) as (orch, root, sid):              # and once more before the answer
        [result] = await approve(orch, asked)
        assert result["filesystem"]["restored"] == 3, result
        assert result["filesystem"]["skipped_paths"] == [{"path": "sub/b.txt", "reason": "changed_since_checkpoint"}]
        kept = {**BEFORE, "sub/b.txt": b"the owner's\r\n"}
        assert content(root) == {name: data for name, data in kept.items() if name != "scratch.txt"}
        answer = await reply(orch, f"/rollback {edits['id']} --execute", "checkpoint.refused")     # nothing left to undo
        assert answer["reason"] == "changed_since_checkpoint" and answer["paths"] == ["sub/b.txt"]

        # Retention drops the older checkpoints; the newest one, the command's, still restores.
        rows = await listed(orch, root)
        assert rows[0]["id"] == deleting["id"] and len(rows) == 6
        preview = await reply(orch, "/checkpoints prune --keep-last 1 --dry-run", "checkpoint.preview")
        assert {row["id"] for row in preview["candidates"]} == {row["id"] for row in rows[1:]} - {edits["id"]}
        [result] = await approve(orch, await request(orch, "/checkpoints prune --keep-last 1 --execute"))
        assert result["status"] == "ok", result
        assert {row["id"] for row in await listed(orch, root)} == {deleting["id"], edits["id"]}
        [result] = await approve(orch, await request(orch, f"/rollback {deleting['id']} --execute"))
        assert result["filesystem"]["restored"] == 1 and content(root) == kept


@pytest.mark.asyncio
async def test_a_full_store_refuses_the_next_command_and_the_owner_can_still_clear_it(tmp_path, monkeypatch):
    from agents.core import checkpoint_inventory, checkpoint_maintenance

    for module in (checkpoint_inventory, checkpoint_maintenance):
        monkeypatch.setattr(module, "MAX_INDEX_ROWS", 10)
    async with hub(tmp_path, monkeypatch) as (orch, root, _sid):
        git(root, "init", "-q")
        for name in ("one.txt", "two.txt", "three.txt", "four.txt"):
            (root / name).write_bytes(name.encode())

        async def clean(name):
            _turn, cards = await ask(orch, root, [("terminal_run", {
                "target": "local-host", "cwd": str(root), "command": f"git clean -f {name}"})])
            return (await approve(orch, *cards))[0]

        assert (await clean("one.txt"))["status"] == "ok"
        assert (await clean("two.txt"))["status"] == "ok"
        full = await clean("three.txt")
        assert "checkpoint_store_full" in json.dumps(full) and "nerva checkpoints clear" in json.dumps(full)
        assert set(content(root)) == {"three.txt", "four.txt"}                  # the command did not run
        [result] = await approve(orch, await request(orch, "/checkpoints clear --execute"))
        assert result["status"] == "ok" and len(result["filesystem"]["removed"]) == 2, result
        assert (await clean("three.txt"))["status"] == "ok" and set(content(root)) == {"four.txt"}


def test_a_file_no_command_touched_is_kept_once_however_many_commands_run(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    for number in range(5):
        (root / f"{number}.txt").write_bytes(b"%d" % number)
    history = FileCheckpointHistory(SnapshotStore(tmp_path / "snapshots"), FileScope([root]))
    groups = []
    for number in range(4):
        group = history.begin_scope(root, source_kind="terminal_invocation", source_key=str(number))
        (root / "0.txt").write_bytes(b"after %d" % number)
        history.finish_scope(group["id"], reaped=True)
        groups.append(group["id"])
    records = history.payloads.inventory()["records"]
    assert len(records) == 5 + 3                                                 # the five files, and 0.txt as it changed
    for group in reversed(groups):
        assert history.restore_group(group)["status"] == "restored"
    assert content(root)["0.txt"] == b"0"


@pytest.mark.asyncio
@pytest.mark.parametrize("flag", ["", " --dry-run", " --execute"])
async def test_clear_legacy_says_that_it_is_obsolete(flag, monkeypatch, tmp_path):
    async with hub(tmp_path, monkeypatch) as (orch, _root, _sid):
        asked = flag.endswith("--execute")
        answer = await reply(orch, "/checkpoints clear-legacy" + flag, "checkpoint.refused" if asked else "checkpoint.preview")
        assert answer["ok"] is not asked and answer["obsolete"] is True and answer["candidates"] == []
        assert "obsolete" in answer["detail"] and "/checkpoints clear" in answer["detail"]
        assert orch.autonomy_queue.pending_decisions() == []
        outcome, notices = await command(orch, "/checkpoints clear-legacy", Principal(channel="telegram", admin=False))
        assert outcome.status == "refused" and not notices


@pytest.mark.asyncio
async def test_undo_and_prune_still_work_past_the_five_hundredth_checkpoint(tmp_path, monkeypatch):
    async with hub(tmp_path, monkeypatch) as (orch, root, _sid):
        (root / "a.txt").write_bytes(b"before")
        _turn, cards = await ask(orch, root, [("file_write", {"path": "a.txt", "content": "after"})])
        await approve(orch, *cards)
        with closing(sqlite3.connect(SnapshotStore().directory / "history.sqlite3")) as db, db:      # 600 older ones like it
            names = [row[1] for row in db.execute("PRAGMA table_info(entries)") if row[1] not in ("id", "created_at")]
            for number in range(1, 601):
                db.execute(f"INSERT INTO entries (created_at, {', '.join(names)}) "       # noqa: S608
                           f"SELECT created_at - ?, {', '.join(names)} FROM entries WHERE id=1", (number,))
        [result] = await approve(orch, await request(orch, "/rollback 1 --execute"))
        assert result["status"] == "ok" and content(root) == {"a.txt": b"before"}, result

        for left in (101, 50):                                      # 551 to clear: the oldest 500 first, then the rest
            [result] = await approve(orch, await request(orch, "/checkpoints prune --keep-last 50 --execute"))
            assert result["status"] == "ok", result
            with closing(sqlite3.connect(SnapshotStore().directory / "history.sqlite3")) as db:
                kept = [ident for (ident,) in db.execute("SELECT id FROM entries ORDER BY id")]
            assert kept == list(range(1, left + 1))                               # the higher the id, the older here

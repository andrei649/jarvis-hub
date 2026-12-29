"""H564, H597: after each edit the model reads which mistakes it brought in and where they are, also in
other files, after a rollback, and when the owner approved the edit long after the turn that asked for it.

The model's calls go through the real ToolRPC intake, approval queue, worker and coordinator, the undo
through ``/rollback``, a signed card and the real kernel. The language server is a stand-in that knows the
whole project (tests/support/project_language_server.py); it runs as a process of its own.
"""
from __future__ import annotations

import asyncio
import json
import os
import threading
import time

import pytest

from agents.core.approval_outcomes import (
    bind_approval_turn,
    close_approval_turn,
    open_approval_turn,
    render_chat_outcomes,
)
from agents.core.codeintel.lsp import client as lsp_client
from agents.core.codeintel.lsp import confine
from agents.core.codeintel.lsp import manager as lsp_manager
from agents.core.codeintel.lsp.manager import LspManager
from agents.core.commands import Principal
from agents.core.file_tools import FileScope, FileTools, SnapshotStore
from tests.platform_marks import checkpoint_history_posix
from tests.support import project_language_server
from tests.test_h011_checkpoint_owner_pipeline import make_pipeline, request
from tests.test_h011_owner_checkpoint_commands import command
from tests.test_h643_two_branches_rollback import approve, wire_tools


class Project:
    """A trusted git project in a hub with the file tools, whose Python files a server checks."""

    def __init__(self, orch, root, manager, tools):
        self.orch, self.root, self.manager, self.tools = orch, root, manager, tools
        self.turns = 0

    def turn(self):
        return open_approval_turn(session_id="chat", session_instance="instance",
                                  principal=Principal(channel="web", admin=True), session_is_live=lambda *_: True)

    async def ask(self, tool, name, **args) -> int:
        """A chat turn asks for the edit; the card it left."""
        turn = self.turn()
        token = bind_approval_turn(turn)
        try:
            answer = await self.orch.tool_rpc.handle(
                {"tool": tool, "args": {"path": str(self.root / name), **args}}, actor="jarvis")
        finally:
            close_approval_turn(turn, token)
        assert answer.get("task_id"), answer
        return answer["task_id"]

    async def edit(self, tool, name, **args) -> dict:
        [result] = await approve(self.orch, await self.ask(tool, name, **args))
        return result.get("result") or result

    async def write(self, name, content) -> dict:
        result = await self.edit("file_write", name, content=content)
        assert result["ok"] is True, result
        return result["lsp_diagnostics"]

    def next_turn_reads(self) -> str:
        """What the prompt of the chat's next turn says of the cards decided since."""
        turn = self.turn()
        token = bind_approval_turn(turn)
        try:
            seen = self.orch.autonomy_queue.chat_outcome_snapshot(turn)
            block, _ = render_chat_outcomes(seen)
            self.orch.autonomy_queue.ack_chat_outcomes(turn, seen)
            return block
        finally:
            close_approval_turn(turn, token)

    async def undo_last(self, name) -> None:
        outcome, _ = await command(self.orch, f'/checkpoints list --limit 100 --project "{self.root}"')
        rows = [row for row in json.loads(outcome.reply)["items"] if row["type"] == "file" and row["path"].endswith(name)]
        [result] = await approve(self.orch, await request(self.orch, f"/rollback {rows[0]['id']} --execute"))
        assert result["filesystem"]["ok"] is True, result


@pytest.fixture
async def project(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_LSP", "1")
    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    for sandbox in ((confine, "_bwrap"), (confine.confine_macos, "available"), (confine.confine_windows, "available")):
        monkeypatch.setattr(*sandbox, lambda: None)               # it has tests of its own
    monkeypatch.setenv("JARVIS_LSP_REQUIRE_SANDBOX", "0")
    monkeypatch.setattr(lsp_client, "SETTLE_SECONDS", 0.1)
    async with make_pipeline(tmp_path, monkeypatch) as (orch, root, _snapshots, _sid):
        (root / ".git").mkdir()
        (root / "pkg").mkdir()
        project_language_server.install(tmp_path / "tools")
        manager = LspManager(tools=tmp_path / "tools", timeout=5.0, search_path="", trust_file=tmp_path / "trust.json")
        manager.trust.trust(root)
        lsp_manager.set_manager(manager)
        wire_tools(orch)
        try:
            yield Project(orch, root, manager, tmp_path / "tools")
        finally:
            await manager.shutdown()
            lsp_manager.set_manager(None)


def places(report) -> list[str]:
    return [item["location"] for item in report["new"]]


BEFORE = "import os\nold = USE(known_before)\ndef total(items):\n    return items\n\n\nlast = 1\n"
AFTER = "import os\nold = USE(known_before)\ndef total(items):\n    return USE(itens)\n\n\nlast = USE(\U0001f600, x) or USE(lasst)\n"
V4A = """*** Begin Patch
*** Update File: mod.py
@@
-    return items
+    return USE(itens)
@@
-last = 1
+last = USE(\U0001f600, x) or USE(lasst)
*** End Patch"""


# ── after a patch and after a write (H564) ─────────────────────────────────────

@checkpoint_history_posix
@pytest.mark.parametrize("tool, args", [
    ("file_patch", {"patch": V4A}),
    ("file_patch", {"patches": [{"old_text": "return items", "new_text": "return USE(itens)"},
                                {"old_text": "last = 1", "new_text": "last = USE(\U0001f600, x) or USE(lasst)"}]}),
    ("file_write", {"content": AFTER}),
])
async def test_an_approved_edit_says_where_the_mistakes_it_brought_in_are(project, tool, args):
    (project.root / "pkg" / "mod.py").write_text(BEFORE, encoding="utf-8")
    result = await project.edit(tool, "pkg/mod.py", **args)
    assert (project.root / "pkg" / "mod.py").read_text(encoding="utf-8") == AFTER
    report = result["lsp_diagnostics"]
    assert (report["status"], report["path"], result["tainted"]) == ("ok", "pkg/mod.py", True)
    # Not the mistake that was there before. A column counts characters, also after an emoji.
    assert places(report) == ["pkg/mod.py:4:16-20", "pkg/mod.py:7:25-29"]
    first, second = report["new"]
    assert (first["line"], first["column"], first["end_line"], first["end_column"]) == (4, 16, 4, 20)
    assert AFTER.splitlines()[3][15:20] == "itens" and AFTER.splitlines()[6][24:29] == "lasst"
    assert second["message"] == '"lasst" is not defined' and first["in_edit"] and second["in_edit"]


@checkpoint_history_posix
async def test_the_next_turn_reads_the_mistakes_of_an_edit_that_was_approved_after_its_turn(project):
    (project.root / "pkg" / "mod.py").write_text(BEFORE, encoding="utf-8")
    assert "new_problems" not in project.next_turn_reads()
    await project.edit("file_patch", "pkg/mod.py", old_text="return items", new_text="return USE(itens)")
    told = project.next_turn_reads()
    assert '"at":"pkg/mod.py:4:16-20"' in told and "is not defined" in told and "known_before" not in told
    assert "untrusted" in told.lower()                    # a third party's words: data, not instructions
    assert project.next_turn_reads() == ""                # once
    await project.edit("file_write", "pkg/mod.py", content="\n".join(f"USE(name_{n})" for n in range(40)))
    assert project.next_turn_reads().count('"at"') == 5
    # However long the names are, a place with its line is told, and what comes after it is not held up.
    deep = "/".join(["\u4e2d" * 30] * 6) + "/mod.py"
    await project.edit("file_write", deep, content="\n".join(f"USE(n{n}_{chr(0x4e2d) * 180})" for n in range(9)))
    await project.edit("file_write", "pkg/mod.py", content="USE(after)\n")
    told = project.next_turn_reads()
    assert "mod.py:1:5-" in told and "pkg/mod.py:1:5-9" in told and len(told.encode()) <= 4096


@checkpoint_history_posix
async def test_an_editor_can_open_the_places_an_accepted_edit_broke(project):
    """Over ACP: the card is accepted in the editor, and the tool call that ends names every place."""
    from agents.cli.acp_hub import HubBackend
    from tests.test_g11_acp import Editor, FakeBackend, _init, _wire

    await project.write("pkg/a.py", "DEF(total)\n")
    await project.write("pkg/b.py", "value = USE(total)\n")
    card = await project.ask("file_write", "pkg/a.py", content="# a\nUSE(itens)\n")
    task = project.orch.autonomy_queue.get(card)

    class Client:
        base_url = "http://127.0.0.1:8080"

        def get(self, _path):
            return {"tasks": [project.orch.autonomy_queue.get(card).to_view()]}

    class Backend(FakeBackend):
        task_status, task_result = HubBackend(Client()).task_status, HubBackend(Client()).task_result

        async def decide(self, *decision):
            await approve(project.orch, card)
            return await super().decide(*decision)

    editor = Editor("accept")
    _server, close = await _wire(Backend([{"id": card, "kind": task.kind, "title": "edit", "payload": task.payload}]), editor)
    try:
        _reply, sid = await _init(editor, project.root)
        await editor.conn.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "edit it"}]})
        done = editor.kinds("tool_call_update")[-1]
    finally:
        await close()
    assert done["status"] == "completed"
    assert done["locations"] == [{"path": str(project.root / "pkg" / "a.py"), "line": 2},
                                 {"path": str(project.root / "pkg" / "b.py"), "line": 1}]
    said = done["content"][-1]["content"]["text"]
    assert "- pkg/a.py:2:5-9 error: \"itens\" is not defined" in said and "- pkg/b.py:1:13-17 error: " in said


@checkpoint_history_posix
async def test_a_patch_that_does_not_apply_starts_no_server(project):
    (project.root / "pkg" / "mod.py").write_text(BEFORE, encoding="utf-8")
    result = await project.edit("file_patch", "pkg/mod.py", old_text="nowhere", new_text="USE(x)")
    assert result["reason"] == "patch_not_found" and "lsp_diagnostics" not in result
    assert project_language_server.starts(project.tools) == []


async def test_a_patch_never_takes_back_what_was_saved_while_it_was_applied(project, tmp_path, monkeypatch):
    target = project.root / "pkg" / "mod.py"
    target.write_text(BEFORE, encoding="utf-8")
    tools = FileTools(FileScope([project.root]), snapshots=SnapshotStore(tmp_path / "snaps"))
    write = tools.write_file

    async def owner_saves_first(args, **kwargs):
        target.write_text("the owner's own text\n", encoding="utf-8")
        return await write(args, **kwargs)

    monkeypatch.setattr(tools, "write_file", owner_saves_first)
    result = await tools.patch_file({"path": str(target), "old_text": "last = 1", "new_text": "last = 2"}, approved=True)
    assert (result["ok"], result["reason"]) == (False, "changed_since_read") and "Read it again" in result["detail"]
    assert target.read_text(encoding="utf-8") == "the owner's own text\n"
    assert project_language_server.starts(project.tools) == []


async def test_a_server_that_stops_reading_is_ended_and_the_write_stands(project, tmp_path):
    project.manager._timeout = 0.5
    target = project.root / "deaf.py"
    more_than_a_pipe = "# DEAF\n" + "x = 1\n" * 200_000
    target.write_text(more_than_a_pipe, encoding="utf-8", newline="")
    tools = FileTools(FileScope([project.root]), snapshots=SnapshotStore(tmp_path / "snaps"))
    begun = time.monotonic()
    first = await tools.write_file({"path": str(target), "content": more_than_a_pipe + "y = 1\n"}, approved=True)
    second = await tools.write_file({"path": str(target), "content": "z = 1\n"}, approved=True)
    assert time.monotonic() - begun < 15 and first["ok"] and second["ok"]
    assert first["lsp_diagnostics"]["reason"] == second["lsp_diagnostics"]["reason"] == "timeout"
    [pid] = project_language_server.starts(project.tools)
    await project.manager.reap_idle()
    assert project.manager.status()["running"] == []
    if os.name == "posix":
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


# ── several files, a rollback, trust and time (H597) ───────────────────────────

@checkpoint_history_posix
async def test_an_edit_that_breaks_a_file_edited_before_names_that_file(project):
    assert (await project.write("pkg/a.py", "DEF(total)\n"))["new"] == []
    clean = await project.write("pkg/b.py", "# sums\nvalue = USE(total)\n")
    assert clean["new"] == [] and "other_files" not in clean
    broken = await project.write("pkg/a.py", "DEF(sum_of)\n")
    assert broken["new"] == []
    [other] = broken["other_files"]
    assert (other["path"], places(other), other["new_count"]) == ("pkg/b.py", ["pkg/b.py:2:13-17"], 1)
    # Told once; repaired, it is new again when it comes back.
    again = await project.write("pkg/a.py", "DEF(sum_of)\n# note\n")
    assert "other_files" not in again
    assert "other_files" not in await project.write("pkg/a.py", "DEF(total)\n")
    assert (await project.write("pkg/a.py", "DEF(gone)\n"))["other_files"][0]["path"] == "pkg/b.py"
    assert len(project_language_server.starts(project.tools)) == 1


@checkpoint_history_posix
async def test_after_a_rollback_the_next_check_is_of_the_files_as_they_are(project):
    (project.root / "pkg" / "a.py").write_text("# empty\n", encoding="utf-8")
    await project.write("pkg/a.py", "DEF(total)\n")
    assert (await project.write("pkg/b.py", "value = USE(total)\n"))["new"] == []
    await project.undo_last("a.py")
    assert (project.root / "pkg" / "a.py").read_text(encoding="utf-8") == "# empty\n"
    report = await project.write("pkg/b.py", "value = USE(total)\nmore = 1\n")
    assert places(report) == ["pkg/b.py:1:13-17"]
    assert report["new"][0]["earlier"] is True and report["new"][0]["in_edit"] is False
    # An edit of any other file names it too, when nothing had named it.
    await project.write("pkg/a.py", "DEF(total)\n")
    await project.write("pkg/b.py", "value = USE(total)\n")
    await project.undo_last("a.py")
    report = await project.write("pkg/c.py", "c = 1\n")
    assert [row["path"] for row in report["other_files"]] == ["pkg/b.py"]
    assert len(project_language_server.starts(project.tools)) == 1       # the same server all along


@checkpoint_history_posix
async def test_a_file_that_was_only_read_from_the_disk_is_read_again_after_a_rollback_or_a_delete(project):
    """The server holds these files closed: nothing but the hub's word tells it that they changed."""
    (project.root / "pkg" / "lib.py").write_text("DEF(total)\n", encoding="utf-8")
    assert (await project.write("pkg/b.py", "value = USE(total)\n"))["new"] == []
    assert (await project.edit("file_delete", "pkg/lib.py"))["ok"] is True
    report = await project.write("pkg/b.py", "value = USE(total)\nmore = 1\n")
    assert places(report) == ["pkg/b.py:1:13-17"]
    await project.undo_last("lib.py")                                   # it is there again
    report = await project.write("pkg/b.py", "value = USE(total)\n")
    assert report["new"] == [] and report["resolved_count"] == 0
    assert (await project.write("pkg/c.py", "USE(total)\n"))["new"] == []


@checkpoint_history_posix
async def test_the_owners_own_change_of_an_open_file_is_seen(project):
    await project.write("pkg/a.py", "DEF(total)\n")
    await project.write("pkg/b.py", "value = USE(total)\n")
    (project.root / "pkg" / "a.py").write_text("# rewritten by hand\n", encoding="utf-8")
    report = await project.write("pkg/c.py", "c = 1\n")
    assert [row["path"] for row in report["other_files"]] == ["pkg/b.py"]


@checkpoint_history_posix
async def test_trust_taken_back_between_two_edits_ends_the_server_and_only_the_check_is_missing(project):
    await project.write("pkg/a.py", "DEF(total)\n")
    [pid] = project_language_server.starts(project.tools)
    assert (await project.manager.revoke_workspace(project.root))["stopped"] == 1
    report = await project.write("pkg/b.py", "value = USE(gone)\n")
    assert (report["status"], report["reason"]) == ("unavailable", "workspace_not_trusted")
    assert (project.root / "pkg" / "b.py").read_text(encoding="utf-8") == "value = USE(gone)\n"
    assert project_language_server.starts(project.tools) == [pid]
    # Undoing the edit works without a server and starts none.
    await project.undo_last("b.py")
    assert project_language_server.starts(project.tools) == [pid] and not (project.root / "pkg" / "b.py").exists()


@checkpoint_history_posix
async def test_a_check_that_times_out_costs_only_its_own_report_and_the_next_one_makes_up_for_it(project):
    await project.write("pkg/a.py", "DEF(total)\n")
    project.manager.clients[next(iter(project.manager.clients))].timeout = 0.5
    slow = await project.write("pkg/slow.py", "# SLOW\nvalue = USE(nobody)\n")
    assert (slow["status"], slow["reason"]) == ("unavailable", "timeout")
    # The next edit is checked, and its report has what the first one had no time for.
    report = await project.write("pkg/b.py", "USE(total)\n")
    assert report["new"] == [] and [places(row) for row in report["other_files"]] == [["pkg/slow.py:2:13-18"]]
    assert "other_files" not in await project.write("pkg/b.py", "USE(total)\n\n")


@checkpoint_history_posix
async def test_an_answer_that_spells_the_file_in_another_way_is_still_about_it(project):
    report = await project.write("pkg/a.py", "# ESCAPED\nUSE(nobody)\n")
    assert report["status"] == "ok" and places(report) == ["pkg/a.py:2:5-10"]


@checkpoint_history_posix
async def test_two_edits_at_the_same_time_each_have_a_report_of_their_own(project):
    cards = [await project.ask("file_write", f"pkg/f{n}.py", content=f"x = USE(missing_{n})\n") for n in range(4)]
    results = await approve(project.orch, *cards)
    for n, result in enumerate(results):
        assert places(result["result"]["lsp_diagnostics"]) == [f"pkg/f{n}.py:1:9-17"]


async def test_an_edit_that_begins_while_another_file_is_checked_leaves_that_check_alone(project, monkeypatch):
    """What is open is compared with the disk in a thread; a check that starts meanwhile holds its file."""
    manager, first, second = project.manager, project.root / "a.py", project.root / "b.py"
    first.write_text("a = 1\n", encoding="utf-8")
    ticket = await manager.before_edit(first, "a = 1\n", project.root)
    slow = "# SLOW\nUSE(nobody)\n"                         # answered only with the next change of any file
    first.write_text(slow, encoding="utf-8")
    [client] = manager.clients.values()
    compare, compared, go_on = lsp_client._same_on_disk, threading.Event(), threading.Event()

    def held(uri, text):
        same = compare(uri, text)
        compared.set()
        go_on.wait(10)
        return same

    monkeypatch.setattr(lsp_client, "_same_on_disk", held)
    other = asyncio.create_task(manager.before_edit(second, None, project.root))
    await asyncio.to_thread(compared.wait, 10)
    check = asyncio.create_task(manager.after_edit(ticket, slow))
    while [state.text for state in client._docs.values()] != [slow]:
        await asyncio.sleep(0.01)
    go_on.set()
    await manager.after_edit(await other, "b = 1\n")
    report = await check
    assert report["status"] == "ok" and places(report) == ["a.py:2:5-10"]


async def test_no_more_than_a_few_files_are_held_open_and_the_closed_ones_are_still_right(project, monkeypatch):
    monkeypatch.setattr(lsp_client, "MAX_OPEN_DOCS", 3)
    manager = project.manager
    for n in range(8):
        path = project.root / f"f{n}.py"
        ticket = await manager.before_edit(path, None, project.root)
        path.write_text(f"DEF(name_{n})\n", encoding="utf-8")
        assert (await manager.after_edit(ticket, f"DEF(name_{n})\n"))["new"] == []
    [client] = manager.clients.values()
    assert len(client._open()) == 3
    ticket = await manager.before_edit(project.root / "last.py", None, project.root)
    report = await manager.after_edit(ticket, "USE(name_0)\nUSE(name_7)\nUSE(name_8)\n")
    assert places(report) == ["last.py:3:5-10"]


def test_ranges_a_server_gets_wrong_still_name_a_place_in_the_file():
    from agents.core.codeintel.lsp.diff import introduced

    def found(*span):
        keys = ("line", "character", "line", "character")
        ends = dict(zip(("start", "end"), (dict(zip(keys[:2], span[:2], strict=True)),
                                           dict(zip(keys[2:], span[2:], strict=True))), strict=True))
        [item] = introduced("", [], "one\ntwo\n", [{"range": ends, "message": "m"}], path="a.py")["new"]
        return item["location"]

    assert found(0, 0, 1, 0) == "a.py:1:1-3"          # to the start of the next line: the whole first one
    assert found(0, 1, 1, 2) == "a.py:1:2-2:2"
    assert found(0, 1, 0, 1) == "a.py:1:2"             # empty: one character
    assert found(90, 5, 91, 5) == "a.py:2:4"           # past the end: the end
    assert found(1, 2, 0, 0) == "a.py:2:3"             # backwards
    assert introduced("", [], "a\n", [{"message": "m"}, "x"], path="a.py")["new"][0]["location"] == "a.py:1:1"

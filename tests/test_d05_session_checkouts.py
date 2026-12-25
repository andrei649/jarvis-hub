"""D05: a conversation shows the checkouts and branches it really changed.

One booted hub serves the file, with a scripted model on loopback, real repositories and
the real approval path: a chat turn asks for an edit or a command, the owner accepts its
card over HTTP, the worker runs it, and ``GET /sessions/{id}/checkouts`` says what changed.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from agents.core import checkpoint, session_checkouts, settings_db
from agents.core.checkpoint import CheckpointManager
from agents.core.memory import session_index
from tests.test_h066_chat_edit_permission import Model

OWNER = {"X-Admin-Token": "d05-owner"}
IDENTITY = ("-c", "user.email=t@example.invalid", "-c", "user.name=T")


def _git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True,
                          timeout=20).stdout.strip()


def _repo(path: Path, branch: str = "main") -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", branch)
    (path / "pkg" / "deep").mkdir(parents=True)
    (path / "pkg" / "deep" / "app.py").write_bytes(b"value = 1\n")
    _git(path, "add", ".")
    _git(path, *IDENTITY, "commit", "-q", "-m", "base")
    return path


class Hub:
    def __init__(self, client, orch, root: Path, model):
        self.client, self.orch, self.root, self.model = client, orch, root, model

    def new_chat(self, name: str) -> str:
        self.client.portal.call(self.orch.new_session, name)
        return name

    def ask(self, session: str, *calls: tuple[str, dict]) -> list[int]:
        """One chat turn whose model asks for *calls* (one a step); the cards it left."""
        self.orch.loop_detector.reset()                       # the file's many calls are not one chat's loop
        before = {t.id for t in self.orch.autonomy_queue.list(limit=1000)}
        self.model.script = [{"tool_calls": [{"id": f"c{i}", "type": "function", "function": {
            "name": name, "arguments": json.dumps(args)}}]} for i, (name, args) in enumerate(calls)]
        answer = self.client.post("/chat", headers=OWNER, json={"message": "please do it", "session_id": session})
        assert answer.status_code == 200, answer.text
        return sorted(t.id for t in self.orch.autonomy_queue.list(limit=1000) if t.id not in before)

    def accept(self, *cards: int) -> None:
        for card in cards:
            answer = self.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "accept"})
            assert answer.status_code == 200, answer.text
            self.client.portal.call(lambda card=card: self.orch.autonomy.tick(limit=5, task_id=card))
            task = self.orch.autonomy_queue.get(card)
            assert task.status == "done", (task.status, task.result)

    def do(self, session: str, name: str, args: dict) -> None:
        cards = self.ask(session, (name, args))
        assert len(cards) == 1, (name, args, cards)
        self.accept(*cards)

    def write(self, session: str, path: Path, content: str = "value = 2\n") -> None:
        self.do(session, "file_write", {"path": str(path), "content": content})

    def run(self, session: str, command: str, cwd: Path) -> None:
        self.do(session, "terminal_run", {"target": "local-host", "command": command, "cwd": str(cwd)})

    def checkouts(self, session: str) -> list[dict]:
        answer = self.client.get(f"/sessions/{session}/checkouts", headers=OWNER)
        assert answer.status_code == 200, answer.text
        return answer.json()["checkouts"]

    def places(self, session: str) -> dict[tuple[str, str], dict]:
        return {(str(Path(row["path"]).relative_to(self.root)), row["branch"]): row for row in self.checkouts(session)}


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    from agents import web

    before, home = dict(os.environ), tmp_path_factory.mktemp("d05")
    root = (home / "files").resolve()
    _repo(root / "app")
    model = Model()
    with pytest.MonkeyPatch.context() as patch:
        for name, value in {
            "JARVIS_HOME": str(home / "data"), "JARVIS_FILE_TOOLS": "1", "JARVIS_FILE_ROOTS": str(root),
            "JARVIS_FILE_WRITE_ROOTS": "", "JARVIS_ADMIN_TOKEN": "d05-owner", "JARVIS_USER_TOKEN": "d05-user",
            "JARVIS_LM_STUDIO_URL": model.url, "JARVIS_LLM_WARMUP": "0", "GEMINI_API_KEY": "",
            "ANTHROPIC_API_KEY": "", "JARVIS_ACTION_KERNEL": "1", "JARVIS_TERMINAL_TARGETS": "1",
            "JARVIS_TERMINAL_LOCAL_HOST": "1", "JARVIS_TERMINAL_LOCAL_ROOTS": str(root),
        }.items():
            patch.setenv(name, value)
        patch.setattr(settings_db, "DB_PATH", home / "settings.db")
        patch.setattr(checkpoint, "CHECKPOINT_DIR", home / "checkpoints")     # else shared by a whole test run
        settings_db.init_db(force=True)
        settings_db.put_category("llm", {"tool_loop_enabled": True, "project_dir": str(root / "app")})
        settings_db.put_category("autonomy", {"subagent_worktrees": True})
        settings_db.put_category("memory", {"session_titles": False})
        patch.setattr(session_index, "index_session", lambda *_a, **_k: None)
        with TestClient(web.app) as client:
            yield Hub(client, web.orch, root, model)
    model.stop()
    os.environ.clear()
    os.environ.update(before)


def test_a_chat_lists_every_checkout_it_edited_with_its_branch_folder_state_and_review(hub):
    chat = hub.new_chat("d05-edits")
    app, tool = hub.root / "app", _repo(hub.root / "tools" / "lint", "trunk")
    nested = _repo(app / "vendor" / "lib", "vendored")
    assert hub.checkouts(chat) == []
    hub.write(chat, app / "pkg" / "deep" / "app.py")
    hub.write(chat, app / "pkg" / "new.py")
    hub.write(chat, tool / "pkg" / "deep" / "app.py")
    hub.write(chat, nested / "pkg" / "deep" / "app.py")

    places = hub.places(chat)
    assert set(places) == {("app", "main"), ("tools/lint", "trunk"), ("app/vendor/lib", "vendored")}
    row = places["app", "main"]
    assert row["folders"] == ["pkg", "pkg/deep"] and row["via"] == ["edit"] and row["child"] == ""
    assert (row["now"]["state"], row["now"]["branch"], row["now"]["changed"]) == ("dirty", "main", 1)
    assert row["now"]["untracked"] >= 1 and row["on_branch"] and row["reviewable"] and row["reviews"] == []

    # A review opened on that very folder and branch is the related one; another checkout's is not.
    made = hub.client.post("/api/code-review/sessions", headers=OWNER,
                           json={"title": "Vendored fix", "repo_path": places["app/vendor/lib", "vendored"]["path"]})
    assert made.status_code == 201, made.text
    places = hub.places(chat)
    assert [r["title"] for r in places["app/vendor/lib", "vendored"]["reviews"]] == ["Vendored fix"]
    assert places["app", "main"]["reviews"] == [] and places["tools/lint", "trunk"]["reviews"] == []

    # Committed since: clean. On another branch since: the row still names the branch that was changed.
    _git(tool, *IDENTITY, "commit", "-q", "-am", "done")
    _git(tool, "switch", "-q", "-c", "next")
    row = hub.places(chat)["tools/lint", "trunk"]
    assert (row["now"]["state"], row["now"]["branch"]) == ("clean", "next")
    assert row["on_branch"] is False and row["reviewable"] is False


#: What a build script of the owner's may do: move about, and commit on a branch it leaves again.
SCRIPT = """import os, subprocess, sys
git = ["git", "-c", "user.email=t@example.invalid", "-c", "user.name=T"]
def run(*args): subprocess.run([*git, *args], check=True)
os.chdir(os.path.join("inner", "pkg"))
open(os.path.join("deep", "app.py"), "ab").write(b"value = 2\\n")
os.chdir(os.path.join("..", "..", sys.argv[1]))
run("switch", "-qc", "feature/x")
open("app.txt", "wb").write(b"x")
run("add", "app.txt")
run("commit", "-qm", "change")
run("switch", "-q", "main")
"""


def test_a_command_counts_for_the_checkouts_and_branches_it_changed_and_for_no_other(hub):
    chat = hub.new_chat("d05-commands")
    one, two = _repo(hub.root / "cmd" / "one"), _repo(hub.root / "cmd" / "two")
    inner = _repo(one / "inner", "inside")
    (one / "work.py").write_text(SCRIPT, encoding="utf-8", newline="\n")
    hub.run(chat, "git status --short", one)
    hub.run(chat, "git -C ../two log --oneline", one)
    assert hub.checkouts(chat) == []                          # it only looked

    # It starts in one, commits in the repository nested in it and in the one beside it.
    hub.run(chat, f'"{sys.executable}" work.py ../two', one)
    places = hub.places(chat)
    assert set(places) == {("cmd/one/inner", "inside"), ("cmd/two", "main"), ("cmd/two", "feature/x")}
    assert all(row["via"] == ["command"] for row in places.values())
    assert places["cmd/one/inner", "inside"]["now"]["state"] == "dirty"
    assert places["cmd/two", "main"]["now"]["state"] == "clean" and inner.is_dir() and two.is_dir()

    # A worktree it makes is a checkout of its own.
    hub.run(chat, "git worktree add -q -b side ../side", one)
    row = hub.places(chat)["cmd/side", "side"]
    assert row["repo"] == str(one) and row["now"]["state"] == "clean"
    hub.run(chat, "git worktree remove ../side", one)
    row = hub.places(chat)["cmd/side", "side"]
    assert row["now"]["state"] == "missing" and row["reviewable"] is False


def test_a_command_in_a_tree_too_large_to_compare_is_listed_as_unsure(hub, monkeypatch):
    chat = hub.new_chat("d05-large")
    repo = _repo(hub.root / "large")
    monkeypatch.setattr(session_checkouts, "MAX_ENTRIES", 2)
    hub.run(chat, "git status --short", repo)
    [row] = hub.checkouts(chat)
    assert (row["path"], row["branch"], row["via"]) == (str(repo), "main", ["unsure"])


def test_a_repository_the_command_names_is_seen_inside_a_build_folder_or_a_tree_too_large_to_compare(hub, monkeypatch):
    chat, commit = hub.new_chat("d05-named"), "git -c user.email=t@example.invalid -c user.name=T commit -qam x"
    app = _repo(hub.root / "named" / "app")
    _repo(app / "build" / "lib", "built")
    (app / "edit.py").write_text("import sys\nopen(sys.argv[1], 'ab').write(b'value = 2\\n')\n", encoding="utf-8")
    hub.run(chat, f'"{sys.executable}" edit.py build/lib/pkg/deep/app.py', app)
    hub.run(chat, f"git -C build/lib {commit.removeprefix('git ')}", app)
    hub.run(chat, f'"{sys.executable}" edit.py pkg/deep/app.py', app)
    places = hub.places(chat)
    assert set(places) == {("named/app", "main"), ("named/app/build/lib", "built")}
    assert places["named/app/build/lib", "built"]["now"]["state"] == "clean"
    # The folders are those whose files changed, not the one the command started in.
    assert [row["folders"] for row in places.values()] == [["pkg/deep"], ["pkg/deep"]]

    # The repository around them is too large to compare; each of its worktrees is not.
    chat = hub.new_chat("d05-named-large")
    big = _repo(hub.root / "named" / "big")
    for n in range(8):
        (big / f"f{n}.txt").write_bytes(b"x")
    _git(big, "add", ".")
    _git(big, *IDENTITY, "commit", "-q", "-m", "more")
    trees = [big / ".worktrees" / name for name in ("a", "b", "c")]
    for tree in trees:
        _git(big, "worktree", "add", "-q", "-b", f"sub/{tree.name}", str(tree))
    (trees[2] / "pkg" / "deep" / "app.py").write_bytes(b"value = 3\n")
    monkeypatch.setattr(session_checkouts, "MAX_ENTRIES", 15)
    (big / "extra").mkdir()
    for n in range(8):
        (big / "extra" / f"g{n}.txt").write_bytes(b"x")
    hub.run(chat, commit, trees[2])
    hub.run(chat, "git worktree add -q -b new .worktrees/z", big)
    hub.run(chat, "git worktree remove .worktrees/b", big)
    assert {place: row["via"] for place, row in hub.places(chat).items()} == {
        ("named/big/.worktrees/c", "sub/c"): ["command"], ("named/big/.worktrees/z", "new"): ["unsure"],
        ("named/big/.worktrees/b", "sub/b"): ["command"], ("named/big", "main"): ["unsure"]}


def test_a_sub_agents_own_checkout_counts_for_the_conversation_and_its_waiting_edit_keeps_it(hub, monkeypatch):
    from agents.core.commands import Principal
    from agents.core.llm.request_context import session_scope
    from agents.core.orchestrator import bind_turn_principal, reset_turn_principal

    monkeypatch.setenv("JARVIS_ACTION_KERNEL", "0")           # as shipped: with it on, a worktree needs a grant
    chat = hub.new_chat("d05-child")
    hub.model.script = [{"tool_calls": [{"id": "c0", "type": "function", "function": {
        "name": "file_write", "arguments": json.dumps({"path": "pkg/deep/app.py", "content": "value = 3\n"})}}]}]

    async def delegate():                                     # what delegate_task does inside a turn of the chat
        owner = bind_turn_principal(Principal(channel="web", admin=True))
        try:
            with session_scope(chat):
                return await hub.orch.subagents.spawn("change the value", agent="jarvis")
        finally:
            reset_turn_principal(owner)

    answer = hub.client.portal.call(delegate)
    edits = [t.id for t in hub.orch.autonomy_queue.list(status="blocked", kind="toolrpc.file_write")
             if t.payload["args"]["path"].endswith("pkg/deep/app.py")]
    assert len(edits) == 1, answer
    tree = Path(hub.orch.autonomy_queue.get(edits[0]).payload["args"]["tree"])
    assert tree.parent == hub.root / "app" / ".worktrees" and tree.is_dir()      # D23: held by the card
    assert hub.checkouts(chat) == []
    hub.accept(*edits)
    [row] = hub.checkouts(chat)
    assert row["path"] == str(tree) and row["branch"] == f"sub/{tree.name}" and row["child"] == tree.name
    assert row["repo"] == str(hub.root / "app") and row["folders"] == ["pkg/deep"]
    assert row["now"]["state"] == "dirty" and row["reviewable"] is True
    diff = hub.client.get("/api/code-review/diff", headers=OWNER, params={"repo_path": row["path"]}).json()
    assert (diff["repo_path"], diff["branch"]) == (row["path"], row["branch"])
    assert [f["path"] for f in diff["files"]] == ["pkg/deep/app.py"]


async def test_a_sub_agents_own_sub_agent_counts_for_the_same_conversation(hub, tmp_path):
    from agents.core.llm.request_context import session_scope
    from agents.core.subagents import SubAgentManager

    checkouts = session_checkouts.SessionCheckouts(hub.orch)
    repo, seen = _repo(tmp_path / "own"), []

    async def runner(task, session_id, agent):
        seen.append(session_id.removeprefix("session::"))
        with session_scope(session_id):                       # a child's turn runs in a session of its own
            if task == "outer":
                await manager.spawn("inner", agent="sub")
            else:
                checkouts.note_task(900_001)
        return {"output": task}

    manager = SubAgentManager(runner=runner, pause_path=tmp_path / "SPAWN_PAUSED", state_dir=tmp_path / "subagents")
    with session_scope("d05-chain"):
        await manager.spawn("outer", agent="sub")
    checkouts.record_edit(900_001, str(repo / "a.py"), {"ok": True})
    [row] = checkouts.rows("d05-chain")
    assert len(seen) == 2 and row["child"] == seen[1] and row["path"] == str(repo)


def test_an_edit_accepted_after_a_restart_still_counts_and_the_record_outlives_it(hub):
    chat = hub.new_chat("d05-restart")
    repo = _repo(hub.root / "restart")
    hub.write(chat, repo / "pkg" / "a.py")
    [card] = hub.ask(chat, ("file_write", {"path": str(repo / "b.py"), "content": "b = 1\n"}))
    # Another process on the same data: nothing of the first one's memory.
    store = CheckpointManager(str(hub.orch.checkpoints.db_path))
    store.initialize()
    try:
        fresh = session_checkouts.SessionCheckouts(SimpleNamespace(checkpoints=store))
        assert [r["folders"] for r in fresh.rows(chat)] == [["pkg"]]
        fresh.record_edit(card, str(repo / "b.py"), {"ok": True})
        assert [r["folders"] for r in fresh.rows(chat)] == [[".", "pkg"]]
        fresh.record_edit(card, str(repo / "pkg" / "deep" / "x.py"), {"ok": False, "reason": "stale"})
        assert [r["folders"] for r in fresh.rows(chat)] == [[".", "pkg"]]        # a refused edit changed nothing
    finally:
        store.close()


def test_a_folder_name_that_is_not_text_does_not_break_the_list(hub):
    chat = hub.new_chat("d05-name")
    repo = _repo(hub.root / "odd")
    [card] = hub.ask(chat, ("file_write", {"path": str(repo / "a.py"), "content": "a = 1\n"}))
    checkouts = session_checkouts.SessionCheckouts(hub.orch)
    checkouts._add(card, [(session_checkouts.checkout_of(repo), "main", "", "command", ["bad\udcff"])])
    [row] = hub.checkouts(chat)
    assert row["folders"] == ["bad?"]


def test_only_the_owner_reads_it_and_it_goes_and_comes_back_with_the_chat(hub, tmp_path):
    chat = hub.new_chat("d05-gone")
    hub.write(chat, _repo(hub.root / "gone") / "a.py")
    assert hub.client.get(f"/sessions/{chat}/checkouts", headers={"X-User-Token": "d05-user"}).status_code in (401, 403)
    assert hub.client.get("/sessions/no-such-chat/checkouts", headers=OWNER).status_code == 404
    assert hub.client.get("/sessions/..%5Cx/checkouts", headers=OWNER).status_code == 400
    store = hub.orch.checkpoints
    record = {"session_id": chat, **store.session_rows_for_backup(chat), "extras": store.session_extras_for_backup(chat)}
    before = hub.checkouts(chat)
    store.delete_session_rows(chat)
    assert hub.client.get(f"/sessions/{chat}/checkouts", headers=OWNER).status_code == 404
    store.restore_session_rows([record], at="2026-12-24T00:00:00+00:00")
    assert hub.checkouts(chat) == before

"""H474: a conversation works in a git tree of its own, made from a base it can name.

One booted hub serves the file, with a scripted model on loopback and real repositories: the
commands and the turns go through ``/chat``, the edits through their approval cards, and the
tree of a conversation is created, claimed, resumed and reclaimed with work in it.
"""
from __future__ import annotations

import functools
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from agents.cli import nerva
from agents.cli.client import HubError
from agents.core import estop, settings_db, worktree_base, worktree_commands, worktrees
from agents.core.observability.egress_monitor import EGRESS_MONITOR
from agents.core.security import child_network, ssrf
from tests.platform_marks import checkpoint_history_posix
from tests.test_d05_session_checkouts import OWNER, hub  # noqa: F401  (the booted hub)
from tests.test_h281_one_way_out import authority  # noqa: F401  (a certificate authority of the test's own)

IDENTITY = ("-c", "user.email=t@example.invalid", "-c", "user.name=T")


def _git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True,
                          timeout=20).stdout.strip()


def _commit(path: Path, name: str, data: bytes) -> str:
    (path / name).write_bytes(data)
    _git(path, "add", name)
    _git(path, *IDENTITY, "commit", "-q", "-m", name)
    return _git(path, "rev-parse", "HEAD")


class Project:
    """A clone of a bare remote, both inside the owner's file roots, and a second clone that pushes."""

    def __init__(self, hub, name: str):
        self.hub, self.name, root = hub, name, hub.root / name
        self.remote, self.repo, self.other = root / "remote.git", root / "work", root / "other"
        root.mkdir()
        _git(root, "init", "-q", "--bare", "-b", "main", str(self.remote))
        _git(root, "clone", "-q", str(self.remote), str(self.other))
        _git(self.other, "checkout", "-q", "-b", "main")
        self.first = _commit(self.other, "app.py", b"value = 1\n")
        _git(self.other, "push", "-q", "origin", "main")
        _git(root, "clone", "-q", str(self.remote), str(self.repo))
        settings_db.put_category("llm", {"project_dir": str(self.repo)})
        hub.orch.load_runtime_settings()

    def ahead(self, name: str = "news.py") -> str:
        """Somebody else pushes: the remote is one commit ahead of what this computer knows."""
        sha = _commit(self.other, name, b"news = 1\n")
        _git(self.other, "push", "-q", "origin", "main")
        return sha

    def tree(self, name: str) -> Path:
        return self.repo / ".worktrees" / name

    def say(self, chat: str, text: str) -> str:
        answer = self.hub.client.post("/chat", headers=OWNER, json={"message": text, "session_id": chat})
        assert answer.status_code == 200, answer.text
        return answer.json()["reply"]


    def chats(self, *names: str) -> list[str]:
        return [self.hub.new_chat(f"h474-{self.name}-{name}") for name in names]

    def land(self, name: str) -> None:
        """Commit what is changed in the tree and push it to the remote's main."""
        _git(self.tree(name), "add", "-A")
        _git(self.tree(name), *IDENTITY, "commit", "-q", "-m", "work")
        _git(self.tree(name), "push", "-q", "origin", "HEAD:main")


_COUNT = iter(range(1000))


@pytest.fixture
def project(hub):  # noqa: F811
    return Project(hub, f"p{next(_COUNT)}")


def test_claim_resume_and_reclaim_keep_the_files_that_are_not_committed(hub, project):  # noqa: F811
    one, two = project.chats("one", "two")
    new = project.ahead()
    assert _git(project.repo, "rev-parse", "origin/main") == project.first       # not known here yet

    made = project.say(one, "/worktree new x --from origin/main --fetch")
    tree = project.tree("x")
    assert _git(tree, "rev-parse", "HEAD") == new and "origin/main" in made and new[:12] in made
    assert new[:12] in project.say(one, "/worktree status")
    # The other conversation cannot take it, and is told who holds it.
    assert one in project.say(two, "/worktree use x")
    assert worktrees.session_tree(two) is None

    hub.write(one, tree / "app.py", "value = 'mine'\n")
    assert (project.repo / "app.py").read_bytes() == b"value = 1\n"
    (tree / "notes.txt").write_text("mine too", encoding="utf-8")
    project.say(one, "/worktree off")
    assert "uncommitted_changes" in project.say(two, "/worktree prune --apply")
    assert (tree / "app.py").read_text(encoding="utf-8") == "value = 'mine'\n"

    resumed = project.say(two, "/worktree use x")
    assert "origin/main" in resumed and new[:12] in resumed
    assert "1 changed file" in resumed and "1 new file" in resumed
    hub.write(two, tree / "app.py", "value = 'ours'\n")
    assert (tree / "app.py").read_text(encoding="utf-8") == "value = 'ours'\n"
    assert (tree / "notes.txt").read_text(encoding="utf-8") == "mine too"
    assert one not in project.say(two, "/worktree status") and two in project.say(one, "/worktree use x")

    # Committed and pushed: now the reclaim takes the tree, and the note goes into an archive first.
    project.say(two, "/worktree off")
    _git(tree, "add", "app.py")
    _git(tree, *IDENTITY, "commit", "-q", "-m", "ours")
    _git(tree, "push", "-q", "origin", "HEAD:main")
    assert "Reclaimed 1 tree" in project.say(one, "/worktree prune --apply") and not tree.exists()
    # The name is free, and what was known of the old tree does not describe the new one.
    again = project.say(one, "/worktree new x")
    assert new[:12] not in again.split("began", 1)[0] and project.first[:12] in again


# ── a known base ─────────────────────────────────────────────────────────────

def test_a_tree_that_was_not_fetched_says_how_old_its_base_is(hub, project):  # noqa: F811
    one, two = project.chats("one", "two")
    project.ahead()
    old = time.time() - 3 * 86400
    log = project.repo / ".git" / "logs" / "refs" / "remotes" / "origin" / "HEAD"      # when it was cloned
    log.write_text(re.sub(r"> \d+ ", f"> {int(old)} ", log.read_text(encoding="utf-8")), encoding="utf-8")
    made = project.say(one, "/worktree new x --from origin/main")
    assert f"origin/main at {project.first[:12]} (as this computer heard of it 3.0d ago; not fetched)" in made
    # Once somebody fetched, a tree from the project's own branch says that this one is behind.
    _git(project.repo, "fetch", "-q")
    made = project.say(two, "/worktree new y")
    assert f"began at main at {project.first[:12]}" in made and "origin/main is 1 commit ahead" in made
    listed = project.say(one, "/worktree list")
    assert "begun at origin/main" in listed and "begun at main at" in listed


@pytest.mark.parametrize("address, why", [
    ("git@code.example.org:me/app.git", "over https only"),
    ("ssh://code.example.org/app.git", "over https only"),
    ("http://code.example.org/app.git", "over https only"),
    ("ext::sh -c touch% PWNED", "over https only"),
    ("https://me:hunter2@code.example.org/app.git", "holds a sign-in"),
    ("https://127.0.0.1:9/app.git", "not on the internet"),
    ("https://169.254.169.254/app.git", "not on the internet"),
    ("/etc", "outside your file roots"),
    ("file:///nowhere/app.git", "outside your file roots"),
])
def test_an_address_nerva_does_not_fetch_from_starts_nothing_and_names_the_way_out(hub, project, monkeypatch, address, why):  # noqa: F811
    [one] = project.chats("one")
    _git(project.repo, "config", "remote.origin.url", address)
    ran = []
    real = worktrees.run_git
    monkeypatch.setattr(worktrees, "run_git", lambda cwd, *a, **kw: (ran.append(a), real(cwd, *a, **kw))[1])
    reply = project.say(one, "/worktree new x --fetch")
    assert why in reply and "git fetch" in reply and "hunter2" not in reply
    assert not any("fetch" in args for args in ran)
    assert not project.tree("x").exists() and worktrees.session_tree(one) is None
    # The way out it names works.
    assert project.first[:12] in project.say(one, "/worktree new x --from origin/main")


class _Remote:
    """The bare remote over https, for a name that only the pinned address leads to."""

    def __init__(self, folder: Path, context):
        self.asked: list[str] = []
        outer = self

        class Handler(SimpleHTTPRequestHandler):
            def log_message(self, *args):
                outer.asked.append(self.path)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Handler, directory=str(folder)))
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.url = f"https://git.outside.test:{self.server.server_address[1]}/remote.git"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


def test_the_remote_is_asked_over_https_at_the_address_that_was_checked(hub, project, authority, monkeypatch):  # noqa: F811
    one, two = project.chats("one", "two")
    new = project.ahead()
    _git(project.remote, "update-server-info")
    bundle, context = authority
    remote = _Remote(project.remote.parent, context)
    try:
        _git(project.repo, "config", "remote.origin.url", remote.url)
        monkeypatch.setattr(ssrf, "resolve_and_validate", lambda host, **_kw: (["127.0.0.1"], None))
        # The certificate is not one this computer trusts: nothing is made, and what is known is offered.
        refused = project.say(one, "/worktree new x --fetch")
        assert "could not be fetched" in refused and "certificate" in refused.lower() and not project.tree("x").exists()
        assert project.first[:12] in refused and "--from origin/main without --fetch begins there" in refused
        monkeypatch.setenv("JARVIS_CA_BUNDLE", str(bundle))
        # The owner's list of hosts for programs does not name this one: git is held to it, or does not start.
        with monkeypatch.context() as owner:
            owner.setattr(child_network, "_setting",
                          lambda name: ["elsewhere.test"] if name == child_network.HOSTS_SETTING else [])
            assert "could not be fetched" in project.say(one, "/worktree new x --fetch")
        assert remote.asked == [] and not project.tree("x").exists()
        if child_network.can_hold():             # held, and the host is on the list: it gets there
            found, there = socket.getaddrinfo, ("git.outside.test", b"git.outside.test")
            with monkeypatch.context() as owner:
                owner.setattr(socket, "getaddrinfo",
                              lambda host, *a, **kw: found("127.0.0.1" if host in there else host, *a, **kw))
                owner.setattr(child_network, "_setting",
                              lambda name: ["git.outside.test"] if name == child_network.HOSTS_SETTING else [])
                assert "asked of the remote just now" in project.say(two, "/worktree new held --fetch")
            project.say(two, "/worktree off")
        made = project.say(one, "/worktree new x --fetch")
        assert f"origin/main at {new[:12]} (asked of the remote just now)" in made and remote.asked
        assert _git(project.tree("x"), "rev-parse", "HEAD") == new
        rows = EGRESS_MONITOR.snapshot(plugin="child:git", limit=50)["recent"]
        assert any(row["host"] == "git.outside.test" for row in rows), "the network monitor shows the connection"
        # A branch the remote does not have.
        assert "has no branch gone" in project.say(two, "/worktree new y --from origin/gone --fetch")
    finally:
        remote.server.shutdown()
        remote.server.server_close()


def test_the_emergency_stop_reaches_no_remote_and_makes_no_tree(hub, project, monkeypatch):  # noqa: F811
    [one] = project.chats("one")
    monkeypatch.setattr(worktree_base, "fetch", lambda *_a: pytest.fail("the remote was asked"))
    estop.engage("test")
    try:
        assert "emergency stop" in project.say(one, "/worktree new x --fetch")
    finally:
        estop.disengage()
    assert not project.tree("x").exists()


def test_a_branch_that_is_there_already_is_never_said_to_begin_at_a_fresh_commit(hub, project):  # noqa: F811
    [one] = project.chats("one")
    _git(project.repo, "branch", "nerva/x")
    project.ahead()
    assert "exists already" in project.say(one, "/worktree new x --fetch") and not project.tree("x").exists()
    made = project.say(one, "/worktree new x")
    assert "was there already" in made and f"main at {project.first[:12]} (where its branch left it)" in made


# ── one holder at a time ─────────────────────────────────────────────────────

def test_a_restart_brings_the_conversation_back_into_its_tree_with_its_files(hub, project):  # noqa: F811
    one, two = project.chats("one", "two")
    project.say(one, "/worktree new x --from origin/main")
    hub.write(one, project.tree("x") / "app.py", "value = 'before'\n")
    # What a hub that starts again has: the files, and nothing in memory.
    worktrees._LEASES.clear()
    worktrees._BOUND.set(None)
    hub.client.portal.call(hub.orch.memory.conversation.sessions.pop, one, None)
    status = project.say(one, "/worktree status")
    assert "began at origin/main" in status and "1 changed file not committed" in status
    assert one in project.say(two, "/worktree use x")
    hub.write(one, project.tree("x") / "app.py", "value = 'after'\n")
    assert (project.repo / "app.py").read_bytes() == b"value = 1\n"


def test_of_many_conversations_that_claim_a_tree_at_once_one_gets_it(hub, project):  # noqa: F811
    names = project.chats(*"abcdefgh")
    project.say(names[0], "/worktree new x")
    project.say(names[0], "/worktree off")
    owners, tree = worktree_commands.HubOwners(hub.orch), project.tree("x")
    start, got = threading.Barrier(len(names)), []

    def claim(name: str) -> None:
        start.wait()
        try:
            worktrees.claim_session_tree(name, {"path": str(tree), "branch": "nerva/x"}, owners)
            got.append(name)
        except worktrees.WorktreeRefused as exc:
            assert "works in it" in str(exc)

    threads = [threading.Thread(target=claim, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(got) == 1 and [n for n in names if worktrees.session_tree(n)] == got


def test_a_tree_that_is_being_reclaimed_cannot_be_claimed(hub, project, monkeypatch):  # noqa: F811
    one, two = project.chats("one", "two")
    project.say(one, "/worktree new x")
    project.say(one, "/worktree off")
    real, seen = worktrees.run_git, []

    def slow(cwd, *args, **kw):
        if args[:2] == ("worktree", "remove"):          # the last step: the holders were looked at
            try:
                worktrees.claim_session_tree(two, {"path": str(project.tree("x")), "branch": "nerva/x"})
                seen.append("claimed")
            except worktrees.WorktreeRefused as exc:
                seen.append(str(exc))
        return real(cwd, *args, **kw)

    monkeypatch.setattr(worktrees, "run_git", slow)
    assert "is removed" in project.say(one, "/worktree remove x")
    assert len(seen) == 1 and "being removed" in seen[0]
    assert not project.tree("x").exists() and worktrees.session_tree(two) is None


def test_a_tree_is_not_given_away_while_its_files_are_being_archived(hub, project, monkeypatch):  # noqa: F811
    one, two = project.chats("one", "two")
    project.say(one, "/worktree new x")
    project.say(one, "/worktree off")
    (project.tree("x") / "notes.txt").write_text("mine", encoding="utf-8")
    real, seen = worktrees._archive_scratch, []

    def slow(*args, **kw):
        done = real(*args, **kw)
        try:
            worktrees.claim_session_tree(two, {"path": str(project.tree("x")), "branch": "nerva/x"})
            seen.append("claimed")
        except worktrees.WorktreeRefused as exc:
            seen.append(str(exc))
        return done

    monkeypatch.setattr(worktrees, "_archive_scratch", slow)
    assert "is removed" in project.say(one, "/worktree remove x")
    assert len(seen) == 1 and "being removed" in seen[0] and worktrees.session_tree(two) is None


def test_of_many_terminals_that_make_one_tree_at_once_one_gets_it(hub, project):  # noqa: F811
    names, start, said = project.chats(*"abcd"), threading.Barrier(4), {}

    def make(name: str) -> None:
        start.wait()
        try:
            hub.client.portal.call(worktree_commands.enter, hub.orch, name, "x")
            said[name] = "made"
        except worktree_commands.REFUSED as exc:
            said[name] = str(exc)

    threads = [threading.Thread(target=make, args=(name,)) for name in names]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    [holder] = [name for name in names if said[name] == "made"]
    assert worktrees.session_tree(holder) and [n for n in names if worktrees.session_tree(n)] == [holder]
    assert all("exists already" in text or "works in it" in text for name, text in said.items() if name != holder), said


def test_the_copy_an_editor_makes_of_its_conversation_leaves_the_original_in_its_tree(hub, project):  # noqa: F811
    opened = hub.client.post("/api/acp/sessions", headers=OWNER, json={"cwd": str(project.repo)}).json()["session_id"]
    hub.model.script = []
    project.say(opened, "hello")
    assert "now works in its own tree" in project.say(opened, "/worktree new x")
    copy = hub.client.post("/api/acp/sessions", headers=OWNER, json={"cwd": str(project.repo), "fork": opened})
    assert copy.status_code == 200, copy.text
    assert worktrees.session_tree(opened) and worktrees.session_tree(copy.json()["session_id"]) is None


def test_a_card_a_sub_agent_and_an_editor_keep_their_trees(hub, project, monkeypatch):  # noqa: F811
    [one] = project.chats("one")
    worktrees.create(project.repo, project.tree("card-7"), "wt/card-7")
    assert "belongs to a card" in project.say(one, "/worktree use card-7")
    assert "belongs to a card" in project.say(one, "/worktree remove card-7")
    worktrees.create(project.repo, project.tree("sub-1"), "sub/sub-1")
    queue, kids = hub.orch.autonomy_queue, []
    monkeypatch.setattr(queue, "delegation_trees", lambda: kids)
    kids[:] = [{"path": str(project.tree("sub-1")), "status": "running", "parent_session": one, "child_session": "c"}]
    assert "a sub-agent works in it" in project.say(one, "/worktree use sub-1")
    monkeypatch.setattr(queue, "delegation_trees", lambda: 1 / 0)
    assert "could not be read" in project.say(one, "/worktree use sub-1")
    monkeypatch.setattr(queue, "delegation_trees", lambda: [])
    from agents.core.acp import sessions
    monkeypatch.setattr(sessions, "open_folders", lambda: [str(project.tree("sub-1"))])
    assert "an editor has it open" in project.say(one, "/worktree use sub-1")
    monkeypatch.setattr(sessions, "open_folders", lambda: [])
    assert "This conversation now works" in project.say(one, "/worktree use sub-1")


def test_the_tree_of_an_archived_chat_is_held_and_that_of_a_deleted_one_is_free(hub, project):  # noqa: F811
    one, two, three = project.chats("one", "two", "three")
    project.say(one, "/worktree new x")
    hub.write(one, project.tree("x") / "app.py")
    hub.orch.checkpoints.set_archived(one, True)
    assert "archived" in project.say(two, "/worktree use x")
    hub.orch.checkpoints.delete_session_rows(one)
    assert "1 changed file" in project.say(two, "/worktree use x")
    assert worktrees.session_tree(one) is None                     # restored later, it does not come back into it
    # So is that of a conversation that got its tree with /new and was deleted before anything was said in it.
    new = hub.client.post("/chat", headers=OWNER, json={"message": "/new", "session_id": two}).json()["session_id"]
    assert worktrees.session_tree(new)
    hub.orch.checkpoints.delete_session_rows(new)
    assert "This conversation now works" in project.say(three, "/worktree use x")


def test_a_conversation_that_goes_on_under_another_id_keeps_its_tree(hub, project):  # noqa: F811
    one, two = project.chats("one", "two")
    project.say(one, "/worktree new x")
    answer = hub.client.post("/chat", headers=OWNER, json={"message": "/new", "session_id": one}).json()
    assert answer["session_id"] != one
    assert str(project.tree("x")) in project.say(answer["session_id"], "/worktree status")
    assert worktrees.session_tree(one) is None and answer["session_id"] in project.say(two, "/worktree use x")
    # Its new chat was not saved when it took the tree. A turn in it is what tells it from one that never was.
    hub.write(answer["session_id"], project.tree("x") / "app.py")
    assert worktrees.session_tree(answer["session_id"])["saved"] is True
    # A copy leaves the original where it is, and a move from one tree to another lets the first go.
    project.say(two, "/worktree new y")
    project.say(answer["session_id"], "/worktree off")
    moved = project.say(two, "/worktree use x")
    assert "y, is kept" in moved and "This conversation now works" in project.say(one, "/worktree use y")


def test_a_conversation_whose_tree_is_gone_says_so_and_touches_no_file_of_the_project(hub, project):  # noqa: F811
    [one] = project.chats("one")
    project.say(one, "/worktree new x")
    shutil.rmtree(project.tree("x"))
    hub.model.script = []
    answer = hub.client.post("/chat", headers=OWNER, json={"message": "hello", "session_id": one}).json()
    assert any(note["code"] == "worktree_gone" for note in answer["notices"]), answer
    # An edit of the project's own file is not even asked about, and nothing comes to be where the tree was.
    for target in (project.repo / "app.py", project.tree("x") / "app.py"):
        for card in hub.ask(one, ("file_write", {"path": str(target), "content": "lost"})):
            hub.client.post(f"/autonomy/tasks/{card}/decision", headers=OWNER, json={"action": "accept"})
            hub.client.portal.call(lambda card=card: hub.orch.autonomy.tick(limit=5, task_id=card))
    assert (project.repo / "app.py").read_bytes() == b"value = 1\n" and not project.tree("x").exists()
    assert "is gone" in project.say(one, "/worktree status")
    (project.repo / "app.py").write_bytes(b"value = 'of the project'\n")
    for command in ("/diff", "/diff session", "/review --wait"):
        shown = project.say(one, command)
        assert "is gone" in shown and "of the project" not in shown, command
    assert "gone already" in project.say(one, "/worktree off")
    assert "folder of x is gone" in project.say(one, "/worktree use x")
    project.say(one, "/worktree prune --apply")
    assert "was there already" in project.say(one, "/worktree new x")


@checkpoint_history_posix
def test_each_tree_has_file_checkpoints_of_its_own(hub, project):  # noqa: F811
    one, two = project.chats("one", "two")
    for chat, name in ((one, "x"), (two, "y")):
        project.say(chat, f"/worktree new {name}")
        hub.write(chat, project.tree(name) / "app.py", f"value = '{name}'\n")

    def history(name: str) -> set[str]:
        found = json.loads(project.say(one, f"/checkpoints list --project {project.tree(name)}"))
        return {row["id"] for row in found["items"]}

    x, y = history("x"), history("y")
    assert x and y and not x & y
    # Restoring one inside a tree is tested where checkpoints are (H643).


def test_a_tree_that_was_made_and_not_taken_is_never_said_not_to_exist(hub, project, monkeypatch):  # noqa: F811
    [one] = project.chats("one")
    with monkeypatch.context() as broken:
        broken.setattr(worktrees, "_write_sessions", lambda _data: (_ for _ in ()).throw(OSError("the disk is full")))
        said = project.say(one, "/worktree new x")
    assert "was made, but this conversation is not in it: the disk is full" in said and project.tree("x").is_dir()
    assert worktrees.session_tree(one) is None and "now works" in project.say(one, "/worktree use x")


# ── the attended reclaim ─────────────────────────────────────────────────────

def test_a_tree_with_ignored_files_goes_only_as_it_was_shown_and_loses_none_of_them(hub, project):  # noqa: F811
    [one] = project.chats("one")
    project.say(one, "/worktree new x")
    tree = project.tree("x")
    (tree / ".gitignore").write_text(".env\nbuild/\nnode_modules/\n", encoding="utf-8")
    project.land("x")
    (tree / ".env").write_text("PORT=1", encoding="utf-8")
    (tree / "build").mkdir()
    (tree / "build" / "report.txt").write_text("result", encoding="utf-8")
    (tree / "node_modules" / "left-pad").mkdir(parents=True)
    (tree / "node_modules" / "left-pad" / "index.js").write_text("x", encoding="utf-8")
    assert "/worktree off" in project.say(one, "/worktree remove x")          # it is in use
    project.say(one, "/worktree off")
    assert "ignored_files" in project.say(one, "/worktree prune --apply")
    assert "--archive-ignored" in project.say(one, "/worktree remove x") and tree.exists()

    shown = project.say(one, "/worktree remove x --archive-ignored")
    assert '".env"' in shown and '"build/report.txt"' in shown and '"node_modules"' in shown and "index.js" not in shown
    code = re.search(r"--confirm ([0-9a-f]{12})", shown).group(1)
    assert (tree / ".env").exists()
    # What came after the list was shown is not covered by the owner's yes.
    (tree / "build" / "late.txt").write_text("late", encoding="utf-8")
    assert "changed since" in project.say(one, f"/worktree remove x --archive-ignored --confirm {code}")
    assert (tree / "build" / "late.txt").exists() and (tree / ".env").exists()
    code = re.search(r"--confirm ([0-9a-f]{12})", project.say(one, "/worktree remove x --archive-ignored")).group(1)
    gone = project.say(one, f"/worktree remove x --archive-ignored --confirm {code}")
    assert "is removed" in gone and not tree.exists()
    archive = Path(re.search(r"are in (\S+\.tar\.gz)", gone).group(1))
    with tarfile.open(archive) as kept:
        assert sorted(kept.getnames()) == [".env", "build/late.txt", "build/report.txt"]
        assert kept.extractfile(".env").read() == b"PORT=1"
    if os.name == "posix":
        assert archive.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("state, why", [("edit", "not committed"), ("commit", "neither pushed nor merged"),
                                        ("nested", "its own repository"), ("too_many", "too much untracked")])
def test_no_flag_removes_work_that_is_nowhere_else(hub, project, monkeypatch, state, why):  # noqa: F811
    [one] = project.chats("one")
    project.say(one, "/worktree new x")
    project.say(one, "/worktree off")
    tree = project.tree("x")
    (project.repo / ".git" / "info" / "exclude").open("a", encoding="utf-8").write("*.log\nvendor/\n")
    (tree / "a.log").write_text("log", encoding="utf-8")
    if state == "edit":
        (tree / "app.py").write_text("mine", encoding="utf-8")
    elif state == "commit":
        _commit(tree, "mine.py", b"mine = 1\n")
    elif state == "nested":
        (tree / "vendor" / "lib").mkdir(parents=True)
        _git(tree / "vendor" / "lib", "init", "-q")
        _commit(tree / "vendor" / "lib", "lib.py", b"lib = 1\n")
    else:
        (tree / "b.log").write_text("log", encoding="utf-8")
        monkeypatch.setattr(worktrees, "ARCHIVE_MAX_FILES", 1)
    for args in ("--archive-ignored", "--archive-ignored --confirm 000000000000"):
        said = project.say(one, f"/worktree remove x {args}")
        assert "is kept" in said and (why in said or "changed since" in said), said
        assert (tree / "a.log").read_text(encoding="utf-8") == "log"
    assert why in project.say(one, "/worktree remove x --archive-ignored")


# ── nerva chat -w ────────────────────────────────────────────────────────────

class _Terminal:
    """``nerva chat`` over the real hub."""

    def __init__(self, hub):  # noqa: F811
        self.hub, self.sent = hub, []

    def post(self, path, body=None, *, timeout=None, headers=None):
        self.sent.append((path, body))
        answer = self.hub.client.post(path, json=body, headers={**OWNER, **(headers or {})})
        if answer.status_code >= 400:
            raise HubError(answer.status_code, answer.json().get("detail") or answer.json().get("error"))
        return answer.json()

    def run(self, *argv: str):
        self.sent.clear()
        out, err = io.StringIO(), io.StringIO()
        code = nerva.main(["chat", *argv], context=nerva.Context(environ={}, out=out, err=err,
                                                                client_factory=lambda env: self))
        return code, out.getvalue(), err.getvalue()


def test_the_terminal_starts_a_conversation_in_a_tree_and_comes_back_to_it(hub, project):  # noqa: F811
    terminal, new, current = _Terminal(hub), project.ahead(), hub.orch._session_id_default
    code, _out, err = terminal.run("-w", "x", "--from", "origin/main", "--fetch", "/worktree status")
    assert code == 0 and new[:12] in err and _git(project.tree("x"), "rev-parse", "HEAD") == new
    [(first, _), (second, message)] = terminal.sent
    assert (first, second) == ("/sessions/worktree", "/chat")
    chat = message["session_id"]
    assert worktrees.session_tree(chat)["path"] == str(project.tree("x"))
    assert hub.orch._session_id_default == current != chat            # the page's conversation stays where it is
    (project.tree("x") / "app.py").write_text("mine", encoding="utf-8")
    code, out, err = terminal.run("-w", "x", "/worktree status")
    assert code == 0 and terminal.sent[1][1]["session_id"] == chat and "1 changed file" in err + out
    # With a conversation of its own, the tree it cannot have stops it before the message is sent.
    [other] = project.chats("other")
    code, out, err = terminal.run("-w", "x", "-z", "--session", other, "hello")
    assert code == 1 and out == "" and chat in err and "not sent" in err and len(terminal.sent) == 1
    code, _out, err = terminal.run("-w", "x", "--fetch", "hello")
    assert code == 1 and "exists already" in err and len(terminal.sent) == 1


def test_a_refused_tree_leaves_no_empty_conversation_behind(hub, project):  # noqa: F811
    terminal = _Terminal(hub)
    _git(project.repo, "config", "remote.origin.url", "ssh://code.example.org/app.git")
    before = set(hub.orch.memory.conversation.sessions)
    code, out, err = terminal.run("-w", "x", "--fetch", "-z", "hello")
    assert code == 1 and "over https only" in err and out == "" and len(terminal.sent) == 1
    assert set(hub.orch.memory.conversation.sessions) == before
    for argv, why in ((("-w", "fix the test"), "takes the name"), (("--fetch", "hi"), "belongs to -w")):
        code, _out, err = terminal.run(*argv)
        assert code == nerva.EXIT_USAGE and why in err and terminal.sent == []


def test_a_guest_cannot_take_a_tree(hub, project):  # noqa: F811
    answer = hub.client.post("/sessions/worktree", headers={"X-User-Token": "d05-user"}, json={"name": "x"})
    assert answer.status_code in (401, 403) and not project.tree("x").exists()

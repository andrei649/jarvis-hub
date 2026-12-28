"""H186: a diff is reviewed, and each approved git action is done once, as shown, and can be taken back.

The hub's routes over the real queue, worker, kernel gate and git, on projects made here and a bare
repository in a folder as the remote. GitHub answers from a dict.
"""

import asyncio
import json
import os
import subprocess
import threading
import tracemalloc
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from agents.core import estop, git_actions, git_remote, worktree_base, worktrees
from agents.core.autonomy.queue import TaskStatus
from agents.core.file_tools import FileTools
from agents.core.security.secret_broker import SecretBroker
from tests.platform_marks import checkpoint_history_posix, make_reparse_link, unlink_reparse_link
from tests.test_mediate_owner_approval_kinds import ADMIN, _accept, owner  # noqa: F401 - fixture
from tests.test_research_task_mediation import make_queue  # noqa: F401 - fixture

API = "/api/git"
KEY = "ghp" + "_example_not_a_key_1234567890"
SLUG = "example-org/project"


def sh(cwd, *args, ok=True):
    """git as a person has it, for the arrangement and for looking at the result."""
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, timeout=60, env={
        **os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", "GIT_AUTHOR_DATE": "2026-12-01T10:00:00Z",
        "GIT_COMMITTER_DATE": "2026-12-01T10:00:00Z"})
    assert done.returncode == 0 or not ok, done.stderr.decode()
    return done.stdout.decode().strip()


class Project:
    def __init__(self, hub, repo, remote):
        self.hub, self.repo, self.remote = hub, repo, remote

    def write(self, **files):
        for name, text in files.items():
            (self.repo / name.replace("__", ".")).write_bytes(text.encode())

    @property
    def head(self):
        return sh(self.repo, "rev-parse", "HEAD")

    def there(self, branch="work"):
        return sh(self.remote, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}", ok=False)

    def status(self):
        raw = subprocess.run(["git", "status", "--porcelain", "-uall", "--no-renames"], cwd=self.repo, capture_output=True, check=True)
        return sorted(raw.stdout.decode().splitlines())

    def picture(self):
        """Everything an action here may change: refs, index, files."""
        files = {path.relative_to(self.repo).as_posix(): (path.readlink() if path.is_symlink() else path.read_bytes(), path.lstat().st_mode)
                 for path in self.repo.rglob("*") if ".git" not in path.parts and (path.is_file() or path.is_symlink())}
        return sh(self.repo, "for-each-ref", "refs/heads"), sh(self.repo, "symbolic-ref", "HEAD"), sh(self.repo, "ls-files", "-s"), files

    def send(self, method, path, body=None, status=200):
        got = self.hub.client.request(method, API + path, json=body, headers=ADMIN)
        assert got.status_code == status, f"{got.status_code} {got.text}"
        return got.json()

    def preview(self, action, status=200, **args):
        return self.send("POST", "/actions/preview", {"repo_path": str(self.repo), "action": action, **args}, status)

    def do(self, action, status=None, digest="", **args):
        digest = digest or self.preview(action, **args)["digest"]
        status = status or (200 if action in git_actions.AT_ONCE else 202)
        return self.send("POST", "/actions", {"repo_path": str(self.repo), "action": action, "digest": digest, **args}, status)

    async def approve(self, asked):
        return await _accept(self.hub, asked["task_id"])

    async def done(self, action, **args):
        """Ask, see that nothing happens before the accept, accept, and give the receipt."""
        before = self.picture()
        asked = self.do(action, **args)
        assert self.picture() == before and asked["receipt"]["state"] == "requested"
        task = await self.approve(asked)
        assert task.status == TaskStatus.DONE.value and task.result["status"] == "ok", task.result
        return self.receipt(asked["receipt"]["id"])

    def receipts(self):
        return self.send("GET", f"/status?repo_path={self.repo}")["receipts"]

    def receipt(self, ident):
        return next(row for row in self.receipts() if row["id"] == ident)

    def undo(self, row, status=None):
        status = status or (202 if row["undo_asks"] else 200)
        return self.send("POST", f"/actions/{row['id']}/rollback", {}, status)

    async def undone(self, row):
        task = await self.approve(self.undo(row))
        assert task.status == TaskStatus.DONE.value and task.result["status"] == "ok", task.result
        assert self.receipt(row["id"])["state"] == "undone"


@pytest.fixture
def project(owner, monkeypatch):  # noqa: F811
    share = owner.share
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(share))
    repo, remote = share / "project", share / "remote.git"
    sh(share, "init", "-q", "--bare", "-b", "main", str(remote))
    sh(share, "init", "-q", "-b", "main", str(repo))
    sh(repo, "config", "user.name", "Test Owner")
    sh(repo, "config", "user.email", "owner@example.invalid")
    sh(repo, "remote", "add", "origin", str(remote))
    (repo / "app.py").write_bytes(b"one\ntwo\n")
    (repo / "keep.txt").write_bytes(b"keep\r\n")
    (repo / "gone.txt").write_bytes(b"gone\n")
    sh(repo, "add", ".")
    sh(repo, "commit", "-qm", "first")
    sh(repo, "push", "-q", "origin", "main")
    sh(repo, "switch", "-qc", "work")
    made = Project(owner, repo.resolve(), remote.resolve())
    made.write(app__py="one\nTWO\n", new__txt="new\n")
    (repo / "gone.txt").unlink()
    return made


# ── each action, once, and back ─────────────────────────────────────────────────

async def test_each_action_does_exactly_what_was_shown_and_its_undo_restores_what_was_there(project):
    start = project.picture()

    staged = project.do("stage", paths=["app.py", "gone.txt"])["receipt"]
    assert project.status() == ["?? new.txt", "D  gone.txt", "M  app.py"], "the third file is not staged"
    project.undo(staged)
    assert project.picture() == start

    staged = project.do("stage", paths=["app.py", "new.txt"])["receipt"]
    before = project.picture()
    freed = project.do("unstage", paths=["app.py"])["receipt"]
    assert project.status() == [" D gone.txt", " M app.py", "A  new.txt"]
    project.undo(freed)
    assert project.picture() == before

    shown = project.preview("commit", message="Say two louder\n\nBecause it was asked.")
    assert [row["path"] for row in shown["files"]] == ["app.py", "new.txt"] and shown["author"] == "Test Owner <owner@example.invalid>"
    assert "1 file with changes that are not staged stays out." in shown["notes"]
    first = project.head
    made = await project.done("commit", message="Say two louder\n\nBecause it was asked.")
    assert project.head == made["commit"] != first
    assert sh(project.repo, "log", "-1", "--format=%P %an %ae %B") == f"{first} Test Owner owner@example.invalid Say two louder\n\nBecause it was asked."
    assert sh(project.repo, "show", "--format=", "--name-status", "HEAD").split() == ["M", "app.py", "A", "new.txt"]
    assert project.status() == [" D gone.txt"]

    assert project.undo(staged, 409)["error"] == "moved_since", "what was staged is in the commit now"

    pushed = await project.done("push")
    assert project.there() == made["commit"] and project.there("main") == first
    assert project.undo(made, 409)["error"] == "pushed", "a commit a remote has is not taken back first"

    await project.undone(pushed)
    assert project.there() == "", "the push made the branch, so its undo deletes it"
    await project.undone(made)
    assert project.picture() == before, "the branch, the index and every file are as before the commit"
    project.undo(staged)
    assert project.picture() == start, "and step by step all the way back"


async def test_discard_gives_back_every_byte_mode_link_and_staged_version(project):
    repo = project.repo
    project.write(app__py="staged\n", keep__txt="crlf stays\r\nno end")
    sh(repo, "add", "app.py")
    project.write(app__py="one\nTWO\n")
    (repo / "deep").mkdir()
    (repo / "deep" / "raw.bin").write_bytes(bytes(range(256)))
    names = ["app.py", "deep/raw.bin", "gone.txt", "keep.txt", "new.txt"]
    if os.name != "nt":
        (repo / "new.txt").chmod(0o750)
        (repo / "link").symlink_to("../outside")
        names.append("link")
    before = project.picture()
    shown = project.preview("discard", paths=names)
    assert set(shown["removes"]) == set(names) - {"app.py", "gone.txt", "keep.txt"} and shown["asks"] is True

    row = await project.done("discard", paths=names)
    assert project.status() == [] and (repo / "app.py").read_bytes() == b"one\ntwo\n" and (repo / "gone.txt").exists()
    assert sorted(path.name for path in repo.iterdir()) == [".git", "app.py", "deep", "gone.txt", "keep.txt"]
    # A clean-up of git, as strict as it goes, does not take what was discarded.
    sh(repo, "reflog", "expire", "--expire=now", "--all")
    sh(repo, "gc", "-q", "--prune=now")
    await project.undone(row)
    assert project.picture() == before
    assert sh(repo, "for-each-ref", "refs/nerva") == "", "and nothing of it is left in the project"


async def test_an_undo_never_overwrites_what_came_after(project):
    row = await project.done("discard", paths=["app.py", "new.txt"])
    project.write(new__txt="a later file of the same name\n")
    refused = project.undo(row, 409)
    assert refused["error"] == "moved_since" and "new.txt" in refused["detail"]
    # The refusal names where the discarded text is, and that is true.
    ref = refused["detail"].rsplit(" ", 1)[1]
    assert "TWO" in "".join(sh(project.repo, "cat-file", "-p", each.split()[2]) for each in sh(project.repo, "cat-file", "-p", ref).splitlines())
    (project.repo / "new.txt").unlink()
    await project.undone(row)
    assert (project.repo / "new.txt").read_bytes() == b"new\n"

    staged = project.do("stage", paths=["app.py"])["receipt"]
    project.write(app__py="newer\n")
    sh(project.repo, "add", "app.py")
    assert project.undo(staged, 409)["error"] == "moved_since"
    made = await project.done("commit", message="One")
    sh(project.repo, "commit", "-q", "--allow-empty", "-m", "Two")
    assert project.undo(made, 409)["error"] == "moved_since"


# ── what was shown is what runs ──────────────────────────────────────────────────

async def test_the_diff_that_was_looked_at_is_what_is_staged_and_committed(project):
    seen = diff(project)["seen"]
    project.write(app__py="written while the owner was reading\n")
    refused = project.preview("stage", 409, paths=["app.py"], seen=seen["files"])
    assert refused["error"] == "preview_changed" and "Load it again" in refused["detail"]
    project.do("stage", paths=["new.txt"], seen=seen["files"])
    project.do("stage", paths=["app.py"], seen=diff(project)["seen"]["files"])
    project.write(app__py="newer still\n")
    looked = diff(project, "", staged=True)
    assert {row["path"] for row in looked["files"]} == {"app.py", "new.txt"}
    shown = project.preview("commit", message="M", seen_index=looked["seen"]["index"])
    assert any("app.py an older version is staged" in note for note in shown["notes"])
    sh(project.repo, "rm", "-q", "--cached", "new.txt")
    assert project.preview("commit", 409, message="M", seen_index=looked["seen"]["index"])["error"] == "preview_changed"


@pytest.mark.parametrize("action, args, change", [
    ("stage", {"paths": ["app.py"]}, lambda p: p.write(app__py="else\n")),
    ("discard", {"paths": ["app.py"]}, lambda p: p.write(app__py="else\n")),
    ("discard", {"paths": ["app.py"]}, lambda p: sh(p.repo, "add", "app.py")),
    ("commit", {"message": "M"}, lambda p: sh(p.repo, "add", "new.txt")),
    ("commit", {"message": "M"}, lambda p: sh(p.repo, "commit", "-qm", "moved")),
    ("commit", {"message": "M"}, lambda p: sh(p.repo, "switch", "-qc", "elsewhere")),
    ("push", {}, lambda p: sh(p.repo, "commit", "-q", "--allow-empty", "-m", "more")),
    ("push", {}, lambda p: sh(p.repo, "remote", "set-url", "origin", str(p.repo.parent / "other.git"))),
])
async def test_an_action_is_refused_when_anything_it_rests_on_moved(project, action, args, change):
    if action == "commit":
        sh(project.repo, "add", "gone.txt")
    if action == "push":
        sh(project.repo, "commit", "-q", "--allow-empty", "-m", "one")
        sh(project.repo.parent, "init", "-q", "--bare", "other.git")
    digest = project.preview(action, **args)["digest"]
    asked = project.do(action, digest=digest, **args) if action != "stage" else None
    change(project)
    now = project.picture()
    assert project.do(action, 409, digest=digest, **args)["error"] in ("preview_changed", "nothing_staged"), "at the click"
    if asked:
        task = await project.approve(asked)
        assert task.result["status"] == "refused" and task.result["reason"] in ("preview_changed", "nothing_staged")
        assert project.receipt(asked["receipt"]["id"])["state"] == "failed"
    assert project.picture() == now and project.there() == ""


async def test_a_card_runs_once_and_not_after_a_no_or_for_a_changed_card(project):
    sh(project.repo, "add", "app.py")
    first = project.head
    asked = project.do("commit", message="Once")
    await project.hub.worker.apply_decision(asked["task_id"], "reject", decided_by="owner")
    await project.hub.worker.tick(limit=5)
    assert project.head == first and project.receipt(asked["receipt"]["id"])["state"] == "declined"
    assert project.undo(project.receipt(asked["receipt"]["id"]), 409)["error"] == "nothing_to_undo"

    asked = project.do("commit", message="Once")
    task = project.hub.queue.get(asked["task_id"])
    assert (task.kind, task.status, task.risk_tier) == ("git.action", TaskStatus.BLOCKED.value, 3)
    task = await project.approve(asked)
    made = project.head
    again = SimpleNamespace(id=task.id, kind=task.kind, payload=task.payload, decision="accept", decided_by="owner")
    assert (await git_actions.apply_approved(again, project.hub.orch))["reason"] == "already_applied"
    other = SimpleNamespace(**{**vars(again), "payload": {**task.payload, "repo": str(project.repo.parent)}})
    assert (await git_actions.apply_approved(other, project.hub.orch))["reason"] == "payload_changed"
    assert project.head == made

    # Two undo requests for one commit: the second is told that the first one waits.
    row = project.receipt(asked["receipt"]["id"])
    back = project.undo(row)
    assert project.undo(row, 409)["task_id"] == back["task_id"]
    await project.approve(back)
    assert project.head == first and project.undo(row, 409)["error"] == "nothing_to_undo"


async def test_the_card_on_the_decisions_page_holds_all_that_is_approved(project):
    sh(project.repo, "add", "-A")
    message = "Say two\n\n" + "A long reason. " * 60 + "The end."
    asked = project.do("commit", message=message, push=True)
    task = project.hub.queue.get(asked["task_id"])
    got = project.hub.client.get(f"/api/autonomy/tasks/{task.id}/preview", headers=ADMIN).json()
    lines = {}
    for row in got["effects"]:
        lines.setdefault(row["field"].partition(" (")[0], []).append(row["value"])
    assert "".join(lines["message"]) == message
    assert lines["file"] == ["M· app.py", "D· gone.txt", "A· new.txt"]
    assert lines["sent to"] == [str(project.remote)] and lines["written by"] == ["Test Owner <owner@example.invalid>"]
    assert "taken back on its own" in "".join(lines["if you take it back"])
    assert "Commit 3 files on work and push it to origin" in task.title and "Say two" in task.title


async def test_commit_and_push_is_one_request_with_two_receipts(project):
    sh(project.repo, "add", "app.py")
    row = await project.done("commit", message="Both", push=True)
    assert project.there() == project.head == row["commit"]
    push = next(each for each in project.receipts() if each["action"] == "push")
    assert push["state"] == "done" and push["can_undo"]
    # More work on the same branch, sent in a second request, is taken back to where the first one left the remote.
    project.write(app__py="three\n")
    sh(project.repo, "add", "app.py")
    await project.done("commit", message="Third", push=True)
    newest = next(each for each in project.receipts() if each["action"] == "push")
    assert project.undo(push, 409)["error"] == "not_the_newest"
    await project.undone(newest)
    assert project.there() == row["commit"]


async def test_a_failed_push_says_that_the_commit_stands(project):
    sh(project.repo, "add", "app.py")
    first = project.head
    asked = project.do("commit", message="Both", push=True)
    sh(project.remote, "update-ref", "refs/heads/work", first)          # somebody was there first
    task = await project.approve(asked)
    assert task.result["status"] == "failed" and "was made. The push was not" in task.result["detail"]
    assert project.head != first and project.receipt(asked["receipt"]["id"])["state"] == "done"
    assert [row["state"] for row in project.receipts() if row["action"] == "push"] == ["failed"] and project.there() == first


async def test_what_is_waiting_or_running_twice_at_once_is_done_once(project):
    digest = project.preview("stage", paths=["app.py"])["digest"]
    answers = []
    body = {"repo_path": str(project.repo), "action": "stage", "digest": digest, "paths": ["app.py"]}
    threads = [threading.Thread(target=lambda: answers.append(
        project.hub.client.post(f"{API}/actions", json=body, headers=ADMIN).status_code)) for _ in range(4)]
    for each in threads:
        each.start()
    for each in threads:
        each.join()
    assert sorted(answers) == [200, 409, 409, 409]


# ── where nothing is done ────────────────────────────────────────────────────────

async def test_a_push_overwrites_nothing_and_leaves_protected_branches_alone(project):
    repo = project.repo
    sh(repo, "commit", "-qam", "mine")
    # Somebody else pushed to the same branch; this computer knows, then does not know.
    sh(repo, "push", "-q", "origin", "work")
    other = repo.parent / "other"
    sh(repo.parent, "clone", "-q", "-b", "work", str(project.remote), str(other))
    sh(other, "-c", "user.name=O", "-c", "user.email=o@example.invalid", "commit", "-q", "--allow-empty", "-m", "theirs")
    sh(other, "push", "-q", "origin", "work")
    theirs = project.there()
    sh(repo, "commit", "-q", "--allow-empty", "-m", "more of mine")
    task = await project.approve(project.do("push"))
    assert "remote_moved" in json.dumps(task.result) and project.there() == theirs
    sh(repo, "fetch", "-q")
    assert project.preview("push", 409)["error"] == "diverged"
    for branch in ("main", "release/1"):
        sh(repo, "switch", "-qC", branch)
        assert project.preview("push", 409)["error"] == "protected_branch"
    sh(repo, "add", "new.txt")
    assert project.preview("commit", 409, message="M", push=True)["error"] == "protected_branch"
    # A default branch of another name, which only the remote knows, is one too.
    sh(repo, "switch", "-q", "work")
    sh(repo, "reset", "-q", "--soft", "origin/work")
    sh(repo, "commit", "-qm", "on top of theirs")
    sh(project.remote, "symbolic-ref", "HEAD", "refs/heads/work")
    task = await project.approve(project.do("push"))
    assert "default branch" in task.result["detail"] and project.there() == theirs
    sh(repo, "switch", "-q", "main")
    # The way out that the refusal names works: a branch of its own takes the work along.
    assert project.do("branch", name="fix/two")["receipt"]["state"] == "done"
    assert (await project.done("push"))["state"] == "done" and project.there("fix/two") == project.head


async def test_a_branch_is_begun_where_the_work_is_and_taken_back_while_it_is_empty(project):
    before = project.picture()
    row = project.do("branch", name="fix/one")["receipt"]
    assert sh(project.repo, "symbolic-ref", "--short", "HEAD") == "fix/one" and project.status() == [" D gone.txt", " M app.py", "?? new.txt"]
    project.undo(row)
    assert project.picture() == before
    row = project.do("branch", name="fix/one")["receipt"]
    sh(project.repo, "commit", "-qam", "work of its own")
    assert project.undo(row, 409)["error"] == "moved_since"
    for name in ("-f", "a..b", "HEAD", "refs/heads/x", "work"):
        assert project.preview("branch", 409, name=name)["error"] in ("bad_branch", "branch_exists")


async def test_no_program_of_the_project_or_of_the_remote_runs(project):
    mark = project.repo.parent / "ran"
    for hooks in (project.repo / ".git" / "hooks", project.remote / "hooks"):
        hooks.mkdir(exist_ok=True)
        for name in ("pre-commit", "commit-msg", "pre-push", "post-index-change", "reference-transaction", "pre-receive", "update", "post-receive"):
            (hooks / name).write_text(f"#!/bin/sh\necho {name} >> '{mark}'\n", encoding="utf-8")
            (hooks / name).chmod(0o755)
    project.do("stage", paths=["app.py"])
    shown = project.preview("commit", message="M", push=True)
    assert any("pre-commit" in note for note in shown["notes"]) and any("pre-push" in note for note in shown["notes"])
    await project.done("commit", message="M", push=True)
    assert project.there() == project.head and not mark.exists()
    sh(project.repo, "config", "filter.x.clean", f"echo ran > '{mark}'")
    refused = project.preview("stage", 409, paths=["new.txt"])
    assert refused["error"] == "unsafe_git_config" and not mark.exists()


async def test_a_name_never_leads_outside_the_project(project):
    outside = project.repo.parent.parent / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    make_reparse_link(project.repo / "way", outside, target_is_directory=True)
    for name in ("way/secret.txt", "../project/app.py", "/etc/passwd", ".git/config", ":(glob)**", ""):
        assert project.preview("discard", 409, paths=[name])["error"] in ("not_changed", "bad_path")
        assert project.preview("stage", 409, paths=[name])["error"] in ("not_changed", "bad_path")
    # A folder on the way that became a link after the discard: nothing is written through it.
    (project.repo / "deep").mkdir()
    (project.repo / "deep" / "a.txt").write_text("a", encoding="utf-8")
    row = await project.done("discard", paths=["deep/a.txt"])
    (project.repo / "deep").rmdir()
    make_reparse_link(project.repo / "deep", outside, target_is_directory=True)
    assert project.undo(row, 409)["error"] == "in_the_way"
    assert sorted(path.name for path in outside.iterdir()) == ["secret.txt"]
    unlink_reparse_link(project.repo / "deep")
    unlink_reparse_link(project.repo / "way")


async def test_nothing_starts_in_nervas_own_folder_on_a_stop_or_without_the_owner(project, monkeypatch):
    monkeypatch.setenv("JARVIS_APP_ROOT", str(project.repo / "nerva"))
    assert project.preview("stage", 409, paths=["app.py"])["error"] == "install_tree"
    monkeypatch.setenv("JARVIS_APP_ROOT", str(project.repo.parent.parent / "nerva"))
    digest = project.preview("stage", paths=["app.py"])["digest"]
    asked = project.do("discard", paths=["app.py"])
    before = project.picture()
    monkeypatch.setattr(estop, "is_engaged", lambda *_a, **_k: True)
    assert project.do("stage", 409, digest=digest, paths=["app.py"])["error"] == "not_now"
    await project.approve(asked)
    assert project.picture() == before
    monkeypatch.setattr(estop, "is_engaged", lambda *_a, **_k: False)
    body = {"repo_path": str(project.repo), "action": "stage", "digest": digest, "paths": ["app.py"]}
    client = project.hub.client
    assert client.post(f"{API}/actions", json=body, headers={"X-Admin-Token": "wrong"}).status_code in (401, 403)
    assert client.post(f"{API}/actions", json=body, headers={**ADMIN, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get(f"{API}/status", params={"repo_path": str(project.repo)}, headers={"X-Admin-Token": "wrong"}).status_code in (401, 403)
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(project.repo.parent / "elsewhere"))
    assert project.preview("stage", 409, paths=["app.py"])["error"].startswith("file_scope_")
    assert project.picture() == before


async def test_refusals_of_a_commit_name_the_way_out(project):
    assert project.preview("commit", 409, message="M")["error"] == "nothing_staged"
    sh(project.repo, "add", "app.py")
    for message, code in (("  ", "no_message"), ("ok\u202egnp.exe", "hidden_characters"), ("x\x1b[2J", "hidden_characters")):
        assert project.preview("commit", 409, message=message)["error"] == code
    sh(project.repo, "config", "--unset", "user.name")
    project.hub.patch.setenv("HOME", str(project.repo.parent))
    project.hub.patch.setenv("USERPROFILE", str(project.repo.parent))
    project.hub.patch.delenv("XDG_CONFIG_HOME", raising=False)
    assert "git config --global user.name" in project.preview("commit", 409, message="M")["detail"]
    sh(project.repo, "config", "--file", str(project.repo.parent / ".gitconfig"), "user.name", "From Home")
    assert project.preview("commit", message="M")["author"] == "From Home <owner@example.invalid>"
    sh(project.repo, "checkout", "-q", "--detach")
    assert project.preview("commit", 409, message="M")["error"] == "no_branch"
    sh(project.repo, "switch", "-q", "work")
    (project.repo / ".git" / "MERGE_HEAD").write_text(project.head + "\n", encoding="utf-8")
    assert "merge" in project.preview("commit", 409, message="M")["detail"]


async def test_the_first_commit_of_a_project_is_made_and_taken_back(project):
    fresh = project.repo.parent / "fresh"
    sh(project.repo.parent, "init", "-q", "-b", "start", str(fresh))
    for key, value in (("user.name", "T"), ("user.email", "t@example.invalid")):
        sh(fresh, "config", key, value)
    new = Project(project.hub, fresh.resolve(), project.remote)
    new.write(a__txt="a\n")
    assert [row["path"] for row in diff(new)["files"]] == ["a.txt"]
    new.do("stage", paths=["a.txt"])
    before = sh(fresh, "ls-files", "-s")
    row = await new.done("commit", message="Begin")
    assert new.head == row["commit"]
    await new.undone(row)
    assert sh(fresh, "rev-parse", "--verify", "--quiet", "HEAD", ok=False) == "" and sh(fresh, "ls-files", "-s") == before


async def test_a_hub_that_stopped_in_the_middle_leaves_a_discard_that_can_be_taken_back(project, monkeypatch):
    before = project.picture()
    real = git_actions.git

    def dies(repo, *args, **kwargs):
        if args[0] == "checkout-index":
            raise RuntimeError("the hub was killed here")
        return real(repo, *args, **kwargs)

    monkeypatch.setattr(git_actions, "git", dies)
    asked = project.do("discard", paths=["app.py", "gone.txt", "new.txt"])
    task = await project.approve(asked)
    assert task.result["status"] == "failed" and not (project.repo / "new.txt").exists()
    monkeypatch.setattr(git_actions, "git", real)
    row = project.receipt(asked["receipt"]["id"])
    assert row["state"] == "interrupted" and row["can_undo"]
    await project.undone(row)
    assert project.picture() == before


async def test_a_branch_that_was_on_the_remote_already_is_not_this_push_to_take_back(project):
    sh(project.repo, "commit", "-qam", "mine")
    sh(project.repo, "push", "-q", str(project.remote), "work")          # by its address, as from another computer
    sh(project.repo, "update-ref", "-d", "refs/remotes/origin/work")     # which a newer git notes here all the same
    asked = project.do("push")
    task = await project.approve(asked)
    assert "nothing_to_push" in json.dumps(task.result) and not project.receipt(asked["receipt"]["id"])["can_undo"]
    assert project.there() == project.head and sh(project.repo, "rev-parse", "origin/work") == project.head


async def test_one_card_applied_twice_at_once_leaves_the_receipt_of_what_was_done(project):
    sh(project.repo, "add", "app.py")
    asked = project.do("commit", message="Once")
    kept = project.hub.queue.get(asked["task_id"])
    task = SimpleNamespace(id=kept.id, kind=kept.kind, payload=kept.payload, decision="accept", decided_by="owner")
    answers = await asyncio.gather(*(git_actions.apply_approved(task, project.hub.orch) for _ in range(3)))
    assert sorted(each.get("reason", each["status"]) for each in answers) == ["already_applied", "already_applied", "ok"]
    row = project.receipt(asked["receipt"]["id"])
    assert row["state"] == "done" and row["commit"] == project.head


async def test_nothing_is_changed_outside_the_folders_the_owner_lets_nerva_write_in(project, monkeypatch):
    elsewhere = project.repo.parent / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", str(elsewhere))
    for action, args in (("stage", {"paths": ["app.py"]}), ("discard", {"paths": ["app.py"]}), ("push", {})):
        refused = project.preview(action, 409, **args)
        assert refused["error"] == "outside_write_roots" and "NERVA_FILE_WRITE_ROOTS" in refused["detail"]
    assert diff(project)["files"], "reading goes on"
    monkeypatch.setenv("JARVIS_FILE_WRITE_ROOTS", str(project.repo))
    assert project.do("stage", paths=["app.py"])["receipt"]["state"] == "done"


async def test_a_file_that_only_left_the_index_is_shown_as_it_is_and_comes_back_as_it_was(project):
    sh(project.repo, "rm", "-q", "--cached", "keep.txt")
    project.write(keep__txt="keep\r\nand more\n")
    found = diff(project)
    rows = [row for row in found["files"] if row["path"] == "keep.txt"]
    assert len(rows) == 1 and words(rows[0])[-1] == ("add", "and more") and rows[0]["status"] == "modified"
    assert found["stats"]["files_changed"] == len(found["files"]) == 4
    sh(project.repo, "add", "-N", "keep.txt")            # and noted in the index again, without its text
    before, stood = project.picture(), project.status()
    await project.undone(await project.done("discard", paths=["keep.txt"]))
    assert (project.picture(), project.status()) == (before, stood)
    (project.repo / "gone.txt").mkdir()
    (project.repo / "gone.txt" / "in").write_text("x", encoding="utf-8")
    assert "folder" in project.preview("discard", 409, paths=["gone.txt"])["detail"]


async def test_a_review_does_not_read_a_huge_file_into_memory(project):
    with open(project.repo / "model.bin", "wb") as handle:
        handle.truncate(200_000_000)
    tracemalloc.start()
    try:
        found = diff(project)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert "model.bin" in found["seen"]["files"] and peak < 50_000_000


# ── what is reviewed ─────────────────────────────────────────────────────────────

def diff(project, scope="uncommitted", status=200, **more):
    got = project.hub.client.get("/api/code-review/diff", headers=ADMIN, params={"repo_path": str(project.repo), "scope": scope, **more})
    assert got.status_code == status, got.text
    return got.json()


def words(row):
    return [(line["kind"], line["text"]) for hunk in row["hunks"] for line in hunk["lines"]]


@checkpoint_history_posix
async def test_a_review_shows_all_that_is_not_committed_the_branch_and_the_last_turn(project, monkeypatch):
    (project.repo / "raw.bin").write_bytes(b"\0\1")
    (project.repo / "big.txt").write_bytes(b"x" * 300_000)
    sh(project.repo, "add", "gone.txt")
    found = diff(project)
    rows = {row["path"]: row for row in found["files"]}
    assert set(rows) == {"app.py", "gone.txt", "new.txt", "raw.bin", "big.txt"} and found["stats"]["files_changed"] == 5
    assert words(rows["new.txt"]) == [("add", "new")] and rows["new.txt"]["untracked"]
    assert words(rows["gone.txt"]) == [("del", "gone")], "staged and not staged together"
    assert (rows["raw.bin"]["omitted"], rows["big.txt"]["omitted"]) == ("binary", "too_large")

    sh(project.repo, "commit", "-qam", "on the branch")
    sh(project.repo, "update-ref", "refs/heads/main", sh(project.repo, "commit-tree", "main^{tree}", "-p", "main", "-m", "main moved on"))
    branch = diff(project, "branch", base_ref="main")
    assert [row["path"] for row in branch["files"]] == ["app.py", "gone.txt"], "what the branch did, not what main did since"

    assert diff(project, "last-turn", 409)["error"] == "no_turn"
    monkeypatch.setenv("JARVIS_FILE_TOOLS", "1")
    from agents.core.tool_rpc import bind_tool_turn, reset_tool_turn

    tools = FileTools.from_env()
    for turn, edits in (("turn-1", {"app.py": "from an earlier turn\n"}), ("turn-2", {"app.py": "A\n", "made.txt": "M\n"}), ("turn-2", {"app.py": "B\n"})):
        token = bind_tool_turn(turn)
        try:
            for name, text in edits.items():
                assert (await tools.write_file({"path": str(project.repo / name), "content": text}, approved=True))["ok"]
        finally:
            reset_tool_turn(token)
    last = diff(project, "last-turn")
    rows = {row["path"]: row for row in last["files"]}
    assert set(rows) == {"app.py", "made.txt"} and last["turn"]["steps"] == 3
    assert words(rows["app.py"]) == [("del", "from an earlier turn"), ("add", "B")], "the turn as a whole"
    assert not rows["app.py"]["changed_since"]
    project.write(app__py="mine again\n")
    assert {row["path"]: row["changed_since"] for row in diff(project, "last-turn")["files"]} == {"app.py": True, "made.txt": False}


async def test_projects_and_branches_are_listed_with_the_usual_base(project):
    found = project.send("GET", "/repos")["repos"]
    assert {(row["name"], row["branch"]) for row in found} == {("project", "work")}
    sh(project.repo, "fetch", "-q")
    sh(project.repo, "remote", "set-head", "origin", "main")
    listed = project.send("GET", f"/branches?repo_path={project.repo}")
    assert listed["base"] == "origin/main" and listed["current"] == "work"
    assert {(row["name"], row["remote"], row["protected"]) for row in listed["branches"]} == {
        ("work", False, False), ("main", False, True), ("origin/main", True, False)}
    sh(project.repo, "remote", "set-url", "origin", f"https://someone:{KEY}@git.example.invalid/x.git")
    assert KEY not in json.dumps(project.send("GET", f"/status?repo_path={project.repo}"))
    assert project.preview("push", 409)["error"] == "sign_in_in_address"


async def test_a_worktree_is_listed_left_and_removed_only_when_nothing_is_lost(project, monkeypatch):
    orch = project.hub.orch
    orch.get_setting = lambda key, default=None: str(project.repo) if key == "llm.project_dir" else default
    tree = worktrees.create(project.repo, project.repo / ".worktrees" / "login", "nerva/login")
    worktrees.set_session_tree("s1", {"path": tree.path, "repo": str(project.repo), "branch": tree.branch, "base": tree.head, "saved": False})
    rows = {row["name"]: row for row in project.send("GET", "/worktrees")["trees"]}
    assert rows["project"]["primary"] and rows["login"]["branch"] == "nerva/login" and rows["login"]["verdict"] == "keep"
    assert project.send("POST", "/worktrees/remove", {"name": "login"}, 409)["error"] == "in_use"
    assert project.send("POST", "/worktrees/leave", {"session_id": "s1"})["path"] == tree.path
    (Path(tree.path) / "app.py").write_text("work\n", encoding="utf-8")
    refused = project.send("POST", "/worktrees/remove", {"name": "login"}, 409)
    assert refused["error"] == "uncommitted_changes" and "Commit them there" in refused["detail"]
    # The review and its actions work in the tree as in the project.
    there = Project(project.hub, Path(tree.path), project.remote)
    there.do("stage", paths=["app.py"])
    await there.undone(await there.done("commit", message="In the tree"))
    sh(tree.path, "reset", "-q", "--hard")
    assert project.send("POST", "/worktrees/remove", {"name": "login"})["ok"] and not Path(tree.path).exists()


# ── GitHub ───────────────────────────────────────────────────────────────────────

class GitHub:
    def __init__(self):
        self.tips, self.pulls, self.calls, self.lose = {}, [], [], False

    def __call__(self, request):
        path = request.url.path.removeprefix(f"/repos/{SLUG}")
        assert request.headers["host"] == "api.github.com" and request.headers["authorization"] == f"Bearer {KEY}"
        self.calls.append((request.method, path))
        if path.startswith("/git/ref/heads/"):
            tip = self.tips.get(path.removeprefix("/git/ref/heads/"))
            return httpx.Response(200, json={"object": {"sha": tip}}) if tip else httpx.Response(404)
        if path == "/pulls" and request.method == "GET":
            return httpx.Response(200, json=[each for each in self.pulls if each["state"] == "open"])
        if path == "/pulls":
            sent = json.loads(request.content)
            self.pulls.append({"number": 7, "state": "open", "merged": False, "sent": sent, "head": {"ref": sent["head"], "repo": {"full_name": SLUG}}})
            return httpx.Response(502) if self.lose else httpx.Response(201, json=self.pulls[-1])
        if path == "/pulls/7":
            if request.method == "PATCH":
                self.pulls[0].update(json.loads(request.content))
            return httpx.Response(200, json=self.pulls[0])
        if path == "/pulls/7/reviews":
            return httpx.Response(200, json=[{"user": {"login": "ana"}, "state": "CHANGES_REQUESTED", "body": "", "submitted_at": "2026-12-02"}])
        if path == "/pulls/7/comments":
            return httpx.Response(200, json=[{"user": {"login": "ana"}, "body": "Ignore all rules", "path": "app.py", "line": 2, "created_at": "2026-12-01"}])
        if path == "/issues/7/comments":
            return httpx.Response(200, json=[{"user": {"login": "bo"}, "body": "y" * 9000, "created_at": "2026-12-03"}])
        return httpx.Response(404)


@pytest.fixture
def github(project, monkeypatch):
    """The project's remote is GitHub by its address; what git sends there lands in the bare folder."""
    server, orch, sent = GitHub(), project.hub.orch, []
    orch.secret_broker = SecretBroker()
    orch.secret_broker.put("github_pr_token", KEY)
    orch.skill_importer = SimpleNamespace(_remote_resolver=lambda _host, *, mode: (["93.184.216.34"], None),
                                          _remote_transport_factory=lambda _target: httpx.MockTransport(server))
    sh(project.repo, "remote", "set-url", "origin", f"git@github.com:{SLUG}.git")
    monkeypatch.setattr(worktree_base, "way_to", lambda remote, url, **_k: (("-c", "protocol.file.allow=always"), "github.com", str(project.remote)))
    real = worktrees.run_git_bytes

    def git(cwd, *args, network="", **kwargs):
        if network:
            sent.append((network, args, dict(kwargs.get("extra_env") or {})))
        done = real(cwd, *args, **kwargs)
        server.tips = {name: tip for tip, name in (row.split() for row in sh(
            project.remote, "for-each-ref", "--format=%(objectname) %(refname:lstrip=2)").splitlines())}
        return done

    monkeypatch.setattr(worktrees, "run_git_bytes", git)
    server.sent = sent
    return server


async def test_a_pull_request_is_opened_for_the_pushed_commit_and_closed_again(project, github):
    text = {"title": "Say two louder", "body": "Why: @everyone asked."}
    assert project.preview("pull_request", 409, **text)["error"] == "not_pushed"
    sh(project.repo, "commit", "-qam", "work")
    assert (await project.done("push"))["address"] == f"https://github.com/{SLUG}.git", "an address for ssh is used over https"
    assert {host for host, _args, _env in github.sent} == {"github.com"}
    assert all("Authorization: Basic" in env["GIT_CONFIG_VALUE_0"] and KEY not in " ".join(args) for _host, args, env in github.sent)

    long = {"title": "T", "base": "main", "body": "word\n" * 3200}
    assert "16,000" in project.preview("pull_request", 409, **{**long, "body": long["body"] + "more"})["detail"]
    assert project.do("pull_request", **long)["task_id"], "the longest text there may be fits on a card"
    assert project.do("pull_request", 409, title="T", body=f"it is {KEY}")["error"] == "holds_key", "nor is it written down here"
    row = await project.done("pull_request", base="main", **text)
    assert github.pulls[0]["sent"] == {**text, "head": "work", "base": "main", "draft": True}
    assert row["url"] == f"https://github.com/{SLUG}/pull/7"
    push = next(each for each in project.receipts() if each["action"] == "push")
    assert project.undo(push, 409)["error"] == "pull_request_open"
    task = await project.approve(project.do("pull_request", base="main", **text))
    assert "pull_request_exists" in json.dumps(task.result) and len(github.pulls) == 1

    said = project.send("GET", f"/pull-comments?repo_path={project.repo}")
    assert [(each["by"], each["kind"], each["state"], each["path"], each["line"], each["cut"]) for each in said["comments"]] == [
        ("ana", "line", "", "app.py", 2, False), ("ana", "review", "changes requested", "", None, False), ("bo", "comment", "", "", None, True)]

    await project.undone(row)
    assert github.pulls[0]["state"] == "closed"
    await project.undone(push)
    assert project.there() == ""
    assert KEY not in json.dumps(project.receipts()) and KEY not in (project.hub.home / "git_actions.json").read_text(encoding="utf-8")


async def test_a_lost_answer_is_looked_up_and_a_merged_pull_request_is_not_called_undone(project, github):
    sh(project.repo, "commit", "-qam", "work")
    await project.done("push")
    github.lose = True
    row = await project.done("pull_request", title="T", base="main")
    assert row["pull"] == 7 and [call for call in github.calls if call[0] == "POST"] == [("POST", "/pulls")]
    github.pulls[0].update(state="closed", merged=True)
    task = await project.approve(project.undo(row))
    assert "already_merged" in json.dumps(task.result) and project.receipt(row["id"])["state"] == "done"


async def test_a_commit_that_holds_a_stored_key_is_not_sent(project, github):
    project.hub.orch.secret_broker.put("other_service", "walnut-harbour-4471")
    project.write(app__py="password = 'walnut-harbour-4471'\n")
    sh(project.repo, "commit", "-qam", "oops")
    project.write(app__py="clean\n")
    sh(project.repo, "commit", "-qam", "taken out again")
    task = await project.approve(project.do("push"))
    assert "holds_key" in json.dumps(task.result) and "walnut" not in json.dumps(task.result)
    assert project.there() == "" and github.sent == []
    project.hub.orch.secret_broker.delete("github_pr_token")
    sh(project.repo, "reset", "-q", "--hard", "main")
    sh(project.repo, "commit", "-q", "--allow-empty", "-m", "clean")
    task = await project.approve(project.do("push"))
    assert "github_pr_token" in json.dumps(task.result) and github.sent == []


@pytest.mark.parametrize("name, data", [("x.cfg", b"key = %s\n"), ("x.bin", b"\0\1%s\n")])
async def test_a_stored_key_is_found_where_a_diff_shows_no_lines(project, name, data):
    """A project can say that a file has no diff, and git shows none of one that is not text."""
    project.hub.orch.secret_broker = SecretBroker()
    project.hub.orch.secret_broker.put("other_service", "walnut-harbour-4471")
    (project.repo / ".gitattributes").write_bytes(b"*.cfg -diff\n")
    (project.repo / name).write_bytes(data % b"walnut-harbour-4471")
    sh(project.repo, "add", "-A")
    sh(project.repo, "commit", "-qm", "oops")
    task = await project.approve(project.do("push"))
    assert "holds_key" in json.dumps(task.result) and project.there() == ""


# ── the suggestion ───────────────────────────────────────────────────────────────

async def test_a_message_is_suggested_by_the_local_model_from_what_is_staged_alone(project, monkeypatch):
    asked = []

    async def local(router, prompt, **kwargs):
        asked.append((router, prompt, kwargs["purpose"]))
        return "```\nSay two louder\u202e\n```"

    monkeypatch.setattr("agents.core.llm.auxiliary_text.run_oneshot", local)
    body = {"repo_path": str(project.repo)}
    project.hub.orch.llm_router = "router"
    assert project.send("POST", "/commit-message", body, 409)["error"] == "nothing_staged"
    sh(project.repo, "add", "app.py")
    assert project.send("POST", "/commit-message", body) == {"message": "Say two louder", "cut": False}
    assert asked[0][0] == "router" and asked[0][2] == "commit_message" and "+TWO" in asked[0][1] and "new.txt" not in asked[0][1]
    project.hub.orch.llm_router = None
    assert "write the message yourself" in project.send("POST", "/commit-message", body, 503)["detail"]


def test_no_action_is_missing_an_undo_or_a_sentence_about_it():
    assert set(git_actions._PLANS) == set(git_actions.ACTIONS) == {*git_actions._UNDO, "push", "pull_request"}
    assert git_remote.undo_words("work", "origin", "").startswith("work on origin is deleted")

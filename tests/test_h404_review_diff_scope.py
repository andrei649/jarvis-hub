"""/review (H404): the diff handed to the reviewer holds only files its own read tools would open.

The reviewer's file tools are confined to the checkout and refuse a secret-looking name
(``.env``, a key file). The diff the hub collects for it must follow the same rule, whatever
the change looks like: edited, deleted, on another branch, behind a file that became a folder,
an embedded repository or a link.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import review_command, worktrees
from agents.core.commands import Principal, build_default_registry
from agents.core.file_tools import FileScope, FileScopeError

OLD = "amber-lantern-old"
NEW = "amber-lantern-new"
PLAIN = "uncommitted changes against HEAD"
OWNER = Principal(channel="web", admin=True)
LEFT_OUT = "1 changed file left out: secret-looking, outside the checkout or not safe to show alone"
_IDENTITY = ("-c", "user.email=dev@example.invalid", "-c", "user.name=Dev", "-c", "commit.gpgsign=false")


def _git(path: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=path, check=True, capture_output=True, text=True, timeout=30)
    return result.stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _commit(repo: Path, message: str = "change") -> None:
    _git(repo, "add", "-A")
    _git(repo, *_IDENTITY, "commit", "-q", "-m", message)


@pytest.fixture
def project(tmp_path):
    """A repository with a tracked ``.env`` and one source file, both committed."""
    repo = tmp_path / "project"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _write(repo / ".env", f"SERVICE_TOKEN={OLD}\n")
    _write(repo / "app.py", "x = 1\n")
    _commit(repo, "base")
    return repo


def _no_secret(*texts: str) -> None:
    for text in texts:
        assert OLD not in text and NEW not in text


def test_a_tracked_env_file_never_reaches_the_reviewer(project):
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    _write(project / "app.py", "x = 2\n")

    label, diff = review_command.collect_diff(project)

    goal, brief = review_command.build_task([{"role": "user", "content": "look"}], "", label, diff)
    _no_secret(label, diff, brief)
    assert "-x = 1" in diff and "+x = 2" in diff
    assert ".env" not in diff
    assert label == f"{PLAIN}; {LEFT_OUT}"
    assert "+x = 2" in brief and "1 changed file left out" in brief


@pytest.mark.parametrize("name", [
    ".env", "config/.env.production", "deploy/id_rsa", "certs/server.pem", "service_token.txt",
    ".aws/config", "secrets/app.yaml",
])
def test_the_diff_leaves_out_what_the_reviewers_read_tool_refuses(project, name):
    _write(project / name, f"value: {OLD}\n")
    _commit(project)
    _write(project / name, f"value: {NEW}\n")
    _write(project / "app.py", "x = 2\n")
    with pytest.raises(FileScopeError):
        FileScope([project]).resolve(name)

    label, diff = review_command.collect_diff(project)

    _no_secret(label, diff)
    assert "+x = 2" in diff and "1 changed file left out" in label


@pytest.mark.parametrize("staged", [False, True])
def test_a_deleted_secret_file_does_not_show_its_old_content(project, staged):
    if staged:
        _git(project, "rm", "-q", ".env")
    else:
        (project / ".env").unlink()
    _write(project / "app.py", "x = 2\n")

    label, diff = review_command.collect_diff(project)

    _no_secret(label, diff)
    assert "+x = 2" in diff and "1 changed file left out" in label


def test_a_branch_review_leaves_the_secret_file_out_too(project):
    _git(project, "checkout", "-q", "-b", "feature")
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    _write(project / "app.py", "x = 2\n")
    _commit(project)
    _git(project, "checkout", "-q", "main")

    label, diff = review_command.collect_diff(project, "feature")

    _no_secret(label, diff)
    assert "+x = 2" in diff
    assert label.startswith("branch feature against its merge base with HEAD; 1 changed file left out")


def test_only_secret_files_changed_gives_no_diff_and_says_why(project):
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")

    label, reason = review_command.collect_diff(project)

    _no_secret(label, reason)
    assert label == ""
    assert "1 changed file left out" in reason and "only the conversation is reviewed" in reason


def test_a_clean_tree_and_a_plain_change_are_reported_as_before(project):
    assert review_command.collect_diff(project) == ("", f"there are no {PLAIN}")
    _write(project / "app.py", "x = 2\n")
    label, diff = review_command.collect_diff(project)
    assert label == PLAIN
    assert diff.startswith("diff --git a/app.py b/app.py\n") and diff.endswith("-x = 1\n+x = 2\n")


@pytest.mark.parametrize("now_a_folder", [True, False])
def test_a_file_folder_swap_does_not_bring_a_secret_file_back(project, now_a_folder):
    # The pathspec "cfg" also matches "cfg/.env": a file that became a folder (or the reverse)
    # must not bring the folder's .env back into the diff.
    cfg = project / "cfg"
    if now_a_folder:
        _write(cfg, "plain = old\n")
    else:
        _write(cfg / ".env", f"CFG_TOKEN={OLD}\n")
        _write(cfg / "tool.py", "y = 1\n")
    _commit(project)
    if now_a_folder:
        cfg.unlink()
        _write(cfg / ".env", f"CFG_TOKEN={NEW}\n")
        _write(cfg / "tool.py", "y = 1\n")
    else:
        shutil.rmtree(cfg)
        _write(cfg, "plain = new\n")
    _write(project / "app.py", "x = 2\n")
    _git(project, "add", "-A")

    label, diff = review_command.collect_diff(project)

    _no_secret(label, diff)
    assert "+x = 2" in diff
    assert ("+y = 1" if now_a_folder else "-y = 1") in diff      # the folder's ordinary file is still reviewed
    assert "2 changed files left out" in label


def test_a_folder_that_became_an_embedded_repository_does_not_show_its_secret_file(project):
    vendor = project / "vendor"
    _write(vendor / ".env", f"VENDOR_TOKEN={OLD}\n")
    _write(vendor / "lib.txt", "lib = 1\n")
    _commit(project)
    _git(project, "rm", "-q", "-r", "--cached", "vendor")
    shutil.rmtree(vendor)
    vendor.mkdir()
    _git(vendor, "init", "-q", "-b", "main")
    _write(vendor / ".env", f"VENDOR_TOKEN={NEW}\n")
    _commit(vendor, "inner")
    _git(project, "add", "vendor")          # a gitlink where the folder was
    _write(project / "app.py", "x = 2\n")

    label, diff = review_command.collect_diff(project)

    _no_secret(label, diff)
    assert "+x = 2" in diff and "-lib = 1" in diff


def _symlink_or_skip(link: Path, target: str) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create symlinks")


def test_a_secret_file_replaced_by_a_link_does_not_show_its_old_content(project):
    # The path now resolves to an ordinary file, but the diff still carries what the name held.
    _write(project / "notes.txt", "notes\n")
    _commit(project)
    (project / ".env").unlink()
    _symlink_or_skip(project / ".env", "notes.txt")
    _write(project / "app.py", "x = 2\n")

    label, diff = review_command.collect_diff(project)

    _no_secret(label, diff)
    assert "+x = 2" in diff and "1 changed file left out" in label


def test_a_tracked_link_out_of_the_checkout_is_left_out(project):
    if _git(project, "config", "--default", "true", "--get", "core.symlinks") != "true":
        pytest.skip("this checkout does not keep symlinks")
    _write(project.parent / "outside-one.txt", "one\n")
    _write(project.parent / "outside-two.txt", "two\n")
    _symlink_or_skip(project / "shortcut", "../outside-one.txt")
    _commit(project)
    (project / "shortcut").unlink()
    os.symlink("../outside-two.txt", project / "shortcut")
    _write(project / "app.py", "x = 2\n")

    label, diff = review_command.collect_diff(project)

    assert "+x = 2" in diff and "shortcut" not in diff
    assert "1 changed file left out" in label


def test_names_git_would_read_as_patterns_are_diffed_literally(project):
    names = ["notes [draft].py", "two words.py", "naïve.py", "-dash.py", "deep/in side/mod.py"]
    for name in names:
        _write(project / name, "v = 1\n")
    _write(project / "notes d.py", "other = 1\n")           # "[draft]" as a pattern would match this one
    _commit(project)
    for index, name in enumerate(names):
        _write(project / name, f"v = {index + 10}\n")

    label, diff = review_command.collect_diff(project)

    assert label == PLAIN
    for index in range(len(names)):
        assert f"+v = {index + 10}" in diff
    assert "other" not in diff


def test_a_rename_is_still_shown_as_a_rename(project):
    body = "".join(f"line {n}\n" for n in range(40))
    _write(project / "module.py", body)
    _commit(project)
    _git(project, "mv", "module.py", "renamed.py")
    _write(project / "renamed.py", body + "added = 1\n")
    _git(project, "add", "-A")

    label, diff = review_command.collect_diff(project)

    assert label == PLAIN
    assert "rename from module.py" in diff and "rename to renamed.py" in diff and "+added = 1" in diff


def test_a_git_warning_does_not_hide_or_mangle_a_changed_file(project):
    # With autocrlf on, git warns on stderr about every LF file it reads; the warning must not
    # be read as part of a file name.
    _git(project, "config", "core.autocrlf", "true")
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    _write(project / "app.py", "x = 2\n")

    label, diff = review_command.collect_diff(project)

    _no_secret(label, diff)
    assert "+x = 2" in diff and diff.startswith("diff --git a/app.py b/app.py\n")
    assert label == f"{PLAIN}; {LEFT_OUT}"


def test_too_many_changed_names_are_cut_and_counted(project, monkeypatch):
    for name in ("a.py", "b.py", "c.py"):
        _write(project / name, "v = 1\n")
    _commit(project)
    for name in ("a.py", "b.py", "c.py"):
        _write(project / name, f"v = '{name}'\n")
    # ".env" sorts first and is refused; then one name fits (4 characters, the literal prefix and a space).
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    monkeypatch.setattr(review_command, "MAX_PATHSPEC_CHARS", 20)

    label, diff = review_command.collect_diff(project)

    assert "+v = 'a.py'" in diff and "b.py" not in diff and "c.py" not in diff
    assert label == f"{PLAIN}; {LEFT_OUT}; 2 more left out: too many for one diff"
    _no_secret(label, diff)


def test_a_folder_name_is_not_shown_when_its_files_were_never_checked(project, monkeypatch):
    # "a.py" and "cfg" fit; the secret file below "cfg" is past the cut, so "cfg" stays out as well.
    cfg = project / "cfg"
    _write(cfg, "plain = old\n")
    _write(project / "a.py", "v = 1\n")
    _commit(project)
    cfg.unlink()
    _write(cfg / "deep" / ".env", f"DEEP_TOKEN={NEW}\n")
    _write(cfg / "deep" / "zz.txt", "zz\n")
    _write(project / "a.py", "v = 2\n")
    _git(project, "add", "-A")
    monkeypatch.setattr(review_command, "MAX_PATHSPEC_CHARS", 30)

    label, diff = review_command.collect_diff(project)

    assert "+v = 2" in diff and "plain" not in diff and "zz" not in diff
    assert label == f"{PLAIN}; {LEFT_OUT}; 2 more left out: too many for one diff"
    _no_secret(label, diff)


def test_a_file_that_becomes_a_folder_while_the_diff_is_read_gives_no_diff(project, monkeypatch):
    cfg = project / "cfg"
    _write(cfg, "plain = old\n")
    _commit(project)
    _write(cfg, "plain = new\n")
    real = worktrees.run_git
    calls = []

    def racing(cwd, *args, **kwargs):
        result = real(cwd, *args, **kwargs)
        if "diff" in args:
            calls.append(args)
            if len(calls) == 1:            # right after the first diff command: the swap
                cfg.unlink()
                _write(cfg / ".env", f"CFG_TOKEN={NEW}\n")
                _git(project, "add", "-A")
        return result

    monkeypatch.setattr(worktrees, "run_git", racing)

    label, reason = review_command.collect_diff(project)

    assert calls and label == ""
    assert "only the conversation is reviewed" in reason
    _no_secret(reason)


def test_a_list_of_changed_files_too_long_to_read_gives_no_diff(project, monkeypatch):
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    _write(project / "app.py", "x = 2\n")
    real = worktrees.run_git

    def bounded(cwd, *args, **kwargs):
        if "--name-only" in args:
            kwargs["limit"] = 4
        return real(cwd, *args, **kwargs)

    monkeypatch.setattr(worktrees, "run_git", bounded)

    label, reason = review_command.collect_diff(project)

    _no_secret(label, reason)
    assert label == "" and "too many files to list" in reason


def test_git_stderr_can_be_kept_out_of_the_output(project):
    noisy = worktrees.run_git(project, "rev-parse", "--verify", "refs/heads/absent")
    quiet = worktrees.run_git(project, "rev-parse", "--verify", "refs/heads/absent", merge_stderr=False)
    assert noisy.returncode and quiet.returncode
    assert "fatal" in noisy.stdout and quiet.stdout == ""


class _Memory:
    def __init__(self, turns):
        self.turns = turns

    async def get_history(self, session):
        return list(self.turns)


class _Reviewers:
    """Stands in for the sub-agent manager: records the brief, never runs a model."""

    def __init__(self):
        self.briefs: list[str] = []
        self.options: list[dict] = []

    async def spawn(self, task, **kwargs):
        self.briefs.append(task)
        self.options.append(kwargs)
        return {"ok": True, "id": "sub-1", "status": "done", "result": {"output": "1. low app.py:1. Verdict: fine."}}

    async def spawn_background(self, task, **kwargs):
        self.briefs.append(task)
        self.options.append(kwargs)
        return {"ok": True, "id": "sub-2", "status": "running"}


@pytest.mark.parametrize("args", ["--wait", ""])
async def test_the_review_command_briefs_the_reviewer_without_the_secret_file(project, monkeypatch, args):
    monkeypatch.setattr(worktrees, "sessions_path", lambda: project.parent / "state" / "sessions.json")
    monkeypatch.setattr(review_command, "_approval_mode_off", lambda orch: False)
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    _write(project / "app.py", "x = 2\n")
    reviewers = _Reviewers()
    settings = {"llm.project_dir": str(project)}
    orch = SimpleNamespace(subagents=reviewers, session_id="s1", get_setting=lambda k, d=None: settings.get(k, d),
                           memory=_Memory([{"role": "user", "content": "bump x"},
                                           {"role": "assistant", "content": "I set x to 2 in app.py"}]))

    reply = await review_command.review_command(SimpleNamespace(orch=orch, args=args))

    (brief,) = reviewers.briefs
    _no_secret(brief, reply)
    assert "+x = 2" in brief and "1 changed file left out" in brief
    assert reviewers.options[0]["read_only"] is True
    assert Path(reviewers.options[0]["confine"]) == project.resolve()
    assert LEFT_OUT in reply   # the owner is told too


async def test_a_diff_shown_in_the_chat_does_not_bring_the_secret_file_to_the_reviewer(project, monkeypatch):
    # The /diff reply is kept as a turn, and the brief quotes the last turns.
    monkeypatch.setattr(worktrees, "sessions_path", lambda: project.parent / "state" / "sessions.json")
    monkeypatch.setattr(review_command, "_approval_mode_off", lambda orch: False)
    _write(project / ".env", f"SERVICE_TOKEN={NEW}\n")
    _write(project / "app.py", "x = 2\n")
    reviewers, memory = _Reviewers(), _Memory([])
    settings = {"llm.project_dir": str(project)}
    orch = SimpleNamespace(subagents=reviewers, session_id="s1", get_setting=lambda k, d=None: settings.get(k, d),
                           memory=memory)
    shown = await build_default_registry().dispatch("/diff all", orch=orch, principal=OWNER)
    memory.turns = [{"role": "user", "content": "/diff all"}, {"role": "assistant", "content": shown.reply}]

    await review_command.review_command(SimpleNamespace(orch=orch, args="--wait"))

    (brief,) = reviewers.briefs
    assert brief.count("+x = 2") == 2               # once in the quoted reply, once in the review's own diff
    _no_secret(shown.reply, brief)

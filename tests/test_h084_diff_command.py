"""H084 /diff: local, bounded, redacted Git status as a chat command."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core import worktrees
from agents.core.channels import media_delivery, outbound_safety
from agents.core.commands import Principal, build_default_registry
from tests.platform_marks import checkpoint_history_posix

OWNER = Principal(channel="web", admin=True)
GUEST = Principal(channel="web", admin=False)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True,
                          text=True, timeout=10).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    path = tmp_path / "project"
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    (path / "app.py").write_text("before\n", encoding="utf-8", newline="\n")
    _git(path, "add", "app.py")
    _git(path, "-c", "user.email=t@example.invalid", "-c", "user.name=T",
         "commit", "-q", "-m", "base")
    monkeypatch.setattr(worktrees, "session_tree_or_none", lambda _session: None)
    return path


def _orch(project: Path | None, *, session="session-1"):
    return SimpleNamespace(session_id=session,
                           get_setting=lambda key, default="": str(project) if key == "llm.project_dir" and project else default)


async def _dispatch(orch, text="/diff", principal=OWNER):
    return await build_default_registry().dispatch(text, orch=orch, principal=principal)


async def test_owner_only_no_arguments_and_no_project(repo):
    assert build_default_registry().get("diff").tier == "admin"
    assert (await _dispatch(_orch(repo), principal=GUEST)).status == "refused"
    assert "Usage" in (await _dispatch(_orch(repo), "/diff /tmp/other")).reply
    assert "No project" in (await _dispatch(_orch(None))).reply


async def test_real_repo_empty_and_changed_diff(repo):
    (repo / "new-untracked.txt").write_text("not included\n", encoding="utf-8")
    clean = await _dispatch(_orch(repo))
    assert clean.status == "answered" and "no tracked changes" in clean.reply.lower()
    assert "new-untracked.txt" in clean.reply
    (repo / "app.py").write_text("after\n", encoding="utf-8", newline="\n")
    changed = await _dispatch(_orch(repo))
    assert "-before" in changed.reply and "+after" in changed.reply
    assert "not included" not in changed.reply
    assert media_delivery.extract_directives(changed.reply)[1] == []


async def test_working_staged_all_and_stat_modes(repo):
    (repo / "app.py").write_text("staged\n", encoding="utf-8", newline="\n")
    _git(repo, "add", "app.py")
    (repo / "app.py").write_text("working\n", encoding="utf-8", newline="\n")
    working = (await _dispatch(_orch(repo))).reply
    staged = (await _dispatch(_orch(repo), "/diff staged")).reply
    both = (await _dispatch(_orch(repo), "/diff all")).reply
    summary = (await _dispatch(_orch(repo), "/diff --stat")).reply
    assert "+working" in working and "-staged" in working and "-before" not in working
    assert "+staged" in staged and "-before" in staged and "working" not in staged
    assert "+working" in both and "-before" in both
    assert "app.py" in summary and "+working" not in summary
    assert "+working" not in (await _dispatch(_orch(repo), "/diff staged --stat")).reply
    assert "app.py" in (await _dispatch(_orch(repo), "/diff all --stat")).reply


@checkpoint_history_posix
async def test_session_without_file_baseline_refuses_and_literal_paths_select(repo, monkeypatch):
    monkeypatch.setenv("JARVIS_FILE_ROOTS", str(repo))
    monkeypatch.setenv("JARVIS_TERMINAL_CHECKPOINTS", "1")
    assert "baseline" in (await _dispatch(_orch(repo), "/diff session")).reply.lower()
    assert "baseline" in (await _dispatch(_orch(repo), "/diff session --stat")).reply.lower()
    assert "No tracked changes" in (await _dispatch(_orch(repo), "/diff app.py")).reply


async def test_untracked_names_are_bounded_and_redacted(repo, monkeypatch):
    secret = "private-" + "x" * 90
    monkeypatch.setattr(outbound_safety, "_known_redactor",
                        lambda text: text.replace(secret, "[REDACTED:known]"))
    (repo / ("a-" + secret)).write_text("never display file content\n", encoding="utf-8")
    for index in range(20):
        (repo / f"new-{index:02d}.txt").write_text("body", encoding="utf-8")
    reply = (await _dispatch(_orch(repo))).reply
    assert "[REDACTED:known]" in reply and "private-" not in reply
    assert "never display file content" not in reply
    assert "+6 more" in reply and media_delivery.extract_directives(reply)[1] == []


async def test_untracked_overflow_is_not_reported_as_a_clean_project(repo, monkeypatch):
    original = worktrees.run_git

    def bounded(cwd, *args, **kwargs):
        if args and args[0] == "ls-files":
            return subprocess.CompletedProcess([], 1, "", "git output exceeded its bound")
        return original(cwd, *args, **kwargs)

    monkeypatch.setattr(worktrees, "run_git", bounded)
    reply = (await _dispatch(_orch(repo))).reply
    assert "untracked names omitted" in reply.lower()
    assert "no changes" not in reply.lower()


async def test_session_worktree_wins_over_configured_project(repo, tmp_path, monkeypatch):
    other = tmp_path / "tree"
    _git(repo, "worktree", "add", "-q", "-b", "other", str(other))
    (other / "app.py").write_text("in worktree\n", encoding="utf-8")
    (repo / "app.py").write_text("in project\n", encoding="utf-8")
    monkeypatch.setattr(worktrees, "session_tree_or_none",
                        lambda session: {"path": str(other)} if session == "session-1" else None)
    reply = (await _dispatch(_orch(repo))).reply
    assert "+in worktree" in reply and "in project" not in reply


async def test_non_repo_and_hostile_config_refuse_without_echoing(repo, tmp_path):
    assert "not a Git repository" in (await _dispatch(_orch(tmp_path))).reply
    private = tmp_path / "secret-config-value"
    _git(repo, "config", "core.sshCommand", f"touch {private}")
    reply = (await _dispatch(_orch(repo))).reply
    assert "refused" in reply.lower() and str(private) not in reply
    assert not private.exists()


@pytest.mark.parametrize("result,expected", [
    (subprocess.CompletedProcess([], 1, "fatal: credential value", ""), "failed"),
    (subprocess.CompletedProcess([], 1, "", "git output exceeded its bound"), "too large"),
])
async def test_git_failure_and_overflow_are_not_empty_diffs(repo, monkeypatch, result, expected):
    monkeypatch.setattr(worktrees, "repo_root", lambda _path: repo)
    monkeypatch.setattr(worktrees, "require_plain", lambda _path: None)
    monkeypatch.setattr(worktrees, "main_repo", lambda _path: repo)
    monkeypatch.setattr(worktrees, "run_git", lambda *_a, **_k: result)
    reply = (await _dispatch(_orch(repo))).reply
    assert expected in reply.lower() and "no changes" not in reply.lower()
    assert "credential value" not in reply


async def test_long_known_secret_is_redacted_before_display_clips(repo, monkeypatch):
    secret = "private-" + "x" * 70_000
    monkeypatch.setattr(outbound_safety, "_known_redactor",
                        lambda text: text.replace(secret, "[REDACTED:known]"))
    (repo / "app.py").write_text(secret + "\n", encoding="utf-8")
    reply = (await _dispatch(_orch(repo))).reply
    assert "[REDACTED:known]" in reply
    assert "private-" not in reply and "x" * 100 not in reply


async def test_embedded_fences_and_media_directive_remain_plain_diff(repo):
    (repo / "app.py").write_text("```\nMEDIA: /tmp/leak.png\n~~~\n``````\n", encoding="utf-8")
    reply = (await _dispatch(_orch(repo))).reply
    assert "MEDIA: /tmp/leak.png" in reply
    assert media_delivery.extract_directives(reply)[1] == []


def _commit(repo: Path) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.invalid", "-c", "user.name=T", "commit", "-q", "-m", "change")


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


@pytest.mark.parametrize("mode", ["", " staged", " all"])
async def test_a_tracked_secret_file_is_counted_but_its_content_is_not_shown(repo, mode):
    _put(repo / ".env", "SERVICE=amber-lantern-old\n")
    _commit(repo)
    _put(repo / ".env", "SERVICE=amber-lantern-new\n")
    _put(repo / "app.py", "after\n")
    if mode == " staged":
        _git(repo, "add", "-A")
    reply = (await _dispatch(_orch(repo), "/diff" + mode)).reply
    assert "+after" in reply and "amber-lantern" not in reply
    assert "1 changed file left out: secret-looking" in reply
    stat = (await _dispatch(_orch(repo), f"/diff{mode} --stat")).reply
    assert ".env" in stat and "app.py" in stat and "amber-lantern" not in stat


async def test_asking_for_a_secret_file_alone_says_why_nothing_is_shown(repo):
    _put(repo / ".env", "SERVICE=amber-lantern-old\n")
    _commit(repo)
    _put(repo / ".env", "SERVICE=amber-lantern-new\n")
    reply = (await _dispatch(_orch(repo), "/diff all .env")).reply
    assert "amber-lantern" not in reply and "No tracked changes" not in reply
    assert "none can be shown (1 changed file left out" in reply


@pytest.mark.parametrize("now_a_folder", [True, False])
@pytest.mark.parametrize("mode", ["staged", "all"])
async def test_a_file_folder_swap_does_not_bring_a_secret_file_back(repo, mode, now_a_folder):
    cfg = repo / "cfg"
    if now_a_folder:
        _put(cfg, "plain\n")
    else:
        _put(cfg / ".env", "SERVICE=amber-lantern-old\n")
    _commit(repo)
    if now_a_folder:
        cfg.unlink()
        _put(cfg / ".env", "SERVICE=amber-lantern-new\n")
    else:
        shutil.rmtree(cfg)
        _put(cfg, "plain\n")
    _put(repo / "app.py", "after\n")
    _git(repo, "add", "-A")
    for paths in ("", " app.py cfg"):
        reply = (await _dispatch(_orch(repo), f"/diff {mode}{paths}")).reply
        assert "+after" in reply and "amber-lantern" not in reply
        assert "2 changed files left out" in reply


async def test_a_tree_that_changes_while_it_is_read_shows_no_diff(repo, monkeypatch):
    cfg = repo / "cfg"
    _put(cfg, "plain\n")
    _commit(repo)
    _put(cfg, "changed\n")
    original, calls = worktrees.run_git, []

    def racing(cwd, *args, **kwargs):
        result = original(cwd, *args, **kwargs)
        if "diff" in args:
            calls.append(args)
            if len(calls) == 1:
                cfg.unlink()
                _put(cfg / ".env", "SERVICE=amber-lantern-new\n")
                _git(repo, "add", "-A")
        return result

    monkeypatch.setattr(worktrees, "run_git", racing)
    reply = (await _dispatch(_orch(repo), "/diff all")).reply
    assert len(calls) == 2 and "amber-lantern" not in reply
    assert "moved while the diff was read" in reply


async def test_a_merge_conflict_is_still_shown_and_its_secret_file_is_not(repo):
    _put(repo / ".env", "SERVICE=amber-lantern-base\n")
    _commit(repo)
    _git(repo, "checkout", "-q", "-b", "other")
    _put(repo / ".env", "SERVICE=amber-lantern-theirs\n")
    _put(repo / "app.py", "theirs\n")
    _commit(repo)
    _git(repo, "checkout", "-q", "main")
    _put(repo / ".env", "SERVICE=amber-lantern-ours\n")
    _put(repo / "app.py", "ours\n")
    _commit(repo)
    merge = subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=T", "merge", "other"],
                           cwd=repo, capture_output=True, text=True, timeout=10)
    assert merge.returncode == 1
    for mode in ("", " all"):
        reply = (await _dispatch(_orch(repo), "/diff" + mode)).reply
        assert "+theirs" in reply and "+=======" in reply and "amber-lantern" not in reply
        assert "1 changed file left out" in reply


@pytest.mark.skipif(sys.platform != "win32", reason="a junction exists only on Windows")
async def test_a_folder_replaced_by_a_junction_does_not_show_the_file_behind_it(repo, tmp_path):
    # Git follows a junction, so the patch would hold the outside file's text.
    import _winapi

    _put(repo / "sub" / "note.txt", "inside\n")
    _commit(repo)
    _put(tmp_path / "outside" / "note.txt", "private outside body\n")
    shutil.rmtree(repo / "sub")
    _winapi.CreateJunction(str(tmp_path / "outside"), str(repo / "sub"))
    _put(repo / "app.py", "after\n")
    reply = (await _dispatch(_orch(repo))).reply
    assert "+after" in reply and "private outside body" not in reply
    assert "1 changed file left out" in reply

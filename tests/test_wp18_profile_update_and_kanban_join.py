"""WP-18 Dec 3–4 Hermes review slices:
1. Named JARVIS_PROFILE isolation for skills/ and souls/ (included in profile backups).
2. Installation-scoped update channel and persisted interrupted fetch across profiles.
3. Kanban waiting-task owner-join provenance (execution_mode='owner_joined').
"""
from __future__ import annotations

import os
import subprocess
import tarfile
import time
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from agents.core import backup, hub_update, paths, soul_edit
from agents.core.kanban import dashboard_api
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.skills import loader as skill_loader


def _git_run(cwd: Path, *args: str) -> None:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(cwd.parent),
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True)


def _kanban_client(home: Path, *, profile: str = "owner", board: str = "default") -> TestClient:
    app = FastAPI()

    async def scope():
        with kanban_scope(KanbanContext(home=home, profile=profile, board=board, can_mutate=True)):
            yield

    app.include_router(dashboard_api.router, prefix="/api/kanban", dependencies=[Depends(scope)])
    return TestClient(app)


def test_named_profiles_isolate_skills_and_souls_and_archive_them_in_backups(tmp_path, monkeypatch):
    shared_home = tmp_path / "NervaHome"
    monkeypatch.delenv("JARVIS_HOME", raising=False)
    monkeypatch.delenv("JARVIS_MEMORY_DIR", raising=False)
    monkeypatch.setenv("JARVIS_USER_HOME", str(shared_home))

    # Default profile keeps shared <user_home>/{skills,souls}.
    monkeypatch.delenv("JARVIS_PROFILE", raising=False)
    assert paths.user_skills_dir() == shared_home / "skills"
    assert paths.user_souls_dir() == shared_home / "souls"
    assert paths.user_skills_dir({"JARVIS_USER_HOME": str(shared_home), "JARVIS_PROFILE": "default"}) == shared_home / "skills"

    # Invalid profile fails closed instead of falling back to shared skills/souls.
    with pytest.raises(RuntimeError, match="JARVIS_PROFILE"):
        paths.user_skills_dir({"JARVIS_USER_HOME": str(shared_home), "JARVIS_PROFILE": "../escape"})
    with pytest.raises(RuntimeError, match="JARVIS_PROFILE"):
        paths.user_souls_dir({"JARVIS_USER_HOME": str(shared_home), "JARVIS_PROFILE": "Bad Name"})

    # Two named profiles sharing one JARVIS_USER_HOME never overwrite each other's skills or souls.
    monkeypatch.setenv("JARVIS_PROFILE", "alpha")
    alpha_root = paths.data_root()
    paths.ensure_user_home()
    assert skill_loader._writable_skills_dir() == alpha_root / "skills"
    alpha_skill = alpha_root / "skills" / "triage_notes" / "SKILL.md"
    alpha_skill.parent.mkdir(parents=True, exist_ok=True)
    alpha_skill.write_text("# triage_notes\nAlpha version\n", encoding="utf-8")
    alpha_soul, _ = soul_edit.overlay_path("jarvis")
    assert alpha_soul == alpha_root / "souls" / "jarvis" / "SOUL.local.md"
    alpha_soul.parent.mkdir(parents=True, exist_ok=True)
    alpha_soul.write_text("Alpha Jarvis persona\n", encoding="utf-8")

    monkeypatch.setenv("JARVIS_PROFILE", "beta")
    beta_root = paths.data_root()
    assert beta_root != alpha_root
    assert paths.user_skills_dir() == beta_root / "skills"
    assert paths.user_souls_dir() == beta_root / "souls"
    assert not (beta_root / "skills" / "triage_notes" / "SKILL.md").exists()
    beta_skill = beta_root / "skills" / "triage_notes" / "SKILL.md"
    beta_skill.parent.mkdir(parents=True, exist_ok=True)
    beta_skill.write_text("# triage_notes\nBeta version\n", encoding="utf-8")

    # Alpha's procedure and persona remain untouched, and Alpha's backup archives them.
    assert alpha_skill.read_text(encoding="utf-8") == "# triage_notes\nAlpha version\n"
    monkeypatch.setenv("JARVIS_PROFILE", "alpha")
    manifest = backup.create_backup(encrypt=False)
    with tarfile.open(manifest["archive"], "r:gz") as tar:
        names = set(tar.getnames())
    assert "skills/triage_notes/SKILL.md" in names
    assert "souls/jarvis/SOUL.local.md" in names


def test_installation_update_channel_and_interrupted_fetch_persist_across_profiles(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git_run(remote, "init", "--bare", "-b", "main")

    work = tmp_path / "work"
    work.mkdir()
    _git_run(work, "init", "-b", "main")
    (work / "README.md").write_text("v1\n", encoding="utf-8")
    _git_run(work, "add", "README.md")
    _git_run(work, "commit", "-m", "initial")
    _git_run(work, "remote", "add", "origin", str(remote))
    _git_run(work, "push", "-u", "origin", "main")

    # Advance remote by 1 commit so a real retry fetch sees behind == 1.
    peer = tmp_path / "peer"
    _git_run(tmp_path, "clone", str(remote), str(peer))
    (peer / "README.md").write_text("v2\n", encoding="utf-8")
    _git_run(peer, "add", "README.md")
    _git_run(peer, "commit", "-m", "second")
    _git_run(peer, "push", "origin", "main")

    monkeypatch.setenv("JARVIS_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(hub_update, "repo_root", lambda: work)
    monkeypatch.setattr(hub_update, "_install_kind", lambda: "git")
    hub_update.reset_for_tests()

    monkeypatch.setenv("JARVIS_PROFILE", "alpha")
    alpha_before = hub_update.check()
    monkeypatch.setenv("JARVIS_PROFILE", "beta")
    beta_before = hub_update.check()

    expected_channel = {"name": "main", "upstream": "origin/main", "scope": "installation"}
    assert alpha_before["channel"] == expected_channel
    assert beta_before["channel"] == expected_channel
    assert alpha_before["version"] == beta_before["version"]
    assert alpha_before["commit"] == beta_before["commit"]

    # Simulate an interrupted fetch (timeout code 124) started from profile alpha.
    real_git = hub_update._git

    def timeout_on_fetch(*args: str, **kwargs):
        if args and args[0] == "fetch":
            return 124, "", "git timed out"
        return real_git(*args, **kwargs)

    monkeypatch.setenv("JARVIS_PROFILE", "alpha")
    monkeypatch.setattr(hub_update, "_git", timeout_on_fetch)
    started, err = hub_update.start_fetch()
    assert err is None and started is not None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        cur = hub_update.action(started["id"])
        if cur and cur["status"] != "running":
            break
        time.sleep(0.02)

    # Clear in-memory action state to simulate hub restart and inspect from profile beta.
    hub_update.reset_for_tests()
    monkeypatch.setenv("JARVIS_PROFILE", "beta")
    beta_after_interrupt = hub_update.check()
    assert beta_after_interrupt["commit"] == alpha_before["commit"]
    assert beta_after_interrupt["dirty"] is False
    assert beta_after_interrupt["last_fetch"] is not None
    assert beta_after_interrupt["last_fetch"]["status"] == "interrupted"
    assert beta_after_interrupt["last_fetch"]["code"] == 124

    # Restore real git fetch and deliberately retry from profile beta.
    monkeypatch.setattr(hub_update, "_git", real_git)
    retried, retry_err = hub_update.start_fetch()
    assert retry_err is None and retried is not None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        cur = hub_update.action(retried["id"])
        if cur and cur["status"] != "running":
            break
        time.sleep(0.02)

    monkeypatch.setenv("JARVIS_PROFILE", "alpha")
    alpha_recovered = hub_update.check()
    assert alpha_recovered["behind"] == 1
    assert alpha_recovered["last_fetch"]["status"] == "ok"
    assert alpha_recovered["dirty"] is False


def test_kanban_owner_join_records_explicit_provenance_on_waiting_task(tmp_path):
    client = _kanban_client(tmp_path, profile="owner")
    created = client.post("/api/kanban/tasks", json={"title": "Approve schema migration", "assignee": "jarvis"})
    assert created.is_success, created.text
    tid = created.json()["task"]["id"]
    path = f"/api/kanban/tasks/{tid}"

    # Block the task specifically as needs_input (waiting for an owner decision).
    with kanban_scope(KanbanContext(home=tmp_path, profile="owner", board="default", can_mutate=True)), kb.connect_closing() as conn:
        assert kb.block_task(conn, tid, reason="Use nullable column or backfill first?", kind="needs_input")

    blocked_detail = client.get(path).json()
    assert blocked_detail["task"]["status"] == "blocked"
    assert blocked_detail["task"]["block_kind"] == "needs_input"
    pause_event_id = max(e["id"] for e in blocked_detail["events"])

    # Owner joins the waiting task with an answer bound to pause_event_id.
    joined = client.post(
        f"{path}/comments?board=default",
        json={"body": "Backfill first, then add NOT NULL.", "resume_after_event": pause_event_id},
    )
    assert joined.is_success, joined.text
    body = joined.json()
    assert body["ok"] is True
    assert body["status"] == "ready"
    assert body["execution_mode"] == "owner_joined"
    assert body["joined_by"] == "owner"
    assert body["resolved_block_kind"] == "needs_input"

    after = client.get(path).json()
    unblocked_events = [e for e in after["events"] if e["kind"] == "unblocked"]
    assert len(unblocked_events) == 1
    assert unblocked_events[0]["payload"]["mode"] == "owner_joined"
    assert unblocked_events[0]["payload"]["joined_by"] == "owner"
    assert unblocked_events[0]["payload"]["replied_to_event"] == pause_event_id

    # Plain programmatic unblock without owner join keeps ordinary unblocked semantics.
    with kanban_scope(KanbanContext(home=tmp_path, profile="owner", board="default", can_mutate=True)), kb.connect_closing() as conn:
        assert kb.block_task(conn, tid, reason="Waiting on upstream capability", kind="capability")
        assert kb.unblock_task(conn, tid)
    ordinary = [e for e in client.get(path).json()["events"] if e["kind"] == "unblocked"][-1]
    assert not (ordinary["payload"] or {}).get("mode")

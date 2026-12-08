"""F56 (E04): FileScope-guarded local Git Diff, inline code review, and governed WriteBack PR draft."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agents.core import worktrees, writeback_connectors
from agents.core.file_tools import FileScope
from agents.core.routers import code_review
from agents.core.writeback import WriteBackBroker


def _init_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    assert worktrees.run_git(repo_dir, "init", mutate=True).returncode == 0
    assert worktrees.run_git(repo_dir, "config", "user.email", "owner@nerva.local", mutate=True).returncode == 0
    assert worktrees.run_git(repo_dir, "config", "user.name", "Nerva Owner", mutate=True).returncode == 0
    (repo_dir / "app.py").write_text("def greet():\n    return 'hello'\n", encoding="utf-8")
    (repo_dir / "old.txt").write_text("remove me\n", encoding="utf-8")
    assert worktrees.run_git(repo_dir, "add", "app.py", "old.txt", mutate=True).returncode == 0
    assert worktrees.run_git(repo_dir, "commit", "-m", "initial", mutate=True).returncode == 0


@pytest.mark.asyncio
async def test_code_review_diff_parses_real_git_repo_and_blocks_filescope_and_ref_injection(
    monkeypatch,
    tmp_path,
):
    allowed_root = tmp_path / "allowed"
    repo_dir = allowed_root / "sample-repo"
    outside_dir = tmp_path / "outside-repo"
    _init_git_repo(repo_dir)
    _init_git_repo(outside_dir)

    (repo_dir / "app.py").write_text(
        "def greet(name: str = 'world'):\n    return f'hello {name}'\n",
        encoding="utf-8",
    )
    (repo_dir / "old.txt").unlink()
    (repo_dir / "staged_new.py").write_text("X = 42\n", encoding="utf-8")
    assert worktrees.run_git(repo_dir, "add", "staged_new.py", mutate=True).returncode == 0

    monkeypatch.setattr(code_review, "_file_scope", lambda: FileScope([allowed_root]))
    monkeypatch.setattr(code_review, "_store_root", lambda: tmp_path / "code_review_store")

    app = FastAPI()
    app.include_router(code_review.router)
    app.dependency_overrides[code_review.admin_guard] = lambda: None

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # Outside FileScope -> 403
        escaped = await client.get("/api/code-review/diff", params={"repo_path": str(outside_dir)})
        assert (escaped.status_code, escaped.json()["error"]) == (403, "file_scope_outside_scope")

        # Leading-dash git flag injection -> 400
        injected = await client.get(
            "/api/code-review/diff",
            params={"repo_path": str(repo_dir), "base_ref": "--output=/tmp/pwn"},
        )
        assert (injected.status_code, injected.json()["error"]) == (400, "invalid_git_ref")

        # Valid working-tree diff against HEAD
        diff_resp = await client.get("/api/code-review/diff", params={"repo_path": str(repo_dir)})
        assert diff_resp.status_code == 200
        payload = diff_resp.json()
        assert len(payload["head_sha"]) == 40
        by_path = {f["path"]: f for f in payload["files"]}
        assert "app.py" in by_path
        assert "old.txt" in by_path
        assert by_path["old.txt"]["status"] == "deleted"
        app_lines = by_path["app.py"]["hunks"][0]["lines"]
        assert any(ln["kind"] == "add" and ln["new_line"] == 1 for ln in app_lines)
        assert any(ln["kind"] == "del" and ln["old_line"] == 1 for ln in app_lines)

        # Staged diff
        staged_resp = await client.get(
            "/api/code-review/diff",
            params={"repo_path": str(repo_dir), "staged": "true"},
        )
        assert staged_resp.status_code == 200
        staged_paths = [f["path"] for f in staged_resp.json()["files"]]
        assert staged_paths == ["staged_new.py"]


@pytest.mark.asyncio
async def test_code_review_sessions_inline_comments_persist_and_route_pr_draft_via_writeback(
    monkeypatch,
    tmp_path,
):
    allowed_root = tmp_path / "allowed"
    repo_dir = allowed_root / "repo"
    _init_git_repo(repo_dir)
    (repo_dir / "app.py").write_text("def greet():\n    return 'updated'\n", encoding="utf-8")

    enqueued: list[dict] = []

    def fake_enqueue(agent, kind, title, **kwargs):
        enqueued.append({"agent": agent, "kind": kind, "title": title, **kwargs})
        return 701

    wb = WriteBackBroker(enqueue=fake_enqueue)
    monkeypatch.setattr(code_review, "get_orch", lambda: SimpleNamespace(writeback=wb))
    monkeypatch.setattr(code_review, "_file_scope", lambda: FileScope([allowed_root]))
    monkeypatch.setattr(code_review, "_store_root", lambda: tmp_path / "code_review_store")

    app = FastAPI()
    app.include_router(code_review.router)
    app.dependency_overrides[code_review.admin_guard] = lambda: None

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/api/code-review/sessions",
            json={"title": "Review greeting refactor", "repo_path": str(repo_dir)},
        )
        assert created.status_code == 201
        review_id = created.json()["session"]["review_id"]

        c1 = await client.post(
            f"/api/code-review/sessions/{review_id}/comments",
            json={
                "file_path": "app.py",
                "side": "RIGHT",
                "line_number": 2,
                "body": "Add return type annotation",
                "severity": "suggestion",
            },
        )
        assert c1.status_code == 201
        comment_id = c1.json()["comment"]["comment_id"]

        c2 = await client.post(
            f"/api/code-review/sessions/{review_id}/comments",
            json={
                "file_path": "app.py",
                "side": "LEFT",
                "line_number": 2,
                "body": "Confirm callers expect new string",
                "severity": "warning",
            },
        )
        assert c2.status_code == 201

        patched = await client.patch(
            f"/api/code-review/sessions/{review_id}/comments/{comment_id}",
            json={"resolved": True},
        )
        assert patched.status_code == 200
        assert patched.json()["comment"]["resolved"] is True

        listed = await client.get("/api/code-review/sessions")
        assert listed.status_code == 200
        assert listed.json()["sessions"][0]["review_id"] == review_id
        assert len(listed.json()["sessions"][0]["comments"]) == 2

        draft_resp = await client.post(
            f"/api/code-review/sessions/{review_id}/pr-draft",
            json={
                "title": "feat: greeting update",
                "repo_slug": "andrei649/jarvis-hub",
                "head_branch": "feat/greet",
                "base_branch": "main",
                "enqueue_writeback": True,
            },
        )
        assert draft_resp.status_code == 200
        draft = draft_resp.json()["draft"]
        assert draft["unresolved_count"] == 1
        assert draft["resolved_count"] == 1
        assert "- [x] **SUGGESTION** `app.py` (RIGHT L2): Add return type annotation" in draft["markdown"]
        assert "- [ ] **WARNING** `app.py` (LEFT L2): Confirm callers expect new string" in draft["markdown"]
        assert draft["writeback"]["status"] == "queued"
        assert draft["writeback"]["task_id"] == 701
        assert len(enqueued) == 1
        assert enqueued[0]["kind"] == "writeback.github_pr.create_draft_pr"
        assert enqueued[0]["autonomy_level"] == "ask"


def test_writeback_connector_github_draft_pr_builder_enforces_draft_true_and_repo_slug():
    req = writeback_connectors.build_connector_request(
        "github_pr",
        "create_draft_pr",
        {
            "repo": "andrei649/jarvis-hub",
            "title": "feat: local code review",
            "head": "feat/f56",
            "base": "main",
            "body": "## Summary\nReady for review.",
        },
        {"token": "ghs_test_secret"},
    )
    assert req["method"] == "POST"
    assert req["url"] == "https://api.github.com/repos/andrei649/jarvis-hub/pulls"
    assert req["json"]["draft"] is True
    assert req["json"]["head"] == "feat/f56"
    with pytest.raises(ValueError, match="repo must be owner/name"):
        writeback_connectors.build_connector_request(
            "github_pr",
            "create_draft_pr",
            {"repo": "bad-slug", "title": "t", "head": "h", "base": "main"},
            {"token": "tok"},
        )

"""F53 (HX-13): HUD Jobs Unread Results Inbox and Continue in Chat for agent runs."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from fastapi.testclient import TestClient

from agents import web
from agents.core.autonomy.jobs import JobRunner, JobStore
from agents.core.memory import conversation, persistence
from agents.core.memory.conversation import ConversationMemory


def _setup_jobs_hub(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_HOME", str(tmp_path))
    monkeypatch.setattr(conversation, "MEMORY_DIR", tmp_path)
    monkeypatch.setattr(persistence, "MEMORY_DIR", tmp_path)

    store = JobStore(tmp_path / "jobs.db")
    memory = ConversationMemory(persist=True)
    replies = iter(("Regional Q4 revenue reached 240k EUR.", "Follow-up run output."))

    async def process_detailed(prompt: str, **kwargs):
        return next(replies), None

    orch = SimpleNamespace(
        session_id="initial_session",
        memory=memory,
        checkpoints=None,
        channels={},
        process_detailed=process_detailed,
    )
    runner = JobRunner(store, orch=orch, scheduler=lambda: None, quiet=lambda: False)
    orch.jobs = runner

    monkeypatch.setattr(web, "orch", orch)
    monkeypatch.setattr(web, "USER_TOKEN", "f53-user")
    monkeypatch.setattr(web, "ADMIN_TOKEN", "f53-admin")
    monkeypatch.setenv("JARVIS_USER_TOKEN", "f53-user")
    monkeypatch.setenv("JARVIS_ADMIN_TOKEN", "f53-admin")

    admin_client = TestClient(
        web.app, headers={"X-User-Token": "f53-user", "X-Admin-Token": "f53-admin"}
    )
    user_client = TestClient(web.app, headers={"X-User-Token": "f53-user"})
    return store, runner, orch, admin_client, user_client


def test_jobs_inbox_unread_read_toggle_and_idempotent_two_client_agent_continuation(
    monkeypatch, tmp_path
):
    store, runner, orch, admin, user_only = _setup_jobs_hub(monkeypatch, tmp_path)
    try:
        agent_job = runner.create(
            name="Morning Revenue Digest",
            schedule_text="0 8 * * *",
            action={"type": "ask", "prompt": "Summarize Q4 revenue", "agent": "jarvis"},
            options={"deliver": []},
        )
        paused_job = runner.create(
            name="Paused Watch",
            schedule_text="0 9 * * *",
            action={"type": "ask", "prompt": "Check alerts", "agent": "jarvis"},
            options={"deliver": []},
        )
        store.update(paused_job.id, paused_reason="paused by owner")

        run_result = asyncio.run(runner.fire(agent_job.id))
        assert run_result.status == "ok"

        # Non-admin user cannot read or mutate /api/jobs/inbox*.
        assert user_only.get("/api/jobs/inbox").status_code == 401
        assert user_only.post(f"/api/jobs/inbox/{run_result.id}/read").status_code == 401
        assert user_only.post(f"/api/jobs/inbox/{run_result.id}/continue").status_code == 401

        # GET /api/jobs reports unread_inbox_count=1 and leaves paused_job untouched.
        jobs_resp = admin.get("/api/jobs")
        assert jobs_resp.status_code == 200
        assert jobs_resp.json()["unread_inbox_count"] == 1
        assert store.get(paused_job.id).paused_reason == "paused by owner"

        # GET /api/jobs/inbox lists the unread agent run.
        inbox = admin.get("/api/jobs/inbox")
        assert inbox.status_code == 200
        data = inbox.json()
        assert data["unread_count"] == 1
        assert len(data["items"]) == 1
        item = data["items"][0]
        assert item["run_id"] == run_result.id
        assert item["job_id"] == agent_job.id
        assert item["job_name"] == "Morning Revenue Digest"
        assert item["job_kind"] == "agent"
        assert item["unread"] is True
        assert item["can_continue_in_chat"] is True
        assert "240k EUR" in item["content"]

        # Toggle read -> unread -> continue in Chat.
        marked = admin.post(f"/api/jobs/inbox/{run_result.id}/read", json={"read": True})
        assert marked.status_code == 200
        assert marked.json()["unread_count"] == 0
        assert marked.json()["item"]["unread"] is False
        assert isinstance(marked.json()["item"]["read_at"], str)

        unmarked = admin.post(f"/api/jobs/inbox/{run_result.id}/read", json={"read": False})
        assert unmarked.status_code == 200
        assert unmarked.json()["unread_count"] == 1
        assert unmarked.json()["item"]["unread"] is True

        # Client 1 clicks "Continue in Chat" -> creates seeded private conversation and marks read.
        cont1 = admin.post(f"/api/jobs/inbox/{run_result.id}/continue")
        assert cont1.status_code == 200
        body1 = cont1.json()
        assert body1["ok"] is True
        assert body1["reused"] is False
        assert body1["unread_count"] == 0
        sid = body1["session_id"]
        assert orch.session_id == sid

        turns = asyncio.run(orch.memory.get_history(sid))
        assert len(turns) == 2
        assert turns[0]["role"] == "user"
        assert "Morning Revenue Digest" in turns[0]["content"]
        assert f"run #{run_result.id}" in turns[0]["content"]
        assert turns[1]["role"] == "assistant"
        assert turns[1]["content"] == "Regional Q4 revenue reached 240k EUR."

        # Client 2 clicks "Continue in Chat" on the same run -> reuses the exact conversation.
        orch.session_id = "other_active_session"
        cont2 = admin.post(f"/api/jobs/inbox/{run_result.id}/continue")
        assert cont2.status_code == 200
        body2 = cont2.json()
        assert body2["reused"] is True
        assert body2["session_id"] == sid
        assert orch.session_id == sid

        # Paused schedule invariant: paused_job remains paused throughout.
        assert store.get(paused_job.id).paused_reason == "paused by owner"
    finally:
        admin.close()
        user_only.close()
        store.close()


def test_jobs_inbox_refuses_script_and_reminder_runs_for_chat_continuation(
    monkeypatch, tmp_path
):
    store, runner, _orch, admin, _user_only = _setup_jobs_hub(monkeypatch, tmp_path)
    try:
        script_job = runner.create(
            name="Disk Check Script",
            schedule_text="0 7 * * *",
            action={"type": "ask", "prompt": "Check disk"},
            options={"deliver": []},
        )
        # Simulate a completed script-only (no_agent=true) run publishing output on Linux & Windows.
        now = "2026-12-07T07:00:00+00:00"
        with store._lock:
            store._conn.execute(
                "UPDATE jobs SET options=? WHERE id=?",
                ('{"script":"watch.py","no_agent":true,"deliver":[]}', script_job.id),
            )
            cursor = store._conn.execute(
                "INSERT INTO job_runs (job_id, started_at, finished_at, status, summary) VALUES (?,?,?,?,?)",
                (script_job.id, now, now, "ok", "Scheduled script completed"),
            )
            script_run_id = int(cursor.lastrowid)
            published = store.outputs._publish_locked(
                store._conn,
                script_job.id,
                script_run_id,
                "Filesystem /dev/sda1 42% used",
                now,
                script_job.created_at,
            )
            store._conn.commit()
        assert published is True

        reminder_job = runner.create(
            name="Standup Ping",
            schedule_text="0 9 * * *",
            action={"type": "remind", "message": "Join standup"},
            options={"deliver": []},
        )
        rem_run = asyncio.run(runner.fire(reminder_job.id))
        assert rem_run.status == "ok"

        inbox = admin.get("/api/jobs/inbox", params={"unread_only": True}).json()
        by_id = {row["run_id"]: row for row in inbox["items"]}
        assert by_id[script_run_id]["job_kind"] == "script"
        assert by_id[script_run_id]["can_continue_in_chat"] is False
        assert by_id[rem_run.id]["job_kind"] == "reminder"
        assert by_id[rem_run.id]["can_continue_in_chat"] is False

        refused_script = admin.post(f"/api/jobs/inbox/{script_run_id}/continue")
        assert refused_script.status_code == 409
        assert refused_script.json()["detail"] == "script_run_cannot_continue_in_chat"

        refused_reminder = admin.post(f"/api/jobs/inbox/{rem_run.id}/continue")
        assert refused_reminder.status_code == 409
        assert refused_reminder.json()["detail"] == "non_agent_run_cannot_continue_in_chat"
    finally:
        admin.close()
        store.close()

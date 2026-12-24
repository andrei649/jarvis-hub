"""F44 — Kanban CLI board export/import, dispatch --dry-run, and Nerva CLI hints."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from agents.core.kanban.cli import execute_command
from agents.core.kanban.context import KanbanContext, kanban_scope
from agents.core.kanban.upstream import kanban_db as kb
from agents.core.kanban.upstream import kanban_diagnostics as kd

OWNER = SimpleNamespace(channel="web", admin=True)


def _orch(*, max_workers: int = 2, per_agent: int = 1):
    settings = {
        "llm.kanban": True,
        "llm.kanban_max_workers": max_workers,
        "llm.kanban_max_workers_per_agent": per_agent,
    }
    return SimpleNamespace(
        agents={"jarvis": object(), "frigga": object()},
        get_setting=lambda key, default=None: settings.get(key, default),
        _autonomy=None,
    )


@pytest.mark.asyncio
async def test_cli_boards_export_and_import_roundtrip_park_running_and_rename_collision(tmp_path):
    orch = _orch()
    note_file = tmp_path / "handoff.txt"
    note_file.write_text("attachment payload", encoding="utf-8")

    with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)):
        c1 = await execute_command(orch, ["create", "Ready card", "--assignee", "jarvis", "--json"], OWNER)
        c2 = await execute_command(orch, ["create", "In-flight card", "--triage", "--json"], OWNER)
        assert c1["ok"] and c2["ok"]
        t1 = json.loads(c1["output"])["id"]
        t2 = json.loads(c2["output"])["id"]

        assert (await execute_command(orch, ["comment", t1, "ready", "for", "export"], OWNER))["ok"]
        assert (await execute_command(orch, ["attach", t1, str(note_file)], OWNER))["ok"]

        with kb.connect_closing() as conn, kb.write_txn(conn):
            conn.execute("UPDATE tasks SET status = 'running', worker_pid = 99999 WHERE id = ?", (t2,))

        exported = await execute_command(
            orch,
            ["boards", "export", "default", "-o", "exports/default-cli.tar.gz"],
            OWNER,
        )
        assert exported["ok"], exported
        assert "nerva kanban boards import <archive>" in exported["output"]
        assert "hermes kanban" not in exported["output"]
        archive_path = tmp_path / "exports" / "default-cli.tar.gz"
        assert archive_path.is_file()

        # Importing without --as collides with existing 'default' and auto-renames to 'default-2'.
        imported = await execute_command(
            orch,
            ["boards", "import", "exports/default-cli.tar.gz"],
            OWNER,
        )
        assert imported["ok"], imported
        assert "default-2" in imported["output"]
        assert "Renamed from 'default'" in imported["output"]
        assert "nerva kanban boards switch default-2" in imported["output"]
        assert "hermes kanban" not in imported["output"]

        # Importing with --as and --switch --json activates the new board and parks running tasks.
        imported_json = await execute_command(
            orch,
            ["boards", "import", str(archive_path), "--as", "portable", "--switch", "--json"],
            OWNER,
        )
        assert imported_json["ok"], imported_json
        payload = json.loads(imported_json["output"])
        assert payload["board"] == "portable"
        assert payload["renamed"] is False
        assert payload["activated"] is True
        assert payload["parked_running"] == 1
        assert payload["counts"]["tasks"] == 2

    with kanban_scope(KanbanContext(tmp_path, "owner", board="portable", can_mutate=True)):
        listed = await execute_command(orch, ["list", "--json"], OWNER)
        assert listed["ok"], listed
        by_id = {row["id"]: row for row in json.loads(listed["output"])}
        assert by_id[t1]["status"] == "blocked"          # H685: a board from elsewhere starts nothing by itself
        assert by_id[t2]["status"] == "blocked"
        with kb.connect_closing() as conn:
            parked_task = kb.get_task(conn, t2)
            assert parked_task.block_kind == "needs_input"
            assert parked_task.worker_pid is None

        atts = await execute_command(orch, ["attachments", t1, "--json"], OWNER)
        assert atts["ok"], atts
        att_rows = json.loads(atts["output"])
        assert len(att_rows) == 1
        stored = Path(att_rows[0]["stored_path"]).resolve()
        assert stored.is_relative_to(tmp_path.resolve())
        assert stored.read_text(encoding="utf-8") == "attachment payload"


@pytest.mark.asyncio
async def test_cli_boards_transfer_refuses_paths_outside_scoped_home(tmp_path):
    orch = _orch()
    outside = tmp_path.parent / "escaped-cli-board.tar.gz"
    with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)):
        await execute_command(orch, ["init"], OWNER)
        exp_abs = await execute_command(orch, ["boards", "export", "default", "-o", str(outside)], OWNER)
        assert not exp_abs["ok"]
        assert not outside.exists()

        exp_rel = await execute_command(orch, ["boards", "export", "default", "-o", "../escaped-rel.tar.gz"], OWNER)
        assert not exp_rel["ok"]
        assert not (tmp_path.parent / "escaped-rel.tar.gz").exists()

        imp_out = await execute_command(orch, ["boards", "import", str(outside)], OWNER)
        assert not imp_out["ok"]


@pytest.mark.asyncio
async def test_cli_dispatch_dry_run_previews_without_mutating_or_requiring_live_worker(tmp_path):
    orch = _orch(max_workers=1, per_agent=1)
    with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)):
        c1 = await execute_command(orch, ["create", "Assigned one", "--assignee", "jarvis", "--json"], OWNER)
        c2 = await execute_command(orch, ["create", "Unassigned two", "--json"], OWNER)
        assert c1["ok"] and c2["ok"]
        t1 = json.loads(c1["output"])["id"]
        t2 = json.loads(c2["output"])["id"]

        dry_json = await execute_command(orch, ["dispatch", "--dry-run", "--max", "2", "--json"], OWNER)
        assert dry_json["ok"], dry_json
        body = json.loads(dry_json["output"])
        assert body["ok"] is True
        assert body["dry_run"] is True
        assert body["queued"] == []
        assert [row["id"] for row in body["would_queue"]] == [t1]
        assert any(row["id"] == t2 and row["reason"] == "unassigned" for row in body["skipped"])

        dry_text = await execute_command(orch, ["dispatch", "--dry-run"], OWNER)
        assert dry_text["ok"], dry_text
        assert "dry-run" in dry_text["output"].lower()
        assert t1 in dry_text["output"]

        # A --failure-limit outside 1-20 is refused (H467 binds the others).
        unbound_fl = await execute_command(orch, ["dispatch", "--dry-run", "--failure-limit", "99"], OWNER)
        assert not unbound_fl["ok"] and unbound_fl["reason"] == "adapter_unbound"

        # Verify task state was not mutated by dry-run.
        with kb.connect_closing() as conn:
            assert kb.get_task(conn, t1).status == "ready"
            assert kb.list_runs(conn, t1) == []


@pytest.mark.asyncio
async def test_kanban_cli_help_and_diagnostics_emit_nerva_commands(tmp_path):
    orch = _orch()
    with kanban_scope(KanbanContext(tmp_path, "owner", can_mutate=True)):
        for argv in (
            ["--help"],
            ["boards", "import", "--help"],
            ["create", "--help"],
        ):
            helped = await execute_command(orch, argv, OWNER)
            assert helped["ok"], helped
            assert "hermes kanban" not in helped["output"]
            assert "hermes project" not in helped["output"]

    now = 1_700_000_000
    stranded_task = {
        "id": "t_stranded",
        "title": "Waiting card",
        "status": "ready",
        "assignee": "jarvis",
        "claim_lock": None,
        "created_at": now - 7200,
    }
    diags = kd.compute_task_diagnostics(stranded_task, [], [], now=now)
    commands = [
        a.payload.get("command", "")
        for d in diags
        for a in d.actions
        if a.kind == "cli_hint"
    ]
    assert "nerva kanban diagnostics" in commands
    assert all("hermes kanban" not in cmd for cmd in commands)

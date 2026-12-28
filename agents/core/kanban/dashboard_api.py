"""Nerva-scoped port of Hermes Kanban dashboard HTTP API.

Derived from plugins/kanban/dashboard/plugin_api.py at Hermes
59b2aeef6c7a3ecbb2625a54c66111a56eb64e3e (MIT; see dashboard_upstream/LICENSE).
The host supplies authentication and a live KanbanContext. This module supplies no
WebSocket or ambient authorization fallback.
"""
from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from collections.abc import Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, nullcontext, suppress
from contextvars import copy_context
from dataclasses import asdict, replace
from email import policy
from email.message import Message
from email.parser import BytesParser
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from agents.core import archive_safe
from agents.core.app_state import get_orch
from agents.core.commands import Principal
from agents.core.file_tools import FileScope, FileScopeError
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.web_helpers import MaskedRoute

from . import (
    diagnostic_actions,
    dispatch_store,
    judge,
    notifier,
    planner,
    projects,
    swarm,
    triage,
    wakes,
)
from .chat_sources import BoardReference, recorded_source
from .cli_upstream.board_selection import select_board
from .context import kanban_scope, require_context, require_mutation
from .dispatcher import (
    ReviewHandoff,
    failure_limit,
    preview_board,
    recovery_refusal,
    released_because,
)
from .task_creation import create_task as create_scoped_task
from .task_creation import refuse_unfit_model
from .upstream import kanban_db as kb
from .upstream import kanban_diagnostics as kd
from .upstream.compat import normalize_profile_name
from .workspaces import _git_root

router = APIRouter(route_class=MaskedRoute)      # H495: a card shows its text without credentials
COLUMNS = ("triage", "todo", "scheduled", "ready", "running", "blocked", "review", "done")


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _error(code: int, detail: str) -> HTTPException:
    return HTTPException(status_code=code, detail=detail)


def _scope(*, mutate: bool = False):
    try:
        context = require_mutation() if mutate else require_context()
        if context.delegated or context.task_id is not None or context.run_id is not None:
            raise PermissionError("dashboard API requires the owner request scope")
        return context
    except PermissionError as exc:
        raise _error(403, str(exc)) from exc


def _managed_board(slug: str) -> str:
    context = _scope()
    try:
        slug = kb._normalize_board_slug(slug) or kb.DEFAULT_BOARD
    except ValueError as exc:
        raise _error(400, str(exc)) from exc
    root = context.home.expanduser().resolve()
    boards = kb.boards_root()
    if boards.resolve() != root / "kanban" / "boards":
        raise _error(403, "board root escapes the scoped data home")
    if slug != kb.DEFAULT_BOARD:
        path = kb.board_dir(slug)
        if path.resolve() != boards / slug:
            raise _error(403, "board path escapes the scoped data home")
    return slug


def _board(raw: str | None, *, must_exist: bool = True) -> str:
    context = _scope()
    slug = _managed_board(raw or context.board)
    if context.task_id is not None and slug != context.board:
        raise _error(403, "worker cannot switch boards")
    if must_exist and not kb.board_exists(slug):
        raise _error(404, f"board {slug!r} does not exist")
    return slug


@contextmanager
def _conn(raw: str | None = None, *, mutate: bool = False, read_only: bool = False) -> Iterator[tuple[str, sqlite3.Connection]]:
    context = _scope(mutate=mutate)
    board = _board(raw)
    expected = (context.home.expanduser().resolve() / "kanban.db" if board == kb.DEFAULT_BOARD
                else kb.board_dir(board) / "kanban.db")
    if kb.kanban_db_path(board).resolve() != expected:
        raise _error(403, "board database escapes the scoped data home")
    try:
        if read_only and not expected.is_file():
            raise _error(404, "board database not found")
        scope = kanban_scope(replace(context, can_mutate=False)) if read_only else nullcontext()
        with scope, kb.scoped_current_board(board), closing(kb.connect(board=board)) as conn:
            if read_only:
                conn.execute("BEGIN")
            yield board, conn
    except (ValueError, PermissionError) as exc:
        raise _error(400 if isinstance(exc, ValueError) else 403, str(exc)) from exc


def _task(conn, task_id: str):
    task = kb.get_task(conn, task_id)
    if task is None:
        raise _error(404, f"task {task_id} not found")
    return task


def verify_chat_sources(references: list[BoardReference]) -> list[dict]:
    _verified_chat_rows(references)
    return [ref.model_dump(exclude={"excerpt"}) for ref in references]


def _verified_chat_rows(references: list[BoardReference]):
    tasks = [None] * len(references)
    for board in dict.fromkeys(ref.board for ref in references):
        with _conn(board, read_only=True) as (_, conn):
            for index, ref in enumerate(references):
                if ref.board != board:
                    continue
                task = _task(conn, ref.task_id)
                current = recorded_source(task.result, kb.latest_summary(conn, task.id))
                if (task.status != "done" or current is None or current[0] != ref.source
                        or current[2] != ref.sha256 or not ref.excerpt.strip() or ref.excerpt not in current[1]):
                    raise _error(409, "board_source_changed")
                tasks[index] = task
    return list(zip(references, tasks, strict=True))


def preview_board_note(references: list[BoardReference]) -> dict[str, str]:
    sections = []
    for ref, task in _verified_chat_rows(references):
        payload = (f"Task: {json.dumps(task.title, ensure_ascii=False)}\n"
                   f"Source: {'Recorded result' if ref.source == 'result' else 'Latest summary'}\n"
                   f"SHA-256: {ref.sha256}\nExcerpt:\n{ref.excerpt}")
        fence = "`" * max(3, max((len(run) for run in re.findall(r"`+", payload)), default=0) + 1)
        sections.append(f"## {ref.board}/{ref.task_id}\n\n{fence}text\n{payload}\n{fence}")
    content = ("# Board results\n\nSelected excerpts from completed tasks. "
               "SHA-256 identifies each full recorded source.\n\n" + "\n\n".join(sections) + "\n")
    if len(content) > 100_000:
        raise _error(413, "board_note_too_large")
    return {"title": "Board results", "content": content}


def _run(conn, run_id: int):
    run = kb.get_run(conn, run_id)
    if run is None:
        raise _error(404, f"run {run_id} not found")
    return run


def _task_view(task, *, summary=None, run_start=None):
    value = asdict(task)
    value["age"] = kb.task_age(task)
    value["latest_summary"] = summary
    value["current_run_started_at"] = run_start
    return value


def _attachment_view(att):
    return {key: getattr(att, key) for key in
            ("id", "task_id", "filename", "content_type", "size", "uploaded_by", "stored_path", "created_at")}


def _diagnostics(conn, board: str, ids: list[str] | None = None):
    """The warnings of the cards that have one, each with what can be pressed as the card is now."""
    if ids is not None and not ids:
        return {}
    if ids is None:
        tasks = conn.execute("SELECT * FROM tasks WHERE status != 'archived'").fetchall()
    else:
        marks = ",".join("?" for _ in ids)
        tasks = conn.execute(f"SELECT * FROM tasks WHERE id IN ({marks})", ids).fetchall()  # nosec B608 - interpolation contains only generated '?' placeholders; ids are bound
    if not tasks:
        return {}
    ids = [r["id"] for r in tasks]
    marks = ",".join("?" for _ in ids)
    def by_task(table):
        if table not in {"task_events", "task_runs"}:
            raise ValueError("unknown diagnostic table")
        out = {task_id: [] for task_id in ids}
        for row in conn.execute(f"SELECT * FROM {table} WHERE task_id IN ({marks}) ORDER BY id", ids):  # nosec B608 - fixed allowlisted tables and generated '?' placeholders; ids are bound
            out[row["task_id"]].append(row)
        return out
    events, runs = by_task("task_events"), by_task("task_runs")
    graph = kb.task_graph_contexts(conn, ids)
    config = kd.config_from_runtime_config(diagnostic_actions.rule_config(get_orch()))
    live = diagnostic_actions.Board(conn, get_orch(), board)
    out = {}
    for r in tasks:
        found = kd.compute_task_diagnostics(r, events[r["id"]], runs[r["id"]], config=config, graph=graph.get(r["id"]))
        out[r["id"]] = diagnostic_actions.describe(
            live, r, events[r["id"]], [d.to_dict() for d in found]) if found else []
    return out


def _warnings_summary(diagnostics: list[dict]):
    if not diagnostics:
        return None
    kinds: dict[str, int] = {}
    count = latest = 0
    highest_idx, highest_sev = -1, None
    for diagnostic in diagnostics:
        n = diagnostic.get("count", 1)
        kinds[diagnostic["kind"]] = kinds.get(diagnostic["kind"], 0) + n
        count += n
        latest = max(latest, diagnostic.get("last_seen_at") or 0)
        severity = diagnostic.get("severity")
        if severity in kd.SEVERITY_ORDER and kd.SEVERITY_ORDER.index(severity) > highest_idx:
            highest_idx, highest_sev = kd.SEVERITY_ORDER.index(severity), severity
    return {"count": count, "kinds": kinds, "latest_at": latest, "highest_severity": highest_sev}


def _links(conn, task_id):
    return {"parents": [r[0] for r in conn.execute("SELECT parent_id FROM task_links WHERE child_id = ? ORDER BY parent_id", (task_id,))],
            "children": [r[0] for r in conn.execute("SELECT child_id FROM task_links WHERE parent_id = ? ORDER BY child_id", (task_id,))]}


def _active_guard(conn, task_id: str, *, destructive: bool = False):
    task = _task(conn, task_id)
    if task.status == "running" or (task.current_run_id is not None and
            (run := kb.get_run(conn, task.current_run_id)) is not None and run.ended_at is None):
        raise _error(409, "live run changes require the bound worker controller")
    if destructive and task.status in {"done", "archived"}:
        live_descendant = conn.execute(
            """
            WITH RECURSIVE descendants(id) AS (
                SELECT child_id FROM task_links WHERE parent_id = ?
                UNION
                SELECT l.child_id
                FROM task_links l
                JOIN descendants d ON d.id = l.parent_id
            )
            SELECT 1
            FROM descendants d
            JOIN tasks t ON t.id = d.id
            LEFT JOIN task_runs r ON r.id = t.current_run_id
            WHERE t.status = 'running' OR (t.current_run_id IS NOT NULL AND r.ended_at IS NULL)
            LIMIT 1
            """,
            (task_id,),
        ).fetchone()
        if live_descendant is not None:
            raise _error(409, "live descendant run changes require the bound worker controller")
    return task


def _unavailable(name: str):
    raise _error(503, f"{name} requires a Nerva adapter")


@router.get("/board")
def get_board(tenant: str | None = None, include_archived: bool = False, board: str | None = None,
              workflow_template_id: str | None = None, current_step_key: str | None = None):
    with _conn(board) as (slug, conn):
        tasks = kb.list_tasks(conn, tenant=tenant, include_archived=include_archived,
                              workflow_template_id=workflow_template_id, current_step_key=current_step_key)
        columns = {c: [] for c in COLUMNS}
        if include_archived:
            columns["archived"] = []
        comment_counts = {r["task_id"]: r["n"] for r in conn.execute(
            "SELECT task_id, COUNT(*) n FROM task_comments GROUP BY task_id")}
        link_counts = {}
        progress = {}
        for row in conn.execute("SELECT l.parent_id, l.child_id, t.status FROM task_links l JOIN tasks t ON t.id = l.child_id"):
            link_counts.setdefault(row["parent_id"], {"parents": 0, "children": 0})["children"] += 1
            link_counts.setdefault(row["child_id"], {"parents": 0, "children": 0})["parents"] += 1
            p = progress.setdefault(row["parent_id"], {"done": 0, "total": 0})
            p["total"] += 1
            p["done"] += row["status"] == "done"
        summaries = kb.latest_summaries(conn, [t.id for t in tasks])
        starts = kb.current_run_started_ats(conn, [t.id for t in tasks])
        diags = _diagnostics(conn, slug)
        dates = wakes.dates(conn)
        for task in tasks:
            summary = summaries.get(task.id)
            view = _task_view(task, summary=summary[:200] if summary else None, run_start=starts.get(task.id))
            view.update(link_counts=link_counts.get(task.id, {"parents": 0, "children": 0}),
                        comment_count=comment_counts.get(task.id, 0), progress=progress.get(task.id),
                        wake_at=dates.get(task.id))
            if diags.get(task.id):
                view["diagnostics"] = diags[task.id]
                view["warnings"] = _warnings_summary(diags[task.id])
            columns[task.status if task.status in columns else "todo"].append(view)
        columns["done"].sort(key=lambda d: d["id"], reverse=True)
        columns["done"].sort(key=lambda d: (d["completed_at"] is None, -(d["completed_at"] or 0)))
        return {"columns": [{"name": name, "tasks": cards} for name, cards in columns.items()],
                "tenants": [r[0] for r in conn.execute("SELECT DISTINCT tenant FROM tasks WHERE tenant IS NOT NULL ORDER BY tenant")],
                "assignees": [r[0] for r in conn.execute("SELECT DISTINCT assignee FROM tasks WHERE assignee IS NOT NULL AND status != 'archived' ORDER BY assignee")],
                "latest_event_id": conn.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0],
                "dispatch_paused": wakes.is_paused(conn),
                "now": int(time.time())}


@router.get("/tasks/{task_id}")
def get_task(task_id: str, board: str | None = None, run_state_type: str | None = None,
             run_state_name: str | None = None):
    with _conn(board, read_only=True) as (slug, conn):
        if (run_state_type is None) != (run_state_name is None) or run_state_type not in (None, "status", "outcome"):
            raise _error(400, "run_state_type and run_state_name must be paired; type is status or outcome")
        task = _task(conn, task_id)
        links = _links(conn, task_id)
        children = [kb.get_task(conn, child) for child in links["children"]]
        summaries = kb.latest_summaries(conn, links["children"])
        view = _task_view(task, summary=kb.latest_summary(conn, task_id),
                          run_start=kb.current_run_started_ats(conn, [task_id]).get(task_id))
        if task.status == "done" and (source := recorded_source(task.result, view["latest_summary"])):
            view["board_source_sha256"] = source[2]
        view["recoverable_run_id"] = dispatch_store.recoverable_run_id(conn, task)
        view["wake_at"] = wakes.dates(conn, task_id).get(task_id)
        view["goal_verdict"] = judge.last_verdict(conn, task_id) if task.goal_mode else None
        task_diags = _diagnostics(conn, slug, [task_id]).get(task_id, [])
        if task_diags:
            view["diagnostics"] = task_diags
            view["warnings"] = _warnings_summary(task_diags)
        return {"task": view, "comments": [asdict(c) for c in kb.list_comments(conn, task_id)],
                "events": [{**asdict(e), "payload": judge.shown(e.payload)} for e in kb.list_events(conn, task_id)],
                "attachments": [_attachment_view(a) for a in kb.list_attachments(conn, task_id)],
                "links": links,
                "link_tasks": [{"id": t.id, "title": t.title, "status": t.status} for t in
                               (kb.get_task(conn, x) for x in links["parents"] + links["children"]) if t],
                "child_results": [{"id": c.id, "title": c.title, "status": c.status,
                                   "assignee": c.assignee,
                                   "latest_summary": summaries.get(c.id), "result": c.result} for c in children if c],
                "runs": [asdict(r) for r in kb.list_runs(conn, task_id, state_type=run_state_type,
                                                          state_name=run_state_name)]}


def _refuse_unsafe_pin(payload, tasks=()) -> None:
    """Refuse an unsafe local model before anything is written; not one that every task has already."""
    pin = payload.model_override, payload.provider_override
    if getattr(payload, "clear_model_override", False):
        return
    if pin[0] and not (tasks and all((task.model_override, task.provider_override) == pin for task in tasks)):
        try:
            refuse_unfit_model(*pin)
        except ValueError as exc:
            raise _error(409, str(exc)) from exc


class CreateTaskBody(StrictBody):
    title: str
    body: str | None = None
    assignee: str | None = None
    tenant: str | None = None
    priority: int = 0
    workspace_kind: str | None = None
    workspace_path: str | None = None
    parents: list[str] = Field(default_factory=list)
    triage: bool = False
    idempotency_key: str | None = None
    max_runtime_seconds: int | None = None
    skills: list[str] | None = None
    goal_mode: bool = False
    goal_max_turns: int | None = None
    model_override: str | None = None
    provider_override: str | None = None
    reasoning_effort: str | None = None
    project_id: str | None = None


@router.post("/tasks")
def create_task(payload: CreateTaskBody, board: str | None = None):
    context = _scope(mutate=True)
    _refuse_unsafe_pin(payload)
    with _conn(board, mutate=True) as (slug, conn):
        try:
            judge.check_turns(payload.goal_mode, payload.goal_max_turns)
            task_id = create_scoped_task(conn, created_by=context.profile, session_id=context.session_id,
                                         board=slug, **payload.model_dump())
        except ValueError as exc:
            raise _error(400, str(exc)) from exc
        task = kb.get_task(conn, task_id)
        return {"task": _task_view(task, run_start=kb.current_run_started_ats(conn, [task_id]).get(task_id))}


class CommentBody(StrictBody):
    body: str
    resume_after_event: int | None = Field(default=None, strict=True, gt=0)


@router.post("/tasks/{task_id}/comments")
def add_comment(task_id: str, payload: CommentBody, board: str | None = None):
    context = _scope(mutate=True)
    if not payload.body.strip():
        raise _error(400, "body is required")
    resume = payload.resume_after_event
    if resume is not None and (not board or len(payload.body.strip().encode("utf-8")) > 2000):
        raise _error(400, "choose a board and keep the answer within 2000 UTF-8 bytes")
    with _conn(board, mutate=True) as (_slug, conn):
        if resume is None:
            _task(conn, task_id)
            kb.add_comment(conn, task_id, author=context.profile, body=payload.body)
            return {"ok": True}

        # Bind the answer to the exact pause the owner saw. A retry cannot answer a later block.
        with kb.write_txn(conn):
            task = _active_guard(conn, task_id, destructive=True)
            latest = conn.execute("SELECT MAX(id) FROM task_events WHERE task_id = ?", (task_id,)).fetchone()[0]
            if task.status != "blocked" or latest != resume:
                raise _error(409, "task changed, review the current request before answering")
            kb.add_comment(conn, task_id, author=context.profile, body=payload.body)
            if not kb.unblock_task(
                conn, task_id, allow_nested=True, joined_by=context.profile, replied_to_event=resume,
            ):
                raise _error(409, "could not resume this task")
            return {
                "ok": True,
                "status": _task(conn, task_id).status,
                "execution_mode": "owner_joined",
                "joined_by": context.profile,
                "resolved_block_kind": task.block_kind,
            }


class LinkBody(StrictBody):
    parent_id: str
    child_id: str


@router.post("/links")
def add_link(payload: LinkBody, board: str | None = None):
    with _conn(board, mutate=True) as (_slug, conn):
        _active_guard(conn, payload.parent_id, destructive=True)
        _active_guard(conn, payload.child_id)
        try:
            gated = kb.link_tasks(conn, payload.parent_id, payload.child_id)
        except ValueError as exc:
            raise _error(400, str(exc)) from exc
        return {"ok": True, "gated": gated}


@router.delete("/links")
def delete_link(parent_id: str, child_id: str, board: str | None = None):
    with _conn(board, mutate=True) as (_slug, conn):
        _active_guard(conn, child_id)
        return {"ok": bool(kb.unlink_tasks(conn, parent_id, child_id))}


class UpdateTaskBody(StrictBody):
    status: str | None = None
    assignee: str | None = None
    priority: int | None = None
    title: str | None = None
    body: str | None = None
    result: str | None = None
    block_reason: str | None = None
    #: With status "scheduled": when the card goes on by itself, as `nerva kanban schedule --at` reads it.
    wake_at: str | None = Field(default=None, max_length=200)
    summary: str | None = None
    metadata: dict | None = None
    model_override: str | None = None
    provider_override: str | None = None
    clear_model_override: bool = False
    reasoning_effort: str | None = None
    clear_reasoning_effort: bool = False
    #: With status "done" on a goal card: the owner accepts it without its judge.
    accept_unjudged: bool = Field(default=False, strict=True)


def _apply_patch(conn, task_id: str, payload: UpdateTaskBody, board: str, goal=None):
    if payload.accept_unjudged and payload.status != "done":
        raise _error(400, "accept_unjudged needs status 'done'")
    if payload.wake_at is not None and payload.status != "scheduled":
        raise _error(400, "wake_at needs status 'scheduled'")
    wake_at = None if payload.wake_at is None else wakes.parse_date(payload.wake_at)
    if payload.title is not None and not payload.title.strip():
        raise _error(400, "title cannot be empty")
    task = _active_guard(conn, task_id, destructive=payload.status in {"triage", "todo", "ready", "archived"})
    try:
        # H495: the card was edited as it was shown, with its credentials masked.
        title, body = restore_edit((task.title, task.body), (payload.title, payload.body))
    except MaskedEdit as exc:
        raise _error(400, str(exc)) from None
    payload = payload.model_copy(update={name: value for name, value in (("title", title), ("body", body))
                                         if value is not None})
    if payload.status == "running":
        raise _error(400, "running requires the dispatcher claim path")
    if payload.status in {"review", "done"} and payload.metadata and payload.metadata.get("artifacts"):
        _unavailable("workspace artifact preservation")
    if payload.status and task.status in {"done", "archived"} and payload.status not in {"done", "archived", "triage", "todo", "ready"}:
        raise _error(409, f"cannot transition a {task.status} task directly to {payload.status!r}")
    if payload.status == "review":
        if task.status != "ready":
            raise _error(409, "review requires a ready task")
        ok = kb.request_review(conn, task_id, summary=payload.summary, metadata=payload.metadata,
                               reviewer=payload.assignee or None, goal=goal)
    elif payload.status == "done":
        accepted = payload.accept_unjudged and task.goal_mode
        if task.status not in {"ready", "blocked", "review"} and not (accepted and task.status == "triage"):
            raise _error(409, "completion requires a ready, blocked, or review task")
        summary = payload.summary
        if accepted:
            goal = judge.accepts()
            if not (summary or payload.result):
                summary = (judge.last_verdict(conn, task_id) or {}).get("hand_off")
        ok = kb.complete_task(conn, task_id, result=payload.result, summary=summary,
                              metadata=payload.metadata, goal=goal, keep_workspace=True)
    elif payload.status == "blocked":
        ok = kb.block_task(conn, task_id, reason=payload.block_reason)
    elif payload.status == "scheduled":
        ok = kb.schedule_task(conn, task_id, reason=payload.block_reason, wake_at=wake_at)
    elif payload.status == "archived":
        ok = kb.archive_task(conn, task_id, keep_workspace=True)
    elif payload.status in {"triage", "todo", "ready"}:
        if task.status == "review":
            ok = kb.reopen_review_task(conn, task_id, author=_scope(mutate=True).profile)
        elif payload.status == "ready" and task.status in {"blocked", "scheduled"}:
            ok = kb.unblock_task(conn, task_id)
        else:
            author = _scope(mutate=True).profile
            with kb.write_txn(conn):
                current = _active_guard(conn, task_id, destructive=True)
                if payload.status == "ready" and kb.unsatisfied_parents(conn, task_id):
                    raise _error(409, "parent dependencies are not satisfied")
                was_done = current.status in {"done", "archived"}
                conn.execute(
                    "UPDATE tasks SET status = ?, completed_at = CASE WHEN ? THEN NULL ELSE completed_at END WHERE id = ?",
                    (payload.status, 1 if was_done else 0, task_id),
                )
                conn.execute(
                    "INSERT INTO task_events (task_id, kind, payload, created_at) VALUES (?, 'status', ?, ?)",
                    (task_id, json.dumps({"status": payload.status}), int(time.time())),
                )
                if was_done:
                    kb.invalidate_descendants_for_parent_reopen(conn, task_id, author=author)
            ok = True
        kb.recompute_ready(conn)
    elif payload.status is not None:
        raise _error(400, f"unknown status: {payload.status}")
    else:
        ok = True
    if not ok:
        raise _error(409, f"status transition to {payload.status!r} refused")
    if (payload.assignee is not None and payload.status != "review"
            and not kb.assign_task(conn, task_id, payload.assignee or None)):
        raise _error(409, "assignment refused")
    if payload.clear_model_override or payload.model_override is not None:
        kb.set_model_override(conn, task_id, None if payload.clear_model_override else payload.model_override,
                              provider=payload.provider_override)
    if payload.clear_reasoning_effort or payload.reasoning_effort is not None:
        kb.set_reasoning_effort(conn, task_id, None if payload.clear_reasoning_effort else payload.reasoning_effort)
    if any(x is not None for x in (payload.title, payload.body, payload.priority)):
        kb.edit_task(conn, task_id, title=payload.title, body=payload.body, priority=payload.priority, board=board)
    return kb.get_task(conn, task_id)


async def _hand_in(board: str | None, act):
    """Run *act(goal)* off the loop; a goal card it finishes goes through its judge (H323)."""
    def record_on(write):
        with _conn(board, mutate=True) as (_slug, conn):
            return write(conn)

    return await judge.hand_in(getattr(get_orch(), "llm_router", None), act, record_on)


@router.patch("/tasks/{task_id}")
async def update_task(task_id: str, payload: UpdateTaskBody, board: str | None = None):
    def act(goal):
        with _conn(board, mutate=True) as (slug, conn):
            _refuse_unsafe_pin(payload, [_task(conn, task_id)])
            try:
                task = _apply_patch(conn, task_id, payload, slug, goal)
            except (ValueError, RuntimeError) as exc:
                raise _error(400, str(exc)) from exc
            return {"task": _task_view(task, run_start=kb.current_run_started_ats(conn, [task_id]).get(task_id))}

    try:
        answer = await _hand_in(board, act)
    except judge.NotDone as exc:
        raise _error(409, str(exc)) from exc
    await _withdraw(board, [task_id], payload.status or _new_agent(payload))
    return answer


def _new_agent(payload: UpdateTaskBody) -> str | None:
    """Another agent makes the question about the old one's start pointless, like a move does."""
    return "ready" if payload.assignee is not None else None


async def _withdraw(board: str | None, task_ids: list[str], status: str | None = "review") -> None:
    """A move through review answers what the watcher still asks the owner about the card."""
    coordinator = getattr(get_orch(), "_autonomy", None)
    if status not in {"review", "done", "archived", "triage", "todo", "ready"} or coordinator is None:
        return
    slug, controller = _board(board), coordinator.kanban_dispatcher()
    for task_id in task_ids if controller is not None else ():
        await asyncio.to_thread(controller.withdraw_proposals, task_id, board=slug)


class ReviewBody(StrictBody):
    action: Literal["request_review", "request_changes", "reopen", "accept"]
    #: What has to change, or with force: why the card is taken from its worker.
    reason: str | None = Field(default=None, max_length=8000)
    summary: str | None = Field(default=None, max_length=16_000)
    metadata: dict | None = None
    reviewer: str | None = Field(default=None, max_length=200)
    #: The hand-in the owner read (its review_requested event). A newer one is not decided on.
    reviewed_event: int | None = Field(default=None, strict=True, ge=1)
    #: request_review only: also when a worker holds the card. Its run is ended first.
    force: bool = Field(default=False, strict=True)
    expected_run_id: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)


_WORKER_ON_REVIEW = ("A reviewer is at work on this card. Wait for its verdict, or terminate its run and unblock the card: "
                     "it is then in review again, for you.")
_WORKER_ON_CARD = ("A worker is on this card. Wait for it to hand the card in, or stop it: that needs force and a reason.")
_HANDED_IN_AGAIN = "The card was handed in again since you opened it. Refresh it and read the new result first."


def _review_change(conn, task_id: str, payload: ReviewBody, by: str, goal) -> None:
    """One step of a card through review, or the reason why not. Never one that a worker holds."""
    task = _task(conn, task_id)
    if task.status == "running":
        raise _error(409, _WORKER_ON_CARD if payload.action == "request_review" else _WORKER_ON_REVIEW)
    reason, wanted, why = (payload.reason or "").strip(), payload.reviewed_event, None
    if payload.action == "request_review":
        if task.status != "ready":
            raise _error(409, f"Only a ready card goes to review; this one is {task.status}.")
        ok, why = kb.request_review(conn, task_id, summary=payload.summary, metadata=payload.metadata,
                                    reviewer=payload.reviewer or None, with_reason=True, goal=goal)
    elif task.status != "review":
        raise _error(409, f"This card is not in review; it is {task.status}.")
    elif wanted is not None and wanted != kb.newest_hand_in(conn, task_id):
        raise _error(409, _HANDED_IN_AGAIN)
    elif payload.action == "request_changes":
        ok, why = kb.request_changes(conn, task_id, reason=reason, owner=by, reviewed_event=wanted)
    elif payload.action == "reopen":
        ok = kb.reopen_review_task(conn, task_id, reason=reason, author=by, reviewed_event=wanted)
    else:
        ok = kb.complete_task(conn, task_id, summary=payload.summary, metadata=payload.metadata, goal=goal,
                              keep_workspace=True, reviewed_event=wanted)
        waits_for = [] if ok else [parent for parent, _status in kb.unsatisfied_parents(conn, task_id)]
        if waits_for:
            why = f"it waits for a card that is not done yet ({', '.join(waits_for)})"
    if not ok:
        raise _error(409, f"The card did not move: {why or 'it changed at the same moment. Refresh it and look again'}.")


@router.post("/tasks/{task_id}/review")
async def review_task(task_id: str, payload: ReviewBody, board: str | None = None):
    """Hand a card in for review, or decide about one that waits there."""
    owner = _scope(mutate=True)
    if payload.force and payload.action != "request_review":
        raise _error(400, "force belongs to request_review; a reviewer's run is terminated by itself")
    if payload.force and not (payload.reason or "").strip():
        raise _error(400, "force needs a reason; the card's history keeps it")
    if payload.force and len(payload.reason) > 500:
        raise _error(422, "the reason for a forced move can have at most 500 characters")
    if payload.action == "request_changes" and not (payload.reason or "").strip():
        raise _error(400, "say what has to change")
    if payload.metadata and payload.metadata.get("artifacts"):
        _unavailable("workspace artifact preservation")
    with _conn(board, mutate=True) as (slug, conn):
        task = _task(conn, task_id)
        if payload.expected_run_id not in (None, task.current_run_id):
            raise _error(409, "This attempt is no longer current. Check the history for a newer attempt.")
    ended = None
    if payload.force and task.status == "running" and task.current_run_id is not None:
        with kanban_scope(replace(owner, board=slug)):
            result = await _dispatch_adapter().force_review(
                task_id, ReviewHandoff(payload.summary, payload.metadata, payload.reviewer or None),
                reason=payload.reason, board=slug, expected_run_id=task.current_run_id)
        _refuse_recovery(result)
        ended = task.current_run_id
    else:
        def act(goal):
            with _conn(board, mutate=True) as (_slug, conn):
                try:
                    _review_change(conn, task_id, payload, owner.profile, goal)
                except kb.LiveClaimError as exc:
                    raise _error(409, _WORKER_ON_REVIEW) from exc
                except (ValueError, RuntimeError) as exc:
                    raise _error(400, str(exc)) from exc

        try:
            await _hand_in(board, act)
        except judge.NotDone as exc:
            raise _error(409, str(exc)) from exc
    await _withdraw(board, [task_id])
    with _conn(board) as (_slug, conn):
        task = _task(conn, task_id)
        return {"ok": True, "task": _task_view(task), **({"ended_run_id": ended} if ended is not None else {}),
                **({"workspace_kept": task.workspace_path} if payload.action == "accept" and task.workspace_path else {})}


class BulkTaskBody(UpdateTaskBody):
    ids: list[str]
    archive: bool = False
    reclaim_first: bool = False


@router.post("/tasks/bulk")
async def bulk_update(payload: BulkTaskBody, board: str | None = None):
    if not payload.ids:
        raise _error(400, "ids is required")
    kept: dict[str, str] = {}                # cards whose worker did not let go: nothing else is done to them
    for task_id in dict.fromkeys(payload.ids) if payload.reclaim_first else ():
        try:
            await _reclaim_first(task_id, board)
        except HTTPException as exc:
            kept[task_id] = str(exc.detail)
    judged: list[str] = []                   # goal cards: each one is handed in by itself, after the others
    answer = await asyncio.to_thread(_bulk_update, payload, board, kept, judged)
    for task_id in judged:
        def act(goal, task_id=task_id):
            one = payload.model_copy(update={"ids": [task_id]})
            return _bulk_update(one, board, {}, None, goal)["results"][0]
        try:
            outcome = await _hand_in(board, act)
        except judge.NotDone as exc:
            outcome = {"id": task_id, "ok": False, "error": str(exc)}
        answer["results"] = [outcome if row["id"] == task_id else row for row in answer["results"]]
    await _withdraw(board, [row["id"] for row in answer["results"] if row["ok"]],
                    "archived" if payload.archive else payload.status or _new_agent(payload))
    return answer


def _bulk_update(payload: BulkTaskBody, board: str | None, kept: dict[str, str], judged: list[str] | None, goal=None):
    change = UpdateTaskBody(**payload.model_dump(exclude={"ids", "archive", "reclaim_first"}))
    if payload.archive:
        change.status = "archived"
    with _conn(board, mutate=True) as (slug, conn):
        _refuse_unsafe_pin(change, [task for task_id in payload.ids if (task := kb.get_task(conn, task_id))])
        outcomes = []
        for task_id in payload.ids:
            if task_id in kept:
                outcomes.append({"id": task_id, "ok": False, "error": kept[task_id]})
                continue
            try:
                _apply_patch(conn, task_id, change, slug, goal)
                outcomes.append({"id": task_id, "ok": True})
            except judge.VerdictNeeded:
                if judged is None:
                    raise
                judged.append(task_id)
                outcomes.append({"id": task_id, "ok": False, "error": "this card waits for its judge"})
            except (HTTPException, ValueError, RuntimeError) as exc:
                outcomes.append({"id": task_id, "ok": False, "error": getattr(exc, "detail", str(exc))})
        return {"results": outcomes}


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, board: str | None = None):
    with _conn(board, mutate=True) as (_slug, conn):
        _active_guard(conn, task_id, destructive=True)
        if not kb.delete_task(conn, task_id):
            raise _error(404, "task not found")
        return {"deleted": True, "task_id": task_id}


def _task_attachment_root(task_id: str, board: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", task_id):
        raise _error(404, "attachment path unavailable")
    home = _scope().home.expanduser().resolve()
    expected_root = home / "kanban" / "attachments" if board == kb.DEFAULT_BOARD else kb.board_dir(board) / "attachments"
    root = kb.attachments_root(board)
    if root.resolve() != expected_root:
        raise _error(404, "attachment root unavailable")
    task_root = kb.task_attachments_dir(task_id, board)
    if task_root.resolve() != root / task_id:
        raise _error(404, "task attachment root unavailable")
    return task_root


def _checked_attachment(conn, attachment_id: int, board: str):
    att = kb.get_attachment(conn, attachment_id)
    if att is None:
        raise _error(404, "attachment not found")
    _task(conn, att.task_id)
    task_root = _task_attachment_root(att.task_id, board)
    stored = Path(att.stored_path).resolve()
    if stored.parent != task_root or stored.name != att.filename:
        raise _error(404, "attachment file unavailable")
    return att, stored


@router.get("/tasks/{task_id}/attachments")
def list_task_attachments(task_id: str, board: str | None = None):
    with _conn(board) as (_slug, conn):
        _task(conn, task_id)
        return {"attachments": [_attachment_view(a) for a in kb.list_attachments(conn, task_id)]}


@router.post("/tasks/{task_id}/attachments")
async def upload_task_attachment(task_id: str, request: Request, board: str | None = None):
    # The repo's approved runtime has no python-multipart. Parse one bounded
    # multipart file with stdlib email; never buffer beyond the 25 MiB cap plus
    # a small header envelope. The donor filename sanitizer is still canonical.
    content_type = request.headers.get("content-type", "")
    if not content_type.lower().startswith("multipart/form-data;"):
        raise _error(415, "multipart/form-data file upload required")
    maximum = kb.KANBAN_ATTACHMENT_MAX_BYTES + 1024 * 1024
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > maximum:
            raise _error(413, "attachment exceeds 25 MB limit")
    header = Message()
    header["Content-Type"] = content_type
    boundary = header.get_boundary()
    if not boundary or not 1 <= len(boundary) <= 70 or not boundary.isascii():
        raise _error(400, "invalid multipart boundary")
    if raw.count(b"--" + boundary.encode("ascii")) > 3:
        raise _error(400, "only one file field is allowed")
    message = BytesParser(policy=policy.default).parsebytes(
        ("MIME-Version: 1.0\r\nContent-Type: " + content_type + "\r\n\r\n").encode() + raw)
    if not message.is_multipart():
        raise _error(400, "invalid multipart upload")
    parts = list(message.iter_parts())
    if len(parts) != 1 or parts[0].is_multipart():
        raise _error(400, "exactly one file field is required")
    part = parts[0]
    if part.get_param("name", header="content-disposition") != "file" or part.get_filename() is None:
        raise _error(400, "exactly one file field is required")
    data = part.get_payload(decode=True)
    if data is None:
        raise _error(400, "invalid file payload")
    if len(data) > kb.KANBAN_ATTACHMENT_MAX_BYTES:
        raise _error(413, "attachment exceeds 25 MB limit")

    def save():
        with _conn(board, mutate=True) as (slug, conn):
            _task(conn, task_id)
            try:
                safe_name = kb._safe_attachment_name(part.get_filename() or "")
            except ValueError as exc:
                raise _error(400, str(exc)) from exc
            dest_dir = _task_attachment_root(task_id, slug)
            dest_dir.mkdir(parents=True, exist_ok=True)
            path = kb._collision_free_path(dest_dir, safe_name)
            try:
                with path.open("xb") as output:
                    output.write(data)
                att_id = kb.add_attachment(conn, task_id, filename=path.name, stored_path=str(path),
                                           content_type=part.get_content_type(), size=len(data),
                                           uploaded_by=_scope().profile)
            except Exception:
                path.unlink(missing_ok=True)
                raise
            att = kb.get_attachment(conn, att_id)
            return {"attachment": _attachment_view(att)}
    return await asyncio.to_thread(save)


@router.get("/attachments/{attachment_id}")
def download_attachment(attachment_id: int, board: str | None = None):
    with _conn(board) as (slug, conn):
        att, stored = _checked_attachment(conn, attachment_id, slug)
        if not stored.is_file():
            raise _error(404, "attachment file missing on disk")
        return FileResponse(str(stored), filename=att.filename, media_type=att.content_type or "application/octet-stream")


@router.delete("/attachments/{attachment_id}")
def remove_attachment(attachment_id: int, board: str | None = None):
    with _conn(board, mutate=True) as (slug, conn):
        att, _stored = _checked_attachment(conn, attachment_id, slug)
        _active_guard(conn, att.task_id)
        if kb.delete_attachment(conn, attachment_id) is None:
            raise _error(404, "attachment not found")
        return {"ok": True, "id": attachment_id}


@router.get("/runs/{run_id}")
def get_run(run_id: int, board: str | None = None):
    with _conn(board) as (_slug, conn):
        return {"run": asdict(_run(conn, run_id))}


@router.get("/workers/active")
def list_active_workers(board: str | None = None):
    with _conn(board) as (_slug, conn):
        from .dispatcher import _probe_attempt_receipt
        from .upstream import kanban_db_dispatch as kbd

        rows = conn.execute("SELECT r.id AS run_id, r.task_id, t.title AS task_title, t.status AS task_status, "
                            "t.assignee AS task_assignee, r.profile, r.worker_pid, r.worker_started_at, "
                            "r.started_at, r.claim_lock, r.claim_expires, r.last_heartbeat_at, "
                            "r.max_runtime_seconds FROM task_runs r JOIN tasks t ON t.id = r.task_id "
                            "AND t.current_run_id = r.id WHERE r.ended_at IS NULL AND r.status = 'running' "
                            "AND t.status = 'running' AND r.claim_lock IS NOT NULL "
                            "AND t.claim_lock = r.claim_lock ORDER BY r.started_at").fetchall()
        native = {}
        if any(row["worker_pid"] is None and row["claim_lock"].startswith("nerva:") for row in rows):
            try:
                native = {r["run_id"]: r for r in conn.execute(
                    "SELECT id, task_id, run_id, state, recovery_dev, recovery_ino, recovery_pid "
                    "FROM nerva_dispatches WHERE state='running' AND run_id IS NOT NULL")}
            except sqlite3.OperationalError as exc:
                if "no such table: nerva_dispatches" not in str(exc):
                    raise _error(503, "active worker status unavailable") from exc
                native = {}  # a board created before native dispatch existed
        workers = []
        for row in rows:
            if row["worker_pid"] is not None:
                active = (kbd._pid_alive(row["worker_pid"])
                          and (row["worker_started_at"] == kbd.UNVERIFIED_WORKER_FINGERPRINT
                               or not kbd._pid_recycled(row["worker_pid"], row["worker_started_at"])))
            else:
                record = native.get(row["run_id"])
                active = False
                if row["claim_lock"].startswith("nerva:"):
                    if (record is None or record["task_id"] != row["task_id"]
                            or row["claim_lock"] != "nerva:" + record["id"]):
                        status = "unverifiable"
                    else:
                        with _probe_attempt_receipt(_scope().home, record, observer=True) as status:
                            pass
                    if status == "unverifiable":
                        # A normal finish may have removed the receipt since the first SELECT.
                        current = conn.execute(
                            "SELECT 1 FROM task_runs r JOIN tasks t ON t.id=r.task_id "
                            "AND t.current_run_id=r.id WHERE r.id=? AND r.task_id=? "
                            "AND r.status='running' AND r.ended_at IS NULL "
                            "AND t.status='running' AND r.claim_lock=? AND t.claim_lock=?",
                            (row["run_id"], row["task_id"], row["claim_lock"], row["claim_lock"]),
                        ).fetchone()
                        if current is not None:
                            raise _error(503, "active worker status unavailable")
                        continue
                    active = status == "held"
            if active:
                worker = dict(row)
                worker.pop("worker_started_at")
                workers.append(worker)
        return {"workers": workers, "count": len(workers), "checked_at": int(time.time())}


@router.get("/diagnostics")
def list_diagnostics(board: str | None = None, severity: str | None = None):
    with _conn(board) as (slug, conn):
        diagnoses = _diagnostics(conn, slug)
        result = []
        for task_id, entries in diagnoses.items():
            kept = [d for d in entries if kd.severity_at_or_above(d.get("severity"), severity)]
            if not kept:
                continue
            task = kb.get_task(conn, task_id)
            result.append({"task_id": task_id, "task_title": task.title if task else None,
                           "task_status": task.status if task else None,
                           "task_assignee": task.assignee if task else None, "diagnostics": kept})
        order = {s: i for i, s in enumerate(kd.SEVERITY_ORDER)}
        result.sort(key=lambda row: (-order.get(row["diagnostics"][0]["severity"], -1),
                                     -(row["diagnostics"][0].get("last_seen_at") or 0)))
        return {"diagnostics": result, "count": sum(len(r["diagnostics"]) for r in result)}


@router.get("/stats")
def get_stats(board: str | None = None):
    with _conn(board) as (_slug, conn):
        return kb.board_stats(conn)


@router.get("/assignees")
def get_assignees(board: str | None = None):
    with _conn(board) as (_slug, conn):
        return {"assignees": kb.known_assignees(conn)}


class CreateBoardBody(StrictBody):
    slug: str
    name: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    default_workdir: str | None = None
    project_id: str | None = None
    switch: bool = False


class RenameBoardBody(StrictBody):
    #: True: nothing on this board is proposed or started until it is set to false.
    dispatch_paused: bool | None = Field(default=None, strict=True)
    name: str | None = None
    description: str | None = None
    icon: str | None = None
    color: str | None = None
    default_workdir: str | None = None
    project_id: str | None = None


def _board_counts(slug: str):
    if not kb.kanban_db_path(slug).exists():
        return {}
    with closing(kb.connect(board=slug)) as conn:
        return {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status")}


def _board_workspace_path(raw: str) -> str:
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise ValueError("board workdir requires an absolute directory")
    path = FileScope.from_env().resolve(str(candidate))
    if not path.is_dir():
        raise ValueError("board workdir must be an existing directory")
    return str(path)


def _annotate_board(meta: dict) -> dict:
    """Project/workspace projection uses the same current roots as task creation."""
    try:
        primary = None
        project_name = None
        if meta.get("project_id"):
            # An unavailable legacy link remains visible; task creation still
            # refuses it rather than silently choosing another project.
            with suppress(ValueError):
                _, project_name, primary = projects.resolve_project(meta["project_id"])
        workdir = meta.get("default_workdir") or primary
        kind = "scratch"
        if workdir:
            path = Path(_board_workspace_path(str(workdir)))
            kind = "worktree" if _git_root(FileScope.from_env(), path) else "dir"
        return {**meta, "default_workspace_kind": kind, "project_name": project_name}
    except (FileScopeError, PermissionError) as exc:
        raise _error(403, str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise _error(400, str(exc)) from exc


def _shown_board(meta: dict) -> dict:
    """:func:`_annotate_board` of a board as it is, for a page. A folder that is gone since says nothing
    about the board or about what was just done to it; a new card there is refused with the reason.
    Nor does a project that cannot be looked up (its database is damaged)."""
    try:
        return _annotate_board(meta)
    except (HTTPException, sqlite3.Error):
        return {**meta, "default_workspace_kind": None, "project_name": None}


def _board_workspace_updates(payload, current: dict) -> dict:
    """Validate the complete prospective metadata before any board write."""
    changes = {}
    try:
        if "project_id" in payload.model_fields_set:
            requested = (payload.project_id or "").strip()
            project_id, _, primary = projects.resolve_project(requested)
            changes["project_id"] = project_id or ""
            if "default_workdir" not in payload.model_fields_set:
                old_primary = None
                if current.get("project_id"):
                    with suppress(ValueError):
                        _, _, old_primary = projects.resolve_project(current["project_id"])
                previous = current.get("default_workdir")
                if not previous or previous == old_primary:
                    changes["default_workdir"] = primary or ""
        if "default_workdir" in payload.model_fields_set:
            raw = (payload.default_workdir or "").strip()
            changes["default_workdir"] = _board_workspace_path(raw) if raw else ""
        prospective = {**current, **{k: v or None for k, v in changes.items()}}
        _annotate_board(prospective)
        return changes
    except (FileScopeError, PermissionError) as exc:
        raise _error(403, str(exc)) from exc
    except ValueError as exc:
        raise _error(400, str(exc)) from exc


@router.get("/boards")
def list_boards(include_archived: bool = False):
    _scope()
    _managed_board(kb.DEFAULT_BOARD)                 # the folder of all boards: nothing is listed from another one
    boards, current = [], kb.get_current_board()
    for meta in kb.list_boards(include_archived=include_archived):
        slug = meta["slug"]
        counts, paused, total = {}, None, None       # one board that cannot be read leaves the others on the page
        try:
            _managed_board(slug)
        except HTTPException:                        # it leads out of the data home: only its name here is told
            meta = {"slug": slug, "name": slug, "archived": False}
        else:
            with suppress(sqlite3.Error, RuntimeError, OSError):
                counts, paused = _board_counts(slug), wakes.board_is_paused(slug)
                total = sum(n for status, n in counts.items() if status != "archived")
            meta = _shown_board(meta)
        boards.append({**meta, "is_current": slug == current, "counts": counts, "dispatch_paused": paused, "total": total})
    return {"boards": boards, "current": current}


@router.post("/boards")
def create_board(payload: CreateBoardBody):
    _scope(mutate=True)
    slug = _managed_board(payload.slug)
    updates = _board_workspace_updates(payload, kb.read_board_metadata(slug))
    try:
        meta = kb.create_board(slug, name=payload.name, description=payload.description,
                               icon=payload.icon, color=payload.color, **updates)
    except ValueError as exc:
        raise _error(400, str(exc)) from exc
    if payload.switch:
        select_board(slug)
    return {"board": _annotate_board(meta),
            "current": slug if payload.switch else _board(None)}


@router.patch("/boards/{slug}")
def rename_board(slug: str, payload: RenameBoardBody):
    _scope(mutate=True)
    slug = _board(slug)

    def set_pause():
        if payload.dispatch_paused is not None:
            with _conn(slug, mutate=True) as (_slug, conn):
                wakes.set_paused(conn, payload.dispatch_paused)

    if payload.model_fields_set == {"dispatch_paused"}:
        # board.json stays as it is: an approval covers it, and a pause must not void one.
        set_pause()
        return {"board": {**_shown_board(kb.read_board_metadata(slug)), "dispatch_paused": wakes.pause_shown(slug)}}
    updates = _board_workspace_updates(payload, kb.read_board_metadata(slug))
    was = kb.read_board_metadata(slug)
    try:                                  # H495: as the board was shown, with its credentials masked
        name, description = restore_edit((was.get("name"), was.get("description")), (payload.name, payload.description))
    except MaskedEdit as exc:
        raise _error(400, str(exc)) from None
    set_pause()                           # after every reason to refuse the rest of the change
    meta = kb.write_board_metadata(slug, name=name, description=description,
                                   icon=payload.icon, color=payload.color, **updates)
    return {"board": {**_annotate_board(meta), "dispatch_paused": wakes.pause_shown(slug)}}


@router.delete("/boards/{slug}")
def delete_board(slug: str, delete: bool = False):
    _scope(mutate=True)
    slug = _board(slug)
    if slug == _board(None):
        raise _error(409, "cannot remove the current scoped board")
    if delete:
        _unavailable("hard board deletion")
    root = kb.board_dir(slug)
    if (root.is_symlink() or root.resolve() != kb.boards_root() / slug
            or (kb.boards_root() / "_archived").resolve() != kb.boards_root() / "_archived"):
        raise _error(403, "board archive path escapes the scoped data home")
    try:
        result = kb.remove_board(slug, archive=True)
    except ValueError as exc:
        raise _error(400, str(exc)) from exc
    return {"result": result, "current": _board(None)}


def _dispatch_adapter():
    coordinator = getattr(get_orch(), "_autonomy", None)
    adapter = coordinator.kanban_dispatcher() if coordinator else None
    if adapter is None:
        _unavailable("signed queue dispatch")
    return adapter


@router.post("/dispatch")
async def dispatch(dry_run: bool = False, max_n: int = Query(8, alias="max", ge=1, le=16), board: str | None = None):
    _scope(mutate=True)
    slug = _board(board)
    if dry_run:
        with _conn(slug) as (_slug, conn):
            return preview_board(conn, board=slug, limit=max_n, orch=get_orch())
    return await _dispatch_adapter().request(Principal(channel="web", admin=True), board=slug, limit=max_n)


# Preserve the donor route shapes while explicit Nerva adapters are built.
# Unsupported effects never launch local processes, call providers, edit profile
# config, open arbitrary filesystem paths, or claim successful work.
class EmptyBody(StrictBody):
    pass


class ReasonBody(StrictBody):
    reason: str | None = Field(default=None, max_length=500)


class RecoverRunBody(StrictBody):
    expected_run_id: int = Field(strict=True, ge=1, le=2**63 - 1)
    reason: str | None = Field(default=None, max_length=500)


class ReassignBody(StrictBody):
    profile: str | None = None
    reclaim_first: bool = False
    #: With reclaim_first: the run the owner was looking at. Another one keeps its card.
    expected_run_id: int | None = Field(default=None, strict=True, ge=1, le=2**63 - 1)
    reason: str | None = Field(default=None, max_length=500)


class ExportBoardBody(StrictBody):
    output: str = ""
    attachments: bool = True
    logs: bool = False


class ImportBoardBody(StrictBody):
    archive: str
    slug: str | None = None
    switch: bool = False


class EstimateBody(StrictBody):
    title: str = ""
    body: str | None = None


class OrchestrationBody(StrictBody):
    orchestrator_profile: str | None = None
    default_assignee: str | None = None
    auto_decompose: bool | None = None
    auto_promote_children: bool | None = None


class DescribeBody(StrictBody):
    description: str | None = None


class DescribeAutoBody(StrictBody):
    overwrite: bool = False


def _read_orchestration_doc() -> dict:
    return triage.settings(get_orch(), _scope().home)


def _orchestration_view() -> dict:
    """The settings, with what the local model may still be asked today (H469)."""
    orch = get_orch()
    try:
        used = triage.used_today()
    except (OSError, sqlite3.Error, RuntimeError):
        used = None                                         # the default board cannot be read; its page says so
    return {**_read_orchestration_doc(), "planning": {
        "used": used, "daily": triage.limit(orch, triage.DAILY), "per_pass": triage.limit(orch, triage.EACH_TICK)}}


@router.get("/config")
def get_config():
    context = _scope()
    orch = get_orch()
    get_setting = getattr(orch, "get_setting", None)
    max_w = int(get_setting("llm.kanban_max_workers", 2)) if callable(get_setting) else 2
    max_per = int(get_setting("llm.kanban_max_workers_per_agent", 1)) if callable(get_setting) else 1
    enabled = bool(
        callable(get_setting)
        and all(get_setting(k, False) is True for k in ("llm.kanban", "llm.kanban_dispatch", "llm.tool_loop_enabled"))
    )
    return {
        "board": _board(None),
        "profile": context.profile,
        "dispatch_enabled": enabled,
        "dispatch_paused": wakes.pause_shown(_board(None)),
        "max_workers": max(0, min(max_w, 16)),
        "max_workers_per_agent": max(0, min(max_per, 16)),
        "failure_limit": failure_limit(orch),
        "columns": list(COLUMNS),
    }


@router.get("/orchestration")
def get_orchestration():
    _scope()
    return _orchestration_view()


@router.put("/orchestration")
def set_orchestration(payload: OrchestrationBody):
    _scope(mutate=True)
    doc = _read_orchestration_doc()
    orch = get_orch()
    roster = set(getattr(orch, "agents", None) or {})
    for key in ("orchestrator_profile", "default_assignee"):
        if key in payload.model_fields_set:
            val = getattr(payload, key)
            clean = normalize_profile_name(val) if isinstance(val, str) and val.strip() else None
            if val and not clean:
                raise _error(400, f"invalid profile name for {key}")
            if clean and roster and clean not in roster:
                raise _error(400, f"unknown agent profile: {clean}")
            doc[key] = clean
    for key in ("resolved_orchestrator_profile", "resolved_default_assignee"):
        doc.pop(key)
    for key in ("auto_decompose", "auto_promote_children"):
        if key in payload.model_fields_set and getattr(payload, key) is not None:
            doc[key] = bool(getattr(payload, key))
    try:
        path = triage.settings_path(_scope().home)
        path.parent.mkdir(parents=True, exist_ok=True)
        with archive_safe.atomic_write(path) as fh:
            fh.write((json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"))
    except PermissionError as exc:
        raise _error(403, str(exc)) from exc
    return _orchestration_view()


@router.get("/model-options")
def model_options():
    _scope()
    orch = get_orch()
    router_obj = getattr(orch, "llm_router", None)
    models: list[str] = []
    providers: list[str] = ["local"]
    for attr in ("local_model", "cloud_model", "default_model"):
        val = getattr(router_obj, attr, None)
        if isinstance(val, str) and val.strip() and val.strip() not in models:
            models.append(val.strip())
    cat = getattr(router_obj, "available_models", None)
    if callable(cat):
        with suppress(Exception):
            for item in cat() or []:
                name = item.get("id") if isinstance(item, dict) else str(item)
                if name and name not in models:
                    models.append(name)
    with suppress(ImportError, OSError, ValueError, TypeError):
        from agents.core.llm.provider_profiles import list_profiles

        for prof in list_profiles():
            pid = prof.get("id") if isinstance(prof, dict) else getattr(prof, "id", None)
            if isinstance(pid, str) and pid and pid not in providers:
                providers.append(pid)
    return {
        "models": models,
        "providers": providers,
        "reasoning_efforts": ["low", "medium", "high"],
    }


@router.get("/projects")
def list_projects():
    _scope()
    try:
        return {"projects": projects.list_projects()}
    except PermissionError as exc:
        raise _error(403, str(exc)) from exc


@router.get("/home-channels")
def home_channels(task_id: str | None = None, board: str | None = None):
    _scope()
    if task_id is None:
        return notifier.channels(get_orch())
    with _conn(board) as (_slug, conn):
        _task(conn, task_id)
        return notifier.channels(get_orch(), conn, task_id)


@router.post("/tasks/{task_id}/home-subscribe/{platform}")
def subscribe_home(task_id: str, platform: str, board: str | None = None):
    with _conn(board, mutate=True) as (_slug, conn):
        _task(conn, task_id)
        notifier.subscribe(get_orch(), conn, task_id, platform)
        return {"ok": True, **notifier.channels(get_orch(), conn, task_id)}


@router.delete("/tasks/{task_id}/home-subscribe/{platform}")
def unsubscribe_home(task_id: str, platform: str, board: str | None = None):
    with _conn(board, mutate=True) as (_slug, conn):
        _task(conn, task_id)
        return {"ok": notifier.unsubscribe(get_orch(), conn, task_id, platform)}


@router.get("/tasks/{task_id}/log")
def task_log(task_id: str, tail: int | None = None, board: str | None = None):
    _scope()
    with _conn(board) as (_slug, conn):
        _task(conn, task_id)
        runs = conn.execute(
            "SELECT id, profile, status, outcome, started_at, ended_at, summary, error "
            "FROM task_runs WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
        events = conn.execute(
            "SELECT id, kind, payload, created_at FROM task_events WHERE task_id = ? ORDER BY id",
            (task_id,),
        ).fetchall()
        lines: list[str] = []
        for ev in events:
            said = ev["payload"] or ""
            if ev["kind"] == "goal_judged":
                said = json.dumps(judge.shown(kb._json_dict(said)), ensure_ascii=False)
            lines.append(f"[event #{ev['id']}] {ev['kind']} · {said}".rstrip(" ·"))
        for r in runs:
            state = r["outcome"] or r["status"] or "unknown"
            lines.append(f"[run #{r['id']}] profile={r['profile'] or 'worker'} state={state}")
            if r["summary"]:
                lines.append(f"  summary: {r['summary']}")
            if r["error"]:
                lines.append(f"  error: {r['error']}")
        cap = max(1, min(500, int(tail))) if tail is not None else 500
        bounded = lines[-cap:]
        content = "\n".join(bounded)
        return {
            "exists": bool(bounded),
            "size_bytes": len(content.encode("utf-8")),
            "content": content,
            "truncated": len(bounded) < len(lines),
        }


@router.get("/runs/{run_id}/inspect")
def inspect_run(run_id: int, board: str | None = None):
    owner = _scope()
    with _conn(board) as (_slug, conn):
        run = _run(conn, run_id)
        from .dispatcher import _probe_attempt_receipt
        from .upstream import kanban_db_dispatch as kbd

        row = conn.execute(
            "SELECT id, task_id, status, outcome, ended_at, worker_pid, worker_started_at, "
            "claim_lock, summary, error FROM task_runs WHERE id = ?",
            (run_id,),
        ).fetchone()
        if row is None or row["ended_at"] is not None or row["status"] != "running":
            return {
                "run_id": run.id,
                "worker_pid": run.worker_pid,
                "alive": False,
                "state": (row["outcome"] or row["status"]) if row else run.status,
                "detail": (row["summary"] or row["error"] or "run ended") if row else "run ended",
            }
        alive = False
        detail = "no active worker receipt"
        if row["worker_pid"] is not None:
            alive = (
                kbd._pid_alive(row["worker_pid"])
                and (
                    row["worker_started_at"] == kbd.UNVERIFIED_WORKER_FINGERPRINT
                    or not kbd._pid_recycled(row["worker_pid"], row["worker_started_at"])
                )
            )
            detail = "worker process running" if alive else "worker process exited"
        elif (row["claim_lock"] or "").startswith("nerva:"):
            try:
                record = conn.execute(
                    "SELECT id, task_id, run_id, state, recovery_dev, recovery_ino, recovery_pid "
                    "FROM nerva_dispatches WHERE run_id = ? ORDER BY id DESC LIMIT 1",
                    (run_id,),
                ).fetchone()
            except sqlite3.OperationalError:
                record = None
            if (
                record is not None
                and record["task_id"] == row["task_id"]
                and row["claim_lock"] == "nerva:" + record["id"]
            ):
                with _probe_attempt_receipt(owner.home, record, observer=True) as status:
                    alive = status == "held"
                    detail = (
                        "in-process Nerva worker active"
                        if alive
                        else "attempt receipt released; recoverable"
                    )
        return {
            "run_id": run.id,
            "worker_pid": run.worker_pid,
            "alive": alive,
            "state": "running" if alive else "interrupted",
            "detail": detail,
        }


async def _take_back(owner, board: str, task_id: str, run_id: int, *, reason: str | None, **options) -> dict:
    """Take a card from run *run_id* and answer what happened, or refuse with the reason."""
    with kanban_scope(replace(owner, board=board)):
        result = await _dispatch_adapter().recover_interrupted(
            task_id, board=board, expected_run_id=run_id, reason=reason, **options)
    _refuse_recovery(result)
    return result


def _refuse_recovery(result: dict) -> None:
    if not result.get("ok"):
        status = {"owner_required": 403, "governed_worker_unavailable": 503}.get(result.get("reason"), 409)
        raise _error(status, recovery_refusal(result))


async def _reclaim_first(task_id: str, board: str | None, *, expected_run_id: int | None = None,
                         reason: str | None = None) -> int | None:
    """Before a change to a card that is being worked on: its worker lets go. The run that ended."""
    owner = _scope(mutate=True)
    with _conn(board, mutate=True) as (slug, conn):
        task = _task(conn, task_id)
        if task.status != "running" or task.current_run_id is None:
            return None
        if expected_run_id not in (None, task.current_run_id):
            raise _error(409, "This attempt is no longer current. Check the history for a newer attempt.")
    result = await _take_back(owner, slug, task_id, task.current_run_id, reason=reason, stop_active=True)
    if result["status"] == "board_effect_preserved":
        raise _error(409, "This run had already recorded its outcome. Refresh the card and look at it first.")
    return task.current_run_id


@router.post("/runs/{run_id}/terminate")
async def terminate_run(run_id: int, payload: ReasonBody, board: str | None = None):
    owner = _scope(mutate=True)
    with _conn(board, mutate=True) as (slug, conn):
        run = _run(conn, run_id)
        if run.ended_at is not None or run.status != "running":
            raise _error(409, "This run has already ended.")
    result = await _take_back(owner, slug, run.task_id, run.id, reason=payload.reason, stop_active=True)
    return {"ok": True, "run_id": run.id, "status": result["status"]}


@router.post("/tasks/{task_id}/reclaim")
async def reclaim(task_id: str, payload: RecoverRunBody, board: str | None = None):
    owner = _scope(mutate=True)
    with _conn(board, mutate=True) as (slug, conn):
        _task(conn, task_id)
    return await _take_back(owner, slug, task_id, payload.expected_run_id, reason=payload.reason)


@router.post("/tasks/{task_id}/reassign")
async def reassign(task_id: str, payload: ReassignBody, board: str | None = None):
    _scope(mutate=True)
    ended = None
    if payload.reclaim_first:
        ended = await _reclaim_first(task_id, board, expected_run_id=payload.expected_run_id, reason=payload.reason)
    with _conn(board, mutate=True) as (_slug, conn):
        if _task(conn, task_id).status == "running":
            raise _error(409, "A worker is on this card. Stop the worker and reassign (reclaim_first), or wait "
                              "for it to finish.")
        _active_guard(conn, task_id)
        if not kb.reassign_task(conn, task_id, payload.profile or None, reclaim_first=False, reason=payload.reason):
            raise _error(409, "reassignment refused")
    await _withdraw(board, [task_id])
    return {"ok": True, "task_id": task_id, "assignee": payload.profile or None,
            **({"reclaimed_run_id": ended} if ended is not None else {})}


class DiagnosticActionBody(StrictBody):
    #: The warning, its button and the card as the page showed them: ``kind``, ``id`` and ``state``.
    diagnostic: str = Field(max_length=64)
    action: str = Field(max_length=300)
    state: str = Field(max_length=200)
    #: What the button asked for (its ``needs``).
    profile: str | None = Field(default=None, max_length=200)
    text: str | None = Field(default=None, max_length=diagnostic_actions.MAX_TEXT)
    #: Why, for the card's history, when a worker is stopped.
    reason: str | None = Field(default=None, max_length=500)


@router.post("/tasks/{task_id}/diagnostic-action")
async def press_diagnostic_action(task_id: str, payload: DiagnosticActionBody, board: str | None = None):
    """Do what one button of a warning says, if the card is still as the owner saw it."""
    owner = _scope(mutate=True)

    def look():
        with _conn(board, mutate=True) as (slug, conn):
            task = _task(conn, task_id)
            return slug, task, diagnostic_actions.offered(
                _diagnostics(conn, slug, [task_id])[task_id], refuse=_error,
                **payload.model_dump(exclude={"reason"}))

    slug, task, action = await asyncio.to_thread(look)
    step = action["id"].split(":", 1)[0]
    if step == "reclaim":
        said = await _press_reclaim(owner, slug, task, payload.reason)
    elif step == "reassign":
        answer = await reassign(task_id, ReassignBody(
            profile=payload.profile, reclaim_first=task.status == "running", expected_run_id=task.current_run_id,
            reason=payload.reason), slug)
        ended = answer.get("reclaimed_run_id")
        said = f"The card now belongs to {payload.profile}." + (f" Run #{ended} was ended." if ended is not None else "")
    elif step == "dispatch":
        said = await _press_dispatch(slug, task_id)
    elif step in {"complete", "to_todo"}:
        await update_task(task_id, UpdateTaskBody(status="done", summary=payload.text)
                          if step == "complete" else UpdateTaskBody(status="todo"), slug)
        said = "The card is done." if step == "complete" else "The card left triage."
    else:
        said = await asyncio.to_thread(_press_write, slug, task, action, step, payload)
        await _withdraw(slug, [task_id])

    def after():
        with _conn(slug) as (_slug, conn):
            return kb.get_task(conn, task_id)

    now = await asyncio.to_thread(after)
    if now is not None and now.status == "blocked":
        said += " It is still blocked: unblock it to let it go on."
    return {"ok": True, "said": said, "status": None if now is None else now.status}


async def _press_reclaim(owner, slug: str, task, reason: str | None) -> str:
    run = f"run #{task.current_run_id}"
    result = await _take_back(owner, slug, task.id, task.current_run_id, reason=reason, stop_active=True)
    return {
        "stopped": f"Stopped {run}. What it already did is not undone.",
        "recovered": f"Released the card from {run}, {released_because(result)}. Check what it left.",
        "already_recovered": f"The card was taken back from {run} before.",
        "board_effect_preserved": f"{run.capitalize()} had already recorded its outcome; that is kept.",
    }[result["status"]]


async def _press_dispatch(slug: str, task_id: str) -> str:
    answer = await _dispatch_adapter().request(Principal(channel="web", admin=True), board=slug, limit=16)
    if not answer.get("ok"):
        raise _error(409, f"Nothing was asked: {answer.get('reason') or 'the board refused'}.")
    if answer["status"] == "busy":
        raise _error(409, "The board is being looked after right now. Try again in a moment.")
    mine = next((row for row in answer["queued"] if row["task_id"] == task_id), None)
    if mine is None:
        def why():
            with _conn(slug) as (_slug, conn):
                task = kb.get_task(conn, task_id)
                return task and diagnostic_actions.Board(conn, get_orch(), slug).not_proposed(task)

        raise _error(409, "This card was not asked for. "
                          + (await asyncio.to_thread(why) or "Refresh it and look again."))
    others = len(answer["queued"]) - 1
    return (f"It waits for your approval: item {mine['queue_id']} in the approval queue."
            + (f" So do {others} more of this board." if others else ""))


def _press_write(slug: str, task, action: dict, step: str, payload: DiagnosticActionBody) -> str:
    """The presses that are one write on the board."""
    with _conn(slug, mutate=True) as (_slug, conn):
        if step == "unblock":
            with kb.write_txn(conn):                 # two pages that press at once: the first one does it
                if (diagnostic_actions.state_now(conn, task.id) != payload.state
                        or not kb.unblock_task(conn, task.id, allow_nested=True)):
                    raise _error(409, "The card changed since you opened it, so nothing was done. Refresh it and look again.")
            kb.recompute_ready(conn)
            now = kb.get_task(conn, task.id).status
            return "The card goes on." if now != "todo" else "The card goes on when the cards it waits for are done."
        if step == "unlink":
            _step, parent, child = action["id"].split(":")
            if not kb.unlink_tasks(conn, parent, child):
                raise _error(409, "These cards are not linked any more.")
            return f"{child} does not wait for {parent} any more."
        if step == "correct":
            try:
                (text,) = restore_edit((action["current"],), (payload.text,))
            except MaskedEdit as exc:
                raise _error(400, str(exc)) from None
            if not kb.edit_task(conn, task.id, result=text if task.result in (None, action["current"]) else task.result,
                                summary=text, board=slug):
                raise _error(409, "Only the summary of a finished card can be corrected.")
            return "The summary is corrected."
    raise _error(400, "unknown action")


@router.post("/tasks/{task_id}/specify")
async def specify(task_id: str, payload: EmptyBody, board: str | None = None):
    owner = _scope(mutate=True)
    slug = _card_on(task_id, board)
    outcome = await _planned(triage.specify(get_orch(), task_id, board=slug, author=owner.profile, home=owner.home))
    return {"ok": True, "task": _planned_card(slug, outcome.task_id)}


def _card_on(task_id: str, board: str | None) -> str:
    with _conn(board) as (slug, conn):
        _task(conn, task_id)
    return slug


def _planned_card(slug: str, task_id: str) -> dict:
    with _conn(slug) as (_slug, conn):
        return _task_view(_task(conn, task_id))


async def _planned(asked):
    try:
        return await asked
    except triage.BudgetSpent as exc:
        raise _error(429, f"Nothing was changed: {exc}.") from exc
    except planner.PlannerUnavailable as exc:
        raise _error(503, f"Nothing was changed: {exc}.") from exc
    except (planner.CardChanged, ValueError) as exc:        # NotInTriage is one of these
        raise _error(409, f"Nothing was changed: {exc}.") from exc


@router.post("/tasks/{task_id}/decompose")
async def decompose(task_id: str, payload: EmptyBody, board: str | None = None):
    """Split a card among the agents that fit; ``children`` is empty when it was written out instead."""
    owner = _scope(mutate=True)
    slug = _card_on(task_id, board)
    outcome = await _planned(triage.decompose(get_orch(), task_id, board=slug, author=owner.profile, home=owner.home))
    return {"ok": True, "children": list(outcome.children), "held": outcome.held, "task": _planned_card(slug, task_id)}


class SwarmWorker(StrictBody):
    profile: str = Field(max_length=64)
    title: str = Field(max_length=swarm.MAX_TITLE)


class SwarmBody(StrictBody):
    goal: str = Field(max_length=swarm.MAX_GOAL)
    workers: list[SwarmWorker] = Field(min_length=1, max_length=swarm.MAX_WORKERS)
    verifier: str = Field(max_length=64)
    synthesizer: str = Field(max_length=64)
    tenant: str | None = Field(default=None, max_length=200)
    priority: int = Field(default=0, ge=-1_000_000, le=1_000_000)
    idempotency_key: str | None = Field(default=None, max_length=200)


def create_swarm(payload: SwarmBody, board: str | None = None):
    """Workers side by side, a verifier under all of them, a synthesizer under the verifier (H470)."""
    with _conn(board, mutate=True) as (slug, conn):         # SwarmRefused is a ValueError: a 400 with its reason
        return {"ok": True, "swarm": swarm.create(
            conn, payload.goal, [swarm.Worker(one.profile, one.title) for one in payload.workers], payload.verifier,
            payload.synthesizer, agents=triage.takers(get_orch()), board=slug, tenant=payload.tenant,
            priority=payload.priority, idempotency_key=payload.idempotency_key)}


def get_swarm(root: str, board: str | None = None):
    with _conn(board, read_only=True) as (_slug, conn):
        try:
            return {"swarm": swarm.view(conn, root)}
        except swarm.SwarmRefused as exc:
            raise _error(404, str(exc)) from exc


@router.post("/estimate")
async def estimate(payload: EstimateBody):
    _scope()
    if not payload.title.strip():
        raise _error(400, "the card needs a title first")
    return await _estimated(payload.title, payload.body)


async def _estimated(title: str, body: str | None) -> dict:
    orch = get_orch()
    return await _planned(triage.within_budget(
        orch, lambda: planner.estimate(getattr(orch, "llm_router", None), title, body)))


@router.post("/tasks/{task_id}/estimate")
async def estimate_task(task_id: str, board: str | None = None):
    _scope()
    with _conn(board) as (_slug, conn):
        task = _task(conn, task_id)
    return await _estimated(task.title, task.body)


@router.post("/boards/{slug}/export")
def export_board(slug: str, payload: ExportBoardBody):
    _scope(mutate=True)
    slug = _board(slug)
    from . import transfer as kanban_transfer

    try:
        res = kanban_transfer.export_board_archive(
            slug,
            payload.output,
            include_attachments=payload.attachments,
            include_logs=payload.logs,
        )
    except kanban_transfer.BoardNotFoundError as exc:
        raise _error(404, str(exc)) from exc
    except PermissionError as exc:
        raise _error(403, str(exc)) from exc
    except ValueError as exc:
        raise _error(400, str(exc)) from exc
    return res


@router.post("/boards/import")
def import_board(payload: ImportBoardBody):
    _scope(mutate=True)
    from . import transfer as kanban_transfer

    try:
        res = kanban_transfer.import_board_archive(
            payload.archive,
            payload.slug,
            activate=payload.switch,
            allow_rename=not (payload.slug or "").strip(),       # a name you chose is that name or none
        )
    except kanban_transfer.BoardNotFoundError as exc:
        raise _error(404, str(exc)) from exc
    except kanban_transfer.BoardAlreadyExistsError as exc:
        raise _error(409, str(exc)) from exc
    except PermissionError as exc:
        raise _error(403, str(exc)) from exc
    except (ValueError, archive_safe.ArchiveRejected) as exc:
        raise _error(400, str(exc)) from exc
    return res


@router.post("/boards/{slug}/switch")
def switch_board(slug: str):
    _scope(mutate=True)
    slug = _board(slug)
    select_board(slug)
    return {"ok": True, "current": slug}


@router.get("/profiles")
def profiles():
    _scope()
    agents = getattr(get_orch(), "agents", None)
    if not isinstance(agents, Mapping):
        raise _error(503, "live agent roster unavailable")
    return {
        "profiles": [
            {"name": name, "is_default": False, "description": said, "description_auto": False}
            for name, said in triage.roster(get_orch()).items()
        ],
        "editable": False,
    }


@router.patch("/profiles/{profile_name}")
def update_profile(profile_name: str, payload: DescribeBody):
    _scope(mutate=True)
    _unavailable("profile configuration")


@router.post("/profiles/{profile_name}/describe-auto")
def describe_auto(profile_name: str, payload: DescribeAutoBody):
    _scope(mutate=True)
    _unavailable("auxiliary profile description")


# HTTP router has no WebSocket route. The host authenticates upgrades and uses
# these copied polling helpers under the same request-local Nerva scope.
_EVENT_POLL_SECONDS = 0.3


def _since_param(ws: WebSocket) -> int | None:
    raw = ws.query_params.get("since")
    if raw is None or not str(raw).strip():
        return None
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return None


def _ws_board(raw: str | None) -> str | None:
    try:
        return kb._normalize_board_slug(raw) if raw else None
    except ValueError:
        return None


#: The most events one message of the live stream, or one page of it, holds.
_EVENT_PAGE = 200


def _event_view(row: sqlite3.Row) -> dict:
    try:
        payload = json.loads(row["payload"]) if row["payload"] else None
    except (TypeError, ValueError):
        payload = None
    return {**dict(row), "payload": judge.shown(payload)}


def events_page(
    since: int | None = None, task_id: str | None = None, assignee: str | None = None,
    tenant: str | None = None, kinds: str | None = None, board: str | None = None,
) -> dict:
    """What happened on one board after the event *since*, oldest first: the live stream, read page by
    page. ``cursor`` is the next *since*, and ``more`` says that another page is there already. Without
    *since* only the place to follow from is told. ``board`` names the board that was read."""
    with _conn(board, read_only=True) as (slug, conn):
        if task_id is not None and kb.get_task(conn, task_id) is None:
            raise _error(404, f"no card {task_id} on board {slug}")
        latest = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0])
        if since is None:
            return {"board": slug, "cursor": latest, "more": False, "events": []}
        wanted = [kind.strip() for kind in (kinds or "").split(",") if kind.strip()]
        where, args = ["e.id > ?"], [since]
        for column, value in (("e.task_id", task_id), ("t.assignee", kb._canonical_assignee(assignee)),
                              ("t.tenant", tenant)):
            if value:
                where.append(f"{column} = ?")
                args.append(value)
        if wanted:
            where.append(f"e.kind IN ({','.join('?' * len(wanted))})")
        rows = conn.execute(
            "SELECT e.id, e.task_id, e.run_id, e.kind, e.payload, e.created_at, t.title, t.assignee "  # nosec B608
            f"FROM task_events e LEFT JOIN tasks t ON t.id = e.task_id WHERE {' AND '.join(where)} "
            f"ORDER BY e.id ASC LIMIT {_EVENT_PAGE + 1}", (*args, *wanted)).fetchall()
        more, rows = len(rows) > _EVENT_PAGE, rows[:_EVENT_PAGE]
        return {"board": slug, "cursor": int(rows[-1]["id"]) if more else latest, "more": more,
                "events": [_event_view(row) for row in rows]}


def make_database(board: str | None) -> None:
    """Make the database of a board that has none yet, as the page of the board does. Its own scope may write."""
    with _conn(board, mutate=True):
        pass


def has_database(board: str | None) -> bool:
    return kb.kanban_db_path(_board(board)).is_file()


class _EventTail:
    """One board-local WAL reader on a dedicated thread, with its Nerva scope copied."""

    def __init__(self, board: str | None):
        self._board = _board(board)
        self._conn: sqlite3.Connection | None = None
        self._executor: ThreadPoolExecutor | None = None

    def _connection(self) -> sqlite3.Connection:
        _scope()
        if self._conn is None:
            with kb.scoped_current_board(self._board):
                self._conn = kb.connect(board=self._board)
        return self._conn

    def _latest(self) -> int:
        return int(self._connection().execute("SELECT COALESCE(MAX(id), 0) FROM task_events").fetchone()[0])

    def _fetch(self, cursor: int) -> tuple[int, list[dict]]:
        rows = self._connection().execute(
            "SELECT id, task_id, run_id, kind, payload, created_at "
            f"FROM task_events WHERE id > ? ORDER BY id ASC LIMIT {_EVENT_PAGE}", (cursor,)).fetchall()  # nosec B608
        return (int(rows[-1]["id"]) if rows else cursor), [_event_view(row) for row in rows]

    def _close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    async def _run(self, fn, *args):
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="kanban-events")
        ctx = copy_context()
        return await asyncio.get_running_loop().run_in_executor(self._executor, ctx.run, fn, *args)

    async def latest(self) -> int:
        return await self._run(self._latest)

    async def poll(self, cursor: int) -> tuple[int, list[dict]]:
        return await self._run(self._fetch, cursor)

    async def shutdown(self):
        if self._executor is None:
            return
        try:
            await self._run(self._close)
        finally:
            self._executor.shutdown(wait=True, cancel_futures=True)
            self._executor = None

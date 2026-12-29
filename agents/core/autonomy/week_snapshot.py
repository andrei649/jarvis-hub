"""What the weekly review is handed: the week's tasks, already sorted by the hub.

Read-only. It covers the task board (every board that is not archived) and the approval
queue. The groups come from the stored status and times, never from a model:

* ``completed``: finished in the last seven days, also when archived since;
* ``carried_over``: still open and opened before those seven days, whatever its status;
* ``blocked``: with the recorded reason. A queue task that waits for the owner is blocked;
* ``next_actions``: ready on the board, or approved in the queue and not started;
* ``other_open``: every other open task that is not in one of the groups above.

An open task can be in ``carried_over`` and in ``blocked`` or ``next_actions``. A finished one
is only in ``completed``. A list that could not be read is named in ``gaps``.

Work of a strictly local agent keeps its place in a group, but its title and reason are held
unless the caller knows that no other machine answers (``hold_local=False``).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from ..memory.local_hold import is_local_only

logger = logging.getLogger(__name__)

WEEK_SECONDS = 7 * 86_400
#: Rows a group lists. The rest are counted in ``not_listed``, so a small model still has room.
MAX_ROWS = 25
MAX_TITLE = 160
MAX_REASON = 240
#: Queue rows read per status, newest first. Reaching it is a gap, not a silent cut.
MAX_QUEUE_ROWS = 1000
NO_REASON = "no reason recorded"
HELD = "[held: work of {agent}, a strictly local agent]"

_QUEUE_OPEN = ("proposed", "blocked", "deferred", "approved", "running")
_QUEUE_WAITS = {"proposed": "waiting for your decision", "blocked": "waiting for your decision"}


def _epoch(iso: str) -> float:
    try:
        value = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return 0.0
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).timestamp()


def _row(where: str, tid: object, title: str, status: str, opened: float, *, done: float | None = None,
         reason: str | None = None, ready: bool = False, priority: int = 0,
         agents: tuple[str | None, ...] = ()) -> dict[str, Any]:
    return {"list": where, "id": tid, "title": title, "status": status, "opened": opened, "done": done,
            "reason": reason, "ready": ready, "priority": priority,
            "local": next((name.strip().lower() for name in agents if is_local_only(name)), None)}


def _queue_rows(queue: Any, start: float) -> tuple[list[dict], list[str]]:
    rows, gaps = [], []
    since = datetime.fromtimestamp(start, UTC).isoformat()
    for status in ("done", *_QUEUE_OPEN):
        found = queue.list(status=status, limit=MAX_QUEUE_ROWS, updated_since=since if status == "done" else None)
        if len(found) == MAX_QUEUE_ROWS:
            gaps.append(f"only the newest {MAX_QUEUE_ROWS} {status} tasks of the approval queue were read")
        rows += [_row("approval queue", task.id, task.title, status, _epoch(task.created_at),
                      done=_epoch(task.updated_at) if status == "done" else None,
                      reason=_QUEUE_WAITS.get(status), ready=status == "approved", agents=(task.agent,))
                 for task in found]
    return rows, gaps


def _block_reason(conn: sqlite3.Connection, task: Any) -> str:
    """Why this card is blocked now: the newest block, not one that was lifted since."""
    from ..kanban.upstream import kanban_db as kb

    for event in conn.execute(
        "SELECT kind, payload FROM task_events WHERE task_id = ? AND kind IN "
        "('blocked', 'block_loop_detected', 'gave_up', 'unblocked', 'status') ORDER BY id DESC", (task.id,),
    ):
        if event["kind"] in ("unblocked", "status"):
            break
        payload = kb._json_dict(event["payload"])
        reason = payload.get("reason")
        if not reason and event["kind"] == "gave_up":
            reason = task.last_failure_error
        if isinstance(reason, str) and reason.strip() and reason != "initial_status":   # opened as blocked
            return reason
        if not payload.get("classified_in_place"):
            break           # an older block ended, also when the card was promoted rather than unblocked
    return NO_REASON


def _board_rows(start: float) -> tuple[list[dict], list[str]]:
    from ..kanban.context import KanbanContext, kanban_scope
    from ..kanban.upstream import kanban_db as kb
    from ..paths import data_path

    rows, gaps = [], []
    # A scope that cannot mutate opens the board files read-only and migrates nothing.
    with kanban_scope(KanbanContext(data_path("kanban"), "owner", can_mutate=False)):
        for board in kb.list_boards(include_archived=False):
            slug = board["slug"]
            if not kb.kanban_db_path(board=slug).exists():
                continue                    # nothing was ever put on it
            found = []
            try:
                with kb.connect_closing(board=slug) as conn:
                    conn.execute("BEGIN")   # one moment of the board, also while a worker writes
                    for raw in conn.execute(
                        "SELECT * FROM tasks WHERE status NOT IN ('done', 'archived') OR completed_at >= ?",
                        (start,),
                    ).fetchall():
                        task = kb.Task.from_row(raw)
                        finished = task.status in ("done", "archived")
                        # A card that keeps blocking for one cause is parked in triage for the owner.
                        stuck = task.status == "blocked" or (
                            task.status == "triage" and task.block_recurrences >= kb.BLOCK_RECURRENCE_LIMIT)
                        found.append(_row(
                            f"board {slug}", task.id, task.title, "done" if finished else task.status,
                            float(task.created_at), done=float(task.completed_at) if finished else None,
                            reason=_block_reason(conn, task) if stuck else None,
                            ready=task.status == "ready", priority=int(task.priority or 0),
                            agents=(task.assignee, task.created_by)))
            except (sqlite3.Error, OSError, KeyError, ValueError, TypeError):
                logger.warning("weekly review: a task board could not be read", exc_info=True)
                gaps.append(f"board {slug} could not be read")
                continue
            rows += found
    return rows, gaps


def _shown(row: dict, zone: Any, clean: Callable[[str], str], hold_local: bool) -> dict[str, Any]:
    def day(value: float) -> str:
        return datetime.fromtimestamp(value, zone).date().isoformat()

    if hold_local and row["local"]:
        held = HELD.format(agent=row["local"])
        row = {**row, "title": held, "reason": held if row["reason"] else None}
    out = {"id": row["id"], "list": row["list"], "title": clean(_cut(row["title"], MAX_TITLE)),
           "status": row["status"], "opened": day(row["opened"])}
    if row["done"] is not None:
        out["completed"] = day(row["done"])
    if row["reason"]:
        out["reason"] = clean(_cut(row["reason"], MAX_REASON))
    return out


def _cut(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def week_snapshot(orch: Any, now: float, zone: Any, *, clean: Callable[[str], str] = str,
                  hold_local: bool = True) -> dict[str, Any]:
    """The groups above for the seven days before *now*, with dates in *zone*."""
    start = now - WEEK_SECONDS
    rows: list[dict] = []
    gaps: list[str] = []
    queue = getattr(orch, "autonomy_queue", None)
    if queue is None:
        gaps.append("the approval queue is not available, so it was not read")
    else:
        rows, gaps = _queue_rows(queue, start)
    getter = getattr(orch, "get_setting", None)
    if callable(getter) and getter("llm.kanban", False) is True:
        found, missing = _board_rows(start)
        rows, gaps = rows + found, gaps + missing
    else:
        gaps.append("the task board is switched off (llm.kanban), so it was not read")

    still_open = sorted((row for row in rows if row["done"] is None), key=lambda row: row["opened"])
    groups = {
        "completed": sorted((row for row in rows if row["done"] is not None), key=lambda row: -row["done"]),
        "carried_over": [row for row in still_open if row["opened"] < start],
        "blocked": [row for row in still_open if row["reason"]],
        "next_actions": sorted((row for row in still_open if row["ready"]), key=lambda row: -row["priority"]),
        "other_open": [row for row in still_open
                       if row["opened"] >= start and not row["reason"] and not row["ready"]],
    }
    return {
        "week": {"from": datetime.fromtimestamp(start, zone).isoformat(timespec="minutes"),
                 "to": datetime.fromtimestamp(now, zone).isoformat(timespec="minutes")},
        **{name: [_shown(row, zone, clean, hold_local) for row in group[:MAX_ROWS]] for name, group in groups.items()},
        "not_listed": {name: len(group) - MAX_ROWS for name, group in groups.items() if len(group) > MAX_ROWS},
        "gaps": gaps,
    }

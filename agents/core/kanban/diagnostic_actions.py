"""What the owner can press for a card's diagnostics, and why a button is off (H471).

The rules (:mod:`.upstream.kanban_diagnostics`) say what is wrong and name the ways out. This module
adds to each way out what the board's page does with it and whether it can be done as the card is now,
so that a page renders a button without knowing the rule. It only reads: it runs on every board load.
The press itself is ``POST /tasks/{id}/diagnostic-action``, which looks at the card again.

``does``: ``run`` (the hub does it), ``open`` (the page shows its tab ``tab``), ``copy`` (a command for a
terminal). ``needs``: what the owner gives with the press, an agent of ``choices`` or a text that starts
as ``current``. ``state``, on the diagnostic, is the card as the page saw it; an older one is refused.
"""

from __future__ import annotations

import shlex
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterable

from . import dispatch_store, triage
from .context import current_context
from .dispatcher import BOARD_PAUSED, claim_free_at, failure_limit, preview_board, recovery_refusal
from .upstream import kanban_db as kb

#: Setting -> the rule threshold it is, the least, the shipped and the most it takes, and the factor.
THRESHOLDS = {
    "llm.kanban_diag_blocked_hours": ("blocked_stale_hours", 1, 24, 8760, 1),
    "llm.kanban_diag_ready_minutes": ("stranded_threshold_seconds", 1, 30, 10080, 60),
    "llm.kanban_diag_block_cycles": ("block_cycle_threshold", 2, 3, 100, 1),
}
#: Events that change nothing about what can be pressed; any other one makes the page old.
_QUIET = ("heartbeat", "commented")
#: Commands that are a tab of the card's page.
_TABS = {"runs": "runs", "show": "activity"}
#: Why a card is not started again yet (``check_respawn_guard``), and what to do about it.
_HELD = {
    "infrastructure_cooldown": "This computer could not start its worker a moment ago. Try again in a few minutes.",
    "rate_limit_cooldown": "The model's provider refused its last attempt for now. Try again in a few minutes.",
    "blocker_auth": ("Its last attempt was refused over a limit or a sign-in. Put that right, then block and "
                     "unblock the card, or give it to another agent."),
    "recent_success": "An attempt finished it less than an hour ago. To run it again now, block and unblock it.",
    "active_pr": ("A comment of the last day links a pull request, so its work is not started a second time. "
                  "Give the card to the agent that goes on with it."),
}
_RUN = frozenset({"reclaim", "reassign", "unblock", "to_todo", "correct"})
MAX_TEXT = 64_000


def rule_config(orch) -> dict:
    """The configuration the rules run with, for the page and the terminal alike."""
    get_setting = getattr(orch, "get_setting", None)
    limits = {}
    for key, (name, least, shipped, most, factor) in THRESHOLDS.items():
        value = get_setting(key, shipped) if callable(get_setting) else shipped
        limits[name] = (value if type(value) is int and least <= value <= most else shipped) * factor
    context = current_context()
    auto = context is not None and triage.settings(orch, context.home)["auto_decompose"]
    return {"kanban": {"failure_limit": failure_limit(orch), "auto_decompose": auto, "diagnostics": {
        **limits, "triage_aux_status": {"auto_decompose": auto, "main_model_visible": _can_plan(orch)}}}}


def _can_plan(orch) -> bool:
    """Whether this hub has a local model for Specify and Split. Not whether it answers now."""
    router = getattr(orch, "llm_router", None)
    if router is None:
        return False
    from agents.core.llm.auxiliary_text import own_call

    try:
        return own_call(router, "oneshot")[3] is None
    except Exception:  # noqa: BLE001 -- nothing is proven, so nothing is said to be wrong
        return True


def state_of(task, events: Iterable) -> str:
    """The card as a page shows it: its status, its run and the last thing that happened to it."""
    last = max((event["id"] for event in events if event["kind"] not in _QUIET), default=0)
    return f"{task['status']}.{task['current_run_id'] or 0}.{last}"


def state_now(conn: sqlite3.Connection, task_id: str) -> str | None:
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return None if row is None else state_of(
        row, conn.execute("SELECT id, kind FROM task_events WHERE task_id = ?", (task_id,)))


class Board:
    """What the buttons of one answer depend on, each read once and only when a card needs it."""

    def __init__(self, conn: sqlite3.Connection, orch, board: str):
        self.conn, self.orch, self.board = conn, orch, board
        coordinator = getattr(orch, "_autonomy", None)
        self.controller = coordinator.kanban_dispatcher() if coordinator is not None else None
        self._preview: dict | None = None
        self._taken: Counter | None = None

    def agents(self) -> list[str]:
        return sorted(name for name in getattr(self.orch, "agents", None) or {} if isinstance(name, str) and name)

    def not_recoverable(self, task) -> str | None:
        """Why this card cannot be taken from its worker now."""
        if self.controller is None or self.controller._recovery_queue() is None:
            return recovery_refusal({"reason": "governed_worker_unavailable"})
        if dispatch_store.recoverable_run_id(self.conn, task) is not None:
            return None
        run = kb.get_run(self.conn, task.current_run_id) if task.current_run_id is not None else None
        return recovery_refusal({"reason": "unverifiable_attempt",
                                 **({"free_at": claim_free_at(task, run)} if run is not None else {})})

    def not_proposed(self, task) -> str | None:
        """Why asking to start the board's ready cards would not ask for this one."""
        if self._preview is None:
            self._preview = preview_board(self.conn, board=self.board, limit=16, orch=self.orch)
        preview = self._preview
        if preview["dispatch_paused"]:
            return "This board is paused. Let it go on in the board's menu first."
        if self.controller is None or not preview["runtime_ready"]:
            return ("Agents start no cards now: worker dispatch (llm.kanban_dispatch), the agent tool loop or the "
                    "approval queue is off.")
        waiting = self.proposal(task.id)
        if waiting is not None:
            return waiting
        reason = next((row["reason"] for row in preview["skipped"] if row["id"] == task.id), None)
        if reason in {None, "agent_cap_reached", "capacity_limit"}:
            return self.no_place(task.assignee) or (
                None if reason is None else
                "Other ready cards of this board come first, and there is no place for all of them now.")
        return {
            BOARD_PAUSED: "This board is paused.",
            "unassigned": "Nobody has this card. Give it to an agent first.",
            "unknown_profile": f"There is no agent named {task.assignee}. Give the card to another one.",
            "claimed": "A worker already has this card.",
            **_HELD,
        }.get(reason, "This card cannot be started now.")

    def no_place(self, agent: str) -> str | None:
        """Which limit is used up, counted like the dispatch does: what runs, and what is asked for on
        every board that is not paused."""
        if self._taken is None:
            asked = [q for q in self.orch.autonomy_queue.active_kind_tasks(self.controller.KIND)
                     if q.status == "running" or not self.controller.held(q)]
            here = {q.payload.get("task_id") for q in asked if q.payload.get("board") == self.board}
            self._taken = Counter(q.agent for q in asked)
            self._taken.update(t.assignee for t in kb.list_tasks(self.conn, status="running") if t.id not in here)
        most, each = self._preview["max_workers"], self._preview["max_workers_per_agent"]
        if not each:
            return ("There is no place for any card: llm.kanban_max_workers or llm.kanban_max_workers_per_agent "
                    "is 0.")
        for who, limit, taken, key in ((agent, each, self._taken[agent], "llm.kanban_max_workers_per_agent"),
                                       ("Nerva", most, self._taken.total(), "llm.kanban_max_workers")):
            if taken >= limit:
                return (f"There is no free place now: {who} takes {limit} at a time ({key}), and {taken} already "
                        "run or wait for your approval or their turn.")
        return None

    def proposal(self, task_id: str) -> str | None:
        """What the approval queue already holds for this card."""
        try:
            rows = self.conn.execute("SELECT id, queue_id FROM nerva_dispatches WHERE task_id = ? AND state = 'queued' "
                                     "AND queue_id IS NOT NULL ORDER BY created_at DESC", (task_id,)).fetchall()
        except sqlite3.OperationalError:
            return None                               # nothing was ever proposed on this board
        for row in rows:
            item = self.orch.autonomy_queue.get(row["queue_id"])
            if item is None or item.payload.get("submission_id") != row["id"]:
                continue
            if item.status in {"proposed", "blocked", "deferred"}:
                return f"It waits for your approval: item {item.id} in the approval queue."
            if item.status in {"approved", "running"}:
                return f"It is approved (item {item.id} in the approval queue) and starts when its turn comes."
        return None


def describe(board: Board, row, events: list, diagnostics: list[dict]) -> list[dict]:
    """Add to every action of a card's *diagnostics* what a press does and whether it can be done now."""
    state = state_of(row, events)
    task = kb.get_task(board.conn, row["id"])
    for diagnostic in diagnostics:
        diagnostic["state"] = state
        for action in diagnostic["actions"]:
            _describe(board, task, action)
            action.setdefault("enabled", action.get("disabled_reason") is None)
            action.setdefault("disabled_reason", None)
        ids: dict[str, int] = {}
        for action in diagnostic["actions"]:          # one name for one button
            ids[action["id"]] = seen = ids.get(action["id"], 0) + 1
            if seen > 1:
                action["id"] += f":{seen}"
    return diagnostics


def _describe(board: Board, task, action: dict) -> None:
    kind, payload = action["kind"], action["payload"]
    action.update(id=kind, does="run" if kind in _RUN else "copy")
    if kind == "comment":
        action.update(does="open", tab="comments")
    elif kind == "reclaim":
        action["label"] = f"Stop run #{task.current_run_id} and take the card back"
        action["disabled_reason"] = board.not_recoverable(task)
    elif kind == "reassign":
        choices = [name for name in board.agents() if name != task.assignee]
        action.update(needs="profile", choices=choices)
        action["disabled_reason"] = (board.not_recoverable(task) if payload.get("reclaim_first") else None) or (
            None if choices else "There is no other agent to give it to.")
    elif kind == "correct":
        current = kb.latest_summary(board.conn, task.id) or task.result or ""
        action.update(needs="text", current=current)
        if len(current) > MAX_TEXT:
            action.update(current="", disabled_reason="The summary is too long to correct on this page.")
    elif kind == "cli_hint":
        _command(board, task, action, shlex.split(payload.get("command") or ""))


def _command(board: Board, task, action: dict, words: list[str]) -> None:
    """A command of the board's own is a button; any other is one to copy."""
    if words[:2] != ["nerva", "kanban"] or len(words) < 3:
        action["id"] = "copy"
        return
    verb, names = words[2], words[3:]
    if verb in _TABS and names == [task.id]:
        action.update(id=f"open:{_TABS[verb]}", does="open", tab=_TABS[verb])
    elif verb == "complete" and names[:1] == [task.id]:
        action.update(id="complete", does="run", needs="text", current="")      # nothing is done without saying what
    elif verb == "unlink" and len(names) == 2 and task.id in names:
        action.update(id=f"unlink:{names[0]}:{names[1]}", does="run")
    elif verb == "dispatch" and not names:
        action.update(id="dispatch", does="run", disabled_reason=board.not_proposed(task))
    else:
        action["id"] = "copy"


def on_board(command: str, board: str | None) -> str:
    """*command* so that it finds its card from any board."""
    start = "nerva kanban "
    return f"{start}--board {board} {command[len(start):]}" if board and command.startswith(start) else command


Refuse = Callable[[int, str], Exception]


def offered(diagnostics: list[dict], *, diagnostic: str, action: str, state: str, profile: str | None,
            text: str | None, refuse: Refuse) -> dict:
    """The action the owner pressed, when the card still is as they saw it and it can be done now."""
    entry = next((d for d in diagnostics if d["kind"] == diagnostic), None)
    if entry is None:
        raise refuse(409, "This warning is gone, so nothing was done. Refresh the card.")
    if entry["state"] != state:
        raise refuse(409, "The card changed since you opened it, so nothing was done. Refresh it and look again.")
    found = next((a for a in entry["actions"] if a["id"] == action), None)
    if found is None:
        raise refuse(409, "This is not offered for the card as it is now. Refresh it and look again.")
    if found["does"] != "run":
        raise refuse(400, "The hub does not run this one: it opens a part of the card, or is a command for a terminal.")
    if not found["enabled"]:
        raise refuse(409, found["disabled_reason"])
    if found.get("needs") == "profile" and profile not in found["choices"]:
        raise refuse(400, "Choose the agent that gets the card: " + ", ".join(found["choices"]))
    if found.get("needs") == "text" and not (text or "").strip():
        raise refuse(400, "Write the text first.")
    return found

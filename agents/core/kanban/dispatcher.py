"""Adapt pinned board scheduling to durable, kernel-mediated Nerva workers."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from agents.core import owner_clock
from agents.core.autonomy.queue import TaskQueue, TaskQueueError, TaskStatus
from agents.core.commands import CommandContext
from agents.core.install_identity import _pid_alive
from agents.core.kernel import Action, Decision, Verdict, kernel_enabled
from agents.core.maintenance_commands import _finish_worker_before_cancellation
from agents.core.paths import data_path
from agents.core.tool_profiles import classify_turn

from . import child_resume, child_store, judge, triage, wakes
from . import dispatch_store as store
from .context import KanbanContext, kanban_scope, require_context, require_mutation
from .upstream import kanban_db as kb
from .upstream import kanban_db_connect as kbc
from .upstream import kanban_db_dispatch as kbd
from .workspace_context import workspace_scope
from .workspaces import cleanup_workspace, materialize_workspace

_ACTIVE_QUEUE_STATES = frozenset({"proposed", "approved", "blocked", "deferred", "running"})
_LOCKS: dict[str, asyncio.Lock] = {}
_APPROVED_LOCKS: dict[str, asyncio.Lock] = {}
#: How to stop the worker turns that run in this process, by submission id.
_ACTIVE: dict[str, Callable[[], object]] = {}
#: What a run taken from its worker is called in the queue row of that worker.
RECLAIMED = "kanban_run_reclaimed"
MAX_FAILURE_LIMIT = 20
#: Why a board the owner paused proposes nothing.
BOARD_PAUSED = "board_paused"
#: Why a card is not started again yet (``check_respawn_guard``), and what to do about it.
HELD = {
    "infrastructure_cooldown": "This computer could not start its worker a moment ago. Try again in a few minutes.",
    "rate_limit_cooldown": "The model's provider refused its last attempt for now. Try again in a few minutes.",
    "blocker_auth": ("Its last attempt was refused over a limit or a sign-in. Put that right, then block and "
                     "unblock the card, or give it to another agent."),
    "recent_success": "An attempt finished it less than an hour ago. To run it again now, block and unblock it.",
    "active_pr": ("A comment of the last day links a pull request, so its work is not started a second time. "
                  "Give the card to the agent that goes on with it."),
}
#: The same for a card whose worker the kernel or the policy does not even let be asked for.
REFUSED = ("kernel_or_policy_refused", ("Nerva's rules for actions refused a worker for this card, so you were not asked "
                                        "for it. See what its agent may do."))
logger = logging.getLogger(__name__)


class KanbanExecutionRefused(RuntimeError):
    """A board refusal must become a failed queue attempt, never DONE prose."""


class _RunReclaimed(RuntimeError):
    """The card was taken from this worker while its turn was running."""


def _refused(reason):
    return {"ok": False, "status": "refused", "reason": reason, "queued": []}


@dataclass(frozen=True)
class ReviewHandoff:
    """What the owner forces to review in place of the worker that held the card (H468)."""

    summary: str | None = None
    metadata: dict | None = None
    reviewer: str | None = None


def failure_limit(orch) -> int:
    """After how many failed attempts in a row a card without a limit of its own stops. A value
    that is not a limit gives the shipped one: it never means "no limit"."""
    get_setting = getattr(orch, "get_setting", None)
    value = get_setting("llm.kanban_failure_limit", kb.DEFAULT_FAILURE_LIMIT) if callable(get_setting) else None
    return value if type(value) is int and 1 <= value <= MAX_FAILURE_LIMIT else kb.DEFAULT_FAILURE_LIMIT


def recovery_refusal(result) -> str:
    """Why a card was not taken back from its worker, and what to do about it."""
    reason = result.get("reason")
    if reason == "unverifiable_attempt" and result.get("free_at"):
        minutes = max(1, -(-(result["free_at"] - int(time.time())) // 60))
        return ("Nothing on this computer proves that this worker has stopped. Its claim can be released in "
                f"{minutes} minute{'' if minutes == 1 else 's'}, if it gives no sign of life until then.")
    return {
        "active_attempt": "This worker is still active. Terminate the run to take the card from it.",
        "foreign_worker": "A program that is not this hub works on this card. Stop that program first.",
        "already_ended": "This run has already ended. Refresh its run history.",
        "owner_required": "Recovery requires the owner of this board.",
        "recovery_busy": "A board update is in progress. Refresh the run history and try again.",
        "replaced_attempt": "This attempt is no longer current. Check the history for a newer attempt.",
        "invalid_recovery_reason": "The reason can have at most 500 characters.",
        "governed_worker_unavailable": "Recovery needs the board and the approval queue, and one of them is off.",
        "review_refused": f"The card did not move to review: {result.get('detail')}.",
        "force_reason_required": "Say why you take the card from its worker; the card's history keeps it.",
    }.get(reason, "This attempt could not be verified for recovery. Refresh its run history.")


def claim_free_at(task, run) -> float:
    """From when a claim that nothing on this computer vouches for may be released."""
    return max(task.claim_expires or run.started_at + 3600,
               (task.last_heartbeat_at or 0) + kb.DEFAULT_CLAIM_TTL_SECONDS)


def released_because(result) -> str:
    """How it is known that the worker of a released card is not at work on it."""
    return "whose claim ran out" if result.get("how") == "claim_expired" else "whose worker is gone"


NO_TERMINAL_TRANSITION = (
    "the worker finished without updating the card — check its run output and dispatch "
    "the card again or move it yourself"
)


class _WorkerNoTerminalTransition(ValueError):
    """Raised when a board worker ends without completing, parking, or blocking its card."""


def _error_name(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    if isinstance(exc, _WorkerNoTerminalTransition):
        return str(exc)
    return type(exc).__name__


def _file_identity(stat):
    # Windows file IDs can exceed SQLite's signed 64-bit integer range.
    return tuple(n if n < (1 << 63) else hex(n) for n in (stat.st_dev, stat.st_ino))


def _receipt_lock_contended(exc):
    if getattr(exc, "winerror", None) == 33:
        return True
    if os.name == "nt":
        # msvcrt.locking maps ERROR_LOCK_VIOLATION to EACCES and drops winerror.
        # Read the OS error immediately; EACCES alone can mean an access failure.
        import ctypes

        return ctypes.windll.kernel32.GetLastError() == 33
    return False


def _try_observer_lock(handle):
    """Shared nonblocking receipt lock; observers do not contend with one another."""
    import fcntl

    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def _probe_attempt_receipt(home, record, *, observer=False):
    """Yield held, released, or unverifiable for an exact native receipt.

    Keep an acquired lock until the caller exits, so recovery can settle under it.
    """
    handle = None
    acquired = False
    status = "unverifiable"
    try:
        sid = record["id"]
        if (not isinstance(sid, str) or re.fullmatch(r"[0-9a-f]{32}", sid) is None
                or record["recovery_dev"] is None or not record["recovery_ino"]
                or record["recovery_pid"] is None):
            raise ValueError("invalid worker receipt identity")
        root = Path(home) / "nerva-attempts"
        if (root.is_symlink() or getattr(root, "is_junction", lambda: False)()
                or root.resolve() != Path(home).resolve() / "nerva-attempts"):
            raise ValueError("worker attempt directory escapes data home")
        path = root / (sid + ".lock")
        if path.is_symlink():
            raise ValueError("worker receipt path is a symlink")
        handle = path.open("rb" if observer else "r+b", buffering=0)
        if _file_identity(os.fstat(handle.fileno())) != (record["recovery_dev"], record["recovery_ino"]):
            raise ValueError("worker receipt identity changed")
        if observer and os.name == "nt":
            import _winapi
            import msvcrt

            try:
                data, _ = _winapi.ReadFile(msvcrt.get_osfhandle(handle.fileno()), 1)
            except OSError as exc:
                status = "held" if getattr(exc, "winerror", None) == 33 else "unverifiable"
            else:
                status = "released" if data == b"\0" else "unverifiable"
        else:
            try:
                if os.name == "nt":
                    import ctypes

                    ctypes.windll.kernel32.SetLastError(0)
                acquired = _try_observer_lock(handle) if observer else kbc._try_lock_nb(handle)
            except OSError as exc:
                status = "held" if _receipt_lock_contended(exc) else "unverifiable"
            else:
                status = "released" if acquired else "held"
    except (OSError, ValueError):
        pass
    try:
        yield status
    finally:
        if acquired:
            kbc._unlock(handle)
        if handle is not None:
            handle.close()


def _bounded_worker_cap(value):
    try:
        return max(0, min(int(value), 16)) if not isinstance(value, bool) else 0
    except (TypeError, ValueError):
        return 0


def _unusable(exc: Exception) -> tuple[str, str]:
    """Why the task of a card cannot be written down for a worker, as a code and a sentence."""
    said = str(exc) or type(exc).__name__
    if said == "outside_scope":
        said = "its folder is outside the folders Nerva may work in (JARVIS_FILE_ROOTS)"
    return "cannot_prepare", f"What this card needs cannot be used now: {said}. Put that right on the card or in its project."


def _cannot_prepare(conn, task_id) -> tuple[str, str] | None:
    """Try what :func:`dispatch_store.prepare` signs, and write nothing. The planner of the workspace asks
    for the right to change the board, which the scope of a page that only reads has given up."""
    context = require_context()
    if context.task_id is not None or context.run_id is not None or context.delegated:
        return None
    try:
        with kanban_scope(replace(context, can_mutate=True)):
            store.worker_input(conn, task_id)
    except (ValueError, OSError) as exc:
        return _unusable(exc)
    return None


def start_refusal(conn, task, agents) -> tuple[str, str] | None:
    """Why the card *task* itself is not started now, as a code and a sentence. A pause of its board
    and a free place are not the card's, and are looked at apart."""
    if not task.assignee:
        return "unassigned", "Nobody has this card. Give it to an agent first."
    if task.assignee not in agents:
        return "unknown_profile", f"There is no agent named {task.assignee}. Give the card to another one."
    if task.claim_lock is not None:
        return "claimed", "A worker already has this card."
    guard = kbd.check_respawn_guard(conn, task.id, lane=task.status)
    return None if guard is None else (guard, HELD.get(guard, "This card cannot be started now."))


def preview_board(conn, *, board: str, limit: int = 8, orch=None) -> dict:
    """Read-only dry-run preview of Kanban dispatch candidates with zero DB or queue writes."""
    get_setting = getattr(orch, "get_setting", None)
    raw_cap = get_setting("llm.kanban_max_workers", 2) if callable(get_setting) else 2
    raw_agent_cap = get_setting("llm.kanban_max_workers_per_agent", 1) if callable(get_setting) else 1
    cap = _bounded_worker_cap(raw_cap)
    agent_cap = min(cap, _bounded_worker_cap(raw_agent_cap))
    profiles = set(getattr(orch, "agents", None) or {})
    coordinator = getattr(orch, "_autonomy", None)
    adapter = coordinator.kanban_dispatcher() if coordinator and callable(getattr(coordinator, "kanban_dispatcher", None)) else None
    runtime_fn = getattr(adapter, "_runtime", None)
    runtime_ready = bool(adapter is not None and (runtime_fn()[0] is not None if callable(runtime_fn) else True))

    running = kb.list_tasks(conn, status="running")
    ready = kb.list_tasks(conn, status="ready")
    reviews = kb.list_tasks(conn, status="review")
    counts = Counter(t.assignee for t in running if t.assignee)
    slots = max(0, cap - len(running))
    max_pick = min(max(1, min(int(limit), 16)), slots)

    paused = wakes.is_paused(conn)
    would_queue: list[dict] = []
    skipped: list[dict] = []
    for task in reviews[:1] + ready + reviews[1:]:
        entry = {
            "id": task.id,
            "title": task.title,
            "status": task.status,
            "assignee": task.assignee,
        }
        if paused:
            skipped.append({**entry, "reason": BOARD_PAUSED})
            continue
        refusal = start_refusal(conn, task, profiles or {task.assignee})
        if refusal is not None:                       # as in the dispatch: it takes no place
            skipped.append({**entry, "reason": refusal[0], "detail": refusal[1]})
            continue
        if counts[task.assignee] >= agent_cap:
            skipped.append({**entry, "reason": "agent_cap_reached"})
            continue
        if len(would_queue) >= max_pick:
            skipped.append({**entry, "reason": "capacity_limit"})
            continue
        refusal = _cannot_prepare(conn, task.id)
        if refusal is not None:
            skipped.append({**entry, "reason": refusal[0], "detail": refusal[1]})
            continue
        would_queue.append(entry)
        counts[task.assignee] += 1

    return {
        "ok": True,
        "status": "dry_run",
        "dry_run": True,
        "board": board,
        "runtime_ready": runtime_ready,
        "dispatch_paused": paused,
        "max_workers": cap,
        "max_workers_per_agent": agent_cap,
        "queued": [],
        "would_queue": would_queue,
        "skipped": skipped,
    }


class KanbanDispatcher:
    KIND = "kanban.worker"
    _HEARTBEAT_SECONDS = 30

    def __init__(self, orch, *, home=None, runner=None):
        self.orch = orch
        self.home = Path(home) if home is not None else data_path("kanban")
        self.runner = runner
        self._unwell: set[str] = set()          # boards that could not be read, said once each
        self._planning = triage.AutoPass(orch, self.home)
        #: Set by the hub's loop, which has other work: a pass there does not wait for the planning
        #: model, that may take minutes for one card.
        self.plans_beside = False
        self._plan: asyncio.Task | None = None

    def _enabled(self):
        return all(
            self.orch.get_setting(k, False) is True
            for k in ("llm.kanban", "llm.kanban_dispatch", "llm.tool_loop_enabled")
        )

    def _runtime(self):
        worker, queue = (
            getattr(self.orch, "autonomy", None),
            getattr(self.orch, "autonomy_queue", None),
        )
        if (
            not self._enabled()
            or not kernel_enabled()
            or worker is None
            or not isinstance(queue, TaskQueue)
            or worker.queue is not queue
            or queue.mediation_mode != "enforce"
            or queue.classify_mediation(self.KIND) is not True
            or getattr(worker, "_mediation_kernel", None) is None
            or not callable(getattr(worker, "kernel_gate", None))
            or not callable(getattr(worker, "govern_enqueue", None))
        ):
            return None, None
        return worker, queue

    async def request(self, principal, *, board="default", limit=4, failure_limit=None):
        if classify_turn(principal).key != "operator/owner":
            return _refused("owner_required")
        return await self._dispatch(board=board, limit=limit, failure_limit=failure_limit)

    async def request_owner_command(self, command, *, board="default", limit=4, failure_limit=None):
        """Explicit owner slash commands may propose work from authenticated chat.

        This entry is not registered as a model tool. Ordinary inbound tool
        requests retain the operator-only rule in request(). All proposals still
        use the same signed queue and kernel approval path.
        """
        if (not isinstance(command, CommandContext) or command.name != "kanban"
                or command.orch is not self.orch
                or classify_turn(command.principal).key not in {"operator/owner", "inbound/owner"}):
            return _refused("owner_required")
        try:
            scope = require_mutation()
        except PermissionError:
            return _refused("owner_required")
        if (scope.task_id is not None or scope.run_id is not None or scope.profile != "owner"
                or scope.home.resolve() != self.home.resolve() or scope.board != board):
            return _refused("owner_required")
        return await self._dispatch(board=board, limit=limit, failure_limit=failure_limit)

    async def tick(self):
        """One whole pass: look after every board, propose the cards whose date has come on the other
        boards, then work on the default one, and last, when the owner turned it on, plan the oldest
        cards in Triage: that waits for a model, or with :attr:`plans_beside` goes on by itself."""
        watched = await self.watch()
        reclaimed, asked = watched["reclaimed"], []
        for board in watched["due"]:
            if board != "default":
                try:
                    there = await self._dispatch(board=board, limit=4, by_hub=True)
                except Exception:
                    self._say_unwell(board)
                    continue
                asked += ({**row, "board": board} for row in there["queued"])
                reclaimed += there.get("reclaimed", ())
        answer = await self._dispatch(board="default", limit=4, by_hub=True)
        answer["queued"] = [*answer["queued"], *asked]
        reclaimed += answer.get("reclaimed", ())
        planned = self._plan_beside() if self.plans_beside else await self._plan_some()
        return {**answer, **({"reclaimed": reclaimed} if reclaimed else {}),
                **({"planned": [outcome.task_id for outcome in planned]} if planned else {})}

    async def _plan_some(self):
        return await self._planning.run(self._boards, lambda: self._admission_limits(None)[0] > 0, self._say_unwell)

    def _plan_beside(self):
        """One planning pass at a time, in a task that ends with the one it was started from."""
        if self._plan is not None and not self._plan.done():
            return []

        async def plan():
            try:
                await self._plan_some()
            except Exception:
                logger.warning("Kanban cards in Triage could not be planned", exc_info=True)

        def stop(_loop):
            task.cancel()

        task = self._plan = asyncio.create_task(plan())
        loop = asyncio.current_task()
        loop.add_done_callback(stop)
        task.add_done_callback(lambda _task: loop.remove_done_callback(stop))
        return []

    async def watch(self):
        """Look after every board: let go of the cards whose worker is gone, wake the parked ones
        whose date has come, and promote what no longer waits for another card. ``due`` names the
        boards with cards that a date let go on and that are not done. None of it starts work, so it
        needs neither the switches that do nor a board that is not paused."""
        found = {"ok": True, "status": "watched", "reclaimed": [], "woken": [], "due": []}
        queue = self._recovery_queue()
        if queue is None:
            return {**found, "ok": False, "status": "refused", "reason": "governed_worker_unavailable"}
        async with _LOCKS.setdefault(str(self.home.resolve()), asyncio.Lock()):
            for board in await _finish_worker_before_cancellation(self._boards):
                reclaimed, woken, due = await _finish_worker_before_cancellation(self._watch_board, board, queue)
                found["reclaimed"] += reclaimed
                found["woken"] += [{"board": board, "task_id": task_id} for task_id in woken]
                if due:
                    found["due"].append(board)
        return found

    def _boards(self):
        def there(slug):
            try:
                return kb.kanban_db_path(slug).is_file()
            except PermissionError:
                return True                                  # opening it fails, and that names the board in the log

        with kanban_scope(KanbanContext(self.home, "dispatcher", can_mutate=True)):
            return [meta["slug"] for meta in kb.list_boards(include_archived=False) if there(meta["slug"])]

    def _watch_board(self, board, queue):
        """One board of :meth:`watch`; one that cannot be read does not keep the others waiting."""
        with kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)):
            try:
                with (kbc._dispatch_tick_lock(self.home / "nerva-host", strict=True) as host_held,
                      kbc._dispatch_tick_lock(kb.kanban_db_path(board), strict=True) as held):
                    if not host_held or not held:
                        return [], [], False
                    with kb.connect_closing(board=board) as conn:
                        reclaimed = []
                        if kb.list_tasks(conn, status="running", limit=1):
                            store.initialize(conn)
                            reclaimed = self._reclaim_stale(conn, queue, board)
                        woken = wakes.wake_due(conn)
                        kb.recompute_ready(conn, failure_limit=failure_limit(self.orch))
                        due = bool(wakes.gone_on(conn))
                self._unwell.discard(board)
                return reclaimed, woken, due
            except Exception:
                self._say_unwell(board)
                return [], [], False

    def _say_unwell(self, board):
        if board not in self._unwell:
            self._unwell.add(board)
            logger.warning("Kanban board %s could not be read: nothing on it is woken, recovered or started "
                           "until it can (this is said once)", board, exc_info=True)

    def held(self, task):
        """Whether the approved row *task* has to wait because the owner paused its board. Its
        approval stays; a board whose state cannot be read counts as paused."""
        board = (task.payload or {}).get("board")
        try:
            with kanban_scope(KanbanContext(self.home, "dispatcher", board=board)):
                return wakes.board_is_paused(board)
        except Exception:
            self._say_unwell(str(board))
            return True

    def _recovery_queue(self):
        """Letting go of a card starts nothing, so it does not need the switches that start work:
        an owner who turned dispatch off can still recover."""
        queue = getattr(self.orch, "autonomy_queue", None)
        return queue if isinstance(queue, TaskQueue) and self.orch.get_setting("llm.kanban", False) is True else None

    async def force_review(self, task_id, handoff: ReviewHandoff, *, reason, board="default", expected_run_id):
        """The owner moves a card to review although run *expected_run_id* holds it.

        The same road as taking the card back: the move, the end of the run and the record of who
        forced it are one write, and only then is the worker's turn stopped."""
        if not isinstance(reason, str) or not reason.strip():
            return _refused("force_reason_required")
        result = await self.recover_interrupted(task_id, board=board, expected_run_id=expected_run_id,
                                                reason=reason.strip(), stop_active=True, handoff=handoff)
        if result["ok"] and result["status"] not in {"stopped", "recovered"}:
            return _refused("already_ended")
        return result

    def withdraw_proposals(self, task_id, *, board="default"):
        """Take back what is still asked of the owner about a card that a decision moved on, so
        the card is proposed as it is now. What was already approved is refused when it is claimed.

        The decision is written before this: what cannot be taken back now is left over and not an
        error of the decision, and an approval of it is refused in the same way."""
        queue = self._recovery_queue()
        if queue is None:
            return 0
        try:
            return self._withdraw_proposals(queue, task_id, board)
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.warning("A question about Kanban card %s was not taken back: %s", task_id, exc)
            return 0

    def _withdraw_proposals(self, queue, task_id, board):
        withdrawn = 0
        with (kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            store.initialize(conn)
            task = kb.get_task(conn, task_id)
            for record in conn.execute("SELECT * FROM nerva_dispatches WHERE task_id=? AND state='queued'",
                                       (task_id,)).fetchall():
                q = queue.get(record["queue_id"]) if record["queue_id"] is not None else None
                if (q is None or q.status not in {"proposed", "blocked", "deferred"}
                        or q.payload.get("submission_id") != record["id"]
                        or task is not None and (task.status, task.assignee) == (record["lane"], record["profile"])):
                    continue
                try:
                    queue.transition(q.id, TaskStatus.REJECTED, decided_by="kanban",
                                     decision="withdrawn: the card moved on", expected_status=TaskStatus(q.status))
                except TaskQueueError:
                    continue                                # the owner answered it at the same moment
                store.finish(conn, record["id"], state="interrupted", error="the card moved on")
                withdrawn += 1
        return withdrawn

    async def recover_interrupted(self, task_id, *, board="default", expected_run_id,
                                  reason=None, stop_active=False, handoff=None):
        """Take a card back from the run *expected_run_id* and hold it for the owner.

        A lost worker's card is released. One that still runs keeps its card, unless the owner says
        *stop_active*: then the run ends on the board first, so nothing the worker does later can
        land there, and its turn is stopped after that.
        """
        try:
            scope = require_mutation()
            if (scope.delegated or scope.profile != "owner" or scope.task_id is not None
                    or scope.run_id is not None or scope.home.resolve() != self.home.resolve()
                    or scope.board != board):
                return _refused("owner_required")
        except PermissionError:
            return _refused("owner_required")
        queue = self._recovery_queue()
        if queue is None:
            return _refused("governed_worker_unavailable")
        if type(expected_run_id) is not int or expected_run_id <= 0 or not isinstance(task_id, str):
            return _refused("invalid_recovery_target")
        if reason is not None and (not isinstance(reason, str) or len(reason) > 500):
            return _refused("invalid_recovery_reason")
        reason = kb.redact_review_value(reason)
        if handoff is not None:
            handoff = (handoff, scope.profile)
        key = str(self.home.resolve())
        async with _LOCKS.setdefault(key, asyncio.Lock()):
            with kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)):
                try:
                    board_path = kb.kanban_db_path(board=board)
                    with (
                        kbc._dispatch_tick_lock(self.home / "nerva-host", strict=True) as host_held,
                        kbc._dispatch_tick_lock(board_path, strict=True) as held,
                    ):
                        if not host_held or not held:
                            return _refused("recovery_busy")
                        with kb.connect_closing(board=board) as conn:
                            store.initialize(conn)
                            record = conn.execute(
                                "SELECT * FROM nerva_dispatches WHERE task_id=? AND run_id=?",
                                (task_id, expected_run_id),
                            ).fetchone()
                            if record is None:
                                return self._release_expired(conn, None, queue, task_id, expected_run_id,
                                                             reason=reason, handoff=handoff)
                            return self._recover_record(conn, dict(record), queue, reason=reason,
                                                        stop_active=stop_active, handoff=handoff)
                except (ValueError, PermissionError, TaskQueueError, OSError) as exc:
                    logger.warning("Kanban recovery refused: %s", exc)
                    return _refused("unverifiable_attempt")

    def _recover_record(self, conn, record, queue, *, reason=None, stop_active=False, handoff=None):
        """Settle only a dead, exact native attempt; no automatic replay."""
        if record["state"] not in {"running", "interrupted", "finished"}:
            return _refused("unverifiable_attempt")
        if self._recovered_before(conn, record["task_id"], record["run_id"]):
            return {"ok": True, "status": "already_recovered", "task_id": record["task_id"],
                    "run_id": record["run_id"]}
        with _probe_attempt_receipt(self.home, record) as status:
            if status == "held":
                return (self._stop_active(conn, record, reason=reason, handoff=handoff) if stop_active
                        else _refused("active_attempt"))
            if status == "released":
                settled = self._settle_released_record(conn, record, queue, reason=reason, handoff=handoff)
                if settled.get("reason") != "unverifiable_attempt":
                    return settled
        # The receipt or the queue row proves nothing (a moved disk, a queue restored without the
        # board): time decides.
        return self._release_expired(conn, record, queue, record["task_id"], record["run_id"], reason=reason,
                                     handoff=handoff)

    @staticmethod
    def _recovered_before(conn, task_id, run_id):
        return conn.execute("SELECT 1 FROM task_events WHERE task_id=? AND run_id=? "
                            "AND kind='nerva_hub_recovery' LIMIT 1", (task_id, run_id)).fetchone() is not None

    def _to_review(self, conn, task, run, record, handoff, *, reason, how, recovered):
        """End *run* and leave its card in review, with the trace of who forced it, in one write."""
        handoff, by = handoff
        if kb._retry_status_for_run(conn, task.id, run.id) == "review":
            # Handed in anew, the card would come back to its reviewer and not to the agent that made it.
            return {**_refused("review_refused"),
                    "detail": "a reviewer is at work on it. End that run (`nerva kanban reclaim`, or Terminate run) and "
                              "unblock the card: it is then in review, for you"}

        def record_force():
            recovered()
            kb._append_event(conn, task.id, "review_forced", {
                "by": by, "reason": reason, "how": how, "run_id": run.id, "worker": run.profile,
                **({"submission_id": record["id"]} if record else {})}, run_id=run.id)

        ok, why = kb.request_review(
            conn, task.id, summary=handoff.summary, metadata=handoff.metadata, reviewer=handoff.reviewer,
            expected_run_id=run.id, with_reason=True, goal=judge.OwnerAccepts(by), _before_commit=record_force)
        if not ok:
            return {**_refused("review_refused"), "detail": why}
        return {"ok": True, "status": "stopped" if how == "owner_stopped" else "recovered",
                "how": how, "task_id": task.id, "run_id": run.id}

    def _park(self, conn, task, run, record, *, reason, how, handoff=None):
        """End *run* and hold its card for the owner, in one write that only the current run wins."""
        with kb.write_txn(conn):
            # Losing a worker is not the card asking the same thing twice; that count is for the card.
            conn.execute("UPDATE tasks SET block_recurrences=0 WHERE id=? AND current_run_id=?", (task.id, run.id))

        def record_recovery():
            kb._append_event(conn, task.id, "nerva_hub_recovery",
                             {"reason": reason, "how": how, **({"submission_id": record["id"]} if record else {})},
                             run_id=run.id)
            if record is not None:
                conn.execute("UPDATE nerva_dispatches SET state='interrupted', error=? WHERE id=? AND run_id=?",
                             (how, record["id"], run.id))

        if handoff is not None:
            return self._to_review(conn, task, run, record, handoff, reason=reason, how=how, recovered=record_recovery)
        if not kb.block_task(conn, task.id, kind="needs_input", reason=reason, expected_run_id=run.id,
                             _before_commit=record_recovery):
            return _refused("replaced_attempt")
        return {"ok": True, "status": "stopped" if how == "owner_stopped" else "recovered",
                "how": how, "task_id": task.id, "run_id": run.id}

    def _stop_active(self, conn, record, *, reason=None, handoff=None):
        """The owner takes the card from a worker that still runs. Its queue row stays with that
        worker, which fails it on the way out."""
        task, run = kb.get_task(conn, record["task_id"]), kb.get_run(conn, record["run_id"])
        if task is None or run is None or run.task_id != task.id:
            return _refused("unverifiable_attempt")
        if run.ended_at is not None:
            return _refused("already_ended")
        if task.status != "running" or task.current_run_id != run.id or task.claim_lock != "nerva:" + record["id"]:
            return _refused("replaced_attempt")
        parked = self._park(conn, task, run, record, how="owner_stopped", handoff=handoff,
                            reason=reason or "You stopped this run; review its effects before retry")
        stop = _ACTIVE.get(record["id"])
        if parked["ok"] and stop is not None:
            stop()
        return parked

    def _release_expired(self, conn, record, queue, task_id, run_id, *, reason=None, handoff=None):
        """A claim nothing else can settle (also one made before receipts) is released once it ran
        out and no heartbeat came for a whole claim time."""
        task, run = kb.get_task(conn, task_id), kb.get_run(conn, run_id)
        if task is None or run is None or run.task_id != task_id:
            return _refused("unverifiable_attempt")
        if self._recovered_before(conn, task_id, run_id):
            return {"ok": True, "status": "already_recovered", "task_id": task_id, "run_id": run_id}
        if task.current_run_id != run.id or task.status != "running" or run.ended_at is not None:
            return _refused("replaced_attempt" if run.ended_at is not None else "unverifiable_attempt")
        if run.worker_pid is not None:
            started = conn.execute("SELECT worker_started_at FROM task_runs WHERE id=?", (run.id,)).fetchone()[0]
            if kbd._worker_alive(run.worker_pid, started):
                return _refused("foreign_worker")
        free_at = claim_free_at(task, run)
        if time.time() < free_at:
            return {**_refused("unverifiable_attempt"), "free_at": free_at}
        q = queue.get(record["queue_id"]) if record is not None and record["queue_id"] is not None else None
        if (q is not None and q.payload.get("submission_id") == record["id"]
                and not self._fail_running_row(queue, q, "kanban_claim_expired")):
            return _refused("unverifiable_attempt")
        return self._park(conn, task, run, record, how="claim_expired", handoff=handoff,
                          reason=reason or "The claim ran out without a sign of life; review effects before retry")

    @staticmethod
    def _fail_running_row(queue, q, error):
        """Fail this exact execution if it still counts as running; False when that cannot be proved."""
        if q.status != "running":
            return True
        fingerprint = TaskQueue.execution_fingerprint(q)
        if fingerprint is None or not queue.validate_mediated_execution(q, fingerprint):
            return False
        queue.transition(q.id, TaskStatus.FAILED, result={"error": error},
                         expected_status=TaskStatus.RUNNING, expected_execution_sha256=fingerprint)
        return True

    def _reclaim_stale(self, conn, queue, board):
        """The first phase of a pass: let go of every card whose worker is provably gone."""
        reclaimed, tracked = [], set()

        def note(result):
            if result["ok"] and result["status"] == "recovered":
                reclaimed.append({"board": board, **{key: result[key] for key in ("task_id", "run_id", "how")}})

        for row in conn.execute("SELECT * FROM nerva_dispatches WHERE state='running'").fetchall():
            tracked.add(row["run_id"])
            note(self._recover_record(conn, dict(row), queue))
        for task in kb.list_tasks(conn, status="running"):
            if task.current_run_id is not None and task.current_run_id not in tracked:
                note(self._release_expired(conn, None, queue, task.id, task.current_run_id))
        return reclaimed

    def _attempt_root(self):
        root = self.home / "nerva-attempts"
        if (root.is_symlink() or getattr(root, "is_junction", lambda: False)()
                or root.resolve() != self.home.resolve() / "nerva-attempts"):
            raise ValueError("worker attempt directory escapes data home")
        return root

    def _cleanup_finished_lock(self, record):
        """Remove a receipt only after both durable stores report completion."""
        sid = record["id"]
        if (record["recovery_dev"] is None or not record["recovery_ino"]
                or record["recovery_pid"] is None
                or re.fullmatch(r"[0-9a-f]{32}", sid) is None):
            return False
        try:
            path = self._attempt_root() / (sid + ".lock")
            if path.is_symlink():
                return False
            with path.open("r+b") as handle:
                stat = os.fstat(handle.fileno())
                if _file_identity(stat) != (record["recovery_dev"], record["recovery_ino"]):
                    return False
                if not kbc._try_lock_nb(handle):
                    return False
                kbc._unlock(handle)
            stat = path.stat()
            if _file_identity(stat) == (record["recovery_dev"], record["recovery_ino"]):
                path.unlink()
                return True
        except FileNotFoundError:
            return True
        except (OSError, ValueError):
            pass
        return False

    def _settle_released_record(self, conn, record, queue, *, reason=None, handoff=None):
        task = kb.get_task(conn, record["task_id"])
        run = kb.get_run(conn, record["run_id"])
        q = queue.get(record["queue_id"]) if record["queue_id"] is not None else None
        if (task is None or run is None or run.task_id != record["task_id"]
                or q is None or q.kind != self.KIND or q.id != record["queue_id"]
                or q.agent != record["profile"] or q.mediation_enqueue_id != record["enqueue_id"]
                or q.payload.get("submission_id") != record["id"]
                or q.payload.get("board") != kb.get_current_board()
                or q.payload.get("task_id") != record["task_id"]
                or q.payload.get("input_sha256") != record["input_sha"]):
            return _refused("unverifiable_attempt")
        if (task.current_run_id is None and run.ended_at is not None
                and run.outcome in {"completed", "review_requested", "blocked", "changes_requested"}
                and q.status in {"running", "failed", "done"}):
            if run.outcome == "blocked" and record["state"] == "interrupted":
                return _refused("unverifiable_attempt")
            if q.status == "running":
                # The handler releases its lock just before the queue records DONE.
                # A reused PID stays held; only known process death settles this gap.
                if _pid_alive(record["recovery_pid"]):
                    return _refused("active_attempt")
                if not self._fail_running_row(queue, q, "kanban_hub_interrupted_after_board_effect"):
                    return _refused("unverifiable_attempt")
            store.finish(conn, record["id"], state="finished")
            return {"ok": True, "status": "board_effect_preserved", "task_id": task.id,
                    "run_id": run.id}
        if task.current_run_id != record["run_id"]:
            if (record["state"] == "finished" and run.ended_at is not None
                    and run.outcome in {"completed", "review_requested", "blocked", "changes_requested"}):
                return {"ok": True, "status": "already_recovered", "task_id": task.id,
                        "run_id": run.id}
            return _refused("replaced_attempt")
        if (task.status != "running" or run.status != "running" or run.ended_at is not None
                or task.claim_lock != "nerva:" + record["id"]
                or run.claim_lock != task.claim_lock or run.profile != record["profile"]):
            return _refused("unverifiable_attempt")
        if q.status == "running":
            if not self._fail_running_row(queue, q, "kanban_hub_interrupted"):
                return _refused("unverifiable_attempt")
        elif q.status != "failed" or (q.result or {}).get("error") not in {
                "kanban_hub_interrupted", "stuck_running_ttl"}:
            return _refused("unverifiable_attempt")
        return self._park(conn, task, run, record, how="hub_interrupted", handoff=handoff,
                          reason=reason or "Hub stopped during this run; review effects before retry")

    async def approved_tick(self, max_tier=None):
        """Execute approved tasks with board-only capacity under one host owner."""
        key = str(self.home.resolve())
        lock = _APPROVED_LOCKS.setdefault(key, asyncio.Lock())
        if lock.locked():
            return {"ok": True, "status": "busy", "queued": []}
        await lock.acquire()
        try:
            with kbc._dispatch_tick_lock(self.home / "nerva-host-workers", strict=True) as held:
                if not held:
                    return {"ok": True, "status": "busy", "queued": []}
                worker = getattr(self.orch, "autonomy", None)
                total, per_agent, tier = self._admission_limits(max_tier)
                return await worker.tick(
                    max_tier=tier,
                    parallel_kind=self.KIND,
                    parallel_limit=total,
                    parallel_agent_limit=per_agent,
                    parallel_admission=lambda: self._admission_limits(max_tier),
                )
        finally:
            lock.release()

    def _admission_limits(self, max_tier):
        """Fail closed on a changed gate and apply the current night tier to refills."""
        try:
            from agents.core import estop
            from agents.core.autonomy.mode import global_mode, read_mode
            from agents.core.autonomy.worker import night_tier_cap

            if estop.check_paused("autonomy", logger):
                return 0, 0, max_tier
            runtime_worker, _ = self._runtime()
            if runtime_worker is None or read_mode(self.orch.get_setting("autonomy.mode", "auto")) == "off":
                return 0, 0, max_tier
            if global_mode(self.orch) == "off":      # H484: as stored now, raised to the hub's floor
                return 0, 0, max_tier
            total = _bounded_worker_cap(self.orch.get_setting("llm.kanban_max_workers", 2))
            per_agent = min(total, _bounded_worker_cap(
                self.orch.get_setting("llm.kanban_max_workers_per_agent", 1)))
            tier = max_tier
            night = night_tier_cap(self.orch.get_setting, owner_clock.at().hour)
            if night is not None:
                tier = night if tier is None else min(tier, night)
            return total, per_agent, tier
        except Exception:
            return 0, 0, max_tier

    async def _dispatch(self, *, board, limit, failure_limit=None, by_hub=False):
        """Propose ready cards of *board*. *by_hub*: nobody asked for it now. Then a card that the
        owner turned down waits, and a board other than the default one proposes only the cards that
        a date let go on."""
        worker, queue = self._runtime()
        if worker is None:
            return _refused("governed_worker_unavailable")
        if failure_limit is not None and (type(failure_limit) is not int or not 1 <= failure_limit <= MAX_FAILURE_LIMIT):
            return _refused("invalid_failure_limit")
        if type(limit) is not int or not 1 <= limit <= 16:
            return _refused("invalid_limit")
        key = str(self.home.resolve())
        lock = _LOCKS.setdefault(key, asyncio.Lock())
        async with lock:
            with kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)):
                try:
                    board_path = kb.kanban_db_path(board=board)
                    # Serialize host capacity across boards as well as each
                    # board's donor writer boundary, including other processes.
                    with (
                        kbc._dispatch_tick_lock(self.home / "nerva-host", strict=True) as host_held,
                        kbc._dispatch_tick_lock(board_path, strict=True) as held,
                    ):
                        if not host_held or not held:
                            return {"ok": True, "status": "busy", "queued": []}
                        return self._dispatch_locked(worker, queue, board, limit, failure_limit, by_hub)
                except (ValueError, PermissionError, TaskQueueError) as exc:
                    return _refused(str(exc))

    def _dispatch_locked(self, worker, queue, board, limit, own_limit=None, by_hub=False):
        with kb.connect_closing(board=board) as conn:
            store.initialize(conn)
            child_resume.initialize(conn)
            child_store.reconcile(conn, queue)
            reclaimed = self._reclaim_stale(conn, queue, board)
            wakes.wake_due(conn)
            kb.recompute_ready(conn, failure_limit=own_limit or failure_limit(self.orch))
            if wakes.is_paused(conn):
                return {**_refused(BOARD_PAUSED), **({"reclaimed": reclaimed} if reclaimed else {})}
            resumes = child_resume.candidates(conn, queue)
            pending = {}
            for record in store.submissions(conn):
                if record["state"] == "finished":
                    if record["recovery_pid"] is None:
                        continue
                    q = queue.get(record["queue_id"]) if record["queue_id"] is not None else None
                    if q is not None and q.status == "running":
                        self._recover_record(conn, record, queue)
                        q = queue.get(record["queue_id"])
                    if q is not None and q.status == "done" and self._cleanup_finished_lock(record):
                        with kb.write_txn(conn):
                            conn.execute(
                                "UPDATE nerva_dispatches SET recovery_dev=NULL, recovery_ino=NULL, "
                                "recovery_pid=NULL "
                                "WHERE id=? AND state='finished' AND recovery_dev=? AND recovery_ino=?",
                                (record["id"], record["recovery_dev"], record["recovery_ino"]),
                            )
                    continue
                if record["state"] == "prepared" and record["queue_id"] is None:
                    recovered = queue.find_submission_task(self.KIND, record["id"])
                    if recovered is not None:
                        if (
                            recovered.agent != record["profile"]
                            or recovered.payload.get("board") != board
                            or recovered.payload.get("task_id") != record["task_id"]
                            or recovered.payload.get("input_sha256") != record["input_sha"]
                        ):
                            raise ValueError("recovered queue submission input is inconsistent")
                        record = store.bind(conn, record, recovered)
                if record["queue_id"] is not None:
                    q = queue.get(record["queue_id"])
                    if (q is not None and q.status == "running" and record["state"] == "interrupted"
                            and q.payload.get("submission_id") == record["id"]):
                        # Its card was taken back, and the worker died before it failed its own row.
                        with _probe_attempt_receipt(self.home, record) as status:
                            if status == "released" and self._fail_running_row(queue, q, RECLAIMED):
                                q = queue.get(q.id)
                    if (
                        q
                        and q.status in _ACTIVE_QUEUE_STATES
                        and q.payload.get("submission_id") == record["id"]
                    ):
                        pending[record["task_id"]] = record
                    elif record["state"] == "queued":
                        store.finish(
                            conn, record["id"], state="interrupted", error="queue execution ended"
                        )
            profiles = set(getattr(self.orch, "agents", {}) or {})
            cap = int(self.orch.get_setting("llm.kanban_max_workers", 2))
            cap = max(0, min(cap, 16))
            agent_cap = int(self.orch.get_setting("llm.kanban_max_workers_per_agent", 1))
            agent_cap = max(0, min(agent_cap, cap))
            running = kb.list_tasks(conn, status="running")
            # What waits on a paused board takes no place from the boards that go on.
            active_queue = [q for q in queue.active_kind_tasks(self.KIND)
                            if q.status == "running" or not self.held(q)]
            untracked_running = [t for t in running if t.id not in pending]
            counts = Counter(t.agent for t in active_queue)
            counts.update(t.assignee for t in untracked_running)
            slots = max(0, cap - len(active_queue) - len(untracked_running))
            ready = kb.list_tasks(conn, status="ready")
            reviews = kb.list_tasks(conn, status="review")
            # Same reservation as Hermes: one spawnable review precedes
            # ready work so a sustained ready backlog cannot starve it.
            available = [
                t
                for t in reviews
                if t.assignee in profiles
                and not t.claim_lock
                and (t.id in pending or counts[t.assignee] < agent_cap)
            ]
            continuations = [task for task in kb.list_tasks(conn, status="blocked") if task.id in resumes]
            # A review whose agent is gone cannot start either, and is told like the other cards.
            tasks = available[:1] + continuations + ready + available[1:] + [t for t in reviews if t.assignee not in profiles]
            queued, skipped, dated = [], [], wakes.gone_on(conn)

            def leave(task, refusal):
                """One card that cannot start does not keep the others waiting."""
                skipped.append({"task_id": task.id, "reason": refusal[0], "detail": refusal[1]})
                if task.id in dated:
                    wakes.say_held(conn, task.id, *refusal)

            for task in tasks:
                if len(queued) >= limit:
                    break
                if by_hub and board != "default" and task.id not in dated:
                    continue
                refusal, previous = start_refusal(conn, task, profiles), pending.get(task.id)
                if refusal is not None and (previous is None or refusal[0] not in HELD):
                    leave(task, refusal)
                    continue
                resume = resumes.get(task.id)
                if previous is not None:
                    try:
                        current = store.input_digest(conn, task.id, resume)
                    except (ValueError, OSError) as exc:
                        leave(task, _unusable(exc))
                        continue
                    if previous["state"] != "queued" or current != previous["input_sha"]:
                        continue
                    if own_limit is not None:
                        store.set_failure_limit(conn, previous["id"], own_limit)
                    queued.append(
                        {
                            "task_id": task.id,
                            "queue_id": previous["queue_id"],
                            "status": queue.get(previous["queue_id"]).status,
                        }
                    )
                    continue
                if slots <= 0 or counts[task.assignee] >= agent_cap:
                    continue
                try:
                    if by_hub and self._turned_down(conn, queue, task.id, resume):
                        continue
                    record = (child_resume.prepare(conn, task, resume, queue)
                              if resume is not None else store.prepare(conn, task))
                except (ValueError, OSError) as exc:
                    leave(task, _unusable(exc))
                    continue
                q = queue.find_submission_task(self.KIND, record["id"])
                if q is None:
                    payload = {
                        "submission_id": record["id"],
                        "task_id": task.id,
                        "board": board,
                        "input_sha256": record["input_sha"],
                        "prompt": record["prompt"],
                        "prompt_sha256": record["prompt_sha"],
                        "workspace_spec": json.loads(record["workspace_json"])["spec"],
                        "workspace_binding_sha256": store.digest(json.loads(record["workspace_json"])),
                        "risk_tier": 2,
                        **({"resume": resume} if resume is not None else {}),
                    }
                    try:
                        # This is a new producer intake, independent of any
                        # physical child check left in the caller's context.
                        # Governed enqueue consumes this exact typed decision;
                        # the bridge's mismatch guard remains intact.
                        decision = worker.kernel_gate(Action(
                            kind=self.KIND, agent=record["profile"],
                            title=("Kanban " + record["title"])[:512],
                            payload=payload, origin="generated",
                        ))
                        if not isinstance(decision, Decision) or decision.verdict is Verdict.DENY:
                            raise TaskQueueError("worker intake kernel refused")
                        qid = worker.govern_enqueue(
                            agent=record["profile"],
                            kind=self.KIND,
                            title=("Kanban " + record["title"])[:512],
                            payload=payload,
                            risk_tier=2,
                            autonomy_level="ask",
                            origin="generated",
                        )
                    except TaskQueueError:
                        store.finish(
                            conn, record["id"], state="refused", error="kernel_or_policy_refused"
                        )
                        leave(task, REFUSED)
                        continue
                    q = queue.get(qid)
                if (
                    q is None
                    or q.kind != self.KIND
                    or q.payload.get("input_sha256") != record["input_sha"]
                ):
                    raise ValueError("queue submission binding is unavailable")
                if q.status not in _ACTIVE_QUEUE_STATES:
                    continue
                store.bind(conn, record, q)
                if own_limit is not None:
                    store.set_failure_limit(conn, record["id"], own_limit)
                queued.append({"task_id": task.id, "queue_id": q.id, "status": q.status})
                if task.id not in pending:
                    slots -= 1
                    counts[task.assignee] += 1
            return {"ok": True, "status": "queued", "queued": queued, **({"reclaimed": reclaimed} if reclaimed else {}),
                    **({"skipped": skipped} if skipped else {})}

    @staticmethod
    def _turned_down(conn, queue, task_id, resume):
        """Whether the owner said no to starting this very card and nothing happened to it since. The
        hub does not ask again by itself; a change of the card, a new date or a dispatch does."""
        last = conn.execute("SELECT * FROM nerva_dispatches WHERE task_id=? AND queue_id IS NOT NULL "
                            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (task_id,)).fetchone()
        asked = queue.get(last["queue_id"]) if last is not None else None
        if (asked is None or asked.status != "rejected" or asked.decided_by == "kanban"
                or asked.payload.get("submission_id") != last["id"]
                or store.input_digest(conn, task_id, resume) != last["input_sha"]):
            return False
        said = int(datetime.fromisoformat(asked.updated_at).timestamp())
        return conn.execute("SELECT 1 FROM task_events WHERE task_id=? AND kind != ? AND created_at > ? LIMIT 1",
                            (task_id, wakes.HELD, said)).fetchone() is None

    def _execution_is_current(self, task, worker, queue):
        permit = worker._execution_context.get()
        fingerprint = TaskQueue.execution_fingerprint(task)
        persisted, mediated = queue.execution_snapshot(task.id, presented_kind=self.KIND)
        return (
            permit is not None
            and permit.consumed
            and fingerprint is not None
            and getattr(permit, "_fingerprint", None) == fingerprint
            and persisted is not None
            and mediated
            and persisted.kind == self.KIND
            and persisted.status == "running"
            and task.agent == persisted.agent
            and TaskQueue.execution_fingerprint(persisted) == fingerprint
            and queue.validate_mediated_execution(persisted, fingerprint)
        )

    async def _heartbeat(self, claimed, task, worker, queue, board):
        while True:
            await asyncio.sleep(self._HEARTBEAT_SECONDS)
            with kb.connect_closing(board=board) as conn:
                run = kb.get_run(conn, claimed.current_run_id)
                if run is not None and run.ended_at is not None:
                    if self._reclaimed(conn, claimed):
                        raise _RunReclaimed(RECLAIMED)
                    return
                if not self._execution_is_current(task, worker, queue) or not kbd.heartbeat_worker(
                    conn, claimed.id, expected_run_id=claimed.current_run_id
                ):
                    raise KanbanExecutionRefused("worker lost its queue or board run")

    def _reclaimed(self, conn, claimed):
        return self._recovered_before(conn, claimed.id, claimed.current_run_id)

    def _workspace_is_current(self, claimed, task, worker, queue, record, binding, *, terminal=False):
        """Prove both the consumed queue permit and live exact board/path inputs."""
        runtime_worker, runtime_queue = self._runtime()
        if (runtime_worker is not worker or runtime_queue is not queue
                or not self._execution_is_current(task, worker, queue)):
            return False
        try:
            context = require_mutation()
            if (context.home.resolve() != self.home.resolve()
                    or context.board != binding["spec"]["board"]
                    or context.task_id != claimed.id or context.run_id != claimed.current_run_id
                    or context.profile != task.agent):
                return False
            with kb.connect_closing(board=context.board) as conn:
                live = store.get(conn, record["id"])
                current = kb.get_task(conn, claimed.id)
                run = kb.get_run(conn, claimed.current_run_id)
                if current is None or run is None:
                    return False
                if terminal:
                    latest = conn.execute("SELECT MAX(id) FROM task_runs WHERE task_id=?", (claimed.id,)).fetchone()[0]
                    run_current = (latest == claimed.current_run_id
                                   and current.current_run_id in (None, claimed.current_run_id)
                                   and current.status != "running" and run.status != "running"
                                   and run.ended_at is not None)
                else:
                    run_current = (current.status == "running"
                                   and current.current_run_id == claimed.current_run_id
                                   and current.claim_lock == "nerva:" + record["id"]
                                   and run.status == "running" and run.ended_at is None)
                return bool(
                    live is not None and live["state"] == "running"
                    and live["run_id"] == claimed.current_run_id
                    and live["queue_id"] == task.id
                    and live["enqueue_id"] == task.mediation_enqueue_id
                    and live["workspace_json"] == record["workspace_json"]
                    and run.task_id == claimed.id and run.profile == task.agent and run_current
                    and store.digest(store.workspace_snapshot(conn, claimed.id)) == store.digest(binding)
                )
        except (OSError, ValueError, PermissionError, TaskQueueError):
            return False

    async def execute(self, task):
        worker, queue = self._runtime()
        if worker is None or not self._execution_is_current(task, worker, queue):
            return {"status": "refused", "reason": "mediation_execution_context_required"}
        sid = (task.payload or {}).get("submission_id")
        try:
            with self._attempt_lock(sid) as identity:
                return await self._execute_locked(task, worker, queue, identity)
        except (ValueError, OSError) as exc:
            raise KanbanExecutionRefused(str(exc)) from exc

    @contextmanager
    def _attempt_lock(self, sid):
        if not isinstance(sid, str) or re.fullmatch(r"[0-9a-f]{32}", sid) is None:
            raise ValueError("invalid worker submission id")
        root = self.home / "nerva-attempts"
        root.mkdir(parents=True, exist_ok=True)
        path = self._attempt_root() / (sid + ".lock")
        with path.open("x+b") as handle:
            handle.write(b"\0")
            handle.flush()
            if not kbc._try_lock_nb(handle):
                raise ValueError("worker attempt lock unavailable")
            try:
                yield (*_file_identity(os.fstat(handle.fileno())), os.getpid())
            finally:
                kbc._unlock(handle)

    async def _turns(self, run, claimed, board, *, prompt, **who):
        """The one turn of a worker. On a goal card, turns in the same conversation until the card is
        handed in or parked, as many as the approved prompt says; then the card waits for the owner."""
        if not claimed.goal_mode:
            return await run(self.orch, prompt=prompt, **who)
        turns, refusal = judge.turns_of(claimed), ""
        for turn in range(1, turns + 1):
            broke = None
            try:
                output = await run(self.orch, **who, prompt=prompt if turn == 1 else judge.continue_prompt(
                    turn, turns, refusal))
            except asyncio.CancelledError:
                judge.withdraw(claimed.id, claimed.current_run_id)
                raise
            except Exception as exc:                        # its time may have run out while the judge was reading
                broke, output = exc, "The turn ended before the judge answered."
            await judge.settled(claimed.id, claimed.current_run_id)
            with kb.connect_closing(board=board) as conn:
                ended = kb.get_run(conn, claimed.current_run_id)
                if ended is None or ended.ended_at is not None:
                    return output
                if broke is not None:
                    raise broke
                refusal = judge.refusal_of(conn, claimed.id, claimed.current_run_id)
                if turn == turns:
                    kb.block_task(conn, claimed.id, kind="needs_input", expected_run_id=claimed.current_run_id,
                                  reason=f"The card took its {turns} turns and was not finished. Read what the worker "
                                         "did, then change the card or let it go on.")
        return output

    async def _execute_locked(self, task, worker, queue, recovery_identity):
        payload = task.payload or {}
        board, sid = payload.get("board"), payload.get("submission_id")
        with kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)):
            try:
                with kb.connect_closing(board=board) as conn:
                    store.initialize(conn)
                    record = store.get(conn, sid)
                    if (
                        record is None
                        or task.agent != record["profile"]
                        or task.agent not in self.orch.agents
                        or payload.get("task_id") != record["task_id"]
                        or payload.get("input_sha256") != record["input_sha"]
                        or payload.get("prompt") != record["prompt"]
                        or payload.get("prompt_sha256") != record["prompt_sha"]
                        or store.digest(record["prompt"]) != record["prompt_sha"]
                        or not record["workspace_json"]
                        or store.digest(json.loads(record["workspace_json"]))
                        != payload.get("workspace_binding_sha256")
                        or store.digest(json.loads(record["workspace_json"])["spec"])
                        != store.digest(payload.get("workspace_spec"))
                    ):
                        raise ValueError("submission input binding changed")
                    binding = json.loads(record["workspace_json"])
                    resume = payload.get("resume")
                    claimed = store.claim(
                        conn, record, task, ttl_seconds=3600, resume=resume,
                        validate_resume=lambda: child_resume.validate_bound(conn, record, task, queue),
                        recovery_identity=recovery_identity,
                    )
                stopped, loop = asyncio.Event(), asyncio.get_running_loop()
                _ACTIVE[sid] = lambda: loop.call_soon_threadsafe(stopped.set)

                async def stop_when_reclaimed():
                    await stopped.wait()
                    raise _RunReclaimed(RECLAIMED)

                worker_session = "kanban::" + sid
                from .worker_runner import run_worker_turn

                run = self.runner or run_worker_turn
                owned = KanbanContext(
                    self.home,
                    task.agent,
                    board=board,
                    task_id=claimed.id,
                    run_id=claimed.current_run_id,
                    session_id=worker_session,
                    can_mutate=True,
                )
                try:
                    with kanban_scope(owned):
                        def still_current():
                            return self._workspace_is_current(
                                claimed, task, worker, queue, record, binding
                            )
                        cwd = materialize_workspace(binding["spec"], still_current=still_current,
                                                    expected_run_id=claimed.current_run_id)
                        project_root = binding["spec"].get("project_root")
                        with workspace_scope(cwd, still_current=still_current,
                                             project_root=Path(project_root) if project_root else None):
                            async with asyncio.timeout(claimed.max_runtime_seconds or 1800):
                                async with asyncio.TaskGroup() as group:
                                    heartbeat = group.create_task(
                                        self._heartbeat(claimed, task, worker, queue, board)
                                    )
                                    stopper = group.create_task(stop_when_reclaimed())
                                    try:
                                        output = await self._turns(
                                            run, claimed, board, prompt=record["prompt"],
                                            agent_id=task.agent, session_id=worker_session,
                                        )
                                    finally:
                                        heartbeat.cancel()
                                        stopper.cancel()
                    with kb.connect_closing(board=board) as conn:
                        ended = kb.get_run(conn, claimed.current_run_id)
                        if self._reclaimed(conn, claimed):
                            raise _RunReclaimed(RECLAIMED)
                        if (
                            ended is None
                            or ended.ended_at is None
                            or ended.outcome
                            not in {"completed", "review_requested", "blocked", "changes_requested"}
                        ):
                            raise _WorkerNoTerminalTransition(NO_TERMINAL_TRANSITION)
                    with kanban_scope(owned), kb.connect_closing(board=board) as conn:
                        def cleanup_current():
                            return self._workspace_is_current(
                                claimed, task, worker, queue, record, binding, terminal=True
                            )

                        try:
                            cleanup = cleanup_workspace(
                                conn, claimed.id, expected_run_id=claimed.current_run_id,
                                still_current=cleanup_current, workspace_spec=binding["spec"],
                            )
                        except (OSError, PermissionError, ValueError):
                            cleanup = {"removed": False, "reason": "scope_changed", "path": str(cwd)}
                        store.finish(conn, sid, state="finished")
                    return {
                        "status": "ok",
                        "task_id": claimed.id,
                        "run_id": claimed.current_run_id,
                        "output": output,
                        "workspace_cleanup": cleanup,
                    }
                except BaseException as exc:
                    taken = False
                    try:
                        with kb.connect_closing(board=board) as conn:
                            taken = self._reclaimed(conn, claimed)
                            if not taken:
                                kbd._record_task_failure(
                                    conn,
                                    claimed.id,
                                    _error_name(exc),
                                    outcome="nerva_worker_failed",
                                    failure_limit=record.get("failure_limit") or failure_limit(self.orch),
                                    release_claim=True,
                                    end_run=True,
                                    expected_run_id=claimed.current_run_id,
                                    # Stopping the hub says nothing about the card, so it does not count.
                                    infrastructure=isinstance(exc, asyncio.CancelledError),
                                )
                                store.finish(conn, sid, state="interrupted", error=_error_name(exc))
                    except Exception:
                        if not isinstance(exc, asyncio.CancelledError):
                            raise
                        logger.warning("Cancelled Kanban board cleanup unavailable")
                    if isinstance(exc, asyncio.CancelledError):
                        # Status plus execution identity are compared in the queue's
                        # write transaction; a replacement/settled run is untouched.
                        fingerprint = TaskQueue.execution_fingerprint(task)
                        if fingerprint is not None:
                            try:
                                queue.transition(
                                    task.id, TaskStatus.FAILED,
                                    result={"error": "kanban_worker_cancelled"},
                                    expected_status=TaskStatus.RUNNING,
                                    expected_execution_sha256=fingerprint,
                                )
                            except Exception:
                                # Storage failure retains the existing crash reaper;
                                # it must never suppress the caller's cancellation.
                                logger.warning("Cancelled Kanban queue settlement unavailable")
                        raise
                    if not isinstance(exc, Exception):
                        raise
                    raise KanbanExecutionRefused(RECLAIMED if taken else _error_name(exc)) from exc
                finally:
                    _ACTIVE.pop(sid, None)
            except (ValueError, PermissionError, TaskQueueError) as exc:
                raise KanbanExecutionRefused(str(exc)) from exc

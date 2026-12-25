"""The way out of Triage: a one-line card becomes a clear card, or smaller cards for the agents that fit (H469).

The page, the terminal, ``/kanban`` and the dispatcher's own pass come through :func:`specify` and
:func:`decompose`, so all of them share one budget: ``llm.kanban_planning_daily`` requests to the local
model a day, counted before each request in the state of the default board. The hub's own pass
(:class:`AutoPass`) runs only when the owner turned it on. It starts no work: a card it makes still
waits for the approval every worker needs, or, when the owner wants to read them first, for the owner.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agents.core import agent_card, agent_overrides, owner_clock

from . import planner, wakes
from .context import KanbanContext, kanban_scope
from .upstream import kanban_db as kb
from .upstream.compat import normalize_profile_name, require_scoped_path

logger = logging.getLogger(__name__)

DAILY = "llm.kanban_planning_daily"
EACH_TICK = "llm.kanban_auto_decompose_per_tick"
#: Setting: (least, shipped, most).
LIMITS = {DAILY: (0, 40, 1000), EACH_TICK: (1, 1, 10)}
#: How long the hub's own pass waits after no local model answered; doubled each time.
_FIRST_WAIT, _LONGEST_WAIT = 300, 3600
_DESCRIPTION_CHARS = 200
_USED = "planning_used"
HOLD = "A local model wrote this card. Read it, then unblock it to let it go on."
#: What the hub's own pass leaves on a card it could not plan. It tries again when the card's text changes.
DECLINED = "triage_declined"


class NotInTriage(ValueError):
    """There is nothing to plan: the card is somewhere else, or it was split before."""


class BudgetSpent(planner.PlannerUnavailable):
    """The owner's limit for today is used up; nothing was asked."""


@dataclass(frozen=True)
class Outcome:
    task_id: str
    children: tuple[str, ...] = ()
    title: str = ""
    #: The new cards wait until the owner has read them.
    held: bool = False


def limit(orch, key: str) -> int:
    least, shipped, most = LIMITS[key]
    get_setting = getattr(orch, "get_setting", None)
    value = get_setting(key, shipped) if callable(get_setting) else shipped
    return value if type(value) is int and least <= value <= most else shipped


# ── who may get a card ──────────────────────────────────────────────────────


def _names(orch) -> list[str]:
    agents = getattr(orch, "agents", None)
    return sorted(name for name in agents if isinstance(name, str) and name.strip()
                  and name == normalize_profile_name(name)) if isinstance(agents, Mapping) else []


def roster(orch, names: list[str] | None = None) -> dict[str, str]:
    """The agents a card can be given to, or *names* of them, with what each is for."""
    return {name: agent_card.description(orch, name)[:_DESCRIPTION_CHARS]
            for name in (_names(orch) if names is None else names)}


def takers(orch) -> list[str]:
    """The agents that take board work: not one the owner turned off for it (H260)."""
    return [name for name in _names(orch) if agent_overrides.is_on(orch, name, "internal")]


def settings_path(home: Path) -> Path:
    return require_scoped_path(home.expanduser().resolve() / "kanban" / "orchestration.json")


def settings(orch, home: Path) -> dict:
    """The orchestration settings of the board page, and what the two agents in them come to now."""
    doc = {"orchestrator_profile": None, "default_assignee": None, "auto_decompose": False, "auto_promote_children": True}
    try:
        path = settings_path(home)
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError, PermissionError):
        raw = {}
    for key, shipped in doc.items() if isinstance(raw, dict) else ():
        value = raw.get(key)
        if isinstance(shipped, bool):
            doc[key] = value if isinstance(value, bool) else shipped
        else:
            doc[key] = value.strip() or None if isinstance(value, str) else None
    agents = getattr(orch, "agents", None) or {}
    for key in ("orchestrator_profile", "default_assignee"):          # an agent the hub no longer has is nobody
        doc["resolved_" + key] = doc[key] if doc[key] in agents else None
    return doc


# ── the budget ──────────────────────────────────────────────────────────────


def _today() -> str:
    return owner_clock.at().date().isoformat()


def _used(conn: sqlite3.Connection, day: str) -> int:
    said = kb._json_dict(wakes.kept(conn, _USED))
    return said["used"] if said.get("day") == day and type(said.get("used")) is int else 0


def used_today() -> int:
    if not kb.kanban_db_path(kb.DEFAULT_BOARD).is_file():
        return 0
    with kb.connect_closing(board=kb.DEFAULT_BOARD) as conn:
        return _used(conn, _today())


def _count(day: str, most: int | None) -> bool:
    """Count one request on *day*, unless *most* were made; with None take the last one back."""
    with kb.connect_closing(board=kb.DEFAULT_BOARD) as conn, kb.write_txn(conn):
        used = _used(conn, day)
        if most is None and used == 0:
            return True                                     # that day is over
        if most is not None and used >= most:
            return False
        wakes.keep(conn, _USED, json.dumps({"day": day, "used": used + (1 if most is not None else -1)}))
        return True


async def within_budget(orch, ask: Callable):
    """``await ask()``, one request to the local model, when today's limit has room for it. Counted
    before it is made, and taken back when no model server was reached with it."""
    most, day = limit(orch, DAILY), _today()
    try:
        granted = await asyncio.to_thread(_count, day, most)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        raise planner.PlannerUnavailable("today's planning requests could not be counted") from exc
    if not granted:
        raise BudgetSpent(f"today's {most} planning requests are used up ({DAILY}); it starts again tomorrow" if most else
                          f"planning by the local model is switched off ({DAILY} is 0)")
    try:
        return await ask()
    except planner.PlannerUnavailable as exc:
        if not exc.counts:
            await asyncio.to_thread(_count, day, None)
        raise


# ── the two ways out ────────────────────────────────────────────────────────


def _read(board: str, task_id: str):
    with kb.connect_closing(board=board) as conn:
        task = kb.get_task(conn, task_id)
        split = task is not None and conn.execute(
            "SELECT 1 FROM task_events WHERE task_id = ? AND kind = 'decomposed'", (task_id,)).fetchone()
    if task is None:
        raise NotInTriage(f"there is no card {task_id}")
    if task.status != "triage":
        raise NotInTriage(f"only a card in Triage is specified or split; this one is {task.status}")
    return task, bool(split)


async def _write(board: str, write: Callable):
    def run():
        with kb.connect_closing(board=board) as conn:
            return write(conn)

    return await asyncio.to_thread(run)


async def _asked(orch, board: str, task, ask: Callable):
    """The model's answer about *task*. A card it cannot plan keeps the reason in its history, once for
    each text: the hub's own pass leaves it alone, and ``--all`` takes it last."""
    try:
        return await within_budget(orch, ask)
    except planner.PlannerUnavailable as exc:
        if exc.asked:
            await _write(board, lambda conn, why=str(exc): decline(conn, task, why))
        raise


async def specify(orch, task_id: str, *, board: str, author: str, home: Path) -> Outcome:
    """Rewrite one card in Triage into a clear task and let it out."""
    task, _split = await asyncio.to_thread(_read, board, task_id)
    title, body = await _asked(orch, board, task, lambda: planner.specify(getattr(orch, "llm_router", None), task))
    default = settings(orch, home)["resolved_default_assignee"]
    await _write(board, lambda conn: planner.write_specification(conn, task, title, body, author=author, assignee=default))
    return Outcome(task_id, title=title)


async def decompose(orch, task_id: str, *, board: str, author: str, home: Path,
                    may_write: Callable[[], bool] = lambda: True) -> Outcome:
    """Split one card in Triage among the agents whose descriptions fit, or write it out when it is
    one piece of work. *may_write* is asked once more after the model answered."""
    task, split = await asyncio.to_thread(_read, board, task_id)
    if split:
        raise NotInTriage("this card was split before; it waits for the cards made from it")
    agents = await asyncio.to_thread(roster, orch, takers(orch))
    plan = await _asked(orch, board, task, lambda: planner.decompose(getattr(orch, "llm_router", None), task, agents))
    doc = settings(orch, home)
    hold, default = None if doc["auto_promote_children"] else HOLD, doc["resolved_default_assignee"]

    def write(conn):
        if not may_write():
            raise planner.CardChanged("the hub was told to stop while the model read the card")
        if plan.children:
            return planner.write_children(conn, task, plan.children, author=author, hold=hold,
                                          root=doc["resolved_orchestrator_profile"], assignee=default)
        planner.write_specification(conn, task, plan.title, plan.body, author=author, hold=hold,
                                    assignee=plan.assignee or default)
        return ()

    children = await _write(board, write)
    return Outcome(task_id, tuple(children), plan.title, held=hold is not None)


# ── the hub's own pass ──────────────────────────────────────────────────────


def _digest(title: str, body: str | None) -> str:
    return hashlib.sha256(json.dumps([title, body or ""], ensure_ascii=False).encode("utf-8", "surrogatepass")).hexdigest()


def _untouched(board: str) -> list[tuple[int, str, str]]:
    """The cards of *board* that only wait to be planned, as ``(made at, board, id)``.

    Not one that a worker was on or that went round in circles: it stopped in Triage for the owner. Not
    one that was planned before, so a card the owner puts back is the owner's. Not one this pass gave up
    on, as long as its text is the same."""
    with kb.connect_closing(board=board) as conn:
        if wakes.is_paused(conn):
            return []
        rows = conn.execute(
            "SELECT id, title, body, created_at FROM tasks t WHERE status = 'triage' AND claim_lock IS NULL "
            "AND NOT EXISTS (SELECT 1 FROM task_runs r WHERE r.task_id = t.id) "
            "AND NOT EXISTS (SELECT 1 FROM task_events e WHERE e.task_id = t.id "
            "AND e.kind IN ('decomposed', 'specified', 'blocked', 'block_loop_detected'))").fetchall()
        return [(row["created_at"], board, row["id"]) for row in rows if not _declined(conn, *_text_of(row))]


def waiting(conn: sqlite3.Connection, tenant: str | None) -> list[str]:
    """Every card in Triage, oldest first, and last the ones no plan was found for as they are."""
    rows = conn.execute("SELECT id, title, body FROM tasks WHERE status = 'triage' AND (? IS NULL OR tenant = ?) "
                        "ORDER BY created_at, id", (tenant, tenant)).fetchall()
    return [row["id"] for row in sorted(rows, key=lambda row: _declined(conn, *_text_of(row)))]


def _text_of(row) -> tuple[str, str]:
    return row["id"], _digest(row["title"], row["body"])


def _declined(conn: sqlite3.Connection, task_id: str, digest: str) -> bool:
    last = kb._latest_event(conn, task_id, DECLINED)
    return last is not None and kb._json_dict(last["payload"]).get("text_sha256") == digest


def decline(conn: sqlite3.Connection, task, reason: str) -> None:
    """The hub's own pass leaves *task* alone while it has the text it has here; its history says why."""
    digest = _digest(task.title, task.body)
    with kb.write_txn(conn, allow_nested=True):
        now = kb.get_task(conn, task.id)
        if now is not None and now.status == "triage" and not _declined(conn, task.id, digest):
            kb._append_event(conn, task.id, DECLINED, {"reason": reason, "text_sha256": digest})


@dataclass
class AutoPass:
    """Plan the oldest cards in Triage, a few a pass, while the owner has it turned on."""

    orch: object
    home: Path
    wait: int = 0
    not_before: float = field(default=0.0)

    async def run(self, boards: Callable[[], list[str]], may_go_on: Callable[[], bool],
                  unwell: Callable[[str], None]) -> list[Outcome]:
        """*may_go_on* is asked before each card and before each write; *unwell* hears of a board that cannot be read."""
        with kanban_scope(KanbanContext(self.home, "dispatcher", can_mutate=True)):
            if (not settings(self.orch, self.home)["auto_decompose"] or time.monotonic() < self.not_before
                    or not may_go_on()):
                return []

            def waiting():
                found = []
                for board in boards():
                    try:
                        found += _untouched(board)
                    except Exception:  # noqa: BLE001 -- one damaged board does not hold up the others
                        unwell(board)
                return sorted(found)

            done = []
            for _made, board, task_id in (await asyncio.to_thread(waiting))[:limit(self.orch, EACH_TICK)]:
                if not may_go_on():
                    break
                try:
                    done.append(await decompose(self.orch, task_id, board=board, author="dispatcher", home=self.home,
                                                may_write=may_go_on))
                except BudgetSpent:
                    break
                except planner.PlannerUnavailable as exc:
                    if not exc.asked:                       # later may go better, for this card and all others
                        self.wait = min(max(self.wait * 2, _FIRST_WAIT), _LONGEST_WAIT)
                        self.not_before = time.monotonic() + self.wait
                        break
                    logger.info("Kanban card %s in Triage was not planned: %s", task_id, exc)
                except (planner.CardChanged, NotInTriage):
                    continue                                # the owner was faster; the next pass looks again
                self.wait = 0
            return done

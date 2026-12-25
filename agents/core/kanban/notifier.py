"""Tell the owner on Telegram how a subscribed card moves on (H323).

A subscription names a destination the owner declared: ``home`` (the home channel, else the owner's own
chat) or a ``#name``. The chat behind it is looked up when a message leaves, so no board row, archive or
request can send a card to another chat. Nothing is sent for a card nobody subscribed.

One update goes out at most once per subscription. The board's cursor moves before the message leaves; it
goes back only when the message surely did not arrive, and then the update is tried again. When nobody can
know (a timeout, a hub killed in the middle) it is not sent again, and the card says so.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time

from agents.core.channels import delivery_ledger, directory, outbound

from .cli_upstream.output import _err
from .cli_upstream.sink import emit
from .context import KanbanContext, kanban_scope
from .upstream import kanban_db as kb
from .upstream import kanban_db_connect as kbc
from .upstream import kanban_db_notify as kbn

logger = logging.getLogger(__name__)

HOME = "home"
PLATFORM = "telegram"
#: The platform of a row that names a conversation of this hub (``chats``), not a declared chat.
CONVERSATION = "session"
#: What a subscriber hears about. Verdicts are not here: the worker goes on after a refused hand-off.
KINDS = ("completed", "blocked", "block_loop_detected", "gave_up", "review_requested", "changes_requested")
#: Refusals that prove that nothing arrived.
_NOT_ARRIVED = frozenset({"not_connected", "rate_limited", "unauthorized", "forbidden", "not_found", "chat_not_found",
                          "thread_not_found", "http_400"})
_SEND_SECONDS = 60
_LONGEST_WAIT = 3600
_PER_PASS = 20
_MAX_LINES = 6
_TABLE = "nerva_board_updates"


class NotPossible(ValueError):
    """This subscription cannot be made; the message is for the owner."""


# ── subscriptions ───────────────────────────────────────────────────────────


def _resolve(orch, to: str):
    """``(target, "")``, or ``(None, why not)``, for a stored destination."""
    target, reason = outbound.resolve_target(orch, PLATFORM if to == HOME else to)
    if target is not None and target.channel != PLATFORM:
        return None, "board updates go to Telegram only"
    return target, reason


def _destination(orch, to: str | None, topic: str | None = None) -> str:
    """The name under which the destination the owner asked for is kept."""
    asked = str(to or HOME).strip()
    if asked == HOME or asked.startswith("#"):
        if topic:
            raise NotPossible("a topic belongs to the id of a chat; a name already says its topic")
        name = HOME if asked == HOME else f"#{directory.normalize_name(asked)}"
        target, reason = _resolve(orch, name)
        if target is None:
            raise NotPossible(reason)
        return name
    try:
        wanted = directory.parse_address(f"{asked}:topic:{topic}" if topic else asked)
    except ValueError:
        raise NotPossible(f"{asked!r} is not a chat: say home, a name like #dev, or the id of one of them") from None
    for name in (HOME, *(f"#{name}" for name in directory.names(getattr(orch, "get_setting", None)))):
        target, _reason = _resolve(orch, name)
        if target is not None and target.kwargs == wanted:
            return name
    raise NotPossible("board updates go only to your home channel, your own chat with Nerva, or a chat you named. "
                      "Send /channels name <name> in that chat, then subscribe with --chat-id '#<name>'")


def _only_telegram(platform: str) -> None:
    if platform.strip().lower() != PLATFORM:
        raise NotPossible(f"board updates go to Telegram only, not to {platform[:40]!r}")


def subscribe(orch, conn: sqlite3.Connection, task_id: str, platform: str = PLATFORM, to: str | None = None,
              topic: str | None = None) -> str:
    """Tell *to* about the card from now on; the name it is kept under. Asked twice, or under a second
    name of the same chat, it stays one subscription."""
    _only_telegram(platform)
    name = _destination(orch, to, topic)
    place = _resolve(orch, name)[0].kwargs
    for sub in _subs(conn, task_id):
        target, _reason = _resolve(orch, sub["chat_id"])
        if sub["chat_id"] == name or (target is not None and target.kwargs == place):
            return sub["chat_id"]
    kbn.add_notify_sub(conn, task_id=task_id, platform=PLATFORM, chat_id=name)
    return name


def unsubscribe(orch, conn: sqlite3.Connection, task_id: str, platform: str = PLATFORM, to: str | None = None,
                topic: str | None = None) -> bool:
    asked = str(to or HOME).strip()
    if asked.startswith(f"{CONVERSATION}:"):
        platform, name = CONVERSATION, asked
    else:
        _only_telegram(platform)
        # A stored name goes also when it means no chat any more.
        name = asked if any(sub["chat_id"] == asked for sub in _subs(conn, task_id)) else _destination(orch, asked, topic)
    _initialize(conn)
    with kb.write_txn(conn):
        conn.execute(f"DELETE FROM {_TABLE} WHERE task_id = ? AND chat = ?", (task_id, name))  # nosec B608 - fixed name
    return kbn.remove_notify_sub(conn, task_id=task_id, platform=platform, chat_id=name)


def forget(conn, task_id: str | None = None) -> None:
    """Inside the caller's transaction: drop how the last update of a deleted card ended, or, without a
    card, of every subscription that is no longer there."""
    if not _made(conn):
        return
    if task_id is not None:
        conn.execute(f"DELETE FROM {_TABLE} WHERE task_id = ?", (task_id,))  # nosec B608 - fixed name
        return
    conn.execute(f"DELETE FROM {_TABLE} WHERE NOT EXISTS (SELECT 1 FROM kanban_notify_subs s "  # nosec B608
                 f"WHERE s.task_id = {_TABLE}.task_id AND s.chat_id = {_TABLE}.chat AND s.platform IN (?, ?))", (PLATFORM, CONVERSATION))


def _made(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (_TABLE,)).fetchone() is not None


def _subs(conn, task_id: str | None = None, *platforms: str) -> list[dict]:
    return [sub for sub in kbn.list_notify_subs(conn, task_id) if sub["platform"] in (platforms or (PLATFORM,))]


def _last(conn, task_id: str, chat: str) -> dict | None:
    if not _made(conn):
        return None
    row = conn.execute(f"SELECT state, reason, at FROM {_TABLE} WHERE task_id = ? AND chat = ?",  # nosec B608
                       (task_id, chat)).fetchone()
    return dict(row) if row else None


def channels(orch, conn: sqlite3.Connection | None = None, task_id: str | None = None) -> dict:
    """What the card's page shows: can updates go out, who gets them, how the last one ended."""
    target, reason = _resolve(orch, HOME)
    subs = _subs(conn, task_id, PLATFORM, CONVERSATION) if conn is not None else []
    rows = [{"to": sub["chat_id"], "mode": sub["delivery_mode"], **(_last(conn, task_id, sub["chat_id"]) or {"state": None, "reason": None, "at": None})}
            for sub in subs]
    return {
        "channels": [{"platform": PLATFORM, "label": "Telegram", "configured": target is not None, "reason": reason,
                      "subscribed": any(sub["chat_id"] == HOME for sub in subs)}],
        "subscribed": [_named(row["to"], row["mode"]) for row in rows],
        "updates": rows,
    }


def _named(to: str, mode: str) -> str:
    if to.startswith(f"{CONVERSATION}:"):
        return f"chat {to.removeprefix(f'{CONVERSATION}:')}" + (" (wakes it)" if "wake" in mode else "")
    return PLATFORM if to == HOME else f"{PLATFORM} {to}"


_SAID = {
    "sent": "the last update arrived",
    "sending": "an update is on its way",
    "waiting": "an update did not arrive and is tried again",
    "unknown": "an update may not have arrived; it is not sent again",
    "held": "the update waits",
    "waking": "its turn runs now",
    "woken": "the last update woke it",
    "failed": "the turn for the last update did not complete; it is not run again",
}


def _ended(to: str, mode: str, last: dict | None) -> str:
    said = [f"wakes it: {mode}"] if "wake" in mode else []
    if last:
        said.append(_SAID.get(last["state"], last["state"])
                    + (f": {last['reason']}" if last["reason"] and to.startswith(f"{CONVERSATION}:") else ""))
    return f"  ({'; '.join(said)})" if said else ""


def _conversation(orch, args, principal, session_id) -> bool:
    """Whether the command means the conversation it was typed in, and not a chat with a name."""
    from . import chats

    wakes = getattr(args, "delivery_mode", None) not in (None, "notify")
    named = args.chat_id is not None or args.thread_id is not None or args.platform not in (None, CONVERSATION)
    try:
        here = chats.target(orch, principal, session_id)["chat_id"]
    except NotPossible:
        if wakes or args.platform == CONVERSATION:
            raise
        return False
    if args.platform == CONVERSATION and args.thread_id is None and args.chat_id in (None, here):
        return True
    if wakes and named or args.platform == CONVERSATION:
        raise NotPossible(chats._IN_WAY)
    return not named


def command(orch, args, principal=None, session_id=None) -> int:
    """``notify-subscribe``, ``notify-list`` and ``notify-unsubscribe``, said by *principal* in the
    conversation *session_id*, or in a terminal."""
    from . import chats

    action, tid = args.kanban_action, args.task_id
    with kb.connect_closing() as conn:
        chats.settle(conn)
        if action == "notify-list":
            rows = [(sub["task_id"], sub["chat_id"], sub["delivery_mode"], _last(conn, sub["task_id"], sub["chat_id"]))
                    for sub in _subs(conn, tid, PLATFORM, CONVERSATION)]
            if args.json:
                import json

                emit(json.dumps([{"task_id": task, "platform": CONVERSATION if to.startswith(f"{CONVERSATION}:") else PLATFORM,
                                  "to": to, "delivery_mode": mode, "last_update": last}
                                 for task, to, mode, last in rows], ensure_ascii=False, indent=2))
                return 0
            for task, to, mode, last in rows:
                emit(f"  {task}  " + (to if to.startswith(f"{CONVERSATION}:") else f"{PLATFORM}:{to}") + _ended(to, mode, last))
            if not rows:
                emit("(no subscriptions)")
            return 0
        task = kb.get_task(conn, tid)
        if task is None:
            return _err(f"no such task: {tid}")
        try:
            if action == "notify-unsubscribe":
                to = args.chat_id
                if _conversation(orch, args, principal, session_id):
                    here = chats.target(orch, principal, session_id)["chat_id"]
                    if args.platform or any(sub["chat_id"] == here for sub in _subs(conn, tid, CONVERSATION)):
                        to = here
                gone = unsubscribe(orch, conn, tid, args.platform or PLATFORM, to, args.thread_id)
                emit(f"Unsubscribed from {tid}" if gone else "(no such subscription)")
                return 0 if gone else 1
            unused = [flag for flag in ("user_id", "user_id_alt", "chat_type", "parent_chat_id", "guild_id",
                                        "notifier_profile") if getattr(args, flag, None)]
            if unused:
                raise NotPossible(f"--{unused[0].replace('_', '-')} is not used here: the destination is one you declared")
            if _conversation(orch, args, principal, session_id):
                mode = chats.subscribe(orch, conn, tid, principal, session_id, args.delivery_mode)["delivery_mode"]
                emit(f"Subscribed this conversation to {tid}: " + {
                    "notify": "it is told how the card goes on",
                    "notify+wake": "it is told how the card goes on, and the end of the card or a stop wakes it",
                    "wake": "the end of the card or a stop wakes it"}[mode] + _now(task))
                return 0
            name = subscribe(orch, conn, tid, args.platform or PLATFORM, args.chat_id, args.thread_id)
        except NotPossible as exc:
            return _err(f"kanban {action}: {exc}")
        emit(f"Subscribed {PLATFORM}:{name} to {tid}" + _now(task))
    return 0


def _now(task) -> str:
    return (f". The card is {task.status} now; you hear when it moves again"
            if task.status in {"done", "archived", "blocked", "review"} else "")


# ── delivery ────────────────────────────────────────────────────────────────


def _initialize(conn) -> None:
    if not _made(conn):
        with kb.write_txn(conn):
            conn.execute(f"CREATE TABLE IF NOT EXISTS {_TABLE} (task_id TEXT NOT NULL, chat TEXT NOT NULL, "
                         "state TEXT NOT NULL, event_id INTEGER NOT NULL, tries INTEGER NOT NULL DEFAULT 0, "
                         "next_at INTEGER NOT NULL DEFAULT 0, reason TEXT, at INTEGER NOT NULL, "
                         "PRIMARY KEY (task_id, chat))")


def quiet(orch) -> bool:
    """The owner's night, as scheduled jobs read it: an update waits for the morning."""
    from agents.core.autonomy.jobs import (
        DEFAULT_QUIET_END,
        DEFAULT_QUIET_START,
        QUIET_END_SETTING,
        QUIET_START_SETTING,
        quiet_hour,
        setting_hour,
    )
    from agents.core.autonomy.schedule_runtime import is_night

    return is_night(quiet_hour(time.time()), start=setting_hour(orch, QUIET_START_SETTING, DEFAULT_QUIET_START),
                    end=setting_hour(orch, QUIET_END_SETTING, DEFAULT_QUIET_END))


def due(conn, platform: str) -> list[tuple[str, str]]:
    """The subscriptions of *platform* that have something to say now. The caller's pass holds the lock of
    that platform, so whatever still says it is being sent was left by a hub that stopped."""
    _initialize(conn)
    now, own = int(time.time()), "IN" if platform == CONVERSATION else "NOT IN"
    mine = f"{own} (SELECT chat_id FROM kanban_notify_subs WHERE platform = '{CONVERSATION}')"  # nosec B608 - fixed names
    left = f"FROM {_TABLE} WHERE state IN ('sending', 'waking') AND chat {mine}"
    if conn.execute(f"SELECT 1 {left}").fetchone():  # nosec B608
        with kb.write_txn(conn):
            conn.execute(f"UPDATE {_TABLE} SET at = ?, reason = CASE state WHEN 'waking' THEN "  # nosec B608
                         "'the hub stopped during the turn; look at the conversation' ELSE "
                         "'the hub stopped while it was sending' END, state = 'unknown' "
                         f"WHERE state IN ('sending', 'waking') AND chat {mine}", (now,))
    waiting = {(row["task_id"], row["chat"]) for row in conn.execute(
        f"SELECT task_id, chat FROM {_TABLE} WHERE state IN ('waiting', 'held') AND next_at > ?", (now,))}  # nosec B608
    marks = ",".join("?" for _ in KINDS)
    return [(row["task_id"], row["chat_id"]) for row in conn.execute(
        "SELECT s.task_id, s.chat_id FROM kanban_notify_subs s WHERE s.platform = ? AND EXISTS "
        "(SELECT 1 FROM task_events e WHERE e.task_id = s.task_id AND e.id > s.last_event_id "
        f"AND e.kind IN ({marks})) ORDER BY s.last_event_id", (platform, *KINDS))  # nosec B608 - only '?'
        if (row["task_id"], row["chat_id"]) not in waiting]


async def send(orch, adapter, text: str, place: dict) -> tuple[str, str | None, int]:
    """Send one line to Telegram: ``(state, why, seconds to wait)``, where ``waiting`` surely did not arrive."""
    outcome, token = delivery_ledger.begin_outcome()
    try:
        async with asyncio.timeout(_SEND_SECONDS):
            arrived = bool(await adapter.send(text, plain=True, voice=False, **place))
        why = outcome.kind or "no confirmation"
    except Exception as exc:  # noqa: BLE001 -- it may have left before this
        arrived, why, outcome.ambiguous = False, type(exc).__name__, True
    finally:
        delivery_ledger.end_outcome(token)
    state = ("sent" if arrived else "waiting" if why in _NOT_ARRIVED and not outcome.partial and not outcome.ambiguous
             else "unknown")
    outbound._audit(orch, {"channel": PLATFORM, "chars": len(text), "source": "kanban", "delivered": arrived})
    if not arrived:
        logger.warning("a board update did not reach Telegram (%s): %s", why, state)
    return state, None if arrived else why, outcome.retry_after


class BoardUpdates:
    """The part of the board watcher that speaks. One pass at a time on a computer."""

    def __init__(self, dispatcher):
        self.dispatcher, self.orch, self.home = dispatcher, dispatcher.orch, dispatcher.home
        self._purged = 0.0

    async def deliver(self) -> int:
        """One pass over every board; how many messages arrived."""
        if quiet(self.orch) or not self.home.is_dir():
            return 0
        from agents.core import estop

        sent, left = 0, _PER_PASS
        with kbc._dispatch_tick_lock(self.home / "nerva-host-updates", strict=True) as held:
            if not held:
                return 0
            purge = time.time() - self._purged > 86_400
            for board in await asyncio.to_thread(self.dispatcher._boards):
                for task_id, chat in await asyncio.to_thread(self._due, board, purge):
                    if left <= 0 or estop.check_paused("kanban", logger):
                        return sent
                    arrived = await self._one(board, task_id, chat)
                    left -= arrived is not None
                    if arrived is False:                    # the rest would wait for the same broken line
                        return sent
                    sent += arrived is True
            if purge:
                self._purged = time.time()
        return sent

    def _on(self, board, work):
        with (kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            return work(conn)

    def _due(self, board, purge) -> list[tuple[str, str]]:
        """The subscriptions of a board that have something to say now."""
        try:
            with kanban_scope(KanbanContext(self.home, "dispatcher", board=board)):
                if not kbn.count_notify_subs(board=board):
                    return []

            def look(conn):
                _initialize(conn)
                if purge:
                    kbn.purge_stale_done_notify_subs(conn)
                    with kb.write_txn(conn):
                        forget(conn)
                return due(conn, PLATFORM)

            return self._on(board, look)
        except Exception:
            self.dispatcher._say_unwell(board)
            return []

    async def _one(self, board, task_id, chat) -> bool | None:
        """Whether the message arrived; None when there was nothing to send or no way to."""
        from agents.core.channels.send_rate_limit import allow_send

        target, _reason = _resolve(self.orch, chat)
        adapter = (getattr(self.orch, "channels", None) or {}).get(PLATFORM)
        if target is None or adapter is None or not allow_send(PLATFORM):
            return None                                     # nothing is claimed: it waits until there is a way
        claimed = await asyncio.to_thread(self._on, board, lambda conn: _claim(conn, board, task_id, chat))
        if claimed is None:
            return None
        text, old, new = claimed
        state, why, retry_after = await send(self.orch, adapter, text, target.kwargs)
        await asyncio.to_thread(self._on, board, lambda conn: _settle(conn, task_id, chat, state, why, old, new, retry_after))
        return state == "sent"


def _claim(conn, board, task_id, chat) -> tuple[str, int, int] | None:
    """Take what this subscription has not heard, as one message. The cursor moves here, before it leaves."""
    with kb.write_txn(conn):
        old = kbn._notify_cursor(conn, task_id, PLATFORM, chat, None)
        task = kb.get_task(conn, task_id)
        if old is None or task is None:
            return None
        new, events = kbn.unseen_events_for_sub(conn, task_id=task_id, platform=PLATFORM, chat_id=chat, kinds=KINDS)
        if not events:
            return None
        text = _message(conn, board, task, events)
        kbn._cas_cursor(conn, kbn._sub_key(task_id, PLATFORM, chat, None), new, old)
        conn.execute(
            f"INSERT INTO {_TABLE} (task_id, chat, state, event_id, at) VALUES (?, ?, 'sending', ?, ?) "  # nosec B608
            "ON CONFLICT(task_id, chat) DO UPDATE SET state = 'sending', event_id = excluded.event_id, reason = NULL, "
            "at = excluded.at", (task_id, chat, new, int(time.time())))
    return text, old, new


def _settle(conn, task_id, chat, state, why, old, new, retry_after) -> None:
    with kb.write_txn(conn):
        if conn.execute(f"SELECT 1 FROM {_TABLE} WHERE task_id = ? AND chat = ?", (task_id, chat)).fetchone() is None:  # nosec B608
            return                                          # unsubscribed while it was on its way
        if state == "waiting":
            kbn._cas_cursor(conn, kbn._sub_key(task_id, PLATFORM, chat, None), old, new)
        record(conn, task_id, chat, state, why, new, retry_after)


def record(conn, task_id, chat, state, why, event_id, retry_after=0) -> None:
    """Inside the caller's write: how the update of one subscription stands. One that is tried again
    waits longer each time, up to an hour."""
    now, again = int(time.time()), state in {"waiting", "held"}
    row = conn.execute(f"SELECT tries FROM {_TABLE} WHERE task_id = ? AND chat = ?", (task_id, chat)).fetchone()  # nosec B608
    tries = (row["tries"] if row else 0) + 1 if again else 0
    wait = max(int(retry_after or 0), min(_LONGEST_WAIT, 30 * 2 ** min(tries, 10))) if again else 0
    conn.execute(f"INSERT INTO {_TABLE} (task_id, chat, state, event_id, tries, next_at, reason, at) "  # nosec B608
                 "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(task_id, chat) DO UPDATE SET state = excluded.state, "
                 "event_id = excluded.event_id, tries = excluded.tries, next_at = excluded.next_at, "
                 "reason = excluded.reason, at = excluded.at",
                 (task_id, chat, state, event_id, tries, now + wait if wait else 0, why, now))


def _message(conn, board: str, task, events) -> str:
    """What happened to a card, short and without credentials."""
    title, lines = changes(conn, task, events)
    return "\n".join([f"Board update: {title}", *lines, f"Card {task.id} on the board {board}"])


def kept_here(conn, task) -> str | None:
    """The agent that never leaves this computer and has a part in the card, if there is one."""
    from agents.core.llm.hybrid_router import LOCAL_ONLY_AGENTS

    people = {task.assignee, task.created_by, *(run.profile for run in kb.list_runs(conn, task.id))}
    return min((name for name in people if name in LOCAL_ONLY_AGENTS), default=None)


def changes(conn, task, events, limit: int = 400) -> tuple[str, list[str]]:
    """The title of a card and what happened to it, each detail at most *limit* long. The words of an
    agent that never leaves this computer stay here."""
    private = kept_here(conn, task)
    lines = [_event_line(conn, task, event, silent=bool(private), limit=limit) for event in events[-_MAX_LINES:]]
    if len(events) > _MAX_LINES:
        lines.insert(0, f"({len(events) - _MAX_LINES} earlier changes are in the card's history)")
    return f"a card of {private}, whose text stays on this computer" if private else _short(task.title, 160), lines


def _short(text, limit: int) -> str:
    from agents.core.security.log_redaction import SecretRedactionFilter

    said = " ".join(SecretRedactionFilter().redact_text(str(text or "")).split())
    return said if len(said) <= limit else said[:limit].rstrip() + "…"


def _event_line(conn, task, event, *, silent: bool, limit: int) -> str:
    said = event.payload or {}
    kind, detail = event.kind, ""
    # The words of the run, not the event's: those are cut, and half a credential is not recognised.
    run = kb.get_run(conn, event.run_id) if event.run_id is not None else None
    if kind == "completed":
        what, detail = "Done", (run.summary if run is not None else None) or said.get("summary")
        if task.goal_mode:
            row = conn.execute("SELECT kind FROM task_events WHERE task_id = ? AND id < ? AND kind IN "
                               "('goal_judged', 'goal_accepted') ORDER BY id DESC LIMIT 1", (task.id, event.id)).fetchone()
            what = ("Done, accepted by you without the judge" if row is not None and row["kind"] == "goal_accepted"
                    else "Done, and the judge agrees")
    elif kind == "blocked":
        what, detail = "Stopped, it waits for you", said.get("reason")
    elif kind == "block_loop_detected":
        what, detail = "Stopped again for the same reason, it waits for you in triage", said.get("reason")
    elif kind == "gave_up":
        what, detail = f"Stopped after {said.get('failures') or 'too many'} failed attempts", said.get("error")
    elif kind == "review_requested":
        what, detail = "Ready for review", (run.summary if run is not None else None) or said.get("summary")
    else:
        what, detail = "Sent back with changes", said.get("reason")
    detail = "" if silent else _short(detail, limit)
    return f"{what}: {detail}" if detail else f"{what}."

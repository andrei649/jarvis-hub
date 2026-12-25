"""Tell the conversation that asked how a card ended, and wake it once (H472).

``/kanban notify-subscribe <card>`` typed in the owner's desktop chat or direct Telegram chat subscribes
that conversation. ``notify`` puts a line in it, ``wake`` starts one local turn in it so that Nerva
answers in its own words, ``notify+wake`` does both. The row says where the conversation is, never who
speaks in it: the owner is confirmed again when a line or a turn is due.

Two marks of the donor's row keep it to once, also across a restart. ``last_ping_event_id`` moves before a
line leaves, ``last_event_id`` before a turn starts. The first goes back when the line surely did not
arrive; the second never does, because a turn that started may have acted. What may not run now (an
emergency stop, the night, a busy chat, plan mode, a spent interrupt budget) takes no mark, so it waits.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
import threading
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from agents.core import context_refs, estop, safe_mode
from agents.core.paths import data_path

from . import notifier
from .context import KanbanContext, kanban_scope
from .notifier import NotPossible
from .upstream import kanban_db as kb
from .upstream import kanban_db_connect as kbc
from .upstream import kanban_db_notify as kbn

logger = logging.getLogger(__name__)

PLATFORM = notifier.CONVERSATION
SCAN_SECONDS = 15
WAKE_KIND = "session.board_wake"
#: The turn is a local one of this agent, like /bg and /hb.
AGENT = "jarvis"
#: What wakes: the card is over, or its worker stopped and the next step is the owner's.
ENDS = frozenset({"completed", "blocked", "block_loop_detected", "gave_up", "review_requested"})
OPENING = "News of a card on the task board that this conversation asked to hear about"
_ASK = ("Tell the owner in a few words of your own what came of it, and what waits for the owner, if anything does. "
        "This is news and not a request: do not start other work because of it. `/kanban show` with the number of "
        "the card prints all of it to the owner.")
_IN_WAY = "a turn belongs to a conversation. Type /kanban notify-subscribe <card> --delivery-mode notify+wake in the chat that should be woken"


# ── subscriptions ───────────────────────────────────────────────────────────


def target(orch, principal, session_id, mode: str | None = None) -> dict:
    """The row for the conversation *session_id*, in which the owner speaks as *principal*."""
    from agents.core.session_heartbeat_route import HeartbeatRefused, owner_route

    try:
        route = owner_route(principal)
    except HeartbeatRefused:
        raise NotPossible(_IN_WAY + ": your desktop chat, or your own direct chat with Nerva on Telegram") from None
    if not session_id:
        raise NotPossible(_IN_WAY)
    if getattr(getattr(getattr(orch, "memory", None), "conversation", None), "persist", False) is not True:
        raise NotPossible("conversations are not saved on this hub, so none can be told later")
    return {"platform": PLATFORM, "chat_id": f"{PLATFORM}:{session_id}", "thread_id": None, "delivery_mode": mode,
            "delivery_metadata": {"topic": "", "card": "", **route}}


def subscribe(orch, conn: sqlite3.Connection, task_id: str, principal, session_id, mode: str | None = None) -> dict:
    """Subscribe the conversation to the card, or change the mode of its subscription; the row."""
    row = target(orch, principal, session_id, mode)
    # A card made under this one inherits the row. Only the card the owner named starts turns.
    row["delivery_metadata"]["card"] = task_id
    kbn.add_notify_sub(conn, task_id=task_id, **row)
    return next(sub for sub in kbn.list_notify_subs(conn, task_id) if sub["chat_id"] == row["chat_id"])


def on_create(orch, principal, session_id) -> dict | None:
    """With ``llm.kanban_auto_subscribe`` on: the row for the chat in which a card is made (a line, no turn)."""
    if orch.get_setting("llm.kanban_auto_subscribe", False) is not True:
        return None
    try:
        return target(orch, principal, session_id, "notify")
    except NotPossible:
        return None


def _route(sub: dict) -> dict:
    """The route as ``session_loops._route_of`` makes it."""
    said = sub["delivery_metadata"]
    route = {name: str(said.get(name) or "") for name in ("channel", "chat", "sender", "scope")}
    return {**route, "topic": str(said["topic"])} if said.get("topic") else route


# ── a conversation that goes on under another id ────────────────────────────

_MOVES = "boardchats:moves"
_MOVES_LOCK = threading.Lock()


def _store():
    from agents.core.session_loops import _loops
    from agents.vendor.hermes_compat import goals

    _loops()                                    # puts the hub's own store in place
    return goals._get_session_db()


def _read_moves(store) -> list:
    return json.loads(store.get_meta(_MOVES) or '{"moves": []}')["moves"]


def _write_moves(store, moves) -> None:
    store.set_meta(_MOVES, json.dumps({"status": "active", "moves": moves[-200:]}))   # "active": never evicted


def _boards(home) -> list[str]:
    with kanban_scope(KanbanContext(home, "dispatcher", can_mutate=True)):
        return [meta["slug"] for meta in kb.list_boards(include_archived=False) if kb.kanban_db_path(meta["slug"]).is_file()]


def follow(old: str, new: str, *, channel: str | None = None) -> None:
    """``/new``, ``/undo`` or a rollover took a conversation to *new*. Noted here and written by the next
    pass: this runs on the hub's loop, and another process may be writing to the board."""
    home = data_path("kanban")
    if not home.is_dir():
        return

    def asked(board):
        try:
            with kanban_scope(KanbanContext(home, "dispatcher", board=board)):
                return kbn.count_notify_subs(board=board, platform=PLATFORM, chat_id=f"{PLATFORM}:{old}")
        except (sqlite3.Error, OSError):
            return True                         # it cannot be read now; the pass looks again
    if any(asked(board) for board in _boards(home)) or _pending_to(old):
        with _MOVES_LOCK:
            store = _store()
            _write_moves(store, [*_read_moves(store), [old, new, channel]])


def _pending_to(session: str) -> bool:
    with _MOVES_LOCK:
        return any(move[1] == session for move in _read_moves(_store()))


def _move(conn, old: str, new: str, channel: str | None) -> None:
    was, now = f"{PLATFORM}:{old}", f"{PLATFORM}:{new}"
    keys = [(sub["task_id"], was) for sub in kbn.list_notify_subs(conn)
            if sub["chat_id"] == was and (not channel or sub["delivery_metadata"].get("channel") == channel)]
    if not keys:
        return                                  # a move that is looked at again writes nothing
    with kb.write_txn(conn):
        for key in keys:
            # The new conversation may have asked for the same card already: then its own row stays.
            for table, column in (("kanban_notify_subs", "chat_id"), (notifier._TABLE, "chat")):
                conn.execute(f"UPDATE OR IGNORE {table} SET {column} = ? WHERE task_id = ? AND {column} = ?",  # nosec B608
                             (now, *key))
                conn.execute(f"DELETE FROM {table} WHERE task_id = ? AND {column} = ?", key)  # nosec B608 - fixed names


def settle(conn) -> None:
    """Write the noted moves on this board now: a command finds the subscriptions its conversation had under
    its earlier id also before the next pass, which at night comes in the morning."""
    try:
        with _MOVES_LOCK:
            moves = _read_moves(_store())
        if moves:
            notifier._initialize(conn)
            for move in moves:
                _move(conn, *move)
    except Exception:  # noqa: BLE001 -- the pass tries again
        logger.warning("board subscriptions could not follow their conversations yet", exc_info=True)


# ── delivery ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _News:
    """What one subscription has not heard."""

    board: str
    sub: dict
    newest: int
    text: str            # the line, "" when there is none to send
    fallback: str        # the line for a chat whose turn could not be made
    prompt: str          # "" when nothing wakes
    card: str            # what the turn reads beside the prompt

    @property
    def session(self) -> str:
        return self.sub["chat_id"].removeprefix(f"{PLATFORM}:")


async def scan(orch) -> int:
    """The hub's scheduler job. How many conversations were told or woken."""
    autonomy = getattr(orch, "_autonomy", None)
    if autonomy is None or orch.get_setting("llm.kanban", False) is not True or safe_mode.enabled():
        return 0
    try:
        return await ChatUpdates(autonomy.kanban_dispatcher()).deliver()
    except Exception:  # noqa: BLE001 -- the next pass tries again
        logger.warning("The chats that asked about cards could not be looked after", exc_info=True)
        return 0


class ChatUpdates:
    """One pass at a time on a computer: every line first, then the turns, one after another."""

    def __init__(self, dispatcher):
        self.dispatcher, self.orch, self.home = dispatcher, dispatcher.orch, dispatcher.home

    async def deliver(self) -> int:
        if not self.home.is_dir() or notifier.quiet(self.orch) or estop.check_paused("kanban", logger):
            return 0
        with kbc._dispatch_tick_lock(self.home / "nerva-host-chats", strict=True) as held:
            if not held:
                return 0
            boards = await asyncio.to_thread(self.dispatcher._boards)
            await asyncio.to_thread(self._settle_moves, boards)
            due = [(board, *key) for board in boards for key in await asyncio.to_thread(self._due, board)]
            done, turns = 0, []
            for board, task_id, chat in due:
                if estop.check_paused("kanban", logger):
                    return done
                try:
                    news = await asyncio.to_thread(self._on, board, lambda conn, at=(board, task_id, chat): self._look(conn, *at))
                    if news is None or not await self._line(news):
                        continue
                    if not news.prompt:
                        await self._mark(news, None, move=("last_event_id", news.newest))
                        done += 1
                        continue
                except Exception:  # noqa: BLE001 -- one card does not keep the other chats waiting
                    logger.warning("The chat that asked about card %s could not be told now", task_id, exc_info=True)
                    continue
                turns.append(news)
            for news in turns:
                if notifier.quiet(self.orch) or estop.check_paused("kanban", logger):
                    return done
                try:
                    done += await self._wake(news)
                except Exception:  # noqa: BLE001
                    logger.warning("The chat that asked about card %s could not be woken now", news.sub["task_id"], exc_info=True)
        return done

    def _on(self, board, work):
        with (kanban_scope(KanbanContext(self.home, "dispatcher", board=board, can_mutate=True)),
              kb.connect_closing(board=board) as conn):
            return work(conn)

    def _settle_moves(self, boards) -> None:
        with _MOVES_LOCK:
            moves = _read_moves(_store())
        if not moves:
            return
        locked = False
        for board in boards:
            try:
                self._on(board, lambda conn: (notifier._initialize(conn), [_move(conn, *move) for move in moves]))
            except Exception as exc:
                locked = locked or isinstance(exc, sqlite3.OperationalError)
                self.dispatcher._say_unwell(board)
        if locked:
            return                              # another process is writing to it: the moves stay noted
        with _MOVES_LOCK:
            store = _store()
            _write_moves(store, _read_moves(store)[len(moves):])

    def _due(self, board) -> list[tuple[str, str]]:
        try:
            with kanban_scope(KanbanContext(self.home, "dispatcher", board=board)):
                if not kbn.count_notify_subs(board=board, platform=PLATFORM):
                    return []
            return self._on(board, lambda conn: notifier.due(conn, PLATFORM))
        except Exception:
            self.dispatcher._say_unwell(board)
            return []

    def _look(self, conn, board, task_id, chat) -> _News | None:
        sub = next((sub for sub in kbn.list_notify_subs(conn, task_id)
                    if sub["platform"] == PLATFORM and sub["chat_id"] == chat), None)
        task = kb.get_task(conn, task_id)
        if sub is None or task is None:
            return None
        newest, events = kbn.unseen_events_for_sub(conn, task_id=task_id, platform=PLATFORM, chat_id=chat,
                                                   kinds=notifier.KINDS)
        if not events:
            return None
        named = sub["delivery_metadata"].get("card") == task_id and not notifier.kept_here(conn, task)
        wakes = named and "wake" in sub["delivery_mode"] and any(event.kind in ENDS for event in events)
        line = notifier._message(conn, board, task, events)
        fresh = [event for event in events if event.id > sub["last_ping_event_id"]]
        says = fresh and ("notify" in sub["delivery_mode"] or not named) and not self._told_elsewhere(conn, sub)
        prompt = card = ""
        if wakes:
            title, changes = notifier.changes(conn, task, events, limit=2000)
            comments = [f"{one.author}: {notifier._short(one.body, 500)}" for one in kb.list_comments(conn, task_id)[-5:]]
            card = json.dumps({"board": board, "title": title, "status": task.status,
                               "description": notifier._short(task.body, 2000), "last_comments": comments,
                               "changes": changes}, ensure_ascii=False, indent=1)
            prompt = f"{OPENING} ({task_id}). {_ASK}"
        return _News(board, sub, newest, notifier._message(conn, board, task, fresh) if says else "", line, prompt, card)

    def _told_elsewhere(self, conn, sub) -> bool:
        """Whether a subscription by name (``home``, ``#dev``) sends its line to this same chat."""
        from agents.core.session_loops import _address

        try:
            here = {key: str(value) for key, value in _address(_route(sub)).items()}
        except ValueError:
            return False
        for other in notifier._subs(conn, sub["task_id"]):
            found, _why = notifier._resolve(self.orch, other["chat_id"])
            if found is not None and {key: str(value) for key, value in found.kwargs.items()} == here:
                return True
        return False

    async def _mark(self, news, state, why=None, *, move=None, retry_after=0) -> bool:
        """Write how it stands, and *move* ``(mark, to)`` of the row in the same write. False when the
        subscription is gone or somebody else moved the mark."""
        def write(conn):
            key = kbn._sub_key(news.sub["task_id"], PLATFORM, news.sub["chat_id"], None)
            with kb.write_txn(conn):
                row = conn.execute(f"SELECT last_event_id, last_ping_event_id FROM kanban_notify_subs {kbn._SUB_KEY_WHERE}",  # nosec B608
                                   key).fetchone()
                if row is None:
                    return False
                if move is not None:
                    mark, to = move
                    if row[mark] != (news.newest if to == news.sub[mark] else news.sub[mark]):     # going back, or on
                        return False
                    conn.execute(f"UPDATE kanban_notify_subs SET {mark} = ? {kbn._SUB_KEY_WHERE}", (to, *key))  # nosec B608
                if state is not None:
                    notifier.record(conn, news.sub["task_id"], news.sub["chat_id"], state, why, news.newest, retry_after)
            return True

        return await asyncio.to_thread(self._on, news.board, write)

    @asynccontextmanager
    async def _free(self, news, route):
        """Hold the conversation, as a message in it would, when nobody is talking in it. Whether it is held."""
        from agents.core.session_loops import _route_base, _session_busy

        if _session_busy(self.orch, news.session, route):
            yield False
            return
        async with AsyncExitStack() as leases:
            for key in dict.fromkeys((_route_base(route) or news.session, news.session)):
                if not await leases.enter_async_context(self.orch.turn_lease(key, idle_only=True)):
                    yield False
                    return
            yield True

    async def _reach(self, news, route) -> bool:
        """Whether there is a way to this chat now, with its owner in it. A lasting obstacle is written down."""
        from agents.core.session_background import _telegram_up
        from agents.core.session_loops import _tick_principal

        if route["channel"] == "telegram" and not _telegram_up(self.orch):
            return False
        principal, why = _tick_principal(self.orch, route)
        if principal is None:
            await self._mark(news, "held", why)
        return principal is not None

    async def _saved(self, news) -> bool:
        """Whether the conversation is still saved here; one that was deleted is not brought back."""
        from agents.core.session_continuation import current_instance

        if await asyncio.to_thread(current_instance, self.orch.checkpoints, news.session):
            return True
        await self._mark(news, "held", "the conversation was deleted or is not saved")
        return False

    async def _line(self, news, *, instead=False) -> bool:
        """Send the line, when there is one. Whether this subscription may go on."""
        text = news.fallback if instead else news.text
        if not text:
            return True
        route = _route(news.sub)
        if not await self._reach(news, route):
            return False
        ping = ("last_ping_event_id", news.newest)
        if route["channel"] != "telegram":
            if instead:                                             # its turn holds the conversation
                return await self._write_down(news, text, ping)
            async with self._free(news, route) as held:
                return held and await self._saved(news) and await self._write_down(news, text, ping)
        from agents.core.channels.send_rate_limit import allow_send
        from agents.core.session_loops import _address

        adapter = (getattr(self.orch, "channels", None) or {}).get("telegram")
        if adapter is None or not allow_send("telegram") or not await self._mark(news, "sending", move=ping):
            return False
        state, why, retry_after = await notifier.send(self.orch, adapter, text, _address(route))
        back = ("last_ping_event_id", news.sub["last_ping_event_id"]) if state == "waiting" else None
        await self._mark(news, state, why, move=back, retry_after=retry_after)
        return state != "waiting"

    async def _write_down(self, news, text, ping) -> bool:
        from agents.core.learning.memory_proposals import COMMAND_REPLY
        from agents.core.session_loops import _open_conversation, _tell_windows

        why = await _open_conversation(self.orch, news.session)
        if why:
            await self._mark(news, "held", why)
            return False
        if not await self._mark(news, "sending", move=ping):
            return False
        state = "sent"
        try:
            note = getattr(self.orch, "_note_turn_taint", None)
            if callable(note):
                await note(news.session, COMMAND_REPLY)             # H443: it quotes the card
            await self.orch.memory.add_turn(news.session, "assistant", text, agent_id="commands")
        except Exception:  # noqa: BLE001 -- it may be saved
            logger.warning("a board update could not be saved in its conversation", exc_info=True)
            state = "unknown"
        await self._mark(news, state, None if state == "sent" else "saving it was not confirmed")
        await _tell_windows(self.orch, news.session, "reply" if state == "sent" else "review")
        return True

    async def _wake(self, news) -> int:
        """One turn in the conversation that asked; 1 when it ran or the chat got the line instead."""
        from agents.core import session_heartbeat as turns
        from agents.core.session_heartbeat_route import HeartbeatRefused, live_owner

        route = _route(news.sub)
        if not await self._reach(news, route):
            return 0
        async with self._free(news, route) as held:
            if not held or not await self._saved(news):
                return 0
            try:
                live_owner(self.orch, news.session, route)
            except HeartbeatRefused as exc:
                if exc.__cause__ is not None:                       # it could not be looked up
                    await self._mark(news, "held", str(exc))
                    return 0
                return await self._instead(news, "sent", f"{exc} No other conversation is woken.")
            budget = getattr(getattr(self.orch, "autonomy", None), "budget", None)
            if budget is None or budget.remaining() <= 0:
                await self._mark(news, "held", "today's interrupts are used up (autonomy.interrupt_budget)")
                return 0
            try:
                principal, _when = await turns.prepare_turn(
                    self.orch, news.session, route, AGENT, limit=1, runs=0, since=turns.now(), wall_seconds=86_400,
                    kind=WAKE_KIND)
            except HeartbeatRefused as exc:
                await self._mark(news, "held", str(exc))
                return 0
            except Exception:  # noqa: BLE001 -- nothing has started
                logger.warning("a conversation could not be opened for its card", exc_info=True)
                await self._mark(news, "held", "the conversation could not be opened")
                return 0
            if not await self._mark(news, "waking", move=("last_event_id", news.newest)):
                return 0
            return await self._turn(news, route, principal, budget)

    async def _turn(self, news, route, principal, budget) -> int:
        from agents.core import session_heartbeat as turns
        from agents.core.session_heartbeat_route import HeartbeatRefused
        from agents.core.session_loops import _tell_windows

        started = answered = False
        why = "the turn did not complete"

        async def leaving() -> bool:
            nonlocal answered
            answered = True
            return True

        async def turn() -> bool:
            nonlocal started, why
            started = True
            # The card's words are somebody else's: read as content, not kept as the owner's message, and an
            # action planned from them asks first.
            read = context_refs.bind_attached(context_refs.with_card(news.prompt, news.sub["task_id"], news.card))
            try:
                await turns.run_turn(self.orch, news.session,
                                     {"prompt": news.prompt, "agent": AGENT, "channel": route["channel"], "route": route},
                                     principal, may_send=leaving, door="board")
                return True
            except HeartbeatRefused as exc:
                why = str(exc)
            except Exception:  # noqa: BLE001 -- it may have acted, so it is not run again
                logger.warning("the turn for a card did not complete", exc_info=True)
            finally:
                context_refs.reset_attached(read)
            return False

        # An attempt of its own: the ledger refuses for good an id that it refused once, and the row's mark
        # already keeps the turn to once.
        name = hashlib.sha256("\0".join((news.board, news.sub["task_id"], news.session, str(news.newest),
                                         str(turns.now()))).encode()).hexdigest()
        result = await budget.delivery_broker.dispatch(f"board-wake-{name[:32]}", "board_wake", turn)
        if not started:
            await self._mark(news, "held", "the interrupt budget did not admit it",
                             move=("last_event_id", news.sub["last_event_id"]))
            return 0
        if result["status"] == "delivered":
            await self._mark(news, "woken")
            if route["channel"] != "telegram":
                await _tell_windows(self.orch, news.session, "reply")
            return 1
        if answered:                                                # on Telegram: the reply is saved, and may have arrived
            await self._mark(news, "unknown", why)
            return 1
        return await self._instead(news, "failed", why)

    async def _instead(self, news, state, why) -> int:
        """No turn answered: the chat gets the line, unless it has it. The events are done with."""
        from agents.core.session_loops import _tell_windows

        told = "notify" in news.sub["delivery_mode"] or await self._line(news, instead=True)
        if state == "failed":
            await self._mark(news, state, why if told else f"{why} The chat could not be told either.")
            if news.sub["delivery_metadata"].get("channel") != "telegram":
                await _tell_windows(self.orch, news.session, "review")
        elif told:
            await self._mark(news, state, why, move=("last_event_id", news.newest))
        return int(told)

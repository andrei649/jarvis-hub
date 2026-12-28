"""A chat of this hub that another hub answers (H085).

The hub that holds a bot's token need not be the one that thinks. The owner gives one of its chats to a room
on another hub: a message written there goes over the signed link of ``room_peers`` into that room, an agent
of the other hub answers it, and the answer goes back into the chat the usual way. The other hub never has
the token, and this one never has the other's keys, models or memory.

The invited side of the link is the one with the chat. It needs the permission ``message``. For the hub that
answers, whoever writes is a guest from an untrusted origin (``room_peers.member_turn``): what needs approval
waits on that hub, for its owner. Each chat has a conversation of its own there.

* **One message, one answer.** A message has the number the platform gave it. Sent again, because an answer got
  lost or a hub was started again, it is found by that number and not asked twice.
* **Never answered by somebody else.** A chat that is given away is not answered here when the other hub cannot be
  reached: the person reads that it was not delivered.
* A command (``/status``) is about the hub it is typed to, and stays here.

H658: a person at the other hub can also take part in the room itself (:meth:`RoomRelay.say`, :meth:`RoomRelay.read`).
They write under their name there, are told the number their message got, and read what is said in the room from the
moment they joined, in its order, each answer with the number of the message it answers. That is all they read: no
earlier message, tool call, description, other room or conversation of that hub. Their messages are answered one after
the other. When the membership is taken back, the next question is refused, also one that was waiting, and an answer
that is being written for them ends.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import hashlib
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import room_turns
from .channels.outbound_safety import sanitize_text
from .paths import data_path
from .persistence import JsonStore
from .room_peers import RoomPeerError, member_turn
from .rooms import RoomAuthorityError

logger = logging.getLogger("jarvis.room_relay")

MAX_TEXT = 16_000
MAX_CHATS = 50
#: Answers the hub that thinks remembers for one member, and for how long.
MAX_KEPT = 200
KEPT_SECONDS = 86_400.0
#: H658: messages in one page of a room, how much of one is given, and the most a page may weigh.
MAX_ROWS = 100
MAX_ROW_CHARS = 60_000
MAX_PAGE_CHARS = 400_000
#: How often a hub looks for a new message while a member waits for one.
LOOK_SECONDS = 0.3
#: How long one question for the answer may wait, and how long the chat waits in all.
ASK_SECONDS = 15.0
MAX_WAIT_SECONDS = 900.0
RETRY_SECONDS = 3.0

_KEY = re.compile(r"[A-Za-z0-9_-]{8,80}\Z")
_CHANNEL = re.compile(r"[a-z]{2,20}\Z")
_CHAT = re.compile(r"-?[A-Za-z0-9_:@.-]{1,80}\Z")

NOT_DELIVERED = "The hub that answers this chat cannot be reached now, so your message was not delivered. Send it again later."
LOST = "The hub that answers this chat stopped answering before it was done. Ask again to see whether it did."
REFUSED = {
    "room_not_authority": "Another hub holds the room this chat goes to. Its owner has to give this chat to that hub.",
    "room_fenced": "Another hub holds the room this chat goes to. Its owner has to give this chat to that hub.",
    "handed_over": "The room this chat goes to is on its way to another hub. Send your message again in a minute.",
    "holder_unconfirmed": "The room this chat goes to takes no messages now: another hub may have taken it over, and has not answered. "
                          "Its owner can settle that on the Rooms page.",
    "both_hold_it": "Two hubs hold the room this chat goes to. Its owner has to settle that on the Rooms page.",
    "call_budget_exhausted": "This chat has asked the other hub as often as it may within an hour. Try again later.",
    "called_too_often": "This chat has asked the other hub too often within a minute. Send your message again in a minute.",
    "kill_switch_engaged": "Nerva is stopped by its kill switch.",
}
BROKEN = "This chat is answered by another hub, and the link to it no longer works. The owner can renew it on Remote Members."
FAILED = "The hub that answers this chat could not do it."


class _Taken(JsonStore):
    """Messages that were taken from members, by their number, with what became of them."""

    def _serialize(self) -> Any:
        return self.data

    def _deserialize(self, raw: Any) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self.data = {str(member): dict(rows) for member, rows in raw.items() if isinstance(rows, dict)}

    def save(self) -> None:
        with self._lock:
            self._save()


class RoomRelay:
    def __init__(self, orch: Callable[[], Any], peers: Any, *, path: str | Path | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._orch, self._peers, self._clock = orch, peers, clock
        self._taken = _Taken(path if path is not None else data_path("room_relay.json"))
        self._answering: dict[tuple[str, str], asyncio.Task] = {}
        for rows in self._taken.data.values():           # what an earlier hub was answering when it ended
            for row in rows.values():
                if row.get("state") == "working":
                    row.update(state="failed", reason="hub_ended")
        peers.offer("message", "message", self._take)
        peers.offer("message_state", "message", self._state)
        peers.offer("message_stop", "message", self._stop)
        peers.offer("room_said", "read", self._said, often=True)
        peers.on_revoked.append(self._revoked)
        self._turns: dict[tuple[str, str], asyncio.Lock] = {}      # by member and chat: one answer after the other

    # ── the hub that answers ─────────────────────────────────────────────────

    def _rows(self, member: dict) -> dict[str, dict]:
        rows, now = self._taken.data.setdefault(member["id"], {}), self._clock()
        for ident in [key for key, row in rows.items() if now - row.get("at", 0) > KEPT_SECONDS]:
            rows.pop(ident)
        return rows

    @staticmethod
    def _view(row: dict) -> dict:
        return {key: row[key] for key in ("state", "reply", "agent", "reason", "seq", "answer_seq") if key in row}

    def _take(self, member: dict, body: dict) -> dict:
        ident, text, chat = body.get("id"), body.get("text"), body.get("chat")
        if not isinstance(ident, str) or not _KEY.match(ident) or not isinstance(chat, str) or not _KEY.match(chat):
            raise RoomPeerError("bad_message")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
            raise RoomPeerError("bad_text")
        rows = self._rows(member)
        if ident in rows:
            return {"message": self._view(rows[ident])}
        store = getattr(self._orch(), "rooms", None)
        if store is None:
            raise RoomPeerError("rooms_unavailable", 503)
        try:
            store.require_authority(member["room_id"])
        except RoomAuthorityError as exc:
            raise RoomPeerError(exc.reason, 409) from None
        self._peers.admit_message(member, len(text))
        while len(rows) >= MAX_KEPT:
            rows.pop(min(rows, key=lambda key: rows[key].get("at", 0)))
        try:                                             # it stands in the room before anything waits: the order is that of arrival
            said = store.add_message(member["room_id"], "user", text, agent=member["member_id"])
        except RoomAuthorityError as exc:
            raise RoomPeerError(exc.reason, 409) from None
        if said is None:
            raise RoomPeerError("room_gone", 410)
        rows[ident] = {"state": "working", "at": self._clock(), "seq": said["seq"]}
        self._taken.save()
        # Nothing of the request that brought it belongs to the turn: neither its principal nor its limits.
        task = contextvars.Context().run(asyncio.get_running_loop().create_task, self._answer(member, ident, text, chat, said["seq"]))
        self._answering[member["id"], ident] = task
        task.add_done_callback(lambda _task: self._answering.pop((member["id"], ident), None))
        return {"message": self._view(rows[ident])}

    async def _answer(self, member: dict, ident: str, text: str, chat: str, seq: int) -> None:
        orch, room_id, began = self._orch(), member["room_id"], False
        conversation = "peer-" + hashlib.sha256(f"{member['id']}:{chat}".encode()).hexdigest()[:24]
        try:
            async with self._turns.setdefault((member["id"], chat), asyncio.Lock()):
                began = True
                with member_turn(member):
                    said = await room_turns.say(orch, orch.rooms, room_id, text, again=True, answers=seq, session_id=conversation)
            row = ({"state": "failed", "reason": "failed"} if said["reply"] == room_turns.FAILED else
                   {"state": "done", "reply": sanitize_text(said["reply"]), "agent": said["agent"]}) | {"answer_seq": said["seq"]}
        except asyncio.CancelledError:
            row = {"state": "done", "reply": room_turns.STOPPED, "agent": ""}
            if not began:                                # it was waiting for its turn, so nobody has written this yet
                with contextlib.suppress(RoomAuthorityError):
                    orch.rooms.add_message(room_id, "assistant", room_turns.STOPPED, agent="jarvis", answers=seq)
        except RoomAuthorityError as exc:
            row = {"state": "failed", "reason": exc.reason}
        except Exception as exc:  # noqa: BLE001 - said to the person as "it could not", in detail here only
            logger.warning("a message from another hub was not answered (type=%s)", type(exc).__name__)
            row = {"state": "failed", "reason": "failed"}
        if not self._peers.is_active(member["id"]):      # taken back while the answer was written: it stays here
            row = {"state": "failed", "reason": "membership_revoked"}
        rows = self._rows(member)
        rows[ident] = {**row, "seq": seq, "at": rows.get(ident, {}).get("at", self._clock())}
        self._taken.save()
        self._peers.record("roomrelay.answered", f"a message from {member['principal']} in room {room_id}: {row['state']}",
                           room=room_id, membership=member["id"], reason=row.get("reason"))

    async def _state(self, member: dict, body: dict) -> dict:
        ident, wait = body.get("id"), body.get("wait", 0)
        if not isinstance(ident, str) or type(wait) not in (int, float):
            raise RoomPeerError("bad_message")
        if (task := self._answering.get((member["id"], ident))) is not None:
            await asyncio.wait({task}, timeout=max(0.0, min(float(wait), ASK_SECONDS)))
        row = self._rows(member).get(ident)
        if row is None:
            raise RoomPeerError("unknown_message", 404)
        return {"message": self._view(row)}

    def _stop(self, member: dict, body: dict) -> dict:
        task = self._answering.get((member["id"], str(body.get("id"))))
        return {"stopped": bool(task is not None and task.cancel())}

    # ── H658: what a member reads in the room ────────────────────────────────

    async def _said(self, member: dict, body: dict) -> dict:
        """What was said since message ``after``, at once or as soon as there is something within ``wait`` seconds."""
        after, limit, wait = body.get("after", 0), body.get("limit", MAX_ROWS), body.get("wait", 0)
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= MAX_ROWS or type(wait) not in (int, float):
            raise RoomPeerError("bad_cursor")
        store = getattr(self._orch(), "rooms", None)
        if store is None:
            raise RoomPeerError("rooms_unavailable", 503)
        until = time.monotonic() + max(0.0, min(float(wait), ASK_SECONDS))
        while True:
            page = store.said_since(member["room_id"], int(member.get("joined_seq") or 0), after, limit)
            if page is None:
                raise RoomPeerError("room_gone", 410)
            left = until - time.monotonic()
            if page["rows"] or page["last"] < after or left <= 0 or not self._peers.is_active(member["id"]):
                break
            await asyncio.sleep(min(LOOK_SECONDS, left))
        said, prev, size = [], page["prev"], 0
        for row in page["rows"]:
            text = sanitize_text(str(row.get("text") or ""))
            size += min(len(text), MAX_ROW_CHARS)
            if said and size > MAX_PAGE_CHARS:
                break
            said.append({"seq": row["seq"], "prev": prev, "at": row.get("ts"), "from": self._author(member, row),
                         "text": text[:MAX_ROW_CHARS], **({"cut": True} if len(text) > MAX_ROW_CHARS else {}),
                         **({"answers": row["answers"]} if (row.get("answers") or 0) > int(member.get("joined_seq") or 0) else {})})
            prev = row["seq"]
        return {"said": said, "last": page["last"], "missed": page["missed"]}

    @staticmethod
    def _author(member: dict, row: dict) -> dict:
        """Who said it, by the hub's own record. A person at the hub itself has no name in it."""
        name = str(row.get("agent") or "")
        if row.get("role") != "user":
            return {"kind": "agent", "name": name}
        return {"kind": "member", "name": name, "you": name == member["member_id"]} if name else {"kind": "person", "name": ""}

    def _revoked(self, membership_id: str) -> None:
        for (owner, _ident), task in list(self._answering.items()):
            if owner == membership_id:
                task.cancel()

    # ── H658: taking part in a room of another hub ───────────────────────────

    async def say(self, link_id: str, text: str, *, event_id: str) -> dict:
        """Write in the room of the link. ``{"seq", "state"}``; sent again under the same *event_id* it is one message."""
        self._allowed(link_id, "message")
        if not text.strip() or len(text) > MAX_TEXT:
            raise RoomPeerError("bad_text")
        ident = hashlib.sha256(f"room\0{link_id}\0{event_id}".encode()).hexdigest()[:40]
        chat = hashlib.sha256(f"{self._peers.hub()}:room".encode()).hexdigest()[:40]
        answer = await self._peers.ask(link_id, "message", {"id": ident, "text": text, "chat": chat})
        said = _answered(answer).get("message") or {}
        if type(said.get("seq")) is not int:
            raise RoomPeerError(str(said.get("reason") or "bad_answer"), 502)
        return {key: said[key] for key in ("seq", "state", "reason") if key in said}

    async def read(self, link_id: str, *, after: int = 0, wait: float = 0) -> dict:
        """What was said in the room of the link after message *after*. What arrives out of its order, or from a room
        that went back behind *after*, is refused and not shown as if nothing was missing."""
        self._allowed(link_id, "read")
        page = _answered(await self._peers.ask(link_id, "room_said", {"after": after, "limit": MAX_ROWS, "wait": wait}, quiet=True))
        said, last = page.get("said"), page.get("last")
        if not isinstance(said, list) or type(last) is not int:
            raise RoomPeerError("bad_answer", 502)
        if last < after:
            raise RoomPeerError("room_went_back", 409)
        at = None
        for row in said:
            seq, prev = (row.get("seq"), row.get("prev")) if isinstance(row, dict) else (None, None)
            if type(seq) is not int or type(prev) is not int or not prev < seq <= last or seq <= after or (
                    prev > after > 0 and not page.get("missed") if at is None else prev != at):
                raise RoomPeerError("out_of_order", 502)
            at = seq
        return {"said": said, "last": last, "missed": page.get("missed") is True}

    def _allowed(self, link_id: str, permission: str) -> None:
        if permission not in (self._peers.link(link_id).get("permissions") or ()):
            raise RoomPeerError("permission_denied", 403)

    # ── the hub that has the chat ────────────────────────────────────────────

    def give(self, link_id: str, chats: list[dict]) -> dict:
        """Let the hub behind *link_id* answer *chats* (``{"channel", "chat"}``) and no others of this hub's."""
        link, wanted = self._peers.link(link_id), []
        for entry in chats:
            channel, chat = str(entry.get("channel") or "").strip().lower(), str(entry.get("chat") or "").strip()
            if not _CHANNEL.match(channel) or not _CHAT.match(chat):
                raise RoomPeerError("bad_chat")
            if {"channel": channel, "chat": chat} not in wanted:
                wanted.append({"channel": channel, "chat": chat})
        if len(wanted) > MAX_CHATS:
            raise RoomPeerError("too_many_chats")
        if wanted and "message" not in (link.get("permissions") or ()):
            raise RoomPeerError("permission_denied", 403)
        for other in self._peers.links():
            if other["id"] != link_id and any(chat in (other.get("chats") or ()) for chat in wanted):
                raise RoomPeerError("chat_already_given", 409)
        self._peers.note_link(link_id, chats=wanted)
        self._peers.record("roomrelay.given", f"link {link_id} answers {len(wanted)} chats of this hub", link=link_id)
        return self._peers.link(link_id)

    def link_for(self, channel: str, chat: Any) -> dict | None:
        """The link whose hub answers this chat, also when it no longer works."""
        if chat is None or not self._peers.enabled():
            return None
        wanted = {"channel": channel, "chat": str(chat)}
        return next((link for link in self._peers.links() if wanted in (link.get("chats") or ())), None)

    async def answer(self, link: dict, text: str, *, message_id: str, chat: str) -> str:
        """What the other hub answers to *text*, or a sentence that says why there is no answer."""
        if link.get("status") != "active":
            return BROKEN
        if len(text) > MAX_TEXT:
            return f"That message is longer than {MAX_TEXT} characters, the most the hub that answers this chat takes."
        ident = hashlib.sha256(message_id.encode()).hexdigest()[:40]
        where = hashlib.sha256(f"{self._peers.hub()}:{chat}".encode()).hexdigest()[:40]
        try:
            return await self._ask(link["id"], ident, text, where)
        except asyncio.CancelledError:                   # stopped here: so is the answer there
            _LATE.add(late := asyncio.ensure_future(self._quietly(link["id"], ident)))
            late.add_done_callback(_LATE.discard)
            raise
        except RoomPeerError as exc:
            return REFUSED.get(exc.reason, BROKEN if exc.reason.startswith(("link_", "membership_", "room_re")) else FAILED)

    async def _quietly(self, link_id: str, ident: str) -> None:
        with contextlib.suppress(Exception):
            await self._peers.ask(link_id, "message_stop", {"id": ident}, quiet=True)

    async def _ask(self, link_id: str, ident: str, text: str, chat: str) -> str:
        fields = {"id": ident, "text": text, "chat": chat}
        op, until, tries = "message", self._clock() + MAX_WAIT_SECONDS, 0
        while self._clock() < until:
            answer = await self._peers.ask(link_id, op, fields, quiet=op == "message_state")
            reason = answer.get("reason") or answer.get("error")
            if answer.get("ok"):
                tries, said = 0, answer.get("message") or {}
                if said.get("state") == "done":
                    return str(said.get("reply") or "")
                if said.get("state") == "failed":
                    if said.get("reason") == "hub_ended":
                        return LOST
                    raise RoomPeerError(str(said.get("reason")))
                op, fields = "message_state", {"id": ident, "wait": ASK_SECONDS}
            elif reason in ("transport_failed", "response_unverified") and (op == "message_state" or tries < 2):
                tries += 1                               # the same number again, so it cannot be asked twice
                await asyncio.sleep(RETRY_SECONDS)
            elif reason in ("transport_failed", "response_unverified"):
                return NOT_DELIVERED
            else:
                raise RoomPeerError(str(reason))
        return LOST


def _answered(answer: dict) -> dict:
    if not answer.get("ok"):
        status = answer.get("status_code")
        raise RoomPeerError(str(answer.get("reason") or answer.get("error") or "refused"),
                            status if isinstance(status, int) and 400 <= status < 500 else 502)
    return answer


#: Requests that end an answer nobody waits for any more.
_LATE: set[asyncio.Future] = set()

__all__ = ["RoomRelay"]

"""A conversation that goes on at another hub, and comes back (H085).

The hub of the invited side hands one of its conversations over the signed link of ``room_peers`` to the hub that
invited it (permission ``sessions``). There it is a conversation like one restored from a file: its text, with the
credentials masked, and marked as brought from outside. From then on it is written in *there*:

* **One place at a time.** Each hand-over has an epoch, one higher than the last. The hub that gave the conversation
  away refuses a message in it, and the hub that gave it back does too (:meth:`SessionMoves.refusal`, asked before every
  turn). A request with an older epoch is refused, and one that arrives twice changes nothing the second time.
* **It is never half away.** The conversation is closed here before it is sent, and opened again only when the other
  hub refused it, so a lost answer leaves it closed and the same step can be done again.
* **It comes back as a conversation of its own** beside the one that was handed over, which goes to the archive: what was
  said there came from outside and must not pass for this hub's own history.
* **A hub that is gone for good does not keep it.** The owner may go on here alone. When the other hub answers again it is
  told, and what was said there meanwhile arrives as another conversation.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .paths import data_path
from .persistence import JsonStore
from .room_peers import RoomPeerError

logger = logging.getLogger("jarvis.session_moves")

#: One piece of a conversation in either direction; a request stays below ``room_peers.MAX_BODY``.
PART_CHARS = 60_000
MAX_PARTS = 40
MAX_KEPT = 200
_MOVE = re.compile(r"[0-9a-f]{16}\Z")


class _Moves(JsonStore):
    def _serialize(self) -> Any:
        return self.data

    def _deserialize(self, raw: Any) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self.data = {side: {str(key): dict(row) for key, row in (raw.get(side) or {}).items() if isinstance(row, dict)}
                     for side in ("away", "kept")}

    def save(self) -> None:
        with self._lock:
            self._save()


def _parts(raw: str) -> list[str]:
    parts = [raw[at:at + PART_CHARS] for at in range(0, len(raw), PART_CHARS)]
    if len(parts) > MAX_PARTS:
        raise RoomPeerError("conversation_too_large", 413)
    return parts


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class SessionMoves:
    def __init__(self, orch: Callable[[], Any], peers: Any, *, path: str | Path | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self._orch, self._peers, self._clock = orch, peers, clock
        self._moves = _Moves(path if path is not None else data_path("session_moves.json"))
        self._arriving: dict[tuple[str, str], dict[int, str]] = {}
        self._leaving: dict[tuple[str, str], str] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        peers.offer("session_give", "sessions", self._receive)
        peers.offer("session_back", "sessions", self._give_back)
        peers.offer("session_part", "sessions", self._part)

    # ── what every turn asks ─────────────────────────────────────────────────

    def refusal(self, session_id: str | None) -> str:
        """Why nothing may be written in this conversation here, or ""."""
        sid = str(session_id or "")
        row = self._moves.data["away"].get(sid)
        if row is not None and row["state"] in ("sending", "away"):
            return (f"This conversation is at {row['peer']} now. Go on there, or take it back on Remote Members."
                    if row["state"] == "away" else
                    f"This conversation is on its way to {row['peer']}. Hand it over once more on Remote Members, or take it back.")
        if any(kept["session"] == sid and kept["state"] == "given_back" for kept in self._moves.data["kept"].values()):
            return "This conversation went back to the hub it came from. Go on there, or start a new one here."
        return ""

    def status(self) -> list[dict]:
        """Every conversation that is, or was, at another hub, the newest first."""
        rows = [{"session_id": sid, "direction": "given", **{key: row.get(key) for key in (
                    "peer", "link", "state", "epoch", "at", "came_back_as", "owed", "problem")}}
                for sid, row in self._moves.data["away"].items()]
        rows += [{"session_id": row["session"], "direction": "taken", **{key: row.get(key) for key in ("peer", "state", "epoch", "at")}}
                 for row in self._moves.data["kept"].values()]
        return sorted(rows, key=lambda row: row.get("at") or 0, reverse=True)

    # ── the hub it goes to ───────────────────────────────────────────────────

    @staticmethod
    def _which(body: dict) -> tuple[str, int]:
        move, epoch = body.get("move"), body.get("epoch")
        if not isinstance(move, str) or not _MOVE.match(move) or type(epoch) is not int or epoch < 1:
            raise RoomPeerError("bad_move")
        return move, epoch

    async def _receive(self, member: dict, body: dict) -> dict:
        move, epoch = self._which(body)
        key, part, parts, text = (member["id"], move), body.get("part"), body.get("parts"), body.get("text")
        if (type(part) is not int or type(parts) is not int or not 0 <= part < parts <= MAX_PARTS
                or not isinstance(text, str) or len(text) > PART_CHARS):
            raise RoomPeerError("bad_part")
        kept = self._moves.data["kept"].get(f"{member['id']}:{move}")
        if kept is not None:
            if epoch != kept["epoch"] or kept["state"] != "here":
                raise RoomPeerError("stale_epoch", 409)
            return {"session": kept["session"]}                  # the answer to the last part got lost
        held = self._arriving.setdefault(key, {})
        held[part] = text
        while len(self._arriving) > 8:                            # somebody who begins and never ends
            self._arriving.pop(next(iter(self._arriving)))
        if len(held) < parts:
            return {"received": len(held)}
        self._arriving.pop(key)
        raw = "".join(held.get(number, "") for number in range(parts))
        if _digest(raw) != body.get("sha256"):
            raise RoomPeerError("parts_do_not_fit")
        session = await self._store_here(raw, archived=False)
        rows = self._moves.data["kept"]
        while len(rows) >= MAX_KEPT:
            rows.pop(min(rows, key=lambda name: rows[name].get("at") or 0))
        rows[f"{member['id']}:{move}"] = {"session": session, "epoch": epoch, "state": "here", "peer": member["member_id"],
                                          "at": self._clock()}
        self._moves.save()
        self._peers.record("sessionmoves.received", f"a conversation came from {member['principal']}", session=session,
                           membership=member["id"], epoch=epoch)
        return {"session": session}

    async def _give_back(self, member: dict, body: dict) -> dict:
        move, epoch = self._which(body)
        kept = self._moves.data["kept"].get(f"{member['id']}:{move}")
        if kept is None:
            raise RoomPeerError("unknown_move", 404)
        if epoch < kept["epoch"] or (epoch == kept["epoch"] and kept["state"] == "here"):
            raise RoomPeerError("stale_epoch", 409)
        if epoch > kept["epoch"]:
            # Closed first: a turn that is running now ends before the text below is read, and none begins after it.
            kept.update(epoch=epoch, state="given_back", at=self._clock())
            self._moves.save()
            self._peers.record("sessionmoves.given_back", f"a conversation went back to {member['principal']}",
                               session=kept["session"], membership=member["id"], epoch=epoch)
        raw = await self._read(kept["session"])
        self._leaving[member["id"], move] = raw
        while len(self._leaving) > 8:
            self._leaving.pop(next(iter(self._leaving)))
        return {"parts": len(_parts(raw)), "sha256": _digest(raw), "turns": len(json.loads(raw)["turns"])}

    def _part(self, member: dict, body: dict) -> dict:
        move, _epoch = self._which(body)
        raw, part = self._leaving.get((member["id"], move)), body.get("part")
        parts = _parts(raw) if raw is not None else []
        if type(part) is not int or not 0 <= part < len(parts):
            raise RoomPeerError("unknown_part", 404)
        return {"text": parts[part]}

    # ── the hub it belongs to ────────────────────────────────────────────────

    def _lock(self, session_id: str) -> asyncio.Lock:
        return self._locks.setdefault(session_id, asyncio.Lock())

    async def hand_over(self, session_id: str, link_id: str) -> dict:
        """Let the conversation go on at the hub behind *link_id*. The same step again finishes one that broke off."""
        async with self._lock(session_id):
            link = self._peers.link(link_id)
            if "sessions" not in (link.get("permissions") or ()) or link.get("status") != "active":
                raise RoomPeerError("permission_denied", 403)
            row = self._moves.data["away"].get(session_id)
            if row is not None and row["state"] == "away":
                raise RoomPeerError("already_away", 409)
            if row is not None and row["state"] == "sending" and row["link"] != link_id:
                raise RoomPeerError("on_its_way_elsewhere", 409)
            if self.refusal(session_id) and row is None:
                raise RoomPeerError("not_here", 409)
            if row is not None and row.get("owed"):
                raise RoomPeerError("still_owed", 409)            # the last hub has yet to hear that it is over
            raw = await self._read(session_id)                    # refused here: nothing has happened yet
            if row is None or row["state"] != "sending":
                epoch = row["epoch"] + 1 if row else 1
                row = {"move": secrets.token_hex(8), "link": link_id, "epoch": epoch, "peer": self._name(link)}
            row.update(state="sending", at=self._clock(), problem="")
            self._moves.data["away"][session_id] = row
            self._moves.save()                                     # closed here from now on
            raw = await self._read(session_id)                    # with the end of a turn that was still running
            try:
                row["there"] = await self._send(link_id, row, raw)
            except RoomPeerError as exc:
                if exc.reason not in _MAYBE:                       # the other hub said no: it stays here
                    self._moves.data["away"].pop(session_id, None)
                else:
                    row["problem"] = exc.reason
                self._moves.save()
                raise
            row.update(state="away", problem="")
            self._moves.save()
            self._peers.record("sessionmoves.handed_over", f"a conversation went to {row['peer']}", session=session_id,
                               link=link_id, epoch=row["epoch"])
            return self._shown(session_id)

    async def _send(self, link_id: str, row: dict, raw: str) -> str:
        parts, answer = _parts(raw), {}
        for number, text in enumerate(parts):
            answer = await self._ask(link_id, "session_give", move=row["move"], epoch=row["epoch"], part=number,
                                     parts=len(parts), sha256=_digest(raw), text=text)
        return str(answer.get("session") or "")

    async def take_back(self, session_id: str, *, alone: bool = False) -> dict:
        """End the conversation at the other hub and go on here with what was said there. *alone*: that hub does not
        answer; go on from what is here, and fetch what it has when it answers again."""
        async with self._lock(session_id):
            row = self._moves.data["away"].get(session_id)
            if row is None or not (row["state"] in ("sending", "away") or row.get("owed")):
                raise RoomPeerError("not_away", 409)
            again = row.get("owed") or row.get("asked")
            row.update(epoch=row["epoch"] if again else row["epoch"] + 1, asked=True, at=self._clock())
            self._moves.save()                                     # the same epoch again when this breaks off
            try:
                raw = await self._fetch(row)
            except RoomPeerError as exc:
                if exc.reason in _NOT_THERE and (row["state"] == "sending" or exc.reason != "unknown_move"):
                    raw = ""                                       # it never arrived there, or was deleted there
                elif alone and row["state"] != "back":
                    row.update(state="back", owed=True, problem=exc.reason)
                    self._moves.save()
                    self._peers.record("sessionmoves.alone", f"a conversation goes on here without {row['peer']}",
                                       session=session_id, epoch=row["epoch"])
                    return self._shown(session_id)
                else:
                    row["problem"] = exc.reason
                    self._moves.save()
                    raise
            here = await self._store_here(raw, archived=False) if raw else session_id
            was_owed = bool(row.get("owed"))
            row.update(state="back", owed=False, asked=False, problem="", came_back_as=None if here == session_id else here)
            self._moves.save()
            if here != session_id and not was_owed:
                await asyncio.to_thread(self._orch().checkpoints.set_archived, session_id, True, reason="manual")
            self._peers.record("sessionmoves.taken_back", f"a conversation came back from {row['peer']}", session=session_id,
                               came_back_as=here, epoch=row["epoch"])
            return self._shown(session_id)

    async def _fetch(self, row: dict) -> str:
        which = {"move": row["move"], "epoch": row["epoch"]}
        told = await self._ask(row["link"], "session_back", **which)
        raw = "".join([(await self._ask(row["link"], "session_part", **which, part=number))["text"]
                       for number in range(int(told["parts"]))])
        if _digest(raw) != told["sha256"]:
            raise RoomPeerError("parts_do_not_fit")
        return raw

    async def settle(self) -> None:
        """Tell each hub that this one went on without, and fetch what was said there (``RoomFollow.watch`` asks)."""
        for sid in [sid for sid, row in self._moves.data["away"].items() if row.get("owed")]:
            try:
                await self.take_back(sid)
            except RoomPeerError as exc:
                logger.debug("a conversation is still at another hub (%s)", exc.reason)

    # ── helpers ──────────────────────────────────────────────────────────────

    @staticmethod
    def _name(link: dict) -> str:
        return str(link.get("label") or link.get("room_name") or "another hub")[:80]

    def _shown(self, session_id: str) -> dict:
        return next(row for row in self.status() if row["session_id"] == session_id and row["direction"] == "given")

    async def _ask(self, link_id: str, op: str, **fields: Any) -> dict:
        answer = await self._peers.ask(link_id, op, fields, quiet=True)
        if not answer.get("ok"):
            raise RoomPeerError(str(answer.get("reason") or answer.get("error") or "refused"), 502)
        return answer

    async def _read(self, session_id: str) -> str:
        """The conversation as a file for another hub: the newest messages that fit, credentials masked."""
        from .session_continuation import ContinuationRefused
        from .session_transcript import read_transcript

        try:
            try:
                raw = await read_transcript(self._orch(), session_id, transfer=True)
            except ContinuationRefused as exc:
                if exc.reason != "transcript_too_large":
                    raise
                raw = await read_transcript(self._orch(), session_id, transfer=True, page=True)
        except ContinuationRefused as exc:
            raise RoomPeerError(exc.reason, exc.status) from None
        return raw.decode("utf-8")

    async def _store_here(self, raw: str, *, archived: bool) -> str:
        from .foreign_history import ForeignHistoryRefused
        from .session_import import restore_transcript

        checkpoints = self._orch().checkpoints
        try:
            stored = await asyncio.to_thread(restore_transcript, checkpoints, raw, _digest(raw))
        except ForeignHistoryRefused as exc:
            raise RoomPeerError(exc.reason, exc.status) from None
        if stored.get("archived") and not archived:
            await asyncio.to_thread(checkpoints.set_archived, stored["session_id"], False)
        return str(stored["session_id"])


#: No answer, or one nobody can trust: the other hub may have done it all the same.
_MAYBE = frozenset({"transport_failed", "response_unverified"})
#: The other hub has no such conversation.
_NOT_THERE = frozenset({"unknown_move", "session_not_found", "not_found"})

__all__ = ["SessionMoves"]

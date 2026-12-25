"""A copy of a room on another hub, and which of the two holds the room (H245).

Two hubs of one owner are joined by the signed channel of ``room_peers``: the hub that was invited (the
member's) asks, the other answers. With the permission ``follow`` the invited hub keeps a copy of the
room. With ``stand_in`` it may also take the room over (``RoomStore.promote``, an owner's step on that
hub) and then speaks for it: it tells the hub that held the room before, which stops writing in it and
receives what was said since. The way back is the same step on the other hub.

* **One holder.** Every claim has an epoch, one higher than the last. A page, a claim or a hand-over from
  an older epoch is refused wherever it arrives, also when it arrives twice.
* **Nothing said is lost.** A hub that was gone may have entries nobody copied. They are moved into a room
  of their own there (``RoomStore.set_aside``) before the new holder's log is taken. When the two logs have
  no entry in common any more, that is everything it has of the room.
* **A room keeps its newest entries**, about 800 messages. A copy that was away for longer goes on where the
  holder's log now begins; the holder does not have the ones between either.
* **Two holders at the same epoch** (both hubs were promoted from the same copy) are not settled by
  themselves: :meth:`RoomFollow.sync` reports it, and one more promotion decides.
* The approval floor of the room travels with every page and only ever gets stricter (H484).

:meth:`RoomFollow.watch` repeats :meth:`RoomFollow.sync` for each link the owner turned following on for.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from typing import Any

from .autonomy import mode as approval_mode
from .room_peers import RoomPeerError
from .rooms import NOTHING_SHARED, RoomAuthorityError

logger = logging.getLogger("jarvis.room_follow")

EVERY_SECONDS = 30.0
#: The largest page in either direction; a request with its envelope stays below ``room_peers.MAX_BODY``.
PAGE_BYTES = 200_000
PAGE_ENTRIES = 200
#: Pages of one round. A long log is copied over several rounds.
MAX_PAGES = 25
#: What a log says to entries that do not go on from its own.
_PARTED = frozenset({"log_divergence", "sequence_gap"})


async def take_page(orch: Any, store: Any, room_id: str, page: dict, *, catch_up: bool = False) -> dict:
    """Take a page into this hub's copy. The room's approval floor travels with it (H484): it may raise this
    hub's, never lower it, and a page whose floor cannot be kept here is not taken. A page this hub refuses
    leaves the floor alone, so the page is checked first: only one overtaken between the two steps can still raise it."""
    meta = page.get("room_meta") if isinstance(page.get("room_meta"), dict) else {}
    if meta.get("approval_mode") is not None:
        await asyncio.to_thread(store.check_page, room_id, page, catch_up=catch_up)
        floor = approval_mode.read_mode(meta["approval_mode"], where="a replicated room's approval_mode")
        try:
            await asyncio.to_thread(approval_mode.set_room_mode, orch, room_id, floor,
                                    actor="admin", surface="replicate", only_stricter=True)
        except (approval_mode.ModeNotSaved, ValueError) as exc:
            raise RoomAuthorityError("approval_mode_not_kept", 503, str(exc)) from None
    return store.replicate(room_id, page, catch_up=catch_up)


def page_of(orch: Any, store: Any, room_id: str, after_seq: int, *, limit: int = PAGE_ENTRIES,
            most_bytes: int | None = PAGE_BYTES) -> dict | None:
    """The room's log after *after_seq*, with its approval floor, cut to what one message may hold."""
    page = store.export_log_page(room_id, after_seq=after_seq, limit=limit)
    if page is None:
        return None
    page["room_meta"]["approval_mode"] = approval_mode.room_mode(orch, room_id)
    if most_bytes is None:
        return page
    kept, size = [], len(json.dumps({**page, "entries": []}, ensure_ascii=False).encode("utf-8"))
    for entry in page["entries"]:
        size += len(json.dumps(entry, ensure_ascii=False).encode("utf-8")) + 1
        if size > most_bytes:
            if not kept:
                raise RoomPeerError("entry_too_large", 413)
            break
        kept.append(entry)
    return {**page, "entries": kept}


def _refused(exc: RoomAuthorityError) -> RoomPeerError:
    return RoomPeerError(exc.reason, exc.status if exc.status in (400, 403, 409, 413, 503) else 409)


class RoomFollow:
    """This hub's part in both directions: what it answers a member's hub, and the copies it keeps itself."""

    def __init__(self, orch: Callable[[], Any], peers: Any, *, clock: Callable[[], float] = time.time) -> None:
        self._orch, self._peers, self._clock = orch, peers, clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._due = asyncio.Event()
        peers.offer("room_page", "follow", self._give_page)
        peers.offer("room_claimed", "stand_in", self._hear_claim)
        peers.offer("room_push", "stand_in", self._take_push)
        peers.offer("room_set_aside", "stand_in", self._set_aside)

    def _store(self) -> Any:
        store = getattr(self._orch(), "rooms", None)
        if store is None:
            raise RoomPeerError("rooms_unavailable", 503)
        return store

    # ── what a member's hub may ask ──────────────────────────────────────────

    def _state(self, room_id: str) -> dict:
        state = self._store().replica_state(room_id) or {}
        return {key: state.get(key) for key in ("authority_role", "authority_epoch", "authority_host", "last_seq", "last_digest")}

    def _give_page(self, member: dict, body: dict) -> dict:
        after, room_id = body.get("after_seq"), member["room_id"]
        if type(after) is not int or after < 0:
            raise RoomPeerError("bad_after_seq")
        page = page_of(self._orch(), self._store(), room_id, after)
        if page is None:
            raise RoomPeerError("room_gone", 410)
        self._peers.note_member(member["id"], copy={"last_seq": after, "at": self._clock()})
        return {"page": page, "state": self._state(room_id), "claim": self._store().claim(room_id)}

    def _hear_claim(self, member: dict, body: dict) -> dict:
        """The member's hub took the room over. The proof came over its own signed channel, so it is its claim."""
        return self._yield_to(member["room_id"], body.get("claim"), by=member["principal"])

    def _yield_to(self, room_id: str, claim: Any, *, by: str) -> dict:
        store = self._store()
        try:
            given = store.demote(room_id, proof=claim, vouched=True)
        except RoomAuthorityError as exc:
            raise _refused(exc) from None
        if given is None:
            raise RoomPeerError("room_gone", 410)
        aside = None
        with contextlib.suppress(RoomAuthorityError):      # both had gone on: the one that asks finds where they parted
            aside = store.set_aside(room_id)
        self._peers.record("roomfollow.yielded", f"room {room_id} is held by {given['authority_host']} since epoch "
                           f"{given['authority_epoch']}", room=room_id, epoch=given["authority_epoch"], by=by,
                           set_aside=(aside or {}).get("room_id"))
        return {"state": self._state(room_id), "set_aside": aside}

    def _set_aside(self, member: dict, body: dict) -> dict:
        """Move what only this hub has out of the way of the new holder's log, from where the two logs part."""
        seq, digest = body.get("seq"), body.get("digest")
        if type(seq) is not int or seq < 0 or not isinstance(digest, str):
            raise RoomPeerError("bad_seq")
        return {"set_aside": self._part(member["room_id"], seq, digest), "state": self._state(member["room_id"])}

    def _part(self, room_id: str, seq: int, digest: str) -> dict | None:
        try:
            aside = self._store().set_aside(room_id, shared=(seq, digest))
        except RoomAuthorityError as exc:
            raise _refused(exc) from None
        if aside:
            self._peers.record("roomfollow.set_aside", f"room {room_id}: {aside['entries']} entries only this hub had "
                               f"are kept in room {aside['room_id']}", room=room_id, set_aside=aside["room_id"])
        return aside

    async def _take_push(self, member: dict, body: dict) -> dict:
        page, room_id = body.get("page"), member["room_id"]
        if not isinstance(page, dict):
            raise RoomPeerError("bad_page")
        store = self._store()
        # The holder of a room never takes a page for it: only a claim, which says why, makes it let go.
        if (store.replica_state(room_id) or {}).get("authority_role") == "owner":
            raise RoomPeerError("room_is_owner", 409)
        try:
            taken = await take_page(self._orch(), store, room_id, page, catch_up=True)
        except RoomAuthorityError as exc:
            raise _refused(exc) from None
        store.rejoin(room_id)
        return {"applied": taken["applied"], "state": self._state(room_id)}

    # ── the copy this hub keeps ──────────────────────────────────────────────

    def link_of(self, room_id: str) -> dict | None:
        """The followed link whose room this is."""
        return next((link for link in self._peers.links() if link["room_id"] == room_id and link.get("follow")), None)

    def may_stand_in(self, room_id: str) -> bool:
        link = self.link_of(room_id)
        return link is None or "stand_in" in (link.get("permissions") or ())

    async def follow(self, link_id: str, on: bool) -> dict:
        """Keep a copy of the link's room from now on, or stop. The copy that is there stays."""
        link = self._peers.link(link_id)
        if on and "follow" not in (link.get("permissions") or ()):
            raise RoomPeerError("permission_denied", 403)
        if on and any(other["id"] != link_id for other in [self.link_of(link["room_id"])] if other):
            raise RoomPeerError("room_already_followed", 409)
        self._peers.note_link(link_id, follow=bool(on))
        self._peers.record("roomfollow.follow", f"room {link['room_id']}: a copy is {'' if on else 'no longer '}kept",
                           link=link_id)
        return await self.sync(link_id) if on else self._peers.link(link_id)

    async def sync(self, link_id: str) -> dict:
        """One round: copy what is new, or tell the other hub that this one holds the room. The link, with
        ``copy`` saying how it stands. Never raises for what the other hub answers or does not."""
        lock = self._locks.setdefault(link_id, asyncio.Lock())
        async with lock:
            problem, room_id = "", self._peers.link(link_id)["room_id"]
            try:
                await self._settle(link_id, room_id)
            except RoomPeerError as exc:
                problem = exc.reason
            except RoomAuthorityError as exc:
                problem = exc.reason
            store = self._store()
            state = store.replica_state(room_id) or {}
            before = self._peers.link(link_id).get("copy") or {}
            self._peers.note_link(link_id, copy={
                "role": state.get("authority_role"), "epoch": state.get("authority_epoch"), "host": state.get("authority_host"),
                "last_seq": state.get("last_seq", 0), "problem": problem,
                "at": before.get("at") if problem else round(self._clock())})
            return self._peers.link(link_id)

    async def _ask(self, link_id: str, op: str, **fields: Any) -> dict:
        answer = await self._peers.ask(link_id, op, fields, quiet=True)
        if not answer.get("ok"):
            raise RoomPeerError(str(answer.get("reason") or answer.get("error") or "refused"))
        return answer

    async def _settle(self, link_id: str, room_id: str) -> None:
        store = self._store()
        for _ in range(MAX_PAGES):              # each turn of the loop moves the two hubs one step closer
            mine = store.replica_state(room_id)
            holding = mine is not None and mine["authority_role"] == "owner"
            answer = await self._ask(link_id, "room_page", after_seq=mine["last_seq"] if mine else 0)
            theirs, page = answer.get("state") or {}, answer.get("page")
            epoch = theirs.get("authority_epoch")
            if type(epoch) is not int or not isinstance(page, dict):
                raise RoomPeerError("bad_answer")
            if holding and theirs["authority_role"] == "owner" and epoch == mine["authority_epoch"]:
                raise RoomPeerError("both_hold_it" if mine["authority_epoch"] > 1 else "room_is_owner")
            if holding and epoch < mine["authority_epoch"]:            # it does not know yet that this hub took over
                claim = store.claim(room_id)
                if claim is None:
                    raise RoomPeerError("claim_lost")
                theirs = (await self._ask(link_id, "room_claimed", claim=claim))["state"]
            if holding and epoch <= mine["authority_epoch"]:
                try:
                    more = await self._push(link_id, room_id, theirs)
                except RoomPeerError as exc:
                    if exc.reason not in _PARTED or theirs.get("authority_role") != "fenced":
                        raise
                    seq, digest = await self._shared(link_id, room_id)
                    await self._ask(link_id, "room_set_aside", seq=seq, digest=digest)
                    continue
                if more:
                    continue
                return
            if holding:                                                 # it was promoted there: the room goes back
                self._yield_to(room_id, answer.get("claim"), by=f"link {link_id}")
                continue
            if mine is not None and epoch < mine["authority_epoch"]:
                raise RoomPeerError("stale_hub")
            if mine is not None and not page.get("entries") and mine["authority_role"] == "replica" and (
                    epoch, theirs.get("authority_host")) == (mine["authority_epoch"], mine["authority_host"]) and not (
                    self._renamed(store.get(room_id), page)):
                return
            try:
                taken = await take_page(self._orch(), store, room_id, page, catch_up=True)
                if taken["authority_role"] == "fenced" != theirs.get("authority_role") and not page.get("entries") and (
                        taken["last_digest"] != theirs.get("last_digest")):
                    raise RoomAuthorityError("log_divergence")      # nothing new, and yet not the same log
            except RoomAuthorityError as exc:
                if exc.reason not in _PARTED or mine is None or mine["authority_role"] != "fenced":
                    raise
                self._part(room_id, *await self._shared(link_id, room_id))
                continue
            store.rejoin(room_id)
            if not page.get("entries") or taken["last_seq"] >= (theirs.get("last_seq") or 0):
                return
        raise RoomPeerError("more_to_copy")          # the next round goes on from here

    async def _shared(self, link_id: str, room_id: str) -> tuple[int, str]:
        """The last entry both logs have: ``(seq, digest)``, from the start of the shorter memory on, or
        ``NOTHING_SHARED``."""
        here = {entry["seq"]: entry for entry in self._store().export_log_page(room_id, after_seq=0, limit=0)["entries"]}
        after = min(here, default=1) - 1
        shared, met = (after, here[after + 1]["prev_digest"]) if here else NOTHING_SHARED, False
        for _ in range(MAX_PAGES * 4):
            entries = (await self._ask(link_id, "room_page", after_seq=shared[0]))["page"]["entries"]
            if not entries:
                break
            if not met and entries[0]["seq"] > shared[0] + 1:                   # its log begins later than this one
                shared = (entries[0]["seq"] - 1, (here.get(entries[0]["seq"] - 1) or {}).get("digest"))
            if entries[0]["prev_digest"] != shared[1]:
                break
            met = True
            for entry in entries:
                if (here.get(entry["seq"]) or {}).get("digest") != entry["digest"]:
                    return shared
                shared = (entry["seq"], entry["digest"])
        return shared if met else NOTHING_SHARED

    @staticmethod
    def _renamed(room: dict, page: dict) -> bool:
        meta = page.get("room_meta") or {}
        return any(field in meta and meta[field] != room.get(field) for field in ("name", "description", "agents", "default_agent"))

    async def _push(self, link_id: str, room_id: str, theirs: dict) -> bool:
        """Give the other hub's copy the next page of what was said here. True while there is more."""
        page = page_of(self._orch(), self._store(), room_id, int(theirs.get("last_seq") or 0))
        if page is None or (not page["entries"] and theirs.get("authority_role") == "replica"):
            return False
        answer = await self._ask(link_id, "room_push", page=page)
        state = answer.get("state") or {}
        if not page["entries"] and state.get("authority_role") == "fenced" and state.get("last_digest") != page["last_digest"]:
            raise RoomPeerError("log_divergence")                   # nothing to add, and yet not the same log
        return bool(page["entries"]) and state.get("last_seq", 0) < page["last_seq"]

    def soon(self) -> None:
        """Do the next round now: this hub just took a room over, or a link was turned on."""
        self._due.set()

    async def watch(self, every: float = EVERY_SECONDS) -> None:
        while True:
            self._due.clear()
            for link in self._peers.links() if self._peers.enabled() else ():
                if link.get("follow") and link.get("status") == "active":
                    try:
                        await self.sync(link["id"])
                    except Exception:            # noqa: BLE001 - one link must not end the round for the others
                        logger.warning("the copy of a room was not brought up to date", exc_info=True)
            if (moves := getattr(self._orch(), "session_moves", None)) is not None and self._peers.enabled():
                with contextlib.suppress(Exception):
                    await moves.settle()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._due.wait(), every)


__all__ = ["EVERY_SECONDS", "RoomFollow", "page_of", "take_page"]

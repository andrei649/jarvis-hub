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

H475: at no moment do both hubs take messages. With every round goes a promise of the hub that does not hold the
room (``room_lease``), and :meth:`RoomFollow.take_over` is how an owner takes it: the other hub lets go of it when
it can be reached, and else has stopped by itself after a while. Only the owner's word that it is switched off goes
past that wait. One hub at a time may stand in for a holder, so two never claim the same number.

:meth:`RoomFollow.watch` repeats :meth:`RoomFollow.sync` for each link the owner turned following on for.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from collections.abc import Callable
from typing import Any

from .autonomy import mode as approval_mode
from .room_lease import HOLD_SECONDS, MAX_SECONDS, MIN_SECONDS
from .room_peers import RoomPeerError
from .rooms import NOTHING_SHARED, RoomAuthorityError

logger = logging.getLogger("jarvis.room_follow")

EVERY_SECONDS = 30.0
#: The largest page in either direction; a request with its envelope stays below ``room_peers.MAX_BODY``.
PAGE_BYTES = 200_000
PAGE_ENTRIES = 200
#: Pages of one round. A long log is copied over several rounds.
MAX_PAGES = 25
#: How long this hub waits for the next round of a hub it cannot call, when it wants the room back.
HAND_BACK_SECONDS = EVERY_SECONDS + 15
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


def refuse_unless_silent(store: Any, room_id: str) -> None:
    """Raise unless the hub that held the room has stopped writing in it by itself."""
    left = store.lease.wait_left(room_id)
    if left == 0:
        return
    if left is None:
        how = "this hub cannot tell whether the hub that held the room still writes in it"
    else:
        how = ("the hub that holds the room does not answer, and may still write in it. It stops by itself; this hub may take "
               f"the room over in {_long(left)}")
    raise RoomAuthorityError("holder_may_write", detail=f"{how}. If that hub is switched off, say so and take it now")


def _long(seconds: float) -> str:
    minutes = int(seconds // 60) + 1
    return f"{minutes} minutes" if minutes < 120 else f"{round(minutes / 60)} hours"


def _refused(exc: RoomAuthorityError) -> RoomPeerError:
    return RoomPeerError(exc.reason, exc.status if exc.status in (400, 403, 409, 413, 503) else 409)


class RoomFollow:
    """This hub's part in both directions: what it answers a member's hub, and the copies it keeps itself."""

    def __init__(self, orch: Callable[[], Any], peers: Any, *, clock: Callable[[], float] = time.time) -> None:
        self._orch, self._peers, self._clock = orch, peers, clock
        self._locks: dict[str, asyncio.Lock] = {}
        self._due = asyncio.Event()
        self._tickets: dict[str, tuple[str, float]] = {}      # H475, by link: what the next promise has to name, and since when
        self._wanted: dict[str, dict[str, Any]] = {}    # by room: the owner's step here that waits for the other hub
        peers.offer("room_page", "follow", self._give_page)
        peers.offer("room_claimed", "stand_in", self._hear_claim)
        peers.offer("room_push", "stand_in", self._take_push)
        peers.offer("room_set_aside", "stand_in", self._set_aside)
        peers.offer("room_yield", "stand_in", self._let_go)
        peers.offer("room_yielded", "stand_in", self._take_yielded)
        peers.stands_down = self._stood_down
        peers.stand_down = self._stand_down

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
        standing = self._standing(member, body["standing"]) if isinstance(body.get("standing"), dict) else {}
        return {"page": page, "state": self._state(room_id), "claim": self._store().claim(room_id), "standing": standing}

    # ── H475: who may write, as the two hubs tell each other with every round ──

    def _standing(self, member: dict, says: dict) -> dict:
        """What this hub answers to the *says* of the one that stands in for it, or that holds the room now."""
        store, room_id, want = self._store(), member["room_id"], self._wanted.get(member["room_id"])
        first = self._peers.stand_in_of(room_id)
        if "stand_in" not in member["policy"]["permissions"] or first is None or first["id"] != member["id"]:
            return {}
        state = store.replica_state(room_id) or {}
        epoch, holds = state.get("authority_epoch"), state.get("authority_role") == "owner"
        if holds and says.get("holding") == epoch and epoch > 1:
            store.lease.tie(room_id)
        if want is not None and want["epoch"] == epoch:
            return {"wants": want["id"]}
        if holds:
            if says.get("holding") is None:
                store.lease.promised(room_id, member["id"], says.get("promise"), who=member["member_id"])
            return {"ticket": store.lease.ticket(room_id), "held": store.lease.armed(room_id, member["id"]) and store.lease.may_write(room_id)}
        seconds = says.get("seconds")
        if says.get("holding") != epoch or type(seconds) is not int or not MIN_SECONDS <= seconds <= MAX_SECONDS:
            return {}
        store.lease.promise(room_id, seconds)
        if says.get("armed") is True:
            store.lease.confirm(room_id)
        return {"promise": {"ticket": says.get("ticket"), "seconds": seconds}, "who": store.host_id}

    def _let_go(self, member: dict, body: dict) -> dict:
        """The other hub's owner wants the room now. This hub stops writing in it, once that one has all of it."""
        store, room_id = self._store(), member["room_id"]
        first = self._peers.stand_in_of(room_id)
        if first is None or first["id"] != member["id"]:
            raise RoomPeerError("permission_denied", 403)
        if room_id in self._wanted:
            raise RoomPeerError("wanted_there", 409)
        state = store.replica_state(room_id) or {}
        if body.get("epoch") != state.get("authority_epoch"):
            raise RoomPeerError("stale_epoch", 409)
        if state.get("authority_role") != "owner":
            if body.get("holding") is not True:        # a third hub holds it, and has not let go
                return {"yielded": False}
            store.lease.give_up(room_id)
        else:
            if store.lease.owed_to_another(room_id, member["id"]):
                raise RoomPeerError("stand_in_taken", 409)
            # Both under one number: their logs have parted, and one more claim is what settles it.
            if body.get("holding") is not True and body.get("last_digest") != state.get("last_digest"):
                return {"yielded": False}
            store.lease.let_go(room_id)
        self._peers.record("roomfollow.let_go", f"room {room_id}: {member['member_id']} goes on with it", room=room_id,
                           by=member["principal"])
        return {"yielded": True}

    def _take_yielded(self, member: dict, body: dict) -> dict:
        """The other hub has let go of the room, because the owner wants it here."""
        store, room_id = self._store(), member["room_id"]
        want, state = self._wanted.get(room_id), store.replica_state(room_id) or {}
        if want is None or want["taken"].done() or body.get("id") != want["id"] or state.get("authority_epoch") != want["epoch"]:
            return {"taken": False}
        if state.get("authority_role") != "owner":
            if body.get("held") is not True:           # a third hub holds it, and has not let go
                return {"taken": False}
            if body.get("last_digest") != state.get("last_digest"):
                raise RoomPeerError("copy_behind", 409)
        self._wanted.pop(room_id)
        try:
            want["taken"].set_result(want["claim"](alone=True))
        except RoomAuthorityError as exc:
            want["taken"].set_exception(exc)
            return {"taken": False}
        return {"taken": True}

    def _stood_down(self, member: dict) -> None:
        """That hub will not take the room over any more, and says so: this one needs no promise of it."""
        if self._store().lease.released(member["room_id"], member["id"]):
            self._peers.record("roomfollow.stood_down", f"room {member['room_id']}: {member['member_id']} no longer stands in",
                               room=member["room_id"])

    def _stand_down(self, link: dict) -> bool:
        """This hub stops standing in for the room of a link. Whether the other hub is to be told."""
        if "stand_in" not in (link.get("permissions") or ()):
            return False
        store = self._store()
        store.lease.give_up(link["room_id"])
        self._tickets.pop(link["id"], None)
        # A hub that has taken the room over has nothing to give back: the other one, which may not know, would write again.
        return (store.replica_state(link["room_id"]) or {}).get("authority_role") != "owner"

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
        if (want := self._wanted.pop(room_id, None)) is not None and not want["taken"].done():
            want["taken"].set_exception(RoomAuthorityError("stale_epoch", detail="the other hub had taken the room over by then; look again"))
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

    async def follow(self, link_id: str, on: bool, *, wait_seconds: int | None = None) -> dict:
        """Keep a copy of the link's room from now on, or stop. The copy that is there stays. *wait_seconds*: how
        long the hub that holds the room must have been silent before this one may take it over by itself."""
        link = self._peers.link(link_id)
        if on and "follow" not in (link.get("permissions") or ()):
            raise RoomPeerError("permission_denied", 403)
        if on and any(other["id"] != link_id for other in [self.link_of(link["room_id"])] if other):
            raise RoomPeerError("room_already_followed", 409)
        self._peers.note_link(link_id, follow=bool(on), wait_seconds=wait_seconds)
        if not on:
            await self._peers.part(link_id)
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
                if self._tickets.get(link_id) and self._store().lease.wait_left(room_id) is None:
                    await self._page(link_id, room_id)          # the first copy is here: from now on it stands in
            except RoomPeerError as exc:
                problem = exc.reason
            except RoomAuthorityError as exc:
                problem = exc.reason
            store = self._store()
            if problem:
                store.lease.note_wait(room_id)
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

    def _says(self, link: dict, room_id: str) -> dict:
        """What this hub, which can call the other, tells it with a round: its promise, or that it needs one."""
        store = self._store()
        state = store.replica_state(room_id)
        if not link.get("follow") or "stand_in" not in (link.get("permissions") or ()):
            return {}
        if state is None:
            return {"standing": {}}                  # nothing to take over yet
        seconds = link.get("wait_seconds") or HOLD_SECONDS
        if state["authority_role"] == "owner":
            return {"standing": {"holding": state["authority_epoch"], "armed": store.lease.armed(room_id, link["id"]), "seconds": seconds,
                                 "ticket": store.lease.ticket(room_id)}}
        if (known := self._tickets.get(link["id"])) is None:
            return {"standing": {}}
        ticket, since = known
        store.lease.promise(room_id, seconds, since=since)
        return {"standing": {"promise": {"ticket": ticket, "seconds": seconds}}}

    async def _page(self, link_id: str, room_id: str) -> dict:
        """The other hub's log after what is here, and with it the promise that one of the two gives the other."""
        store = self._store()
        for _ in range(2):
            says = self._says(self._peers.link(link_id), room_id)
            mine = store.replica_state(room_id) or {}
            answer = await self._ask(link_id, "room_page", after_seq=mine.get("last_seq", 0), **says)
            heard = answer["standing"] = answer["standing"] if isinstance(answer.get("standing"), dict) else {}
            theirs = answer["state"] if isinstance(answer.get("state"), dict) else {}
            if not says or heard.get("wants"):
                return answer
            if mine.get("authority_role") == "owner":
                store.lease.promised(room_id, link_id, heard.get("promise"), who=heard.get("who"))
                if says["standing"]["armed"] or not store.lease.armed(room_id, link_id):
                    return answer
            else:
                self._tickets.pop(link_id, None)
                if heard.get("ticket"):
                    self._tickets[link_id] = (str(heard["ticket"]), store.lease.asked())
                if heard.get("held") is True and theirs.get("authority_epoch") == mine.get("authority_epoch"):
                    store.lease.confirm(room_id)
                if not mine or heard.get("held") is True or not heard.get("ticket"):
                    return answer
        return answer

    async def _settle(self, link_id: str, room_id: str) -> None:
        store = self._store()
        for _ in range(MAX_PAGES):              # each turn of the loop moves the two hubs one step closer
            mine = store.replica_state(room_id)
            holding = mine is not None and mine["authority_role"] == "owner"
            answer = await self._page(link_id, room_id)
            theirs, page = answer.get("state") or {}, answer.get("page")
            epoch, want = theirs.get("authority_epoch"), answer["standing"].get("wants")
            if type(epoch) is not int or not isinstance(page, dict):
                raise RoomPeerError("bad_answer")
            if want and (store.lease.owed_to_another(room_id, link_id) if holding else theirs.get("authority_role") != "owner"):
                want = None                                            # it is not only for these two hubs to say: a third may write
            if want and mine is not None and epoch == mine["authority_epoch"]:
                # The owner asked for the room over there. This hub writes no more in it from here on.
                (store.lease.let_go if holding else store.lease.give_up)(room_id)
                if not holding or theirs["authority_role"] == "owner":
                    await self._yielded(link_id, room_id, want)
                    continue
            elif holding:
                store.lease.resume(room_id)
            if holding and theirs["authority_role"] == "owner" and epoch == mine["authority_epoch"]:
                if epoch > 1:
                    store.lease.tie(room_id)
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
                if want:
                    await self._yielded(link_id, room_id, want)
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

    async def _yielded(self, link_id: str, room_id: str, want: str) -> None:
        state = self._store().replica_state(room_id) or {}
        await self._ask(link_id, "room_yielded", id=want, last_digest=state.get("last_digest"),
                        held=state.get("authority_role") == "owner")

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

    # ── H475: the owner takes the room over ──────────────────────────────────

    async def take_over(self, room_id: str, claim: Callable[..., dict | None], *, holder_off: bool = False) -> dict | None:
        """Make *claim* (``RoomStore.promote`` with the owner's words) as soon as no other hub writes in the room. It
        lets go when it can be reached; else it has stopped when the promises of this hub are through. *holder_off*:
        the owner says that the other hub is switched off, which nobody here can find out."""
        store = self._store()
        if holder_off:
            return claim(alone=True)
        if store.lease.may_write(room_id):
            return claim()
        link, first = self.link_of(room_id), self._peers.stand_in_of(room_id)
        if store.lease.owed_to_another(room_id, (link or first or {}).get("id", "")):
            pass                                # the hub that can be asked now is not the one that may have taken the room
        elif link is not None:
            async with self._locks.setdefault(link["id"], asyncio.Lock()):       # no round of the watch in between
                if await self._ask_for(link["id"], room_id):
                    return claim(alone=True)
        elif store.lease.wait_left(room_id) != 0 and first is not None:
            taken = await self._wait_for(room_id, claim)
            if taken is not None:
                return taken
        refuse_unless_silent(store, room_id)
        return claim(alone=True)

    async def _ask_for(self, link_id: str, room_id: str) -> bool:
        """Whether the hub behind the link let go of the room, with all of it here."""
        store = self._store()
        epoch = (store.replica_state(room_id) or {}).get("authority_epoch")
        try:
            for _ in range(4):                  # somebody may write there between the last page and the question
                mine = store.replica_state(room_id) or {}
                holds = mine.get("authority_role") == "owner"
                if not holds:
                    await self._settle(link_id, room_id)
                    mine = store.replica_state(room_id) or {}
                if mine.get("authority_epoch") != epoch:
                    raise RoomPeerError("stale_epoch")
                if (await self._ask(link_id, "room_yield", epoch=epoch, holding=holds,
                                    last_digest=mine.get("last_digest"))).get("yielded") is True:
                    return True
        except RoomPeerError as exc:
            if exc.reason == "room_gone":
                return True
            if exc.reason == "stand_in_taken":
                raise RoomAuthorityError(exc.reason, detail=(
                    "a hub that could take this room over before has not heard yet that it may not any more. If it is switched off "
                    "for good, say so on the hub that holds the room: nerva rooms promote <room id> --confirm --holder-off")) from None
            if exc.reason in ("stale_epoch", "wanted_there"):
                raise RoomAuthorityError(exc.reason, detail="the other hub took the room meanwhile, or is about to; look again") from None
        return False

    async def _wait_for(self, room_id: str, claim: Callable[..., dict | None]) -> dict | None:
        """The other hub calls this one at each of its rounds: it hears that the room is wanted here, and lets go."""
        if room_id in self._wanted:
            raise RoomAuthorityError("already_asked", detail="this hub is already asking for the room")
        want = {"id": secrets.token_urlsafe(12), "epoch": (self._store().replica_state(room_id) or {}).get("authority_epoch"),
                "claim": claim, "taken": asyncio.get_running_loop().create_future()}
        self._wanted[room_id] = want
        try:
            return await asyncio.wait_for(want["taken"], HAND_BACK_SECONDS)
        except TimeoutError:
            return None
        finally:
            if self._wanted.get(room_id) is want:
                self._wanted.pop(room_id)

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


__all__ = ["EVERY_SECONDS", "HAND_BACK_SECONDS", "RoomFollow", "page_of", "refuse_unless_silent", "take_page"]

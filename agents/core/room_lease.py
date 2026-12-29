"""Which of two hubs may write in a room now (H475).

A room has one holder, and a hub that stands in for it (``room_follow``) may take it over. When the two cannot
reach each other, neither knows whether the other still runs. So the one that stands in *promises*, at every round,
not to take the room over for a while, and the holder writes only while a promise lasts:

* **The holder** counts from the moment it asked for the promise, which is before the promise was made. No promise
  left, no message: ``holder_unconfirmed``. After a start it has none, so a hub that comes back asks first.
* **The one that stands in** counts from the moment it was asked, which is later. It may take the room over once that is
  through. It knows that the holder keeps to this only after the holder has said so: until then it has no such right.

No clock of one hub is compared with one of the other: only how long something takes is measured, the holder's time
too long rather than too short and the other's too short rather than too long. A promise that arrives late, twice, or
whose answer is lost therefore never makes two writers.

A hub can also let go of the room, so that the other goes on at once. And the owner can say that the other hub is
switched off; that is the one thing no hub can find out for itself, and the only way past the wait.

What must outlive a restart is in the room's own record (``lease``, ``standby``, ``let_go``, ``tied``), each for one
epoch: with the next claim on the room it means nothing any more.
"""
from __future__ import annotations

import math
import secrets
import time
from collections.abc import Callable
from typing import Any

#: How long the hub that stands in promises to wait, unless its owner chose otherwise.
HOLD_SECONDS = 86_400
MIN_SECONDS, MAX_SECONDS = 120, 30 * 86_400


def _clock() -> tuple[float, float]:
    """``(time this computer has been up, time of day)``. The first counts a sleep where the system has such a clock."""
    boot = getattr(time, "CLOCK_BOOTTIME", None)
    return (time.clock_gettime(boot) if boot is not None else time.monotonic()), time.time()


def _wait(seconds: float) -> float:
    """What *seconds* promised to the holder are here: longer, for two clocks that do not run at one speed."""
    return seconds * 1.01 + 5


class RoomLease:
    """The part of a :class:`rooms.RoomStore` that decides whether this hub may write in a room it holds."""

    def __init__(self, store: Any, clock: Callable[[], tuple[float, float]] = _clock) -> None:
        self._store, self.clock, self._began = store, clock, clock()[0]
        self._asked: dict[str, tuple[str, tuple[float, float]]] = {}            # room: the ticket given out last, and when
        self._held: dict[str, tuple[tuple[float, float], float]] = {}           # room: since when the promise counts, and how long
        self._not_before: dict[str, float] = {}                                 # room: when this hub may take it over

    def _room(self, room_id: str) -> dict[str, Any]:
        return self._store._rooms.get(room_id) or {}

    @staticmethod
    def _now(room: dict[str, Any], what: str) -> dict[str, Any] | None:
        """What the room's record says under its present epoch."""
        kept = room.get(what)
        return kept if isinstance(kept, dict) and kept.get("epoch") == room.get("authority_epoch") else None

    # ── the hub that holds the room ──────────────────────────────────────────

    def ticket(self, room_id: str) -> str:
        """A number the next promise has to name. The promise counts from now, which is before it is made."""
        with self._store._lock:
            ticket = secrets.token_urlsafe(12)
            self._asked[room_id] = (ticket, self.clock())
            return ticket

    def promised(self, room_id: str, peer: str, said: Any, *, who: str = "") -> bool:
        """*peer* will not take the room over for a while. From the first such promise on this hub needs one to write."""
        said = said if isinstance(said, dict) else {}
        seconds = said.get("seconds")
        if type(seconds) is not int or not MIN_SECONDS <= seconds <= MAX_SECONDS:
            return False
        with self._store._lock:
            room, (ticket, since) = self._room(room_id), self._asked.get(room_id, ("", (0.0, 0.0)))
            lease = self._now(room, "lease")
            if room.get("authority_role") != "owner" or not ticket or said.get("ticket") != ticket or (
                    lease and lease["peer"] != peer):
                return False
            del self._asked[room_id]
            self._held[room_id] = (since, float(seconds))
            let_go = room.pop("let_go", None)          # the ticket is younger than that: the other hub did not take the room
            if lease is None or let_go is not None:
                room["lease"] = {"epoch": room["authority_epoch"], "peer": peer, "who": _plain(who)}
                self._store._save()
            return True

    def armed(self, room_id: str, peer: str = "") -> bool:
        """Whether this hub keeps to the promises of the other: of *peer*, when that one is named."""
        with self._store._lock:
            lease = self._now(self._room(room_id), "lease")
            return lease is not None and peer in ("", lease["peer"])

    def owed_to_another(self, room_id: str, peer: str) -> bool:
        """Whether a hub other than *peer* may still take the room over by itself. Letting go for *peer* would then make
        two that write: this one writes no more, and that one has not heard of it."""
        with self._store._lock:
            lease = self._now(self._room(room_id), "lease")
            return lease is not None and lease["peer"] != peer

    def _left(self, room_id: str) -> float:
        held = self._held.get(room_id)
        if held is None:
            return 0.0
        (up, day), seconds = held
        now_up, now_day = self.clock()
        return seconds - max(now_up - up, now_day - day)        # a clock that stood still while the computer slept is overruled

    def _why_not(self, room: dict[str, Any]) -> tuple[str, str] | None:
        epoch = room.get("authority_epoch")
        if room.get("tied") == epoch:
            return "both_hold_it", "another hub took this room over as well. Promote it once more on the hub that should go on"
        if room.get("let_go") == epoch:
            return "handed_over", "this hub let go of the room for another one, which goes on with it as soon as it can"
        lease = self._now(room, "lease")
        if lease is not None and self._left(room["id"]) <= 0:
            who = lease.get("who") or "The hub that stands in for this one"
            return "holder_unconfirmed", (
                f"{who} may have taken this room over: this hub has not heard from it for too long, or was started again since. "
                "It goes on by itself once that hub answers. If that hub is switched off for good, promote the room here and say so")
        return None

    def require(self, room: dict[str, Any]) -> None:
        """Raise unless this hub, which holds the room, may write in it at this moment."""
        if why := self._why_not(room):
            from .rooms import RoomAuthorityError

            raise RoomAuthorityError(why[0], status=409, detail=why[1])

    def may_write(self, room_id: str) -> bool:
        with self._store._lock:
            room = self._room(room_id)
            return room.get("authority_role") == "owner" and self._why_not(room) is None

    def released(self, room_id: str, peer: str) -> bool:
        """*peer* does not stand in for this hub any more, so nothing it promised is needed."""
        with self._store._lock:
            room = self._room(room_id)
            if (self._now(room, "lease") or {}).get("peer") != peer:
                return False
            self._forget(room)
            self._store._save()
            return True

    def _forget(self, room: dict[str, Any]) -> None:
        room.pop("lease", None)
        self._held.pop(room["id"], None)
        self._asked.pop(room["id"], None)

    def claimed(self, room: dict[str, Any], *, was_owner: bool, alone: bool) -> None:
        """This hub just took a new number for the room. The promises to a hub that held it already go on under the new
        one, unless the owner said the other hub is off, or that hub let go. The caller saves."""
        lease = room.get("lease")
        if was_owner and not alone and lease and lease.get("epoch") == room["authority_epoch"] - 1:
            lease["epoch"] = room["authority_epoch"]
        else:
            self._forget(room)
        for what in ("standby", "let_go", "tied"):
            room.pop(what, None)
        self._not_before.pop(room["id"], None)

    def let_go(self, room_id: str) -> None:
        """Write no more in the room, so that the other hub can go on with it."""
        with self._store._lock:
            self._asked.pop(room_id, None)
            self._mark(room_id, "let_go")

    def resume(self, room_id: str) -> None:
        """The other hub did not want it after all, and said so."""
        with self._store._lock:
            if self._room(room_id).pop("let_go", None) is not None:
                self._store._save()

    def tie(self, room_id: str) -> None:
        """Another hub holds the room under the same number: neither writes until the owner decides."""
        self._mark(room_id, "tied")

    def _mark(self, room_id: str, what: str) -> None:
        with self._store._lock:
            room = self._room(room_id)
            if room and room.get(what) != room["authority_epoch"]:
                room[what] = room["authority_epoch"]
                self._store._save()

    # ── the hub that stands in ───────────────────────────────────────────────

    def asked(self) -> float:
        """The moment to remember with a ticket of the other hub, for the promise that names it."""
        return self.clock()[0]

    def promise(self, room_id: str, seconds: int, *, since: float | None = None) -> None:
        """Not to take the room over for *seconds*, from the moment the ticket arrived (*since*) or from now. A promise
        that is sent again names the same ticket, and is no longer than the first. Kept before the other hub hears of it."""
        with self._store._lock:
            room, wait = self._room(room_id), _wait(seconds)
            if not room:
                return
            until = (self.asked() if since is None else since) + wait
            self._not_before[room_id] = max(self._not_before.get(room_id, 0.0), until, self._from_record(room))
            left = self._not_before[room_id] - self.asked()
            if (standby := room.get("standby")) and standby["wait"] < left:
                standby["wait"] = math.ceil(left)
                self._store._save()

    def _from_record(self, room: dict[str, Any]) -> float:
        """After a restart: the wait goes on where it was last noted, and is not shortened by the time in between."""
        standby = room.get("standby")
        return self._began + float(standby["wait"]) if standby and room["id"] not in self._not_before else 0.0

    def confirm(self, room_id: str) -> None:
        """The holder said that it writes only while a promise of this hub lasts."""
        with self._store._lock:
            room = self._room(room_id)
            if room and room.get("authority_role") != "owner" and self._now(room, "standby") is None and room_id in self._not_before:
                room["standby"] = {"epoch": room["authority_epoch"], "wait": math.ceil(self._not_before[room_id] - self.asked())}
                self._store._save()

    def give_up(self, room_id: str) -> None:
        """Stand in no more: from now on only the owner's word lets this hub take the room over."""
        with self._store._lock:
            if self._room(room_id).pop("standby", None) is not None:
                self._store._save()

    def wait_left(self, room_id: str) -> float | None:
        """Seconds until the holder has stopped by itself; None when this hub cannot tell."""
        with self._store._lock:
            room = self._room(room_id)
            if self._now(room, "standby") is None:
                return None
            self._not_before.setdefault(room_id, self._from_record(room))
            return max(0.0, self._not_before[room_id] - self.clock()[0])

    def note_wait(self, room_id: str) -> None:
        """The holder did not answer: keep how long is left, so that a restart does not begin the wait anew."""
        with self._store._lock:
            left, room = self.wait_left(room_id), self._room(room_id)
            if left is None:
                return
            before = float(room["standby"]["wait"])
            if left < before and (left == 0 or before - left >= 300 or left < before / 2):
                room["standby"]["wait"] = left
                self._store._save()

    # ── for the owner ────────────────────────────────────────────────────────

    def view(self, room: dict[str, Any]) -> dict[str, Any]:
        """``writable`` here and now, and what stands in the way or how long until this hub may take the room over."""
        if room.get("authority_role") == "owner":
            why = self._why_not(room)
            lease = self._now(room, "lease")
            return {"writable": why is None, "why": why[1] if why else "",
                    **({"stands_in": lease.get("who") or "", "seconds": max(0, int(self._left(room["id"])))} if lease else {})}
        left = self.wait_left(room["id"])
        return {"writable": False, "why": "", **({"may_take_in": int(left)} if left is not None else {})}


def _plain(text: Any) -> str:
    """A name another hub gave itself."""
    return "".join(ch for ch in str(text or "") if ch.isprintable())[:80]


__all__ = ["HOLD_SECONDS", "MAX_SECONDS", "MIN_SECONDS", "RoomLease"]

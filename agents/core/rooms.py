"""
rooms.py — H10.20 Chat Channels / Rooms + H657 Surviving-Host Failover & Fencing.

Themed chat rooms (per project/context). Each room carries its own context
(injected into every turn) and a roster of agents; inside a room you can
``@mention`` a specific agent to route the turn to it. Routing goes through the
full orchestrator pipeline (tools, RAG, filters) — same as the main chat.

H657 adds monotonic authority epochs, hash-chained verbatim room log pages,
idempotent replica ingestion (refusing sequence gaps, epoch regressions, and
log divergence), explicit-confirm replica promotion at ``epoch + 1`` with an
``authority_claimed`` lineage event, and cryptographic fencing demotion when a
dead owner host comes back after a newer epoch has been claimed.

H245 is how a copy is kept and handed on between two hubs (``room_follow``). A claim is kept with the
room (:meth:`RoomStore.claim`), what a returning host had said and nobody had copied is set aside in
a room of its own (:meth:`RoomStore.set_aside`), and a fenced room whose log holds the claim again is
an ordinary copy (:meth:`RoomStore.rejoin`).

D18 adds the tool calls a turn completed (:meth:`RoomStore.add_tool_result`): one bounded
entry each, in the same log, so replicas carry them too. ``room_tool_log`` decides what an
entry may say. They are never part of what the next agent is sent (:meth:`context_for`).

H656 adds a discussion between the room's agents that the hub leads by itself (``room_discussion``). Each step of
it is an entry of the same log, and what it is now is read from there (``room_discussion_state``). A turn is taken
by one holder: only that one writes its answer, and nobody does once the discussion has ended.

H475: a hub that holds a room which another may take over writes in it only while that one has promised not to
(``room_lease``); :meth:`RoomStore._require_authority` is where every write passes.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import socket
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Optional

from agents.core.env_config import env_plain, env_str
from agents.core.paths import data_path, profile_name
from agents.core.secret_refs import reference_in_env

from . import room_discussion_state as talk
from .config import ROOM_HISTORY_CAP as _HISTORY_CAP  # Q4: centralized limit
from .persistence import JsonStore
from .room_lease import RoomLease

DEFAULT_PATH = data_path("rooms.json")
_MENTION = re.compile(r"@([A-Za-z0-9_\-]+)")
_EVENT_LOG_CAP = max(int(_HISTORY_CAP) * 4, 500)
_GENESIS_DIGEST = "genesis"
NOTHING_SHARED = (0, _GENESIS_DIGEST)      # the cursor of an empty log
_HOST_ID_CHARS = 80
_TOOL_KIND = "tool_result"
_LATEST = 1e12            # seconds; a time in a page beyond this is none
_TOOL_LOG_CAP = 2000
_TOOL_FIELD_CHARS = {"child": 80, "tool": 80, "outcome": 80, "summary": 400}


class RoomAuthorityError(Exception):
    """Raised when a room write, replication, promotion, or demotion violates authority."""

    def __init__(self, reason: str, status: int = 409, detail: str = "") -> None:
        super().__init__(detail or reason)
        self.reason = reason
        self.status = status
        self.detail = detail or reason


def _default_host_id() -> str:
    """The name this hub owns rooms under: ``JARVIS_HOST_ID`` as it stands, else the machine,
    with ``/<profile>`` for a named profile. Two profiles on one computer are two owners, so
    the profile is never what the length limit cuts."""
    named = env_str("JARVIS_HOST_ID").strip()
    if named:
        return named[:_HOST_ID_CHARS]
    machine = env_str("JARVIS_DEVICE_ID").strip()
    if not machine:
        try:
            machine = socket.gethostname().strip()
        except OSError:
            machine = ""
    profile = profile_name()
    suffix = f"/{profile}" if profile else ""
    return (machine or "local-hub")[:_HOST_ID_CHARS - len(suffix)] + suffix


def _compute_event_digest(room_id: str, entry: dict[str, Any]) -> str:
    canonical = {
        "room_id": room_id,
        "seq": int(entry["seq"]),
        "epoch": int(entry["epoch"]),
        "host": str(entry.get("host", "")),
        "kind": str(entry.get("kind", "")),
        "role": str(entry.get("role", "")),
        "agent": str(entry.get("agent", "")),
        "text": str(entry.get("text", "")),
        "prev_digest": str(entry.get("prev_digest", _GENESIS_DIGEST)),
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _plain_json(value: Any) -> bool:
    """Whether *value* can be kept and hashed as it stands: finite numbers, and text that has a UTF-8 form."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        return False
    return True


def _read_page(
    room_id: str, page: Any
) -> tuple[int, str, dict[str, Any], tuple[int, str], list[dict[str, Any]]]:
    """``(epoch, holder, room_meta, (base_seq, base_digest), entries)`` of a replication page. Which claim a
    page stands under is what decides whether it may be taken, so a page that does not say it, or not as a
    number, is no page."""

    def wrong(detail: str) -> RoomAuthorityError:
        return RoomAuthorityError("invalid_page", status=400, detail=detail)

    if not isinstance(page, dict):
        raise wrong("page must be an object")
    page_room = str(page.get("room_id") or room_id).strip()
    if page_room != room_id:
        raise RoomAuthorityError(
            "room_mismatch",
            status=400,
            detail=f"page room_id {page_room!r} does not match target {room_id!r}",
        )
    epoch, host = page.get("authority_epoch"), page.get("authority_host")
    if type(epoch) is not int or epoch < 1:
        raise wrong("the page must state its authority_epoch, a whole number from 1 on")
    if not isinstance(host, str) or not host.strip():
        raise wrong("the page must name its authority_host, the hub that held the room")
    base = page.get("base_seq", 0)
    if type(base) is not int or base < 0 or not isinstance(page.get("base_digest", _GENESIS_DIGEST), str):
        raise wrong("base_seq and base_digest must say after which entry the log begins")
    entries = page.get("entries")
    if entries is None:
        entries = []
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise wrong("entries must be a list of objects")
    meta = page.get("room_meta") if isinstance(page.get("room_meta"), dict) else {}
    if any(not isinstance(meta.get(field) or "", str) for field in ("name", "description", "default_agent")):
        raise wrong("the name, description and default_agent of the room must be text")
    agents = meta.get("agents") or []
    if not isinstance(agents, list) or not all(isinstance(agent, str) for agent in agents):
        raise wrong("the agents of the room must be a list of names")
    for moment in (meta.get("created_at"), *(entry.get("ts") for entry in entries)):
        if type(moment or 0) not in (int, float) or abs(moment or 0) > _LATEST:
            raise wrong("created_at and ts must be points in time")
    if not _plain_json(page):
        raise wrong("the page holds a number or text that cannot be stored")
    return epoch, host.strip(), meta, (base, page.get("base_digest", _GENESIS_DIGEST)), entries


def _tool_row(entry: dict[str, Any]) -> dict[str, Any]:
    """The history row of a tool entry. Its fields travel as JSON in the entry's ``text``, so
    the digest covers them and a hub that does not know the kind still verifies the log. A
    page from another hub may hold anything there: it is cut, never trusted to be whole."""
    try:
        said = json.loads(entry["text"])
    except (ValueError, RecursionError):
        said = {}
    said = said if isinstance(said, dict) else {}
    child, tool, outcome, summary = (
        str(said.get(field) or "")[:limit] for field, limit in _TOOL_FIELD_CHARS.items())
    return {"role": "tool", "agent": entry["agent"], "child": child, "tool": tool, "outcome": outcome,
            "text": summary, "ts": entry["ts"], "seq": entry["seq"], "epoch": entry["epoch"]}


def _sign_fencing_payload(secret: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(secret.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()


class RoomStore(JsonStore):
    def __init__(
        self,
        path: str | Path = DEFAULT_PATH,
        *,
        host_id: str = "",
        signing_secret: Optional[str] = None,
        lease_clock: Optional[Callable[[], tuple[float, float]]] = None,
    ) -> None:
        self.host_id = (host_id or _default_host_id()).strip() or "local-hub"
        self._given_secret = signing_secret if signing_secret is not None else env_plain("JARVIS_ROOM_FENCING_SECRET")
        self.lease = RoomLease(self, *([lease_clock] if lease_clock else []))
        super().__init__(path)
        self._lock = threading.RLock()          # the lease is asked from inside the store's own steps

    @property
    def _signing_secret(self) -> str:
        """The key of the fencing proofs; one kept in the hub's store (H272) is read there."""
        if not self._given_secret and reference_in_env("JARVIS_ROOM_FENCING_SECRET"):
            return env_str("JARVIS_ROOM_FENCING_SECRET")
        return self._given_secret

    def _serialize(self):
        return self._rooms

    def _deserialize(self, raw) -> None:
        self._rooms = raw if isinstance(raw, dict) else {}
        for room_id, room in list(self._rooms.items()):
            if isinstance(room, dict):
                self._ensure_authority_fields(room_id, room)

    def _ensure_authority_fields(self, room_id: str, room: dict[str, Any]) -> None:
        room.setdefault("id", room_id)
        room.setdefault("name", "room")
        room.setdefault("description", "")
        room.setdefault("agents", [])
        room.setdefault("default_agent", "jarvis")
        room.setdefault("history", [])
        room.setdefault("created_at", time.time())
        room.setdefault("authority_epoch", 1)
        room.setdefault("authority_role", "owner")
        room.setdefault("authority_host", self.host_id)
        room.setdefault("fenced_by", None)
        room.setdefault("base_seq", 0)
        room.setdefault("base_digest", _GENESIS_DIGEST)
        if "event_log" not in room or not isinstance(room["event_log"], list):
            # Backfill hash-chained log from legacy history if present.
            log: list[dict[str, Any]] = []
            prev = _GENESIS_DIGEST
            epoch = int(room.get("authority_epoch", 1))
            host = str(room.get("authority_host") or self.host_id)
            for idx, msg in enumerate(room.get("history", []), start=1):
                entry = {
                    "seq": idx,
                    "epoch": epoch,
                    "host": host,
                    "kind": "message",
                    "role": str(msg.get("role", "user")),
                    "agent": str(msg.get("agent", "")),
                    "text": str(msg.get("text", "")),
                    "ts": float(msg.get("ts", room["created_at"])),
                    "prev_digest": prev,
                }
                entry["digest"] = _compute_event_digest(room_id, entry)
                prev = entry["digest"]
                log.append(entry)
            room["event_log"] = log
        if "discussion" not in room:
            room["discussion"] = talk.replay(room["event_log"])
        if "lineage" not in room or not isinstance(room["lineage"], list):
            room["lineage"] = [
                {
                    "event": "room_created",
                    "epoch": int(room.get("authority_epoch", 1)),
                    "host": str(room.get("authority_host") or self.host_id),
                    "seq": 0,
                    "ts": float(room["created_at"]),
                }
            ]

    @staticmethod
    def _tail_cursor(room: dict[str, Any]) -> tuple[int, str]:
        log = room.get("event_log") or []
        if log:
            last = log[-1]
            return int(last["seq"]), str(last["digest"])
        return int(room.get("base_seq", 0)), str(room.get("base_digest", _GENESIS_DIGEST))

    def _append_log_entry(
        self,
        room: dict[str, Any],
        *,
        kind: str,
        role: str = "system",
        agent: str = "",
        text: str = "",
        epoch: Optional[int] = None,
        host: Optional[str] = None,
        ts: Optional[float] = None,
    ) -> dict[str, Any]:
        last_seq, last_digest = self._tail_cursor(room)
        now = float(ts if ts is not None else time.time())
        entry: dict[str, Any] = {
            "seq": last_seq + 1,
            "epoch": int(epoch if epoch is not None else room["authority_epoch"]),
            "host": str(host if host is not None else room["authority_host"]),
            "kind": kind,
            "role": role,
            "agent": agent,
            "text": text,
            "ts": now,
            "prev_digest": last_digest,
        }
        entry["digest"] = _compute_event_digest(str(room["id"]), entry)
        room["event_log"].append(entry)
        self._trim(room)
        return dict(entry)

    @staticmethod
    def _trim(room: dict[str, Any]) -> None:
        """What is said and what tools did are counted apart, so a turn with many tool calls
        does not push the conversation out. The log is a chain: only its start can go."""
        said = tools = 0
        kept = []
        for row in reversed(room["history"]):
            if row.get("role") == "tool":
                tools += 1
                keep = tools <= _HISTORY_CAP
            else:
                said += 1
                keep = said <= _HISTORY_CAP
            if keep:
                kept.append(row)
        room["history"] = kept[::-1]
        log = room["event_log"]
        tools = sum(entry["kind"] == _TOOL_KIND for entry in log)
        said, overflow = len(log) - tools, 0
        while said > _EVENT_LOG_CAP or tools > _TOOL_LOG_CAP:
            if log[overflow]["kind"] == _TOOL_KIND:
                tools -= 1
            else:
                said -= 1
            overflow += 1
        if overflow:
            room["base_seq"] = int(log[overflow - 1]["seq"])
            room["base_digest"] = str(log[overflow - 1]["digest"])
            room["event_log"] = log[overflow:]

    # ── CRUD ─────────────────────────────────────────────────────────────────

    def create(
        self,
        name: str,
        description: str = "",
        agents: Optional[list] = None,
        default_agent: str = "jarvis",
        *,
        room_id: Optional[str] = None,
        made_by: str = "",
    ) -> dict:
        rid = (room_id or uuid.uuid4().hex[:12]).strip()
        now = time.time()
        room: dict[str, Any] = {
            "id": rid,
            "name": name or "room",
            "description": description or "",
            "agents": list(agents or []),
            "default_agent": default_agent or "jarvis",
            "history": [],
            "created_at": now,
            "authority_epoch": 1,
            "authority_role": "owner",
            "authority_host": self.host_id,
            "fenced_by": None,
            "base_seq": 0,
            "base_digest": _GENESIS_DIGEST,
            "event_log": [],
            "lineage": [
                {
                    "event": "room_created",
                    "epoch": 1,
                    "host": self.host_id,
                    "seq": 0,
                    "ts": now,
                }
            ],
            **({"made_by": made_by} if made_by else {}),      # H435: a guest's room, else the owner's
        }
        with self._lock:
            self._rooms[rid] = room
            self._save()
            return self._public(room)

    def get(self, room_id: str) -> Optional[dict]:
        with self._lock:
            room = self._rooms.get(room_id)
            return self._public(room) if room else None

    def list(self) -> list[dict]:
        with self._lock:
            rooms = [self._public(r) for r in self._rooms.values()]
        rooms.sort(key=lambda r: r["created_at"], reverse=True)
        return rooms

    def delete(self, room_id: str) -> bool:
        with self._lock:
            if room_id in self._rooms:
                del self._rooms[room_id]
                self._save()
                return True
            return False

    @classmethod
    def _public(cls, room: dict[str, Any]) -> dict[str, Any]:
        last_seq, _ = cls._tail_cursor(room)
        out = {
            k: v
            for k, v in room.items()
            if k not in {"history", "event_log", "base_seq", "base_digest", "claim", "discussion", "lease", "standby", "let_go", "tied"}
        }
        out["last_seq"] = last_seq
        out["discussion"] = talk.view(room.get("discussion"))
        return out

    # ── messages ─────────────────────────────────────────────────────────────

    def _require_authority(self, room_id: str, room: dict[str, Any]) -> None:
        self._ensure_authority_fields(room_id, room)
        auth_role = room.get("authority_role", "owner")
        if auth_role == "fenced":
            fenced = room.get("fenced_by") or {}
            raise RoomAuthorityError(
                "room_fenced",
                status=409,
                detail=(
                    f"room {room_id} is fenced by epoch {fenced.get('epoch')} "
                    f"({fenced.get('host', 'remote-host')})"
                ),
            )
        if auth_role != "owner":
            raise RoomAuthorityError(
                "room_not_authority",
                status=409,
                detail=f"room {room_id} has role={auth_role}; promote replica before writing",
            )
        self.lease.require(room)

    def require_authority(self, room_id: str) -> None:
        """Raise when another hub holds the room, so nothing may be written in it here."""
        with self._lock:
            if (room := self._rooms.get(room_id)) is not None:
                self._require_authority(room_id, room)

    def _say(self, room: dict[str, Any], role: str, text: str, agent: str, answers: Optional[int] = None) -> dict:
        now = time.time()
        entry = self._append_log_entry(
            room,
            kind="message",
            role=role,
            agent=agent,
            text=text,
            ts=now,
        )
        msg = {
            "role": role,
            "agent": agent,
            "text": text,
            "ts": now,
            "seq": entry["seq"],
            "epoch": entry["epoch"],
            **({"answers": answers} if answers else {}),        # H658: for this hub's readers; the log's digests do not know it
        }
        room["history"].append(msg)
        self._trim(room)
        return dict(msg)

    def add_message(self, room_id: str, role: str, text: str, agent: str = "", *, answers: Optional[int] = None) -> Optional[dict]:
        """*answers*: the number of the message this one is the answer to."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            self._require_authority(room_id, room)
            msg = self._say(room, role, text, agent, answers)
            self._save()
            return msg

    def add_tool_result(self, room_id: str, *, agent: str, child: str, tool: str, outcome: str,
                        summary: str, held: Optional[tuple[str, str]] = None) -> Optional[dict]:
        """Record one tool call an agent, or the child it started, completed in this room.
        The caller has already taken credentials and arguments out of *summary*. *held*: the discussion and the
        holder of its turn; a turn that is over writes nothing more."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None or (held is not None and not self._holds(room, *held)):
                return None
            self._require_authority(room_id, room)
            said = {"child": child, "tool": tool, "outcome": outcome, "summary": summary}
            entry = self._append_log_entry(
                room, kind=_TOOL_KIND, role="tool", agent=agent,
                text=json.dumps(said, sort_keys=True, ensure_ascii=False))
            row = _tool_row(entry)
            room["history"].append(row)
            self._trim(room)
            self._save()
            return dict(row)

    def history(self, room_id: str, limit: int = 50) -> list[dict]:
        """The last *limit* messages with the tool calls between them, which do not count."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return []
            rows = room["history"]
            said = [at for at, row in enumerate(rows) if row.get("role") != "tool"]
            return list(rows if len(said) <= limit else rows[said[-max(1, limit)]:])

    def said_since(self, room_id: str, since: int, after: int, limit: int) -> Optional[dict[str, Any]]:
        """H658: what was said in the room after message *after*, for a reader who came in when *since* was the newest:
        ``{"rows", "prev", "last", "missed"}``. *prev* is the message before the first row, *last* the newest there is,
        and *missed* says that some between may be gone, because a room keeps its newest messages. Tool calls and the
        steps of a discussion are not among them."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            kept = [row for row in room["history"] if row.get("role") in ("user", "assistant")]
            seen = [row for row in kept if int(row.get("seq") or 0) > since]
            fresh = [row for row in seen if int(row["seq"]) > after]
            before = [int(row["seq"]) for row in seen if int(row["seq"]) <= after]
            missed = len(kept) >= _HISTORY_CAP and int(kept[0].get("seq") or 0) > max(after, since) + 1
            return {"rows": [dict(row) for row in fresh[:limit]], "prev": before[-1] if before else since,
                    "last": int(seen[-1]["seq"]) if seen else since, "missed": missed}

    # ── H656 a discussion between the agents ─────────────────────────────────

    def _note(self, room: dict[str, Any], what: str, agent: str = "", **said: Any) -> dict[str, Any]:
        entry = self._append_log_entry(
            room, kind=talk.KIND, agent=agent,
            text=json.dumps({"what": what, **said}, sort_keys=True, ensure_ascii=False))
        room["discussion"] = talk.fold(room.get("discussion"), entry)
        return room["discussion"]

    @staticmethod
    def _running(room: Optional[dict[str, Any]], ident: str) -> bool:
        state = (room or {}).get("discussion")
        return bool(state and state["running"] and state["id"] == ident)

    @classmethod
    def _holds(cls, room: Optional[dict[str, Any]], ident: str, holder: str) -> bool:
        """Under the claim on the room it was started under: a newer one, also of this host, ends its turns."""
        return (cls._running(room, ident) and (room["discussion"]["open"] or {}).get("holder") == holder
                and room["discussion"]["epoch"] == int(room["authority_epoch"]))

    def holds_turn(self, room_id: str, ident: str, holder: str) -> bool:
        with self._lock:
            return self._holds(self._rooms.get(room_id), ident, holder)

    def discussions_running(self) -> list[tuple[str, str]]:
        """``(room, discussion)`` of each that runs in a room this host may write in now."""
        with self._lock:
            return [(rid, room["discussion"]["id"]) for rid, room in self._rooms.items()
                    if self.lease.may_write(rid) and (room.get("discussion") or {}).get("running")]

    def discussion(self, room_id: str, ident: str = "") -> Optional[dict[str, Any]]:
        """The room's discussion as a page shows it; None when it is not (or no longer) the one *ident* names."""
        with self._lock:
            state = (self._rooms.get(room_id) or {}).get("discussion")
            return talk.view(state) if state and ident in ("", state["id"]) else None

    def discussion_asked(self, room_id: str, request: str, topic: str) -> Optional[dict[str, Any]]:
        """The discussion a client already started with this *request* id, so that sending it again starts no other."""
        with self._lock:
            return self._asked(self._rooms.get(room_id), request, topic)

    @staticmethod
    def _asked(room: Optional[dict[str, Any]], request: str, topic: str) -> Optional[dict[str, Any]]:
        state = talk.replay(room["event_log"], request=request) if room and request else None
        if state is not None and state["topic"] != topic:
            raise RoomAuthorityError("request_reused", detail="this client_event_id started a discussion of another topic")
        return talk.view(state)

    def start_discussion(self, room_id: str, *, topic: str, agents: list[str], max_turns: int, max_seconds: int,
                         by: str, request: str = "") -> Optional[tuple[dict[str, Any], bool]]:
        """``(discussion, whether it is new)``. The topic is kept as the owner's message."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            if asked := self._asked(room, request, topic):
                return asked, False
            self._require_authority(room_id, room)
            if (room.get("discussion") or {}).get("running"):
                raise RoomAuthorityError("discussion_running", detail="the agents of this room are in a discussion; stop it first")
            self._say(room, "user", topic, "")
            state = self._note(room, "started", id=uuid.uuid4().hex[:12], topic=topic, agents=agents,
                               max_turns=max_turns, max_seconds=max_seconds, by=by, request=request)
            self._save()
            return talk.view(state), True

    def adopt_discussion(self, room_id: str, ident: str, alive: set[str]) -> bool:
        """Whether a driver may go on with it. A turn whose holder is not among the *alive* was cut off: it is
        noted as such and not run again."""
        with self._lock:
            room = self._rooms.get(room_id)
            if not self._running(room, ident):
                return False
            held = room["discussion"]["open"]
            if held is None:
                return True
            if held.get("holder") in alive:
                return False
            self._require_authority(room_id, room)
            self._note(room, talk.INTERRUPTED, held["agent"], id=ident, turn=held["turn"])
            self._save()
            return True

    def next_turn(self, room_id: str, ident: str, *, now: float) -> talk.Speak | talk.End | None:
        """What :meth:`take_turn` would do as things stand; nothing is taken."""
        with self._lock:
            room = self._rooms.get(room_id)
            if not self._running(room, ident):
                return None
            return talk.next_step(room["discussion"], epoch=int(room["authority_epoch"]), now=now)

    def take_turn(self, room_id: str, ident: str, holder: str, *, now: float) -> Optional[talk.Speak]:
        """Take the next turn for *holder*, or end the discussion when there is none. One step under the lock, so
        two drivers never take the same turn."""
        with self._lock:
            room = self._rooms.get(room_id)
            if not self._running(room, ident):
                return None
            self._require_authority(room_id, room)
            step = talk.next_step(room["discussion"], epoch=int(room["authority_epoch"]), now=now)
            if step is None:
                return None
            if isinstance(step, talk.End):
                self._note(room, "ended", id=ident, reason=step.reason)
            else:
                self._note(room, "turn", step.agent, id=ident, turn=step.turn)["open"]["holder"] = holder
            self._save()
            return step if isinstance(step, talk.Speak) else None

    def settle_turn(self, room_id: str, ident: str, holder: str, outcome: str, *, text: str = "", detail: str = "") -> bool:
        """Write how the turn of *holder* came out, with what the agent said. False, and nothing is written, when
        the turn is no longer that holder's."""
        with self._lock:
            room = self._rooms.get(room_id)
            if not self._holds(room, ident, holder):
                return False
            self._require_authority(room_id, room)
            held = room["discussion"]["open"]
            if outcome == talk.SPOKE:
                self._say(room, "assistant", text, held["agent"])
            self._note(room, outcome, held["agent"], id=ident, turn=held["turn"], **({"detail": detail} if detail else {}))
            self._save()
            return True

    def end_discussion(self, room_id: str, ident: str = "", *, reason: str, detail: str = "", by: str = "") -> bool:
        """End the running discussion (*ident*: only that one). From then on no turn of it writes in the room."""
        with self._lock:
            room = self._rooms.get(room_id)
            running = (room or {}).get("discussion") or {}
            if not self._running(room, ident or running.get("id", "")):
                return False
            self._require_authority(room_id, room)
            self._note(room, "ended", id=running["id"], reason=reason, detail=detail, by=by)
            self._save()
            return True

    # ── H657 replication, promotion & fencing ────────────────────────────────

    def export_log_page(
        self,
        room_id: str,
        *,
        after_seq: int = 0,
        limit: int = 100,
    ) -> Optional[dict[str, Any]]:
        """Export a bounded verbatim page of hash-chained room log entries; *limit* 0 is the whole log."""
        bounded_after = max(0, int(after_seq))
        bounded_limit = max(1, min(int(limit), 500)) if limit else None
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            self._ensure_authority_fields(room_id, room)
            entries = [
                dict(e)
                for e in room["event_log"]
                if int(e["seq"]) > bounded_after
            ][:bounded_limit]
            last_seq, last_digest = self._tail_cursor(room)
            return {
                "room_id": room_id,
                "room_meta": {
                    "name": room["name"],
                    "description": room["description"],
                    "agents": list(room["agents"]),
                    "default_agent": room["default_agent"],
                    "created_at": room["created_at"],
                },
                "authority_epoch": int(room["authority_epoch"]),
                "authority_host": str(room["authority_host"]),
                "authority_role": str(room["authority_role"]),
                "base_seq": int(room["base_seq"]),            # the last entry the log no longer holds
                "base_digest": str(room["base_digest"]),
                "after_seq": bounded_after,
                "entries": entries,
                "last_seq": last_seq,
                "last_digest": last_digest,
            }

    def replica_state(self, room_id: str) -> Optional[dict[str, Any]]:
        """Inspect authority epoch, role, cursor, fencing state, and lineage for a room."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            self._ensure_authority_fields(room_id, room)
            last_seq, last_digest = self._tail_cursor(room)
            return {
                "room_id": room_id,
                "name": room["name"],
                "local_host": self.host_id,
                "authority_role": str(room["authority_role"]),
                "authority_epoch": int(room["authority_epoch"]),
                "authority_host": str(room["authority_host"]),
                "last_seq": last_seq,
                "last_digest": last_digest,
                "history_count": len(room["history"]),
                "event_count": len(room["event_log"]),
                "fenced_by": dict(room["fenced_by"]) if isinstance(room.get("fenced_by"), dict) else None,
                "lineage": [dict(item) for item in room.get("lineage", [])],
                "standing": self.lease.view(room),
            }

    def check_page(self, room_id: str, page: dict[str, Any], *, catch_up: bool = False) -> None:
        """Raise what :meth:`replicate` would raise for *page* as things stand, and change nothing."""
        asked = _read_page(room_id, page)
        with self._lock:
            self._plan_page(room_id, *asked, catch_up=catch_up)

    def _plan_page(
        self, room_id: str, page_epoch: int, page_host: str, meta: dict[str, Any], base: tuple[int, str],
        raw_entries: list[dict[str, Any]], *, catch_up: bool,
    ) -> tuple[dict[str, Any], bool, bool, list[dict[str, Any]], int]:
        """``(room, whether it is new here, whether its log begins anew, entries to add, entries already here)``, or a refusal.

        A page is the word of whoever held the room at its epoch. It never moves the room off this hub
        unless its epoch is newer, and at the copy's own epoch only the holder the copy knows is heard. A new
        copy begins where the holder's log does (*base*). One that is there goes on from there only with
        *catch_up*, and only when the holder no longer has what it misses."""
        room = self._rooms.get(room_id)
        created_replica = False
        if room is None:
            room = {
                "id": room_id,
                "name": str(meta.get("name") or room_id)[:120],
                "description": str(meta.get("description") or ""),
                "agents": list(meta.get("agents") or []),
                "default_agent": str(meta.get("default_agent") or "jarvis"),
                "history": [],
                "created_at": float(meta.get("created_at") or time.time()),
                "authority_epoch": page_epoch,
                "authority_role": "replica",
                "authority_host": page_host,
                "fenced_by": None,
                "base_seq": base[0],
                "base_digest": base[1],
                "event_log": [],
                "lineage": [
                    {
                        "event": "replica_initialized",
                        "epoch": page_epoch,
                        "host": page_host,
                        "seq": 0,
                        "ts": time.time(),
                    }
                ],
            }
            created_replica = True
        else:
            self._ensure_authority_fields(room_id, room)

        current_epoch = int(room["authority_epoch"])
        if page_epoch < current_epoch:
            raise RoomAuthorityError(
                "epoch_regression",
                status=409,
                detail=f"page epoch {page_epoch} regresses below local epoch {current_epoch}",
            )
        if room["authority_role"] == "owner" and page_epoch == current_epoch:
            raise RoomAuthorityError(
                "room_is_owner",
                status=409,
                detail=(
                    f"room {room_id} is owned locally at epoch {current_epoch}; "
                    "cannot overwrite owner log without a higher epoch"
                ),
            )
        if page_epoch == current_epoch and page_host != room["authority_host"]:
            raise RoomAuthorityError(
                "both_hold_it",
                status=409,
                detail=(
                    f"the page says {page_host} holds the room at epoch {page_epoch}, and by this copy "
                    f"{room['authority_host']} does; one more promotion decides"
                ),
            )

        by_seq: dict[int, dict[str, Any]] = {int(e["seq"]): e for e in room["event_log"]}
        last_seq, last_digest = self._tail_cursor(room)
        # Entries never go back behind the last one here. The room's own epoch may be ahead of its log: a
        # copy that hears of a claim, or starts late, still takes what was said before that claim.
        highest_seen_epoch = int(room["event_log"][-1]["epoch"]) if room["event_log"] else 0
        staged: list[dict[str, Any]] = []
        skipped = 0
        anew = catch_up and base[0] > last_seq and self._holds_nothing_else(room)
        if anew:
            by_seq, (last_seq, last_digest) = {}, base

        for raw in raw_entries:
            try:
                seq = int(raw["seq"])
                entry_epoch = int(raw["epoch"])
            except (KeyError, TypeError, ValueError) as exc:
                raise RoomAuthorityError(
                    "invalid_page", status=400, detail="entry missing integer seq/epoch"
                ) from exc
            if seq < 1:
                raise RoomAuthorityError("sequence_gap", status=409, detail="seq must be >= 1")
            if entry_epoch < highest_seen_epoch and seq > last_seq:
                raise RoomAuthorityError(
                    "epoch_regression",
                    status=409,
                    detail=f"entry seq={seq} epoch={entry_epoch} < current epoch={highest_seen_epoch}",
                )
            if entry_epoch > page_epoch:
                raise RoomAuthorityError(
                    "invalid_page",
                    status=400,
                    detail=f"entry seq={seq} epoch={entry_epoch} is newer than the page's own epoch {page_epoch}",
                )
            expected_digest = _compute_event_digest(room_id, raw)
            provided_digest = str(raw.get("digest") or "")
            if not provided_digest or not hmac.compare_digest(expected_digest, provided_digest):
                raise RoomAuthorityError(
                    "log_divergence",
                    status=409,
                    detail=f"entry seq={seq} failed digest verification",
                )

            if seq <= last_seq:
                existing = by_seq.get(seq)
                if existing is not None and not hmac.compare_digest(
                    str(existing["digest"]), provided_digest
                ):
                    raise RoomAuthorityError(
                        "log_divergence",
                        status=409,
                        detail=f"digest mismatch at already-replicated seq={seq}",
                    )
                skipped += 1
                continue

            if seq != last_seq + 1:
                raise RoomAuthorityError(
                    "sequence_gap",
                    status=409,
                    detail=f"expected seq={last_seq + 1}, received seq={seq}",
                )
            if str(raw.get("prev_digest") or "") != last_digest:
                raise RoomAuthorityError(
                    "log_divergence",
                    status=409,
                    detail=f"prev_digest mismatch at seq={seq}",
                )

            clean_entry = {
                "seq": seq,
                "epoch": entry_epoch,
                "host": str(raw.get("host") or page_host),
                "kind": str(raw.get("kind") or "message"),
                "role": str(raw.get("role") or "user"),
                "agent": str(raw.get("agent") or ""),
                "text": str(raw.get("text") or ""),
                "ts": float(raw.get("ts") or time.time()),
                "prev_digest": last_digest,
                "digest": provided_digest,
            }
            staged.append(clean_entry)
            by_seq[seq] = clean_entry
            last_seq = seq
            last_digest = provided_digest
            highest_seen_epoch = max(highest_seen_epoch, entry_epoch)
        return room, created_replica, anew, staged, skipped

    @staticmethod
    def _holds_nothing_else(room: dict[str, Any]) -> bool:
        """A copy, or a fenced room whose own later entries were set aside: all of its log is the holder's too."""
        if room["authority_role"] == "replica" or not room["event_log"]:
            return room["authority_role"] != "owner"
        fence, (seq, digest) = room.get("fenced_by") or {}, RoomStore._tail_cursor(room)
        return room["authority_role"] == "fenced" and (seq + 1, digest) == (fence.get("seq"), fence.get("prev_digest"))

    def replicate(self, room_id: str, page: dict[str, Any], *, catch_up: bool = False) -> dict[str, Any]:
        """Ingest a verbatim room log page onto a standby replica (idempotent, gap/epoch-safe). With *catch_up*
        a copy that missed more than the holder's log still has begins its own log anew where that one does,
        as it would have trimmed it itself; without it that is a ``sequence_gap``."""
        page_epoch, page_host, meta, base, raw_entries = _read_page(room_id, page)
        with self._lock:
            room, created_replica, anew, staged, skipped = self._plan_page(
                room_id, page_epoch, page_host, meta, base, raw_entries, catch_up=catch_up)
            current_epoch = int(room["authority_epoch"])
            # Commit atomically now that the entire page validated cleanly.
            if created_replica:
                self._rooms[room_id] = room
            if anew and staged:
                room["event_log"], (room["base_seq"], room["base_digest"]) = [], base
                room["discussion"] = None
                room["authority_role"], room["fenced_by"] = "replica", None
            for entry in staged:
                room["event_log"].append(entry)
                room["discussion"] = talk.fold(room.get("discussion"), entry)
                if entry["kind"] == "message":
                    room["history"].append(
                        {
                            "role": entry["role"],
                            "agent": entry["agent"],
                            "text": entry["text"],
                            "ts": entry["ts"],
                            "seq": entry["seq"],
                            "epoch": entry["epoch"],
                        }
                    )
                elif entry["kind"] == _TOOL_KIND:
                    room["history"].append(_tool_row(entry))
                elif entry["kind"] == "authority_claimed":
                    room["lineage"].append(
                        {
                            "event": "authority_claimed",
                            "epoch": entry["epoch"],
                            "host": entry["host"],
                            "seq": entry["seq"],
                            "digest": entry["digest"],
                            "reason": entry["text"],
                            "ts": entry["ts"],
                        }
                    )
            self._trim(room)

            last_seq, last_digest = self._tail_cursor(room)
            target_epoch = max(current_epoch, page_epoch)
            if target_epoch > current_epoch and room["authority_role"] == "owner":
                # A returning host ingesting a newer-epoch page transitions out of owner.
                room["authority_role"] = "fenced"
                room["fenced_by"] = {
                    "host": page_host,
                    "epoch": target_epoch,
                    "at": time.time(),
                    "proof_digest": last_digest,
                }
            elif room["authority_role"] != "fenced":
                room["authority_role"] = "replica"
            for field in ("name", "description", "agents", "default_agent"):      # H245: a room can be renamed
                if isinstance(meta.get(field), type(room[field])):
                    room[field] = meta[field][:120] if field == "name" else meta[field]
            room["authority_epoch"] = target_epoch
            room["authority_host"] = page_host
            self._save()
            return {
                "ok": True,
                "room_id": room_id,
                "created_replica": created_replica,
                "applied": len(staged),
                "skipped_duplicates": skipped,
                "authority_role": room["authority_role"],
                "authority_epoch": room["authority_epoch"],
                "authority_host": room["authority_host"],
                "last_seq": last_seq,
                "last_digest": last_digest,
            }

    def promote(
        self,
        room_id: str,
        *,
        confirm: bool = False,
        new_host: Optional[str] = None,
        reason: str = "",
        expected_epoch: Optional[int] = None,
        alone: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Promote this surviving host to room authority at ``epoch + 1`` (explicit confirm). With
        *expected_epoch* the claim is refused when the room has moved on since it was looked at. Whether the
        other hub has stopped is not asked here: ``RoomFollow.take_over`` settles that first. *alone*: no other hub
        may take the room over now, so nothing it promised is needed."""
        if not confirm:
            raise RoomAuthorityError(
                "confirm_required",
                status=409,
                detail="explicit confirm=True is required to promote a room replica",
            )
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            self._ensure_authority_fields(room_id, room)
            prev_epoch = int(room["authority_epoch"])
            prev_host = str(room["authority_host"])
            if expected_epoch is not None and expected_epoch != prev_epoch:
                raise RoomAuthorityError(
                    "stale_epoch",
                    status=409,
                    detail=f"the room is at epoch {prev_epoch} ({prev_host}) by now, not {expected_epoch}; look again",
                )
            new_epoch = prev_epoch + 1
            claimed_by = (new_host or self.host_id).strip() or self.host_id
            was_owner = room["authority_role"] == "owner"
            now = time.time()
            claim_reason = (reason or f"promoted from epoch {prev_epoch} ({prev_host})").strip()[:300]

            room["authority_epoch"] = new_epoch
            room["authority_role"] = "owner"
            room["authority_host"] = claimed_by
            room["fenced_by"] = None

            lineage_entry = self._append_log_entry(
                room,
                kind="authority_claimed",
                role="system",
                agent="",
                text=claim_reason,
                epoch=new_epoch,
                host=claimed_by,
                ts=now,
            )
            lineage_record = {
                "event": "authority_claimed",
                "epoch": new_epoch,
                "prev_epoch": prev_epoch,
                "host": claimed_by,
                "prev_host": prev_host,
                "seq": lineage_entry["seq"],
                "digest": lineage_entry["digest"],
                "reason": claim_reason,
                "ts": now,
            }
            room["lineage"].append(lineage_record)

            proof_payload = {
                "room_id": room_id,
                "epoch": new_epoch,
                "prev_epoch": prev_epoch,
                "claimed_by": claimed_by,
                "seq": lineage_entry["seq"],
                "digest": lineage_entry["digest"],
                "ts": now,
            }
            fencing_proof: dict[str, Any] = {
                **proof_payload,
                "lineage_event": lineage_entry,
            }
            if self._signing_secret:
                fencing_proof["signature"] = _sign_fencing_payload(
                    self._signing_secret, proof_payload
                )

            room["claim"] = fencing_proof
            self.lease.claimed(room, was_owner=was_owner, alone=alone)
            self._save()
            return {
                "ok": True,
                "room_id": room_id,
                "authority_role": "owner",
                "authority_epoch": new_epoch,
                "prev_epoch": prev_epoch,
                "authority_host": claimed_by,
                "lineage_event": lineage_record,
                "fencing_proof": fencing_proof,
            }

    def claim(self, room_id: str) -> Optional[dict[str, Any]]:
        """The proof of this host's own claim on the room, for the host it took it over from."""
        with self._lock:
            room = self._rooms.get(room_id) or {}
            proof = room.get("claim")
            current = (isinstance(proof, dict) and room.get("authority_role") == "owner"
                       and proof.get("epoch") == room.get("authority_epoch"))
            return dict(proof) if current else None

    def demote(self, room_id: str, *, proof: dict[str, Any], vouched: bool = False) -> Optional[dict[str, Any]]:
        """Fence and demote this host upon cryptographic/lineage proof of a newer epoch. *vouched*: the proof
        came over the signed channel of a hub that may claim this room, so it needs no shared secret."""
        if not isinstance(proof, dict) or not _plain_json(proof):
            raise RoomAuthorityError("invalid_proof", status=400, detail="proof must be an object of plain values")
        if str(proof.get("room_id") or "") != room_id:
            raise RoomAuthorityError(
                "invalid_proof",
                status=400,
                detail="proof room_id does not match target room",
            )
        lineage_event = proof.get("lineage_event")
        if not isinstance(lineage_event, dict) or lineage_event.get("kind") != "authority_claimed":
            raise RoomAuthorityError(
                "invalid_proof",
                status=400,
                detail="proof must carry an authority_claimed lineage_event",
            )
        try:
            proof_epoch = int(proof["epoch"])
            event_epoch = int(lineage_event["epoch"])
            event_seq = int(lineage_event["seq"])
            prev_epoch = int(proof.get("prev_epoch", 0))
            claimed_at = float(proof.get("ts", lineage_event.get("ts", 0.0)))
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RoomAuthorityError(
                "invalid_proof", status=400, detail="proof missing a numeric epoch/seq/prev_epoch/ts"
            ) from exc

        claimed_by = str(proof.get("claimed_by") or lineage_event.get("host") or "").strip()
        if not claimed_by or proof_epoch != event_epoch or str(lineage_event.get("host") or "") != claimed_by:
            raise RoomAuthorityError(
                "invalid_proof",
                status=400,
                detail="proof epoch/claimed_by does not match lineage_event",
            )

        expected_digest = _compute_event_digest(room_id, lineage_event)
        provided_digest = str(lineage_event.get("digest") or "")
        if (
            not provided_digest
            or not hmac.compare_digest(expected_digest, provided_digest)
            or not hmac.compare_digest(str(proof.get("digest") or ""), provided_digest)
        ):
            raise RoomAuthorityError(
                "invalid_proof",
                status=400,
                detail="lineage_event digest verification failed",
            )

        if self._signing_secret and not vouched:
            sig = str(proof.get("signature") or "")
            proof_payload = {
                "room_id": room_id,
                "epoch": proof_epoch,
                "prev_epoch": prev_epoch,
                "claimed_by": claimed_by,
                "seq": event_seq,
                "digest": provided_digest,
                "ts": claimed_at,
            }
            expected_sig = _sign_fencing_payload(self._signing_secret, proof_payload)
            if not sig or not hmac.compare_digest(expected_sig, sig):
                raise RoomAuthorityError(
                    "invalid_proof",
                    status=403,
                    detail="fencing proof HMAC signature invalid",
                )

        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            self._ensure_authority_fields(room_id, room)
            current_epoch = int(room["authority_epoch"])
            if proof_epoch <= current_epoch:
                raise RoomAuthorityError(
                    "not_newer_epoch",
                    status=409,
                    detail=f"proof epoch {proof_epoch} is not newer than local epoch {current_epoch}",
                )
            now = time.time()
            prev_role = str(room["authority_role"])
            room["authority_role"] = "fenced"
            room["authority_epoch"] = proof_epoch
            room["authority_host"] = claimed_by
            room["fenced_by"] = {
                "host": claimed_by,
                "epoch": proof_epoch,
                "seq": event_seq,
                "prev_digest": str(lineage_event.get("prev_digest") or ""),
                "proof_digest": provided_digest,
                "at": now,
            }
            room["lineage"].append(
                {
                    "event": "fenced_demoted",
                    "epoch": proof_epoch,
                    "prev_epoch": current_epoch,
                    "prev_role": prev_role,
                    "fenced_by_host": claimed_by,
                    "proof_digest": provided_digest,
                    "ts": now,
                }
            )
            self._save()
            return {
                "ok": True,
                "room_id": room_id,
                "authority_role": "fenced",
                "authority_epoch": proof_epoch,
                "prev_epoch": current_epoch,
                "authority_host": claimed_by,
                "fenced_by": dict(room["fenced_by"]),
            }

    def set_aside(self, room_id: str, *, shared: Optional[tuple[int, str]] = None) -> Optional[dict[str, Any]]:
        """What this fenced host wrote after the last entry the new holder had, moved into a room of its own.

        The new holder went on from the entry its claim is chained to. Whatever stands after that here is
        in no other hub, and in the way of the entries that follow the claim. ``None`` when there is nothing.
        When both hosts had gone on, the claim is chained to an entry only the other has: *shared* then names
        the last one both have, ``(seq, digest)``. That is :data:`NOTHING_SHARED` when the two logs have no entry
        in common any more: then all that is here goes there, and the copy starts from nothing."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None or room.get("authority_role") != "fenced":
                return None
            fence = room.get("fenced_by") or {}
            at, chained = int(fence.get("seq") or 0), str(fence.get("prev_digest") or "")
            if shared is not None:
                at, chained = shared[0] + 1, shared[1]
            log = room["event_log"]
            tail = [entry for entry in log if int(entry["seq"]) >= at]
            if not at or not tail or str(tail[0]["digest"]) == str(fence.get("proof_digest") or ""):
                return None
            before = [entry for entry in log if int(entry["seq"]) < at]
            anew = shared == NOTHING_SHARED
            last = str(before[-1]["digest"]) if before else str(NOTHING_SHARED[1] if anew else room["base_digest"])
            if not chained or not hmac.compare_digest(last, chained):
                raise RoomAuthorityError("log_divergence", status=409,
                                         detail=f"this hub's log is not the one the claim at seq {at} went on from")
            words = {"message", _TOOL_KIND}
            aside, placed = None, {}
            if any(entry["kind"] in words for entry in tail):
                now, host = time.time(), str(fence.get("host") or "another hub")
                rid = uuid.uuid4().hex[:12]
                aside = {
                    "id": rid, "name": f"{room['name']} (only here)"[:120],
                    "description": f"What this hub {'' if anew else 'alone '}had of the room “{room['name']}” when {host} took it over",
                    "agents": list(room["agents"]), "default_agent": room["default_agent"], "history": [],
                    "created_at": now, "authority_epoch": 1, "authority_role": "owner", "authority_host": self.host_id,
                    "fenced_by": None, "base_seq": 0, "base_digest": _GENESIS_DIGEST, "event_log": [],
                    "lineage": [{"event": "set_aside", "epoch": 1, "host": self.host_id, "seq": 0, "ts": now, "from": room_id}],
                }
                self._rooms[rid] = aside
                for entry in tail:
                    if entry["kind"] in words:
                        placed[int(entry["seq"])] = self._append_log_entry(
                            aside, kind=entry["kind"], role=entry["role"], agent=entry["agent"],
                            text=entry["text"], ts=entry["ts"])["seq"]
                aside["history"] = [{**row, "epoch": 1, "seq": placed[int(row["seq"])]} for row in room["history"]
                                    if int(row.get("seq") or 0) in placed]
            room["event_log"] = before
            room["discussion"] = talk.replay(before)
            if anew:
                room["base_seq"], room["base_digest"] = NOTHING_SHARED
            room["history"] = [row for row in room["history"] if int(row.get("seq") or 0) < at]
            self._save()
            return {"room_id": aside["id"], "name": aside["name"], "entries": len(placed)} if aside else None

    def rejoin(self, room_id: str) -> bool:
        """A fenced room whose log holds the claim that fenced it is an ordinary copy again."""
        with self._lock:
            room = self._rooms.get(room_id)
            fence = (room or {}).get("fenced_by") or {}
            if room is None or room.get("authority_role") != "fenced" or not any(
                    int(entry["seq"]) == int(fence.get("seq") or 0) and entry["digest"] == fence.get("proof_digest")
                    for entry in room["event_log"]):
                return False
            room["authority_role"], room["fenced_by"] = "replica", None
            self._save()
            return True

    def rename(self, room_id: str, *, name: str, description: Optional[str] = None) -> Optional[dict[str, Any]]:
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            self._require_authority(room_id, room)
            room["name"] = name
            if description is not None:
                room["description"] = description
            self._save()
            return self._public(room)

    # ── routing helpers ──────────────────────────────────────────────────────

    @staticmethod
    def parse_mentions(text: str) -> list[str]:
        """Extract @mentioned agent names in order, de-duplicated."""
        seen, out = set(), []
        for m in _MENTION.findall(text or ""):
            low = m.lower()
            if low not in seen:
                seen.add(low)
                out.append(low)
        return out

    def route(self, room_id: str, text: str) -> Optional[str]:
        """Pick the target agent for a turn: first @mention in the room roster,
        else the room's default agent."""
        with self._lock:
            room = self._rooms.get(room_id)
            if room is None:
                return None
            roster = {a.lower() for a in room["agents"]}
            for name in self.parse_mentions(text):
                if not roster or name in roster:
                    return name
            return room["default_agent"]

    def context_for(self, room_id: str) -> str:
        room = self.get(room_id)
        if not room or not room["description"].strip():
            return ""
        return f"[Room: {room['name']}]\n{room['description']}\n\n"

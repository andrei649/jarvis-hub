import asyncio
import json
import logging
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Optional
from uuid import uuid4

from agents.core.paths import data_root
from agents.core.turn_usage import validated_model_calls, validated_reply_usage
from agents.core.validation import is_valid_session_id

from ..security.store_scrub import scrub_stored_text
from ..turn_notices import (
    record_history_save_failure,
    record_history_save_pending,
    record_saved_reply,
)
from . import earlier_turns, persist_lane
from .local_hold import validated_contributors, validated_exchange
from .persistence import (
    LOG_LOCK,
    RewindPersistenceError,
    lane_key,
    list_sessions,
    load_memory_snapshot,
    read_snapshot_for_rewind,
    save_memory,
    snapshot_document,
)

logger = logging.getLogger("jarvis.memory.conversation")


async def _finish_append(write):
    # Cancelling to_thread cannot stop its writer. Keep the conversation lock
    # until the older snapshot can no longer overwrite the following turn.
    worker = asyncio.create_task(write)
    cancelled = False
    while not worker.done():
        try:
            await asyncio.shield(worker)
        except asyncio.CancelledError:
            cancelled = True
    result = worker.result()
    if cancelled:
        raise asyncio.CancelledError
    return result


@dataclass(frozen=True, slots=True)
class DurableAppendReceipt:
    """Identity of one assistant row after its full source snapshot was saved."""

    session_id: str
    instance_id: str | None
    revision: int
    history_count: int
    tail_digest: str


@dataclass(slots=True)
class PendingTurn:
    """H426: a message that is in memory and on the save lane, for :meth:`ConversationMemory.confirm_turn`."""

    session_id: str
    revision: int
    save: persist_lane.Save
    receipt: DurableAppendReceipt | None
    undo: Callable[[], None]


class UnverifiedRewind(RuntimeError):
    """A rewound JSON snapshot needs its durable checkpoint head before use."""

# Resolved LAZILY, not at import. `MEMORY_DIR = data_root()` bound the repo's
# memory_logs/ before a caller could redirect JARVIS_HOME, so scripts/install_smoke.py
# — which DOES set JARVIS_HOME to a temp dir — still wrote its fixture session into the
# live store, and every later boot restored "install_smoke" as the owner's session
# (2026-07-27 QA finding). Same class, and same fix, as the autonomy.db leak in #723.
# `MEMORY_DIR = None` means "ask data_root() each time". It stays a module attribute
# because tests pin it directly (monkeypatch.setattr(persistence, "MEMORY_DIR", tmp)),
# and that seam is worth keeping — it is how the traversal tests get a sandbox.
MEMORY_DIR: Path | None = None


def memory_dir() -> Path:
    """Where session state lives, resolved NOW — honors an explicit MEMORY_DIR override
    first, then the current JARVIS_HOME. Public because callers legitimately need the
    path (tests, the KG writing beside a snapshot); read it through this, never through
    a value captured at import."""
    return MEMORY_DIR if MEMORY_DIR is not None else data_root()


_memory_dir = memory_dir   # internal alias, kept so use sites read tersely


class Turn:
    __slots__ = ("role", "content", "agent_id", "timestamp", "token_count", "tools", "media", "foreign_origin", "model_calls", "reply_usage", "tool_activity", "history_source", "board_sources", "workshop_source", "contributors", "exchange")

    def __init__(self, role: str, content: str, agent_id: str = None, token_count: int = 0,
                 tools: list[str] | None = None, media: dict | None = None,
                 foreign_origin: str | None = None, model_calls: list[dict] | None = None,
                 tool_activity: dict | None = None, history_source: dict | None = None,
                 board_sources: list[dict] | None = None, reply_usage: dict | None = None,
                 workshop_source: dict | None = None, contributors: list[str] | None = None,
                 exchange: str | None = None):
        if foreign_origin is not None:
            from ..foreign_history import SOURCES
            if foreign_origin not in SOURCES:
                raise ValueError("invalid foreign origin")
        self.role = role
        self.content = content
        self.agent_id = agent_id
        self.timestamp = datetime.now(timezone.utc).isoformat()
        self.token_count = token_count
        # H441 — the tools a reply called (names only), so a recap can collapse them.
        self.tools = _tool_names(tools)
        self.media = validated_media(media) if media is not None else None
        self.foreign_origin = foreign_origin
        self.model_calls = validated_model_calls(model_calls) if role == "assistant" and foreign_origin is None else None
        self.reply_usage = validated_reply_usage(reply_usage) if self.model_calls else None
        self.tool_activity = validated_tool_activity(tool_activity) if role == "assistant" and foreign_origin is None else None
        self.history_source = validated_history_source(history_source) if role == "user" and foreign_origin is None else None
        self.board_sources = validated_board_sources(board_sources) if role == "user" and foreign_origin is None else None
        self.workshop_source = validated_workshop_source(workshop_source) if role == "user" and foreign_origin is None else None
        # Who took part in this reply (``local_hold``); [] on a message no agent was asked.
        self.contributors = validated_contributors(contributors, role) if foreign_origin is None else None
        # The mark a question shares with its own reply (``local_hold``).
        self.exchange = validated_exchange(exchange, role) if foreign_origin is None else None

    def to_dict(self):
        out = {
            "role": self.role,
            "content": self.content,
            "agent_id": self.agent_id,
            "timestamp": self.timestamp,
            "token_count": self.token_count,
        }
        if self.tools:               # absent when none: older readers see the shape they know
            out["tools"] = list(self.tools)
        if self.media is not None:
            out["media"] = dict(self.media)
        if self.foreign_origin is not None:
            out["foreign_origin"] = self.foreign_origin
        if self.model_calls:
            out["model_calls"] = [dict(row) for row in self.model_calls]
            if self.reply_usage is not None:
                out["reply_usage"] = dict(self.reply_usage)
        if self.tool_activity is not None:
            out["tool_activity"] = dict(self.tool_activity)
        if self.history_source is not None:
            out["history_source"] = dict(self.history_source)
        if self.board_sources is not None:
            out["board_sources"] = [dict(row) for row in self.board_sources]
        if self.workshop_source is not None:
            out["workshop_source"] = dict(self.workshop_source)
        if self.contributors is not None:
            out["contributors"] = list(self.contributors)
        if self.exchange is not None:
            out["exchange"] = self.exchange
        return out


def validated_history_source(value: object) -> dict | None:
    """Only inert location metadata can survive a reload as a source citation."""
    if (not isinstance(value, dict) or set(value) != {"session_id", "turn", "revision", "role"}
            or not is_valid_session_id(value["session_id"]) or type(value["turn"]) is not int
            or not 0 <= value["turn"] < 100 or value["role"] not in ("user", "assistant")
            or not isinstance(value["revision"], str) or not re.fullmatch("[a-f0-9]{64}", value["revision"])):
        return None
    return dict(value)


def validated_board_sources(value: object) -> list[dict] | None:
    """Keep only the route-verified, inert identifiers and full-source digests."""
    if type(value) is not list or not value or len(value) > 8:
        return None
    seen = set()
    for row in value:
        if (type(row) is not dict or set(row) != {"board", "task_id", "source", "sha256"}
                or type(row["board"]) is not str
                or re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", row["board"]) is None
                or type(row["task_id"]) is not str
                or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", row["task_id"]) is None
                or row["source"] not in ("result", "latest_summary")
                or type(row["sha256"]) is not str
                or re.fullmatch(r"[a-f0-9]{64}", row["sha256"]) is None):
            return None
        key = row["board"], row["task_id"]
        if key in seen:
            return None
        seen.add(key)
    return [dict(row) for row in value]


def validated_workshop_source(value: object) -> dict | None:
    """Keep only a route-verified, inert Workshop card location."""
    if type(value) is not dict or set(value) != {"board_id", "card_id", "version"}:
        return None
    for key in ("board_id", "card_id"):
        if type(value[key]) is not str or re.fullmatch(r"[A-Za-z0-9_-]{1,256}", value[key]) is None:
            return None
    if type(value["version"]) is not int or value["version"] <= 0:
        return None
    return dict(value)


def validated_tool_activity(value: object) -> dict | None:
    """Accept only the bounded count and uncertainty shape emitted by turn_outcome."""
    if type(value) is not dict or set(value) != {"proposed", "queued", "executed", "failures", "basis"}:
        return None
    def count(field):
        number = value[field]
        return type(number) is int and 0 <= number <= 1_000_000

    if not count("proposed") or not count("queued"):
        return None
    basis = value["basis"]
    if basis == "observed":
        if not count("executed") or not count("failures"):
            return None
    elif basis == "unknown":
        if (value["executed"] is not None and not count("executed")) or value["failures"] is not None:
            return None
    else:
        return None
    return {name: value[name] for name in ("proposed", "queued", "executed", "failures", "basis")}


#: The most tool names one saved message keeps.
MAX_TOOL_NAMES = 200


def _tool_names(value) -> list[str]:
    """A stored ``tools`` list as short names; anything else (an old or edited snapshot) is none."""
    if not isinstance(value, list):
        return []
    return [name.strip()[:64] for name in value[:MAX_TOOL_NAMES] if isinstance(name, str) and name.strip()]


_BACKEND_ID = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")


def validated_media(value: object) -> dict:
    """Keep bounded image provenance in history; never keep image bytes there."""
    if not isinstance(value, dict) or set(value) != {"kind", "count", "model", "backend", "local"}:
        raise ValueError("invalid image provenance")
    count, model, backend, local = (value[key] for key in ("count", "model", "backend", "local"))
    if (value["kind"] != "image" or type(count) is not int or not 1 <= count <= 8
            or not isinstance(model, str) or not 0 < len(model) <= 512
            or any(ord(char) < 33 or ord(char) == 127 for char in model)
            or any(token in model.lower() for token in ("data:", "base64,", "authorization", "api_key"))
            or not isinstance(backend, str) or _BACKEND_ID.fullmatch(backend) is None
            or type(local) is not bool):
        raise ValueError("invalid image provenance")
    return {"kind": "image", "count": count, "model": model, "backend": backend, "local": local}


def restored_media(value: object) -> dict | None:
    try:
        return validated_media(value) if value is not None else None
    except ValueError:
        return None


class ConversationMemory:
    def __init__(self, max_turns: int = 100, persist: bool = True):
        from agents.core.llm.vision_history import ActiveImageHistory

        self.sessions: dict[str, list[Turn]] = {}
        self.instances: dict[str, str] = {}
        self.foreign_origins: dict[str, object] = {}
        self.revisions: dict[str, int] = {}
        self.rewound_sessions: set[str] = set()
        self.pending_rewinds: set[str] = set()
        self._rewind_checkpoint_mgr = None
        self.active_images = ActiveImageHistory(
            storage_dir=(lambda: _memory_dir() / "composer_vision") if persist else None
        )
        self._active_image_instances: dict[str, str] = {}
        self.max_turns = max_turns
        self.persist = persist
        self.current_session_id: Optional[str] = None
        #: H061 — when each loaded session was last read or written (monotonic), and how
        #: many turns each one let go by :meth:`evict` has on disk.
        self.last_used: dict[str, float] = {}
        self.evicted: dict[str, int] = {}
        #: H640 — messages that left a full chat's window and are not on disk in its record
        #: of earlier messages yet (a failed write): tried again with the next one.
        self._leaving: dict[str, list[dict]] = {}
        self._dirty = set()
        #: H426 — conversations whose newest snapshot could not be written: the next message
        #: saves them whole, and the hub's stop tries once more.
        self._unsaved: set[str] = set()
        #: H426 — ``{conversation: revision}`` of the rewound ones whose save was refused after the
        #: reply was shown: what their file still holds. Their next save goes on from there.
        self._rewound_at: dict[str, int] = {}
        #: H443 — the one check every turn written into a session passes first:
        #: ``async (session_id, channel, *, force=False)``. The hub installs it
        #: (``Orchestrator._history_write_guard``); a turn whose speaker or channel is
        #: not trusted for the owner takes the conversation off the review's clean list
        #: before its text joins the history. ``load_guard(session_id)`` is the same for
        #: a history loaded whole from elsewhere (a continuation seed, an import), in
        #: memory (it runs under the conversation lock). None: nothing to keep clean.
        #: ``clean_check(session_id) -> bool`` says whether nothing untrusted ever entered
        #: the conversation (``Orchestrator.conversation_clean``).
        self.write_guard = None
        self.load_guard = None
        self.clean_check = None
        self._lock = asyncio.Lock()

        if persist:
            self._load_latest_session()

    def _load_latest_session(self):
        sessions = list_sessions()
        if sessions:
            sid = sessions[0]
            snapshot = load_memory_snapshot(sid)
            turns_data = snapshot.get("turns")
            if snapshot.get("session_id") == sid and isinstance(turns_data, list):
                if isinstance(snapshot.get("foreign_history"), dict):
                    from ..foreign_history import Origin
                    self.foreign_origins[sid] = Origin(**snapshot["foreign_history"])
                if snapshot.get("instance_id"):
                    self.instances[sid] = snapshot["instance_id"]
                self.revisions[sid] = snapshot.get("revision", 0)
                if snapshot.get("rewound") is True:
                    self.pending_rewinds.add(sid)
                    return
                self.sessions[sid] = []
                for t in turns_data:
                    turn = Turn(t["role"], t["content"], t.get("agent_id"), t.get("token_count", 0),
                                tools=t.get("tools"), media=restored_media(t.get("media")),
                                foreign_origin=t.get("foreign_origin"), contributors=t.get("contributors"),
                                exchange=t.get("exchange"),
                                history_source=t.get("history_source") if snapshot.get("instance_id") and "foreign_history" not in snapshot else None,
                                board_sources=t.get("board_sources") if snapshot.get("instance_id") and "foreign_history" not in snapshot else None,
                                workshop_source=t.get("workshop_source") if snapshot.get("instance_id") and "foreign_history" not in snapshot else None,
                                model_calls=t.get("model_calls") if "foreign_history" not in snapshot else None,
                                reply_usage=t.get("reply_usage") if "foreign_history" not in snapshot else None,
                                tool_activity=t.get("tool_activity") if snapshot.get("instance_id")
                                and "foreign_history" not in snapshot else None)
                    turn.timestamp = t.get("timestamp") or turn.timestamp
                    self.sessions[sid].append(turn)
                self.current_session_id = sid
                logger.info(f"Restored session {sid} ({len(turns_data)} turns)")

    async def new_session(
        self, session_id: str = None, *, still_selected: Callable[[], bool] | None = None,
    ) -> str | None:
        async with self._lock:
            # A resume can win while the caller waits for either memory lock.
            if still_selected is not None and not still_selected():
                return None
            sid = session_id or f"session_{uuid4().hex}"
            if sid in self.pending_rewinds:
                raise UnverifiedRewind("conversation rewind head unverified")
            await self._reload_locked(sid)
            if sid not in self.sessions:
                self.sessions[sid] = []
                self.revisions[sid] = 0
                logger.info(f"New session: {sid}")
            self.last_used[sid] = monotonic()
            self.current_session_id = sid
            return sid

    async def evict(self, session_id: str, *, in_use: bool = False) -> bool:
        """H061 — let an idle session's transcript leave memory; whether it did.

        Only one the disk holds whole: the snapshot is read back and must rebuild exactly the
        turns in memory. The session in use stays (unless *in_use*: the owner closes them all,
        and it stays the selected one), and so does one whose load has checks of its own (an
        import, a rewound history) or whose turns others ask about in memory (an image turn,
        H586). The identity and the revision stay known."""
        async with self._lock:
            turns = self.sessions.get(session_id)
            if (not self.persist or not turns or (session_id == self.current_session_id and not in_use)
                    or session_id in self.foreign_origins or session_id in self.rewound_sessions
                    or session_id in self.pending_rewinds or any(turn.media is not None for turn in turns)
                    or persist_lane.LANE.busy(lane_key(session_id))):
                return False
            try:
                saved, revision = await self._read_saved(session_id)
            except (OSError, ValueError, TypeError, KeyError):
                return False
            if revision != self.revisions.get(session_id, 0) or (
                    [turn.to_dict() for turn in saved] != [turn.to_dict() for turn in turns]):
                return False
            del self.sessions[session_id]
            self.last_used.pop(session_id, None)
            self.evicted[session_id] = len(turns)
            return True

    async def reload_evicted(self, session_id: str) -> None:
        """Bring a session :meth:`evict` let go back into memory; nothing to do for any other."""
        async with self._lock:
            await self._reload_locked(session_id)

    async def _reload_locked(self, session_id: str) -> None:
        """The caller holds the lock. A snapshot that is gone was deleted: the session is
        unknown again. One that cannot be read, or is another session instance's, raises
        ``OSError``: it is never taken for an empty conversation and written over."""
        if session_id not in self.evicted:
            return
        if session_id in self.sessions:          # loaded again by a reader with its own checks
            del self.evicted[session_id]
            return
        try:
            turns, revision = await self._read_saved(session_id)
        except FileNotFoundError:
            for kept in (self.evicted, self.instances, self.revisions):
                kept.pop(session_id, None)
            return
        except (ValueError, TypeError, KeyError) as exc:
            raise OSError("conversation history could not be read back") from exc
        self.sessions[session_id] = turns
        self.revisions[session_id] = revision
        self.last_used[session_id] = monotonic()
        del self.evicted[session_id]

    async def _read_saved(self, session_id: str) -> tuple[list[Turn], int]:
        """An ordinary session's turns as its snapshot holds them, and their revision."""
        document, _digest = await asyncio.to_thread(read_snapshot_for_rewind, session_id)
        instance = document.get("instance_id")
        if ("foreign_history" in document or document.get("rewound") is True
                or instance not in (None, self.instances.get(session_id))):
            raise ValueError("not this session's ordinary snapshot")
        turns = []
        for t in document["turns"]:
            turn = Turn(t["role"], t["content"], t.get("agent_id"), t.get("token_count", 0),
                        tools=t.get("tools"), media=restored_media(t.get("media")),
                        foreign_origin=t.get("foreign_origin"), contributors=t.get("contributors"),
                        exchange=t.get("exchange"),
                        history_source=t.get("history_source") if instance else None,
                        board_sources=t.get("board_sources") if instance else None,
                        workshop_source=t.get("workshop_source") if instance else None,
                        model_calls=t.get("model_calls"), reply_usage=t.get("reply_usage"),
                        tool_activity=t.get("tool_activity") if instance else None)
            turn.timestamp = t["timestamp"]
            turns.append(turn)
        return turns, document.get("revision", 0)

    def active_image_instance(self, session_id: str) -> str | None:
        """Separate active image history from session ID resets while surviving normal hub restarts."""
        if session_id not in self.sessions and session_id not in self.evicted:
            return None
        if not self.persist:
            return self._active_image_instances.setdefault(session_id, secrets.token_urlsafe(24))
        return self.active_images.session_instance(session_id)

    def invalidate_active_images(self, session_id: str) -> None:
        self.active_images.clear(session_id)
        self._active_image_instances.pop(session_id, None)

    async def resume_session(self, session_id: str) -> bool:
        """Make a specific past session current, loading it from disk if needed.

        Unlike `_load_latest_session` (init-only, newest), this resumes any
        chosen session by id. Returns False if it has no in-memory or on-disk turns.
        """
        async with self._lock:
            if session_id in self.pending_rewinds:
                raise UnverifiedRewind("conversation rewind head unverified")
            await self._reload_locked(session_id)
            if session_id not in self.sessions:
                snapshot = load_memory_snapshot(session_id)
                turns_data = snapshot.get("turns")
                if snapshot.get("session_id") != session_id or not isinstance(turns_data, list):
                    self.invalidate_active_images(session_id)
                    return False
                if isinstance(snapshot.get("foreign_history"), dict):
                    self.invalidate_active_images(session_id)
                    from ..foreign_history import Origin
                    self.foreign_origins[session_id] = Origin(**snapshot["foreign_history"])
                if snapshot.get("instance_id"):
                    self.instances[session_id] = snapshot["instance_id"]
                if snapshot.get("rewound") is True:
                    self.invalidate_active_images(session_id)
                    self.pending_rewinds.add(session_id)
                    raise UnverifiedRewind("conversation rewind head unverified")
                self.sessions[session_id] = []
                self.revisions[session_id] = snapshot.get("revision", 0)
                for t in turns_data:
                    turn = Turn(t["role"], t["content"], t.get("agent_id"), t.get("token_count", 0),
                                tools=t.get("tools"), media=restored_media(t.get("media")),
                                foreign_origin=t.get("foreign_origin"), contributors=t.get("contributors"),
                                exchange=t.get("exchange"),
                                history_source=t.get("history_source") if snapshot.get("instance_id") and "foreign_history" not in snapshot else None,
                                board_sources=t.get("board_sources") if snapshot.get("instance_id") and "foreign_history" not in snapshot else None,
                                workshop_source=t.get("workshop_source") if snapshot.get("instance_id") and "foreign_history" not in snapshot else None,
                                model_calls=t.get("model_calls") if "foreign_history" not in snapshot else None,
                                reply_usage=t.get("reply_usage") if "foreign_history" not in snapshot else None,
                                tool_activity=t.get("tool_activity") if snapshot.get("instance_id")
                                and "foreign_history" not in snapshot else None)
                    turn.timestamp = t.get("timestamp") or turn.timestamp
                    self.sessions[session_id].append(turn)
                logger.info(f"Resumed session {session_id} ({len(turns_data)} turns)")
            self.last_used[session_id] = monotonic()
            self.current_session_id = session_id
            return True

    def restore_verified_rewind(self, session_id: str, snapshot: dict) -> None:
        """Only the bound manager calls this after validating the SQLite head."""
        marker = snapshot.get("foreign_history")
        if marker is not None:
            from ..foreign_history import Origin
            if not isinstance(marker, dict) or set(marker) != {"kind", "source", "instance_id"}:
                raise ValueError("invalid foreign rewind marker")
            self.foreign_origins[session_id] = Origin(**marker)
        else:
            self.foreign_origins.pop(session_id, None)
        rows = snapshot["turns"]
        restored = []
        for value in rows:
            turn = Turn(value["role"], value["content"], value.get("agent_id"),
                        value.get("token_count", 0), tools=value.get("tools"),
                        media=restored_media(value.get("media")), foreign_origin=value.get("foreign_origin"),
                        contributors=value.get("contributors"), exchange=value.get("exchange"),
                        history_source=value.get("history_source") if marker is None else None,
                        board_sources=value.get("board_sources") if marker is None else None,
                        workshop_source=value.get("workshop_source") if marker is None else None,
                        model_calls=value.get("model_calls") if marker is None else None,
                        reply_usage=value.get("reply_usage") if marker is None else None,
                        tool_activity=value.get("tool_activity") if marker is None else None)
            turn.timestamp = value.get("timestamp") or turn.timestamp
            restored.append(turn)
        self.invalidate_active_images(session_id)
        self.sessions[session_id] = restored
        self.instances[session_id] = snapshot["instance_id"]
        self.revisions[session_id] = snapshot["revision"]
        self.rewound_sessions.add(session_id)
        self.pending_rewinds.discard(session_id)
        self.current_session_id = session_id

    async def add_turn(self, session_id: str, role: str, content: str, agent_id: str = None,
                       tools: list[str] | None = None, media: dict | None = None,
                       channel: str | None = None, model_calls: list[dict] | None = None,
                       tool_activity: dict | None = None, reply_usage: dict | None = None,
                       contributors: list[str] | None = None, exchange: str | None = None):
        """Append one message; its receipt when an answer's save was confirmed. H426: the save
        runs on the lane, and this waits for it no longer than ``persist_lane.SAVE_GRACE``."""
        return await self.confirm_turn(await self.append_turn(
            session_id, role, content, agent_id, tools=tools, media=media, channel=channel,
            model_calls=model_calls, tool_activity=tool_activity, reply_usage=reply_usage,
            contributors=contributors, exchange=exchange))

    async def append_turn(self, session_id: str, role: str, content: str, agent_id: str = None,
                          tools: list[str] | None = None, media: dict | None = None,
                          channel: str | None = None, model_calls: list[dict] | None = None,
                          tool_activity: dict | None = None, reply_usage: dict | None = None,
                          contributors: list[str] | None = None, exchange: str | None = None,
                          before_save: Callable[[], None] | None = None,
                          after_save: Callable[[], None] | None = None,
                          ) -> PendingTurn | DurableAppendReceipt | None:
        """Put one message in the conversation and its save on the lane. A message of an imported
        conversation and a question with reviewed sources are saved before this returns: there
        one that cannot be saved is refused. *before_save* and *after_save* run around the save, in order.
        """
        if role == "assistant" and media is None and not str(content or "").strip():
            # H678: a blank answer would read as a finished one everywhere the history goes.
            logger.warning("a blank reply was not added to conversation %s", session_id)
            return None
        guard = self.write_guard
        if guard is not None:
            # H443: before the turn joins the history, outside the lock (the guard may
            # save the clean list off the event loop). It never raises.
            await guard(session_id, channel)
        async with self._lock:
            if session_id in self.pending_rewinds:
                raise UnverifiedRewind("conversation rewind head unverified")
            await self._reload_locked(session_id)
            if session_id not in self.sessions:
                self.sessions[session_id] = []
            self.last_used[session_id] = monotonic()
            prior_turns = list(self.sessions[session_id])
            prior_revision = self.revisions.get(session_id, 0)
            was_dirty, was_unsaved = session_id in self._dirty, session_id in self._unsaved
            source_scope = None
            if role == "user" and channel == "web" and session_id not in self.foreign_origins:
                from ..context_refs import pending_history_source
                source_scope = pending_history_source(session_id, content)
            # H495: from here on, in memory as on disk, the conversation holds the message without
            # its credentials. The turn being answered was handed the text itself.
            kept = scrub_stored_text(content)
            turn = Turn(role, kept, agent_id, token_count=len(kept) // 4,
                        history_source=source_scope.history_source if source_scope else None,
                        board_sources=source_scope.board_sources if source_scope else None,
                        workshop_source=source_scope.workshop_source if source_scope else None,
                        tools=tools, media=media, contributors=contributors, exchange=exchange,
                        model_calls=model_calls if session_id not in self.foreign_origins else None,
                        reply_usage=reply_usage,
                        tool_activity=tool_activity if session_id not in self.foreign_origins else None)
            if source_scope and source_scope.board_sources is not None and turn.board_sources is None:
                raise ValueError("invalid reviewed board sources")
            if source_scope and source_scope.workshop_source is not None and turn.workshop_source is None:
                raise ValueError("invalid reviewed workshop source")
            self.sessions[session_id].append(turn)
            left = []
            if len(self.sessions[session_id]) > self.max_turns:
                left = [self.sessions[session_id].pop(0).to_dict()]
            self.revisions[session_id] = self.revisions.get(session_id, 0) + 1
            self._dirty.add(session_id)
            saved = False
            if self.persist:
                # AUD-7 / F9, H426: the append log and the full snapshot are blocking disk I/O.
                # The JSON-able data is built here (cheap, under the lock so it can't tear) and
                # written by the save lane, one message after another.
                turn_dict = turn.to_dict()
                turns_data = [t.to_dict() for t in self.sessions[session_id]]
                instance, revision = self.instances.get(session_id), self.revisions[session_id]
                from . import interrupted
                from .compaction_state import _digest
                draft = interrupted.writer_for(session_id, instance, role, channel)
                if draft is not None:
                    draft.queued(turn_dict)
                # An import's seed must never outlive an answer that was shown, and a question's
                # reviewed sources are consumed by its save: those two are waited for. A rewound
                # conversation is not, but each of its saves is the only one that may follow the
                # one before, so none is skipped and no reader takes a queued one for the head.
                strict = session_id in self.foreign_origins or source_scope is not None
                rewound = session_id in self.rewound_sessions
                receipt = DurableAppendReceipt(session_id, instance, revision, len(turns_data),
                                               _digest(turn_dict)) if role == "assistant" else None

                def beside(record) -> None:
                    try:
                        if record is not None:
                            record()
                    except Exception:
                        logger.warning("the record of conversation %s was not updated", session_id, exc_info=True)

                def write(newest: bool):
                    beside(before_save)
                    try:
                        done = self._write_turn(session_id, turn_dict, turns_data, instance, revision, left,
                                                rewound, draft, newest)
                    except BaseException as exc:
                        self._unsaved.add(session_id)
                        if rewound:
                            self._rewound_at.setdefault(session_id, revision - 1)
                        logger.warning("a message of conversation %s was not saved: %s", session_id, exc)
                        raise
                    if done:
                        self._unsaved.discard(session_id)
                        self._rewound_at.pop(session_id, None)
                        if receipt is not None:
                            record_saved_reply(session_id, content)
                    elif done is False:
                        self._unsaved.add(session_id)
                    beside(after_save)
                    return done

                def undo():
                    self.sessions[session_id] = prior_turns
                    self.revisions[session_id] = prior_revision
                    if not was_dirty:
                        self._dirty.discard(session_id)
                    if not was_unsaved:
                        self._unsaved.discard(session_id)
                        self._rewound_at.pop(session_id, None)

                save = persist_lane.LANE.submit(
                    lane_key(session_id), write, skippable=not strict and not rewound,
                    document=None if strict or rewound
                    else snapshot_document(turns_data, session_id, instance, revision))
                if not strict:
                    return PendingTurn(session_id, revision, save, receipt, undo)
                try:
                    saved = await _finish_append(self._outcome(save))
                    if source_scope and not saved:
                        raise OSError("sourced question snapshot was not saved")
                except Exception:
                    undo()
                    raise
                if saved and receipt is not None:
                    return receipt
            else:
                for record in (before_save, after_save):
                    if record is not None:
                        await asyncio.to_thread(record)
            if source_scope:
                source_scope.history_source = None
                if source_scope.board_sources is not None and self.persist and saved:
                    source_scope.board_sources_recorded = True
                    source_scope.board_sources = None
                if source_scope.workshop_source is not None and self.persist and saved:
                    source_scope.workshop_source_recorded = True
                    source_scope.workshop_source = None
            return None

    @staticmethod
    async def _outcome(save: persist_lane.Save):
        await persist_lane.LANE.ended(save, None)
        return save.future.result()

    async def confirm_turn(self, pending) -> DurableAppendReceipt | None:
        """H426 — give the save of an appended message its moment. The receipt when the disk
        took it in time; a save that is refused in that time takes the message back and raises,
        as one that is waited for does. One that takes longer goes on without the turn, which
        then says that the exchange is still being saved. Called outside every lock."""
        if not isinstance(pending, PendingTurn):
            return pending
        lane, save, sid = persist_lane.LANE, pending.save, pending.session_id
        wait = None if lane.drained else 0 if lane.behind() else persist_lane.SAVE_GRACE
        if not await lane.ended(save, wait):
            if pending.receipt is not None:     # the answer closes the exchange: said once, and then
                record_history_save_pending()
            return None
        try:
            saved = save.future.result()
        except Exception:
            async with self._lock:
                if self.revisions.get(sid) == pending.revision:
                    pending.undo()              # nothing was said after it
            raise
        return pending.receipt if saved else None

    def saving(self, session_id: str | None) -> bool:
        """Whether a message of this conversation is still on its way to disk."""
        return bool(session_id) and self.persist and persist_lane.LANE.busy(lane_key(session_id))

    async def settled(self, session_id: str | None = None, timeout: float = persist_lane.SETTLE_BUDGET) -> bool:
        """Wait, at most *timeout* seconds, until what was said so far (in one conversation, or
        in all) has been written; whether it has."""
        return not self.persist or await persist_lane.LANE.settled(
            lane_key(session_id) if session_id else None, timeout)

    @property
    def unsaved(self) -> set[str]:
        """The conversations whose last message the disk refused and nothing has saved since."""
        return {sid for sid in tuple(self._unsaved) if sid in self.sessions}     # the save thread changes it

    def save_again(self) -> int:
        """Queue the conversations whose last save failed once more (the hub's stop); how many."""
        waiting = [sid for sid in sorted(self._unsaved)
                   if self.persist and self.sessions.get(sid) and not self.saving(sid)
                   and sid not in self.foreign_origins]
        for sid in waiting:
            turns = [turn.to_dict() for turn in self.sessions[sid]]
            instance, revision = self.instances.get(sid), self.revisions.get(sid, 0)
            rewound = sid in self.rewound_sessions

            def write(_newest: bool, sid=sid, turns=turns, instance=instance, revision=revision, rewound=rewound):
                self._keep_leaving(sid, turns, instance)
                done = self._write_snapshot(sid, turns, instance, revision, rewound)
                if done:
                    self._unsaved.discard(sid)
                    self._rewound_at.pop(sid, None)
                return done

            persist_lane.LANE.submit(lane_key(sid), write)
        return len(waiting)

    def _write_turn(self, session_id, turn_dict, turns_data, instance, revision, left, rewound, draft, newest):
        """One message, on the lane's thread. With a later message of the conversation already
        queued (not *newest*) only the lines that are never written twice go out: that one's
        snapshot holds this message too. None then, else whether the snapshot was saved."""
        if left:
            self._leaving.setdefault(session_id, []).extend(left)
        if not newest:
            if draft is not None:
                draft.starting = False
                draft.before_save(turn_dict)
            self._append_log_dict(session_id, turn_dict)
            return None
        try:
            return self._persist_turn(session_id, turn_dict, turns_data, instance, revision, rewound,
                                      **({"draft": draft} if draft else {}))
        except BaseException:
            if left and self._leaving.get(session_id):
                del self._leaving[session_id][-len(left):]     # the message is taken back: nothing left
            raise
        finally:
            if draft is not None:
                draft.starting = False

    def _persist_turn(self, session_id: str, turn_dict: dict, turns_data: list[dict],
                      instance_id: str | None = None, revision: int | None = None,
                      require_rewind: bool = False, *, draft=None):
        """Blocking persistence, run on the save lane (see append_turn)."""
        if draft is not None:
            draft.before_save(turn_dict)
        # A refused sourced question must not leave a journal entry that a retry duplicates.
        sourced = "history_source" in turn_dict or "board_sources" in turn_dict or "workshop_source" in turn_dict
        if not sourced:
            self._append_log_dict(session_id, turn_dict)
        self._keep_leaving(session_id, turns_data, instance_id)
        if not self._write_snapshot(session_id, turns_data, instance_id, revision, require_rewind):
            return False
        if sourced:
            self._append_log_dict(session_id, turn_dict)
        if draft is not None:
            draft.after_save(turn_dict)
        return True

    def _keep_leaving(self, session_id: str, window: list[dict], instance_id: str | None) -> None:
        """H640 — put what left the window on disk before the snapshot without it."""
        left = self._leaving.get(session_id)
        if not left:
            return
        try:
            earlier_turns.keep(session_id, instance_id, left, window=window,
                               checkpoints=self._rewind_checkpoint_mgr)
        except Exception as exc:
            record_history_save_failure(exc)
            logger.warning("the oldest message of a full chat could not be kept: %s", type(exc).__name__)
        else:
            self._leaving.pop(session_id, None)

    def _write_snapshot(self, session_id, turns_data, instance_id, revision, require_rewind) -> bool:
        try:
            saved = save_memory(session_id, turns_data, instance_id=instance_id, revision=revision,
                                checkpoint_mgr=self._rewind_checkpoint_mgr,
                                require_rewind=require_rewind, after=self._rewound_at.get(session_id),
                                foreign_origin=self.foreign_origins.get(session_id))
        except RewindPersistenceError as exc:
            record_history_save_failure(exc)
            raise
        except Exception as exc:
            record_history_save_failure(exc)
            if session_id in self.foreign_origins:
                raise RewindPersistenceError("foreign conversation append not persisted") from exc
            logger.warning(f"Snapshot save failed: {exc}")
            return False
        if saved is not True:
            record_history_save_failure(None)
            return False
        return True

    def _save_snapshot(self, session_id: str) -> bool:
        """Full JSON save of the session (kept for direct/synchronous callers)."""
        try:
            turns_data = [t.to_dict() for t in self.sessions.get(session_id, [])]
        except Exception as exc:
            record_history_save_failure(exc)
            logger.warning(f"Snapshot save failed: {exc}")
            return False
        # H426: whatever is queued for it is older than this, and must not be written over it.
        with persist_lane.LANE.instead(lane_key(session_id)):
            return self._write_snapshot(session_id, turns_data, self.instances.get(session_id),
                                        self.revisions.get(session_id, 0), session_id in self.rewound_sessions)

    async def get_history(self, session_id: str, last_n: int = None,
                          *, include_board_sources: bool = False) -> list[dict]:
        async with self._lock:
            if session_id in self.pending_rewinds:
                raise UnverifiedRewind("conversation rewind head unverified")
            await self._reload_locked(session_id)
            if session_id in self.sessions:
                self.last_used[session_id] = monotonic()
            turns = self.sessions.get(session_id, [])
            if last_n is not None:
                turns = turns[-last_n:] if last_n > 0 else []
            rows = [t.to_dict() for t in turns]
            if not include_board_sources:
                for row in rows:
                    row.pop("board_sources", None)
                    row.pop("workshop_source", None)
            return rows

    async def get_context(self, session_id: str, last_n: int = 10) -> str:
        turns = await self.get_history(session_id, last_n)
        if not turns:
            return ""
        from ..foreign_history import render_turn
        tainted = session_id in self.foreign_origins
        lines = []
        for t in turns:
            lines.append(render_turn(t, tainted=tainted))
        return "\n".join(lines)

    async def clear(self, session_id: str = None):
        from .. import prompt_prefix, side_fork
        from ..chat_reconnect import forget

        # H426: what was said is on disk before the open copy goes, as it was before the lane:
        # the next message may load the conversation from its file.
        await self.settled(session_id)
        async with self._lock:
            forget(session_id)
            prompt_prefix.forget(session_id)
            side_fork.forget(session_id)
            if session_id:
                self.invalidate_active_images(session_id)
                self.sessions.pop(session_id, None)
                self.instances.pop(session_id, None)
                self.foreign_origins.pop(session_id, None)
                self.revisions.pop(session_id, None)
                self._leaving.pop(session_id, None)
                self._unsaved.discard(session_id)
                self._rewound_at.pop(session_id, None)
                self.evicted.pop(session_id, None)
                self.last_used.pop(session_id, None)
                self.rewound_sessions.discard(session_id)
                self.pending_rewinds.discard(session_id)
            else:
                self.active_images.clear()
                self._active_image_instances.clear()
                self.sessions.clear()
                self.instances.clear()
                self.foreign_origins.clear()
                self.revisions.clear()
                self._leaving.clear()
                self._unsaved.clear()
                self._rewound_at.clear()
                self.evicted.clear()
                self.last_used.clear()
                self.rewound_sessions.clear()
                self.pending_rewinds.clear()

    def _append_log(self, session_id: str, turn: Turn):
        self._append_log_dict(session_id, turn.to_dict())

    def _append_log_dict(self, session_id: str, turn_dict: dict):
        try:
            _memory_dir().mkdir(parents=True, exist_ok=True)
            log_path = _memory_dir() / f"{session_id}.jsonl"
            with LOG_LOCK, open(log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(turn_dict, ensure_ascii=False) + "\n")
        except Exception as e:
            logger.warning(f"Failed to persist turn: {e}")

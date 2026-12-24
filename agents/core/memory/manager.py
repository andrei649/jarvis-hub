"""
memory/manager.py — Memory manager integrating conversation memory,
vector store, agent contexts, structured session persistence, and
knowledge graph.
"""

import asyncio
import hashlib
import json
import logging
import os
import secrets
import sqlite3
import time
import uuid
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Optional

from ..action_origin import INBOUND_ACTION_ORIGIN, origin_for_channel
from ..security import taint
from ..turn_runtime import TurnAbandoned, run_abandoned
from . import earlier_turns, persistence
from .conversation import ConversationMemory, UnverifiedRewind
from .graph import KnowledgeGraph, create_graph, keeps_its_own_data
from .graph_edits import BACKEND, NATIVE, STAND_IN, GraphEdits
from .seed_graph import seed_graph
from .store import InMemoryVectorStore, VectorStore

logger = logging.getLogger("jarvis.memory")


class RewindRefused(RuntimeError):
    """The prepared conversation tail no longer has the same durable authority."""


#: H425 — one turn's own mark: the end of its tracking ID (``turn:<chat>:<time>:<mark>``) and the
#: ``turn_ref`` of what search memory keeps of it, so that a removal finds both. None outside a turn.
TURN_MARK: ContextVar[str | None] = ContextVar("nerva_turn_mark", default=None)
#: H443 — set around a copy of a conversation known to be unclean (``/undo``): every turn
#: the copy embeds carries the taint mark, as the source's would.
_EMBED_UNTRUSTED: ContextVar[bool] = ContextVar("nerva_h443_embed_untrusted", default=False)
#: H443 — inside such a copy, whether the conversation it was copied from is clean (the
#: copy itself never is); None outside one.
_EMBED_SOURCE_CLEAN: ContextVar[bool | None] = ContextVar("nerva_h443_embed_source_clean", default=None)


@contextmanager
def untrusted_embeddings(on: bool = True, *, source_clean: bool | None = None):
    """Mark every turn embedded inside the block as untrusted (when *on*). *source_clean*:
    the turns are copies, and whether their replies may be indexed is asked of the
    conversation they come from."""
    token = _EMBED_UNTRUSTED.set(bool(on) or _EMBED_UNTRUSTED.get())
    source = _EMBED_SOURCE_CLEAN.set(source_clean)
    try:
        yield
    finally:
        _EMBED_SOURCE_CLEAN.reset(source)
        _EMBED_UNTRUSTED.reset(token)


def _turn_untrusted() -> bool:
    """H443 — whether the turn in flight is untrusted (``orchestrator._turn_is_untrusted``;
    without the orchestrator loaded, its action origin alone). Fails closed."""
    try:
        from ..orchestrator import _turn_is_untrusted
    except Exception:
        try:
            from ..action_origin import current_action_origin

            return taint.is_untrusted_source(current_action_origin())
        except Exception:
            return True
    return _turn_is_untrusted()


@dataclass(frozen=True)
class RollbackRewindTicket:
    nonce: str
    session_id: str
    instance_id: str
    clock: object
    revision: int
    snapshot_digest: str
    tail_digest: str
    cut_index: int
    removed_turns: int
    expected_missing: bool = False


@dataclass(frozen=True)
class RollbackRewindResult:
    removed_turns: int
    revision: int


def _turn_digest(turns: list[dict]) -> str:
    return hashlib.sha256(json.dumps(turns, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _configured_vector_backend() -> str:
    from .provider_check import next_start

    return next_start()[0]


class MemoryManager:
    vector_backend = "memory"
    #: H447 — the bi-temporal fact store, bound by the orchestrator: fused recall's lexical
    #: leg. It is on disk, so what was learned is still recalled after a restart, when the
    #: default in-memory graph is empty.
    facts = None
    #: H443 — turns of untrusted origin, and replies in conversations that are not clean,
    #: this run did not index (:meth:`_queue_turn_embedding`).
    turn_embeddings_untrusted = 0
    #: H426 — closed by the hub's stop (``drain_embeddings``), reopened when its channels
    #: start again: while closed, a turn embedding is refused, never written after the drain.
    _embed_closed = False
    #: H426 — the last stop's drain: ``status`` (``draining``, ``drained``, ``timed_out``),
    #: ``queued`` (writes waiting when it began), ``abandoned_writes`` (dropped at the
    #: deadline) and ``refused_late`` (turn embeddings refused after it began). None before.
    shutdown_drain_state: dict | None = None

    def __init__(self, graph_backend: str = None, vector_backend: str = None):
        from ..ingestion.embedder import vector_size
        from ..paths import data_path

        if vector_backend is None:
            vector_backend = _configured_vector_backend()
        self.vector_backend = vector_backend if vector_backend in ("memory", "sqlite", "qdrant") else "off"
        self._vector_path = data_path("vector_memory", "vectors.db")
        self._embedder = None
        # /admin → memory.max_turns / memory.persist (were hardcoded 100 / True).
        from ..settings_db import get_value
        self.conversation = ConversationMemory(
            max_turns=int(get_value("memory", "max_turns", 100)),
            persist=bool(get_value("memory", "persist", True)),
        )
        if self.vector_backend == "qdrant":
            self.vectors = self._init_qdrant()
        elif self.vector_backend == "sqlite":
            try:
                self.vectors = self._init_sqlite()
            except Exception as exc:
                # Keep chat and Settings usable. Never acknowledge volatile writes instead.
                logger.error("SQLite recall unavailable (%s). Check the profile and embedding "
                             "configuration, then restart.", type(exc).__name__)
                self.vector_backend = None
                self.vectors = InMemoryVectorStore(dimension=vector_size())
        else:
            self.vectors = InMemoryVectorStore(dimension=vector_size())
        self.agent_contexts: dict[str, dict] = {}
        self.graph: KnowledgeGraph = create_graph(graph_backend)
        # Two locks (H428). ``_lock`` guards the conversation and agent contexts;
        # ``_store_lock`` serialises the vector store and the knowledge graph, whose
        # blocking I/O runs on worker threads. A recall search stuck on a slow Qdrant
        # or Neo4j therefore holds only the store lock: saving the reply, reading the
        # context and every other session's turn go on while it finishes.
        self._lock = asyncio.Lock()
        self._store_lock = asyncio.Lock()
        # Turn embeddings are written in the background, one at a time, oldest first
        # (Hermes' sync_all: "never inline" — a provider write may block for minutes).
        self._embed_tail: asyncio.Task | None = None
        self._embed_pending: set[asyncio.Task] = set()
        # Bumped by a purge: a queued turn embedding from before it is never stored.
        self._embed_generation = 0
        # The same, per session: bumped by a permanent session delete (H218).
        self._session_epochs: dict[str, int] = {}
        # And per turn: the marks a reviewed removal took out (H425).
        self._forgotten_turns: set[str] = set()
        self._rollback_tickets: dict[str, RollbackRewindTicket] = {}
        self._rewind_inconsistent: set[str] = set()
        from agents.core.env_config import env_flag
        self.embed_turns = self.vector_backend not in (None, "off") and env_flag("MEMORY_EMBED_TURNS")
        #: H424 — whether ``memory.write_approval`` is on (blocking; the hub sets it, a
        #: bare manager has none). While it is, turns are not indexed automatically.
        self.turn_embedding_gate = None
        self.turn_embeddings_withheld = 0
        # No-op on a public box (H23.30): seed_graph() self-gates on
        # NERVA_PUBLIC_PROFILE so the owner's personal facts stay private.
        # H206: what the owner edited or deleted on the map outlives the restart: a deleted
        # starter entity is not seeded again and an edited one is put back as they left it.
        if keeps_its_own_data(self.graph):
            mode = BACKEND
        elif (graph_backend or os.getenv("KNOWLEDGE_GRAPH_BACKEND", "memory")) == "neo4j":
            mode = STAND_IN               # Neo4j was asked for and did not answer
        else:
            mode = NATIVE
        self.graph_edits = GraphEdits(mode=mode)
        seed_graph(self.graph, skip=self.graph_edits.deleted)
        self.graph_edits.restore(self.graph)

    def _init_sqlite(self) -> VectorStore:
        from ..ingestion.embedder import vector_size
        from .provider_check import embeds_as_configured
        from .sqlite_vectors import SQLiteVectorStore

        embedder = self._get_embedder()
        self._embedding_namespace = embedder._cache_identity()
        if not embeds_as_configured(embedder):
            raise ValueError("SQLite recall needs a valid configured embedding destination")
        client = embedder._policy_client()
        dimension = vector_size()
        # A restored profile can have a new cache key. Unauthenticated local models
        # remain comparable by endpoint, model and dimension across that rotation.
        identity = [embedder.backend, embedder.model, str(client.base_url) if client else "", dimension]
        if client and client.headers.get("Authorization"):
            identity.append(self._embedding_namespace)
        namespace = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        return SQLiteVectorStore(self._vector_path, namespace, dimension)

    def _init_qdrant(self) -> VectorStore:
        from ..ingestion.embedder import vector_size
        from .qdrant_store import QdrantVectorStore

        return QdrantVectorStore(url=os.getenv("QDRANT_URL", "http://localhost:6333"), dimension=vector_size())

    #: Why nothing can be stored or found, in the owner's words; None while the sizes match.
    _size_problem: str | None = None

    def vector_problem(self) -> str | None:
        return None if self.vector_backend in (None, "off") else self._size_problem or getattr(self.vectors, "problem", None)

    def _fits(self, vec: list[float]) -> bool:
        """Whether the store takes *vec*. The model's vectors have the wrong size for good, so the
        first one says what to set, in the log and on the memory page."""
        expected = getattr(self.vectors, "dimension", len(vec))
        if len(vec) == expected:
            self._size_problem = None
            return True
        problem = (f"The embedding model gives {len(vec)} numbers per text and search memory is set to {expected}, so "
                   f"nothing is stored or found. Set VECTOR_DIMENSION={len(vec)} and restart Nerva.")
        if problem != self._size_problem:
            logger.error(problem)
        self._size_problem = problem
        return False

    async def close_vectors(self) -> None:
        """Let go of the store's connection when the hub stops."""
        close = getattr(self.vectors, "close", None)
        if callable(close):
            async with self._store_lock:
                await asyncio.to_thread(close)

    def set_checkpoint_manager(self, mgr):
        self._checkpoint_mgr = mgr
        self.conversation._rewind_checkpoint_mgr = mgr
        # The orchestrator binds this manager before checkpoint.initialize(). A
        # rewind is verified only when its own session is addressed, so a bad
        # inactive snapshot cannot stop unrelated sessions from booting.

    def _verified_rewind_document(self, sid):
        cp = getattr(self, "_checkpoint_mgr", None)
        if cp is None or cp._conn is None:
            raise RewindRefused("conversation rewind head unavailable")
        from ..session_continuation import history_identity, rewind_head

        with cp._lock:
            try:
                instance, _legacy = history_identity(cp._conn, sid)
                head = rewind_head(cp._conn, sid)
            except Exception as exc:
                raise RewindRefused("conversation rewind head unavailable") from exc
            try:
                document, digest = persistence.read_snapshot_for_rewind(sid)
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                raise RewindRefused("conversation rewind snapshot unavailable") from exc
        if (head is None or head[0] != instance
                or document.get("instance_id") != instance
                or document.get("rewound") is not True
                or document.get("revision", 0) != head[1]
                or digest != head[2]):
            raise RewindRefused("conversation rewind head unverified")
        from ..foreign_history import status, validate_turn_lineage
        origin = status(cp, sid)
        if origin.tainted:
            if document.get("foreign_history") != {
                    "kind": origin.kind, "source": origin.source, "instance_id": origin.instance_id}:
                raise RewindRefused("foreign lineage changed")
            validate_turn_lineage(cp, sid, document["turns"])
        return document

    def _load_pending_rewind(self, sid, *, activate: bool = True):
        document = self._verified_rewind_document(sid)
        try:
            current = self.conversation.current_session_id
            self.conversation.restore_verified_rewind(sid, document)
            if not activate:
                self.conversation.current_session_id = current
        except (KeyError, ValueError, TypeError) as exc:
            raise RewindRefused("conversation rewind snapshot unavailable") from exc

    def _quarantine_rewind(self, sid):
        self._rewind_inconsistent.add(sid)
        self.conversation.sessions.pop(sid, None)
        self.conversation.pending_rewinds.add(sid)
        self.conversation.invalidate_active_images(sid)

    def _ensure_rewind_ready(self, sid, *, load: bool = True,
                             activate: bool = False):
        """Verify only the addressed session; an invalid one stays quarantined."""
        if sid in getattr(self, "_rewind_inconsistent", ()):
            raise RewindRefused("conversation rewind needs recovery")
        cp = getattr(self, "_checkpoint_mgr", None)
        if cp is None or cp._conn is None:
            if (sid in getattr(self.conversation, "pending_rewinds", ())
                    or sid in getattr(self.conversation, "rewound_sessions", ())):
                raise RewindRefused("conversation rewind head unavailable")
            return
        from ..session_continuation import rewind_head

        try:
            with cp._lock:
                head = rewind_head(cp._conn, sid)
        except Exception as exc:
            raise RewindRefused("conversation rewind head unavailable") from exc
        if head is None:
            if (sid in getattr(self.conversation, "pending_rewinds", ())
                    or sid in getattr(self.conversation, "rewound_sessions", ())):
                self._quarantine_rewind(sid)
                raise RewindRefused("conversation rewind head unavailable")
            return
        try:
            if sid in self.conversation.sessions:
                self._check_rewind_head_before_append(sid)
            elif load:
                self._load_pending_rewind(sid, activate=activate)
            else:
                self._verified_rewind_document(sid)
        except RewindRefused:
            self._quarantine_rewind(sid)
            raise

    async def new_session(
        self, session_id: str = None, *, startup_placeholder: bool = False,
        still_selected: Callable[[], bool] | None = None, select: bool | None = None,
    ) -> str | None:
        async with self._lock, self._selection(select):
            if session_id is not None:
                self._ensure_rewind_ready(session_id)
            sid = await self.conversation.new_session(session_id, still_selected=still_selected)
            if sid is None:
                return None
            if hasattr(self, '_checkpoint_mgr') and self._checkpoint_mgr:
                metadata = {"startup_placeholder": True} if startup_placeholder else None
                self._checkpoint_mgr.create_session_record(sid, metadata=metadata)
                self._bind_history_instance(sid)
            return sid

    @asynccontextmanager
    async def _selection(self, select: bool | None = None):
        """H435: opening a conversation makes it the hub's current one only for the owner's
        side. *select* overrides what the turn in flight says. Caller holds ``_lock``."""
        from ..session_access import may_select

        before = self.conversation.current_session_id
        try:
            yield
        finally:
            if not (may_select() if select is None else select):
                self.conversation.current_session_id = before

    async def resume_session(self, session_id: str) -> bool:
        async with self._lock, self._selection():
            if session_id in getattr(self.conversation, "evicted", ()):
                await self.conversation.reload_evicted(session_id)
            self._ensure_rewind_ready(session_id, activate=True)
            manager = getattr(self, "_checkpoint_mgr", None)
            if manager is not None and manager._conn is not None:
                from types import SimpleNamespace

                from ..foreign_history import ForeignHistoryRefused
                from ..foreign_history import status as foreign_status
                from ..session_continuation import (
                    ContinuationRefused,
                    ContinuationStore,
                    _load_locked,
                )
                try:
                    imported = foreign_status(manager, session_id).tainted
                except ForeignHistoryRefused as exc:
                    raise ContinuationRefused(exc.reason, exc.status) from exc
                if imported or ContinuationStore(manager).seed(session_id) is not None:
                    async with self.conversation._lock:
                        _load_locked(SimpleNamespace(memory=self, checkpoints=manager), session_id)
                        self.conversation.current_session_id = session_id
                        return True
            try:
                resumed = await self.conversation.resume_session(session_id)
            except UnverifiedRewind:
                try:
                    self._load_pending_rewind(session_id)
                except RewindRefused:
                    self._quarantine_rewind(session_id)
                    raise
                resumed = True
            if resumed and session_id in self.conversation.rewound_sessions:
                self._check_rewind_head_before_append(session_id)
            return resumed

    def _open_record(self, sid):
        """H435: a conversation a door starts by simply speaking in it (an API key's) gets its
        row before its first message is stored, as every other one does. Without the row the
        stored messages carried no identity, and no search or reader could vouch for them."""
        manager = getattr(self, "_checkpoint_mgr", None)
        if (manager is None or manager._conn is None or not self.conversation.persist
                or sid in self.conversation.instances or self.conversation.sessions.get(sid)):
            return
        if not (persistence.memory_dir() / f"{sid}.json").exists():
            manager.create_session_record(sid)

    def _bind_history_instance(self, sid):
        manager = getattr(self, '_checkpoint_mgr', None)
        if manager is None or manager._conn is None:
            return
        from ..session_continuation import ContinuationRefused, history_identity
        try:
            with manager._lock:
                instance, legacy = history_identity(manager._conn, sid)
        except ContinuationRefused:
            return  # Existing ordinary session semantics remain; explicit continuation refuses.
        known = self.conversation.instances.get(sid)
        if known == instance or (known is None and (legacy or not self.conversation.sessions.get(sid))):
            self.conversation.instances[sid] = instance

    def _check_rewind_head_before_append(self, sid):
        """A resumed stale process cannot write over a durable rewind."""
        cp = getattr(self, "_checkpoint_mgr", None)
        if cp is None or cp._conn is None:
            return
        from ..session_continuation import rewind_head

        with cp._lock:
            head = rewind_head(cp._conn, sid)
        if head is None:
            if sid in self.conversation.rewound_sessions:
                raise RewindRefused("conversation rewind head unavailable")
            return
        rows = [turn.to_dict() for turn in self.conversation.sessions.get(sid, [])]
        try:
            document, digest = persistence.read_snapshot_for_rewind(sid)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise RewindRefused("conversation rewind head unavailable") from exc
        if (self.conversation.instances.get(sid) != head[0]
                or document.get("instance_id") != head[0]
                or document.get("rewound") is not True
                or document.get("revision", 0) != self.conversation.revisions.get(sid, 0)
                or document["turns"] != rows
                or document.get("revision", 0) != head[1]
                or digest != head[2]):
            raise RewindRefused("conversation changed after rewind")

    async def add_turn(self, session_id: str, role: str, content: str, agent_id: str = None,
                       channel: str = None, tools: list[str] | None = None,
                       media: dict | None = None, model_calls: list[dict] | None = None,
                       tool_activity: dict | None = None, reply_usage: dict | None = None,
                       contributors: list[str] | None = None, exchange: str | None = None):
        if run_abandoned(session_id):
            # H061: a step left behind by a turn the hub ended; the conversation went on.
            raise TurnAbandoned("this turn was ended and no longer owns its conversation")
        async with self._lock:
            if session_id in getattr(self.conversation, "evicted", ()):
                await self.conversation.reload_evicted(session_id)
            self._ensure_rewind_ready(session_id)
            imported = False
            manager = getattr(self, "_checkpoint_mgr", None)
            if manager is not None and manager._conn is not None:
                from ..foreign_history import ForeignHistoryRefused, status_locked
                from ..session_continuation import ContinuationRefused
                with manager._lock:
                    continued = manager._conn.execute(
                        "SELECT 1 FROM session_continuations WHERE session_id=?", (session_id,)
                    ).fetchone()
                    try:
                        imported = status_locked(manager._conn, session_id).tainted
                    except ForeignHistoryRefused as exc:
                        raise ContinuationRefused(exc.reason, exc.status) from exc
                if continued is not None or imported:
                    if imported and not self.conversation.persist:
                        from ..foreign_history import ForeignHistoryRefused
                        raise ForeignHistoryRefused("foreign_history_requires_persistence")
                    from types import SimpleNamespace

                    from ..session_continuation import _load_locked
                    async with self.conversation._lock:
                        _load_locked(SimpleNamespace(memory=self, checkpoints=manager), session_id)
            self._open_record(session_id)
            self._bind_history_instance(session_id)
            self._check_rewind_head_before_append(session_id)
            if manager is not None:
                # H435: who is behind this message, known before its text is stored.
                from ..session_access import record
                await asyncio.to_thread(record, manager, session_id, channel)
            if tool_activity is not None and (role != "assistant" or imported or _EMBED_UNTRUSTED.get() or _turn_untrusted()
                    or session_id in self.conversation.foreign_origins):
                tool_activity = None
            try:
                # H443: the channel rides along to the write guard.
                extra = {"channel": channel} if channel else {}
                if contributors is not None:
                    extra["contributors"] = contributors
                if exchange is not None:
                    extra["exchange"] = exchange
                if tools or media is not None or model_calls or tool_activity is not None:
                    append_receipt = await self.conversation.add_turn(
                        session_id, role, content, agent_id,
                        **({"tools": tools} if tools else {}),
                        **({"media": media} if media is not None else {}),
                        **({"model_calls": model_calls} if model_calls else {}),
                        **({"reply_usage": reply_usage} if model_calls and reply_usage and not imported else {}),
                        **({"tool_activity": tool_activity} if tool_activity is not None else {}), **extra)
                else:
                    append_receipt = await self.conversation.add_turn(
                        session_id, role, content, agent_id, **extra)
            except persistence.RewindPersistenceError as exc:
                if exc.inconsistent:
                    self._quarantine_rewind(session_id)
                if imported:
                    raise
                raise RewindRefused("conversation rewind append not persisted") from exc

            if hasattr(self, '_checkpoint_mgr') and self._checkpoint_mgr:
                turn_count = len(self.conversation.sessions.get(session_id, []))
                self._checkpoint_mgr.update_session(session_id, turn_count=turn_count)
                if role == "user" and channel == "telegram":
                    self._checkpoint_mgr.note_telegram(session_id)   # D45

        # Long-term recall: embed the turn into the vector store so it can be
        # retrieved later via fused recall. Opt-in (MEMORY_EMBED_TURNS) and never
        # allowed to break the turn — remember() degrades to a no-op on failure.
        # H443: what a hub command answered ("commands") is a screen the owner asked for, not
        # something said here, and may show text from elsewhere: it is never indexed.
        if self.embed_turns and not imported and agent_id != "commands" and content and content.strip():
            metadata = {
                "role": role, "agent": agent_id, "session": session_id,
            }
            if TURN_MARK.get():
                metadata["turn_ref"] = TURN_MARK.get()
            if channel:
                origin = origin_for_channel(channel)
                metadata.update({"channel": channel, "origin": origin})
                if role == "user" and origin == INBOUND_ACTION_ORIGIN:
                    metadata = taint.mark(metadata, source=f"inbound:{channel}")
            if not taint.is_tainted(metadata) and (_EMBED_UNTRUSTED.get() or _turn_untrusted()):
                # H443: whatever an untrusted turn (a channel's, a guest's, one that read
                # web text, a flagged recall or a file) puts here — its reply included —
                # is not the owner's word, and the queue below leaves it out of the index.
                metadata = taint.mark(metadata, source="turn:untrusted")
            elif role != "user" and not self._conversation_clean(session_id):
                # H443: the model wrote this after reading a conversation that untrusted text
                # entered earlier, and may repeat it. The owner's own message does not.
                metadata = taint.mark(metadata, source="conversation:unclean")
            if media is not None:
                # H586: an image turn carries the model's reading of an image (text in an
                # image is attacker-controllable), so it is not indexed by itself either.
                metadata = taint.mark(metadata, source="external:image")
            self._queue_turn_embedding(content, metadata)
        return append_receipt

    async def prepare_rollback_rewind(self, session_id: str, expected_instance_id: str,
                                      expected_clock) -> RollbackRewindTicket:
        """Pin the current last user exchange before an authorized file restore.

        The selected filesystem checkpoint may be older; it does not select a chat turn.
        The root-owned command must hold the session turn lease and intercept before
        appending the `/rollback` command itself.
        """
        from ..session_continuation import ContinuationStore, history_identity

        async with self._lock, self.conversation._lock:
            cp = getattr(self, "_checkpoint_mgr", None)
            if (cp is None or cp._conn is None or not self.conversation.persist
                    or session_id in self._rewind_inconsistent
                    or type(expected_instance_id) is not str or not expected_instance_id):
                raise RewindRefused("conversation rewind unavailable")
            self._ensure_rewind_ready(session_id)
            current_clock = cp.clock_snapshot(session_id)
            if (current_clock is None or current_clock != expected_clock
                    or current_clock.instance_id != expected_instance_id):
                raise RewindRefused("conversation clock changed")
            with cp._lock:
                try:
                    instance, _legacy = history_identity(cp._conn, session_id)
                except Exception as exc:
                    raise RewindRefused("conversation identity changed") from exc
            turns = self.conversation.sessions.get(session_id)
            if (instance != expected_instance_id or turns is None
                    or self.conversation.instances.get(session_id) != instance):
                raise RewindRefused("conversation instance changed")
            rows = [turn.to_dict() for turn in turns]
            cut = next((i for i in range(len(rows) - 1, -1, -1)
                        if rows[i].get("role") == "user"), None)
            if cut is None:
                raise RewindRefused("no current user exchange")
            expected_missing = False
            try:
                snapshot, digest = persistence.read_snapshot_for_rewind(session_id)
            except FileNotFoundError:
                # A new continuation may still live only in its immutable seed.
                # This is a read-only preparation; commit creates the first JSON head.
                from ..foreign_history import seed as foreign_seed
                seed = foreign_seed(cp, session_id, recovery=True) or ContinuationStore(cp).seed(session_id)
                if seed is None or seed != rows:
                    raise RewindRefused("conversation snapshot unavailable") from None
                snapshot = {"session_id": session_id, "turns": seed,
                            "instance_id": instance, "revision": 0}
                origin = self.conversation.foreign_origins.get(session_id)
                if origin is not None:
                    snapshot["foreign_history"] = {"kind": origin.kind, "source": origin.source,
                                                   "instance_id": origin.instance_id}
                digest = ""
                expected_missing = True
            except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
                raise RewindRefused("conversation snapshot unavailable") from exc
            revision = self.conversation.revisions.get(session_id, 0)
            if (snapshot.get("instance_id") != instance or snapshot.get("revision", 0) != revision
                    or snapshot["turns"] != rows):
                raise RewindRefused("conversation snapshot changed")
            ticket = RollbackRewindTicket(
                secrets.token_urlsafe(24), session_id, instance, expected_clock,
                revision, digest, _turn_digest(rows), cut, len(rows) - cut,
                expected_missing,
            )
            self._rollback_tickets[ticket.nonce] = ticket
            return ticket

    async def discard_rollback_rewind(self, ticket: RollbackRewindTicket) -> bool:
        """Release an exact unused ticket without changing the conversation."""
        async with self._lock:
            if (type(ticket) is not RollbackRewindTicket
                    or self._rollback_tickets.get(ticket.nonce) is not ticket):
                return False
            del self._rollback_tickets[ticket.nonce]
            return True

    async def commit_rollback_rewind(self, ticket: RollbackRewindTicket, *, authorize=None) -> RollbackRewindResult:
        """Commit a prepared suffix, rechecking optional authority after async locks."""
        from ..session_continuation import history_identity, identity

        async with self._lock, self.conversation._lock:
            # A caller's earlier approval may have been revoked while either
            # lock was occupied. This synchronous check precedes every write,
            # outside the checkpoint's non-reentrant lock (the guard may read it).
            if authorize is not None and authorize() is not True:
                raise RewindRefused("Undo authority changed")
            if (type(ticket) is not RollbackRewindTicket
                    or self._rollback_tickets.pop(ticket.nonce, None) is not ticket):
                raise RewindRefused("conversation rewind ticket unavailable")
            sid = ticket.session_id
            cp = getattr(self, "_checkpoint_mgr", None)
            turns = self.conversation.sessions.get(sid)
            if (cp is None or cp._conn is None or turns is None
                    or sid in self._rewind_inconsistent
                    or self.conversation.instances.get(sid) != ticket.instance_id
                    or self.conversation.revisions.get(sid, 0) != ticket.revision):
                raise RewindRefused("conversation changed before rewind")
            rows = [turn.to_dict() for turn in turns]
            if (_turn_digest(rows) != ticket.tail_digest or ticket.cut_index >= len(rows)
                    or rows[ticket.cut_index].get("role") != "user"):
                raise RewindRefused("conversation tail changed")
            prefix = rows[:ticket.cut_index]
            try:
                # H640: from here on the append log holds undone messages it does not mark.
                earlier_turns.settle(sid, ticket.instance_id, cp, window=rows, mark=True)
            except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
                raise RewindRefused("conversation rewind not persisted") from exc
            previous = None
            new_digest = None
            replaced = False
            with cp._lock, persistence.session_snapshot_lock(sid):
                try:
                    conn = cp._conn
                    conn.execute("BEGIN IMMEDIATE")
                    bound, _legacy = history_identity(conn, sid)
                    clock = conn.execute(
                        "SELECT birth_at,revision,rebuilt_at,instance_id FROM session_clock "
                        "WHERE session_id=?", (sid,),
                    ).fetchone()
                    if (bound != ticket.instance_id
                            or identity(conn, sid) != (
                                ticket.clock.started_at, ticket.clock.instance_id)
                            or clock is None or clock[1] != ticket.clock.revision
                            or clock[2] != ticket.clock.rebuilt_at.isoformat()
                            or clock[3] != ticket.instance_id):
                        raise RewindRefused("conversation clock changed")
                    previous, new_digest = persistence.replace_memory_if_current(
                        sid, instance_id=ticket.instance_id, revision=ticket.revision,
                        digest=ticket.snapshot_digest, turns=prefix, already_locked=True,
                        expected_missing=ticket.expected_missing,
                        foreign_origin=self.conversation.foreign_origins.get(sid),
                    )
                    replaced = True
                    conn.execute(
                        "INSERT INTO session_history_rewinds "
                        "(session_id,instance_id,revision,snapshot_sha256) VALUES(?,?,?,?) "
                        "ON CONFLICT(session_id) DO UPDATE SET instance_id=excluded.instance_id,"
                        "revision=excluded.revision,snapshot_sha256=excluded.snapshot_sha256",
                        (sid, ticket.instance_id, ticket.revision + 1, new_digest),
                    )
                    conn.execute("UPDATE sessions SET turn_count=? WHERE id=? AND instance_id=?",
                                 (len(prefix), sid, ticket.instance_id))
                    conn.commit()
                except Exception as exc:
                    conn.rollback()
                    if replaced and not persistence.restore_memory_if_current(
                            sid, digest=new_digest, previous=previous, already_locked=True):
                        self._rewind_inconsistent.add(sid)
                        raise RewindRefused("conversation rewind needs recovery") from exc
                    raise RewindRefused("conversation rewind not persisted") from exc
            # H574: the rewound turns leave the session-search index, outside the locks.
            persistence.reindex_session(sid)
            self.conversation.sessions[sid] = turns[:ticket.cut_index]
            self.conversation.revisions[sid] = ticket.revision + 1
            self.conversation.rewound_sessions.add(sid)
            self.conversation._dirty.add(sid)
            self.conversation.invalidate_active_images(sid)
            # Cancel only queued session embeddings by epoch; no provider operation.
            self._session_epochs[sid] = self._session_epochs.get(sid, 0) + 1
            return RollbackRewindResult(ticket.removed_turns, ticket.revision + 1)

    def _conversation_clean(self, session_id: str) -> bool:
        """H443 — the hub's answer (``ConversationMemory.clean_check``); a memory with no
        hub around it keeps no such list. A check that fails says no."""
        source_clean = _EMBED_SOURCE_CLEAN.get()
        if source_clean is not None:
            return source_clean is True
        check = getattr(self.conversation, "clean_check", None)
        if check is None:
            return True
        try:
            return check(session_id) is True
        except Exception:
            logger.warning("the conversation's standing could not be read; its reply is not indexed", exc_info=True)
            return False

    _EMBED_BACKLOG_MAX = 256

    def _queue_turn_embedding(self, content: str, metadata: dict) -> None:
        """Embed and store one turn in the background, after every earlier one (H428).

        The turn never waits on the embedder or the vector store: a hung backend
        cannot stall the conversation, only delay long-term memory. Past the backlog
        cap a turn is not embedded, with a warning, instead of piling up.

        H443: a turn of untrusted origin, or a reply in a conversation that is not clean
        (``add_turn`` marks both), is never indexed by
        itself, whatever ``memory.write_approval`` says: nobody approved it. It stays in
        the chat history and is counted.
        """
        if taint.is_tainted(metadata):
            self.turn_embeddings_untrusted += 1
            return
        if self._embed_closed:
            # H426: the hub's stop has drained this queue. The turn's transcript is saved;
            # its recall copy is refused and counted, never written after the drain.
            state = self.shutdown_drain_state
            if state is not None:
                state["refused_late"] = state.get("refused_late", 0) + 1
            logger.warning("turn embedding refused: the hub is stopping; the turn stays in the "
                           "chat history, but recall will not find it")
            return
        if len(self._embed_pending) >= self._EMBED_BACKLOG_MAX:
            logger.warning("turn embedding skipped: %d earlier turns still waiting on the embedder",
                           len(self._embed_pending))
            return
        loop = asyncio.get_running_loop()
        previous = self._embed_tail
        if previous is not None and (previous.done() or previous.get_loop() is not loop):
            previous = None
        generation = self._embed_generation
        epoch = self._session_epochs.get(metadata.get("session"), 0)

        async def _write() -> None:
            if previous is not None:
                await asyncio.wait({previous})
            try:
                if self._embedding_stale(generation, metadata, epoch):
                    return
                gate = self.turn_embedding_gate
                if gate is not None and await asyncio.to_thread(gate) is not False:
                    # H424: the owner approves every memory write. A turn nobody approved
                    # is neither sent to the embedder nor stored; the chat history has it.
                    self.turn_embeddings_withheld += 1
                    return
                vector = await self.embed(content)
                await self._store_remembered(content, vector, metadata=metadata, generation=generation,
                                             epoch=epoch)
            except Exception:
                logger.warning("turn embedding failed", exc_info=True)

        task = loop.create_task(_write())
        self._embed_tail = task
        self._embed_pending.add(task)
        task.add_done_callback(self._embed_pending.discard)

    async def flush_embeddings(self) -> None:
        """Wait for every queued turn embedding (tests, shutdown)."""
        loop = asyncio.get_running_loop()
        while pending := {task for task in self._embed_pending if task.get_loop() is loop}:
            await asyncio.wait(pending)

    def discard_pending_embeddings(self) -> None:
        """A purge: every turn embedding queued before now is dropped, not stored."""
        self._embed_generation += 1

    async def drain_embeddings(self, budget: float) -> dict:
        """H426 — the stop's drain of the turn-embedding queue: bounded, then accounted for.

        The queue closes first, so nothing queued from now on is written after the drain
        (``_queue_turn_embedding`` refuses and counts it). Every write already queued gets
        at most *budget* seconds to land in the store, oldest first. Whatever has not
        landed by then is dropped like a purge's (a write already inside the store may
        still complete) and counted, with a warning. Returns a copy of
        ``shutdown_drain_state``; ``reopen_embeddings`` undoes the closing.
        """
        previous = self.shutdown_drain_state if self._embed_closed else None
        self._embed_closed = True
        loop = asyncio.get_running_loop()
        pending = {task for task in self._embed_pending if task.get_loop() is loop}
        state = self.shutdown_drain_state = {
            "status": "draining", "queued": len(pending), "abandoned_writes": 0,
            "refused_late": previous.get("refused_late", 0) if previous else 0,
        }
        left = set()
        if pending:
            _done, left = await asyncio.wait(pending, timeout=max(0.0, float(budget)))
        if left:
            self.discard_pending_embeddings()
            state.update(status="timed_out", abandoned_writes=len(left))
            logger.warning("shutdown: %d of %d queued turn embedding(s) did not land within %.1fs "
                           "and are dropped (a write already inside the store may still complete); "
                           "those turns stay in the chat history, but recall will not find them",
                           len(left), len(pending), budget)
        else:
            state["status"] = "drained"
            if pending:
                logger.info("shutdown: all %d queued turn embedding(s) finished", len(pending))
        return dict(state)

    def reopen_embeddings(self) -> None:
        """H426 — the hub's channels start again: turns are embedded again."""
        self._embed_closed = False

    async def turn_copies(self, marks: list[str]) -> list[dict]:
        """H425 — what search memory keeps of these turns (``TURN_MARK``): in the store in use, and in
        this profile's own file while another one is in use. Raises when the store does not answer:
        a review names the exact records."""
        async with self._store_lock:
            return await asyncio.to_thread(self._turn_copies, marks)

    def _turn_copies(self, marks: list[str]) -> list[dict]:
        from .sqlite_vectors import marked

        copies = [{"store": "sqlite", "id": record_id, "metadata": kept}
                  for record_id, kept in marked(self._vector_path, marks)]
        for mark in marks if self.vector_backend in ("memory", "qdrant") else ():
            found = self.vectors.records_where("turn_ref", mark)
            if found is None:
                raise OSError("the search store does not answer")
            copies += [{"store": self.vector_backend, "id": row["id"], "metadata": row["metadata"]} for row in found]
        return copies

    async def forget_turns(self, marks: list[str]) -> None:
        """Take those copies out, and one that still waits to be made. Raises while a store holds any."""
        from .sqlite_vectors import marked

        self._forgotten_turns.update(marks)

        def forget():
            for copy in self._turn_copies(marks):
                if copy["store"] != "sqlite":
                    self.vectors.remove_verified(copy["id"])
            marked(self._vector_path, marks, remove=True)
            if self._turn_copies(marks):
                raise OSError("search memory still holds a copy")

        async with self._store_lock:
            await asyncio.to_thread(forget)

    def _embedding_stale(self, generation: int | None, metadata: dict | None, epoch: int | None) -> bool:
        """A purge, or a delete of the turn or its session, ran since the embedding was queued."""
        if (metadata or {}).get("turn_ref") in self._forgotten_turns:
            return True
        if generation is not None and generation != self._embed_generation:
            return True
        return epoch is not None and self._session_epochs.get((metadata or {}).get("session"), 0) != epoch

    async def forget_session_embeddings(self, session_id: str) -> int:
        """H218 — a permanent session delete: every stored turn embedding of the session
        leaves the vector store, and one still queued for it is never stored. How many were
        removed; raises when the store could not remove them."""
        self._session_epochs[session_id] = self._session_epochs.get(session_id, 0) + 1
        async with self._store_lock:
            removed = await asyncio.to_thread(self.vectors.remove_where, "session", session_id)
            if self.vector_backend != "sqlite":
                # Deleting a session must also work while the profile's disk index is off.
                from .sqlite_vectors import remove_session
                removed += await asyncio.to_thread(remove_session, self._vector_path, session_id)
            return removed

    async def session_embeddings(self, session_id: str) -> list[dict] | None:
        """H141 — the turn embeddings :meth:`forget_session_embeddings` would remove, for
        the copy an undo restores from; None when the store cannot list them."""
        try:
            async with self._store_lock:
                return await asyncio.to_thread(self.vectors.records_where, "session", session_id)
        except Exception:
            logger.warning("turn embeddings could not be copied before a delete", exc_info=True)
            return None

    async def restore_session_embeddings(self, session_id: str, records: list[dict]) -> int:
        """H141 — store a deleted session's embeddings again, each with the metadata (and
        the trust marks) it had; how many the store now holds."""
        restored = 0
        for record in records:
            if record["metadata"].get("session") != session_id or len(record["vector"]) != self.vectors.dimension:
                continue
            restored += bool(await self.store_embedding(record["id"], record["vector"], record["metadata"]))
        return restored

    async def get_context(self, session_id: str, last_n: int = 10) -> str:
        async with self._lock:
            self._ensure_rewind_ready(session_id)
            return await self.conversation.get_context(session_id, last_n)

    async def get_history(self, session_id: str, last_n: int = None,
                          *, include_board_sources: bool = False) -> list[dict]:
        async with self._lock:
            self._ensure_rewind_ready(session_id)
            return await self.conversation.get_history(session_id, last_n,
                                                       include_board_sources=include_board_sources)

    async def update_agent_context(self, agent_id: str, key: str, value):
        async with self._lock:
            if agent_id not in self.agent_contexts:
                self.agent_contexts[agent_id] = {}
            self.agent_contexts[agent_id][key] = value

    async def get_agent_context(self, agent_id: str) -> dict:
        async with self._lock:
            return self.agent_contexts.get(agent_id, {})

    def _get_embedder(self):
        """SQLite needs the embedding identity at startup. Other stores load on first use.

        H7.4: Embedder.from_env() now provides a non-None cache_dir by default,
        so the embedder always has an active disk cache for recall queries."""
        if self._embedder is None:
            from ..ingestion.embedder import Embedder
            self._embedder = Embedder.from_env()
        return self._embedder

    async def embed(self, text: str) -> Optional[list[float]]:
        """Embed text for recall. Returns None for empty input or on failure
        (caller degrades to keyword/graph-only retrieval)."""
        if self.vector_backend in (None, "off") or not text or not text.strip():
            return None
        try:
            if self.vector_backend == "sqlite":
                return await asyncio.to_thread(self._get_embedder().embed, text,
                                               required_namespace=self._embedding_namespace)
            return await asyncio.to_thread(self._get_embedder().embed, text)
        except Exception as e:  # never let embedding break a request
            logger.warning(f"embed failed: {e}")
            return None

    def vector_review_destination(self) -> tuple[str, dict]:
        """Bind a pending write to its configured stores without embedding any text."""
        from urllib.parse import urlsplit

        def host(url):
            parsed = urlsplit(url)
            return f"{parsed.hostname or 'unknown'}:{parsed.port or (443 if parsed.scheme == 'https' else 80)}"

        if self.vector_backend in (None, "off"):
            raise ValueError("vector memory is off or unavailable")
        embedder = self._get_embedder()
        client = embedder._policy_client() if embedder.backend in ("ollama", "lmstudio") else None
        endpoint = str(getattr(client, "base_url", "") or getattr(embedder, "base_url", "") or "")
        remote = getattr(self.vectors, "url", "")
        identity = [embedder.backend, embedder.model, endpoint, type(self.vectors).__name__,
                    remote, getattr(self.vectors, "collection", ""), self.vectors.dimension]
        store = (f"Qdrant at {host(remote)}" if remote else
                 "temporary memory (cleared when the hub stops)")
        if self.vector_backend == "sqlite":
            if embedder._cache_identity() != self._embedding_namespace:
                raise ValueError("embedding destination changed")
            identity.extend([str(self._vector_path), self.vectors.namespace])
            store = "SQLite in this profile (kept after restart)"
        digest = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        provider = embedder.backend if not client else f"{embedder.backend} at {host(endpoint)}"
        return digest, {"store": store, "embedding": provider}

    async def change_vector(self, record_id: str, revision: str, text: str | None) -> str | None:
        """Correct (or delete, without a text) one record of a store that keeps memory, as it was
        reviewed. None once it is done, else why it was refused; raises when the store failed."""
        from .provider_check import KEPT

        if self.vector_backend not in KEPT or not revision:
            return "stale"
        vector = None
        generation = self._embed_generation
        if text is not None:
            # Check the profile before sending replacement text to its embedder.
            if not await asyncio.to_thread(self.vectors.is_current, record_id, revision):
                return "stale"
            vector = await self.embed(text)
            if vector is None:
                return "no_embedding"
        async with self._store_lock:
            if generation != self._embed_generation:
                return "stale"
            write = asyncio.create_task(asyncio.to_thread(
                self.vectors.change_if_current, record_id, revision, text=text, vector=vector))
            try:
                changed = await asyncio.shield(write)
            except asyncio.CancelledError:
                # Keep the lock until the worker finishes, before recall is invalidated.
                await write
                raise
            return None if changed else "stale"

    async def remembered_matches(self, record_id: str, text: str, metadata: dict) -> bool:
        """A degraded remote store can return from add without keeping the record."""
        async with self._store_lock:
            row = await asyncio.to_thread(self.vectors.get, record_id)
        return bool(row and row.id == record_id and row.metadata.get("text") == text
                    and all(k in row.metadata and row.metadata[k] == v for k, v in metadata.items()))

    async def remember(self, text: str, record_id: str = None, metadata: dict = None) -> Optional[str]:
        """Embed `text` and store it in the vector store for later recall.
        Returns the record id, or None if it could not be embedded/stored.

        Like a turn embedding it carries the purge generation it started under
        (H428): a purge that runs while it is being embedded wins."""
        generation = self._embed_generation
        vec = await self.embed(text)
        return await self._store_remembered(text, vec, record_id=record_id, metadata=metadata,
                                            generation=generation)

    async def _store_remembered(self, text: str, vec: Optional[list[float]], *, record_id: str = None,
                                metadata: dict = None, generation: int | None = None,
                                epoch: int | None = None) -> Optional[str]:
        if vec is None:
            return None
        if not self._fits(vec):
            return None
        rid = record_id or f"mem-{uuid.uuid4().hex[:12]}"
        meta = dict(metadata or {})
        meta.setdefault("text", text)
        meta.setdefault("created_at", time.time())  # CDX-7: real age provenance on later recall
        stored = await self.store_embedding(rid, vec, meta, generation=generation, epoch=epoch)
        return rid if stored else None

    async def recall(self, query_text: str, top_k: int = 10, keyword: str = None) -> list:
        """Fused recall (vector ⊕ graph) for a natural-language query. Embeds the
        query, then runs RRF fusion; falls back to keyword/graph if embedding fails.

        H435: a remembered message is a copy of a conversation and has the same readers, so
        a guest's turn (its prompt or its ``search_memory`` call) gets none of the owner's."""
        from ..session_access import reader_hits

        embedding = await self.embed(query_text)
        if embedding is not None and not self._fits(embedding):
            embedding = None                # the words and the facts still find what they can
        hits = await self.hybrid_search(
            embedding=embedding,
            keyword=keyword if keyword is not None else query_text,
            top_k=top_k,
        )
        return await asyncio.to_thread(reader_hits, getattr(self, "_checkpoint_mgr", None), hits)

    async def store_embedding(self, record_id: str, vector: list[float], metadata: dict = None, *,
                              generation: int | None = None, epoch: int | None = None) -> bool:
        if self.vector_backend in (None, "off"):
            return False
        # Offload to a thread: with a networked backend (Qdrant) vectors.add is a
        # blocking httpx call that would otherwise stall the whole event loop for
        # every embedded turn. The store lock serialises vector-store access.
        async with self._store_lock:
            # A queued turn embedding re-checks its generation under the lock, right
            # before the write: a purge (or a delete of its session) that ran while it
            # was being embedded wins.
            if self._embedding_stale(generation, metadata, epoch):
                return False
            await asyncio.to_thread(self.vectors.add, record_id, vector, metadata)
            if self._embedding_stale(generation, metadata, epoch):
                # A purge gave up waiting for this lock (a backend slower than its
                # bounded wait) and wiped while the write was still inside the store:
                # take the record back out. The lock is still held, so no search saw it.
                try:
                    await asyncio.to_thread(self.vectors.remove_verified, record_id)
                except Exception:
                    logger.error("a write that landed after a purge could not be removed (%s)",
                                 record_id, exc_info=True)
                return False
            return True

    async def search_similar(self, query: list[float], k: int = 5) -> list[dict]:
        async with self._store_lock:
            return await asyncio.to_thread(self.vectors.search, query, k)

    async def hybrid_search(self, embedding: list[float] = None, keyword: str = None,
                            top_k: int = 10) -> list:
        """Fuse vector similarity + knowledge-graph hits + the facts true now (H447) via
        Reciprocal Rank Fusion (H5.14). Returns a ranked list of `fusion.FusedHit`."""
        from .fusion import HybridRetriever
        async with self._store_lock:
            retriever = HybridRetriever(
                self.vectors, self.graph, self.facts,
                k=getattr(self, "fusion_k", 60),
                vector_weight=getattr(self, "fusion_vector_weight", 1.0),
                graph_weight=getattr(self, "fusion_graph_weight", 1.0),
            )
            # retrieve() drives blocking vector+graph I/O (Qdrant/Neo4j httpx);
            # run it off the event loop so a slow backend can't freeze all sessions.
            return await asyncio.to_thread(
                retriever.retrieve, embedding=embedding, keyword=keyword, top_k=top_k
            )

    async def clear(self, session_id: str = None):
        from ..chat_reconnect import cancel

        await cancel(session_id)
        async with self._lock:
            if session_id:
                await self.conversation.clear(session_id)
            else:
                await self.conversation.clear()
            cp = getattr(self, "_checkpoint_mgr", None)
            if cp is not None and getattr(cp, "_conn", None) is not None:
                from .interrupted import clear
                await asyncio.to_thread(clear, cp, session_id)

    def _vector_count(self) -> Optional[int]:
        """Number of stored vectors, or None if the backend could not be reached.

        BLOCKING with a networked backend: `QdrantVectorStore.__len__` first calls
        `_ensure_collection()` (a GET, then possibly a PUT) and then POSTs
        `/points/count`, all on a synchronous httpx client. `_collection_ready` is
        only set on success, so while Qdrant is down it is re-probed on every call.

        None rather than 0 on failure: zero is a claim ("nothing is stored"), and
        the caller renders it as one.
        """
        if self.vector_backend is None:
            return None
        try:
            return len(self.vectors)
        except Exception:
            logger.warning("vector store unreachable — reporting an unknown count",
                           exc_info=True)
            return None

    async def get_session_stats(self) -> dict:
        # Off the event loop AND outside the lock. This was a plain `len(self.vectors)`
        # inside `async with self._lock` — its three neighbours above all wrap the same
        # store in `asyncio.to_thread` with comments about exactly this hazard, and this
        # one was missed. With Qdrant unreachable it blocked the whole event loop for up
        # to three 10s httpx timeouts per call, so every other in-flight request —
        # including ones that touch no memory at all — appeared to hang. Holding the
        # lock across it would additionally queue every other memory operation behind a
        # dead backend.
        vectors = await asyncio.to_thread(self._vector_count)
        async with self._lock:
            return {
                # H061: a session let out of memory is still one of the hub's sessions.
                "sessions": len(self.conversation.sessions) + len(self.conversation.evicted),
                "current_session": self.conversation.current_session_id,
                "total_turns": (sum(len(t) for t in self.conversation.sessions.values())
                                + sum(self.conversation.evicted.values())),
                "vectors": vectors,
                "agent_contexts": list(self.agent_contexts.keys()),
            }

    async def add_fact(self, name: str, entity_type: str = None, properties: dict = None, source: str = None, relation: str = None, target: str = None) -> bool:
        """Add a fact to the knowledge graph. Supports entity or relation creation."""
        async with self._store_lock:
            if source and relation and target:
                ok = self.graph.add_relation(source, relation, target, properties)
            elif name and entity_type:
                ok = self.graph.add_entity(name, entity_type, properties)
            else:
                return False
            return ok

    async def query_facts(self, cypher: str, params: dict = None) -> list[dict]:
        """Run a Cypher query against the knowledge graph."""
        async with self._store_lock:
            return self.graph.query(cypher, params)

    async def get_entity_info(self, name: str) -> Optional[dict]:
        """Get entity info from the knowledge graph."""
        async with self._store_lock:
            entity = self.graph.get_entity(name)
            if entity:
                entity["relations"] = self.graph.get_relations(name)
            return entity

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
from collections.abc import Callable, Collection
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..action_origin import INBOUND_ACTION_ORIGIN, origin_for_channel
from ..persistence.shared_file import reading
from ..security import taint
from ..security.store_scrub import scrub_stored_text
from ..turn_runtime import TurnAbandoned, run_abandoned
from . import earlier_turns, persistence
from .conversation import ConversationMemory, PendingTurn, UnverifiedRewind
from .graph import KnowledgeGraph, create_graph, keeps_its_own_data
from .graph_edits import BACKEND, NATIVE, STAND_IN, GraphEdits
from .provider_check import KEPT, STORES, named_in_the_environment, why_not
from .providers import (
    EVERYTHING,
    Beside,
    DeletedLater,
    Places,
    give_up,
    leaves_this_computer,
    left_behind,
    marked_left,
    settle_left,
)
from .providers import provider as memory_provider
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


def _configured_vector_backend() -> tuple[str, str]:
    from .provider_check import next_start

    return next_start()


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

        self._chosen_by = "code"
        if vector_backend is None:
            vector_backend, self._chosen_by = _configured_vector_backend()
        chosen = memory_provider(vector_backend)
        if self._chosen_by == "VECTOR_BACKEND" and named_in_the_environment() not in STORES:
            self._unknown_store = why_not("environment")          # off, and never another store in its place
            logger.error(self._unknown_store)
        self.vector_backend = chosen.name if chosen else "off"
        self._places = Places()              # the services that hold texts of this profile
        self._vector_path = data_path("vector_memory", "vectors.db")
        self._embedder = None
        # /admin → memory.max_turns / memory.persist (were hardcoded 100 / True).
        from ..settings_db import get_value
        self.conversation = ConversationMemory(
            max_turns=int(get_value("memory", "max_turns", 100)),
            persist=bool(get_value("memory", "persist", True)),
        )
        if chosen is not None:
            try:
                self.vectors = chosen.open(self)
            except Exception as exc:
                self.vectors = InMemoryVectorStore(dimension=vector_size())
                if self._chosen_by == "default":
                    # Nobody asked for the file, and there is no embedding model to keep it for.
                    logger.warning("Search memory is empty after a restart: its file could not be opened (%s)",
                                   type(exc).__name__)
                    self.vector_backend = "memory"
                else:
                    # Keep chat and Settings usable. Never acknowledge volatile writes instead.
                    logger.error("%s recall unavailable (%s). Check the profile and embedding configuration, "
                                 "then restart.", self.vector_backend, type(exc).__name__)
                    self._unopened, self.vector_backend = self.vector_backend, None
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
        #: H432 — a Neo4j that holds nothing yet gets what this profile knows (``_wire_fact_memory``).
        self.graph_was_empty = mode == BACKEND and not self.graph.list_entities(1) and not self.graph.last_error()
        seed_graph(self.graph, skip=self.graph_edits.deleted)
        self.graph_edits.restore(self.graph, self.graph_was_empty)

    def _init_sqlite(self, beside: str = "") -> VectorStore:
        """The file of this profile; *beside* a service, the part of it that waits for that service."""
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
        if beside:
            return SQLiteVectorStore(self._waiting_path(beside), namespace, dimension)
        store = SQLiteVectorStore(self._vector_path, namespace, dimension)
        if store.adopt():
            logger.info("Search memory: the texts of an earlier embedding model are kept, and wait for this one")
        return store

    def _waiting_path(self, service: str = "qdrant") -> Path:
        """The file of what waits here for *service*. It stays when the owner leaves that service."""
        return self._vector_path.with_name(f"waiting_for_{service}.db")

    def _init_qdrant(self) -> VectorStore:
        from ..ingestion.embedder import vector_size
        from .providers import address, collection, refusal
        from .qdrant_store import QdrantVectorStore

        in_the_environment = self._chosen_by in ("VECTOR_BACKEND", "code")

        def refused() -> str | None:
            return refusal("qdrant", in_the_environment)

        service = QdrantVectorStore(address("qdrant"), collection(), vector_size(), refused)
        try:
            return Beside(service, self._init_sqlite("qdrant"), self._places, refused=refused)
        except Exception:
            if refused():
                raise
            logger.error("Nothing is kept here while Qdrant is off: the embedding model is not set up as "
                         "EMBED_BACKEND says, or the file beside it could not be opened")
            return service

    #: Why nothing can be stored or found, in the owner's words; None while the sizes match.
    _size_problem: str | None = None
    #: The name in VECTOR_BACKEND that no store has, in the owner's words; None when there is no such name.
    _unknown_store: str | None = None
    #: The store that was chosen and could not be opened at the start, while ``vector_backend`` is None.
    _unopened: str = ""
    #: Whether a text may be waiting for its vector, and the task that is giving them theirs.
    _some_wait = True
    _refill: asyncio.Task | None = None
    _tidy_at = 0.0
    _tidying: asyncio.Task | None = None

    def vector_problem(self) -> str | None:
        if self.vector_backend == "off":
            return self._unknown_store
        return None if self.vector_backend is None else self._size_problem or getattr(self.vectors, "problem", None)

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
            with reading(cp) as conn:
                head = rewind_head(conn, sid)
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
                await asyncio.to_thread(self._checkpoint_mgr.create_session_record, sid, metadata=metadata)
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
        if session_id not in self.conversation.sessions:
            await self.conversation.settled(session_id)      # H426: it is loaded from its file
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

    async def _open_record(self, sid):
        """H435: a conversation a door starts by simply speaking in it (an API key's) gets its
        row before its first message is stored, as every other one does. Without the row the
        stored messages carried no identity, and no search or reader could vouch for them."""
        manager = getattr(self, "_checkpoint_mgr", None)
        if (manager is None or manager._conn is None or not self.conversation.persist
                or sid in self.conversation.instances or self.conversation.sessions.get(sid)):
            return
        if not (persistence.memory_dir() / f"{sid}.json").exists():
            await asyncio.to_thread(manager.create_session_record, sid)

    def _bind_history_instance(self, sid):
        manager = getattr(self, '_checkpoint_mgr', None)
        if manager is None or manager._conn is None:
            return
        from ..session_continuation import ContinuationRefused, history_identity
        try:
            with reading(manager) as conn:
                instance, legacy = history_identity(conn, sid)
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
        if self.conversation.saving(sid):
            # H426: this process checked the head and is writing the messages after it; each of
            # those writes compares the head itself (``save_memory``) and refuses another's.
            return
        from ..session_continuation import rewind_head

        with reading(cp) as conn:
            head = rewind_head(conn, sid)
        if head is None:
            if sid in self.conversation.rewound_sessions:
                raise RewindRefused("conversation rewind head unavailable")
            return
        rows = [turn.to_dict() for turn in self.conversation.sessions.get(sid, [])]
        try:
            document, digest = persistence.read_snapshot_for_rewind(sid)
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            raise RewindRefused("conversation rewind head unavailable") from exc
        behind = getattr(self.conversation, "_rewound_at", {}).get(sid)  # H426: a refused save
        if (self.conversation.instances.get(sid) != head[0]
                or document.get("instance_id") != head[0]
                or document.get("rewound") is not True
                or document.get("revision", 0) != (self.conversation.revisions.get(sid, 0) if behind is None else behind)
                or (behind is None and document["turns"] != rows)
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
                with reading(manager) as conn:
                    continued = conn.execute(
                        "SELECT 1 FROM session_continuations WHERE session_id=?", (session_id,)
                    ).fetchone()
                    try:
                        imported = status_locked(conn, session_id).tainted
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
            await self._open_record(session_id)
            self._bind_history_instance(session_id)
            self._check_rewind_head_before_append(session_id)
            if tool_activity is not None and (role != "assistant" or imported or _EMBED_UNTRUSTED.get() or _turn_untrusted()
                    or session_id in self.conversation.foreign_origins):
                tool_activity = None
            appended = recorded_by_now = None
            try:
                # H443: the channel rides along to the write guard.
                extra = {"channel": channel} if channel else {}
                if contributors is not None:
                    extra["contributors"] = contributors
                if exchange is not None:
                    extra["exchange"] = exchange
                if manager is not None:
                    # H435: who is behind this message, recorded just before its text is. H426: on
                    # the save lane, and the session's row follows the text there.
                    from ..session_access import on_its_way, record

                    recorded_by_now = on_its_way(manager, session_id)

                    def placed():
                        record(manager, session_id, channel)

                    extra["before_save"] = placed
                    turn_count = min(len(self.conversation.sessions.get(session_id, [])) + 1,
                                     self.conversation.max_turns)

                    def recorded():
                        manager.update_session(session_id, turn_count=turn_count)
                        if role == "user" and channel == "telegram":
                            manager.note_telegram(session_id)   # D45

                    extra["after_save"] = recorded
                appended = await self.conversation.append_turn(
                    session_id, role, content, agent_id,
                    **({"tools": tools} if tools else {}),
                    **({"media": media} if media is not None else {}),
                    **({"model_calls": model_calls} if model_calls else {}),
                    **({"reply_usage": reply_usage} if model_calls and reply_usage and not imported else {}),
                    **({"tool_activity": tool_activity} if tool_activity is not None else {}), **extra)
            except persistence.RewindPersistenceError as exc:
                raise self._append_refused(session_id, exc, imported) from exc
            finally:
                if recorded_by_now is not None:
                    if isinstance(appended, PendingTurn):
                        appended.save.future.add_done_callback(lambda _done: recorded_by_now())
                    else:
                        recorded_by_now()
        # H426: outside the lock, so a disk that is slow for one conversation holds no other.
        try:
            append_receipt = await self.conversation.confirm_turn(appended)
        except persistence.RewindPersistenceError as exc:
            raise self._append_refused(session_id, exc, imported) from exc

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
            content = scrub_stored_text(content)      # H495: what recall keeps is what history keeps
            if media is not None:
                # H586: an image turn carries the model's reading of an image (text in an
                # image is attacker-controllable), so it is not indexed by itself either.
                metadata = taint.mark(metadata, source="external:image")
            self._queue_turn_embedding(content, metadata)
        return append_receipt

    def _append_refused(self, session_id: str, exc, imported: bool) -> Exception:
        if exc.inconsistent:
            self._quarantine_rewind(session_id)
        return exc if imported else RewindRefused("conversation rewind append not persisted")

    async def prepare_rollback_rewind(self, session_id: str, expected_instance_id: str,
                                      expected_clock) -> RollbackRewindTicket:
        """Pin the current last user exchange before an authorized file restore.

        The selected filesystem checkpoint may be older; it does not select a chat turn.
        The root-owned command must hold the session turn lease and intercept before
        appending the `/rollback` command itself.
        """
        from ..session_continuation import ContinuationStore, history_identity

        await self.conversation.settled(session_id)      # H426: what is undone is on disk first
        async with self._lock, self.conversation._lock:
            cp = getattr(self, "_checkpoint_mgr", None)
            if (cp is None or cp._conn is None or not self.conversation.persist
                    or session_id in self._rewind_inconsistent
                    or type(expected_instance_id) is not str or not expected_instance_id):
                raise RewindRefused("conversation rewind unavailable")
            if self.conversation.saving(session_id):
                raise RewindRefused("conversation is still being saved")
            self._ensure_rewind_ready(session_id)
            current_clock = cp.clock_snapshot(session_id)
            if (current_clock is None or current_clock != expected_clock
                    or current_clock.instance_id != expected_instance_id):
                raise RewindRefused("conversation clock changed")
            with reading(cp) as conn:
                try:
                    instance, _legacy = history_identity(conn, session_id)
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

    async def turn_copies(self, marks: list[str]) -> tuple[list[dict], list[str]]:
        """H425 — what search memory keeps of these turns (``TURN_MARK``): in the store in use, in this
        profile's own file while another one is in use, and in a service the owner left. Second, the
        left services that do not answer now, which may hold more. Raises when the store in use does
        not answer: a review names the exact records."""
        async with self._store_lock:
            copies = await asyncio.to_thread(self._turn_copies, marks)
        left, unread = await asyncio.to_thread(marked_left, self.vectors, self._places, marks)
        return copies + left, unread

    def _turn_copies(self, marks: list[str]) -> list[dict]:
        from .sqlite_vectors import marked

        in_use = self._marked_in_use(marks)       # first: a service that answers again takes what waited
        return [*({"store": store, "id": record_id, "metadata": kept}
                  for store, path in (("sqlite", self._vector_path), ("waiting for qdrant", self._waiting_path()))
                  for record_id, kept in marked(path, marks)),
                *({"store": self.vector_backend, "id": row["id"], "metadata": row["metadata"]}
                  for row in in_use)]

    def _marked_in_use(self, marks: list[str]) -> list[dict]:
        """The copies of the store in use, without those that wait in the file beside a service."""
        beside, rows = getattr(self.vectors, "local", None), []       # that file: its rows are listed first
        for mark in marks if self.vector_backend in ("memory", "qdrant") else ():
            found = self.vectors.records_where("turn_ref", mark)
            if found is None:
                raise OSError("the search store does not answer")
            rows += found[len(beside.records_where("turn_ref", mark)):] if beside is not None else found
        return rows

    async def forget_turns(self, marks: list[str], unread: Collection[str] = ()) -> list[str]:
        """Take those copies out, and one that still waits to be made. Raises while a store holds any,
        except the left services *unread*, which the owner was told delete theirs when they answer.
        Returns the ones of them that still owe it."""
        from .sqlite_vectors import marked

        self._forgotten_turns.update(marks)

        def forget():
            for row in self._marked_in_use(marks):
                self.vectors.remove_verified(row["id"])
            for path in (self._vector_path, self._waiting_path()):
                marked(path, marks, remove=True)
            if self._turn_copies(marks):
                raise OSError("search memory still holds a copy")

        async with self._store_lock:
            await asyncio.to_thread(forget)
            for mark in marks:
                try:
                    await self._forget_where_left({"where": ["turn_ref", mark]})
                except DeletedLater:
                    if self._owing(marks) - set(unread):
                        raise
            return sorted(self._owing(marks))

    def _owing(self, marks: list[str]) -> set[str]:
        """The left services that still have to delete the copies of these turns."""
        due = [EVERYTHING, *({"where": ["turn_ref", mark]} for mark in marks)]
        return {key for key, row in left_behind(self.vectors, self._places) if any(what in due for what in row["owes"])}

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
                from .sqlite_vectors import erase
                removed += await asyncio.to_thread(erase, self._vector_path, {"where": ["session", session_id]})
            await self._forget_where_left({"where": ["session", session_id]})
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
            vector = record["vector"] or None         # one that was still waiting for the model waits again
            if record["metadata"].get("session") != session_id or (
                    self._words() is None if vector is None else len(vector) != self.vectors.dimension):
                continue
            self._some_wait |= vector is None
            restored += bool(await self.store_embedding(record["id"], vector, record["metadata"]))
        return restored

    async def session_rows_elsewhere(self, session_id: str) -> tuple[int, list[tuple[Path, list[tuple]]]]:
        """H141 — what :meth:`forget_session_embeddings` takes out of the files on this computer beyond
        :meth:`session_embeddings`: the index of an earlier model, or of a store not in use now. For
        :meth:`keep_session_rows`, when the chat stays after all."""
        from .sqlite_vectors import SQLiteVectorStore, rows_of

        used = self.vectors if isinstance(self.vectors, SQLiteVectorStore) else getattr(self.vectors, "local", None)

        def read():
            return [(path, rows) for path in (self._vector_path, self._waiting_path())
                    if (rows := rows_of(path, "session", session_id,
                                        but=used.namespace if getattr(used, "path", None) == path else None))]

        async with self._store_lock:
            return self._embed_generation, await asyncio.to_thread(read)

    async def keep_session_rows(self, taken: tuple[int, list[tuple[Path, list[tuple]]]]) -> int:
        """Put back what :meth:`session_rows_elsewhere` read, without what was deleted meanwhile."""
        from .sqlite_vectors import put_rows_back

        generation, files = taken

        def put():
            return sum(put_rows_back(path, [row for row in rows if not self._embedding_stale(
                generation, json.loads(row[3]), None)]) for path, rows in files)

        async with self._store_lock:
            return await asyncio.to_thread(put)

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
            if self._words() is None:
                return await asyncio.to_thread(self._get_embedder().embed, text)
            vector = await asyncio.to_thread(self._get_embedder().embed, text,
                                             required_namespace=self._embedding_namespace)
        except Exception as e:  # never let embedding break a request
            logger.warning(f"embed failed: {e}")
            return None
        self._read_what_waited()
        return vector

    def _words(self):
        """The file that keeps texts, and finds them by their words, before a model has read them
        (H432): the store itself, or the one beside a service. None when there is none."""
        file = getattr(self.vectors, "local", self.vectors)
        return file if hasattr(file, "waiting") else None

    def _read_what_waited(self) -> None:
        """The embedding model answers: give the texts kept without a vector theirs, in the
        background. Not when it is on another computer: those texts were not written with it."""
        file = self._words()
        if file is None or not self._some_wait or (self._refill is not None and not self._refill.done()):
            return
        client = self._get_embedder()._policy_client()
        if client is not None and leaves_this_computer(str(client.base_url)):
            return
        self._refill = asyncio.create_task(self.read_what_waited())

    async def read_what_waited(self, most: int = 256) -> int:
        """Embed up to *most* texts that have no vector yet; how many got one."""
        file, done = self._words(), 0
        generation = self._embed_generation
        rows = await asyncio.to_thread(file.waiting, most) if file is not None else []
        self._some_wait = len(rows) == most
        for record_id, revision, text in rows:
            try:
                vector = await asyncio.to_thread(self._get_embedder().embed, text,
                                                 required_namespace=self._embedding_namespace)
            except Exception:
                self._some_wait = True            # the model stopped answering: the rest waits on
                break
            async with self._store_lock:
                if generation != self._embed_generation or not self._fits(vector):
                    break
                done += await asyncio.to_thread(file.fill, record_id, revision, vector)
        return done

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
        if self.vector_backend not in KEPT or not revision:
            return "stale"
        vector = None
        generation = self._embed_generation
        if text is not None:
            text = scrub_stored_text(text)        # H495
            # Check the profile before sending replacement text to its embedder.
            if not await asyncio.to_thread(self.vectors.is_current, record_id, revision):
                return "stale"
            vector = await self.embed(text)
            here = self._words()
            if vector is None and (here is None or await asyncio.to_thread(here.get, record_id) is None):
                return "no_embedding"
            self._some_wait |= vector is None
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
            if changed and text is None:
                await self._forget_where_left({"id": record_id})
            return None if changed else "stale"

    async def _forget_where_left(self, what: dict) -> None:
        """H600 — a deletion also reaches the places this profile used before: the files on this
        computer and the services. Raises while one still holds what was deleted; for a service it
        is written down, and done when that service answers."""
        def forget():
            from .sqlite_vectors import erase

            if self.vector_backend != "sqlite":
                erase(self._vector_path, what)
            erase(self._waiting_path(), what)
            return settle_left(self.vectors, self._places, what)

        failed = await asyncio.to_thread(forget)
        if failed:
            raise DeletedLater("; ".join(failed))

    async def give_up_service(self, named: str) -> list[dict]:
        """The owner says a service this profile used is gone for good (``providers.give_up``)."""
        async with self._store_lock:
            return await asyncio.to_thread(give_up, self.vectors, self._places, named)

    def _open_kept(self, name: str) -> VectorStore:
        """The store *name*, checked to work now; raises with the reason in the owner's words."""
        found = memory_provider(name)
        self._chosen_by = "setting"
        store = found.open(self)
        if not found.service:
            return store
        if not isinstance(store, Beside):
            raise RuntimeError("the file that is kept beside Qdrant could not be opened")
        store.waited = list(store.local.every())       # the service gets these as soon as it answers
        if not store._ready(now=True):
            raise RuntimeError(store.problem)
        return store

    async def move_search_memory(self, to: str) -> dict:
        """H432/H600 — take search memory to the provider *to*, while the hub runs: copy every text,
        ask both the same questions, save the choice, use the new one, and erase the old one. Until
        the choice is saved nothing changes; raises when a step before that fails."""
        from ..managed_scope import ManagedRefused
        from ..settings_db import put_category
        from .providers import same_answers

        if to not in KEPT:
            raise ValueError("search memory can only be moved to a place that keeps it after a restart")
        was, old = self.vector_backend, self.vectors
        to_service = memory_provider(to).service
        if was == to:
            raise ValueError(f"search memory is already in {to}")
        async with self._store_lock:
            chosen_by, namespace = self._chosen_by, getattr(self, "_embedding_namespace", None)

            def copy() -> tuple[VectorStore, dict]:
                rows = list(old.every()) if was not in (None, "off") else []
                new = self._open_kept(to)
                if not to_service:
                    return new, carry(new, rows)
                had, sent = set(), []
                try:
                    had, sent = {row["id"] for row in new.service.every()}, [row["id"] for row in rows]
                    result = carry(new, rows)
                    new.waited = []
                    return new, result
                except BaseException:
                    new.take_back(sent, had)
                    raise

            def carry(new: VectorStore, rows: list[dict]) -> dict:
                if was == "memory":                # its vectors may come from the stand-in for a model
                    rows = [{**row, "vector": self._own_vector(row["metadata"].get("text"))} for row in rows]
                for row in rows:
                    new.add(row["id"], row["vector"] or None, row["metadata"])
                kept = {row["id"]: row for row in (new.service if to_service else new).every()}
                lost = [row for row in rows if (row["vector"] or memory_provider(to).words)
                        and kept.get(row["id"], {}).get("metadata") != row["metadata"]]
                if lost:
                    raise RuntimeError(f"{len(lost)} of {len(rows)} texts did not arrive")
                # A service the owner no longer agrees to is read, never asked a question.
                found = same_answers(old, new, rows) if was in KEPT and not getattr(old, "refused", None) \
                    else {"asked": 0, "same": 0}
                if found["same"] != found["asked"]:
                    raise RuntimeError(f"it answers differently: {found['same']} of {found['asked']} searches gave the same")
                # Leaving a service takes back the yes to its address (H600), unless an administrator pinned it.
                try:
                    put_category("memory", {"vector_backend": to, **({"provider_consent": ""} if was == "qdrant" else {})})
                except ManagedRefused:
                    put_category("memory", {"vector_backend": to})
                return {"copied": len(rows), "without_vector": sum(not row["vector"] for row in rows), **found}

            try:
                new, result = await asyncio.to_thread(copy)
            except BaseException:
                self._chosen_by, self._embedding_namespace = chosen_by, namespace
                raise
            self.vectors, self.vector_backend, self._chosen_by, self._some_wait = new, to, "setting", True
            try:
                await asyncio.to_thread(old.clear)
                left = ""
            except Exception as exc:
                logger.warning("search memory was moved, but not erased where it was (%s)", type(exc).__name__)
                left = str(exc)
        self._read_what_waited()
        return {"from": was, "to": to, **result, "erased": not left, "still_there": left}

    def _own_vector(self, text: str | None) -> list[float] | None:
        """The vector the configured model gives *text*, or None while there is no such model."""
        try:
            return self._get_embedder().embed(text, required_namespace=self._embedding_namespace) if text else None
        except Exception:
            return None

    def _tidy(self) -> None:
        """Let the services that were left delete what they still owe, now and then, in the background."""
        now = time.monotonic()
        if now < self._tidy_at or not any(row["owes"] for row in self._places.rows().values()):
            return
        self._tidy_at = now + 60
        self._tidying = asyncio.create_task(asyncio.to_thread(settle_left, self.vectors, self._places))

    async def remembered_matches(self, record_id: str, text: str, metadata: dict) -> bool:
        """A degraded remote store can return from add without keeping the record."""
        async with self._store_lock:
            row = await asyncio.to_thread(self.vectors.get, record_id)
        return bool(row and row.id == record_id and row.metadata.get("text") == scrub_stored_text(text)
                    and all(k in row.metadata and row.metadata[k] == v for k, v in metadata.items()))

    async def remember(self, text: str, record_id: str = None, metadata: dict = None) -> Optional[str]:
        """Embed `text` and store it in the vector store for later recall.
        Returns the record id, or None if it could not be embedded/stored.

        Like a turn embedding it carries the purge generation it started under
        (H428): a purge that runs while it is being embedded wins."""
        generation = self._embed_generation
        text = scrub_stored_text(text)            # H495
        vec = await self.embed(text)
        return await self._store_remembered(text, vec, record_id=record_id, metadata=metadata,
                                            generation=generation)

    async def _store_remembered(self, text: str, vec: Optional[list[float]], *, record_id: str = None,
                                metadata: dict = None, generation: int | None = None,
                                epoch: int | None = None) -> Optional[str]:
        if vec is None:
            if self._words() is None or not text or not text.strip():
                return None
            self._some_wait = True                # kept now, found by its words, read by the model later
        elif not self._fits(vec):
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
        from ..session_access import reader_search

        self._tidy()
        embedding = await self.embed(query_text)
        if embedding is not None and not self._fits(embedding):
            embedding = None                # the words and the facts still find what they can
        words = keyword if keyword is not None else query_text
        return await reader_search(lambda k: self.hybrid_search(embedding=embedding, keyword=words, top_k=k),
                                   getattr(self, "_checkpoint_mgr", None), top_k)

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
                self.vectors if self.vector_backend not in (None, "off") else None, self.graph, self.facts,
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
            await self._clear_unfinished(session_id)
            if (cp := getattr(self, "_checkpoint_mgr", None)) is not None and getattr(cp, "_conn", None) is not None:
                from ..http_runs import clear as clear_runs
                await asyncio.to_thread(clear_runs, cp, session_id)     # H476: what a run answered

    async def _clear_unfinished(self, session_id: str | None) -> None:
        cp = getattr(self, "_checkpoint_mgr", None)
        if cp is not None and getattr(cp, "_conn", None) is not None:
            from .. import turn_events
            from ..held_input import clear as clear_held
            from .interrupted import clear
            await asyncio.to_thread(clear, cp, session_id)
            await asyncio.to_thread(turn_events.clear, cp, session_id)
            await asyncio.to_thread(clear_held, cp, session_id)     # H060: unsent words go too

    async def close_conversations(self) -> dict:
        """H190 — the owner empties the working memory. Every open conversation that the disk
        holds whole leaves memory and loads again with its next message. One it does not hold
        stays open, and so do those :meth:`ConversationMemory.evict` never lets go: with
        pictures, imported, or taken back to an earlier message. What waits to be sent,
        unfinished answers and the steps under replies go.

        Not :meth:`clear`: after that a chat that goes on under the same id starts at nothing,
        and its first message is saved over the whole conversation."""
        from ..chat_reconnect import cancel

        await cancel()
        async with self._lock:
            conversation = self.conversation
            await conversation.settled()
            closed = [sid for sid in list(conversation.sessions) if await conversation.evict(sid, in_use=True)]
            await self._clear_unfinished(None)
            return {"closed": len(closed), "left_open": sum(1 for turns in conversation.sessions.values() if turns)}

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

"""
store.py — Memory stores for Jarvis.

Contains:
  - VectorStore / InMemoryVectorStore: vector similarity search (legacy / embeddings)
  - MemoryStore: structured, persistent key/value memory for user facts and preferences.
    Backed by SQLite with WAL mode. Semantic search is stubbed (H8.3 wires Qdrant).
    H574: text search over CJK queries runs on a CJK-aware FTS5 index (``memory_fts``,
    unicode61 over CJK unigrams + bigrams from ``cjk_fts``), not a LIKE scan.
"""
import asyncio
import contextlib
import json
import logging
import math
import sqlite3
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Optional

from agents.core.memory import cjk_fts
from agents.core.memory.private_db import ensure_private
from agents.core.memory.session_index import is_busy_error, is_damage

logger = logging.getLogger("jarvis.memory.store")

try:
    import numpy as np
    HAS_NUMPY = True
except ImportError:
    HAS_NUMPY = False
    logger.warning("numpy not available — vector store disabled")

# H11.2 (DRA-40): the compiled Rust hot-path crate, when it is actually built.
# `load_native()` existed but nothing called it, so `rust/jarvis_native` was
# unreachable even after `maturin build` — the ✅ row promised "preferă extensia
# compilată, altfel Python". Resolved once and cached: a missing extension is a
# failed import, and Python does not memoize those, so retrying per search would
# put an exception on the hot path. Tests substitute this module attribute.
_NATIVE_BACKEND = None


def _native():
    """Return the H11.2 hot-path module (Rust extension when built, else the fallback)."""
    global _NATIVE_BACKEND
    if _NATIVE_BACKEND is None:
        from agents.core.native_fallback import load_native

        _NATIVE_BACKEND = load_native()
    return _NATIVE_BACKEND


class VectorRecord:
    __slots__ = ("id", "vector", "metadata", "timestamp")

    def __init__(self, record_id: str, vector: list[float], metadata: dict = None):
        self.id = record_id
        self.vector = vector
        self.metadata = metadata or {}
        self.timestamp = __import__("time").time()


class VectorStore(ABC):
    @abstractmethod
    def add(self, record_id: str, vector: list[float], metadata: dict = None):
        ...

    @abstractmethod
    def search(self, query: list[float], k: int = 5) -> list[dict[str, Any]]:
        ...

    @abstractmethod
    def get(self, record_id: str):
        ...

    @abstractmethod
    def remove(self, record_id: str):
        ...

    def remove_verified(self, record_id: str) -> None:
        """Remove the record, and RAISE when it is still there (H605)."""
        self.remove(record_id)
        if self.get(record_id) is not None:
            raise RuntimeError("the memory store still holds the record")

    @abstractmethod
    def search_by_sender(self, sender: str, k: int = 10) -> list[dict]:
        ...

    @abstractmethod
    def search_by_text_subset(self, query: list[float], sender: str = None, k: int = 5) -> list[dict[str, Any]]:
        ...

    @abstractmethod
    def clear(self) -> None:
        """Remove every record. Backs ``POST /api/admin/forget`` (AUDIT-2).

        Abstract on purpose. ``data_purge.clear_live_memory`` used to call this behind
        ``if hasattr(store, "clear")``, and no implementation defined it — so the wipe was
        unreachable, failed silently, and the purge still reported ``ok``. Under the
        documented qdrant/neo4j backends that meant every embedding survived a forget
        permanently, with no code path that could remove it. Declaring it here makes a
        missing implementation an import error instead of a silent no-op.
        """
        ...

    @abstractmethod
    def remove_where(self, key: str, value: Any) -> int:
        """Remove every record whose metadata ``key`` equals ``value``; how many there were.

        Backs a permanent session delete (H218: ``key="session"``). Abstract for the same
        reason as :meth:`clear`, and it raises like :meth:`clear` when the records could
        not be removed: a delete that left them in recall must not report success.
        """
        ...

    def records_where(self, key: str, value: Any) -> list[dict] | None:
        """H141 — ``{id, vector, metadata}`` of every record :meth:`remove_where` would
        remove, for the copy a session delete keeps. None when this store cannot say."""
        return None

    def every(self) -> Iterator[dict]:
        """Every record, ``{id, vector, metadata}``: what an export writes and a move copies (H289)."""
        raise NotImplementedError(f"{type(self).__name__} cannot list what it holds")

    @abstractmethod
    def __len__(self):
        ...


class InMemoryVectorStore(VectorStore):
    def __init__(self, dimension: int = 768):
        self.dimension = dimension
        self.records: list[VectorRecord] = []
        self._id_index: dict[str, int] = {}
        # BUG-12 residual: MemoryManager wraps every call in an asyncio.Lock, but a
        # caller reaching this store directly (bypassing the manager) would race
        # unguarded list/dict mutation from a concurrent asyncio.to_thread. Mirror
        # the _PROC_CACHE_LOCK pattern in ingestion/embedder.py.
        self._lock = threading.Lock()
        logger.info(f"InMemoryVectorStore initialized (dim={dimension}, numpy={HAS_NUMPY})")

    def add(self, record_id: str, vector: list[float], metadata: dict = None):
        if len(vector) != self.dimension:
            raise ValueError(f"Expected dim={self.dimension}, got {len(vector)}")
        record = VectorRecord(record_id, vector, metadata)
        with self._lock:
            self.records.append(record)
            self._id_index[record_id] = len(self.records) - 1

    def every(self) -> Iterator[dict]:
        with self._lock:
            rows = {row.id: row for row in self.records}         # the last one written under an id
        yield from ({"id": row.id, "vector": list(row.vector), "metadata": dict(row.metadata)} for row in rows.values())

    def search(self, query: list[float], k: int = 5) -> list[dict[str, Any]]:
        with self._lock:
            if not self.records:
                return []
            return self._rank(query, k)

    def _rank(self, query: list[float], k: int) -> list[dict]:
        """The single ranking dispatch shared by every search entry point.

        Order is the H11.2 contract: the compiled crate when it is present, then
        numpy, then the naive loop. Keeping one dispatch is deliberate — the
        previous two call sites were why wiring the native path anywhere would
        still have left `search_by_text_subset` on the old route.
        """
        if getattr(_native(), "BACKEND", "python") == "rust":
            return self._search_native(query, k)
        if HAS_NUMPY:
            return self._search_numpy(query, k)
        return self._search_naive(query, k)

    def _search_native(self, query: list[float], k: int) -> list[dict]:
        """Rank through the Rust crate, matching ``_search_numpy``'s contract.

        Both guards below exist to match ``_search_numpy``, the route this
        replaces on a normal install, rather than the naive loop:

        * a zero-norm query returns ``[]`` (numpy's ``q_norm == 0``), not the
          naive path's "score everything 0.0";
        * a wrong-length query raises, because ``np.dot`` does. The crate's
          ``top_k_similar`` instead ranks over ``min(len(a), len(b))``, so
          without this a dimension bug would stop being a loud ValueError and
          start returning quietly truncated — and wrong — retrieval results.

        Scores are f64 here and float32 there, so they agree to well within
        retrieval tolerance, not bit-for-bit.
        """
        if len(query) != self.dimension:
            raise ValueError(f"Expected dim={self.dimension}, got {len(query)}")
        if not any(query):
            return []
        ranked = _native().top_k_similar(list(query), [r.vector for r in self.records], k)
        return [
            {
                "id": self.records[i].id,
                "score": float(score),
                "metadata": self.records[i].metadata,
            }
            for i, score in ranked
        ]

    def _search_numpy(self, query: list[float], k: int) -> list[dict]:
        q = np.array(query, dtype=np.float32)
        q_norm = np.linalg.norm(q)
        if q_norm == 0:
            return []
        q = q / q_norm

        scores = []
        for rec in self.records:
            v = np.array(rec.vector, dtype=np.float32)
            v_norm = np.linalg.norm(v)
            # q is already unit-length (normalized above); dividing by q_norm again
            # would scale every score by 1/q_norm and mis-report cosine as
            # cosine/q_norm — the naive path already divides by v_norm only.
            sim = float(np.dot(q, v) / v_norm) if v_norm > 0 else 0.0
            scores.append(sim)

        top_indices = np.argsort(scores)[-k:][::-1]
        return [
            {
                "id": self.records[i].id,
                "score": float(scores[i]),
                "metadata": self.records[i].metadata,
            }
            for i in top_indices
        ]

    def _search_naive(self, query: list[float], k: int) -> list[dict]:
        def cosine_sim(a, b):
            dot = sum(x * y for x, y in zip(a, b))
            na = math.sqrt(sum(x * x for x in a))
            nb = math.sqrt(sum(y * y for y in b))
            return dot / (na * nb) if na * nb > 0 else 0.0

        scored = [(cosine_sim(query, rec.vector), rec) for rec in self.records]
        scored.sort(key=lambda x: x[0], reverse=True)
        return [
            {"id": rec.id, "score": score, "metadata": rec.metadata}
            for score, rec in scored[:k]
        ]

    def search_by_sender(self, sender: str, k: int = 10) -> list[dict]:
        with self._lock:
            results = [rec for rec in self.records if rec.metadata.get("sender") == sender]
            results.sort(key=lambda r: r.timestamp, reverse=True)
            return [
                {"id": r.id, "metadata": r.metadata, "timestamp": r.timestamp}
                for r in results[:k]
            ]

    def search_by_text_subset(self, query: list[float], sender: str = None, k: int = 5) -> list[dict[str, Any]]:
        with self._lock:
            if not self.records:
                return []
            results = self._rank(query, k * 3)
            if sender:
                results = [r for r in results if r.get("metadata", {}).get("sender") == sender]
            return results[:k]

    def get(self, record_id: str) -> VectorRecord:
        with self._lock:
            idx = self._id_index.get(record_id)
            if idx is not None:
                return self.records[idx]
            return None

    def clear(self) -> None:
        with self._lock:
            self.records.clear()
            self._id_index.clear()

    def remove(self, record_id: str):
        with self._lock:
            idx = self._id_index.pop(record_id, None)
            if idx is not None:
                self.records.pop(idx)
                for rid, i in list(self._id_index.items()):
                    if i > idx:
                        self._id_index[rid] = i - 1

    def remove_where(self, key: str, value: Any) -> int:
        with self._lock:
            kept = [rec for rec in self.records if rec.metadata.get(key) != value]
            removed = len(self.records) - len(kept)
            self.records = kept
            self._id_index = {rec.id: i for i, rec in enumerate(kept)}
            return removed

    def records_where(self, key: str, value: Any) -> list[dict]:
        with self._lock:
            return [{"id": rec.id, "vector": [float(x) for x in rec.vector], "metadata": dict(rec.metadata)}
                    for rec in self.records if rec.metadata.get(key) == value]

    def __len__(self):
        with self._lock:
            return len(self.records)


# ---------------------------------------------------------------------------
# H8.2 — Structured memory store (SQLite-backed key/value)
# ---------------------------------------------------------------------------

#: Where the facts were before they had a place in the data folder.
_SHIPPED_CHECKOUT_DB = Path(__file__).parent.parent.parent / "data" / "memory.db"
_IN_THE_CHECKOUT = _SHIPPED_CHECKOUT_DB
#: A file named here is used in place of :func:`facts_path`.
DEFAULT_DB_PATH: Path | None = None


def facts_path() -> Path:
    """The saved facts of the active profile: ``memory.db`` in its data folder.

    An installation that already has the file inside the checkout keeps it there when running
    directly out of that checkout's default data folder; a frozen installation or an explicit
    data root (``JARVIS_HOME`` / ``JARVIS_MEMORY_DIR`` / ``JARVIS_USER_HOME``) writes only inside
    its own data folder. A named profile never opens the checkout file."""
    from ..paths import _DEFAULT_ROOT, data_path, install_root, is_frozen, profile_name

    if DEFAULT_DB_PATH is not None:
        return Path(DEFAULT_DB_PATH)
    if (
        profile_name() is None
        and not is_frozen()
        and _IN_THE_CHECKOUT.is_file()
        and (_IN_THE_CHECKOUT != _SHIPPED_CHECKOUT_DB or install_root() == _DEFAULT_ROOT)
    ):
        return _IN_THE_CHECKOUT
    return data_path("memory.db")


def leave_out_broken_index(copy: Path) -> bool:
    """H693 — take the word index out of *copy*, a snapshot of a facts store, when SQLite finds it
    broken; whether it did. The facts are whole without it and the next open makes it again, so a
    backup made meanwhile passes its check instead of failing over words made from the facts."""
    with contextlib.closing(sqlite3.connect(str(copy))) as conn:
        known = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"))
        # Only an index as this store makes it: another program's store may use the same names.
        if "memory" not in known or "using fts5(seg," not in (known.get("memory_fts") or "").lower():
            return False
        try:
            conn.execute("INSERT INTO memory_fts(memory_fts) VALUES('integrity-check')")
            conn.rollback()
            return False
        except sqlite3.DatabaseError as exc:
            conn.rollback()
            if not is_damage(exc):
                return False
        conn.execute("PRAGMA secure_delete=ON")
        cjk_fts.drop_index(conn, "memory_fts")
        conn.execute("DROP TABLE IF EXISTS memory_fts_meta")
        conn.commit()
    return True


class MemoryStore:
    """Structured, persistent memory for user facts and preferences.

    Backed by SQLite with WAL mode.  Semantic search is stubbed
    (H8.3 wires Qdrant).
    """

    def __init__(self, db_path: Optional[Path] = None):
        self._path = Path(db_path or facts_path())
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        # H574 review: facts (and memory_fts' segmented copy of each) stay owner-only,
        # never 0o666 & ~umask; the -wal/-shm sidecars take the main file's mode.
        ensure_private(self._path)
        conn = sqlite3.connect(str(self._path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        # H574: a deleted fact's cells and freed pages are zeroed, not left in the file.
        conn.execute("PRAGMA secure_delete=ON")
        ensure_private(self._path)
        return conn

    def _init_db(self):
        with self._lock:
            with self._conn() as conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS memory (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        category TEXT NOT NULL,
                        key TEXT NOT NULL,
                        value TEXT NOT NULL,
                        metadata TEXT DEFAULT '{}',
                        created_at TEXT DEFAULT (datetime('now')),
                        updated_at TEXT DEFAULT (datetime('now')),
                        UNIQUE(category, key)
                    )
                """)
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_memory_category ON memory(category)"
                )
                self._fts = self._init_fts(conn)

    # ── H574: the CJK-aware FTS5 index ──────────────────────────────────────

    @staticmethod
    def _segment(key: str, value: str) -> str:
        return cjk_fts.index_text(f"{key}\n{value}")

    _FTS_CREATE = (
        "CREATE VIRTUAL TABLE IF NOT EXISTS {name} USING fts5("
        f"seg, tokenize='{cjk_fts.TOKENIZE}')"
    )

    def _init_fts(self, conn: sqlite3.Connection) -> bool:
        """Create ``memory_fts`` and bring it in step with ``memory`` (the reindex migration).

        A segmenter-version change rebuilds it; otherwise rows written before the index
        existed (or by another writer) are backfilled and rows deleted behind the store are
        dropped. False when this SQLite has no FTS5: search then stays on LIKE.

        An index SQLite can no longer read — its shadow tables emptied behind its back, as
        a per-table purge used to do ("invalid fts5 file format") — is dropped and rebuilt
        from ``memory``: it is derived, and opening the store must never fail over it.
        """
        try:
            conn.execute(self._FTS_CREATE.format(name="memory_fts"))
        except sqlite3.OperationalError as exc:
            if "no such module" in str(exc):
                logger.warning("FTS5 unavailable, memory search stays on LIKE: %s", exc)
                return False
            return self._recover_fts(conn, exc)
        except sqlite3.DatabaseError as exc:
            return self._recover_fts(conn, exc)
        try:
            self._sync_fts(conn)
        except sqlite3.DatabaseError as exc:
            return self._recover_fts(conn, exc)
        return True

    def _sync_fts(self, conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS memory_fts_meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        # Touch the FTS structure first, so a broken index fails here and is rebuilt.
        conn.execute("SELECT count(*) FROM memory_fts WHERE memory_fts MATCH 'x'").fetchone()
        if not cjk_fts.finds_own_rows(conn, "memory_fts"):
            raise sqlite3.DatabaseError("it does not find its own rows")
        row = conn.execute("SELECT value FROM memory_fts_meta WHERE name='segmenter'").fetchone()
        if row is None or row[0] != cjk_fts.SEGMENTER_VERSION:
            conn.execute("DELETE FROM memory_fts")
            conn.execute(
                "INSERT OR REPLACE INTO memory_fts_meta (name, value) VALUES ('segmenter', ?)",
                (cjk_fts.SEGMENTER_VERSION,),
            )
        else:
            conn.execute("DELETE FROM memory_fts WHERE rowid NOT IN (SELECT id FROM memory)")
        missing = conn.execute(
            "SELECT id, key, value FROM memory WHERE id NOT IN (SELECT rowid FROM memory_fts)"
        ).fetchall()
        conn.executemany(
            "INSERT INTO memory_fts (rowid, seg) VALUES (?, ?)",
            [(r[0], self._segment(r[1], r[2])) for r in missing],
        )
        # Erasure: a plain FTS5 DELETE leaves the deleted terms in memory_fts_data until
        # segments merge. secure-delete removes them on every DELETE; without it (SQLite
        # < 3.44) each delete path ends with an optimize (_purge_fts_deletes).
        cjk_fts.enable_secure_delete(conn, "memory_fts")
        conn.commit()
        if missing:
            logger.info("memory_fts: indexed %d row(s)", len(missing))

    def _recover_fts(self, conn: sqlite3.Connection, failure: sqlite3.Error) -> bool:
        """Drop the unreadable ``memory_fts`` and rebuild it from ``memory``. False (LIKE
        search) only when even that fails."""
        logger.warning("memory_fts unreadable (%s); rebuilding it", failure)
        with contextlib.suppress(sqlite3.Error):
            conn.rollback()
        try:
            cjk_fts.drop_index(conn, "memory_fts")
            conn.execute("DROP TABLE IF EXISTS memory_fts_meta")
            conn.execute(self._FTS_CREATE.format(name="memory_fts"))
            self._sync_fts(conn)
        except sqlite3.Error as exc:
            with contextlib.suppress(sqlite3.Error):
                conn.rollback()
            logger.warning("memory_fts could not be rebuilt, search stays on LIKE: %s", exc)
            return False
        return True

    def _write(self, conn: sqlite3.Connection, work: Callable[[], Any]) -> Any:
        """H693 — *work* in one transaction, with the word index only as long as it can take it.

        FTS5 puts its pages down when the transaction commits, so a damaged index can refuse
        there a write that is sound: that write is then made again without the index. One that
        is refused both times had its own reason, and the index stays in use. A store that
        goes on without its index drops it, so it keeps no word of a fact that was changed or
        deleted since; the next open makes it again from the facts."""
        indexed = self._fts

        def written() -> Any:
            result = work()
            if not self._fts:
                self._drop_index(conn)
            return result

        try:
            with conn:
                return written()
        except sqlite3.DatabaseError as exc:
            if not indexed or is_busy_error(exc):
                self._fts = indexed
                raise
            self._fts, refused = False, exc
        try:
            with conn:
                result = written()
        except sqlite3.DatabaseError:
            self._fts = indexed
            raise
        self._fts_failed(refused)
        return result

    @staticmethod
    def _drop_index(conn: sqlite3.Connection) -> None:
        """Take the abandoned ``memory_fts`` out of the file, inside the caller's transaction. What
        cannot be taken out is logged; the fact itself is written all the same."""
        try:
            cjk_fts.drop_index(conn, "memory_fts")
            conn.execute("DROP TABLE IF EXISTS memory_fts_meta")
        except sqlite3.DatabaseError as exc:
            logger.warning("the abandoned memory_fts may keep old words until the next start: %s", exc)

    def _purge_fts_deletes(self, conn: sqlite3.Connection) -> None:
        """After a delete from ``memory_fts``: make sure the deleted terms leave the file.
        Checked per delete, not cached, because a purge may have recreated the table
        without the option: enabling it then rewrites the index once, and where FTS5
        secure-delete is unavailable the index is rewritten (``optimize``) every time."""
        if not self._fts:
            return
        try:
            if not cjk_fts.enable_secure_delete(conn, "memory_fts"):
                cjk_fts.purge_deleted(conn, "memory_fts")
        except sqlite3.DatabaseError as exc:
            self._fts_failed(exc)

    def _in_step(self) -> bool:
        """H693 — whether each fact has its row in the word index and the index still finds its rows.
        One lost would be missed by a search that says nothing about it: then the facts themselves
        are read, and the next open fills the index again."""
        try:
            with self._lock, contextlib.closing(self._conn()) as conn:
                same = cjk_fts.in_step(conn, "memory", "memory_fts")
        except sqlite3.DatabaseError as exc:
            self._search_failed(exc)
            return False
        if not same:
            self._fts_failed(sqlite3.DatabaseError("it does not hold every fact"))
        return same

    def _fts_failed(self, exc: sqlite3.Error) -> None:
        """The index broke under a live store: stop using it (LIKE answers); the next
        open rebuilds it."""
        logger.warning("memory_fts failed (%s); this store falls back to LIKE", exc)
        self._fts = False

    def _search_failed(self, exc: sqlite3.Error) -> None:
        """:meth:`_fts_failed` for a search. The next open does not read every page of the index,
        so damage a search met is written down (H693): without its version row the index counts
        as stale, for ``nerva doctor`` too, and the next open makes it again."""
        self._fts_failed(exc)
        if not is_damage(exc):
            return
        try:
            with self._lock, contextlib.closing(self._conn()) as conn, conn:
                conn.execute("DELETE FROM memory_fts_meta WHERE name='segmenter'")
        except sqlite3.Error as failure:
            logger.warning("memory_fts could not be marked for the next start: %s", failure)

    def _index_row(self, conn: sqlite3.Connection, category: str, key: str) -> None:
        if not self._fts:
            return
        row = conn.execute(
            "SELECT id, key, value FROM memory WHERE category=? AND key=?", (category, key)
        ).fetchone()
        if row is None:
            return
        try:
            replaced = conn.execute("DELETE FROM memory_fts WHERE rowid=?", (row["id"],)).rowcount
            conn.execute(
                "INSERT INTO memory_fts (rowid, seg) VALUES (?, ?)",
                (row["id"], self._segment(row["key"], row["value"])),
            )
        except sqlite3.DatabaseError as exc:
            self._fts_failed(exc)
            return
        if replaced:
            self._purge_fts_deletes(conn)   # the old value's terms go with it

    async def upsert(self, category: str, key: str, value: str, metadata: dict = None):
        meta_json = json.dumps(metadata or {})
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, self._upsert_sync, category, key, value, meta_json)

    def _upsert_sync(self, category: str, key: str, value: str, meta_json: str):
        with self._lock:
            conn = self._conn()
            try:
                def work() -> bool:
                    replaced = conn.execute(
                        "SELECT 1 FROM memory WHERE category=? AND key=?", (category, key)
                    ).fetchone() is not None
                    conn.execute("""
                        INSERT INTO memory (category, key, value, metadata)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(category, key) DO UPDATE SET
                            value=excluded.value,
                            metadata=excluded.metadata,
                            updated_at=datetime('now')
                    """, (category, key, value, meta_json))
                    self._index_row(conn, category, key)
                    return replaced

                if self._write(conn, work):
                    # H574 review: the overwritten value's pages sit in the WAL until a
                    # truncating checkpoint, exactly as a deleted fact's do.
                    self._truncate_wal(conn)
            finally:
                conn.close()

    @staticmethod
    def _truncate_wal(conn: sqlite3.Connection) -> bool:
        """After a commit that overwrote or deleted a fact: move the (zeroed) pages into
        the file and empty the write-ahead log, so the old text is gone from both. False
        (logged) when a reader kept the checkpoint from completing: the old frames then
        stay in the log until the next truncating checkpoint."""
        try:
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as exc:
            logger.warning("memory.db checkpoint failed; old values may stay in the WAL: %s",
                           exc)
            return False
        if row is not None and row[0]:
            logger.warning("memory.db checkpoint busy; old values stay in the WAL until "
                           "the next one")
            return False
        return True

    async def get(self, category: str, key: str) -> Optional[dict]:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._get_sync, category, key)

    def _get_sync(self, category: str, key: str) -> Optional[dict]:
        with self._lock:
            with self._conn() as conn:
                row = conn.execute(
                    "SELECT * FROM memory WHERE category=? AND key=?", (category, key)
                ).fetchone()
                return dict(row) if row else None

    async def get_category(self, category: str) -> list[dict]:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._get_category_sync, category)

    def _get_category_sync(self, category: str) -> list[dict]:
        with self._lock:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM memory WHERE category=? ORDER BY updated_at DESC",
                    (category,),
                ).fetchall()
                return [dict(r) for r in rows]

    async def get_all(self) -> dict[str, list[dict]]:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._get_all_sync)

    def _get_all_sync(self) -> dict[str, list[dict]]:
        with self._lock:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT * FROM memory ORDER BY category, updated_at DESC"
                ).fetchall()
                result: dict[str, list] = {}
                for r in rows:
                    d = dict(r)
                    result.setdefault(d["category"], []).append(d)
                return result

    async def delete(self, category: str, key: str) -> bool:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._delete_sync, category, key)

    def _delete_sync(self, category: str, key: str) -> bool:
        with self._lock:
            conn = self._conn()
            try:
                def work() -> bool:
                    if self._fts:
                        try:
                            conn.execute(
                                "DELETE FROM memory_fts WHERE rowid IN "
                                "(SELECT id FROM memory WHERE category=? AND key=?)",
                                (category, key),
                            )
                        except sqlite3.DatabaseError as exc:
                            self._fts_failed(exc)
                    cur = conn.execute(
                        "DELETE FROM memory WHERE category=? AND key=?", (category, key)
                    )
                    if cur.rowcount > 0:
                        self._purge_fts_deletes(conn)
                    return cur.rowcount > 0

                deleted = self._write(conn, work)
                if deleted:
                    # H574: the pre-delete pages still sit in the write-ahead log until a
                    # checkpoint; TRUNCATE moves the zeroed pages into the file and empties
                    # the log, so the fact is gone from both.
                    self._truncate_wal(conn)
                return deleted
            finally:
                conn.close()

    # ── H046: one fact by its row id (the learning timeline's ``learning:<id>``) ──
    # The id is AUTOINCREMENT: an upsert keeps it, and a deleted fact's id is never
    # given to another one, so an id read from the timeline can only ever name that fact.

    async def get_by_id(self, row_id: int) -> Optional[dict]:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._get_by_id_sync, row_id)

    def _get_by_id_sync(self, row_id: int) -> Optional[dict]:
        with self._lock:
            conn = self._conn()
            try:
                row = conn.execute("SELECT * FROM memory WHERE id=?", (row_id,)).fetchone()
                return dict(row) if row else None
            finally:
                conn.close()

    async def delete_by_id(self, row_id: int) -> Optional[dict]:
        """Delete the fact with this id, erased the way :meth:`delete` erases one (its
        index terms and its pages in the write-ahead log too). The row as it was, or
        None when no fact has that id."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._delete_by_id_sync, row_id)

    def _delete_by_id_sync(self, row_id: int) -> Optional[dict]:
        with self._lock:
            conn = self._conn()
            try:
                def work() -> Optional[sqlite3.Row]:
                    row = conn.execute("SELECT * FROM memory WHERE id=?", (row_id,)).fetchone()
                    if row is None:
                        return None
                    if self._fts:
                        try:
                            conn.execute("DELETE FROM memory_fts WHERE rowid=?", (row_id,))
                        except sqlite3.DatabaseError as exc:
                            self._fts_failed(exc)
                    if conn.execute("DELETE FROM memory WHERE id=?", (row_id,)).rowcount == 0:
                        return None
                    self._purge_fts_deletes(conn)
                    return row

                row = self._write(conn, work)
                if row is None:
                    return None
                self._truncate_wal(conn)
                return dict(row)
            finally:
                conn.close()

    async def update_value_by_id(self, row_id: int, value: str) -> Optional[dict]:
        """Replace the value of the fact with this id (its category, key and metadata
        stay; ``updated_at`` becomes now), reindexed and with the old value's pages out
        of the write-ahead log as an upsert leaves them. The row as it now is, or None
        when no fact has that id."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._update_value_by_id_sync, row_id, value)

    def _update_value_by_id_sync(self, row_id: int, value: str) -> Optional[dict]:
        with self._lock:
            conn = self._conn()
            try:
                def work() -> Optional[sqlite3.Row]:
                    changed = conn.execute(
                        "UPDATE memory SET value=?, updated_at=datetime('now') WHERE id=?",
                        (value, row_id),
                    ).rowcount
                    if not changed:
                        return None
                    row = conn.execute("SELECT * FROM memory WHERE id=?", (row_id,)).fetchone()
                    self._index_row(conn, row["category"], row["key"])
                    return row

                row = self._write(conn, work)
                if row is None:
                    return None
                self._truncate_wal(conn)
                return dict(row)
            finally:
                conn.close()

    async def search(self, query: str, limit: int = 10) -> list[dict]:
        """FTS5 BM25 + CJK lexical search with LIKE substring fallback (H432/H447/H574)."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._search_sync, query, limit)

    async def search_bm25(self, query: str, limit: int = 10) -> list[dict]:
        """Explicit BM25-ranked FTS5 recall over ``memory_fts`` (H432/H447)."""
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self.search_bm25_sync, query, limit)

    @staticmethod
    def _words(query: str) -> list[str]:
        import re

        return [tok for tok in re.findall(r"\w+", str(query or ""), flags=re.UNICODE) if len(tok) >= 2][:16]

    @classmethod
    def _fts_word_expression(cls, query: str) -> str | None:
        return " OR ".join('"' + tok.replace('"', '""') + '"' for tok in cls._words(query)) or None

    def search_bm25_sync(self, query: str, limit: int = 10) -> list[dict]:
        """Rank matching facts in ``memory_fts`` by SQLite FTS5 BM25 score."""
        if not query or not str(query).strip():
            return []
        if self._fts and self._in_step():
            cjk_expr = cjk_fts.match_expression(query)
            if cjk_expr is not None:
                try:
                    return self._search_fts(query, cjk_expr, limit)
                except sqlite3.DatabaseError as exc:
                    self._search_failed(exc)
            expr = self._fts_word_expression(query)
            if expr is not None and self._fts:
                try:
                    with self._lock:
                        with self._conn() as conn:
                            rows = conn.execute(
                                "SELECT m.*, bm25(memory_fts) AS _bm25 "
                                "FROM memory_fts f JOIN memory m ON m.id = f.rowid "
                                "WHERE memory_fts MATCH ? "
                                "ORDER BY _bm25 ASC, m.updated_at DESC, m.id DESC LIMIT ?",
                                (expr, limit),
                            ).fetchall()
                    if rows:
                        out = []
                        for row in rows:
                            d = dict(row)
                            raw_bm25 = float(d.pop("_bm25", 0.0) or 0.0)
                            d["bm25_score"] = round(-raw_bm25, 6)
                            out.append(d)
                        return out
                except sqlite3.DatabaseError as exc:
                    self._search_failed(exc)
        return self._search_like_sync(query, limit)

    def _search_like_sync(self, query: str, limit: int) -> list[dict]:
        with self._lock:
            with self._conn() as conn:
                pattern = f"%{query}%"
                rows = conn.execute(
                    "SELECT * FROM memory WHERE value LIKE ? OR key LIKE ?"
                    " ORDER BY updated_at DESC LIMIT ?",
                    (pattern, pattern, limit),
                ).fetchall()
                words = [] if rows or self._fts else self._words(query)
                if len(words) > 1:
                    # H693: only the index answers for words that do not stand together. Without it
                    # the facts are asked for each word, and the one with most of them comes first.
                    held = " + ".join(["(value LIKE ? OR key LIKE ?)"] * len(words))
                    asked = [f"%{word}%" for word in words for _ in ("value", "key")]
                    rows = conn.execute(
                        f"SELECT * FROM memory WHERE ({held}) > 0"  # nosec B608 - fixed text; values bound
                        f" ORDER BY ({held}) DESC, updated_at DESC, id DESC LIMIT ?",
                        (*asked, *asked, limit),
                    ).fetchall()
                return [dict(r) for r in rows]

    def _search_sync(self, query: str, limit: int) -> list[dict]:
        match = cjk_fts.match_expression(query) if self._fts else None
        if match is not None and not self._in_step():
            match = None
        if match is not None:
            try:
                return self._search_fts(query, match, limit)
            except sqlite3.DatabaseError as exc:
                self._search_failed(exc)
        # H432: for multi-term queries where LIKE's contiguous substring fails, use FTS5 BM25;
        # for single-term / substring queries, preserve exact substring coverage via LIKE when
        # FTS5 misses mid-word substrings, and enrich exact FTS5 matches first.
        stripped = str(query or "").strip()
        if self._fts and " " in stripped:
            bm25_hits = self.search_bm25_sync(query, limit)
            if bm25_hits:
                return bm25_hits
        return self._search_like_sync(query, limit)

    def _search_fts(self, query: str, match: str, limit: int) -> list[dict]:
        """A CJK query through ``memory_fts``: the index narrows, the substring decides.

        The n-gram ``MATCH`` is a superset of the substring hits, so each candidate is
        re-checked for the whole query in its key or value — the same rows LIKE finds,
        compared NFKC- and case-folded (so half-width and full-width forms meet).
        """
        needle = cjk_fts.normalize(query)
        out: list[dict] = []
        with self._lock:
            with self._conn() as conn:
                rows = conn.execute(
                    "SELECT m.* FROM memory_fts f JOIN memory m ON m.id = f.rowid"
                    " WHERE memory_fts MATCH ? ORDER BY m.updated_at DESC, m.id DESC",
                    (match,),
                )
                for row in rows:
                    if needle in cjk_fts.normalize(row["key"]) or needle in cjk_fts.normalize(row["value"]):
                        out.append(dict(row))
                        if len(out) >= limit:
                            break
        return out

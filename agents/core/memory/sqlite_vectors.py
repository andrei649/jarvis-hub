"""Private, local SQLite storage of search memory: each text with the vector its embedding model gave.

The file is the default store, so it must work without a model too (H432). A text that has no vector
yet is kept and found by its words; ``waiting`` names it and ``fill`` gives it the vector later.
Vectors of two models cannot be compared: after a change of model every text stays, and waits for
the new one.
"""

from __future__ import annotations

import hashlib
import heapq
import json
import math
import os
import sqlite3
import stat
import time
from collections.abc import Collection, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from . import fact_rules
from .private_db import ensure_private
from .session_index import is_corrupt_error
from .store import VectorRecord, VectorStore

_SIDECARS = ("-journal", "-wal", "-shm")


class DamagedSearchFile(sqlite3.DatabaseError):
    """SQLite cannot read this file any more. Its text names the file and the way out, for the owner."""

    def __init__(self, path: Path) -> None:
        super().__init__(
            f"The search memory file {path} is damaged, so what it holds can be neither read nor deleted. Stop Nerva, "
            f"move that file and any other whose name begins with {path.name} to another folder, start Nerva and try "
            "again. What only that file held is not found any more. The moved file can still hold text of your chats: "
            "erase it when you do not need it.")
        self.path = path


def _files(path: Path) -> tuple[Path, ...]:
    return (path, *(Path(str(path) + suffix) for suffix in _SIDECARS))


def _guard_files(path: Path) -> None:
    for parent in path.parents:
        if parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction()):
            raise ValueError(f"refusing linked database directory: {parent}")
    for candidate in _files(path):
        try:
            info = candidate.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise ValueError(f"refusing linked database file: {candidate}")
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"database file is not regular: {candidate}")
        if info.st_nlink != 1:
            raise ValueError(f"refusing hardlinked database file: {candidate}")


def _harden_files(path: Path) -> None:
    if os.name == "nt":
        from agents.core.persistence.private_file import harden_private_file

        for candidate in _files(path):
            if candidate.exists():
                harden_private_file(candidate)
    else:
        for candidate in _files(path):
            if candidate.exists():
                os.chmod(candidate, 0o600)


@contextmanager
def _connection(path: Path, *, create: bool) -> Iterator[sqlite3.Connection | None]:
    _guard_files(path)
    if not create and not path.exists():
        yield None
        return
    if os.name == "nt":
        from agents.core.llm.providers.store_windows import secure_root

        # Journal files inherit the parent ACL before SQLite can create them.
        secure_root(path.absolute().parent, error_cls=OSError, create_intermediate=create)
    elif create:
        path.parent.mkdir(parents=True, exist_ok=True)
    if create:
        _guard_files(path)
        ensure_private(path)
        _guard_files(path)
    _harden_files(path)
    _guard_files(path)
    # mode=rw prevents SQLite from silently creating a file after a failed private create.
    try:
        with _open(path) as conn:
            yield conn
    except sqlite3.DatabaseError as exc:
        if isinstance(exc, DamagedSearchFile) or not is_corrupt_error(exc):
            raise
        raise DamagedSearchFile(path) from exc


@contextmanager
def _open(path: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA secure_delete=ON")
        try:
            yield conn
        finally:
            _guard_files(path)
            _harden_files(path)


def _rowids_where(conn: sqlite3.Connection, key: str, value: Any, namespace: str | None = None) -> list[int]:
    """Read one row's metadata at a time: the store can be large, and what matches is not."""
    if not isinstance(key, str) or not key:
        raise ValueError("metadata key must be a nonempty string")
    rows = (conn.execute("SELECT rowid, metadata FROM vectors") if namespace is None
            else conn.execute("SELECT rowid, metadata FROM vectors WHERE namespace=?", (namespace,)))
    return [row["rowid"] for row in rows if json.loads(row["metadata"]).get(key) == value]


def _delete_where(conn: sqlite3.Connection, key: str, value: Any) -> int:
    conn.execute("BEGIN IMMEDIATE")
    ids = _rowids_where(conn, key, value)
    conn.executemany("DELETE FROM vectors WHERE rowid=?", ((rowid,) for rowid in ids))
    return len(ids)


def erase(path: Path, what: dict) -> int:
    """Delete from an inactive database, without creating one, what ``providers`` names: everything
    (``{"all": true}``), one record (``{"id": …}``) or those with a value (``{"where": [key, value]}``)."""
    with _connection(Path(path), create=False) as conn:
        if conn is None or conn.execute("SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone() is None:
            return 0
        with conn:
            if "where" in what:
                return _delete_where(conn, *what["where"])
            if "id" in what:
                return conn.execute("DELETE FROM vectors WHERE id=?", (what["id"],)).rowcount
            return conn.execute("DELETE FROM vectors").rowcount


def remove_session(path: Path, session_id: str) -> int:
    """Erase a session from an inactive database without creating one."""
    return erase(path, {"where": ["session", session_id]})


def marked(path: Path, marks: Collection[str], *, remove: bool = False) -> list[tuple[str, dict]]:
    """H425 — ``(id, metadata)`` of every record saved with one of these turn marks, whichever model
    indexed it, in the store in use or not; *remove* takes them out. Creates no database."""
    with _connection(Path(path), create=False) as conn:
        if conn is None or conn.execute("SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone() is None:
            return []
        with conn:
            conn.execute("BEGIN IMMEDIATE" if remove else "BEGIN")
            found = [(row["rowid"], row["id"], kept) for row in conn.execute("SELECT rowid, id, metadata FROM vectors")
                     if (kept := json.loads(row["metadata"])).get("turn_ref") in marks]
            if remove:
                conn.executemany("DELETE FROM vectors WHERE rowid=?", ((rowid,) for rowid, _id, _kept in found))
    return [(record_id, kept) for _rowid, record_id, kept in found]


def rows_of(path: Path, key: str, value: Any, *, but: str | None = None) -> list[tuple]:
    """The rows of *path* with that value as they are stored, whichever model indexed them, without
    those of the namespace *but*. Creates no database."""
    with _connection(Path(path), create=False) as conn:
        if conn is None or conn.execute("SELECT 1 FROM sqlite_master WHERE name='vectors'").fetchone() is None:
            return []
        conn.execute("BEGIN")                                    # every read sees the same rows
        rows = [conn.execute("SELECT namespace, id, vector, metadata, timestamp FROM vectors WHERE rowid=?",
                             (rowid,)).fetchone() for rowid in _rowids_where(conn, key, value)]
    return [tuple(row) for row in rows if row["namespace"] != but]


def put_rows_back(path: Path, rows: Collection[tuple]) -> int:
    """Store what :func:`rows_of` read again; a row that is there now stays. How many were missing."""
    with _connection(Path(path), create=False) as conn:
        if conn is None:
            return 0
        with conn:
            return conn.executemany("INSERT OR IGNORE INTO vectors (namespace, id, vector, metadata, timestamp) "
                                    "VALUES (?, ?, ?, ?, ?)", rows).rowcount


class SQLiteVectorStore(VectorStore):
    """Store vectors at *path*; on Windows, its parent must be dedicated and private."""

    def __init__(self, path: Path, namespace: str, dimension: int = 768):
        if not isinstance(namespace, str) or not namespace:
            raise ValueError("namespace must be a nonempty string")
        if not isinstance(dimension, int) or isinstance(dimension, bool) or dimension <= 0:
            raise ValueError("dimension must be a positive integer")
        self.path = Path(path)
        self.namespace = namespace
        self.dimension = dimension
        with _connection(self.path, create=True) as conn, conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS namespaces ("
                "name TEXT PRIMARY KEY, dimension INTEGER NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS vectors ("
                "namespace TEXT NOT NULL, id TEXT NOT NULL, vector TEXT NOT NULL, "
                "metadata TEXT NOT NULL, timestamp REAL NOT NULL, PRIMARY KEY(namespace, id))"
            )
            conn.execute("INSERT OR IGNORE INTO namespaces VALUES (?, ?)", (namespace, dimension))
            actual = conn.execute(
                "SELECT dimension FROM namespaces WHERE name=?", (namespace,)
            ).fetchone()[0]
            if actual != dimension:
                raise ValueError(f"namespace dimension is {actual}, requested {dimension}")

    def adopt(self) -> int:
        """Take over what earlier embedding models stored in this file, as texts without a vector;
        how many. A text this model already has keeps its own row."""
        with _connection(self.path, create=True) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM vectors WHERE namespace<>? AND id IN "
                         "(SELECT id FROM vectors WHERE namespace=?)", (self.namespace, self.namespace))
            others = [row[0] for row in conn.execute(
                "SELECT DISTINCT namespace FROM vectors WHERE namespace<>?", (self.namespace,))]
            return sum(conn.execute("UPDATE OR REPLACE vectors SET namespace=?, vector='[]' WHERE namespace=?",
                                    (self.namespace, other)).rowcount for other in others)

    def _vector(self, vector: list[float]) -> list[float]:
        if len(vector) != self.dimension:
            raise ValueError(f"Expected dim={self.dimension}, got {len(vector)}")
        try:
            values = [float(value) for value in vector]
        except (TypeError, ValueError) as exc:
            raise ValueError("vector must contain finite numbers") from exc
        if not all(math.isfinite(value) for value in values):
            raise ValueError("vector must contain finite numbers")
        return values

    def add(self, record_id: str, vector: list[float] | None, metadata: dict = None):
        """Without a *vector* the text is kept, and found by its words until ``fill``."""
        if not isinstance(record_id, str) or not record_id:
            raise ValueError("record id must be a nonempty string")
        if metadata is not None and not isinstance(metadata, dict):
            raise ValueError("metadata must be a dictionary")
        values = [] if vector is None else self._vector(vector)
        payload = json.dumps(metadata or {}, allow_nan=False)
        with _connection(self.path, create=True) as conn, conn:
            conn.execute(
                "INSERT INTO vectors VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(namespace, id) DO UPDATE SET "
                "vector=excluded.vector, metadata=excluded.metadata, "
                "timestamp=max(excluded.timestamp, vectors.timestamp + 0.000001)",
                (self.namespace, record_id, json.dumps(values), payload, time.time()),
            )

    def get(self, record_id: str) -> VectorRecord | None:
        with _connection(self.path, create=True) as conn:
            row = conn.execute(
                "SELECT vector, metadata, timestamp FROM vectors "
                "WHERE namespace=? AND id=?",
                (self.namespace, record_id),
            ).fetchone()
        if row is None:
            return None
        record = VectorRecord(record_id, json.loads(row["vector"]), json.loads(row["metadata"]))
        record.timestamp = row["timestamp"]
        return record

    def remove(self, record_id: str):
        with _connection(self.path, create=True) as conn, conn:
            conn.execute("DELETE FROM vectors WHERE namespace=? AND id=?", (self.namespace, record_id))

    def __len__(self) -> int:
        with _connection(self.path, create=True) as conn:
            return conn.execute("SELECT count(*) FROM vectors WHERE namespace=?", (self.namespace,)).fetchone()[0]

    def _revision(self, row: sqlite3.Row) -> str:
        identity = (str(self.path.absolute()), self.namespace, row["id"],
                    row["timestamp"], row["metadata"])
        return hashlib.sha256(json.dumps(identity).encode("utf-8")).hexdigest()

    def is_current(self, record_id: str, revision: str) -> bool:
        with _connection(self.path, create=True) as conn:
            row = conn.execute(
                "SELECT id, metadata, timestamp FROM vectors WHERE namespace=? AND id=?",
                (self.namespace, record_id),
            ).fetchone()
            return row is not None and self._revision(row) == revision

    def change_if_current(
        self, record_id: str, revision: str, *, text: str | None = None,
        vector: list[float] | None = None,
    ) -> bool:
        """Apply an edit or delete only to the exact record version displayed. A corrected text
        without its vector waits for the model."""
        if text is None and vector is not None:
            raise ValueError("a vector needs its text")
        values = self._vector(vector) if vector is not None else []
        with _connection(self.path, create=True) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT id, metadata, timestamp FROM vectors WHERE namespace=? AND id=?",
                (self.namespace, record_id),
            ).fetchone()
            if row is None or self._revision(row) != revision:
                return False
            if text is None:
                conn.execute("DELETE FROM vectors WHERE namespace=? AND id=?",
                             (self.namespace, record_id))
            else:
                metadata = {**json.loads(row["metadata"]), "text": text, "corrected_at": time.time()}
                conn.execute(
                    "UPDATE vectors SET vector=?, metadata=?, timestamp=? "
                    "WHERE namespace=? AND id=?",
                    (json.dumps(values), json.dumps(metadata, allow_nan=False),
                     max(time.time(), math.nextafter(row["timestamp"], math.inf)),
                     self.namespace, record_id),
                )
            return True

    def _search(self, query: list[float], k: int, sender: str | None = None) -> list[dict[str, Any]]:
        values = self._vector(query)
        if k <= 0:
            return []
        norm = math.hypot(*values)
        if norm == 0:
            return []
        heap: list[tuple[float, float, str, dict[str, Any]]] = []
        with _connection(self.path, create=True) as conn:
            rows = conn.execute(
                "SELECT id, vector, metadata, timestamp FROM vectors WHERE namespace=? AND vector<>'[]'",
                (self.namespace,),
            )
            for row in rows:
                metadata = json.loads(row["metadata"])
                if sender is not None and metadata.get("sender") != sender:
                    continue
                vector = json.loads(row["vector"])
                other_norm = math.hypot(*vector)
                score = math.fsum(
                    (x / norm) * (y / other_norm)
                    for x, y in zip(values, vector, strict=True)
                ) if other_norm else 0.0
                hit = {"id": row["id"], "score": score, "metadata": metadata,
                       "vector_revision": self._revision(row)}
                item = (score, row["timestamp"], row["id"], hit)
                if len(heap) < k:
                    heapq.heappush(heap, item)
                elif item > heap[0]:
                    heapq.heapreplace(heap, item)
        return [item[3] for item in sorted(heap, reverse=True)]

    def search(self, query: list[float], k: int = 5) -> list[dict[str, Any]]:
        return self._search(query, k)

    def search_words(self, query: str, k: int = 5, *, waiting_only: bool = False) -> list[dict[str, Any]]:
        """The texts that share a meaningful word with *query*, best first. Needs no model.
        *waiting_only*: those a search by vector cannot find yet."""
        with _connection(self.path, create=True) as conn:
            rows = [(row, metadata) for row in conn.execute(
                        "SELECT id, metadata, timestamp FROM vectors WHERE namespace=? AND (vector='[]' OR ?)",
                        (self.namespace, not waiting_only))
                    for metadata in (json.loads(row["metadata"]),) if isinstance(metadata.get("text"), str)]
        scores = fact_rules.word_scores(query, [metadata["text"] for _, metadata in rows])
        best = heapq.nlargest(max(0, k), ((score, row["timestamp"], row["id"], n)
                                          for n, (score, (row, _)) in enumerate(zip(scores, rows, strict=True)) if score > 0))
        return [{"id": rows[n][0]["id"], "score": score, "metadata": rows[n][1],
                 "vector_revision": self._revision(rows[n][0])} for score, _, _, n in best]

    def waiting(self, k: int | None = None) -> list[tuple[str, str, str]]:
        """``(id, revision, text)`` of the texts that have no vector yet, the oldest first."""
        with _connection(self.path, create=True) as conn:
            rows = conn.execute("SELECT id, metadata, timestamp FROM vectors WHERE namespace=? AND vector='[]' "
                                "ORDER BY timestamp, id LIMIT ?", (self.namespace, -1 if k is None else max(0, k)))
            return [(row["id"], self._revision(row), text) for row in rows
                    for text in (json.loads(row["metadata"]).get("text"),) if isinstance(text, str)]

    def fill(self, record_id: str, revision: str, vector: list[float]) -> bool:
        """Give a waiting text its vector; False when it changed meanwhile. It stays the version
        that was shown: only what the model says about it is added."""
        values = json.dumps(self._vector(vector))
        with _connection(self.path, create=True) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT id, metadata, timestamp FROM vectors WHERE namespace=? AND id=? AND vector='[]'",
                               (self.namespace, record_id)).fetchone()
            if row is None or self._revision(row) != revision:
                return False
            conn.execute("UPDATE vectors SET vector=? WHERE namespace=? AND id=?",
                         (values, self.namespace, record_id))
            return True

    def every(self) -> Iterator[dict]:
        """Every record; its vector is empty while the text waits for one."""
        with _connection(self.path, create=True) as conn:
            ids = [row[0] for row in conn.execute("SELECT id FROM vectors WHERE namespace=? ORDER BY timestamp, id",
                                                  (self.namespace,))]
        for record_id in ids:                     # one at a time: the file is free for others in between
            row = self.get(record_id)
            if row is not None:
                yield {"id": row.id, "vector": row.vector, "metadata": row.metadata}

    def search_by_text_subset(self, query: list[float], sender: str = None, k: int = 5) -> list[dict[str, Any]]:
        return self._search(query, k, sender)

    def recent(self, k: int) -> list[dict]:
        with _connection(self.path, create=True) as conn:
            rows = conn.execute(
                "SELECT id, metadata, timestamp FROM vectors WHERE namespace=? "
                "ORDER BY timestamp DESC, id LIMIT ?", (self.namespace, max(0, k)),
            )
            return [{"id": row["id"], "metadata": json.loads(row["metadata"]),
                     "vector_revision": self._revision(row)} for row in rows]

    def search_by_sender(self, sender: str, k: int = 10) -> list[dict]:
        if k <= 0:
            return []
        with _connection(self.path, create=True) as conn:
            rows = conn.execute(
                "SELECT id, metadata, timestamp FROM vectors "
                "WHERE namespace=? ORDER BY timestamp DESC",
                (self.namespace,),
            )
            hits = []
            for row in rows:
                metadata = json.loads(row["metadata"])
                if metadata.get("sender") == sender:
                    hits.append({"id": row["id"], "metadata": metadata,
                                 "timestamp": row["timestamp"],
                                 "vector_revision": self._revision(row)})
                    if len(hits) == k:
                        break
            return hits

    def remove_where(self, key: str, value: Any) -> int:
        with _connection(self.path, create=True) as conn, conn:
            return _delete_where(conn, key, value)

    def records_where(self, key: str, value: Any) -> list[dict]:
        with _connection(self.path, create=True) as conn:
            conn.execute("BEGIN")                                # both reads see the same rows
            rows = [conn.execute("SELECT id, vector, metadata FROM vectors WHERE rowid=?", (rowid,)).fetchone()
                    for rowid in _rowids_where(conn, key, value, self.namespace)]
        return [{"id": row["id"], "vector": json.loads(row["vector"]), "metadata": json.loads(row["metadata"])}
                for row in rows]

    def clear(self) -> None:
        with _connection(self.path, create=True) as conn, conn:
            conn.execute("DELETE FROM vectors")

"""What the owner changed on the memory map, kept across restarts (H206).

The default knowledge graph lives in memory: every start rebuilds it from the starter
entities (``seed_graph``), so an edit made on the map was undone by the next start and a
deleted starter entity came back. This small file holds only those deliberate changes,
written by the owner-facing routes (``POST`` / ``DELETE /api/kg/entities``):

* ``entities`` — each edited entity as the owner left it, put back after the seed;
* ``deleted`` — the *starter* entities the owner deleted, which the seed then leaves out.

It is not a store of the graph. What Nerva learns from chat stays on the bi-temporal
timeline as before, and the name of a deleted entity that is not a starter is not written
down: nothing would bring it back, so there is nothing to remember about it.

A graph with its own storage (Neo4j) already keeps edits, so there only ``deleted`` is
used. When Neo4j is configured but unreachable the hub runs on a stand-in graph; an edit
made there is not recorded, because it would never reach the server it was meant for.

``neo4j`` (H432) says which Neo4j this profile has written to, and whether the timeline went on
without it: the hub ran on another graph, or it did not answer. The next start that finds it
brings it in line (``IncrementalKGUpdater.catch_up``), and a forget goes there too.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from ..paths import data_path
from ..persistence import JsonStore
from .seed_graph import starter_names

logger = logging.getLogger("jarvis.memory.graph_edits")

#: Under the profile; ``data_purge.PURGE_MEMORY_FILES`` erases it by this name.
FILE = ("cognition", "graph_edits.json")

#: Who keeps an edited entity: this file, the graph's own storage, or nobody.
NATIVE, BACKEND, STAND_IN = "native", "backend", "stand_in"


def _address(graph=None) -> str:
    """``host:port`` of *graph*, or of the Neo4j this hub is set up for."""
    from . import graph as stores
    from .providers import host_of

    return host_of(getattr(graph, "url", None) or stores.NEO4J_URL)


def _row(graph, name: str) -> dict | None:
    """*name* as *graph* holds it now, in the form kept here; ``None`` when it does not."""
    entity = graph.get_entity(name)
    if entity is None:
        return None
    return {"type": entity.get("type") or "unknown", "properties": dict(entity.get("properties") or {})}


class GraphEdits(JsonStore):
    emptied_by_forget = False       # ``clear_memory``, which keeps the Neo4j that may still hold the map

    def __init__(self, path: str | Path | None = None, *, mode: str = NATIVE) -> None:
        self.mode = mode
        self._at = ""                      # the Neo4j in use (``started``)
        super().__init__(data_path(*FILE) if path is None else path)

    def _serialize(self):
        return {"entities": self._entities, "deleted": sorted(self._deleted),
                **({"neo4j": self._neo4j} if self._neo4j else {})}

    def _deserialize(self, raw) -> None:
        raw = raw if isinstance(raw, dict) else {}
        entities, deleted = raw.get("entities"), raw.get("deleted")
        self._entities = {
            name: {"type": row["type"], "properties": row["properties"]}
            for name, row in (entities.items() if isinstance(entities, dict) else ())
            if name and isinstance(row, dict) and isinstance(row.get("type"), str)
            and isinstance(row.get("properties"), dict)
        }
        self._deleted = {n for n in deleted if isinstance(n, str)} if isinstance(deleted, list) else set()
        mark = raw.get("neo4j")
        self._neo4j: dict | None = {"at": mark["at"], "behind": bool(mark.get("behind"))} \
            if isinstance(mark, dict) and isinstance(mark.get("at"), str) else None

    @property
    def deleted(self) -> frozenset[str]:
        """The starter entities the seed must leave out."""
        with self._lock:
            return frozenset(self._deleted)

    @property
    def edited(self) -> frozenset[str]:
        """The entities ``restore`` puts back."""
        with self._lock:
            return frozenset(self._entities) if self.mode == NATIVE else frozenset()

    def restore(self, graph, empty: bool = False) -> int:
        """Put the edited entities back into a freshly seeded in-memory graph, or into a Neo4j that
        was *empty* before the seed (H432). One that held something keeps its own."""
        if self.mode != NATIVE and not (self.mode == BACKEND and empty):
            return 0
        with self._lock:
            rows = [(name, row["type"], dict(row["properties"])) for name, row in self._entities.items()]
        for name, entity_type, properties in rows:
            graph.replace_entity(name, entity_type, properties)
        return len(rows)

    def record_edit(self, graph, name: str) -> bool:
        """Remember an edit *graph* accepted. ``True`` when it will survive a restart.

        What is kept is *name* as the graph holds it now, read under the lock: of two edits
        made at once the later one on the map is the one written down, whichever comes here last."""
        if self.mode != NATIVE:
            if self.mode == BACKEND:
                self.followed(True)
            return self.mode == BACKEND
        with self._lock:
            row = _row(graph, name)
            if row is None:                 # deleted meanwhile: there is nothing to bring back
                self._entities.pop(name, None)
                return self._saved()
            try:
                json.dumps({name: row}, ensure_ascii=False, allow_nan=False).encode("utf-8")
            except (TypeError, ValueError):
                # Half a character (a lone surrogate) cannot be in the file. Kept here it would
                # stop every later change from being written down too. NaN or an infinity fits the
                # file but no reply: kept, it would break the list of entities at every start.
                return False
            # A deleted starter made again stays in ``deleted``: its old relations must not
            # return with the seed. The entity itself is put back from here.
            self._entities[name] = row
            return self._saved()

    def record_delete(self, graph, name: str) -> bool:
        """Remember a deletion. ``True`` when the entity stays gone after a restart."""
        if self.mode == STAND_IN:
            return False
        with self._lock:
            row = self._entities.get(name)
            # Still on the map exactly as kept here: made again while this deletion was running.
            known = row is not None and row != _row(graph, name)
            if known:
                del self._entities[name]
            if name in starter_names() and name not in self._deleted:
                self._deleted.add(name)
                known = True
            return self._saved() if known else True

    def record_merge(self, name: str) -> bool:
        """*name* is now another entity (H447), which keeps its own type and properties: an
        edit kept under *name* must not bring it back beside that one."""
        with self._lock:
            return self._saved() if self._entities.pop(name, None) is not None else True

    def clear_memory(self) -> None:
        """Drop everything held here, in memory only: the forget that calls this backs the
        file up first and then erases it (``data_purge``)."""
        with self._lock:
            self._entities, self._deleted = {}, set()      # which Neo4j it was stays (``after_forget``)

    def after_forget(self) -> None:
        """The files were swept: write down again which Neo4j is in use, or still holds what was
        forgotten. A later forget must find it."""
        with self._lock:
            if self._neo4j:
                self._save()

    # ── the Neo4j this profile writes to, or left (H432) ──
    def started(self, graph, empty: bool = False) -> bool:
        """The hub starts on *graph*, which was *empty* before the seed. Whether it is a Neo4j the
        timeline went on without."""
        with self._lock:
            before = self._neo4j
            if self.mode == BACKEND:
                self._at = _address(graph)
                # No record: a version before this one, or another profile, may have filled it.
                behind = empty or before is None or before["behind"] or before["at"] != self._at
                self._neo4j = {"at": self._at, "behind": behind}
            elif self.mode == STAND_IN:
                self._neo4j = {"at": _address(), "behind": True}
            elif before is not None:
                self._neo4j = {**before, "behind": True}
            if self._neo4j != before:
                self._saved()
            return self.mode == BACKEND and self._neo4j["behind"]

    def caught_up(self) -> None:
        with self._lock:
            self._neo4j = {"at": self._at, "behind": False}
            self._saved()

    def followed(self, ok: bool) -> None:
        """Something was written to the graph in use; *ok* when it took it. Until the next start that
        finds a Neo4j answering, one miss leaves it behind."""
        if self.mode != BACKEND or not self._at:
            return
        with self._lock:
            mark = {"at": self._at, "behind": not ok or bool(self._neo4j and self._neo4j["behind"])}
            if mark != self._neo4j:
                self._neo4j = mark
                self._saved()

    def forget_where_left(self) -> bool:
        """Empty the Neo4j this profile wrote to and does not use now; ``False`` when there is none.
        Raises, in the owner's words, when it still holds what it had. Blocking."""
        with self._lock:
            mark = self._neo4j
        if self.mode == BACKEND or mark is None:
            return False
        from .graph import Neo4jGraph

        way_out = "Start Nerva with KNOWLEDGE_GRAPH_BACKEND=neo4j while it answers and forget again, or empty it yourself."
        if mark["at"] != _address():
            raise RuntimeError(f"Neo4j at {mark['at']} still holds what Nerva kept there, unless you emptied or "
                               f"removed it, and NEO4J_URL now names another address. Set it back. {way_out}")
        try:
            Neo4jGraph().clear()
        except Exception as exc:
            raise RuntimeError(f"Neo4j at {mark['at']} still holds what Nerva kept there, unless you emptied or "
                               f"removed it ({exc}). {way_out}") from exc
        with self._lock:
            self._neo4j = None
        return True

    def _saved(self) -> bool:
        try:
            self._save()
        except (OSError, TypeError, ValueError):
            logger.warning("a change on the memory map could not be written down; it lasts until the restart",
                           exc_info=True)
            return False
        return True

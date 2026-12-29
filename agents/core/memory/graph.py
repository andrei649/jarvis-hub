import json
import logging
import os
import threading
from abc import ABC, abstractmethod
from typing import Optional

import httpx

from agents.core.env_config import env_plain, env_str
from agents.core.outbound import sync_client_options
from agents.core.secret_refs import reference_in_env
from agents.core.validation import (
    coerce_kg_label,
    coerce_kg_rel_type,
    is_safe_kg_label,
    is_safe_kg_rel_type,
    is_safe_property_key,
)

logger = logging.getLogger("jarvis.memory.graph")

NEO4J_URL = os.getenv("NEO4J_URL", "http://localhost:7474")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
NEO4J_PASSWORD = env_plain("NEO4J_PASSWORD") if "NEO4J_PASSWORD" in os.environ else "neo4j"
#: How many lines ``Neo4jGraph.draw`` sends in one request, which counts whole or not at all.
DRAWN_AT_ONCE = 100


class KnowledgeGraph(ABC):
    """Abstract knowledge graph interface."""

    @abstractmethod
    def add_entity(self, name: str, entity_type: str, properties: dict = None) -> bool:
        ...

    @abstractmethod
    def add_relation(self, source: str, relation: str, target: str, properties: dict = None) -> bool:
        ...

    @abstractmethod
    def query(self, cypher: str, params: dict = None) -> list[dict]:
        ...

    @abstractmethod
    def get_entity(self, name: str) -> Optional[dict]:
        ...

    @abstractmethod
    def get_relations(self, name: str, direction: str = "both") -> list[dict]:
        ...

    @abstractmethod
    def search(self, keyword: str) -> list[dict]:
        ...

    # ── H12.3 editing surface (view / delete) ──────────────────────────────
    @abstractmethod
    def list_entities(self, limit: int = 100) -> list[dict]:
        ...

    @abstractmethod
    def delete_entity(self, name: str) -> bool:
        ...

    # ── H206 explorer surface (non-abstract: older backends keep working) ──
    def replace_entity(self, name: str, entity_type: str, properties: dict = None) -> bool:
        """Write the entity with EXACTLY these properties (an owner edit: a removed
        property must go). ``add_entity`` is the merge-style writer other callers use;
        backends whose ``add_entity`` already replaces need not override this."""
        return self.add_entity(name, entity_type, properties)

    def ensure_entity(self, name: str, entity_type: str = "unknown") -> bool:
        """Create the entity if it does not exist; NEVER touch an existing one.

        Per-turn ingestion names entities it has only seen in a sentence. It used to
        call ``add_entity(name, "unknown")``, which replaced the type and properties
        of an entity the owner had typed or edited in the memory explorer."""
        if self.get_entity(name) is not None:
            return True
        return self.add_entity(name, entity_type)

    def relation_type(self, relation: str) -> str:
        """How this store spells *relation* on a line: what ``get_relations`` gives back for it."""
        return relation

    def draw(self, lines: list[tuple[str, str, str, dict]]) -> bool:
        """H432 — draw many lines ``(source, relation, target, properties)`` at once, their
        entities created where missing and never changed. ``False`` when some are not there."""
        ok = True
        for source, relation, target, properties in lines:
            ok = (self.ensure_entity(source) and self.ensure_entity(target)
                  and self.add_relation(source, relation, target, properties)) and ok
        return ok

    def list_relations(self, limit: int = 500, names: Optional[list] = None) -> list[dict]:
        """Up to *limit* relations as ``{source, relation, target}`` (no properties).
        With *names*, only relations whose BOTH ends are in that list: on a big graph a
        global ``LIMIT`` returns an arbitrary sample whose edges mostly leave the set."""
        return []

    def last_error(self) -> Optional[str]:
        """Why the last call on THIS thread could not ask the backend (``None`` = it could).
        Lets a caller tell "no such entity" from "the graph did not answer"."""
        return None

    @abstractmethod
    def delete_relation(self, source: str, relation: str, target: str) -> bool:
        ...

    def merge_entity(self, name: str, into: str) -> bool:
        """H447 — move every relation of *name* to *into*, then remove *name*. ``False``
        when *name* is not in the graph. *into* keeps its own type and properties."""
        if self.get_entity(name) is None:
            return False
        self.ensure_entity(into)

        def far_end(rel: dict, near: str) -> str:
            # A backend may report an incoming edge from the asked node's side.
            return rel["source"] if rel["source"] != near else rel["target"]

        for direction in ("outgoing", "incoming"):
            there = {(r["relation"], far_end(r, into)) for r in self.get_relations(into, direction)}
            for rel in self.get_relations(name, direction):
                other = far_end(rel, name)
                if other in (name, into) or (rel["relation"], other) in there:
                    continue
                ends = (into, other) if direction == "outgoing" else (other, into)
                if not self.add_relation(ends[0], rel["relation"], ends[1], rel.get("properties")):
                    return False           # keep *name*: nothing is dropped that was not moved
        return self.delete_entity(name)

    @abstractmethod
    def clear(self) -> None:
        """Remove every entity and relation. Backs ``POST /api/admin/forget`` (AUDIT-2).

        Abstract on purpose — see the matching note on ``VectorStore.clear``. No
        implementation defined it, and ``data_purge.clear_live_memory`` called it behind
        ``hasattr``, so under the documented neo4j backend every triple survived a forget
        permanently while the purge reported success.

        Implementations MUST raise on failure rather than degrade quietly. Everywhere
        else in this class a swallowed error means a stale read; here it means the owner
        was told their data was deleted when it was not.
        """
        ...


class InMemoryGraph(KnowledgeGraph):
    """Fallback — simple dict-based graph."""

    def __init__(self):
        self.entities: dict[str, dict] = {}
        self.relations: list[dict] = []

    def clear(self) -> None:
        self.entities.clear()
        self.relations.clear()

    def add_entity(self, name: str, entity_type: str, properties: dict = None) -> bool:
        props = properties or {}
        self.entities[name] = {
            "name": name,
            "type": entity_type,
            "properties": props,
        }
        return True

    def ensure_entity(self, name: str, entity_type: str = "unknown") -> bool:
        if name not in self.entities:
            self.add_entity(name, entity_type)
        return True

    def list_relations(self, limit: int = 500, names: Optional[list] = None) -> list[dict]:
        wanted = set(names) if names is not None else None
        rels = [r for r in self.relations if wanted is None or (r["source"] in wanted and r["target"] in wanted)]
        return [{"source": r["source"], "relation": r["relation"], "target": r["target"]}
                for r in rels[:max(1, limit)]]

    def add_relation(self, source: str, relation: str, target: str, properties: dict = None) -> bool:
        if source not in self.entities:
            self.entities[source] = {"name": source, "type": "unknown", "properties": {}}
        if target not in self.entities:
            self.entities[target] = {"name": target, "type": "unknown", "properties": {}}
        self.relations.append({
            "source": source,
            "relation": relation,
            "target": target,
            "properties": properties or {},
        })
        return True

    def query(self, cypher: str, params: dict = None) -> list[dict]:
        return []

    def get_entity(self, name: str) -> Optional[dict]:
        return self.entities.get(name)

    def get_relations(self, name: str, direction: str = "both") -> list[dict]:
        results = []
        for rel in self.relations:
            if direction == "outgoing" and rel["source"] == name:
                results.append(rel)
            elif direction == "incoming" and rel["target"] == name:
                results.append(rel)
            elif direction == "both" and (rel["source"] == name or rel["target"] == name):
                results.append(rel)
        return results

    def search(self, keyword: str) -> list[dict]:
        kw = keyword.lower()
        results = []
        for name, ent in self.entities.items():
            if kw in name.lower():
                results.append(ent)
            props = ent.get("properties", {})
            for val in props.values():
                if kw in str(val).lower():
                    results.append(ent)
                    break
        return results

    def list_entities(self, limit: int = 100) -> list[dict]:
        return list(self.entities.values())[:max(1, limit)]

    def delete_entity(self, name: str) -> bool:
        if name not in self.entities:
            return False
        del self.entities[name]
        # Drop any relations that touch the removed entity.
        self.relations = [
            r for r in self.relations if r["source"] != name and r["target"] != name
        ]
        return True

    def delete_relation(self, source: str, relation: str, target: str) -> bool:
        before = len(self.relations)
        self.relations = [
            r for r in self.relations
            if not (r["source"] == source and r["relation"] == relation and r["target"] == target)
        ]
        return len(self.relations) < before


def _neo4j_property_value(value: object) -> object:
    """Coerce *value* into something Neo4j can actually store as a property.

    WV-170: Neo4j accepts only primitives and arrays of them, so a map-valued
    property makes the whole statement fail and drops the ENTIRE node — and the real
    writer path sends one (``worldview_sync._details`` nests the ontology properties
    under ``details``), so on Neo4j those geo-events were never created while
    ``InMemoryGraph`` stored them happily. JSON is the coercion because ``search()``
    scans ``toString(n[k])``: a keyword nested in the map stays findable that way.
    Arrays are serialised too even though Neo4j stores them, because ``toString``
    raises on a list — one such property would fail the property scan for every node.
    Sorted keys keep a re-sync idempotent.
    """
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return json.dumps(value, ensure_ascii=False, default=str, sort_keys=True)


class Neo4jGraph(KnowledgeGraph):
    """Neo4j via REST API (no driver needed)."""

    def __init__(self, url: str = None, user: str = None, password: str = None):
        self.url = (url or NEO4J_URL).rstrip("/")
        self.user = user or NEO4J_USER
        self.password = password or NEO4J_PASSWORD
        self._own_password = bool(password)
        self._tx_url = f"{self.url}/db/neo4j/tx/commit"
        self._connected = None  # lazy check
        # Why the last _call_neo4j on THIS thread degraded to [] (None = it did not).
        # Lets a caller tell "no rows" from "could not ask" without changing the
        # swallow-and-return-[] contract every read here relies on.
        self._tls = threading.local()
        logger.info(f"Neo4jGraph configured at {self.url} (user={self.user})")

    @property
    def _auth(self) -> httpx.BasicAuth:
        """One written as a reference to a stored secret (H272) is read there at each request."""
        named = not self._own_password and reference_in_env("NEO4J_PASSWORD")
        return httpx.BasicAuth(self.user, env_str("NEO4J_PASSWORD") if named else self.password)

    def _check_connection(self) -> bool:
        if self._connected is not None:
            return self._connected
        # WV-170: probe by COMMITTING a trivial statement on the very endpoint every
        # other method here uses. Neo4j 5 serves `/db/<db>/tx` and `/tx/commit` on
        # POST only, so the previous `GET /db/neo4j/tx` was answered 405 by a
        # perfectly healthy server, the backend was declared unreachable, and the
        # live lane never ran a single query. `RETURN 1` also keeps this fail-closed
        # where a bare liveness ping would not: wrong credentials (401), a missing
        # database and a listener that isn't Neo4j all fail it, because only a 200
        # whose body carries no `errors` counts as connected.
        try:
            with httpx.Client(timeout=httpx.Timeout(5.0), **sync_client_options(base_url=self._tx_url)) as client:
                resp = client.post(
                    self._tx_url,
                    json={"statements": [{"statement": "RETURN 1"}]},
                    auth=self._auth,
                )
                self._connected = (
                    resp.status_code == 200 and not (resp.json().get("errors") or [])
                )
                if not self._connected:
                    logger.warning(
                        "Neo4j at %s rejected the probe (HTTP %s) — falling back to "
                        "in-memory graph", self._tx_url, resp.status_code)
        except Exception as exc:
            # Wider than the old httpx.TransportError on purpose: a 200 that isn't
            # JSON (i.e. not Neo4j at all) surfaces as a decode error and must fail
            # closed too, not propagate out of a connectivity check.
            self._connected = False
            logger.warning("Neo4j unreachable (%s) — falling back to in-memory graph", exc)
        return self._connected

    def _call_neo4j(self, statements: list[dict]) -> list[dict]:
        self._tls.error = None
        if not self._check_connection():
            self._tls.error = "unreachable"
            return []
        try:
            with httpx.Client(timeout=httpx.Timeout(10.0), **sync_client_options(base_url=self._tx_url)) as client:
                resp = client.post(
                    self._tx_url,
                    json={"statements": statements},
                    auth=self._auth,
                )
                resp.raise_for_status()
                body = resp.json()
                # A rejected statement comes back as HTTP 200 with a populated
                # `errors` array, so without this the caller only sees "no results".
                errors = body.get("errors") or []
                if errors:
                    self._tls.error = "rejected"
                    logger.warning("Neo4j rejected the statement(s): %s", errors)
                return body.get("results", [])
        except Exception as e:
            self._tls.error = str(e) or "failed"
            logger.warning(f"Neo4j query failed: {e}")
            return []

    def query(self, cypher: str, params: dict = None) -> list[dict]:
        results = self._call_neo4j([{"statement": cypher, "parameters": params or {}}])
        rows = []
        for result in results:
            columns = result.get("columns", [])
            for row_data in result.get("data", []):
                row = {}
                for col, val in zip(columns, row_data.get("row", [])):
                    row[col] = val
                rows.append(row)
        return rows

    def add_entity(self, name: str, entity_type: str, properties: dict = None) -> bool:
        return self._write_entity(name, entity_type, properties, replace=False)

    def replace_entity(self, name: str, entity_type: str, properties: dict = None) -> bool:
        """The explorer's edit: ``SET n = {...}`` so a removed property really goes."""
        return self._write_entity(name, entity_type, properties, replace=True)

    def last_error(self) -> Optional[str]:
        return getattr(self._tls, "error", None)

    def _write_entity(self, name: str, entity_type: str, properties: dict, replace: bool) -> bool:
        # AUD-12 (F11): the label is interpolated into Cypher (Neo4j can't
        # parameterise it), so coerce it to a safe identifier — a legitimate
        # type passes through unchanged (mirrors the old ``capitalize()``); only
        # a non-identifier value collapses to ``Entity`` and can't break out of
        # the query. Property *keys* are interpolated as map keys too, so drop
        # any that aren't bare identifiers.
        label = coerce_kg_label(entity_type)
        # Property parameters are namespaced `p_<key>`; the structural ones are not.
        # They used to share one flat namespace — `{"name": name, **props}` — so a
        # property literally called `name` REPLACED the entity's own name in both the
        # MERGE pattern and the SET, silently creating or updating a different node
        # than the caller asked for. Property keys come from LLM extraction and from
        # ingested content, so "nobody would send that" is not an argument.
        # `key -> "p_" + key` is injective, so no two properties can collide either.
        props = {
            k: _neo4j_property_value(v)
            for k, v in (properties or {}).items()
            if is_safe_property_key(k)
        }
        if "name" in props:
            logger.warning(
                "add_entity(%r): dropping a 'name' property — the entity's own name "
                "is structural and cannot be overridden by a property", name)
            props.pop("name")
        pairs = ["name: $name"] + [f"{k}: $p_{k}" for k in props]
        params = {"name": name, **{f"p_{k}": v for k, v in props.items()}}
        # `replace` (the explorer's edit only) must make a removed property really go, which
        # `+=` alone does not do. It is `+=` plus an explicit REMOVE of each stored property
        # the edit left out, NOT `SET n = {...}`: that would also wipe every stored property
        # whose key cannot be interpolated (`event-id`, `geo.lat`), which the dialog can show
        # but never write back. Those keys are left alone. Every other writer
        # (manager.add_fact, house projection, seed) keeps merging with `+=`.
        # A type edit must RELABEL the node. `MERGE (n:<new label> {name})` matches only
        # nodes that already carry the new label, so changing Unknown -> Person created
        # a second node with the same name next to the first.
        try:
            existing, stored_keys = self._node_shape(name)
        except RuntimeError as exc:
            # Could not ask: writing now could MERGE a duplicate next to a node that
            # exists under another label. Refuse instead.
            logger.warning("add_entity(%r) not written: label lookup failed (%s)", name, exc)
            return False
        if existing is not None:
            # Labels compare case-insensitively: get_entity reports labels lower-cased and
            # coerce_kg_label capitalises, so an edit that keeps the type must not turn a
            # node labelled `ReconWindow` into `Reconwindow`.
            keep = any(lb.lower() == label.lower() for lb in existing)
            stale = [] if keep else [lb for lb in existing if is_safe_kg_label(lb)]
            clauses = []
            if stale:
                clauses.append(f"REMOVE n:{':'.join(f'`{lb}`' for lb in stale)}")
            if replace:
                gone = [k for k in stored_keys if k != "name" and k not in props and is_safe_property_key(k)]
                if gone:
                    clauses.append("REMOVE " + ", ".join(f"n.`{k}`" for k in gone))
            if not keep:
                clauses.append(f"SET n:`{label}`")
            clauses.append(f"SET n += {{{', '.join(pairs)}}}")
            cypher = f"MATCH (n {{name: $name}}) {' '.join(clauses)} RETURN n"
        else:
            cypher = f"MERGE (n:{label} {{name: $name}}) SET n += {{{', '.join(pairs)}}} RETURN n"
        results = self._call_neo4j([{"statement": cypher, "parameters": params}])
        return len(results) > 0

    def _labels_of(self, name: str) -> Optional[list[str]]:
        """Labels of the node called *name*; ``None`` when there is no such node.

        Raises ``RuntimeError`` when Neo4j could not be asked (unreachable / rejected),
        which is not the same answer as "no such node"."""
        return self._node_shape(name)[0]

    def _node_shape(self, name: str) -> tuple[Optional[list[str]], list[str]]:
        """``(labels, stored property keys)`` of the node called *name*; labels are ``None``
        when there is no such node. Raises ``RuntimeError`` like ``_labels_of``."""
        results = self._call_neo4j([{
            "statement": "MATCH (n {name: $name}) RETURN labels(n) AS labels, keys(n) AS keys",
            "parameters": {"name": name},
        }])
        error = getattr(self._tls, "error", None)
        if error:
            raise RuntimeError(error)
        found = False
        labels: list[str] = []
        keys: list[str] = []
        for result in results:
            for row_data in result.get("data", []):
                row = row_data.get("row") or [[]]
                if isinstance(row[0], list):
                    found = True
                    labels.extend(str(lb) for lb in row[0])
                    if len(row) > 1 and isinstance(row[1], list):
                        keys.extend(k for k in row[1] if isinstance(k, str))
        return (labels if found else None), keys

    @staticmethod
    def _ensure_statement(name: str, entity_type: str = "unknown") -> dict:
        # Bare MERGE on the name matches the node whatever its labels are, so it can
        # never duplicate an entity the owner re-typed; the label only applies on create.
        label = coerce_kg_label(entity_type)
        return {"statement": f"MERGE (n {{name: $name}}) ON CREATE SET n:{label} RETURN n", "parameters": {"name": name}}

    def ensure_entity(self, name: str, entity_type: str = "unknown") -> bool:
        return len(self._call_neo4j([self._ensure_statement(name, entity_type)])) > 0

    def relation_type(self, relation: str) -> str:
        return coerce_kg_rel_type(relation)

    def draw(self, lines: list[tuple[str, str, str, dict]]) -> bool:
        ok = True
        for at in range(0, len(lines), DRAWN_AT_ONCE):
            self._call_neo4j([statement for source, relation, target, properties in lines[at:at + DRAWN_AT_ONCE]
                              for statement in (self._ensure_statement(source), self._ensure_statement(target),
                                                self._relation_statement(source, relation, target, properties))])
            if error := self.last_error():
                ok = False
                if error != "rejected":        # it does not answer: do not wait for it once per request
                    break
        return ok

    def list_relations(self, limit: int = 500, names: Optional[list] = None) -> list[dict]:
        if names is not None:
            return self.query(
                "MATCH (a)-[r]->(b) WHERE a.name IN $names AND b.name IN $names "
                "RETURN a.name AS source, type(r) AS relation, b.name AS target LIMIT $limit",
                {"limit": max(1, limit), "names": list(names)},
            )
        return self.query(
            "MATCH (a)-[r]->(b) RETURN a.name AS source, type(r) AS relation, "
            "b.name AS target LIMIT $limit",
            {"limit": max(1, limit)},
        )

    @staticmethod
    def _relation_statement(source: str, relation: str, target: str, properties: dict = None) -> dict:
        # AUD-12 (F11): the relationship type is interpolated into Cypher, so
        # coerce it to a safe identifier (a legitimate or free-form-but-safe type
        # like WORKS_AT or DAUGHTER is kept; only a non-identifier collapses to
        # RELATED_TO). Drop property keys that aren't bare identifiers.
        rel = coerce_kg_rel_type(relation)
        props = {
            k: _neo4j_property_value(v)
            for k, v in (properties or {}).items()
            if is_safe_property_key(k)
        }
        # Same namespacing as add_entity, and the same reason. `{"source": source,
        # "target": target, **props}` let a relation property named `source` or
        # `target` override the NODE IDENTITY: the MERGE patterns bind
        # `{name: $source}` / `{name: $target}`, so the relation was silently
        # attached between two entirely different nodes. Under `p_<key>` such a
        # property is stored on the relation, which is what it was meant to be.
        prop_pairs = ", ".join(f"{k}: $p_{k}" for k in props)
        set_clause = f" SET r += {{{prop_pairs}}}" if props else ""
        cypher = (
            f"MERGE (a {{name: $source}}) "
            f"MERGE (b {{name: $target}}) "
            f"MERGE (a)-[r:{rel} {{}}]->(b){set_clause} "
            f"RETURN a, r, b"
        )
        params = {"source": source, "target": target,
                  **{f"p_{k}": v for k, v in props.items()}}
        return {"statement": cypher, "parameters": params}

    def add_relation(self, source: str, relation: str, target: str, properties: dict = None) -> bool:
        return len(self._call_neo4j([self._relation_statement(source, relation, target, properties)])) > 0

    def get_entity(self, name: str) -> Optional[dict]:
        rows = self.query(
            "MATCH (n {name: $name}) RETURN n, labels(n) AS labels",
            {"name": name},
        )
        if not rows:
            return None
        row = rows[0]
        node = row.get("n", {})
        return {
            "name": node.get("name", name),
            "type": (row.get("labels", []) + ["unknown"])[0].lower(),
            "properties": {k: v for k, v in node.items() if k != "name"},
        }

    def get_relations(self, name: str, direction: str = "both") -> list[dict]:
        if direction == "outgoing":
            pattern = "(n)-[r]->(m)"
        elif direction == "incoming":
            pattern = "(n)<-[r]-(m)"
        else:
            pattern = "(n)-[r]-(m)"
        cypher = (
            f"MATCH {pattern} "
            "WHERE n.name = $name OR (n.name IS NULL AND n.name = $name) "
            "RETURN n.name AS source, type(r) AS relation, m.name AS target, properties(r) AS properties"
        )
        rows = self.query(cypher, {"name": name})
        for row in rows:
            row["properties"] = row.get("properties", {})
        return rows

    def search(self, keyword: str) -> list[dict]:
        # Match on the node name OR any of its string-ish properties, mirroring
        # InMemoryGraph.search (name OR any property). Without the property scan a
        # geo-event whose AOI/source/details live only in properties (e.g. a
        # ReconWindow with no resolvable AOI in its name) is unfindable on Neo4j.
        # Injection-safe: the keyword is parameterised and property keys are read
        # from the node itself via keys(n) — no string interpolation of input.
        rows = self.query(
            "MATCH (n) WHERE toLower(toString(n.name)) CONTAINS toLower($keyword) "
            "OR any(k IN keys(n) WHERE toLower(toString(n[k])) CONTAINS toLower($keyword)) "
            "RETURN n, labels(n) AS labels LIMIT 50",
            {"keyword": keyword},
        )
        results = []
        for row in rows:
            node = row.get("n", {})
            results.append({
                "name": node.get("name", ""),
                "type": (row.get("labels", []) + ["unknown"])[0].lower(),
                "properties": {k: v for k, v in node.items() if k != "name"},
            })
        return results

    def list_entities(self, limit: int = 100) -> list[dict]:
        rows = self.query(
            "MATCH (n) RETURN n, labels(n) AS labels LIMIT $limit",
            {"limit": max(1, limit)},
        )
        results = []
        for row in rows:
            node = row.get("n", {})
            results.append({
                "name": node.get("name", ""),
                "type": (row.get("labels", []) + ["unknown"])[0].lower(),
                "properties": {k: v for k, v in node.items() if k != "name"},
            })
        return results

    def clear(self) -> None:
        """Delete every node and relationship, and RAISE if it did not happen.

        Deliberately different from every other method here. The rest of this class
        degrades quietly on a Neo4j problem because the cost is a stale read; a failed
        wipe during ``POST /api/admin/forget`` means the owner was told their knowledge
        graph was deleted when it was not. That is the AUDIT-2 finding, so this one
        reports.

        Scope note, stated because it matters: this clears the WHOLE configured Neo4j
        database, not only Nerva-written nodes. ``add_relation`` MERGEs bare
        ``(a {name: ...})`` nodes with no Nerva label, so there is no label that reliably
        identifies our data and a scoped delete would silently miss some of it — which is
        the exact failure mode being fixed. Point ``NEO4J_URL`` at a database Nerva owns.
        """
        if not self._check_connection():
            raise RuntimeError(
                f"knowledge-graph wipe failed: Neo4j at {self.url} is unreachable. The "
                "graph still holds your data — do not report this forget as complete."
            )
        try:
            with httpx.Client(timeout=httpx.Timeout(30.0), **sync_client_options(base_url=self._tx_url)) as client:
                resp = client.post(
                    self._tx_url,
                    json={"statements": [{"statement": "MATCH (n) DETACH DELETE n"}]},
                    auth=self._auth,
                )
                resp.raise_for_status()
                errors = resp.json().get("errors") or []
        except Exception as exc:
            raise RuntimeError(f"knowledge-graph wipe failed: {exc}") from exc
        if errors:
            raise RuntimeError(f"knowledge-graph wipe failed: {errors}")

    def delete_entity(self, name: str) -> bool:
        results = self._call_neo4j([{
            "statement": "MATCH (n {name: $name}) DETACH DELETE n RETURN count(n) AS deleted",
            "parameters": {"name": name},
        }])
        # The aggregate answers one row even when nothing matched (count 0): True only when
        # a node really left the graph, so the route can tell "deleted" from "never there".
        for result in results:
            for row_data in result.get("data", []):
                row = row_data.get("row") or []
                if row and isinstance(row[0], int) and not isinstance(row[0], bool) and row[0] > 0:
                    return True
        return False

    def delete_relation(self, source: str, relation: str, target: str) -> bool:
        # AUD-12 (F11): refuse a non-identifier relationship type rather than
        # coerce it — coercing a delete could remove the wrong (RELATED_TO) edge.
        # The direct API rejects these with 400 before reaching here.
        if not is_safe_kg_rel_type(relation):
            logger.warning("delete_relation refused: %r is not a safe Cypher identifier", relation)
            return False
        rel = coerce_kg_rel_type(relation)  # guaranteed to pass through unchanged
        cypher = (
            f"MATCH (a {{name: $source}})-[r:{rel}]->(b {{name: $target}}) "
            "DELETE r RETURN count(r) AS deleted"
        )
        results = self._call_neo4j([{
            "statement": cypher,
            "parameters": {"source": source, "target": target},
        }])
        return len(results) > 0


def keeps_its_own_data(graph) -> bool:
    """Whether *graph* stores its entities outside this process (they survive a restart)."""
    return isinstance(graph, Neo4jGraph)


def create_graph(backend: str = None) -> KnowledgeGraph:
    """Factory: create a KnowledgeGraph from env or explicit backend."""
    backend = backend or os.getenv("KNOWLEDGE_GRAPH_BACKEND", "memory")
    if backend == "neo4j":
        graph = Neo4jGraph()
        if graph._check_connection():
            logger.info("Using Neo4j knowledge graph backend")
            return graph
        logger.warning("Neo4j requested but unreachable — using in-memory fallback")
    return InMemoryGraph()

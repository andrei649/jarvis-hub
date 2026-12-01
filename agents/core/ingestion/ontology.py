"""ontology.py — 0.37 Shared Entity Ontology & Governed Cross-Agent Knowledge Sharing.

Defines a typed entity schema across personal-memory ingestion and agent derived
knowledge, plus a ``DataSpaces``-enforced registry so one agent may read another
agent's derived entities *only* when allowed by the owner's DataSpaces ACL.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agents.core.data_spaces import DataSpaces
from agents.core.paths import data_path
from agents.core.persistence import JsonStore

ONTOLOGY_KINDS = frozenset({
    "person",
    "project",
    "organization",
    "concept",
    "decision",
    "artifact",
    "event",
    "location",
})

DEFAULT_ONTOLOGY_PATH = data_path("ingestion", "shared_ontology.json")
_MAX_ENTITIES = 5000
_MAX_SUMMARY_CHARS = 1000
_MAX_NAME_CHARS = 200


def _entity_id(kind: str, name: str, space: str) -> str:
    canonical = f"{kind.strip().lower()}:{space.strip().lower()}:{name.strip().lower()}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class SharedEntity:
    """One typed ontology record with auditable agent & provenance attribution."""

    id: str
    kind: str
    name: str
    summary: str = ""
    source_agent: str = "jarvis"
    space: str = "general"
    confidence: float = 1.0
    provenance_id: str | None = None
    attributes: dict[str, Any] = field(default_factory=dict)
    updated_at: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        norm_kind = (self.kind or "").strip().lower()
        if norm_kind not in ONTOLOGY_KINDS:
            raise ValueError(f"unsupported ontology kind: {self.kind!r}")
        norm_name = (self.name or "").strip()[:_MAX_NAME_CHARS]
        if not norm_name:
            raise ValueError("entity name is required")
        norm_space = (self.space or "general").strip().lower() or "general"
        norm_agent = (self.source_agent or "jarvis").strip().lower() or "jarvis"
        conf = max(0.0, min(1.0, float(self.confidence)))
        object.__setattr__(self, "kind", norm_kind)
        object.__setattr__(self, "name", norm_name)
        object.__setattr__(self, "summary", (self.summary or "").strip()[:_MAX_SUMMARY_CHARS])
        object.__setattr__(self, "source_agent", norm_agent)
        object.__setattr__(self, "space", norm_space)
        object.__setattr__(self, "confidence", round(conf, 4))
        if not self.id:
            object.__setattr__(self, "id", _entity_id(norm_kind, norm_name, norm_space))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "summary": self.summary,
            "source_agent": self.source_agent,
            "space": self.space,
            "confidence": self.confidence,
            "provenance_id": self.provenance_id,
            "attributes": dict(self.attributes or {}),
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> SharedEntity:
        return cls(
            id=str(raw.get("id") or ""),
            kind=str(raw.get("kind") or ""),
            name=str(raw.get("name") or ""),
            summary=str(raw.get("summary") or ""),
            source_agent=str(raw.get("source_agent") or "jarvis"),
            space=str(raw.get("space") or "general"),
            confidence=float(raw.get("confidence", 1.0)),
            provenance_id=str(raw["provenance_id"]) if raw.get("provenance_id") else None,
            attributes=dict(raw.get("attributes") or {}),
            updated_at=float(raw.get("updated_at") or time.time()),
        )


class SharedKnowledgeRegistry(JsonStore):
    """Persistent shared ontology store with governed ``DataSpaces`` read filtering."""

    def __init__(
        self,
        path: str | Path = DEFAULT_ONTOLOGY_PATH,
        *,
        data_spaces: DataSpaces | None = None,
        max_entities: int = _MAX_ENTITIES,
    ) -> None:
        self._max_entities = max(1, int(max_entities))
        self._data_spaces = data_spaces
        super().__init__(path)

    def _serialize(self) -> dict[str, Any]:
        return {"entities": [e.to_dict() for e in self._entities.values()]}

    def _deserialize(self, raw: Any) -> None:
        self._entities: dict[str, SharedEntity] = {}
        items = raw.get("entities", []) if isinstance(raw, dict) else []
        for item in items:
            if not isinstance(item, Mapping):
                continue
            try:
                ent = SharedEntity.from_dict(item)
            except (ValueError, TypeError):
                continue
            self._entities[ent.id] = ent

    def publish(
        self,
        *,
        kind: str,
        name: str,
        summary: str = "",
        source_agent: str = "jarvis",
        space: str = "general",
        confidence: float = 1.0,
        provenance_id: str | None = None,
        attributes: Mapping[str, Any] | None = None,
    ) -> SharedEntity:
        entity = SharedEntity(
            id=_entity_id(kind, name, space),
            kind=kind,
            name=name,
            summary=summary,
            source_agent=source_agent,
            space=space,
            confidence=confidence,
            provenance_id=provenance_id,
            attributes=dict(attributes or {}),
        )
        with self._lock:
            self._entities[entity.id] = entity
            if len(self._entities) > self._max_entities:
                oldest = sorted(self._entities.values(), key=lambda e: e.updated_at)
                for stale in oldest[: len(self._entities) - self._max_entities]:
                    self._entities.pop(stale.id, None)
            self._save()
        return entity

    def read_for_agent(
        self,
        reader_agent: str,
        *,
        kind: str | None = None,
        query: str | None = None,
        source_agent: str | None = None,
        spaces: DataSpaces | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Return derived entities readable by *reader_agent* under DataSpaces ACLs."""
        reader = (reader_agent or "").strip().lower()
        if not reader:
            raise ValueError("reader_agent is required")
        acl = spaces or self._data_spaces
        want_kind = kind.strip().lower() if kind else None
        want_source = source_agent.strip().lower() if source_agent else None
        needle = query.strip().lower() if query else ""
        cap = max(1, min(int(limit), 500))

        matched: list[SharedEntity] = []
        for ent in sorted(self._entities.values(), key=lambda e: e.updated_at, reverse=True):
            # An agent may always read its own entities; cross-agent reads obey DataSpaces.
            if ent.source_agent != reader and acl is not None and not acl.can_access(reader, ent.space):
                continue
            if want_kind and ent.kind != want_kind:
                continue
            if want_source and ent.source_agent != want_source:
                continue
            if needle and needle not in ent.name.lower() and needle not in ent.summary.lower():
                continue
            matched.append(ent)
            if len(matched) >= cap:
                break
        return [e.to_dict() for e in matched]

    def stats(self) -> dict[str, Any]:
        by_kind: dict[str, int] = {}
        by_space: dict[str, int] = {}
        for ent in self._entities.values():
            by_kind[ent.kind] = by_kind.get(ent.kind, 0) + 1
            by_space[ent.space] = by_space.get(ent.space, 0) + 1
        return {
            "count": len(self._entities),
            "by_kind": dict(sorted(by_kind.items())),
            "by_space": dict(sorted(by_space.items())),
        }


__all__ = [
    "DEFAULT_ONTOLOGY_PATH",
    "ONTOLOGY_KINDS",
    "SharedEntity",
    "SharedKnowledgeRegistry",
]

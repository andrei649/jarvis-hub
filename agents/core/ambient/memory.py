"""Privacy-safe, decay-linked situation memory for H33."""

from __future__ import annotations

import hashlib
import math
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..security.store_seal import SealedConnection
from .contracts import AmbientDecision, AmbientEvent, MonitorDefinition

_CAMERA_LABELS = frozenset({"animal", "car", "motion", "package", "person"})
_DIGITAL_SEVERITIES = frozenset({"critical", "info", "warning"})
_RETENTION_SECONDS = 30 * 24 * 60 * 60


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def clean_situation(op: object) -> dict[str, Any] | None:
    """H424 — a held situation as :meth:`AmbientSituationMemory.record_reviewed` takes it,
    or None when *op* is not one. No identity and no picture, as the store itself."""
    if not isinstance(op, dict):
        return None
    texts = {key: op.get(key) for key in ("source", "scope", "kind", "monitor", "fingerprint", "adapter")}
    if not all(isinstance(value, str) and 0 < len(value) <= 200 and value.isprintable() for value in texts.values()):
        return None
    kinds = {f"anonymous_{label}_observation" for label in _CAMERA_LABELS} | {
        f"digital_signal_{severity}" for severity in _DIGITAL_SEVERITIES}
    whole = {key: op.get(key) for key in ("consent_generation", "version")}
    times = {key: op.get(key) for key in ("occurred_at", "observed_at")}
    if (texts["kind"] not in kinds or not all(type(value) is int for value in whole.values())
            or not all(type(value) in (int, float) and math.isfinite(value) for value in times.values())):
        return None
    return {**texts, **whole, **times}


class AmbientSituationMemory:
    """Durable anonymous aggregates with linked KG/decay deletion."""

    def __init__(
        self,
        path: str | Path,
        *,
        decay: object,
        kg: object,
        clock: Callable[[], float] = time.time,
        private_house_sink: Callable[[AmbientEvent], object] | None = None,
        hold: Callable[[dict, bool], bool] | None = None,
    ) -> None:
        if not callable(clock):
            raise ValueError("ambient memory clock must be callable")
        if not callable(getattr(decay, "add", None)) or not callable(
            getattr(decay, "forget", None)
        ):
            raise ValueError("ambient decay memory is required")
        if not callable(getattr(kg, "add_fact", None)) or not callable(
            getattr(kg, "invalidate", None)
        ):
            raise ValueError("ambient bi-temporal KG is required")
        if private_house_sink is not None and not callable(private_house_sink):
            raise ValueError("private house owner-store sink must be callable")
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._decay = decay
        self._kg = kg
        self._clock = clock
        self._private_house = private_house_sink
        #: H424: asked before a situation is kept for the first time; True means the owner
        #: decides first (``learning.held_writes.situation_hold``).
        self._hold = hold
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), timeout=5, check_same_thread=False,
                                   factory=SealedConnection)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS situations (
                situation_id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                scope_hash TEXT NOT NULL,
                kind TEXT NOT NULL,
                first_valid_at REAL NOT NULL,
                first_observed_at REAL NOT NULL,
                last_observed_at REAL NOT NULL,
                count INTEGER NOT NULL,
                consent_generation INTEGER NOT NULL,
                provenance_adapter TEXT NOT NULL,
                provenance_version INTEGER NOT NULL,
                contradicted INTEGER NOT NULL DEFAULT 0,
                kg_subject TEXT NOT NULL,
                kg_predicate TEXT NOT NULL,
                kg_object TEXT NOT NULL,
                expires_at REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_situations_scope
                ON situations(scope_hash, first_valid_at);
            CREATE TABLE IF NOT EXISTS situation_observations (
                event_fingerprint TEXT PRIMARY KEY,
                situation_id TEXT NOT NULL REFERENCES situations(situation_id) ON DELETE CASCADE,
                occurred_at REAL NOT NULL,
                observed_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS situation_tombstones (
                event_fingerprint TEXT PRIMARY KEY,
                purged_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS situation_purged_consents (
                source TEXT NOT NULL,
                consent_generation INTEGER NOT NULL,
                purged_at REAL NOT NULL,
                PRIMARY KEY (source, consent_generation)
            );
            """
        )
        self._db.commit()

    def _now(self) -> float:
        value = self._clock()
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
            or float(value) < 0
        ):
            raise ValueError("ambient memory clock returned an invalid timestamp")
        return float(value)

    @staticmethod
    def _projection(event: AmbientEvent) -> tuple[str, str] | None:
        scope = _hash(
            f"{event.source}:{event.schema}:{event.subject_id}:{event.consent_generation}"
        )
        if event.source == "camera":
            label = str(event.attribute("label", "")).strip().lower()
            if event.attribute("anonymous") is not True or label not in _CAMERA_LABELS:
                return None
            return scope, f"anonymous_{label}_observation"
        if event.source == "digital" and event.privacy == "public":
            severity = str(event.attribute("severity", "info")).strip().lower()
            if severity not in _DIGITAL_SEVERITIES:
                severity = "info"
            return scope, f"digital_signal_{severity}"
        return None

    @staticmethod
    def _validate(
        decision: AmbientDecision,
        event: AmbientEvent,
        definition: MonitorDefinition,
    ) -> None:
        if not all(
            (
                isinstance(decision, AmbientDecision),
                isinstance(event, AmbientEvent),
                isinstance(definition, MonitorDefinition),
            )
        ):
            raise ValueError("ambient memory inputs are invalid")
        if (
            decision.rung != "remember"
            or decision.event_fingerprint != event.fingerprint
            or decision.monitor_id != definition.monitor_id
            or decision.monitor_hash != definition.definition_hash
            or definition.source != event.source
        ):
            raise ValueError("ambient memory provenance is invalid")

    def remember(
        self,
        decision: AmbientDecision,
        event: AmbientEvent,
        definition: MonitorDefinition,
    ) -> dict[str, Any]:
        self._validate(decision, event, definition)
        if event.source == "house":
            if self._private_house is not None:
                self._private_house(event)
            return {"status": "delegated", "reason": "private_house_owner_store"}
        projection = self._projection(event)
        if projection is None:
            return {"status": "ignored", "reason": "situation_not_allowlisted"}
        scope_hash, kind = projection
        op = {"source": event.source, "scope": scope_hash, "kind": kind, "monitor": definition.monitor_id,
              "fingerprint": event.fingerprint, "consent_generation": event.consent_generation,
              "adapter": event.provenance.adapter, "version": event.provenance.version,
              "occurred_at": event.occurred_at, "observed_at": event.observed_at}
        if self._hold is not None and not self._known(op) and self._hold(op, bool(event.tainted)):
            return {"status": "held", "reason": "waits_for_the_owner"}
        return self._record(op)

    def _known(self, op: dict[str, Any]) -> bool:
        """Whether this situation is kept already, or this very observation was seen."""
        with self._lock:
            return self._db.execute(
                """SELECT 1 FROM situations WHERE situation_id=?
                   UNION SELECT 1 FROM situation_tombstones WHERE event_fingerprint=?""",
                (_hash(f"{op['scope']}:{op['kind']}"), op["fingerprint"])).fetchone() is not None

    def record_reviewed(self, op: dict[str, Any]) -> str:
        """Keep the situation the owner approved: ``added``, ``duplicate`` (kept meanwhile),
        or ``stale`` (its consent was purged, or it is past what this store keeps)."""
        with self._lock:
            purged = self._db.execute(
                """SELECT 1 FROM situation_purged_consents
                   WHERE source=? AND consent_generation=? AND purged_at>=?""",
                (op["source"], op["consent_generation"], op["observed_at"])).fetchone()
            # What the place shows now was seen after this one: it stays the current one.
            overtaken = self._db.execute(
                "SELECT 1 FROM situations WHERE scope_hash=? AND contradicted=0 AND last_observed_at>?",
                (op["scope"], op["observed_at"])).fetchone() is not None
        if purged or op["observed_at"] + _RETENTION_SECONDS < self._now():
            return "stale"
        if self._known(op):
            return "duplicate"
        return "added" if self._record(op, current=not overtaken)["status"] == "remembered" else "duplicate"

    def _record(self, op: dict[str, Any], *, current: bool = True) -> dict[str, Any]:
        scope_hash, kind = op["scope"], op["kind"]
        situation_id = _hash(f"{scope_hash}:{kind}")
        kg_subject = f"ambient:{scope_hash[:24]}"
        consent_root = f"ambient-consent-{op['source']}-{op['consent_generation']}"
        new_situation = False
        with self._lock:
            db = self._db
            db.execute("BEGIN IMMEDIATE")
            if db.execute(
                "SELECT 1 FROM situation_tombstones WHERE event_fingerprint=?",
                (op["fingerprint"],),
            ).fetchone():
                db.commit()
                return {"status": "duplicate", "reason": "consent_replay_tombstone"}
            if db.execute(
                "SELECT 1 FROM situation_observations WHERE event_fingerprint=?",
                (op["fingerprint"],),
            ).fetchone():
                db.commit()
                return {"status": "duplicate", "reason": "observation_duplicate"}
            row = db.execute(
                "SELECT count FROM situations WHERE situation_id=?", (situation_id,)
            ).fetchone()
            if row is None:
                if current:
                    db.execute(
                        "UPDATE situations SET contradicted=1 WHERE scope_hash=? AND contradicted=0",
                        (scope_hash,),
                    )
                db.execute(
                    """INSERT INTO situations(
                           situation_id, source, scope_hash, kind, first_valid_at,
                           first_observed_at, last_observed_at, count, consent_generation,
                           provenance_adapter, provenance_version, contradicted,
                           kg_subject, kg_predicate, kg_object, expires_at
                       ) VALUES(?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, 'situation', ?, ?)""",
                    (
                        situation_id,
                        op["source"],
                        scope_hash,
                        kind,
                        op["occurred_at"],
                        op["observed_at"],
                        op["observed_at"],
                        op["consent_generation"],
                        op["adapter"],
                        op["version"],
                        0 if current else 1,
                        kg_subject,
                        kind,
                        op["observed_at"] + _RETENTION_SECONDS,
                    ),
                )
                new_situation = current
                count = 1
            else:
                count = int(row["count"]) + 1
                db.execute(
                    """UPDATE situations SET count=?, last_observed_at=?, expires_at=?
                       WHERE situation_id=?""",
                    (
                        count,
                        op["observed_at"],
                        op["observed_at"] + _RETENTION_SECONDS,
                        situation_id,
                    ),
                )
            db.execute(
                """INSERT INTO situation_observations(
                       event_fingerprint, situation_id, occurred_at, observed_at
                   ) VALUES(?, ?, ?, ?)""",
                (
                    op["fingerprint"],
                    situation_id,
                    op["occurred_at"],
                    op["observed_at"],
                ),
            )
            db.commit()

        self._decay.add(consent_root, ts=op["observed_at"], label="ambient consent root")
        self._decay.add(
            situation_id,
            ts=op["observed_at"],
            depends_on=[consent_root],
            label=kind,
        )
        if new_situation:
            self._kg.add_fact(
                kg_subject,
                "situation",
                kind,
                valid_from=op["occurred_at"],
                ingested_at=op["observed_at"],
            )
        return {
            "status": "remembered",
            "situation_id": situation_id,
            "kind": kind,
            "count": count,
        }

    def list_situations(
        self, *, include_contradicted: bool = False, limit: int = 1_000
    ) -> list[dict[str, Any]]:
        bounded = max(1, min(int(limit), 1_000))
        where = "" if include_contradicted else "WHERE contradicted=0"
        with self._lock:
            rows = self._db.execute(
                f"""SELECT situation_id, source, kind, first_valid_at,
                           first_observed_at, last_observed_at, count,
                           consent_generation, provenance_adapter, provenance_version,
                           contradicted
                    FROM situations {where}
                    ORDER BY first_valid_at, situation_id LIMIT ?""",  # nosec B608
                (bounded,),
            ).fetchall()
        output = []
        for row in rows:
            item = dict(row)
            item["contradicted"] = bool(item["contradicted"])
            item["provenance"] = {
                "adapter": item.pop("provenance_adapter"),
                "version": item.pop("provenance_version"),
            }
            output.append(item)
        return output

    def repeated_observations(self, event: AmbientEvent) -> dict[str, Any]:
        projection = self._projection(event)
        if projection is None or event.source != "camera":
            return {
                "kind": "",
                "count": 0,
                "same_individual": False,
                "interpretation": "no anonymous observation aggregate",
            }
        scope_hash, kind = projection
        with self._lock:
            row = self._db.execute(
                """SELECT kind, count, first_observed_at, last_observed_at
                   FROM situations WHERE scope_hash=? AND kind=?""",
                (scope_hash, kind),
            ).fetchone()
        if row is None:
            return {
                "kind": kind,
                "count": 0,
                "same_individual": False,
                "interpretation": "no anonymous observation aggregate",
            }
        return {
            "kind": row["kind"],
            "count": int(row["count"]),
            "first_observed_at": float(row["first_observed_at"]),
            "last_observed_at": float(row["last_observed_at"]),
            "same_individual": False,
            "interpretation": "repeated anonymous observations in one privacy-safe scope",
        }

    def purge(
        self,
        *,
        source: str,
        consent_generation: int,
        purged_at: float | None = None,
    ) -> dict[str, int]:
        timestamp = self._now() if purged_at is None else float(purged_at)
        with self._lock:
            rows = self._db.execute(
                """SELECT situation_id, kg_subject, kg_predicate, kg_object
                   FROM situations WHERE source=? AND consent_generation=?""",
                (source, consent_generation),
            ).fetchall()
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                buried = self._bury([str(row["situation_id"]) for row in rows], timestamp)
                self._db.execute(
                    "INSERT OR REPLACE INTO situation_purged_consents(source, consent_generation, purged_at) "
                    "VALUES(?, ?, ?)",
                    (source, consent_generation, timestamp),
                )
        consent_root = f"ambient-consent-{source}-{consent_generation}"
        self._decay.forget(consent_root)
        for row in rows:
            self._kg.invalidate(
                row["kg_subject"], row["kg_predicate"], row["kg_object"], at=timestamp
            )
        return {
            "situations": len(rows),
            "observations": buried,
            "tombstones": buried,
        }

    def _bury(self, situation_ids: list[str], timestamp: float) -> int:
        """Delete these situations with their observations, whose fingerprints stay: the same event
        delivered again is not kept. How many observations there were. Inside a transaction."""
        buried = 0
        for situation_id in situation_ids:
            buried += self._db.execute(
                """INSERT OR REPLACE INTO situation_tombstones(event_fingerprint, purged_at)
                   SELECT event_fingerprint, ? FROM situation_observations WHERE situation_id=?""",
                (timestamp, situation_id)).rowcount
            self._db.execute("DELETE FROM situations WHERE situation_id=?", (situation_id,))
        return buried

    def linked(self, ids: list[str]) -> list[dict[str, Any]]:
        """H425 — the situations kept under these tracking IDs, each with the timeline facts it made."""
        with self._lock:
            rows = [self._db.execute(
                "SELECT situation_id, kind, count, kg_subject, kg_predicate, kg_object FROM situations "
                "WHERE situation_id=?", (item,)).fetchone() for item in ids]
        return [{"id": row["situation_id"], "kind": row["kind"], "count": row["count"],
                 "facts": [fact["id"] for fact in self._kg.rows_of(
                     row["kg_subject"], row["kg_predicate"], row["kg_object"])]} for row in rows if row is not None]

    def forget(self, ids: list[str]) -> None:
        """H425 — erase what :meth:`linked` names. The timeline goes first: until the situation itself
        is gone, a removal that was interrupted can be reviewed and made again."""
        with self._lock:
            found = self.linked(ids)
            self._kg.erase([fact for row in found for fact in row["facts"]])
            with self._db:
                self._db.execute("BEGIN IMMEDIATE")
                self._bury([row["id"] for row in found], self._now())

    def close(self) -> None:
        with self._lock:
            self._db.close()


__all__ = ["AmbientSituationMemory"]

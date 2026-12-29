"""
decay.py — H14.4 Forgetting with decay + dependency-aware deletion.

Implements the "inspectable & forgettable" principle rigorously:

* **ACT-R base-level activation** as a recency/frequency ranking signal —
  ``B_i = ln(Σ_j (now - t_j)^(-d))`` over an item's access times. Recent and
  frequently-accessed memories rank higher; stale ones decay toward forgetting.
* **Dependency-aware deletion** — when you forget an item, anything *derived from*
  it through recorded dependency links is included. Other stores such as chats
  and curated facts have their own removal controls.

Times are epoch seconds; persistence is a single JSON file (atomic writes).
"""

from __future__ import annotations

import hashlib
import json
import math
import secrets
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Optional

from agents.core.paths import data_path

from ..persistence import JsonStore

DEFAULT_PATH = data_path("decay.json")
DEFAULT_DECAY = 0.5            # ACT-R d parameter
_EPS = 1e-3                    # floor for time-since-access (avoid div-by-zero)


def activation(access_times: list[float], now: float, decay: float = DEFAULT_DECAY) -> float:
    """ACT-R base-level activation. Returns -inf with no (past) accesses."""
    total = 0.0
    for t in access_times:
        dt = max(now - t, _EPS)
        total += dt ** (-decay)
    return math.log(total) if total > 0 else float("-inf")


class ReviewChanged(Exception):
    """The reviewed set or a backing file changed before confirmation."""


def _check_disk(store):
    if store.path is None:
        return
    try:
        saved = json.loads(store.path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if not store._items:
            return
        raise ReviewChanged from None
    if saved != store._serialize():
        raise ReviewChanged


def _replace_locked(store, items):
    previous = store._items
    store._items = items
    try:
        store._save()
    except Exception:
        store._items = previous
        raise


class DecayMemory(JsonStore):
    sealed = False   # what comes here is masked already (H495)

    def __init__(self, path: str | Path = DEFAULT_PATH, decay: float = DEFAULT_DECAY) -> None:
        self._review_scope = secrets.token_bytes(32)
        self.decay = decay
        super().__init__(path)

    def _serialize(self):
        return self._items

    def _deserialize(self, raw) -> None:
        # {id: {"accesses": [ts...], "depends_on": [ids...], "label": str}}
        self._items = raw if isinstance(raw, dict) else {}


    # ── write ──────────────────────────────────────────────────────────────

    def add(self, item_id: str, ts: Optional[float] = None,
            depends_on: Optional[list] = None, label: str = "") -> dict:
        ts = time.time() if ts is None else float(ts)
        with self._lock:
            item = self._items.setdefault(
                item_id, {"accesses": [], "depends_on": [], "label": label})
            if label:
                item["label"] = label
            if depends_on:
                for dep in depends_on:
                    if dep not in item["depends_on"]:
                        item["depends_on"].append(dep)
            item["accesses"].append(ts)
            self._save()
            return dict(item)

    def access(self, item_id: str, ts: Optional[float] = None) -> bool:
        ts = time.time() if ts is None else float(ts)
        with self._lock:
            item = self._items.get(item_id)
            if item is None:
                return False
            item["accesses"].append(ts)
            self._save()
            return True

    # ── scoring / ranking ────────────────────────────────────────────────────

    def score(self, item_id: str, now: Optional[float] = None) -> float:
        now = time.time() if now is None else float(now)
        with self._lock:
            item = self._items.get(item_id)
            accesses = list(item["accesses"]) if item else []
        return activation(accesses, now, self.decay)

    def ranking(self, now: Optional[float] = None, limit: int = 100) -> list[dict]:
        now = time.time() if now is None else float(now)
        with self._lock:
            scored = [
                {"id": key, "activation": round(activation(item["accesses"], now, self.decay), 4),
                 "label": item.get("label", "")}
                for key, item in self._items.items()
            ]
        scored.sort(key=lambda r: r["activation"], reverse=True)
        return scored[:max(1, limit)]

    def forget_candidates(self, threshold: float, now: Optional[float] = None) -> list[dict]:
        """Items whose activation has decayed below *threshold*."""
        return [r for r in self.ranking(now, limit=10_000) if r["activation"] < threshold]

    # ── dependency-aware deletion ────────────────────────────────────────────

    def _affected_locked(self, item_id):
        if item_id not in self._items:
            return {}
        children = {}
        for key, item in self._items.items():
            for parent in item.get("depends_on", []):
                children.setdefault(parent, []).append(key)
        affected = {}
        stack = [item_id]
        while stack:
            key = stack.pop()
            if key not in affected:
                affected[key] = self._items[key]
                stack.extend(children.get(key, ()))
        return affected

    def forget(self, item_id: str) -> list[str]:
        """Remove tracking records only. Desktop removal uses reviewed_removal."""
        with self._lock:
            affected = self._affected_locked(item_id)
            if affected:
                _replace_locked(self, {k: v for k, v in self._items.items() if k not in affected})
            return list(affected)

    def reviewed_removal(self, item_id, tiers, approval=None, situations=None):
        """Preview or commit the same dependency closure under both store locks, with the *situations*
        (``ambient.memory``) kept under the same IDs."""
        with self._lock, tiers._lock if tiers is not None else nullcontext():
            _check_disk(self)
            if tiers is not None:
                _check_disk(tiers)
            elif self.path is not None and (self.path.parent / "cognition" / "living_tiers.json").exists():
                raise OSError("stored tiers unavailable")
            affected = self._affected_locked(item_id)
            if not affected:
                return None
            linked = {k: tiers._items[k] for k in affected if tiers is not None and k in tiers._items}
            seen = situations.linked(list(affected)) if situations is not None else []
            facts = [fact for row in seen for fact in row["facts"]]
            # Bind even non-displayed fields and the current profile instance.
            material = json.dumps([item_id, affected, tiers is not None, linked, seen], sort_keys=True)
            digest = hashlib.sha256(self._review_scope + material.encode()).hexdigest()
            if approval is None:
                return {"ok": True, "id": item_id, "review": digest, "tiers_available": tiers is not None,
                        "situations": seen,
                        "items": [{"id": k, "label": item.get("label", ""),
                                   "depends_on": list(item.get("depends_on", [])),
                                   "tier": linked[k]["tier"] if k in linked else None}
                                  for k, item in affected.items()]}
            if (not secrets.compare_digest(approval["review"], digest)
                    or approval["ids"] != list(affected) or approval["tier_ids"] != list(linked)):
                raise ReviewChanged
            if seen:
                situations.forget([row["id"] for row in seen])
            # Keep the tracking IDs available for another review if interrupted
            # between the two atomic file writes. Undo the first write on error.
            remaining = {k: v for k, v in self._items.items() if k not in affected}
            if linked:
                original = tiers._items
                _replace_locked(tiers, {k: v for k, v in original.items() if k not in linked})
            try:
                _replace_locked(self, remaining)
            except Exception:
                if linked:
                    _replace_locked(tiers, original)
                raise
            self._review_scope = secrets.token_bytes(32)
            return {"ok": True, "removed": list(affected), "removed_tiers": list(linked),
                    "removed_situations": [row["id"] for row in seen], "removed_facts": facts}

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._save()

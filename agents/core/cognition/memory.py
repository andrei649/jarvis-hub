"""
memory.py — H21.3 Living, unlimited memory (cognition algorithm layer).

Greenfield cognitive-memory mechanisms over H14 (decay/bitemporal/consolidation).
Principles:

  * **Nothing is ever auto-deleted.** Forgetting = demotion across hot/warm/cold
    tiers + reduced activation; only the user explicitly forgets.
  * **Selective encoding** — a predictive-coding *surprise gate* + a 3-vector
    **neuromodulator** salience (DA/NE/ACh) decide what (and how strongly) to
    encode; pattern-separation keeps near-duplicates distinct on write,
    pattern-completion fills from a partial cue on read.
  * **Stays valuable over time** — **re-projection** re-embeds old records onto a
    better model (``embed_version``); a small **core** memory is always injected.
  * **TCM re-rank** nudges fused results by temporal context *after* fusion (it
    never touches the RRF stage).
  * Consolidation runs in two nightly phases (**NREM** stabilize/maintain, **REM**
    recombine).

Pure and offline-testable, gated behind ``cognition.memory_enabled``. Wiring into
the live MemoryManager / recall fusion / DailyReflector is the integration seam.
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Callable, Optional

from agents.core.persistence import JsonStore
from agents.core.security.store_scrub import scrub_stored_text

HOT, WARM, COLD = "hot", "warm", "cold"
logger = logging.getLogger("jarvis.cognition.memory")


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


# ── neuromodulators + encoding gate (predictive coding) ──────────────────────

def neuromodulators(reward: float = 0.0, surprise: float = 0.0, novelty: float = 0.0) -> dict:
    """3-vector salience: DA=reward/motivation, NE=surprise/arousal, ACh=novelty/attention."""
    return {"DA": round(_clamp01(reward), 3), "NE": round(_clamp01(surprise), 3),
            "ACh": round(_clamp01(novelty), 3)}


def salience(nm: dict) -> float:
    return round((nm["DA"] + nm["NE"] + nm["ACh"]) / 3, 3)


def surprise_score(observed, predicted) -> float:
    """Prediction error in [0,1]. Token-Jaccard for text; cosine-dist for vectors."""
    if isinstance(observed, (list, tuple)) and isinstance(predicted, (list, tuple)):
        a, b = list(observed), list(predicted)
        n = min(len(a), len(b))
        if n == 0:
            return 1.0
        dot = sum(a[i] * b[i] for i in range(n))
        na = math.sqrt(sum(x * x for x in a[:n])) or 1e-9
        nb = math.sqrt(sum(x * x for x in b[:n])) or 1e-9
        return round(_clamp01(1.0 - dot / (na * nb)), 3)
    sa = set(str(observed).lower().split())
    sb = set(str(predicted).lower().split())
    if not sa and not sb:
        return 0.0
    inter = len(sa & sb)
    union = len(sa | sb) or 1
    return round(1.0 - inter / union, 3)


def encoding_gate(surprise: float, threshold: float = 0.3) -> bool:
    """Predictive-coding gate: only surprising-enough observations are encoded."""
    return surprise >= threshold


def encoding_strength(surprise: float, nm: Optional[dict] = None) -> float:
    base = _clamp01(surprise)
    if nm:
        base = _clamp01(base + 0.3 * salience(nm))
    return round(base, 3)


# ── pattern separation (write) / completion (read) ───────────────────────────

def pattern_separate(vector: "list[float]", neighbors: "list[list[float]]",
                     strength: float = 0.1) -> "list[float]":
    """Nudge `vector` away from near neighbors so similar memories stay distinct."""
    if not neighbors:
        return list(vector)
    out = list(vector)
    for nb in neighbors:
        for i in range(min(len(out), len(nb))):
            out[i] += strength * (out[i] - nb[i])
    return [round(x, 6) for x in out]


def pattern_complete(cue: "list[float]", memories: "list[dict]") -> Optional[dict]:
    """Return the stored memory whose vector is closest to a partial `cue`."""
    best, best_d = None, float("inf")
    for m in memories or []:
        v = m.get("vector") or []
        n = min(len(cue), len(v))
        d = sum((cue[i] - v[i]) ** 2 for i in range(n)) + abs(len(cue) - len(v))
        if d < best_d:
            best, best_d = m, d
    return best


# ── temporal-context re-rank (post-fusion; does NOT touch RRF) ───────────────

def tcm_rerank(results: "list[dict]", context_ts: Optional[float] = None,
               half_life: float = 86_400.0, weight: float = 0.3) -> "list[dict]":
    """Re-rank fused results by temporal proximity to `context_ts` (recency-of-context)."""
    if context_ts is None:
        context_ts = time.time()
    ranked = []
    for r in results or []:
        base = float(r.get("score", 0.0))
        dt = abs(context_ts - float(r.get("ts", context_ts)))
        boost = math.exp(-dt / max(1.0, half_life))
        ranked.append({**r, "tcm_score": round(base + weight * boost, 4)})
    return sorted(ranked, key=lambda x: x["tcm_score"], reverse=True)


# ── tiered store: demote across tiers, NEVER auto-delete ─────────────────────

def tier_for(activation: float, hot: float = 0.5, warm: float = 0.2) -> str:
    return HOT if activation >= hot else (WARM if activation >= warm else COLD)


class TieredMemory(JsonStore):
    """Hot/warm/cold tiering by activation. Maintenance demotes; only the user deletes."""
    sealed = False   # what comes here is masked already (H495)


    def __init__(self, decay: float = 0.5, path: str | Path | None = None) -> None:
        self.decay = decay
        super().__init__(path)

    def _serialize(self):
        return {"items": self._items}

    def _deserialize(self, raw) -> None:
        items = raw.get("items", {}) if isinstance(raw, dict) else {}
        self._items = {}
        if not isinstance(items, dict):
            return
        for key, value in items.items():
            if isinstance(value, dict):
                rec = dict(value)
                rec["id"] = str(rec.get("id") or key)
                rec["activation"] = round(float(rec.get("activation", 0.0) or 0.0), 3)
                rec["tier"] = rec.get("tier") or tier_for(rec["activation"])
                rec["accesses"] = int(rec.get("accesses", 0) or 0)
                rec["ts"] = float(rec.get("ts", 0.0) or 0.0)
                rec["embed_version"] = int(rec.get("embed_version", 1) or 1)
                self._items[str(key)] = rec

    def add(self, mem_id: str, content, activation: float = 1.0, embed_version: int = 1) -> dict:
        rec = {"id": mem_id, "content": content, "activation": round(activation, 3),
               "tier": tier_for(activation), "accesses": 0,
               "ts": time.time(), "embed_version": embed_version}
        with self._lock:
            self._items[mem_id] = rec
            self._save()
        return dict(rec)

    def access(self, mem_id: str) -> Optional[dict]:
        with self._lock:
            r = self._items.get(mem_id)
            if r is None:
                return None
            r["accesses"] += 1
            r["activation"] = round(min(1.0, r["activation"] + 0.2), 3)   # reactivate
            r["tier"] = tier_for(r["activation"])
            self._save()
            return dict(r)

    def maintain(self) -> dict:
        """Decay activation and re-tier. NEVER deletes — cold is the floor."""
        demoted = 0
        with self._lock:
            for r in self._items.values():
                r["activation"] = round(r["activation"] * self.decay, 3)
                new_tier = tier_for(r["activation"])
                if new_tier != r["tier"]:
                    demoted += 1
                r["tier"] = new_tier
            self._save()
            return {"demoted": demoted, "total": len(self._items)}

    def forget(self, mem_id: str) -> bool:
        """The ONLY deletion path — an explicit user action."""
        with self._lock:
            deleted = self._items.pop(mem_id, None) is not None
            if deleted:
                self._save()
            return deleted

    def clear(self) -> int:
        """Explicit user-forget path: remove all tiered records and persist empty state."""
        with self._lock:
            count = len(self._items)
            self._items = {}
            self._save()
            return count

    def by_tier(self) -> dict:
        out = {HOT: 0, WARM: 0, COLD: 0}
        with self._lock:
            for r in self._items.values():
                out[r["tier"]] += 1
        return out

    def get(self, mem_id: str) -> Optional[dict]:
        with self._lock:
            r = self._items.get(mem_id)
            return dict(r) if r else None

    def records(self, prefix: str = "", limit: int = 50) -> list[dict]:
        with self._lock:
            keys = sorted(self._items.keys())
            if prefix:
                keys = [k for k in keys if k.startswith(prefix)]
            return [dict(self._items[k]) for k in keys[:max(1, limit)]]

    def update_records(self, records: "list[dict]") -> int:
        """Persist updated records by id. Used by explicit re-projection only."""
        updated = 0
        with self._lock:
            for rec in records or []:
                mem_id = rec.get("id") if isinstance(rec, dict) else None
                if mem_id in self._items:
                    self._items[mem_id].update(rec)
                    updated += 1
            if updated:
                self._save()
            return updated


# ── re-projection (re-embed onto a better model) ─────────────────────────────

def needs_reprojection(record: dict, current_version: int) -> bool:
    return int(record.get("embed_version", 0)) < int(current_version)


def _embedding_text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return json.dumps(content, sort_keys=True, ensure_ascii=False, default=str)


async def reproject(records: "list[dict]", current_version: int, embedder: Callable) -> dict:
    """Re-embed stale records via an injectable embedder; bump embed_version."""
    done = 0
    for r in records or []:
        if not needs_reprojection(r, current_version):
            continue
        try:
            vec = embedder(_embedding_text(r.get("content", "")))
            if hasattr(vec, "__await__"):
                vec = await vec
            r["vector"] = vec
            r["embed_version"] = current_version
            done += 1
        except Exception:
            logger.debug("LivingMemory reproject skipped a stale record", exc_info=True)
    return {"reprojected": done, "version": current_version}


# ── core (always-injected, bounded) ──────────────────────────────────────────

#: H423 — how long a core-ring writer waits for another writer's lock on the ring file.
LOCK_TIMEOUT_S = 5.0
#: H423 review — a forget must win, so it waits longer for the lock; it still never
#: writes without it (CoreMemory.clear).
CLEAR_LOCK_TIMEOUT_S = 30.0
#: H423 review — how long a new session's prompt build waits for a ring's lock before it
#: reads the (atomically saved) file without it (CoreMemory.refresh_for_prompt).
PROMPT_REREAD_LOCK_TIMEOUT_S = 0.2


def _now() -> float:
    """The clock a ring dates a fact by (a seam the tests move)."""
    return time.time()


class CoreMemoryLocked(TimeoutError):
    """Another writer held a core ring's file lock for longer than the wait allowed."""


class CoreMemoryOverBudget(ValueError):
    """H422 — a fact a curated ring refuses, the way Hermes's MemoryStore refuses an entry
    for every writer (its background review included) and never deletes a curated entry to
    make room ("Replace or remove existing entries first"). ``reason`` says which limit:
    ``"fact_too_long"`` (longer than one fact may be, the memory tool's
    ``MAX_FACT_CHARS``), ``"over_budget"`` (the ring would hold more than its character
    budget, counted on what it stores: ``core_block.stored_chars``) or ``"full"`` (it
    already holds its cap of facts). Nothing is written and nothing rotates out. It
    carries the ring's usage and limit, never the fact."""

    def __init__(self, target: str, reason: str, *, chars: int, budget: int, chars_after: int,
                 fact_chars: int, entries: int, cap: int, fact_max_chars: "int | None" = None) -> None:
        self.target, self.reason = target, reason
        #: The characters the ring holds now and its budget; what it would hold with the fact.
        self.chars, self.budget, self.chars_after = chars, budget, chars_after
        self.fact_chars, self.fact_max_chars = fact_chars, fact_max_chars
        self.entries, self.cap = entries, cap
        super().__init__(self._sentence())

    @property
    def usage(self) -> str:
        """The limit that refused, as Hermes states a store's usage: ``"2,150/2,200"``
        characters, or ``"20/20 facts"`` when the ring holds its cap of facts."""
        if self.reason == "full":
            return f"{self.entries}/{self.cap} facts"
        return f"{self.chars:,}/{self.budget:,}"

    def _sentence(self) -> str:
        if self.reason == "fact_too_long":
            return (f"a {self.fact_chars:,}-character fact is over the {self.fact_max_chars:,}-character "
                    f"limit for one fact; it is not kept in the {self.target} ring "
                    f"({self.chars:,}/{self.budget:,} characters)")
        if self.reason == "full":
            return (f"the {self.target} ring is full ({self.entries}/{self.cap} facts, "
                    f"{self.chars:,}/{self.budget:,} characters); remove or replace entries first")
        return (f"the {self.target} ring is full ({self.chars:,}/{self.budget:,} characters): a "
                f"{self.fact_chars:,}-character fact would take it to {self.chars_after:,}; remove or "
                "replace entries first")

    def metadata(self) -> dict:
        """What an intent-log record of the refusal carries: the ring, the limit and the
        sizes (no text of the fact, nor a hash of it: the intent log survives a forget)."""
        return {"target": self.target, "reason": self.reason, "usage": self.usage, "chars": self.chars,
                "char_budget": self.budget, "chars_after": self.chars_after, "fact_chars": self.fact_chars,
                "fact_max_chars": self.fact_max_chars, "entries": self.entries, "cap": self.cap}


class CoreMemoryDrift(RuntimeError):
    """A core ring's file was edited outside Nerva. ``bak`` is the owner-only copy kept of
    it; ``problem`` says why the edit cannot be taken as the ring (None when it was
    taken, and the caller should only learn that the ring moved)."""

    def __init__(self, path: Path, bak: "Path | None", problem: "str | None") -> None:
        self.path, self.bak, self.problem = path, bak, problem
        super().__init__(f"{path.name} was edited outside Nerva"
                         + (f" and {problem}" if problem else "")
                         + (f"; a copy is kept at {bak}" if bak else ""))


class _PathLock:
    """One ring file's cross-process lock, shared by every CoreMemory of this process on
    that file: a thread-reentrant lock in front of one OS-locked descriptor (``flock`` on
    POSIX, ``msvcrt.locking`` on Windows), so a writer
    that already holds it (the memory tool, then its compare-and-set) does not wait on
    itself, and two threads of this process are serialised like two processes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._rlock = threading.RLock()
        self._fd: "int | None" = None
        self._depth = 0

    def acquire(self, timeout: float) -> None:
        deadline = time.monotonic() + max(0.0, timeout)
        if not self._rlock.acquire(timeout=max(0.0, timeout)):
            raise CoreMemoryLocked(f"{self.path.name} is held by another writer")
        try:
            if self._depth == 0:
                self._fd = _flock(self.path, deadline)
            self._depth += 1
        except BaseException:
            self._rlock.release()
            raise

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0 and self._fd is not None:
            fd, self._fd = self._fd, None
            _release_fd(fd)
        self._rlock.release()


_PATH_LOCKS: "dict[str, _PathLock]" = {}
_PATH_LOCKS_GUARD = threading.Lock()


def _path_lock(path: Path) -> _PathLock:
    key = os.path.abspath(path)
    with _PATH_LOCKS_GUARD:
        lock = _PATH_LOCKS.get(key)
        if lock is None:
            lock = _PATH_LOCKS[key] = _PathLock(Path(key))
        return lock


def _lock_kind() -> str:
    """Which OS lock guards a ring file: ``fcntl`` (POSIX ``flock``), ``msvcrt``
    (Windows byte-range lock over byte 0, like ``vault._file_lock``), or ``none``."""
    if os.name == "nt":
        try:
            import msvcrt  # noqa: F401
            return "msvcrt"
        except ImportError:
            return "none"
    try:
        import fcntl  # noqa: F401
        return "fcntl"
    except ImportError:
        return "none"


_NO_OS_LOCK_WARNED = False


def _try_lock_fd(fd: int) -> bool:
    """One non-blocking attempt at the exclusive OS lock on *fd*. True when it is held.

    H423 review: POSIX uses ``flock``; Windows locks byte 0 with ``msvcrt.locking``
    (``LK_NBLCK``), which conflicts across processes and across descriptors of one
    process, as ``flock`` does. A platform with neither is warned about, never silent."""
    global _NO_OS_LOCK_WARNED
    kind = _lock_kind()
    if kind == "fcntl":
        import fcntl

        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    if kind == "msvcrt":
        import msvcrt

        if os.fstat(fd).st_size == 0:      # a byte-range lock needs a byte to cover
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, b"0")
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    if not _NO_OS_LOCK_WARNED:
        _NO_OS_LOCK_WARNED = True
        logger.warning("core memory: this platform has neither fcntl nor msvcrt; ring files are "
                       "locked only within this process, so run one Nerva process at a time")
    return True


def _release_fd(fd: int) -> None:
    """Release the OS lock :func:`_try_lock_fd` took on *fd* and close it."""
    try:
        if _lock_kind() == "msvcrt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            with suppress(OSError):
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)                 # closing the descriptor also releases a flock


def _flock(path: Path, deadline: float) -> int:
    """An exclusive OS lock on *path* (created owner-only), polled until *deadline*.
    Returns the descriptor that holds it; :func:`_release_fd` gives it up."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0), 0o600)
    try:
        while not _try_lock_fd(fd):
            if time.monotonic() >= deadline:
                raise CoreMemoryLocked(f"{path.name} is held by another writer")
            time.sleep(0.02)
    except BaseException:
        os.close(fd)
        raise
    return fd


class CoreMemory(JsonStore):
    """A small set of always-injected core facts (bounded ring).

    H423: the file is shared by every Nerva writer (the model's ``memory`` tool, the
    post-turn review, the daily reflection, a forget) and by the owner's editor. Every
    mutation therefore runs under the ring file's lock (:meth:`locked`), rereads the file
    first, and saves the ring and the sha256 of its bytes (``<ring>.json.sha256``) under
    that same lock. A file whose bytes no longer match the recorded digest was edited by
    hand: it is copied to an owner-only ``.bak`` and, when it reads back exactly (valid
    JSON, distinct one-line facts, within the cap), taken as the ring; otherwise
    :class:`CoreMemoryDrift` is raised and nothing is written over it until it is fixed.

    H422: a ring with a character budget (*char_budget*; ``LivingMemory`` gives the agent
    ring Hermes's 2200 and the user ring 1375, ``core_block.CHAR_BUDGETS``, and the memory
    tool's per-fact cap, *fact_max_chars*) is a curated store held the Hermes way: the
    budget is measured on what the ring holds (``core_block.stored_chars``, the figure
    ``GET /api/memory`` reports), and :meth:`put` refuses a fact that would pass the
    budget, the cap or the per-fact limit (:class:`CoreMemoryOverBudget`) instead of
    deleting a curated fact to make room. A ring already over its budget (saved before it,
    or edited by hand) is never trimmed: it stays as it is, the block's own cut is the
    backstop, and every put is refused until it is under the budget. A ring built without
    a budget (the H21.3 bounded ring) still rotates its oldest fact out at the cap.

    H046 review: every save also records when each fact entered the ring, beside it
    (``<ring>.json.added``: a sha256 of each fact and the epoch it was first saved), so
    the learning timeline dates a fact by when it was learned, not by the ring's last
    save. The record holds only the facts the ring holds (each save rewrites it), a clear
    empties it, and the data purge removes it with the ring. A fact that was already in
    the file when a save first dated it (a ring saved before this record existed, a hand
    edit) is dated by the file's time before that save: the latest it can have entered."""
    sealed = False   # what comes here is masked already (H495)


    def __init__(self, cap: int = 20, path: str | Path | None = None, *,
                 char_budget: "int | None" = None, budget_target: str = "memory",
                 fact_max_chars: "int | None" = None) -> None:
        self.cap = cap
        #: H422 — the ring's character budget (None: no budget, the count cap only, which
        #: rotates) and the memory tool's name for the ring, which the block's [BLOCKED]
        #: stub carries and a refusal names.
        self.char_budget = None if char_budget is None else int(char_budget)
        self.budget_target = budget_target
        #: H422 — the longest fact a put keeps (None: no limit of its own).
        self.fact_max_chars = None if fact_max_chars is None else int(fact_max_chars)
        #: H423 review — False while this ring holds no copy of its file that read back
        #: exactly (a process that started over a hand edit it cannot take): its facts are
        #: then not a "last good copy" of anything, and a prompt note says so.
        self.has_good_copy = True
        #: H046 review — when each fact entered the ring, by :meth:`_fact_key` (the record
        #: of a ring with no file; a ring with one keeps it beside it).
        self._added: dict[str, float] = {}
        # Verified chat receipts live with the facts in the atomic ring file. A
        # digest key avoids repeating fact text; ordinary facts have no receipt.
        self._sources: dict[str, dict] = {}
        super().__init__(path)
        self._baseline()
        self._strict_boot()

    def _serialize(self):
        facts = self._facts[-self.cap:]
        sources = {self._fact_key(fact): self._sources[fact] for fact in facts if fact in self._sources}
        return {"facts": facts, **({"sources": sources} if sources else {})}

    @staticmethod
    def _valid_source(source: object) -> bool:
        from agents.core.validation import is_valid_session_id

        return (type(source) is dict and set(source) == {"session_id", "turn", "revision", "role"}
                and type(source["session_id"]) is str and is_valid_session_id(source["session_id"])
                and type(source["turn"]) is int and source["turn"] >= 0
                and type(source["revision"]) is str
                and re.fullmatch(r"[0-9a-f]{64}", source["revision"]) is not None
                and source["role"] in ("user", "assistant"))

    def _sources_from(self, raw: object, facts: list[str]) -> dict[str, dict] | None:
        if not isinstance(raw, dict) or "sources" not in raw:
            return {}
        rows = raw["sources"]
        keys = {self._fact_key(fact): fact for fact in facts}
        if (type(rows) is not dict or any(key not in keys or not self._valid_source(source)
                                           for key, source in rows.items())):
            return None
        return {keys[key]: dict(source) for key, source in rows.items()}

    def source_for(self, fact: str) -> dict | None:
        with self._lock:
            source = self._sources.get(fact) if fact in self._facts else None
            return dict(source) if source is not None else None

    def source_map(self) -> dict[str, dict]:
        with self._lock:
            return {fact: dict(source) for fact, source in self._sources.items() if fact in self._facts}

    def digest_path(self) -> "Path | None":
        """H423 — the sidecar holding the sha256 of the bytes this ring last wrote, so a
        writer can tell a file edited by hand from one a Nerva process saved."""
        return None if self.path is None else self.path.with_name(self.path.name + ".sha256")

    def lock_path(self) -> "Path | None":
        """H423 — the file every writer of this ring locks (``<ring>.json.lock``)."""
        return None if self.path is None else self.path.with_name(self.path.name + ".lock")

    def added_path(self) -> "Path | None":
        """H046 review — the record of when each fact entered the ring (``<ring>.json.added``)."""
        return None if self.path is None else self.path.with_name(self.path.name + ".added")

    @staticmethod
    def _fact_key(fact: str) -> str:
        return hashlib.sha256(fact.encode("utf-8")).hexdigest()[:32]

    def _read_added(self) -> "dict[str, float]":
        """The recorded first-save epoch of each fact, by :meth:`_fact_key` ({} when none)."""
        if self.path is None:
            return dict(self._added)
        try:
            raw = json.loads(self.added_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        rows = raw.get("added") if isinstance(raw, dict) else None
        if not isinstance(rows, dict):
            return {}
        return {key: float(value) for key, value in rows.items()
                if isinstance(key, str) and isinstance(value, (int, float)) and not isinstance(value, bool)
                and math.isfinite(value)}

    def _dates_for_save(self) -> "dict[str, float]":
        """Under the locks, with the new ring in memory and the file still the one just
        reread: when each fact of the new ring entered it. A recorded fact keeps its
        time; one the file already held unrecorded takes the file's time (the latest it
        can have entered); a fact this save adds takes now."""
        known = self._read_added()
        before: "list[str]" = []
        before_epoch = None
        if self.path is not None:
            try:
                data = self.path.read_bytes()
                before_epoch = self.path.stat().st_mtime
            except OSError:
                pass
            else:
                facts, problem = self._strict_facts(data)
                before = facts if problem is None else []
        now = _now()
        dates: dict[str, float] = {}
        for fact in self._facts[-self.cap:]:
            key = self._fact_key(fact)
            if key in known:
                dates[key] = known[key]
            elif before_epoch is not None and fact in before:
                dates[key] = float(before_epoch)
            else:
                dates[key] = now
        return dates

    def added_at(self) -> "dict[str, float | None]":
        """H046 review — each fact of the ring (in ring order) with the epoch it entered
        the ring, or None when no save has dated it yet (a ring last saved before this
        record existed, or a hand edit not saved since): its file's time is then the
        latest it can have entered."""
        with self._lock:
            facts = list(self._facts)
            known = self._read_added()
        return {fact: known.get(self._fact_key(fact)) for fact in facts}

    @contextmanager
    def locked(self, timeout: "float | None" = None) -> Iterator[None]:
        """Hold this ring file's cross-process lock (reentrant in the holding thread).
        Raises :class:`CoreMemoryLocked` after *timeout* seconds (:data:`LOCK_TIMEOUT_S`)."""
        lock_path = self.lock_path()
        if lock_path is None:
            yield
            return
        lock = _path_lock(lock_path)
        lock.acquire(LOCK_TIMEOUT_S if timeout is None else timeout)
        try:
            yield
        finally:
            lock.release()

    def _save(self) -> None:
        # Called only under locked(): the ring and its digest never tear for a reader that
        # holds the lock.
        try:
            added = self._dates_for_save()
        except Exception:
            logger.warning("core memory: when the facts of %s were added could not be worked out",
                           self.path, exc_info=True)
            added = None
        self._sources = {fact: source for fact, source in self._sources.items() if fact in self._facts}
        super()._save()
        if added is not None:
            self._added = added
        if self.path is None:
            return
        try:
            self._write_digest(hashlib.sha256(self.path.read_bytes()).hexdigest())
        except OSError:
            # The ring is saved; a stale digest only makes the next write keep a copy of
            # it and take it as the ring, which is the safe side.
            logger.warning("core memory: the digest of %s could not be saved", self.path, exc_info=True)
        if added is None:
            return
        from agents.core.persistence import json_store

        try:
            # H046 review: rewritten whole on every save, so it never names a fact the ring
            # no longer holds; a fact it misses is dated by the ring file's time instead.
            json_store.atomic_write_json(self.added_path(), {"added": added})
        except OSError:
            logger.warning("core memory: when the facts of %s were added could not be saved",
                           self.path, exc_info=True)

    def _write_digest(self, digest: str) -> None:
        from agents.core.persistence import json_store

        json_store.atomic_write_json(self.digest_path(), {"sha256": digest})

    def _recorded_digest(self) -> "str | None":
        try:
            raw = json.loads(self.digest_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        value = raw.get("sha256") if isinstance(raw, dict) else None
        return value if isinstance(value, str) else None

    def _strict_facts(self, data: bytes) -> "tuple[list[str], str | None]":
        """The facts in *data* exactly as written, or why they cannot be taken as the ring
        without dropping one (the lenient :meth:`_deserialize` would)."""
        try:
            raw = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return [], "it is not valid JSON"
        if raw == {}:
            # H423 review: the forget sweep resets a JSON store it does not know to an
            # empty container ("{}"); that is an empty ring, not a hand edit to refuse.
            return [], None
        facts = raw.get("facts") if isinstance(raw, dict) else raw
        if not isinstance(facts, list) or not all(isinstance(f, str) for f in facts):
            return [], 'it does not hold "facts" as a list of text lines'
        cleaned = [f.strip() for f in facts]
        if any(not f for f in cleaned):
            return [], "it holds an empty fact"
        seen: set = set()
        for fact in cleaned:
            if fact in seen:
                return [], f"it holds the fact {fact[:60]!r} twice"
            seen.add(fact)
        if len(cleaned) > self.cap:
            return [], f"it holds {len(cleaned)} facts, over its cap of {self.cap}"
        if self._sources_from(raw, cleaned) is None:
            return [], "it holds invalid fact source metadata"
        return cleaned, None

    def _keep_copy(self, data: bytes, digest: str) -> Path:
        """An owner-only copy of a hand-edited file, one per distinct content."""
        path = self.path
        existing = sorted(path.parent.glob(f"{path.name}.*-{digest[:12]}.bak"))
        if existing:
            return existing[0]
        bak = path.with_name(f"{path.name}.{time.strftime('%Y%m%dT%H%M%S')}-{digest[:12]}.bak")
        try:
            if os.name == "nt":
                from agents.core.persistence.private_file import atomic_private_write
                atomic_private_write(bak, lambda stage: stage.write_bytes(data), exclusive=True)
            else:
                fd = os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
        except OSError:
            logger.warning("core memory: the hand-edited %s could not be copied", path, exc_info=True)
            raise CoreMemoryDrift(path, None, "a copy of it could not be kept") from None
        logger.warning("core memory: %s was edited outside Nerva; kept a copy at %s", path, bak)
        return bak

    def _sync_locked(self) -> "Path | None":
        """Under :meth:`locked` and ``self._lock``: make the in-memory ring the file's.
        Returns the ``.bak`` kept of a hand edit that was taken as the ring, else None.
        Raises :class:`CoreMemoryDrift` (with ``problem``) over an edit that cannot be."""
        path = self.path
        if path is None:
            return None
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            self._facts = []             # no file: an empty ring
            self._sources = {}
            self.has_good_copy = True
            return None
        except OSError as exc:
            raise CoreMemoryDrift(path, None, f"it cannot be read ({exc.strerror})") from None
        digest = hashlib.sha256(data).hexdigest()
        recorded = self._recorded_digest()
        facts, problem = self._strict_facts(data)
        if recorded == digest and problem is None:
            self._facts = facts          # a Nerva save, maybe another process's
            self._sources = self._sources_from(json.loads(data), facts) or {}
            self.has_good_copy = True
            return None
        # No digest yet (a ring saved before H423) is taken as a baseline when the file
        # reads back exactly; anything else is a hand edit and is kept first.
        bak = self._keep_copy(data, digest) if (recorded is not None or problem is not None) else None
        if problem is not None:
            raise CoreMemoryDrift(path, bak, problem)
        raw = json.loads(data)
        if isinstance(raw, dict) and raw.get("sources"):
            raise CoreMemoryDrift(path, bak, "source metadata needs a matching Nerva digest")
        self._facts = facts
        # A hand edit or an unrecorded legacy file cannot attest a source.
        self._sources = {}
        self.has_good_copy = True
        try:
            self._write_digest(digest)
        except OSError:
            logger.warning("core memory: the digest of %s could not be saved", path, exc_info=True)
        return bak

    def sync_from_disk(self, timeout: "float | None" = None) -> "Path | None":
        """H423 — reread the ring from its file under its lock, taking a hand edit as the
        ring when it reads back exactly. Returns the ``.bak`` kept of such an edit.
        *timeout* bounds the lock wait (:data:`LOCK_TIMEOUT_S` by default)."""
        with self.locked(timeout=timeout), self._lock:
            return self._sync_locked()

    def refresh_for_prompt(self, timeout: "float | None" = None) -> "str | None":
        """H423 review — reread the ring for a new session's always-injected prompt block,
        so a hand edit or another process's write reaches the model (Hermes reloads its
        memory files when a session starts, then freezes that snapshot).

        Waits at most *timeout* (:data:`PROMPT_REREAD_LOCK_TIMEOUT_S`) for the lock; when
        another writer holds it, the file is read without it (saves are atomic renames)
        and taken only when it reads back exactly; nothing is written then. Never raises
        for the ring's own state: returns why the file cannot be read back (the in-memory
        ring, the last good one, is kept and a warning names the ``.bak`` copy), else
        None."""
        if self.path is None:
            return None
        wait = PROMPT_REREAD_LOCK_TIMEOUT_S if timeout is None else timeout
        try:
            self.sync_from_disk(timeout=wait)
            return None
        except CoreMemoryLocked:
            return self.adopt_without_lock()
        except CoreMemoryDrift as exc:
            problem = exc.problem or "it was edited outside Nerva"
            logger.warning("core memory: %s cannot be read back (%s); the prompt keeps its last good "
                           "facts%s", self.path, problem, f"; a copy is kept at {exc.bak}" if exc.bak else "")
            return problem

    def adopt_without_lock(self) -> "str | None":
        """The ring as its file holds it, read without the file lock (another writer holds
        it; saves are atomic renames). Taken only when it reads back exactly: never a
        lenient parse, and no digest or copy is written here. Returns why it was not taken
        (the in-memory ring, the last good one, is kept), else None.

        H423 review: the read happens under ``self._lock``, which every writer of this
        ring object holds for its whole reread, change and save, so a writer of this
        process that holds the file lock has saved before the file is read, and its save
        is never rolled back by an older read."""
        with self._lock:
            try:
                data = self.path.read_bytes()
            except FileNotFoundError:
                data = None
            except OSError as exc:
                problem = f"it cannot be read ({exc.strerror})"
                logger.warning("core memory: %s %s; its last good facts are kept", self.path, problem)
                return problem
            facts, problem = ([], None) if data is None else self._strict_facts(data)
            if problem is not None:
                logger.warning("core memory: %s cannot be read back (%s); its last good facts are kept",
                               self.path, problem)
                return problem
            self._facts = facts
            trusted = data is not None and self._recorded_digest() == hashlib.sha256(data).hexdigest()
            self._sources = (self._sources_from(json.loads(data), facts) or {}) if trusted else {}
            self.has_good_copy = True
            return None

    def _strict_boot(self) -> None:
        """H423 review — :meth:`_load` parses leniently (invalid JSON reads as an empty
        ring, an over-cap file keeps its newest facts, a repeated fact is dropped). A ring
        built over a file that does not read back exactly therefore holds no facts, not
        that parse, and :attr:`has_good_copy` is False until the file is fixed; every
        write refuses over it (:class:`CoreMemoryDrift`) and keeps the file as it is."""
        if self.path is None:
            return
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return
        except OSError as exc:
            facts, problem = [], f"it cannot be read ({exc.strerror})"
        else:
            facts, problem = self._strict_facts(data)
        with self._lock:
            if problem is None:
                self._facts = facts
                self._sources = (self._sources_from(json.loads(data), facts) or {}) if (
                    self._recorded_digest() == hashlib.sha256(data).hexdigest()) else {}
                return
            self._facts = []
            self._sources = {}
            self.has_good_copy = False
        logger.warning("core memory: %s cannot be read back (%s); no facts are taken from it until "
                       "the owner fixes the file", self.path, problem)

    def _baseline(self) -> None:
        """A ring file saved before digests existed gets one on load, so a hand edit made
        after this process read it is told apart from it."""
        if self.path is None or not self.path.exists() or self.digest_path().exists():
            return
        try:
            with self.locked(), self._lock:
                if not self.digest_path().exists():
                    self._sync_locked()
        except (CoreMemoryLocked, CoreMemoryDrift):
            logger.warning("core memory: no baseline digest for %s yet", self.path, exc_info=True)

    def reload(self) -> None:
        """H423 — reread the ring from its file: another process may have written it."""
        with self._lock:
            self._load()

    def _deserialize(self, raw) -> None:
        facts = raw.get("facts", []) if isinstance(raw, dict) else raw
        self._facts = []
        self._sources = {}
        if not isinstance(facts, list):
            return
        for fact in facts:
            f = str(fact or "").strip()
            if f and f not in self._facts:
                self._facts.append(f)
        self._facts = self._facts[-self.cap:]
        self._sources = self._sources_from(raw, self._facts) or {}

    def chars(self, facts: "list[str] | None" = None) -> int:
        """H422 — the characters *facts* (default: the ring) hold as stored
        (``core_block.stored_chars``): the figure :meth:`put`, the memory tool and
        ``GET /api/memory`` hold against the budget."""
        from ..learning.core_block import stored_chars

        return stored_chars(self.list() if facts is None else list(facts))

    def _refusal(self, fact: str) -> "CoreMemoryOverBudget | None":
        """Under the locks, on the ring as just reread: why a curated ring refuses *fact*,
        or None when it fits every limit."""
        used, after = self.chars(self._facts), self.chars([*self._facts, fact])
        if self.fact_max_chars is not None and len(fact) > self.fact_max_chars:
            reason = "fact_too_long"
        elif after > self.char_budget:
            reason = "over_budget"
        elif len(self._facts) >= self.cap:
            reason = "full"
        else:
            return None
        return CoreMemoryOverBudget(self.budget_target, reason, chars=used, budget=self.char_budget,
                                    chars_after=after, fact_chars=len(fact), entries=len(self._facts),
                                    cap=self.cap, fact_max_chars=self.fact_max_chars)

    def put(self, fact: str) -> bool:
        """Add *fact* on top of the ring as it is on disk: the post-turn review's and the
        daily reflection's write (the model's ``memory`` tool writes by
        :meth:`compare_and_set`). True when the ring changed; False for an empty fact or
        one already saved. Raises :class:`CoreMemoryLocked`, or :class:`CoreMemoryDrift`
        over a hand edit that cannot be taken as the ring (nothing is written over it).

        H422: a ring with a :attr:`char_budget` refuses, as Hermes's store refuses every
        writer, a fact longer than :attr:`fact_max_chars`, or one that would take the ring
        past its budget (measured on what it holds) or its cap: it raises
        :class:`CoreMemoryOverBudget` with the ring's usage and limit, and nothing is
        written or rotated out. A ring without a budget rotates its oldest fact out at the
        cap (the H21.3 bounded ring)."""
        f = scrub_stored_text((fact or "").strip())    # H495: a fact is in every later prompt
        if not f:
            return False
        with self.locked(), self._lock:
            self._sync_locked()
            if f in self._facts:
                return False
            if self.char_budget is None:
                facts = [*self._facts, f][-self.cap:]
            else:
                refused = self._refusal(f)
                if refused is not None:
                    raise refused
                facts = [*self._facts, f]
            previous, previous_sources = self._facts, self._sources.copy()
            self._facts = facts
            try:
                self._save()
            except Exception:
                self._facts = previous   # a ring that could not be saved did not change
                self._sources = previous_sources
                raise
            return True

    def list(self) -> "list[str]":
        with self._lock:
            return list(self._facts)

    def compare_and_set(self, expected: "list[str]", facts: "list[str]", *,
                        sources: "dict[str, dict] | None" = None) -> bool:
        """H314 — replace the whole ring with *facts*, only if it still holds *expected*.

        The model's ``memory`` tool computes a new ring from one it read; a forget (or
        another write) that ran in between must win, so a stale ring is never written
        back over it. Returns False, and changes nothing, when the ring moved.

        H423: the ring is reread from its file under its lock first, so a move made by
        another process counts too. A hand edit raises :class:`CoreMemoryDrift` (its
        ``bak`` names the copy kept), and nothing is written over it."""
        masked = {f: scrub_stored_text(str(f).strip()) for f in facts}                 # H495
        cleaned = [masked[f] for f in facts if str(f or "").strip()]
        if sources is not None and type(sources) is dict:
            sources = {masked.get(fact, fact): source for fact, source in sources.items()}
        if len(cleaned) > self.cap or len(set(cleaned)) != len(cleaned):
            raise ValueError("a core ring holds at most `cap` distinct facts")
        if sources is not None and (type(sources) is not dict or
                                    any(fact not in cleaned or not self._valid_source(source)
                                        for fact, source in sources.items())):
            raise ValueError("invalid fact source metadata")
        with self.locked(), self._lock:
            bak = self._sync_locked()
            if bak is not None:
                raise CoreMemoryDrift(self.path, bak, None)
            if self._facts != list(expected):
                return False
            previous, previous_sources = self._facts, self._sources.copy()
            self._facts = cleaned
            self._sources = ({fact: dict(source) for fact, source in sources.items()} if sources is not None
                             else {fact: source for fact, source in previous_sources.items() if fact in cleaned})
            try:
                self._save()
            except Exception:
                self._facts = previous   # a ring that could not be saved did not change
                self._sources = previous_sources
                raise
            return True

    def render(self) -> str:
        facts = self.list()
        return "" if not facts else "[core memory]\n" + "\n".join(f"- {f}" for f in facts)

    def clear(self) -> int:
        """Explicit user-forget path: remove all core facts and persist empty state.

        H423: a forget wins over a hand edit (it is not kept) and deletes the ``.bak``
        copies of earlier ones. It waits longer than a write for the ring lock
        (:data:`CLEAR_LOCK_TIMEOUT_S`) but never writes without it: a writer that holds the
        lock has already reread the ring and would save the forgotten facts back over an
        unlocked clear. When the lock stays held, :class:`CoreMemoryLocked` is raised so the
        caller reports the forget as incomplete."""
        with self.locked(timeout=CLEAR_LOCK_TIMEOUT_S):
            return self._clear()

    def _clear(self) -> int:
        with self._lock:
            with suppress(CoreMemoryDrift):   # a hand edit is forgotten below either way
                self._sync_locked()
            count = len(self._facts)
            self._facts = []
            self._sources = {}
            self._save()
            self.has_good_copy = True
            if self.path is not None:
                for bak in self.path.parent.glob(f"{self.path.name}.*.bak"):
                    try:
                        bak.unlink()
                    except OSError:
                        logger.warning("core memory: %s could not be deleted", bak, exc_info=True)
            return count


# ── the module ────────────────────────────────────────────────────────────────

class LivingMemory:
    """Ties encoding, tiering, core and consolidation into one cognition module."""

    def __init__(
        self,
        embed_version: int = 1,
        encode_threshold: float = 0.3,
        core_path: str | Path | None = None,
        tiers_path: str | Path | None = None,
        user_path: str | Path | None = None,
    ) -> None:
        from ..learning.core_block import CHAR_BUDGETS
        from ..memory_tool import MAX_FACT_CHARS

        self.tiers = TieredMemory(path=tiers_path)
        # H422: each ring holds its prompt section's character budget (Hermes's 2200 for
        # the agent's notes, 1375 for the user profile) and the memory tool's per-fact cap
        # in the store, for every writer: a fact past either is refused, never made room for.
        self.core = CoreMemory(path=core_path, char_budget=CHAR_BUDGETS["memory"], budget_target="memory",
                               fact_max_chars=MAX_FACT_CHARS)
        # H20/H21 bridge: a second bounded core for *user* facts (who the user
        # is — hermes USER.md analog), distinct from agent-learned facts. Same
        # ring semantics; rendered as its own prompt section.
        self.user_core = CoreMemory(path=user_path, char_budget=CHAR_BUDGETS["user"], budget_target="user",
                                    fact_max_chars=MAX_FACT_CHARS)
        self.embed_version = embed_version
        self.encode_threshold = encode_threshold

    def encode(self, mem_id: str, content, surprise: float, nm: Optional[dict] = None) -> dict:
        """Gate on surprise; encode with neuromodulator-boosted strength."""
        if not encoding_gate(surprise, self.encode_threshold):
            return {"encoded": False, "reason": "below_surprise_gate"}
        strength = encoding_strength(surprise, nm)
        rec = self.tiers.add(mem_id, content, activation=strength, embed_version=self.embed_version)
        return {"encoded": True, "strength": strength, "tier": rec["tier"]}

    async def consolidate(self, phase: str = "nrem") -> dict:
        """NREM = stabilize/maintain (demote, never delete); REM = recombine."""
        if phase == "nrem":
            return {"phase": "nrem", **self.tiers.maintain()}
        return {"phase": "rem", "recombined": len(self.tiers.by_tier())}

    def records(self, prefix: str = "", limit: int = 50) -> "list[dict]":
        """Inspectable records for integration tests/API callers; no mutation."""
        return self.tiers.records(prefix=prefix, limit=limit)

    def has_text_digest(self, text_sha256: str, prefix: str = "turn:", limit: int = 1000) -> bool:
        """Return whether a recent metadata record already carries this digest."""
        needle = str(text_sha256 or "")
        if not needle:
            return False
        for record in self.records(prefix=prefix, limit=limit):
            content = record.get("content") if isinstance(record, dict) else None
            if isinstance(content, dict) and str(content.get("text_sha256") or "") == needle:
                return True
        return False

    def access(self, mem_id: str) -> Optional[dict]:
        """Reactivate a remembered trace when recall uses it."""
        return self.tiers.access(mem_id)

    async def reproject_stale(
        self,
        embedder: Optional[Callable] = None,
        current_version: Optional[int] = None,
        limit: int = 100,
    ) -> dict:
        """Re-embed stale tier records when an embedder is explicitly supplied."""
        target_version = int(current_version or self.embed_version)
        if embedder is None:
            return {
                "available": False,
                "reason": "embedder_unavailable",
                "checked": 0,
                "reprojected": 0,
                "updated": 0,
                "version": target_version,
            }
        records = self.tiers.records(limit=limit)
        stale = [dict(r) for r in records if needs_reprojection(r, target_version)]
        if not stale:
            return {
                "available": True,
                "checked": len(records),
                "reprojected": 0,
                "updated": 0,
                "version": target_version,
            }
        result = await reproject(stale, current_version=target_version, embedder=embedder)
        changed = [r for r in stale if not needs_reprojection(r, target_version)]
        updated = self.tiers.update_records(changed)
        return {"available": True, "checked": len(records), "updated": updated, **result}

    def clear(self) -> dict:
        """Explicit user-forget path for live cognition memory.

        H423 review: every store is cleared even when a ring stays locked; the ring that
        could not be cleared is then raised (:class:`CoreMemoryLocked`) so the forget is
        reported incomplete rather than claimed."""
        out: dict = {}
        stuck: list[str] = []
        for name, store in (("core", self.core), ("tiers", self.tiers), ("user_core", self.user_core)):
            try:
                out[name] = store.clear()
            except CoreMemoryLocked:
                logger.warning("living memory: the %s ring stayed locked; it was not forgotten", name)
                stuck.append(name)
        if stuck:
            raise CoreMemoryLocked(f"{', '.join(stuck)} stayed locked by another writer and was not "
                                   "forgotten; run the forget again")
        return out

    def status(self) -> dict:
        return {"available": True, "tiers": self.tiers.by_tier(),
                "core": len(self.core.list()),
                "user_core": len(self.user_core.list()),
                "embed_version": self.embed_version}

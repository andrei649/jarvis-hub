"""
bitemporal.py — H14.1 Bi-temporal Knowledge Graph (Graphiti/Zep-style).

Facts are (subject, predicate, object) triples carrying two timelines:

* **valid-time** (`valid_from` / `valid_to`) — when the fact is true in the world;
* **transaction-time** (`ingested_at`) — when we learned it.

A contradicting fact does **not delete** the prior one: for a single-valued
predicate the old fact is *invalidated* (its `valid_to` is closed at the new
fact's `valid_from`, and `invalidated_at` is stamped), preserving history. Recall
is "as-of": ``as_of(at)`` returns what was true in the world at time *at*, and
``known_as_of(at)`` returns everything ingested by *at*. ``believed_as_of(at)`` is
the stricter transaction-time question the memory explorer's scrubber asks, "what did
the store believe at *at*": a fact ingested by then and not yet superseded or
retracted by then, shown as the store held it at that moment.

H447 adds what makes the store safe to recall from:

* **merge** — a statement heard again corroborates the fact it repeats, a fact learned late
  is filed where it belongs in valid time instead of replacing the present, and two names
  the owner calls one entity share one timeline (``merge_entities``);
* **trust** — every fact has a trust the owner's verdicts move (``feedback``), which orders
  recall and, below a floor, keeps a fact out of it;
* **governance** — ``learn`` never replaces a fact the owner confirmed and never re-learns
  one the owner retracted: it holds a proposal for the owner (``decide``). A merge of two
  names obeys the same rule;
* **retraction** — ``retract`` says a statement was never true, so every row that makes it
  goes at once. It leaves every "what is true" answer, brings back the different fact it had
  replaced, and stays readable as what was believed before then.

Times are plain numbers (epoch seconds) so the store is deterministic and
offline-testable. Persistence is a single JSON file (atomic writes).
"""

from __future__ import annotations

import copy
import hashlib
import json
import secrets
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from agents.core.paths import data_path

from ..persistence import JsonStore
from ..security import taint
from . import fact_rules as rules

DEFAULT_PATH = data_path("bitemporal_kg.json")
MAX_PENDING = 100     # waiting proposals per kind of source; past it a new one is dropped
MAX_DECIDED = 500     # decided ones kept, so a declined statement is not proposed again
_FOREVER = float("inf")
_PROPOSAL_KEYS = frozenset({"id", "subject", "predicate", "object", "valid_from", "multi", "status"})
# What a fact's successor inherits when the fact itself is replaced or taken back.
_CLOSURE = ("valid_to", "invalidated_at", "invalidated_tx", "superseded_by")


class FactChanged(Exception):
    """The fact or proposal is not in the state the owner reviewed."""


class BiTemporalKG(JsonStore):
    def __init__(self, path: str | Path = DEFAULT_PATH) -> None:
        super().__init__(path)

    def _serialize(self):
        return {"facts": self._facts, "seq": self._seq,
                "aliases": self._aliases, "proposals": self._proposals}

    def _deserialize(self, raw) -> None:
        raw = raw if isinstance(raw, dict) else {}
        self._facts = raw.get("facts", [])
        self._seq = raw.get("seq", len(self._facts))
        aliases, proposals = raw.get("aliases"), raw.get("proposals")
        # folded name -> the entity the owner merged it into
        self._aliases = {k: v for k, v in aliases.items() if isinstance(v, str)} \
            if isinstance(aliases, dict) else {}
        self._proposals = [p for p in proposals if isinstance(p, dict) and p.keys() >= _PROPOSAL_KEYS] \
            if isinstance(proposals, list) else []
        self._link_successions()

    def _link_successions(self) -> None:
        """A row closed before H447 does not say which fact closed it: it is the one that
        starts, for the same subject and predicate, at the moment the row ends."""
        starts: dict[tuple, int] = {}
        for f in self._facts:
            starts[(rules.fold(f["subject"]), rules.predicate_key(f["predicate"]), f["valid_from"])] = f["id"]
        for f in self._facts:
            if (f.get("superseded_by") is None and f.get("retracted_at") is None
                    and f["valid_to"] is not None and f["valid_to"] == f["invalidated_at"]
                    and f["valid_from"] < f["valid_to"]):
                heir = starts.get((rules.fold(f["subject"]), rules.predicate_key(f["predicate"]), f["valid_to"]))
                if heir is not None:
                    f["superseded_by"] = heir
        # Such a row does not say either when we learned it had ended. Work that out while
        # the times it is worked out from still are what they were.
        ends = self._tx_ends(self._facts)
        for f in self._facts:
            if f.get("superseded_by") is not None and f.get("invalidated_tx") is None:
                f["invalidated_tx"] = ends[f["id"]]

    @contextmanager
    def _all_or_nothing(self, rehearse: bool = False):
        """An owner's change, under the lock: a refused step or a failed save leaves the
        store as it was, so memory never says something the file does not. *rehearse* takes
        the change back once its result is known, for a review."""
        with self._lock:
            before = copy.deepcopy((self._facts, self._seq, self._aliases, self._proposals))
            try:
                yield
                if rehearse:
                    self._facts, self._seq, self._aliases, self._proposals = before
                else:
                    self._save()
            except BaseException:
                self._facts, self._seq, self._aliases, self._proposals = before
                raise

    # ── names (H447) ───────────────────────────────────────────────────────

    def _entity(self, name) -> str:
        key = rules.fold(name)
        target = self._aliases.get(key)
        return rules.fold(target) if target is not None else key

    def _triple(self, subject, predicate, obj) -> tuple[str, str, str]:
        return self._entity(subject), rules.predicate_key(predicate), self._entity(obj)

    def _resolve(self, name: str) -> str:
        key = self._entity(name)
        target = self._aliases.get(rules.fold(name))
        if target is not None:
            return target
        for f in self._facts:
            for stored in (f["subject"], f["object"]):
                if isinstance(stored, str) and rules.fold(stored) == key:
                    return stored
        return name

    def resolve(self, name: str) -> str:
        """The name this entity is already known by; *name* itself when it is new."""
        with self._lock:
            return self._resolve(name)

    # ── write ──────────────────────────────────────────────────────────────

    @staticmethod
    def _live(f: dict) -> bool:
        """Part of the timeline: still believed, or closed only because a newer fact took
        over. A fact that was ended or retracted, or whose entity was deleted, is not."""
        if f.get("retracted_at") is not None:
            return False
        if f.get("superseded_by") is not None:
            return True
        return f["valid_to"] is None and f["invalidated_at"] is None

    @staticmethod
    def _covers(f: dict, at: float) -> bool:
        return f["valid_from"] <= at and (f["valid_to"] is None or at < f["valid_to"])

    def _slot(self, subject, predicate) -> list[dict]:
        """The live facts that answer the same question (same subject, same predicate)."""
        want = (self._entity(subject), rules.predicate_key(predicate))
        return [f for f in self._facts if self._live(f)
                and (self._entity(f["subject"]), rules.predicate_key(f["predicate"])) == want]

    @staticmethod
    def _close(f: dict, at: float, tx: float, by: int) -> None:
        f["valid_to"] = at
        f["invalidated_at"] = at
        # Transaction time of the supersession: when WE learned the newer fact
        # (``invalidated_at`` above is valid time). A second close keeps the first one.
        if f.get("invalidated_tx") is None:
            f["invalidated_tx"] = tx
        f["superseded_by"] = by

    def _new_row(self, subject, predicate, obj, valid_from, ingested_at, **fields) -> dict:
        self._seq += 1
        row = {"id": self._seq, "subject": subject, "predicate": predicate, "object": obj,
               "valid_from": valid_from, "valid_to": None, "ingested_at": ingested_at,
               "invalidated_at": None, **fields}
        self._facts.append(row)
        return row

    @staticmethod
    def _start_earlier(f: dict, at: float, tx: float) -> None:
        """*f* turns out to have begun before we thought. When it was believed to begin
        until now stays readable (``believed_as_of``)."""
        f.setdefault("started", []).append([tx, f["valid_from"]])
        f["valid_from"] = at

    @staticmethod
    def _holds_several(predicate, slot: list[dict]) -> bool:
        """Whether the facts of *slot* stand side by side: its relation is of that kind, the
        owner said so, or (a row written before H447 does not say) two already do."""
        return (rules.is_multi(predicate) or any(f.get("multi") for f in slot)
                or sum(f["valid_to"] is None for f in slot) > 1)

    def _merge_in(self, subject, predicate, obj, valid_from, ingested_at, multi, source) -> tuple[dict, list[dict], bool]:
        """File one statement in the timeline: ``(fact, facts it closed or set aside, is it new)``."""
        slot = self._slot(subject, predicate)
        said = self._entity(obj)
        covering = [f for f in slot if self._covers(f, valid_from)]
        # What is already known to begin later, first one first.
        later = sorted((f for f in slot if f["valid_from"] > valid_from), key=lambda f: (f["valid_from"], f["id"]))
        same = next((f for f in covering if self._entity(f["object"]) == said), None)
        closed: list[dict] = []
        if same is None:
            twin = next((f for f in (later if multi else later[:1]) if self._entity(f["object"]) == said), None)
            if twin is not None:
                # The same fact, said to have begun earlier: one fact, with the earlier start.
                # Somebody else's word corroborates the owner's fact but does not date it.
                if source in rules.OWN_WORDS or not rules.is_own_word(twin):
                    if not multi:
                        closed = covering
                        for f in closed:
                            self._close(f, valid_from, ingested_at, twin["id"])
                    self._start_earlier(twin, valid_from, ingested_at)
                same = twin
        if same is not None:
            same["seen"] = same.get("seen", 1) + 1
            same["last_seen"] = max(same.get("last_seen") or same["ingested_at"], ingested_at)
            if source in rules.OWNER_SOURCES:
                self._vouch(same, ingested_at)
            if source in rules.OWN_WORDS:
                closed = closed + self._stand(same)
            return same, closed, False
        row = self._new_row(self._resolve(subject), predicate, self._resolve(obj), valid_from, ingested_at,
                            source=source, trust=rules.initial_trust(source), seen=1)
        if multi:
            row["multi"] = True
            return row, [], True
        for f in covering:
            self._close(f, valid_from, ingested_at, row["id"])
        if later:      # something newer is already known: this one is history that ends there
            self._close(row, later[0]["valid_from"], ingested_at, later[0]["id"])
            if source in rules.OWN_WORDS:
                covering = covering + self._stand(row)
        return row, covering, True

    def _stand(self, f: dict) -> list[dict]:
        """The owner's word on *f* is not ended by somebody else's statement that would have
        waited had it come after: it waits now. Returns what was set aside."""
        now, aside = time.time(), []
        while self._live(f) and f.get("superseded_by") is not None:
            heir = self._find(f["superseded_by"])
            if heir is None or not self._live(heir) or rules.is_own_word(heir):
                break
            reason = self._outranked(heir.get("source") or "", f)
            if not reason:
                break
            closure = {k: heir[k] for k in _CLOSURE if k in heir}
            self._set_aside(heir, False, reason, now)
            self._repoint(heir, f)
            self._void(heir, now, "held")
            for k in _CLOSURE:
                f.pop(k, None)
            f.update({"valid_to": None, "invalidated_at": None, **closure})
            aside.append(heir)
        return aside

    @staticmethod
    def _vouch(f: dict, now: float) -> None:
        f["trust"] = max(rules.trust_of(f), rules.TRUST_OWNER)
        f["confirmed_at"] = now

    def add_fact(
        self,
        subject: str,
        predicate: str,
        obj: str,
        valid_from: Optional[float] = None,
        ingested_at: Optional[float] = None,
        multi: bool = False,
        source: str = "",
    ) -> dict:
        """Add a fact, as asserted by the caller. For single-valued predicates (default), an
        existing valid fact for the same (subject, predicate) with a *different* object is
        invalidated (closed) at ``valid_from`` rather than deleted; a fact older than what is
        already known is filed as history, and a repeated one corroborates (H447). A relation
        known to hold several values (``fact_rules``) does so without *multi*.
        """
        now = time.time()
        valid_from = now if valid_from is None else float(valid_from)
        ingested_at = now if ingested_at is None else float(ingested_at)
        return self.state_fact(subject, predicate, obj, valid_from, ingested_at, multi, source)["fact"]

    def state_fact(self, subject: str, predicate: str, obj: str, valid_from: float, ingested_at: float,
                   multi: bool = False, source: str = "owner") -> dict:
        """``add_fact`` that also says what the fact replaced (``closed``): the ones it took
        over from, and somebody else's later one, which now waits for the owner."""
        with self._lock:
            fact, closed, _ = self._merge_in(subject, predicate, obj, valid_from, ingested_at,
                                             multi or rules.is_multi(predicate), source)
            self._answered(subject, predicate, obj)
            self._save()
            return {"fact": dict(fact), "closed": [dict(f) for f in closed]}

    def _answered(self, subject, predicate, obj) -> None:
        """The owner has just said this: a question waiting about it is answered."""
        said = self._triple(subject, predicate, obj)
        self._proposals = [p for p in self._proposals if p["status"] != "pending"
                           or self._triple(p["subject"], p["predicate"], p["object"]) != said]

    @staticmethod
    def _outranked(source: str, fact: dict) -> str:
        """Why a statement from *source* that nobody reviewed may not replace *fact*, or ``""``."""
        if fact.get("confirmed_at") or rules.trust_of(fact) >= rules.PROTECT_FROM:
            return "contradicts_confirmed"
        if source not in rules.OWN_WORDS and rules.is_own_word(fact) and rules.trust_of(fact) >= rules.RECALL_FLOOR:
            return "contradicts_own_words"
        return ""

    def learn(self, subject: str, predicate: str, obj: str, *, valid_from: Optional[float] = None,
              source: str = "", unclear_time: bool = False) -> dict:
        """File a statement nobody reviewed (a turn's extraction, a capture, another user).

        ``outcome``: ``added``, ``seen`` (it repeats a fact), ``held`` (a proposal waits for
        the owner), ``declined`` (the owner already said no) or ``full`` (too many wait).
        It is held when it would replace a fact the owner confirmed, replace the owner's own
        words with somebody else's, or repeat a fact the owner retracted. With *unclear_time*
        (it may be about the past) it replaces nothing. Whether the relation holds several
        values is not the speaker's to say, and only the owner states what is yet to begin: a
        later date is read as now. ``closed`` lists the facts an added one took over from."""
        now = time.time()
        at = now if valid_from is None else min(now, float(valid_from))
        with self._lock:
            said, slot = self._entity(obj), self._slot(subject, predicate)
            multi = self._holds_several(predicate, slot)
            slot = [f for f in slot if self._covers(f, at)]
            reason = ""
            if not any(self._entity(f["object"]) == said for f in slot):
                if self._was_retracted(subject, predicate, obj):
                    reason = "retracted_before"
                elif not multi:
                    reason = next(filter(None, (self._outranked(source, f) for f in slot)), "") or (
                        "unclear_time" if unclear_time and slot else "")
            if reason:
                outcome, proposal = self._hold(subject, predicate, obj, at, multi, source, reason, now)
                self._save()
                return {"outcome": "held" if outcome == "waiting" else outcome, "fact": None, "closed": [], "proposal": proposal}
            fact, closed, new = self._merge_in(subject, predicate, obj, at, now, multi, source)
            self._save()
            return {"outcome": "added" if new else "seen", "fact": dict(fact),
                    "closed": [dict(f) for f in closed], "proposal": None}

    def hold_if_retracted(self, subject: str, predicate: str, obj: str, source: str) -> Optional[dict]:
        """For a writer that does not file facts (the map editor): ``None`` when the owner has
        not retracted this statement, else it is held like any other and must not be drawn."""
        now = time.time()
        with self._lock:
            if not self._was_retracted(subject, predicate, obj):
                return None
            multi = self._holds_several(predicate, self._slot(subject, predicate))
            outcome, proposal = self._hold(subject, predicate, obj, now, multi, source, "retracted_before", now)
            self._save()
            return {"outcome": "held" if outcome == "waiting" else outcome, "proposal": proposal}

    def propose(self, subject: str, predicate: str, obj: str, *, multi: bool = False,
                source: str = "", reason: str = "extracted") -> Optional[dict]:
        """Hold a statement for the owner without filing it. ``None`` when the timeline
        already says so, or the owner was already asked."""
        now = time.time()
        with self._lock:
            said, slot = self._entity(obj), self._slot(subject, predicate)
            if any(self._entity(f["object"]) == said and self._covers(f, now) for f in slot):
                return None
            if slot:            # what is on file knows better than the proposer
                multi = self._holds_several(predicate, slot)
            outcome, proposal = self._hold(subject, predicate, obj, now, multi, source, reason, now)
            if outcome != "held":
                return None
            self._save()
            return proposal

    def _was_retracted(self, subject, predicate, obj) -> bool:
        """The owner retracted this and has not stated or confirmed it again since."""
        want = self._triple(subject, predicate, obj)
        same = [f for f in self._facts if self._triple(f["subject"], f["predicate"], f["object"]) == want]
        denied = [f for f in same if f.get("retracted_reason") == "wrong"]
        if not denied:
            return False
        when, last = max(f["retracted_at"] for f in denied), max(f.get("retracted_seq", f["id"]) for f in denied)
        return not any(f.get("retracted_at") is None and (
            (f.get("source") in rules.OWNER_SOURCES and f["id"] > last) or (f.get("confirmed_at") or 0) >= when)
            for f in same)

    @staticmethod
    def _source_kind(source) -> str:
        return str(source or "").split(":", 1)[0]

    def _room(self, source) -> bool:
        """Whether one more proposal of this kind of source may wait. Counted per kind, so a
        flood from outside cannot keep the owner's own words out."""
        kind = self._source_kind(source)
        return sum(p["status"] == "pending" and self._source_kind(p.get("source")) == kind
                   for p in self._proposals) < MAX_PENDING

    def _hold(self, subject, predicate, obj, at, multi, source, reason, now, always=False) -> tuple[str, Optional[dict]]:
        want = self._triple(subject, predicate, obj)
        for p in self._proposals:
            if p["status"] in ("pending", "declined") \
                    and self._triple(p["subject"], p["predicate"], p["object"]) == want:
                return ("waiting" if p["status"] == "pending" else "declined"), self._shown(p)
        if not always and not self._room(source):
            return "full", None
        proposal = {"id": max((p["id"] for p in self._proposals), default=0) + 1,
                    "subject": self._resolve(subject), "predicate": predicate, "object": self._resolve(obj),
                    "valid_from": min(at, now), "multi": bool(multi), "source": source, "reason": reason,
                    "proposed_at": now, "status": "pending"}
        self._proposals.append(proposal)
        return "held", self._shown(proposal)

    def _starts(self, proposal: dict) -> float:
        """When a held statement begins once approved: when it was said to, but now if
        everything known to come after it was only learned while it waited. The owner
        approves it against what is true now, not as a home that has ended since."""
        later = [f["ingested_at"] for f in self._slot(proposal["subject"], proposal["predicate"])
                 if f["valid_from"] > proposal["valid_from"]]
        return time.time() if later and min(later) > proposal["proposed_at"] else proposal["valid_from"]

    def _shown(self, proposal: dict) -> dict:
        """A proposal with when it would begin and the facts approving it would close."""
        out = dict(proposal)
        out["contradicts"] = []
        if proposal["status"] == "pending":
            out["starts"] = proposal["valid_from"] if proposal["multi"] else self._starts(proposal)
            if not proposal["multi"]:
                out["contradicts"] = [
                    dict(f) for f in self._slot(proposal["subject"], proposal["predicate"])
                    if self._covers(f, out["starts"])
                    and self._entity(f["object"]) != self._entity(proposal["object"])]
        return out

    def proposals(self, status: str = "pending") -> list[dict]:
        """The owner's own words first, then what others said."""
        with self._lock:
            rows = [self._shown(p) for p in self._proposals if not status or p["status"] == status]
        return sorted(rows, key=lambda p: p.get("source") not in rules.OWN_WORDS)

    def full_kinds(self) -> list[str]:
        """The kinds of source whose new proposals are dropped until the owner answers some."""
        with self._lock:
            kinds = {self._source_kind(p.get("source")) for p in self._proposals}
            return sorted(kind for kind in kinds if not self._room(kind))

    def decide(self, proposal_id: int, approve: bool) -> Optional[dict]:
        """The owner's answer to a proposal. ``None`` when there is no such proposal."""
        with self._all_or_nothing():
            p = next((p for p in self._proposals if p["id"] == proposal_id), None)
            if p is None:
                return None
            if p["status"] != "pending":
                raise FactChanged
            starts, now = p["valid_from"] if p["multi"] else self._starts(p), time.time()
            p["status"], p["decided_at"] = ("approved" if approve else "declined"), now
            fact, closed = None, []
            if approve:
                fact, closed, _ = self._merge_in(p["subject"], p["predicate"], p["object"],
                                                 starts, now, p["multi"], "approved")
            decided = [q for q in self._proposals if q["status"] != "pending"]
            for old in sorted(decided, key=lambda q: q.get("decided_at", 0))[:-MAX_DECIDED]:
                self._proposals.remove(old)
            return {"proposal": dict(p), "fact": dict(fact) if fact else None,
                    "closed": [dict(f) for f in closed]}

    # ── the owner's verdicts (H447) ────────────────────────────────────────

    def _find(self, fact_id: int) -> Optional[dict]:
        return next((f for f in self._facts if f["id"] == fact_id), None)

    def feedback(self, fact_id: int, helpful: bool) -> Optional[dict]:
        """The owner says a fact is right or wrong: its trust moves, and with it its place
        in recall. Nothing is deleted. ``None`` when there is no such fact."""
        with self._all_or_nothing():
            f = self._find(fact_id)
            if f is None:
                return None
            if f.get("retracted_at") is not None:
                raise FactChanged
            f["trust"] = rules.moved(rules.trust_of(f), helpful)
            count = "helpful" if helpful else "unhelpful"
            f[count] = f.get(count, 0) + 1
            f["confirmed_at"] = time.time() if helpful else None
            if helpful and self._covers(f, time.time()):
                self._stand(f)
            return dict(f)

    def _stretches(self, triple: tuple[str, str, str]) -> list[list[dict]]:
        """The live rows of one statement, in unbroken stretches of time, oldest first. A
        fact brought back by a retraction is a second row right after its first."""
        rows = [f for f in self._facts if self._live(f)
                and self._triple(f["subject"], f["predicate"], f["object"]) == triple]
        out: list[list[dict]] = []
        for f in sorted(rows, key=lambda f: (f["valid_from"], f["id"])):
            joined = next((s for s in out if any(g.get("superseded_by") == f["id"] for g in s)), None)
            if joined is None:
                out.append([f])
            else:
                joined.append(f)
        return out

    def _before(self, stretch: list[dict]) -> Optional[dict]:
        """The different fact *stretch* took over from."""
        ids = {f["id"] for f in stretch}
        return max((g for g in self._facts if g.get("superseded_by") in ids and g["id"] not in ids
                    and self._live(g) and g["valid_to"] == stretch[0]["valid_from"]),
                   key=lambda g: (g["valid_from"], g["id"]), default=None)

    def review_retraction(self, fact_id: int) -> Optional[dict]:
        """What retracting a fact would change, and the review code that binds to it.
        ``also`` lists the other times the same statement was held true: they go with it."""
        with self._lock:
            f = self._find(fact_id)
            if f is None:
                return None
            if f.get("retracted_at") is not None:
                raise FactChanged
            return self._review(f)

    def _review(self, f: dict) -> dict:
        triple = self._triple(f["subject"], f["predicate"], f["object"])
        stretches = self._stretches(triple)
        its_own = next((s for s in stretches if f in s), [f])
        back = self._before(its_own) if self._live(f) else None      # an ended fact left its time empty
        rows = [g for g in self._facts if g.get("retracted_at") is None
                and self._triple(g["subject"], g["predicate"], g["object"]) == triple]
        material = json.dumps([f["id"], rows, [self._before(s) for s in stretches]], sort_keys=True, default=repr)
        return {"fact": dict(f), "restores": dict(back) if back else None,
                "also": [dict(g) for g in rows if g not in its_own and g["valid_from"] != g["valid_to"]],
                "review": hashlib.sha256(material.encode("utf-8")).hexdigest()}

    def retract(self, fact_id: int, review: str, replacement: Optional[str] = None) -> Optional[dict]:
        """The owner says a statement was never true, optionally what is true instead.

        Every row that makes the statement goes: its other stretches of time, and the one a
        retraction once brought back. The rows stay, marked, so "what did you believe then"
        keeps its answer; every "what is true" answer drops them. Each stretch goes to
        *replacement*, or back to the different fact it had replaced. Raises
        :class:`FactChanged` when anything the owner reviewed has changed since,
        ``ValueError`` when *replacement* is the fact itself."""
        with self._all_or_nothing():
            f = self._find(fact_id)
            if f is None:
                return None
            if f.get("retracted_at") is not None or not secrets.compare_digest(self._review(f)["review"], review):
                raise FactChanged
            if replacement is not None and self._entity(replacement) == self._entity(f["object"]):
                raise ValueError("same fact")
            now = time.time()
            several = self._holds_several(f["predicate"], self._slot(f["subject"], f["predicate"]))
            heirs = self._take_back(self._triple(f["subject"], f["predicate"], f["object"]), several, now, replacement)
            if replacement is not None:
                self._answered(f["subject"], f["predicate"], replacement)
            heir = heirs.get(fact_id)
            return {"fact": dict(f), "restored": dict(heir) if heir and replacement is None else None,
                    "corrected": dict(heir) if heir and replacement is not None else None}

    def _take_back(self, triple: tuple[str, str, str], several: bool, now: float,
                   replacement: Optional[str] = None) -> dict:
        """Mark every row of one statement as never true and give its time to what takes
        over: retracted row id -> that fact."""
        heirs: dict[int, dict] = {}
        gone = [f for f in self._facts if f.get("retracted_at") is None
                and self._triple(f["subject"], f["predicate"], f["object"]) == triple]
        for stretch in self._stretches(triple):
            ids, first = {f["id"] for f in stretch}, stretch[0]
            last = next(f for f in reversed(stretch) if f.get("superseded_by") not in ids)
            closure = {k: last[k] for k in _CLOSURE if k in last}
            back = self._before(stretch)
            for f in stretch:
                self._void(f, now, "wrong")
            if replacement is not None:
                heir = self._take_over(first, self._resolve(replacement), first["valid_from"], closure, several, now,
                                       source="owner", trust=rules.TRUST_OWNER, seen=1, confirmed_at=now,
                                       corrects=last["id"])
            elif back is not None:
                kept = {k: back[k] for k in ("source", "trust", "seen", "confirmed_at") if k in back}
                heir = self._take_over(back, back["object"], first["valid_from"], closure, several, now,
                                       restores=back["id"], **kept)
            else:
                continue
            for g in self._facts:
                if g.get("superseded_by") in ids and g["id"] not in ids:
                    g["superseded_by"] = heir["id"]
            heirs.update(dict.fromkeys(ids, heir))
        for f in gone:
            if f.get("retracted_at") is None:      # an ended row: over, but still an answer about the past
                self._void(f, now, "wrong")
            f["retracted_seq"] = self._seq         # what the owner states after this has a higher id
        return heirs

    def _take_over(self, like: dict, obj: str, start: float, closure: dict, several: bool, now: float, **fields) -> dict:
        """Give a freed stretch of time to *obj*. When the same fact already stands beside it,
        or begins where the stretch ends, that one starts earlier instead of being doubled."""
        said = self._entity(obj)
        slot = [f for f in self._slot(like["subject"], like["predicate"]) if self._entity(f["object"]) == said]
        twin = min((f for f in slot if f["valid_to"] is None), key=lambda f: f["valid_from"], default=None) \
            if several else next((f for f in slot if f["id"] == closure.get("superseded_by")), None)
        if twin is not None:
            if start < twin["valid_from"]:
                self._start_earlier(twin, start, now)
            if fields.get("source") in rules.OWNER_SOURCES:
                self._vouch(twin, now)
            return twin
        heir = self._new_row(like["subject"], like["predicate"], obj, start, now, **{**fields, **closure})
        if several:
            heir["multi"] = True
        return heir

    @staticmethod
    def _void(f: dict, now: float, reason: str) -> None:
        f["retracted_at"], f["retracted_reason"] = now, reason
        # An empty stretch of valid time, so a reader that predates retraction drops it too.
        f["valid_to"] = f["valid_from"]
        f["invalidated_at"] = f["valid_from"]
        if f.get("invalidated_tx") is None:
            f["invalidated_tx"] = now

    def review_merge(self, name: str, into: str, known: bool = False) -> Optional[dict]:
        """What ``merge_entities`` would do, and the review code that binds to it."""
        with self._all_or_nothing(rehearse=True):
            return self._join(name, into, known)

    def merge_entities(self, name: str, into: str, known: bool = False, review: Optional[str] = None) -> Optional[dict]:
        """The owner says two names are one entity: *name*'s facts move to *into*, their
        timelines are merged by valid time, and later mentions of *name* land on *into*.
        ``None`` when nothing here names *name* and the caller does not know it either.
        A row keeps the name it was said with (``subject_said`` / ``object_said``).

        Joining names is no verdict on what was said under them, so the rules of ``learn``
        hold: a row nobody vouched for that contradicts a confirmed fact, or repeats a
        retracted one, is set aside for the owner (``held``). ``closed`` lists what else stops
        being true now, ``restored`` what is true again. With *review*, only what was reviewed."""
        with self._all_or_nothing():
            result = self._join(name, into, known)
            if result is not None and review is not None and not secrets.compare_digest(result["review"], review):
                raise FactChanged
            return result

    def _join(self, name: str, into: str, known: bool) -> Optional[dict]:
        old, target = self._entity(name), self._resolve(into)
        new = rules.fold(target)
        if old == new:
            raise ValueError("same entity")
        moving = [f for f in self._facts
                  if old in (self._entity(f["subject"]), self._entity(f["object"]))]
        if not moving and not known:
            return None
        before = {f["id"]: json.dumps(f, sort_keys=True, default=repr) for f in self._facts}
        # A legacy row does not say whether its predicate holds several values: two open
        # ones side by side, before the merge, are the evidence that it does.
        seen, plural = {}, set()
        for f in self._facts:
            if self._live(f) and f["valid_to"] is None:
                subject, predicate, obj = self._triple(f["subject"], f["predicate"], f["object"])
                if seen.setdefault((subject, predicate), obj) != obj:
                    plural.add(predicate)
        for f in moving:
            for side in ("subject", "object"):
                if self._entity(f[side]) == old:
                    f.setdefault(f"{side}_said", f[side])
                    f[side] = target
        for key, value in list(self._aliases.items()):
            if rules.fold(value) == old:
                self._aliases[key] = target
        self._aliases[old] = target
        now = time.time()
        for f in moving:
            if self._entity(f["subject"]) == self._entity(f["object"]) and self._live(f):
                self._void(f, now, "merged")
        # Retracted rows count too: what the owner retracted under one name is retracted.
        slots = {self._triple(f["subject"], f["predicate"], "")[:2] for f in moving}
        reviewed = [target] + [before[f["id"]] for f in self._facts
                               if self._triple(f["subject"], f["predicate"], "")[:2] in slots]
        was, held = self._true_now(slots, now), []
        for slot in slots:
            held += self._reconcile(slot, slot[1] in plural or rules.is_multi(slot[1]), now)
        true, aside = self._true_now(slots, now), {self._triple(p["subject"], p["predicate"], p["object"]) for p in held}
        closed = [f for t, f in was.items() if t not in true and t not in aside]
        return {"into": target, "facts_moved": len(moving), "held": [self._shown(p) for p in held],
                "facts_closed": len(closed), "closed": closed,
                "restored": [f for t, f in true.items() if t not in was],
                "true_now": list(true.values()),
                "review": hashlib.sha256("\n".join(reviewed).encode("utf-8")).hexdigest()}

    def _true_now(self, slots: set, now: float) -> dict[tuple, dict]:
        """statement -> the fact making it now, in these slots."""
        return {t: dict(f) for f in self._facts
                if f.get("retracted_at") is None and self._valid_at(f, now)
                and (t := self._triple(f["subject"], f["predicate"], f["object"]))[:2] in slots}

    def _slot_rows(self, slot: tuple[str, str]) -> list[dict]:
        rows = [f for f in self._facts if self._live(f)
                and self._triple(f["subject"], f["predicate"], "")[:2] == slot]
        return sorted(rows, key=lambda f: (f["valid_from"], f["ingested_at"], f["id"]))

    def _set_aside(self, f: dict, multi: bool, reason: str, now: float) -> dict:
        """The proposal that keeps a fact the merge may not file. It always finds room: a
        merge loses nothing. ``status`` says when the owner had declined it before."""
        want = self._triple(f["subject"], f["predicate"], f["object"])
        self._hold(f["subject"], f["predicate"], f["object"], f["valid_from"], multi,
                   f.get("source") or "", reason, now, always=True)
        return next(p for p in self._proposals if p["status"] in ("pending", "declined")
                    and self._triple(p["subject"], p["predicate"], p["object"]) == want)

    def _reconcile(self, slot: tuple[str, str], multi: bool, now: float) -> list[dict]:
        """Make one slot consistent after a merge; the proposals for what it set aside."""
        multi = multi or any(f.get("multi") for f in self._slot_rows(slot))
        held: dict[int, dict] = {}
        said = {self._triple(f["subject"], f["predicate"], f["object"]): f for f in self._facts
                if f.get("retracted_at") is None and self._triple(f["subject"], f["predicate"], "")[:2] == slot}
        for triple in said:
            if self._was_retracted(*triple):
                present = next((f for s in self._stretches(triple) for f in s if f["valid_to"] is None), None)
                if present is not None:
                    p = self._set_aside(present, multi, "retracted_before", now)
                    held[p["id"]] = p
                self._take_back(triple, multi, now)
        kept: list[dict] = []
        for f in self._slot_rows(slot):
            end = f["valid_to"] if f["valid_to"] is not None else _FOREVER
            twin = next((g for g in reversed(kept) if self._entity(g["object"]) == self._entity(f["object"])
                         and (multi or g is kept[-1])
                         and f["valid_from"] < (g["valid_to"] if g["valid_to"] is not None else _FOREVER)), None)
            if twin is not None:                        # the same thing, said under both names
                twin["seen"] = twin.get("seen", 1) + f.get("seen", 1)
                twin["trust"] = max(rules.trust_of(twin), rules.trust_of(f))
                twin["confirmed_at"] = twin.get("confirmed_at") or f.get("confirmed_at")
                if end > (twin["valid_to"] if twin["valid_to"] is not None else _FOREVER) \
                        or twin.get("superseded_by") == f["id"]:
                    for k in _CLOSURE:
                        twin.pop(k, None)
                        if k in f:
                            twin[k] = f[k]
                    twin.setdefault("valid_to", None)
                    twin.setdefault("invalidated_at", None)
                self._repoint(f, twin)
                self._void(f, now, "merged")
                continue
            if not multi and kept and self._covers(kept[-1], f["valid_from"]):
                vouched = f.get("confirmed_at") or f.get("source") in rules.OWNER_SOURCES
                reason = "" if vouched else self._outranked(f.get("source") or "", kept[-1])
                if reason:
                    p = self._set_aside(f, multi, reason, now)
                    held[p["id"]] = p
                    self._repoint(f, kept[-1])
                    self._void(f, now, "held")
                    continue
                self._close(kept[-1], f["valid_from"], now, f["id"])
            kept.append(f)
        return list(held.values())

    def _repoint(self, old: dict, new: dict) -> None:
        for g in self._facts:
            if g.get("superseded_by") == old["id"] and g is not new:
                g["superseded_by"] = new["id"]

    def invalidate(self, subject: str, predicate: str, obj: str, at: Optional[float] = None,
                   ingested_at: Optional[float] = None) -> bool:
        """Explicitly retract a currently-valid fact (close it, keep history).

        ``at`` is the valid-time end; ``ingested_at`` is the transaction time of the
        retraction (default: ``at``)."""
        at = time.time() if at is None else float(at)
        tx = at if ingested_at is None else float(ingested_at)
        with self._lock:
            want = self._triple(subject, predicate, obj)
            for f in self._facts:
                if f["valid_to"] is None and self._triple(f["subject"], f["predicate"], f["object"]) == want:
                    f["valid_to"] = at
                    f["invalidated_at"] = at
                    f["invalidated_tx"] = tx
                    self._save()
                    return True
        return False

    def rows_of(self, subject: str, predicate: str, obj: str) -> list[dict]:
        """Every row that makes this statement, ended and retracted ones too (H425)."""
        with self._lock:
            triple = self._triple(subject, predicate, obj)
            return [dict(f) for f in self._facts if self._triple(f["subject"], f["predicate"], f["object"]) == triple]

    def erase(self, fact_ids: list[int]) -> None:
        """Take these rows out for good, history included (H425). A fact that one of them had ended
        stays ended: that it stopped being true is still known."""
        gone = set(fact_ids)
        if not gone:
            return
        with self._all_or_nothing():
            self._facts = [f for f in self._facts if f["id"] not in gone]
            for f in self._facts:
                for link in ("superseded_by", "restores", "corrects"):
                    if f.get(link) in gone:
                        f[link] = None

    def kept_from(self, source: str, name: str) -> int:
        """How many facts true now or later that name *name* a deletion by *source* leaves alone."""
        now = time.time()
        with self._lock:
            return sum(self._names(f, self._entity(name)) and self._live(f)
                       and (f["valid_to"] is None or f["valid_to"] > now) and bool(self._outranked(source, f))
                       for f in self._facts)

    def _names(self, row: dict, entity: str) -> bool:
        return entity in (self._entity(row["subject"]), self._entity(row["object"]))

    def retract_entity(self, name: str, at: Optional[float] = None,
                       ingested_at: Optional[float] = None, source: str = "owner") -> int:
        """``end_entity``, and how many facts it closed."""
        return len(self.end_entity(name, at, ingested_at, source))

    def end_entity(self, name: str, at: Optional[float] = None,
                   ingested_at: Optional[float] = None, source: str = "owner") -> list[dict]:
        """Close every still-believed fact naming *name* as subject or object.

        Backs "delete memory" in the explorer: the graph entity is gone, so the
        timeline must stop asserting its facts from now on. History before *at* is
        kept (``believed_as_of`` an earlier time still returns them). Returns the
        facts closed. Asked by anyone but the owner (*source*), it ends only what
        that source could have replaced, and every held change goes on waiting."""
        at = time.time() if at is None else float(at)
        tx = at if ingested_at is None else float(ingested_at)
        closed = []
        with self._lock:
            ends, entity = self._tx_ends(self._facts), self._entity(name)
            by_owner = source in rules.OWNER_SOURCES
            waiting = [p for p in self._proposals if by_owner and p["status"] == "pending" and self._names(p, entity)]
            for p in waiting:          # a held change about it would bring it back
                self._proposals.remove(p)
            for f in self._facts:
                if not self._names(f, entity) or (not by_owner and self._outranked(source, f)):
                    continue
                # A fact the owner said will end is replaced on record, and still true until then.
                still = f.get("retracted_at") is None and f["valid_to"] is not None and f["valid_to"] > at
                if ends[f["id"]] is None or still:
                    if f["valid_to"] is None or still:
                        f["valid_to"] = at
                    f.pop("superseded_by", None)
                    f["invalidated_at"] = at
                    f["invalidated_tx"] = tx
                    closed.append(dict(f))
            if closed or waiting:
                self._save()
        return closed

    # ── read ───────────────────────────────────────────────────────────────

    @staticmethod
    def _valid_at(f: dict, at: float) -> bool:
        return f["valid_from"] <= at and (f["valid_to"] is None or at < f["valid_to"])

    def as_of(self, at: Optional[float] = None, subject: str = "", predicate: str = "") -> list[dict]:
        """Valid-time recall: facts true in the world at time *at*."""
        at = time.time() if at is None else float(at)
        with self._lock:
            return [dict(f) for f in self._facts
                    if f.get("retracted_at") is None and self._valid_at(f, at)
                    and self._asked(f, subject, predicate)]

    def _asked(self, f: dict, subject: str, predicate: str) -> bool:
        return ((not subject or self._entity(f["subject"]) == self._entity(subject))
                and (not predicate or rules.predicate_key(f["predicate"]) == rules.predicate_key(predicate)))

    def known_as_of(self, at: float, subject: str = "", predicate: str = "") -> list[dict]:
        """Transaction-time recall: what we had ingested by time *at*, without what the
        owner had retracted by then."""
        at = float(at)
        with self._lock:
            return [dict(f) for f in self._facts
                    if f["ingested_at"] <= at
                    and (f.get("retracted_at") is None or f["retracted_at"] > at)
                    and self._asked(f, subject, predicate)]

    @staticmethod
    def _tx_ends(facts: list[dict]) -> dict:
        """fact id -> transaction time the store stopped believing it (None = still).

        Rows written by this version carry ``invalidated_tx``. Older rows only have
        the valid-time ``invalidated_at``; for those the end is when the superseding
        fact (same subject/predicate, opening where this one closed) was ingested,
        falling back to ``invalidated_at``."""
        ends: dict = {}
        by_start: Optional[dict] = None
        for f in facts:
            tx = f.get("invalidated_tx")
            if tx is not None:
                ends[f["id"]] = tx
                continue
            if f.get("invalidated_at") is None and f.get("valid_to") is None:
                ends[f["id"]] = None
                continue
            if by_start is None:
                by_start = {}
                for g in facts:
                    key = (g["subject"], g["predicate"], g["valid_from"])
                    by_start.setdefault(key, []).append(g)
            end = None
            for g in by_start.get((f["subject"], f["predicate"], f.get("valid_to")), ()):
                if g["id"] > f["id"] and g["object"] != f["object"]:
                    end = g["ingested_at"] if end is None else min(end, g["ingested_at"])
            if end is None:
                end = f.get("invalidated_at") if f.get("invalidated_at") is not None else f.get("valid_to")
            ends[f["id"]] = end
        return ends

    def believed_as_of(self, at: float, subject: str = "", predicate: str = "") -> list[dict]:
        """Transaction-time recall: what the store BELIEVED at time *at*.

        A fact ingested by *at* and neither superseded nor retracted by *at*, shown as
        the store held it then (later closes are not visible). Unlike
        ``known_as_of`` this never returns a fact the store had already dropped."""
        at = float(at)
        with self._lock:
            facts = [dict(f) for f in self._facts if self._asked(f, subject, predicate)]
            every = list(self._facts)
        ends = self._tx_ends(every)
        out = []
        for f in facts:
            if f["ingested_at"] > at:
                continue
            end = ends[f["id"]]
            if end is not None and end <= at:
                continue
            row = f
            for internal in ("invalidated_tx", "superseded_by", "retracted_at", "retracted_reason", "retracted_seq"):
                row.pop(internal, None)
            for tx, start in row.pop("started", ()):
                if tx > at:                                   # an earlier start learned later
                    row["valid_from"] = start
                    break
            if end is not None:  # closed later than *at*: not yet visible then
                row["valid_to"] = None
                row["invalidated_at"] = None
            out.append(row)
        return out

    def first_seen(self) -> dict:
        """name -> earliest ingestion time of any fact naming it (subject or object)."""
        with self._lock:
            facts = list(self._facts)
        seen: dict = {}
        for f in facts:
            for n in (f["subject"], f["object"]):
                # A row written before the route validated its names (a list or a dict
                # object) must not take the whole map down: it names no entity.
                if not isinstance(n, str):
                    continue
                if n not in seen or f["ingested_at"] < seen[n]:
                    seen[n] = f["ingested_at"]
        return seen

    def bounds(self) -> dict:
        """The timeline's extent, for sizing the scrubber."""
        with self._lock:
            facts = list(self._facts)
        if not facts:
            return {"count": 0, "first_ingested": None, "last_ingested": None,
                    "first_valid": None, "last_change": None}
        ends = [e for e in self._tx_ends(facts).values() if e is not None]
        ingested = [f["ingested_at"] for f in facts]
        return {"count": len(facts), "first_ingested": min(ingested),
                "last_ingested": max(ingested),
                "first_valid": min(f["valid_from"] for f in facts),
                "last_change": max(ingested + ends)}

    def current(self, subject: str = "", predicate: str = "") -> list[dict]:
        """Facts valid right now (open valid_to, not invalidated)."""
        return self.as_of(time.time(), subject, predicate)

    def slot_state(self, subject: str, predicate: str) -> list:
        """What is on file for (subject, predicate), as a value to compare later."""
        with self._lock:
            return [[f["id"], f["object"], f["valid_from"], f["valid_to"]] for f in self._slot(subject, predicate)]

    def holds_several(self, subject: str, predicate: str) -> bool:
        with self._lock:
            return self._holds_several(predicate, self._slot(subject, predicate))

    def knows(self, subject: str, predicate: str, obj: str) -> bool:
        """Whether the timeline says so now, under any spelling or merged name."""
        now = time.time()
        with self._lock:
            return any(self._entity(f["object"]) == self._entity(obj) and self._covers(f, now)
                       for f in self._slot(subject, predicate))

    def would_replace(self, subject: str, predicate: str, obj: str) -> list[dict]:
        """The facts that stating this from now on would close."""
        now = time.time()
        with self._lock:
            slot = self._slot(subject, predicate)
            covering = [f for f in slot if self._covers(f, now)]
            if self._holds_several(predicate, slot) or any(
                    self._entity(f["object"]) == self._entity(obj) for f in covering):
                return []
            return [dict(f) for f in covering]

    def answered_or_waiting(self, subject: str, predicate: str, obj: str) -> bool:
        """Whether this statement already waits here for the owner, or the owner declined it."""
        with self._lock:
            want = self._triple(subject, predicate, obj)
            return any(p["status"] in ("pending", "declined")
                       and self._triple(p["subject"], p["predicate"], p["object"]) == want for p in self._proposals)

    def ended_with(self, name: str) -> list:
        """The facts and waiting statements the owner's :meth:`end_entity` of *name* would end."""
        now = time.time()
        with self._lock:
            ends, entity = self._tx_ends(self._facts), self._entity(name)
            facts = [[f["id"], f["object"], f["valid_to"]] for f in self._facts if self._names(f, entity)
                     and (ends[f["id"]] is None or (f.get("retracted_at") is None and f["valid_to"] is not None
                                                    and f["valid_to"] > now))]
            return facts + [["waiting", p["id"]] for p in self._proposals
                            if p["status"] == "pending" and self._names(p, entity)]

    def history(self, subject: str, predicate: str = "") -> list[dict]:
        """All versions (incl. invalidated) for a subject, oldest first."""
        with self._lock:
            out = [dict(f) for f in self._facts if self._asked(f, subject, predicate)]
        out.sort(key=lambda f: (f["valid_from"], f["id"]))
        return out

    def search_bm25_sync(self, query: str, top_k: int = 10) -> list[dict]:
        """The lexical leg of fused recall (``HybridRetriever``): facts true now that share
        a word with *query*, by BM25 and trust. A fact the owner distrusts is left out, and
        one that is not the owner's own word is marked untrusted."""
        facts = [f for f in self.current()
                 if rules.trust_of(f) >= rules.RECALL_FLOOR
                 and not str(f["subject"]).startswith("ambient:")]     # opaque ids, their own recall
        hits = []
        for f, score in rules.rank(query, facts, top_k):
            meta = {"type": "fact", "created_at": f["ingested_at"], "source": f.get("source") or "unknown",
                    "trust": rules.trust_of(f)}
            if not rules.is_own_word(f):
                meta = taint.mark(meta, source=f"external:{f.get('source') or 'unknown'}")
            hits.append({"id": f"fact:{f['id']}", "text": rules.sentence(f), "score": round(score, 4),
                         "metadata": meta})
        return hits

    def clear(self) -> None:
        self.clear_memory()
        with self._lock:
            self._save()

    def clear_memory(self) -> None:
        """Drop everything held here, in memory only: the forget that calls this backs the file up
        first and then erases it (``data_purge``). Left as it was, the running hub went on recalling
        what was forgotten, and its next fact wrote all of it back."""
        with self._lock:
            self._facts, self._aliases, self._proposals, self._seq = [], {}, [], 0

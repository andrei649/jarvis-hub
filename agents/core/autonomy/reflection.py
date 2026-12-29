"""Daily Reflection & Graph Consolidation (H5.15).

Nightly loop: review today's conversations, extract highlights + lessons via
LLM, and promote them as entities/relations into Neo4j.

Design:
- Idempotent per calendar day (skips if already ran today).
- LLM prompt returns clean JSON; falls back gracefully on parse failure.
- Injectible memory + llm_call → fully offline-testable.
- H443: the hub's reflection (``require_clean``) is held to the post-turn review's rule.
  It writes on its own only what it read from a conversation the review's ledger holds
  clean (watched from its first turn, no untrusted turn since) while the owner's
  ``memory.write_approval`` is off (H424). Otherwise its lessons, names and relations wait
  for the owner as one memory proposal in that durable ledger, with one approval card, and
  reach the core ring and the shared graph only once approved. A bare reflector built with
  no ledger writes as before.
"""
import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Optional

from agents.core import owner_clock
from agents.core.persistence import JsonStore

logger = logging.getLogger("jarvis.reflection")

_REFLECTION_PROMPT = """\
You are Jarvis's memory consolidator. Review today's conversation turns and \
extract structured knowledge.

Conversations:
{context}

Respond with ONLY valid JSON (no markdown fences, no explanation):
{{
  "entities": [
    {{"name": "...", "type": "person|project|place|concept|event", \
"properties": {{"key": "value"}}}}
  ],
  "relations": [
    {{"source": "EntityA", "relation": "WORKS_ON|KNOWS|USES|LOCATED_AT|MANAGES", \
"target": "EntityB"}}
  ],
  "lessons": ["one-sentence lesson or key decision made today"]
}}
Extract only clearly mentioned facts. Omit speculation."""

#: H443 — what a held lesson's proposal and card name as their origin, and why it waits.
HELD_ORIGIN = "daily_reflection"
HELD_REASON = "untrusted_content"


class _Gathered(str):
    """H443 — the conversation text a reflection reads, with the conversation it was cut
    from (``session_id``) and the turns it read (``turns``): what decides whether what the
    reflection finds may be written without the owner (:meth:`DailyReflector._hold_reason`)."""

    session_id: str = ""
    turns: Optional[list] = None


def _resolve(source: Any) -> Any:
    """A value, or what a provider callable returns (None when it fails)."""
    if callable(source):
        try:
            return source()
        except Exception:
            logger.debug("reflection: a provider failed", exc_info=True)
            return None
    return source


def _undated(line: str) -> str:
    """A core-ring lesson without the day :meth:`DailyReflector._core_fact` puts in front."""
    return re.sub(r"^\d{4}-\d{2}-\d{2}: ", "", line)


def _count(extracted: Any, key: str) -> int:
    items = extracted.get(key) if isinstance(extracted, dict) else None
    return len(items) if isinstance(items, list) else 0


class ReflectionRunStore(JsonStore):
    """Durable daily-reflection run ledger.

    The store records the public result for each calendar day so restart cycles
    do not accidentally re-run the same nightly reflection.
    """

    def __init__(self, path: str | Path | None = None) -> None:
        super().__init__(path)

    def _serialize(self):
        return {"runs": self._runs}

    def _deserialize(self, raw) -> None:
        runs = raw.get("runs", {}) if isinstance(raw, dict) else {}
        self._runs = runs if isinstance(runs, dict) else {}

    def get(self, day: date | str) -> Optional[dict]:
        key = day.isoformat() if isinstance(day, date) else str(day)
        with self._lock:
            result = self._runs.get(key)
            return dict(result) if isinstance(result, dict) else None

    def record(self, day: date | str, result: dict) -> dict:
        key = day.isoformat() if isinstance(day, date) else str(day)
        item = dict(result or {})
        item.setdefault("date", key)
        with self._lock:
            self._runs[key] = item
            self._save()
        return dict(item)

    def latest(self) -> Optional[dict]:
        with self._lock:
            if not self._runs:
                return None
            key = sorted(self._runs)[-1]
            result = self._runs.get(key)
            return dict(result) if isinstance(result, dict) else None


class DailyReflector:
    """Nightly consolidator: extract knowledge from conversations → Neo4j graph."""

    def __init__(
        self,
        memory,
        llm_call,
        *,
        run_store: ReflectionRunStore | None = None,
        living_memory: Any | Callable[[], Any] | None = None,
        core_enabled: Callable[[], bool] | None = None,
        audit: Any = None,
        memory_proposals: Any = None,
        approvals: Any = None,
        require_clean: bool = False,
        write_approval: Callable[[], bool] | None = None,
    ):
        self._memory = memory      # MemoryManager
        self._llm_call = llm_call  # async (prompt: str) -> str
        self._run_store = run_store
        self._living_memory = living_memory
        #: H422 — the owner's memory switch (``memory_tool.switched_on``): off, a lesson is
        #: still encoded into the tiers but never put in the curated core ring.
        self._core_enabled = core_enabled
        #: H422 — the intent log (or a callable returning it) that records a lesson the core
        #: ring refused (``memory.write_refused``); None records nothing, the log line stays.
        self._audit = audit
        #: H443 — the review's ledger (``MemoryProposalStore``, or a callable returning it):
        #: its clean list decides what this reflection may write on its own, and it holds
        #: what it may not. The approval queue (or a callable) the held lessons' card waits in.
        self._memory_proposals = memory_proposals
        self._approvals = approvals
        #: H443 — the hub's reflection writes on its own only from a conversation the ledger
        #: holds clean (no ledger: none is). A bare reflector (False) writes as before.
        self._require_clean = bool(require_clean)
        #: H424 — whether ``memory.write_approval`` is on (blocking; read off the event
        #: loop after the model answered). One that cannot be read is on.
        self._write_approval = write_approval
        self._last_run: Optional[date] = None
        self._last_result: Optional[dict] = None
        self._restore_latest_run()

    @property
    def last_run(self) -> Optional[date]:
        return self._last_run

    async def run(self, enabled: bool = True, *, force: bool = False) -> dict:
        """Full nightly reflection cycle.  Idempotent per calendar day."""
        if not enabled:
            return {"skipped": True, "reason": "disabled"}
        today = owner_clock.at().date()
        if not force and self._last_run == today:
            return {"skipped": True, "reason": "already_ran_today"}
        if not force:
            stored = self._stored_result(today)
            if stored is not None:
                self._last_run = today
                self._last_result = stored
                return {"skipped": True, "reason": "already_ran_today"}

        context = await self._gather_context()
        if not context:
            self._last_run = today
            result = {"skipped": True, "reason": "no_conversations"}
            self._last_result = self._record_run(today, result)
            return result

        extracted = await self._reflect(context)
        # H443: asked after the model answered, so a conversation that left the clean list
        # meanwhile is held too.
        held = self._hold_reason(context) or await asyncio.to_thread(self._approval_reason)
        if held is None:
            promoted = await self._consolidate(extracted, today)
            # H423: a core-ring put waits for the ring file's lock, so the handoff runs in a
            # worker thread and never stalls the event loop.
            living_promoted = await asyncio.to_thread(self._consolidate_living_memory, extracted, today)
        else:
            # Nothing this conversation taught goes to the shared graph or the core ring on
            # its own: lessons, names and relations wait for the owner.
            promoted = {"entities": 0, "relations": 0}
            living_promoted = await asyncio.to_thread(
                self._hold_findings, extracted, today, str(getattr(context, "session_id", "") or ""), held)

        self._last_run = today
        self._last_result = {
            "date": today.isoformat(),
            "context_chars": len(context),
            "entities_extracted": len(extracted.get("entities", [])),
            "relations_extracted": len(extracted.get("relations", [])),
            # H443: a held lesson's text is the owner's to read in the ledger; the run's
            # record (kept on disk, read with a user token) carries its count only.
            "lessons": extracted.get("lessons", []) if held is None else [],
            "promoted": promoted,
            "living_memory": living_promoted,
        }
        if held is not None:
            self._last_result["held"] = {"reason": held, "lessons": _count(extracted, "lessons"),
                                         "entities": _count(extracted, "entities"),
                                         "relations": _count(extracted, "relations")}
        self._last_result = self._record_run(today, self._last_result)
        logger.info(
            "Reflection done: %(e)s entities, %(r)s relations promoted",
            {"e": promoted["entities"], "r": promoted["relations"]},
        )
        return self._last_result

    async def _gather_context(self) -> str:
        session_id = self._memory.conversation.current_session_id
        if not session_id:
            return ""
        # Shared promoted facts have no owner-only recall scope. Foreign-derived
        # sessions stay out until that separate storage contract exists.
        from agents.core.foreign_history import status
        manager = getattr(self._memory, "_checkpoint_mgr", None)
        if manager is not None and status(manager, session_id).tainted:
            return ""
        # H435: what only a guest or a visitor said is not the owner's to learn from.
        from agents.core.session_access import strangers_only
        if manager is not None and await asyncio.to_thread(strangers_only, manager, session_id):
            return ""
        turns = await self._memory.get_history(session_id, last_n=60)
        if not turns:
            return ""
        # H586: an image reading (a committed image turn) is untrusted input; a session
        # holding one is never promoted to durable memory, like a foreign import.
        if any(t.get("media") for t in turns):
            return ""
        lines = [
            f"{t.get('role', '?')}: {t.get('content', '')[:300]}"
            for t in turns
        ]
        gathered = _Gathered("\n".join(lines))
        gathered.session_id = str(session_id)
        gathered.turns = list(turns)
        return gathered

    async def _reflect(self, context: str) -> dict:
        prompt = _REFLECTION_PROMPT.format(context=context[:4000])
        try:
            raw = await self._llm_call(prompt)
            start, end = raw.find("{"), raw.rfind("}") + 1
            if 0 <= start < end:
                return json.loads(raw[start:end])
        except Exception as e:
            logger.warning("Reflection LLM error: %s", e)
        return {"entities": [], "relations": [], "lessons": []}

    async def _consolidate(self, extracted: dict, today: date) -> dict:
        meta = {"source": "daily_reflection", "date": today.isoformat()}
        entity_ok = relation_ok = 0

        for ent in extracted.get("entities", []):
            name = str(ent.get("name", "")).strip()
            if not name:
                continue
            try:
                props = {**ent.get("properties", {}), **meta}
                if await self._memory.add_fact(
                    name=name,
                    entity_type=ent.get("type", "concept"),
                    properties=props,
                ):
                    entity_ok += 1
            except Exception as e:
                logger.warning("Entity promote error (%s): %s", name, e)

        for rel in extracted.get("relations", []):
            src = str(rel.get("source", "")).strip()
            tgt = str(rel.get("target", "")).strip()
            relation = str(rel.get("relation", "RELATED_TO")).strip()
            if not (src and tgt and relation):
                continue
            try:
                if await self._memory.add_fact(
                    name=src,
                    source=src,
                    relation=relation,
                    target=tgt,
                    properties=meta,
                ):
                    relation_ok += 1
            except Exception as e:
                logger.warning("Relation promote error (%s→%s): %s", src, tgt, e)

        return {"entities": entity_ok, "relations": relation_ok}

    def _consolidate_living_memory(self, extracted: dict, today: date) -> dict:
        living = self._resolve_living_memory()
        if living is None:
            return {"available": False, "encoded": 0, "core": 0}
        encoded = core = 0
        refused: list = []
        day = today.isoformat()
        lessons = extracted.get("lessons", [])
        if not isinstance(lessons, list):
            lessons = []
        core_on = self._core_on()

        try:
            from ..cognition.memory import neuromodulators
            nm = neuromodulators(reward=0.8, surprise=1.0, novelty=0.6)
            for idx, item in enumerate(lessons):
                lesson = str(item or "").strip()
                if not lesson:
                    continue
                digest = hashlib.sha256(lesson.encode("utf-8", errors="ignore")).hexdigest()
                mem_id = f"reflection:{day}:lesson:{idx}:{digest[:12]}"
                result = living.encode(
                    mem_id,
                    {
                        "kind": "daily_reflection_lesson",
                        "date": day,
                        "source": "daily_reflection",
                        "lesson_sha256": digest,
                        "chars": len(lesson),
                    },
                    surprise=1.0,
                    nm=nm,
                )
                if result.get("encoded"):
                    encoded += 1
                core_memory = getattr(living, "core", None)
                if core_on and core_memory is not None and hasattr(core_memory, "put"):
                    core += self._put_core(core_memory, self._core_fact(day, lesson), refused)
        except Exception:
            logger.debug("LivingMemory reflection handoff skipped", exc_info=True)
        result = {"available": True, "encoded": encoded, "core": core}
        if refused:
            # H422: lessons the core ring refused (full, or past a limit); nothing rotated.
            result["core_not_kept"] = len(refused)
            result["core_usage"] = refused[-1].usage
        if not core_on:
            result["core_switched_off"] = True
        return result

    @staticmethod
    def _core_fact(day: str, lesson: str) -> str:
        """The core-ring line for *lesson*: dated, and cut so the whole line stays within
        the memory tool's per-fact cap (``MAX_FACT_CHARS``), which the ring holds every
        writer to (H422). The full lesson is encoded into the tiers either way."""
        from ..memory_tool import MAX_FACT_CHARS

        prefix = f"{day}: "
        return prefix + lesson[:max(0, MAX_FACT_CHARS - len(prefix))]

    def _core_on(self) -> bool:
        """H422 — the owner's memory switch; one that cannot be read reads off, so an
        owner's ``off`` is never lost to an error."""
        core_enabled = getattr(self, "_core_enabled", None)
        if core_enabled is None:
            return True
        try:
            return core_enabled() is True
        except Exception:
            logger.warning("reflection: the owner's memory switch could not be read; no lesson "
                           "goes to core memory", exc_info=True)
            return False

    def _put_core(self, core_memory, fact: str, refused: "list | None" = None) -> int:
        """1 when the lesson changed the core ring, else 0. H423: a ring held by another
        writer (CoreMemoryLocked) or hand-edited past reading back (CoreMemoryDrift) refuses
        this one lesson with a warning; the remaining lessons are still encoded. H422: so
        does a full ring (CoreMemoryOverBudget: past its character budget or its cap, as
        Hermes's store refuses every writer); no curated fact rotates out to make room. The
        refusal is logged with the ring's usage and limit, recorded in the intent log
        (``memory.write_refused``) and appended to *refused*."""
        from ..cognition.memory import CoreMemoryDrift, CoreMemoryLocked, CoreMemoryOverBudget
        from ..memory_tool import note_ring_refusal

        try:
            return int(core_memory.put(fact) is True)
        except CoreMemoryOverBudget as exc:
            note_ring_refusal(self._audit_log(), "daily_reflection", exc)
            if refused is not None:
                refused.append(exc)
            return 0
        except (CoreMemoryLocked, CoreMemoryDrift) as exc:
            logger.warning("reflection lesson not kept in core memory: %s", exc)
            return 0

    def _audit_log(self):
        """The intent log this reflection records refusals in (None: none)."""
        audit = getattr(self, "_audit", None)
        if audit is not None and not callable(getattr(audit, "record", None)) and callable(audit):
            try:
                audit = audit()
            except Exception:
                logger.debug("reflection: the intent log could not be resolved", exc_info=True)
                return None
        return audit

    def _hold_reason(self, context: Any) -> Optional[str]:
        """H443 — why what this reflection found may not be written on its own, or None.

        The hub's reflection (``require_clean``) writes on its own only what it read from a
        conversation the review's ledger holds clean: on its clean list, every turn it read
        dated at or after the admission (``MemoryProposalStore.session_clean``, the test
        the post-turn review applies). Anything else is :data:`HELD_REASON`: the
        conversation read untrusted content, a channel or a guest spoke in it, it was not
        watched from its first turn, the reflection cannot name it, or there is no ledger.
        A bare reflector (no ``require_clean``) writes as before."""
        if not getattr(self, "_require_clean", False):
            return None
        session_id = getattr(context, "session_id", None)
        turns = getattr(context, "turns", None)
        store = _resolve(getattr(self, "_memory_proposals", None))
        if store is None or not isinstance(session_id, str) or not session_id or not isinstance(turns, list):
            return HELD_REASON
        try:
            return None if store.session_clean(session_id, turns) is True else HELD_REASON
        except Exception:
            logger.warning("reflection: whether the conversation is clean could not be read; its lessons wait "
                           "for the owner", exc_info=True)
            return HELD_REASON

    def _approval_reason(self) -> Optional[str]:
        """H424 — ``write_approval`` while the owner's gate is on, else None. Blocking."""
        gate = getattr(self, "_write_approval", None)
        if gate is None:
            return None
        try:
            return "write_approval" if gate() is not False else None
        except Exception:
            logger.warning("reflection: memory.write_approval could not be read; what it found is held",
                           exc_info=True)
            return "write_approval"

    def _hold_findings(self, extracted: dict, today: date, session_id: str, why: str) -> dict:
        """H443 — the lessons, names and relations of a conversation that is not proven
        clean wait for the owner instead of going to the core ring and the graph: one memory
        proposal in the review's durable ledger, or as many as they need (the lessons as the
        dated core-ring lines they would have been), an approval card bound to each (counts
        only), applied by the
        ledger's one gate (``MemoryProposalStore.settle``) once the owner approves, and
        nothing encoded into the tiers meanwhile. Checked first as a write is (for a lesson
        the owner's memory switch, the injection scan, a line the ring already holds or that
        already waits), so the owner is not asked about a write that would be refused; nor
        about what they rejected before. A lesson is compared without its date. No
        ledger, no queue to wait in, or a proposal that cannot be saved: nothing is kept
        (``not_kept``). Blocking (the ring's read, the ledger's and the queue's saves): run
        it off the event loop."""
        from ..learning.held_writes import graph_rows
        from ..security.quarantine import detect_injection

        living = self._resolve_living_memory()
        result = {"available": living is not None, "encoded": 0, "core": 0, "held": 0}
        lessons = extracted.get("lessons", []) if isinstance(extracted, dict) else []
        core_memory = getattr(living, "core", None)
        if living is not None and not self._core_on():
            result["core_switched_off"] = True
            lessons = []
        elif core_memory is None or not hasattr(core_memory, "put"):
            lessons = []
        store = _resolve(getattr(self, "_memory_proposals", None))
        try:
            kept = {_undated(fact) for fact in core_memory.list()} if lessons else set()
        except Exception:
            kept = set()
        try:
            waiting = store.pending_texts() | store.rejected_texts() if store is not None else set()
        except Exception:
            waiting = set()
        kept |= {_undated(text) for target, text in waiting if target == "memory"}
        day = today.isoformat()
        operations: list[dict] = []
        blocked = 0
        for item in lessons if isinstance(lessons, list) else []:
            lesson = str(item or "").strip()
            if not lesson:
                continue
            text = " ".join(self._core_fact(day, lesson).split())
            try:
                flagged = bool(detect_injection(text))
            except Exception:
                flagged = True
            if flagged:
                blocked += 1
                continue
            if _undated(text) in kept:
                continue                  # already kept, already waiting, or refused
            kept.add(_undated(text))
            operations.append({"target": "memory", "text": text})
        for op in graph_rows(extracted):
            if detect_injection(op["text"]):
                blocked += 1
            elif (op["target"], op["text"]) not in waiting and op not in operations:
                operations.append(op)
        if blocked:
            result["blocked"] = blocked
            logger.warning("reflection: %d finding(s) flagged as a prompt injection were neither written nor held",
                           blocked)
        if not operations:
            return result
        queue = _resolve(getattr(self, "_approvals", None))
        records, lost = [], len(operations)
        if store is not None and queue is not None:
            records, lost = store.propose_all(operations, queue, origin=HELD_ORIGIN, session_id=session_id,
                                              reason=why, tainted=why == HELD_REASON)
        if lost:
            # No ledger or no queue to wait in, the waiting list is full, or it could not
            # be saved: these findings are not kept, and never written without the owner.
            result["not_kept"] = lost
            logger.warning("reflection: %d finding(s) need the owner's approval and could not be held; "
                           "they were not kept", lost)
        if records:
            result["held"] = sum(len(record["operations"]) for record in records)
            result["proposal_id"] = records[0]["id"]
            result["proposal_ids"] = [record["id"] for record in records]
            logger.info("reflection: %d finding(s) wait for the owner's approval (%s)", result["held"],
                        ", ".join(result["proposal_ids"]))
        return result

    def _resolve_living_memory(self):
        source = self._living_memory
        if callable(source):
            try:
                return source()
            except Exception:
                logger.debug("LivingMemory provider failed during reflection", exc_info=True)
                return None
        return source

    def _stored_result(self, today: date) -> Optional[dict]:
        if self._run_store is None:
            return None
        try:
            return self._run_store.get(today)
        except Exception:
            logger.debug("Reflection run store read skipped", exc_info=True)
            return None

    def _record_run(self, today: date, result: dict) -> dict:
        if self._run_store is None:
            return result
        try:
            return self._run_store.record(today, result)
        except Exception:
            logger.debug("Reflection run store write skipped", exc_info=True)
            return result

    def _restore_latest_run(self) -> None:
        if self._run_store is None:
            return
        try:
            latest = self._run_store.latest()
        except Exception:
            logger.debug("Reflection run store restore skipped", exc_info=True)
            return
        if not latest:
            return
        raw_date = str(latest.get("date", "") or "")
        try:
            self._last_run = date.fromisoformat(raw_date)
        except ValueError:
            self._last_run = None
        self._last_result = latest

    def forget(self) -> None:
        """The owner forgets everything: the lessons of the last run. That it ran today stays."""
        self._last_result = None

    def status(self) -> dict:
        return {
            "enabled": True,
            "last_run": self._last_run.isoformat() if self._last_run else None,
            "last_result": self._last_result,
        }

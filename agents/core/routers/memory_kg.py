"""Memory + Knowledge-Graph endpoints — extracted from web.py (CLN-3).

Covers the long-term memory and knowledge-graph surface across two address
spaces:

* `/api/memory/*` — sleep-time consolidation (H14.3), fused recall / search
  (H5.14), the named-entity store (H8.1b), the LLM-callable search_memory tool
  (H8.3b), decay-based forgetting (H14.4), the memory-eval corpus + harness
  (H14.2), remember/recall, the machine-facing tool-spec/search-tool, the core rings
  the model writes and their undo (H314), and the curated memory's status (`GET
  /api/memory`), reset (`POST /api/memory/reset`, admin) and owner switch (`POST
  /api/memory/switch`, admin) (H422).
* `/api/kg/*` — the knowledge-graph editor (H12.3), bi-temporal facts (H14.1),
  the owner's verdicts on them (H447: feedback, retraction, held changes, entity merge)
  and incremental triple ingest (H12.6).

Excludes the data-space surface (`/api/memory/profile`,
`/api/memory/spaces...`), which lives in `routers/data_spaces.py`, and the
non-`/api`-prefixed `/memory/stats`, which stays in web.py.

Orchestrator-only: every handler reads its subsystem off the live orchestrator
(`orch.memory` / `orch.entities` / `orch.decay` / `orch.bitemporal` /
`orch.kg_updater` / `orch.consolidation`) via `get_orch()`, with no web-module
globals. The `_kg()` and `_structured_recall()` helpers were used only by this
domain and are moved here verbatim (they now resolve the orchestrator through
`get_orch()` instead of the web module global).
"""

import asyncio
import contextlib
import hashlib
import json
import logging
import math
import sqlite3
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, Request, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool

from agents.core.action_origin import bind_action_origin, current_action_origin, reset_action_origin
from agents.core.automation_contracts import ContractTemplate, contract_denial, predicate
from agents.core.autonomy.decision_reasons import Responder, responder_scope
from agents.core.memory.consolidation import (
    ADD, DELETE, UPDATE, ListStore, existing_from_hits, validate_plan,
)
from agents.core.routers._deps import admin_guard, owner_web_principal, presented_capability, user_guard
from agents.core.routers._component import require_component
from agents.core.security import quarantine, taint
from agents.core.security.rag_guard import REDACTION, provenance_from_hit
from agents.core.security.recall_taint import mark_turn_recall_tainted

from agents.core.security.store_seal import MASK, MaskedEdit, named_as_shown, restore_edit
from agents.core.web_helpers import error_json, shown_json
from agents.core.app_state import get_orch
from agents.core.validation import coerce_kg_rel_type, is_safe_kg_label, is_safe_kg_rel_type


router = APIRouter(tags=["memory"])
logger = logging.getLogger("jarvis.memory_kg")

KG_WRITE_CONTRACT_KIND = "kg.write"
_KG_WRITE_OPS = frozenset({
    "add_entity",
    "delete_entity",
    "add_relation",
    "delete_relation",
    "add_fact",
    "ingest",
    # H447: the owner's verdicts on a fact, a held change and an entity's names.
    "fact_feedback",
    "retract_fact",
    "decide_fact",
    "merge_entity",
    # H046: a learned entry of the timeline created, changed or deleted through
    # routers/dashboard.py.
    "add_learning",
    "edit_learning",
    "delete_learning",
})


def _kg_write_contract_template() -> ContractTemplate:
    """Contract form of the external KG-write admissibility gate."""

    def kg_write_kind(view, now):
        return view.get("kind") == KG_WRITE_CONTRACT_KIND

    def known_operation(view, now):
        return view.get("op") in _KG_WRITE_OPS

    return ContractTemplate(kind=KG_WRITE_CONTRACT_KIND, constraints=(
        predicate("kg_write_kind", kg_write_kind, reason="invalid_kind"),
        predicate("known_kg_operation", known_operation, reason="unknown_operation"),
    ), requires_approval=False, description="Admissibility for external knowledge-graph writes.")


KG_WRITE_CONTRACT = _kg_write_contract_template()


def _kg_contract_denial(payload: dict) -> str | None:
    """Return a stable contract denial for an external KG write, or None."""
    contract_payload = {"kind": KG_WRITE_CONTRACT_KIND, **(payload or {})}
    try:
        decision = KG_WRITE_CONTRACT.evaluate(contract_payload, now=time.time())
    except Exception:
        logger.warning("KG write contract evaluation failed", exc_info=True)
        return "contract_error"
    return contract_denial(decision)


def _kg_kernel_denial(orch, payload: dict, token_id: Optional[str] = None, scope: str = "global"):
    """ORIZONT-24 K1 wave-3/4b (kg.write): mediate an *externally-driven* KG write through
    the Action Kernel (default-off). Returns a deny-reason (caller → HTTP 403) or ``None``
    (allow). **DENY only** — GRANT/QUEUE allow through (an unknown ``kg.write`` kind
    classifies top-tier → policy QUEUE; we honor only a hard DENY: a halted kill-switch,
    a missing capability token, or a *presented* token that lacks ``kg:write``).

    **Boundary (the whole point of this slice):** only the externally-driven ``/api/kg/*``
    HTTP handlers call this, and (H046) the timeline's learned-entry edit and delete
    (``/api/dashboard/today/entries/{entry_id}``, routers/dashboard.py). The high-frequency *internal* ingestion path — incremental
    ``IncrementalKGUpdater.ingest`` from ``orchestrator._record_interactions``, ``seed_graph``,
    reflection promotion — writes ``graph.add_entity``/``add_relation`` DIRECTLY and
    never traverses these handlers, so it pays no per-write kernel cost and a halt never
    freezes per-turn memory. (``POST /api/memory/remember`` is a vector-store write, and
    ``/consolidate`` returns a plan with no mutation, and ``/decay/forget`` is an ACT-R decay
    op — none are KG writes, so they are intentionally out of this ``kg.write`` slice.)

    Payload carries keys/ids only (audit-PII hygiene — never property values).

    wave-4b: a token is now MANDATORY (``kernel.TOKEN_MANDATORY_KINDS``). Every route that
    calls this already sits behind ``user_guard`` — the caller is already proven — so when
    nothing was *presented* via ``x-capability-token`` we mint a short-lived, single-
    capability operator token ourselves rather than presenting an empty one, letting the
    kernel's real capability nucleus run. ``make_action_kernel`` is imported lazily so the
    router stays import-cheap and the matrix exerciser can substitute a spy.
    """
    from agents.core.kernel import kernel_enabled
    if not kernel_enabled():
        return None
    from agents.core.kernel.binding import make_action_kernel
    kernel = make_action_kernel(orch)
    if kernel is None:
        return None
    from agents.core.kernel import Action, Capability, Verdict
    from agents.core.kernel.capabilities import issue_operator_capability
    if not token_id:
        token_id = issue_operator_capability(getattr(orch, "capabilities", None), "kg:write")
    decision = kernel(
        Action(kind="kg.write", agent="external", title=f"kg write {payload.get('op', '')}",
               payload=payload, scope=scope, origin="external"),
        capability=Capability(token_id=token_id or "", name="kg:write"))
    return decision.reason if decision.verdict is Verdict.DENY else None


# ── SEC-B5 / CDX-7: the HTTP recall routes as a designed ingress ──────────────

@contextlib.asynccontextmanager
async def _recall_scope():
    """SEC-B5: bind-on-entry / reset-on-exit around an HTTP recall handler.

    The three recall routes (``/api/memory/search``, ``/api/memory/recall``,
    ``/api/memory/search-tool``) raise the turn's ``action_origin`` to
    ``recall:untrusted`` when they hand back untrusted or injection-flagged
    memory. They have no turn of their own; until now the mark was bounded only
    *incidentally* by asyncio's per-Task context copy (BACKLOG SEC-B5). This
    scopes it by design: the pre-request origin is snapshotted on entry and
    restored on exit — of the **whole handler**, in a ``finally``.

    Polarity, stated because a narrower reset was reviewed and withdrawn as
    fail-open: the reset runs only after the response is fully built, so nothing
    a handler does after the recall (today: nothing; tomorrow: an act) ever sees a
    scrubbed origin. Within the scope the mark is in force and is *reported* in
    the response (``tainted`` / ``action_origin``), so the escalation the kernel
    would apply is inspectable rather than silent. A direct (non-Task) caller —
    a test, an in-process consumer — no longer leaks the mark into its context.
    """
    token = bind_action_origin(current_action_origin())
    try:
        yield
    finally:
        reset_action_origin(token)


def _redact_payload_text(payload: dict) -> dict:
    """Return a copy of a fused-hit payload with every text-bearing field redacted."""
    out = dict(payload or {})
    for k in ("text", "name"):
        if out.get(k):
            out[k] = REDACTION
    for bucket in ("metadata", "properties"):
        md = out.get(bucket)
        if isinstance(md, dict) and md.get("text"):
            md = dict(md)
            md["text"] = REDACTION
            out[bucket] = md
    return out


def _guard_hit(hit) -> dict:
    """CDX-7 on the HTTP recall path: one fused hit → one scanned, provenance-tagged row.

    ``rag_guard.wrap_memory`` fences memory for a *prompt*; these routes answer
    JSON to the HUD, so the same three moves are applied to the row instead of a
    block: the injection scanner runs over the snippet and a flagged hit is
    **redacted** (score and provenance kept, text replaced, ``injection_flagged``
    set), the honest ``source`` provenance rides along, and ``tainted`` says
    whether the hit came from an untrusted source or was flagged. Never raises.
    """
    try:
        snippet = provenance_from_hit(hit)
        payload = getattr(hit, "payload", None)
        if payload is None and isinstance(hit, dict):
            payload = hit.get("payload", {})
        payload = dict(payload or {})
        md = payload.get("metadata") or payload.get("properties") or {}
        flags = quarantine.detect_injection(snippet.text) if snippet.text else []
        untrusted = taint.is_untrusted_source(snippet.source) or taint.is_tainted(md)
        row = {
            "id": getattr(hit, "id", None) if not isinstance(hit, dict) else hit.get("id"),
            "score": round(float(getattr(hit, "score", 0.0) if not isinstance(hit, dict)
                                 else hit.get("score", 0.0) or 0.0), 4),
            "sources": list(getattr(hit, "sources", None) or
                            (hit.get("sources") if isinstance(hit, dict) else None) or []),
            "source": snippet.source,
            "payload": _redact_payload_text(payload) if flags else payload,
            "tainted": bool(flags) or untrusted,
        }
        if flags:
            row["injection_flagged"] = True
            row["flags"] = flags
        return row
    except Exception:
        logger.warning("recall hit guard failed; row dropped", exc_info=True)
        return {"id": None, "score": 0.0, "sources": [], "source": "memory",
                "payload": {}, "tainted": True, "dropped": True}


def _guard_store_row(row: dict) -> dict:
    """CDX-7 for ``/api/memory/recall`` rows (``MemoryStore``: key/value/category).

    These are the user's own stored facts, so the source is trusted by default;
    only an injection-flagged value taints (and is redacted)."""
    out = dict(row or {})
    value = out.get("value")
    flags = quarantine.detect_injection(value) if isinstance(value, str) and value else []
    out["tainted"] = bool(flags)
    if flags:
        out["value"] = REDACTION
        out["injection_flagged"] = True
        out["flags"] = flags
    return out


def _mark_if_tainted(rows) -> bool:
    """Raise the scoped origin when any guarded row is tainted; return the verdict."""
    tainted = any(bool(r.get("tainted")) for r in rows if isinstance(r, dict))
    if tainted:
        mark_turn_recall_tainted()
    return tainted


# ── H14.3 Sleep-time memory consolidation ─────────────────────────────────────

@router.post("/api/memory/consolidate", dependencies=[Depends(user_guard)])
async def memory_consolidate(req: Request):
    """Plan Mem0-style consolidation ops (ADD/UPDATE/DELETE/NOOP) for candidates
    against existing memories. Returns a reversible plan (no mutation)."""
    _, eng, err = require_component("consolidation", "consolidation not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    candidates = (body or {}).get("candidates") or []
    if not candidates:
        return JSONResponse({"error": "candidates required"}, status_code=400)
    # plan() is O(candidates x existing) similarity over caller-supplied text —
    # keep that CPU off the event loop.
    existing = (body or {}).get("existing") or []

    def _plan():
        p = eng.plan(candidates, existing)
        return p, eng.summarize(p)

    plan, summary = await _kg_call(_plan)
    return shown_json({"plan": plan, "summary": summary})


async def _fused_recall(memory, q: str, top_k: int):
    """Embed *q* (when the manager can) and run fused recall; the vector arm
    degrades to keyword/graph-only when embedding fails or is absent."""
    from agents.core.session_access import reader_search

    embedding = await memory.embed(q) if q and hasattr(memory, "embed") else None
    return await reader_search(lambda k: memory.hybrid_search(embedding=embedding, keyword=q or None, top_k=k),
                               getattr(get_orch(), "checkpoints", None), top_k)


async def _for_reader(hits: list) -> list:
    """H435: a recalled message is a copy of a conversation, so it has the same readers."""
    from agents.core.session_access import reader_hits

    return await asyncio.to_thread(reader_hits, getattr(get_orch(), "checkpoints", None), hits)


@router.get("/api/memory/consolidate/preview", dependencies=[Depends(user_guard)])
async def memory_consolidate_preview(q: str = "", top_k: int = Query(20, ge=1, le=50)):
    """DRA-27: the ``existing`` memories a consolidation plan should run against.

    Answers the design question that kept ``/api/memory/consolidate`` unwired:
    where ``existing`` comes from. It is fused recall over the live store, adapted
    to the planner's ``{id, key, text}`` shape (``existing_from_hits``), scanned
    like every other recall (CDX-7) and taint-scoped like one (SEC-B5).
    ``available:false`` with a ``reason`` when there is no memory manager — an
    empty list under a green chip would be the degenerate planner in disguise.
    """
    orch = get_orch()
    memory = getattr(orch, "memory", None) if orch else None
    if memory is None or not hasattr(memory, "hybrid_search"):
        return shown_json({"available": False, "reason": "memory_unavailable",
                             "existing": [], "total": 0, "query": q, "tainted": False})
    kept = _kept_store(memory)
    async with _recall_scope():
        try:
            if kept and not q.strip():
                rows = await asyncio.to_thread(memory.vectors.recent, top_k)
                hits = await _for_reader([{"id": r["id"], "sources": ["vector"], "payload": r} for r in rows])
            else:
                hits = await _fused_recall(memory, q, top_k)
        except Exception as e:
            return error_json(e, 200, "memory recall failed", extra={
                "available": True, "existing": [], "total": 0, "query": q, "tainted": False})
        guarded = [_guard_hit(h) for h in hits]
        tainted = _mark_if_tainted(guarded)
        existing = []
        for row, hit in zip(guarded, hits, strict=False):
            if row.get("dropped"):
                continue
            adapted = existing_from_hits([hit])
            if not adapted:
                continue
            entry = adapted[0]
            if kept and entry["persistable"]:
                entry["vector_revision"] = row.get("payload", {}).get("vector_revision")
            if row.get("injection_flagged"):
                entry["text"] = REDACTION
                entry["injection_flagged"] = True
            entry["tainted"] = bool(row.get("tainted"))
            existing.append(entry)
        return shown_json({"available": True, "existing": existing, "total": len(existing),
                             "vector_backend": kept,
                             "query": q, "tainted": tainted,
                             "action_origin": current_action_origin()})


def _kept_store(memory) -> str | None:
    """The store that keeps search memory after a restart, when there is one (H605)."""
    from agents.core.memory.provider_check import KEPT

    backend = getattr(memory, "vector_backend", None)
    return backend if backend in KEPT else None


async def _vector_remove(memory, record_id: str) -> bool:
    """Remove one vector record under the manager's store lock (off-loop: Qdrant is httpx).

    The store lock, not the conversation lock (H428): a slow Qdrant remove must not
    stall every session's turn, and removes stay serialised with vector writes.
    """
    vectors = getattr(memory, "vectors", None)
    if vectors is None or not hasattr(vectors, "remove"):
        return False
    lock = getattr(memory, "_store_lock", None) or getattr(memory, "_lock", None)
    if isinstance(lock, asyncio.Lock):
        async with lock:
            await asyncio.to_thread(vectors.remove, record_id)
    else:
        await asyncio.to_thread(vectors.remove, record_id)
    return True


def _recall_forget(orch) -> None:
    """A memory was deleted: cached recall results (warm context, a late handoff) must not
    bring it back (H428)."""
    invalidate = getattr(orch, "_recall_purged", None)
    if callable(invalidate):
        invalidate()


async def _persist_consolidation(memory, plan: list[dict], existing: list[dict], *,
                                 on_removed=None) -> dict:
    """Write an applied plan back to the live vector store, honestly.

    ADD → ``remember``, read back. A store that keeps memory changes the record only as it
    was reviewed (``change_vector``); in temporary memory UPDATE → remove + ``remember``
    under the same id (a plain re-add would leave the stale vector behind) and DELETE →
    remove. Rows the preview marked non-persistable (graph-only) are *skipped with a
    reason*, as is an ADD the manager could not embed or the store did not keep — never
    counted as persisted.
    """
    persisted = {ADD: 0, UPDATE: 0, DELETE: 0}
    skipped: list[dict] = []
    by_id = {str(e.get("id")): e for e in existing if isinstance(e, dict) and e.get("id")}
    if memory is None or not hasattr(memory, "remember"):
        return {"persisted": persisted, "skipped": [{"reason": "memory_unavailable"}],
                "persistence": "memory_unavailable"}
    for idx, op in enumerate(plan):
        kind = op.get("op")
        target = str(op.get("target_id") or "")
        meta = {"key": op.get("key"), "source": "consolidation"}
        try:
            if kind == ADD:
                rid = await memory.remember(op.get("text", ""), metadata=meta)
                if rid is None:
                    skipped.append({"index": idx, "op": kind, "reason": "no_embedding"})
                elif _kept_store(memory) and not await memory.remembered_matches(rid, op.get("text", ""), meta):
                    skipped.append({"index": idx, "op": kind, "reason": "store_error"})
                else:
                    persisted[ADD] += 1
            elif kind in (UPDATE, DELETE):
                if not by_id.get(target, {}).get("persistable", False):
                    skipped.append({"index": idx, "op": kind, "reason": "not_vector_backed"})
                    continue
                if _kept_store(memory):
                    text = op["text"] if kind == UPDATE else None
                    reason = None
                    try:
                        reason = await memory.change_vector(
                            target, by_id[target].get("vector_revision"), text)
                    finally:
                        if reason is None and on_removed is not None:
                            on_removed()
                    if reason:
                        skipped.append({"index": idx, "op": kind, "reason": reason})
                    else:
                        persisted[kind] += 1
                    continue
                removed = None  # unknown until the call returns: a cancelled call may still remove
                try:
                    removed = await _vector_remove(memory, target)
                finally:
                    if removed is not False and on_removed is not None:
                        on_removed()  # H428: the old text must not come back from a cached recall
                if not removed:
                    skipped.append({"index": idx, "op": kind, "reason": "no_vector_store"})
                    continue
                if kind == DELETE:
                    persisted[DELETE] += 1
                    continue
                rid = await memory.remember(op.get("text", ""), record_id=target, metadata=meta)
                if rid is None:
                    skipped.append({"index": idx, "op": kind, "reason": "no_embedding"})
                else:
                    persisted[UPDATE] += 1
        except Exception as exc:
            from agents.core.memory.providers import DeletedLater

            logger.warning("consolidation persist op %s failed", idx, exc_info=True)
            later = isinstance(exc, DeletedLater)       # no search finds it any more, and the service owes the deletion
            if later and on_removed is not None:
                on_removed()
            skipped.append({"index": idx, "op": kind, "reason": "deleted_later" if later else "store_error"})
    return {"persisted": persisted, "skipped": skipped, "persistence": "vector_store"}


@router.post("/api/memory/consolidate/apply", dependencies=[Depends(user_guard)])
async def memory_consolidate_apply(req: Request):
    """DRA-27: apply (or dry-run) a consolidation plan. Body ``{plan, existing, dry_run?}``.

    Refuses a degenerate call with **422** and a machine-readable ``reason``:
    ``existing: []`` (a plan against nothing), a missing/empty plan, an unknown
    op, an UPDATE/DELETE whose target is not in ``existing``, an ADD/UPDATE with
    no text. The plan is applied to a ``ListStore`` snapshot of ``existing`` (the
    merged result comes back for inspection) and, unless ``dry_run``, written to
    the live vector store with a per-op ``persisted`` / ``skipped`` report. While
    ``memory.write_approval`` is on, a plan that is not a dry run is held for the owner
    instead (HTTP 202 and a proposal id, H488).
    """
    orch, eng, err = require_component("consolidation", "consolidation not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    body = body if isinstance(body, dict) else {}
    plan = body.get("plan")
    existing = body.get("existing")
    dry_run = bool(body.get("dry_run", False))
    reasons = validate_plan(plan, existing)
    if reasons:
        return JSONResponse({"error": "plan not admissible", "reason": reasons[0],
                             "reasons": reasons}, status_code=422)
    if not dry_run:
        if _kept_store(getattr(orch, "memory", None)):
            from agents.core import safe_mode

            await admin_guard(req)
            if safe_mode.enabled():
                return shown_json({"error": "safe mode"}, 409)
        elif any(isinstance(row, dict) and row.get("vector_revision") for row in existing):
            return shown_json({"error": "memory destination changed"}, 409)
        from agents.core.learning.direct_memory import hold_consolidation

        held = await hold_consolidation(orch, plan, existing)
        if held is not None:
            return shown_json(held[1], status_code=held[0])
    store = ListStore(existing)
    report = await _kg_call(eng.apply_report, plan, store, dry_run=dry_run)
    out = {"ok": not report["errors"], "dry_run": dry_run, "counts": report["counts"],
           "errors": report["errors"], "memories": store.memories}
    if dry_run:
        out.update({"persisted": {ADD: 0, UPDATE: 0, DELETE: 0}, "skipped": [],
                    "persistence": "dry_run"})
    else:
        # A removed vector, even one whose re-embedding then failed, drops the cached
        # recall results (H428); a plan whose rows were all skipped removes nothing.
        out.update(await _persist_consolidation(getattr(orch, "memory", None), plan, existing,
                                                on_removed=lambda: _recall_forget(orch)))
    return shown_json(out)


@router.get("/api/memory/search", dependencies=[Depends(user_guard)])
async def memory_search(q: str = "", top_k: int = 10):
    """Fused recall via RRF: vector similarity + knowledge-graph (H5.14 Task 4).

    CDX-7: every hit is scanned and a flagged one redacted; SEC-B5: an untrusted
    or flagged hit raises the scoped ``action_origin`` and the response says so.
    """
    orch = get_orch()
    top_k = max(1, min(top_k, 50))
    if not orch or not orch.memory:
        return shown_json({"results": [], "query": q, "total": 0, "tainted": False})
    async with _recall_scope():
        try:
            hits = await _fused_recall(orch.memory, q, top_k)
        except Exception as e:
            return error_json(e, 200, "memory search failed",
                              extra={"results": [], "query": q, "total": 0, "tainted": False})
        results = [_guard_hit(h) for h in hits]
        tainted = _mark_if_tainted(results)
        return shown_json({
            "results": results,
            "query": q,
            "total": len(results),
            "tainted": tainted,
            "redacted": sum(1 for r in results if r.get("injection_flagged")),
            "action_origin": current_action_origin(),
        })


@router.get("/api/memory/entities", dependencies=[Depends(user_guard)])
async def memory_entities(q: str = "", type: str = "", limit: int = Query(50, ge=1, le=200)):
    """H8.1b — search/list the named-entity store (+ stats)."""
    orch = get_orch()
    if not orch or not getattr(orch, "entities", None):
        return shown_json({"entities": [], "stats": {}, "error": "entity store not available"})
    return shown_json({
        "entities": orch.entities.search(q, type, limit),
        "stats": orch.entities.stats(),
    })


# ── H8.3b Agentic RAG tool (LLM-callable search_memory over structured stores) ─

def _structured_recall(query: str, top_k: int = 5) -> list:
    """Offline recall over the structured memory stores (entities + KG)."""
    hits: list[dict] = []
    orch = get_orch()
    if not orch:
        return hits
    q = (query or "").strip()
    ents = getattr(orch, "entities", None)
    if ents is not None:
        for e in ents.search(q, limit=top_k):
            hits.append({"source": "entity", "text": e["name"], "type": e.get("type", ""),
                         "score": e.get("mentions", 0)})
    g = getattr(getattr(orch, "memory", None), "graph", None)
    if g is not None:
        try:
            for node in g.search(q)[:top_k]:
                hits.append({"source": "graph", "text": node.get("name", ""),
                             "type": node.get("type", ""), "score": 1})
        except Exception:
            # best-effort recall: a graph-search failure must not break the response
            logger.debug("the memory map could not be searched", exc_info=True)
    return hits[:top_k]


@router.get("/api/memory/tool-spec")
async def memory_tool_spec():
    """H8.3b — the search_memory function-calling spec the model can invoke."""
    from agents.core.memory.rag_tool import TOOL_SPEC
    return shown_json(TOOL_SPEC)


@router.post("/api/memory/search-tool", dependencies=[Depends(user_guard)])
async def memory_search_tool(req: Request):
    """H8.3b — a single search_memory tool call. Body: {query, top_k?}."""
    from agents.core.memory.rag_tool import MemorySearchTool
    try:
        body = await req.json()
    except Exception:
        body = {}
    query = (body or {}).get("query", "")
    if not query:
        return JSONResponse({"error": "query required"}, status_code=400)
    try:
        top_k = int(body.get("top_k", 5))
    except (TypeError, ValueError):
        top_k = 5
    tool = MemorySearchTool(_structured_recall)
    # SEC-B5: the tool marks the origin itself when a hit is tainted; the scope
    # bounds that mark to this handler by design (see _recall_scope).
    async with _recall_scope():
        # _structured_recall hits the graph (a blocking neo4j call on the neo4j
        # backend) — run the whole sync tool call in a worker thread. The mark is
        # raised inside the worker; to_thread copies the context *into* the worker,
        # so it would not reach this handler — re-derive it here from the hits.
        result = await _kg_call(tool.search, query, top_k)
        hits = result.get("hits") or []
        tainted = any(_hit_is_tainted(h) for h in hits)
        if tainted:
            mark_turn_recall_tainted()
        result["tainted"] = tainted
        result["action_origin"] = current_action_origin()
        return shown_json(result)


def _hit_is_tainted(hit) -> bool:
    """The search-tool's own taint verdict for one flat hit (``rag_tool._hit_tainted``)."""
    from agents.core.memory.rag_tool import _hit_tainted
    return _hit_tainted(hit)


# ── H14.4 Decay-based forgetting (ACT-R activation + dependency-aware delete) ──

@router.get("/api/memory/decay/ranking", dependencies=[Depends(user_guard)])
async def memory_decay_ranking(limit: int = Query(100, ge=1, le=1000)):
    """Memory items ranked by ACT-R activation (recency + frequency)."""
    orch = get_orch()
    d = getattr(orch, "decay", None) if orch else None
    if d is None:
        return shown_json({"ranking": []})
    # ranking() scores the items under the store lock — off-loop.
    return shown_json({"ranking": await _kg_call(d.ranking, limit=limit)})


@router.get("/api/memory/decay/candidates", dependencies=[Depends(user_guard)])
async def memory_decay_candidates(threshold: float = 0.0):
    """Items whose activation has decayed below *threshold* (forget candidates)."""
    orch = get_orch()
    d = getattr(orch, "decay", None) if orch else None
    if d is None:
        return shown_json({"candidates": []})
    # forget_candidates() ranks up to 10k items under the store lock — off-loop.
    candidates = await _kg_call(d.forget_candidates, threshold)
    return shown_json({"threshold": threshold, "candidates": candidates})


@router.post("/api/memory/decay/forget", dependencies=[Depends(admin_guard)])
async def memory_decay_forget(req: Request):
    """Review with {id, preview: true}, then send {id, confirm: true, review}.

    Confirmation queues a separate owner decision (HTTP 202). Only an approved
    request can remove the listed tracking records, the matching living memory tiers,
    situations with their timeline facts and a turn's copies in search memory (H425).
    Saved facts, conversations, external stores and backups are separate.
    """
    from agents.core.memory import removal
    from agents.core.memory.decay import ReviewChanged

    orch, _, err = require_component("decay", "decay memory not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = None
    if not isinstance(body, dict) or not isinstance(body.get("id"), str) or not body["id"].strip():
        return shown_json({"error": "id required"}, 400)
    review = body.get("review")
    if set(body) == {"id", "preview"} and body["preview"] is True:
        review = None
    elif (set(body) != {"id", "confirm", "review"} or body["confirm"] is not True
          or not isinstance(review, str) or len(review) != 64 or not review.isascii()):
        return shown_json({"error": "Review the affected items before confirming removal."}, 400)
    try:
        status, result = await removal.request(orch, body["id"], review)
    except ReviewChanged:
        return shown_json({"error": "Memory changed. Reload and review the current items."}, 409)
    except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error):
        return shown_json({"error": "Memory unavailable. Reload before retrying."}, 503)
    return shown_json(result, status)


# ── H12.3 Knowledge-graph editor (query / edit / delete entities + relations) ─

def _kg():
    """Return the live knowledge graph, or None."""
    orch = get_orch()
    if not orch or not getattr(orch, "memory", None):
        return None
    return getattr(orch.memory, "graph", None)


async def _kg_call(fn, *args, **kwargs):
    """Run a graph call in a worker thread.

    With KNOWLEDGE_GRAPH_BACKEND=neo4j every graph method is a blocking sync
    httpx request (5s probe / 10s query timeouts); inline it froze the whole
    event loop — and with it every other route — for the duration. The default
    in-memory backend is cheap, so the offload is negligible there.
    """
    return await asyncio.to_thread(fn, *args, **kwargs)


def _kg_name(g, name: str) -> str:
    """The entity a screen names, whose name it may have been shown with a mask in it (H495)."""
    return named_as_shown(name, (row.get("name") for row in g.list_entities(5000))) if MASK.search(name) else name


@router.get("/api/kg/entities", dependencies=[Depends(user_guard)])
async def kg_entities(q: str = "", limit: int = Query(100, ge=1, le=500)):
    """List (or search with ?q=) knowledge-graph entities."""
    g = _kg()
    if g is None:
        return shown_json({"entities": [], "error": "graph not available"})
    entities = await _kg_call(g.search, q) if q else await _kg_call(g.list_entities, limit)
    return shown_json({"entities": entities[:limit], "total": len(entities)})


@router.get("/api/kg/entities/{name:path}", dependencies=[Depends(user_guard)])
async def kg_entity(name: str):
    """Get one entity plus its relations."""
    g = _kg()
    if g is None:
        return JSONResponse({"error": "graph not available"}, status_code=503)
    name = await _kg_call(_kg_name, g, name)
    ent = await _kg_call(g.get_entity, name)
    if ent is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    return shown_json({"entity": ent, "relations": await _kg_call(g.get_relations, name)})


_KG_MAP_MAX = 1000
_KG_TIME_MAX = 8.64e12     # the largest |epoch seconds| a JavaScript Date can show
_KG_CLOCK_SLACK_S = 60     # another user's clock may be a little ahead of ours
_KG_FACT_TEXT_MAX = 1000   # subject / predicate / object of a bi-temporal fact


def _listed(g, limit: int):
    """``(entities, why the graph could not be asked)``, both from one worker thread."""
    listed = g.list_entities(limit)
    return listed, (None if listed else g.last_error() if hasattr(g, "last_error") else None)


async def read_kg_map(orch, limit: int) -> dict:
    """The bounded whole-map read behind the knowledge-graph map and the learning graph."""
    g = orch.memory.graph
    listed, error = await _kg_call(_listed, g, limit + 1)
    clipped = len(listed) > limit
    listed = [e for e in listed[:limit] if e.get("name")]
    names = {e["name"] for e in listed}
    rel_cap = min(limit * 4, 4000)
    # Only relations among the listed entities: a global LIMIT on a big graph samples edges
    # whose ends are mostly not on the map, and the map would draw almost none.
    rels = await _kg_call(g.list_relations, rel_cap + 1, names=sorted(names))
    bt = getattr(orch, "bitemporal", None)
    first_seen = await _kg_call(bt.first_seen) if bt is not None else {}
    return {
        "entities": [{"name": e["name"], "type": e.get("type") or "unknown",
                      "first_seen": first_seen.get(e["name"])} for e in listed],
        "relations": [{"source": r["source"], "relation": r["relation"], "target": r["target"]}
                      for r in rels[:rel_cap] if r.get("source") in names and r.get("target") in names],
        "clipped": clipped,
        "relations_clipped": len(rels) > rel_cap,
        "error": error,
    }


@router.get("/api/kg/map", dependencies=[Depends(user_guard)])
async def kg_map(limit: int = 500):
    """H206 — bounded whole-map read of the knowledge graph alone.

    Names, types, relation edges and the time each name first appeared in the
    bi-temporal store. Never property values: the map carries structure, so a map
    code or a screenshot cannot leak what an entity's properties hold.
    """
    if _kg() is None:
        return JSONResponse({"error": "graph not available"}, status_code=503)
    body = await read_kg_map(get_orch(), max(1, min(int(limit), _KG_MAP_MAX)))
    body.pop("error")
    return shown_json(body)


@router.post("/api/kg/entities", dependencies=[Depends(user_guard)])
async def kg_upsert_entity(req: Request):
    """Create or update an entity (upsert). Body: {name, type, properties}."""
    g = _kg()
    if g is None:
        return JSONResponse({"error": "graph not available"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    name = (body or {}).get("name", "")
    if not isinstance(name, str):
        return JSONResponse({"error": "name must be text"}, status_code=400)
    # An edit is addressed by the exact stored name. Stripping it here used to write 'Foo '
    # over a different entity called 'Foo' while the client reported success for 'Foo '.
    if name != name.strip():
        return JSONResponse({"error": "name must not start or end with whitespace"}, status_code=400)
    if not name:
        return JSONResponse({"error": "name required"}, status_code=400)
    name = await _kg_call(_kg_name, g, name)
    entity_type = body.get("type") or "unknown"
    # AUD-12 (F11): the label is interpolated into Cypher — reject a non-identifier
    # type outright rather than let the graph coerce it (strict API contract).
    if not is_safe_kg_label(entity_type):
        return JSONResponse({"error": "invalid entity type"}, status_code=400)
    payload = {"op": "add_entity", "name": name, "type": entity_type}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(get_orch(), payload, presented_capability(req))
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    # H495: an entity is shown with its credentials masked; a mask left in place stands for the same text.
    kept = await _kg_call(g.get_entity, name)
    try:
        properties = restore_edit((kept or {}).get("properties") or {}, body.get("properties") or {})
    except MaskedEdit as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    return await _kg_commit(payload, {"properties": properties})


async def _kg_commit(payload: dict, fields: dict, *, owner: bool = True):
    """H424 / H488 — what every ``/api/kg/*`` write does once it was admitted: wait for the
    owner while ``memory.write_approval`` is on (HTTP 202 and a proposal id, or 503 when
    it cannot be held), otherwise write now. *owner* off: another user asks, and only the
    owner replaces or ends what the owner said (H447)."""
    from agents.core.learning.direct_memory import hold

    orch = get_orch()
    held = await hold(orch, origin="kg_api", op={"target": "graph", "action": payload["op"],
                                                 "text": kg_line(payload, fields), **_kg_fields(payload), **fields},
                      before=lambda: kg_before(orch, payload, fields))
    if held is not None:
        return shown_json(held[1], status_code=held[0])
    status, out = await kg_write(orch, payload, fields, by="owner" if owner else "user")
    return shown_json(out, status_code=status)


def _kg_fields(payload: dict) -> dict:
    # A relation's or a fact's own "target" is not the proposal's destination.
    return {("to" if key == "target" else key): value for key, value in payload.items() if key != "op"}


def kg_line(payload: dict, fields: dict) -> str:
    """The one line an owner reads for a held graph write; the row carries every field."""
    op = payload["op"]
    if op == "add_entity":
        return f"save {payload['name']} ({payload['type']})"
    if op == "delete_entity":
        return f"delete {payload['name']} with its relations and close its timeline facts"
    if op == "add_fact":
        return f"{payload['subject']} {payload['predicate']} {fields['object']}"
    if op == "ingest":
        return fields["content"]
    return f"{'add' if op == 'add_relation' else 'delete'} {payload['source']} {payload['relation']} {payload['target']}"


def _slot_state(orch, subject: str, predicate: str) -> list:
    """What the timeline holds for (subject, predicate): what a new fact there would change."""
    timeline = getattr(orch, "bitemporal", None)
    return timeline.slot_state(subject, predicate) if timeline is not None else []


def kg_before(orch, payload: dict, fields: dict) -> str:
    """A digest of everything a held graph write would change, replace or close, so an
    approval given after any of it changed is refused as stale. Blocking."""
    op, g = payload["op"], getattr(getattr(orch, "memory", None), "graph", None)
    if op in ("add_entity", "delete_entity"):
        state = [g.get_entity(payload["name"])]
        if op == "delete_entity":
            timeline = getattr(orch, "bitemporal", None)
            state += [g.get_relations(payload["name"]),      # and the facts end_entity closes
                      timeline.ended_with(payload["name"]) if timeline is not None else []]
    elif op in ("add_relation", "delete_relation"):
        names = {payload["relation"], coerce_kg_rel_type(payload["relation"])}
        state = sorted(json.dumps(r.get("properties"), sort_keys=True, default=str)
                       for r in g.get_relations(payload["source"], "outgoing")
                       if r.get("target") == payload["target"] and r.get("relation") in names)
    elif op == "add_fact":
        state = _slot_state(orch, payload["subject"], payload["predicate"])
    else:
        from agents.core.memory.fact_rules import is_multi
        from agents.core.memory.incremental import extract_triples

        state = [_slot_state(orch, subject, predicate) for subject, predicate, _ in extract_triples(fields["content"])
                 if not is_multi(predicate)]         # one that takes several values closes none
    return hashlib.sha256(json.dumps(state, sort_keys=True, default=str).encode()).hexdigest()


async def kg_write(orch, payload: dict, fields: dict, *, by: str) -> tuple[int, dict]:
    """One admitted graph write: ``(HTTP status, body)``. The routes call it, and so does
    the owner's approval of a held one (``direct_memory.apply_direct``). *by*: ``owner``,
    ``user`` (somebody else, whose statement may wait in the timeline, H447: 202) or
    ``approved`` (the owner said yes to exactly this)."""
    op, g = payload["op"], getattr(getattr(orch, "memory", None), "graph", None)
    if op == "add_entity":
        name = payload["name"]
        existed = await _kg_call(g.get_entity, name) is not None
        try:
            # An edit REPLACES the property map (a removed property must go); backends that
            # predate replace_entity fall back to their own add_entity.
            write = getattr(g, "replace_entity", None) or g.add_entity
            ok = await _kg_call(write, name, payload["type"], fields["properties"])
        finally:
            if existed:
                # An edit replaces the entity's properties: a fact edited out must not
                # come back from a cached recall result (H428).
                _recall_forget(orch)
        entity, edits = await _kg_call(g.get_entity, name), _graph_edits(orch)
        kept = {}
        if ok and entity is not None and edits is not None:
            kept["durable"] = await _kg_call(edits.record_edit, g, name)
        return 200, {"ok": bool(ok), "entity": entity, **kept}
    if op == "delete_entity":
        return await _kg_remove_entity(orch, g, payload["name"], by)
    if op == "add_relation":
        facts = getattr(orch, "bitemporal", None)
        if facts is not None and by == "user":
            held = await _kg_call(facts.hold_if_retracted, payload["source"], payload["relation"],
                                  payload["target"], "user")
            if held is not None:
                return _held_reply(held)
        ok = await _kg_call(g.add_relation, payload["source"], payload["relation"], payload["target"],
                            fields["properties"])
        return 200, {"ok": bool(ok)}
    if op == "delete_relation":
        deleted = None  # unknown until the call returns: a cancelled call may still delete
        try:
            deleted = await _kg_call(g.delete_relation, payload["source"], payload["relation"], payload["target"])
        finally:
            if deleted is not False:
                _recall_forget(orch)
        return (200, {"ok": True}) if deleted else (404, {"error": "not found"})
    if op == "add_fact":
        # Each holds the store lock across an atomic JSON file rewrite — off-loop.
        bt, said = orch.bitemporal, (payload["subject"], payload["predicate"], fields["object"])
        if by == "user":
            learned = await _kg_call(bt.learn, *said, valid_from=fields["valid_from"], source="user")
            if learned["fact"] is None:
                return _held_reply(learned)
            stated = {"fact": learned["fact"], "closed": learned["closed"]}
        else:
            now = time.time()
            stated = await _kg_call(
                bt.state_fact, *said,
                valid_from=float(now if fields["valid_from"] is None else fields["valid_from"]),
                ingested_at=float(now if fields["ingested_at"] is None else fields["ingested_at"]),
                multi=fields["multi"], source=by)
        await _redraw(orch, [stated["fact"], *stated["closed"]])
        return 200, {"ok": True, **stated}
    # Pasted text can be anybody's words: recalled as untrusted until the owner confirms it.
    updater = orch.kg_updater
    count = await _kg_call(updater.ingest, fields["content"], source="pasted")
    return 200, {"ok": True, "added": count, "triples": updater.last_added, "held": updater.last_held}


def _graph_edits(orch):
    """The owner's own changes to the map, which a restart brings back (H206), or None."""
    return getattr(getattr(orch, "memory", None), "graph_edits", None)


async def _deletion_kept(orch, g, name: str) -> dict:
    """``{"durable": …}``: whether *name* stays deleted after a restart."""
    edits = _graph_edits(orch)
    return {} if edits is None else {"durable": await _kg_call(edits.record_delete, g, name)}


def _lookup(g, name: str):
    """``(is the entity in the graph, why the graph could not be asked)`` — both from the
    same worker thread, because the backend's error flag is per thread."""
    present = g.get_entity(name) is not None
    return present, (None if present else g.last_error() if hasattr(g, "last_error") else None)


@router.delete("/api/kg/entities/{name:path}", dependencies=[Depends(user_guard)])
async def kg_delete_entity(name: str, req: Request = None):
    """Delete an entity and any relations that touch it, and end the facts that name it.

    H447: only the owner ends what the owner said or confirmed. From any other user the
    entity leaves the map, those facts stay (``facts_kept``) and held changes go on waiting."""
    g = _kg()
    if g is None:
        return JSONResponse({"error": "graph not available"}, status_code=503)
    # req is None only for a direct (non-HTTP) call, e.g. a test — the kernel
    # helper mints its own operator token when none is presented (wave-4b).
    # Deny precedes the existence lookup so a halt doesn't leak whether the entity exists.
    token_id = presented_capability(req)
    name = await _kg_call(_kg_name, g, name)
    payload = {"op": "delete_entity", "name": name}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(get_orch(), payload, token_id)
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    return await _kg_commit(payload, {}, owner=req is None or _is_owner(req))


async def _kg_remove_entity(orch, g, name: str, by: str) -> tuple[int, dict]:
    deleted = None  # unknown until the call returns: a cancelled call may still delete
    try:
        deleted = await _kg_call(g.delete_entity, name)
    finally:
        if deleted is not False:
            _recall_forget(orch)
    bt = getattr(orch, "bitemporal", None)
    who = "user" if by == "user" else "owner"
    if not deleted:
        # Nothing left the graph. Either the graph backend failed on an entity that is
        # still there (404, and the timeline is NOT touched: never half-apply), or the
        # entity is not in the graph at all. The second case is the default install after
        # a restart: the in-memory graph is empty while the persisted timeline still
        # names the entity. Closing those facts is then the whole delete.
        present, error = await _kg_call(_lookup, g, name)
        if error:
            # The graph could not be asked (Neo4j down): the entity may well still be there, so
            # closing its timeline facts would half-apply a delete that did not happen.
            return 503, {"error": f"graph backend unavailable: {error}"}
        if bt is None or present:
            return 404, {"error": "not found"}
        ended = await _kg_call(bt.end_entity, name, source=who)
        kept = 0 if who == "owner" else await _kg_call(bt.kept_from, who, name)
        if not ended:
            return (403, {"error": "Only the owner can delete what the owner said or confirmed.",
                          "facts_kept": kept}) if kept else (404, {"error": "not found"})
        await _redraw(orch, ended, draw=False)
        return 200, {"ok": True, "deleted": name, "graph_deleted": False, "facts_retracted": len(ended),
                     "facts_kept": kept, **await _deletion_kept(orch, g, name)}
    # H206: the timeline must stop asserting what was just deleted. The facts
    # naming the entity are closed (history before now is kept) in this same, already
    # authorised handler. Per-turn ingestion may still re-create the entity later.
    ended = await _kg_call(bt.end_entity, name, source=who) if bt is not None else []
    kept = await _kg_call(bt.kept_from, who, name) if bt is not None and who != "owner" else 0
    # H447: the map may hold it under another spelling too, or the name it was merged into.
    await _redraw(orch, ended, draw=False)
    return 200, {"ok": True, "deleted": name, "graph_deleted": True, "facts_retracted": len(ended),
                 "facts_kept": kept, **await _deletion_kept(orch, g, name)}


@router.post("/api/kg/relations", dependencies=[Depends(user_guard)])
async def kg_add_relation(req: Request):
    """Create a relation. Body: {source, relation, target, properties}.

    H447: a relation that says what the owner retracted is drawn only for the owner. From
    anyone else it waits for the owner: 202 with ``proposal``."""
    g = _kg()
    if g is None:
        return JSONResponse({"error": "graph not available"}, status_code=503)
    try:
        body = await req.json()
    except Exception:
        body = {}
    source = (body or {}).get("source", "").strip()
    relation = (body or {}).get("relation", "").strip()
    target = (body or {}).get("target", "").strip()
    if not (source and relation and target):
        return JSONResponse({"error": "source, relation, target required"}, status_code=400)
    # AUD-12 (F11): the relationship type is interpolated into Cypher — reject a
    # non-identifier value outright (strict API contract).
    if not is_safe_kg_rel_type(relation):
        return JSONResponse({"error": "invalid relation type"}, status_code=400)
    source, target = await _kg_call(_kg_name, g, source), await _kg_call(_kg_name, g, target)
    payload = {"op": "add_relation", "source": source, "relation": relation, "target": target}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(get_orch(), payload, presented_capability(req))
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    return await _kg_commit(payload, {"properties": body.get("properties") or {}}, owner=_is_owner(req))


@router.delete("/api/kg/relations", dependencies=[Depends(user_guard)])
async def kg_delete_relation(source: str, relation: str, target: str, req: Request = None):
    """Delete a specific relation (by source/relation/target)."""
    g = _kg()
    if g is None:
        return JSONResponse({"error": "graph not available"}, status_code=503)
    # AUD-12 (F11): the relationship type is interpolated into Cypher (strict
    # API contract — reject rather than coerce a delete).
    if not is_safe_kg_rel_type(relation):
        return JSONResponse({"error": "invalid relation type"}, status_code=400)
    # req is None only for a direct (non-HTTP) call — see kg_delete_entity above.
    # Deny precedes the lookup so a halt doesn't leak whether the relation exists.
    token_id = presented_capability(req)
    source, target = await _kg_call(_kg_name, g, source), await _kg_call(_kg_name, g, target)
    payload = {"op": "delete_relation", "source": source, "relation": relation, "target": target}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(get_orch(), payload, token_id)
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    return await _kg_commit(payload, {})


def _held_reply(held: dict) -> tuple[int, dict]:
    """The answer to a statement that was not filed: it waits, or it could not even do that."""
    if held["outcome"] == "full":
        return 429, {"error": "Too many changes already wait for the owner. This one was not kept.",
                     "outcome": "full"}
    return 202, {"ok": True, "fact": None, "outcome": held["outcome"], "proposal": held["proposal"]}


# ── H14.1 Bi-temporal KG (valid-time + ingested-at; as-of recall) ─────────────

@router.post("/api/kg/facts", dependencies=[Depends(user_guard)])
async def kg_add_fact(req: Request):
    """Add a bi-temporal fact. Body: {subject, predicate, object, valid_from?,
    ingested_at?, multi?}. Single-valued predicates invalidate (not delete) a
    contradicting prior fact (``closed`` lists them), and the map draws what is true now.

    H447: from the owner it is an assertion. From any other user it is a statement: it is
    recalled as untrusted, and one that contradicts what the owner confirmed (or repeats
    what the owner retracted) is held for the owner: 202 with ``proposal``, 429 when too many
    wait. Their ``multi`` is ignored: the timeline knows which relations hold several values.
    They cannot state what has yet to begin (400)."""
    orch, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    for k in ("subject", "predicate", "object"):
        if not (body or {}).get(k):
            return JSONResponse({"error": "subject, predicate, object required"}, status_code=400)
    # H206: the names are text. A list or a dict stored here made every reader that keys on a
    # name (the explorer's map) fail for good; an unbounded one cannot be drawn either.
    for k, cap in (("subject", _KG_FACT_TEXT_MAX), ("predicate", _KG_FACT_TEXT_MAX), ("object", _KG_FACT_TEXT_MAX)):
        v = body[k]
        if not isinstance(v, str) or len(v) > cap:
            return JSONResponse({"error": f"{k} must be text of at most {cap} characters"}, status_code=400)
    # H206: a timestamp the explorer cannot print (and no calendar can hold) would be stored
    # for good and break every view that reads the timeline. Seconds since the epoch, finite,
    # within what JavaScript's Date can show (+-8.64e12 s).
    for k in ("valid_from", "ingested_at"):
        v = body.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))
                              or not math.isfinite(v) or abs(v) > _KG_TIME_MAX):
            return JSONResponse({"error": f"{k} must be a number of seconds within +-8.64e12"}, status_code=400)
    owner, now = _is_owner(req), time.time()
    if not owner and (body.get("valid_from") or 0) > now + _KG_CLOCK_SLACK_S:
        return JSONResponse({"error": "Only the owner can state a fact that begins in the future."}, status_code=400)
    payload = {"op": "add_fact", "subject": body["subject"], "predicate": body["predicate"]}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(orch, payload, presented_capability(req))
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    # Another user's ``multi`` is not theirs to say, nor when the hub learned it: the timeline knows.
    return await _kg_commit(payload, {
        "object": body["object"], "valid_from": body.get("valid_from"),
        "ingested_at": body.get("ingested_at") if owner else None,
        "multi": bool(body.get("multi", False)) if owner else await _kg_call(
            bt.holds_several, body["subject"], body["predicate"])}, owner=owner)


@router.get("/api/kg/facts/as-of", dependencies=[Depends(user_guard)])
async def kg_facts_as_of(at: Optional[float] = None, subject: str = "", predicate: str = "",
                         axis: Optional[str] = None, limit: Optional[int] = None):
    """Bi-temporal recall at time `at` (default now).

    Without `axis` and `limit` this is the original route, unchanged: facts true in
    the world at `at`, unsorted and unbounded (the mobile Memory graph reads it so).
    H206 explorer options: ``axis=valid`` is the same valid-time answer, ``axis=known``
    is what the store BELIEVED at `at` (ingested by then and not yet superseded or
    retracted by then). ``limit`` keeps the newest facts (``clipped`` says so) and a
    response to either option carries ``bounds``, the timeline's extent for the scrubber."""
    if at is not None and (not math.isfinite(at) or abs(at) > _KG_TIME_MAX):
        return JSONResponse({"error": "at must be a number of seconds within +-8.64e12"}, status_code=422)
    explorer = axis is not None or limit is not None
    if axis is not None and axis not in ("valid", "known"):
        return JSONResponse({"error": "axis must be 'valid' or 'known'"}, status_code=422)
    if limit is not None and not 1 <= limit <= _KG_MAP_MAX:
        return JSONResponse({"error": f"limit must be 1..{_KG_MAP_MAX}"}, status_code=422)
    _, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    # Store reads share the writer's threading.Lock — keep the wait off the loop.
    if axis == "known":
        facts = await _kg_call(bt.believed_as_of, time.time() if at is None else at,
                               subject, predicate)
        facts.sort(key=lambda f: (f["ingested_at"], f["id"]))
    else:
        facts = await _kg_call(bt.as_of, at, subject, predicate)
        if explorer:
            facts.sort(key=lambda f: (f["valid_from"], f["id"]))
    if not explorer:
        return shown_json({"at": at, "facts": facts})
    clipped = limit is not None and len(facts) > limit
    return shown_json({"at": at, "axis": axis or "valid", "facts": facts[-limit:] if limit else facts,
                         "clipped": clipped, "bounds": await _kg_call(bt.bounds)})


@router.get("/api/kg/facts/history", dependencies=[Depends(user_guard)])
async def kg_facts_history(subject: str, predicate: str = ""):
    """All versions (incl. invalidated) for a subject, oldest first."""
    _, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    history = await _kg_call(bt.history, subject, predicate)
    return shown_json({"subject": subject, "history": history})


# ── H447 the owner's verdicts: feedback, retraction, held changes, entity merge ─

_RETRACTION_STAYS = ("Chats, saved facts, notes, other stores and backups keep their text. The timeline "
                     "keeps the retracted fact, marked, as what was believed until now.")


def _is_owner(req) -> bool:
    """Whether this request carries the owner's authority, by the same rule as the web chat
    door. Undecidable is not the owner."""
    try:
        from agents import web

        return web._web_principal(req).admin is True
    except Exception:
        return False


def _owner_write(orch, req, op: str, **ids):
    """The mediation every owner write here passes: contract, then kernel. A refusal
    response, or ``None`` to go on. Ids only, never what a fact says."""
    payload = {"op": op, **ids}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(orch, payload, presented_capability(req))
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    return None


def _audit_fact(orch, op: str, **ids) -> bool:
    """Record an owner's change by id. A change that is done is never undone for want of
    its receipt: the answer says whether there is one."""
    import json

    from agents.core.security.types import SecurityEvent, SecurityEventType

    try:
        orch.audit.log(SecurityEvent(
            event_type=SecurityEventType.AUDIT_LOG, timestamp=time.time(), findings=[],
            content_preview=json.dumps({"op": op, **ids}), action_taken=f"memory.{op}"))
        return True
    except Exception:
        logger.warning("%s completed without an audit receipt", op)
        return False


async def _fact_change(fn, *args, **kwargs):
    """Run one owner change off-loop: ``(result, refusal)``."""
    from agents.core.memory.bitemporal import FactChanged

    try:
        result = await _kg_call(fn, *args, **kwargs)
    except FactChanged:
        return None, JSONResponse({"error": "This changed since you reviewed it. Reload and review it again."},
                                  status_code=409)
    except OSError:
        logger.warning("a fact change could not be saved", exc_info=True)
        return None, JSONResponse({"error": "The change could not be saved. Nothing was changed."}, status_code=503)
    if result is None:
        return None, JSONResponse({"error": "not found"}, status_code=404)
    return result, None


async def _redraw(orch, changed: list[dict], draw: bool = True) -> bool:
    """Bring the live map in line with the timeline where *changed* touched it; with *draw*
    off, only take lines down. The timeline is the record: a map that cannot be reached does
    not undo the change, the answer says it is behind."""
    updater = getattr(orch, "kg_updater", None)
    if updater is None:
        return False
    try:
        await _kg_call(updater.sync, changed, draw=draw)
        return True
    except Exception:
        logger.warning("the live map did not take a fact change", exc_info=True)
        return False


class FactFeedbackBody(BaseModel):
    helpful: StrictBool


class FactRetractBody(BaseModel):
    review: str = Field(min_length=64, max_length=64)
    replacement: Optional[str] = Field(default=None, min_length=1, max_length=_KG_FACT_TEXT_MAX)


class FactDecisionBody(BaseModel):
    approve: StrictBool


class EntityMergeBody(BaseModel):
    name: str = Field(max_length=_KG_FACT_TEXT_MAX)
    into: str = Field(max_length=_KG_FACT_TEXT_MAX)
    preview: StrictBool = False
    review: Optional[str] = Field(default=None, min_length=64, max_length=64)


@router.get("/api/kg/facts/proposals", dependencies=[Depends(admin_guard)])
async def kg_fact_proposals(status: Literal["pending", "approved", "declined"] = "pending"):
    """Statements held for the owner, each with the facts approving it would close. ``full``
    names the kinds of source whose new statements are dropped until some are answered."""
    _, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    return shown_json({"proposals": await _kg_call(bt.proposals, status), "full": await _kg_call(bt.full_kinds)})


@router.post("/api/kg/facts/proposals/{proposal_id}/decide", dependencies=[Depends(admin_guard)])
async def kg_decide_fact(proposal_id: int, body: FactDecisionBody, req: Request):
    """Approve or decline one held statement. A declined one is not proposed again."""
    orch, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    refused = _owner_write(orch, req, "decide_fact", proposal_id=proposal_id, approve=body.approve)
    if refused is not None:
        return refused
    try:
        result, refused = await _fact_change(bt.decide, proposal_id, body.approve)
    finally:
        _recall_forget(orch)
    if refused is not None:
        return refused
    drawn = await _redraw(orch, [result["fact"], *result["closed"]]) if result["fact"] else True
    return shown_json({"ok": True, **result, "map_updated": drawn, "audited": _audit_fact(
        orch, "decide_fact", proposal_id=proposal_id, approve=body.approve)})


@router.post("/api/kg/facts/{fact_id}/feedback", dependencies=[Depends(admin_guard)])
async def kg_fact_feedback(fact_id: int, body: FactFeedbackBody, req: Request):
    """The owner says a fact is right or wrong. Its trust moves, and with it its place in
    recall; ``recalled`` is false once it fell below the floor. Nothing is deleted."""
    from agents.core.memory.fact_rules import RECALL_FLOOR, trust_of

    orch, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    refused = _owner_write(orch, req, "fact_feedback", fact_id=fact_id, helpful=body.helpful)
    if refused is not None:
        return refused
    try:
        fact, refused = await _fact_change(bt.feedback, fact_id, body.helpful)
    finally:
        _recall_forget(orch)
    if refused is not None:
        return refused
    return shown_json({"ok": True, "fact": fact, "recalled": trust_of(fact) >= RECALL_FLOOR})


@router.get("/api/kg/facts/{fact_id}/affected", dependencies=[Depends(admin_guard)])
async def kg_fact_affected(fact_id: int):
    """What retracting one fact would change, and the ``review`` code that confirms it."""
    orch, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    result, refused = await _fact_change(bt.review_retraction, fact_id)
    if refused is not None:
        return refused
    fact, on_map, g = result["fact"], None, _kg()
    if g is not None:
        with contextlib.suppress(Exception):      # None: the map could not be asked
            rels = await _kg_call(g.get_relations, fact["subject"], "outgoing")
            on_map = any(r["relation"] == fact["predicate"] and r["target"] == fact["object"] for r in rels)
    return shown_json({"ok": True, **result, "relation_on_map": on_map, "stays": _RETRACTION_STAYS})


@router.post("/api/kg/facts/{fact_id}/retract", dependencies=[Depends(admin_guard)])
async def kg_retract_fact(fact_id: int, body: FactRetractBody, req: Request):
    """The owner says a fact was never true; ``replacement`` says what is true instead.
    ``review`` must be the code of ``GET …/affected``: a fact that changed since is refused.
    The statement goes from every stretch of time it was held for."""
    orch, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    replacement = body.replacement.strip() if body.replacement is not None else None
    if replacement == "":
        return JSONResponse({"error": "replacement must not be blank"}, status_code=400)
    refused = _owner_write(orch, req, "retract_fact", fact_id=fact_id)
    if refused is not None:
        return refused
    try:
        result, refused = await _fact_change(bt.retract, fact_id, body.review, replacement)
    except ValueError:
        return JSONResponse({"error": "That is the fact itself. Write what is true instead."}, status_code=400)
    finally:
        # A cancelled call may still finish in its thread: cached recall goes either way (H428).
        _recall_forget(orch)
    if refused is not None:
        return refused
    heir = result["restored"] or result["corrected"]
    drawn = await _redraw(orch, [result["fact"]])
    return shown_json({"ok": True, **result, "map_updated": drawn, "stays": _RETRACTION_STAYS,
                         "audited": _audit_fact(orch, "retract_fact", fact_id=fact_id,
                                                replaced_by=heir["id"] if heir else None)})


@router.post("/api/kg/entities/merge", dependencies=[Depends(admin_guard)])
async def kg_merge_entities(body: EntityMergeBody, req: Request):
    """The owner says ``name`` and ``into`` are one entity. Facts, map and entity index move
    to ``into``, and later mentions of ``name`` land there.

    ``preview: true`` changes nothing and answers with what a merge would do: ``closed`` stops
    being true, ``held`` waits for the owner, ``restored`` is true again. Its ``review`` code,
    sent with the merge, refuses it (409) when those facts have changed since."""
    orch, bt, err = require_component("bitemporal", "bi-temporal KG not available")
    if err is not None:
        return err
    name, into = body.name.strip(), body.into.strip()
    if not name or not into:
        return JSONResponse({"error": "name and into required"}, status_code=400)
    refused = None if body.preview else _owner_write(orch, req, "merge_entity", name=name, into=into)
    if refused is not None:
        return refused
    name = await _kg_call(bt.resolve, name)          # the spelling the map knows it by
    g, entities = _kg(), getattr(orch, "entities", None)
    on_map, indexed = False, entities is not None and entities.get(name) is not None
    if g is not None:
        with contextlib.suppress(Exception):
            on_map = await _kg_call(g.get_entity, name) is not None
    try:
        if body.preview:
            result, refused = await _fact_change(bt.review_merge, name, into, known=on_map or indexed)
        else:
            result, refused = await _fact_change(bt.merge_entities, name, into, known=on_map or indexed,
                                                 review=body.review)
    except ValueError:
        return JSONResponse({"error": "these are already the same entity"}, status_code=400)
    finally:
        if not body.preview:
            _recall_forget(orch)
    if refused is not None:
        return refused
    true_now = result.pop("true_now")
    if body.preview:
        return shown_json({"ok": True, "preview": True, **result})
    drawn = True
    if on_map:
        try:
            drawn = await _kg_call(g.merge_entity, name, result["into"])
            if drawn and (edits := _graph_edits(orch)) is not None:
                drawn = await _kg_call(edits.record_merge, name)
        except Exception:
            logger.warning("the live map did not take an entity merge", exc_info=True)
            drawn = False
    drawn = await _redraw(orch, result["closed"] + result["held"] + true_now) and drawn
    if indexed:
        await _kg_call(entities.merge, name, result["into"])
    return shown_json({"ok": True, **result, "map_updated": bool(drawn),
                         "audited": _audit_fact(orch, "merge_entity", facts_moved=result["facts_moved"])})


@router.post("/api/kg/ingest", dependencies=[Depends(user_guard)])
async def kg_ingest(req: Request):
    """H12.6 — extract triples from text and write them to the KG immediately."""
    orch, updater, err = require_component("kg_updater", "incremental KG not available")
    if err is not None:
        return err
    try:
        body = await req.json()
    except Exception:
        body = {}
    text = (body or {}).get("text", "")
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    payload = {"op": "ingest", "text_len": len(text)}
    denied = _kg_contract_denial(payload)
    if denied is not None:
        return JSONResponse({"error": f"contract denied: {denied}"}, status_code=403)
    denied = _kg_kernel_denial(orch, payload, presented_capability(req))
    if denied is not None:
        return JSONResponse({"error": f"kernel denied: {denied}"}, status_code=403)
    return await _kg_commit(payload, {"content": text})


@router.get("/api/memory/eval/corpus")
async def memory_eval_corpus():
    """H14.2 — the owned memory-eval corpus (cases across 5 abilities)."""
    from agents.core.memory.eval import DEFAULT_CORPUS, ABILITIES
    return shown_json({
        "abilities": ABILITIES,
        "cases": [c.to_dict() for c in DEFAULT_CORPUS],
    })


@router.post("/api/memory/eval/run", dependencies=[Depends(user_guard)])
async def memory_eval_run(mode: str = "keyword"):
    """H14.2 — run the memory eval harness."""
    from agents.core.memory.eval import run_eval, keyword_answer, run_recall_eval
    mode = (mode or "keyword").strip().lower()
    if mode == "keyword":
        return shown_json(run_eval(keyword_answer))
    if mode == "recall":
        return shown_json(await run_recall_eval())
    return JSONResponse({"error": "mode must be keyword or recall"}, status_code=400)


def _living_memory():
    orch = get_orch()
    cog = getattr(orch, "cognition", None) if orch else None
    if cog is None or not cog.sub_enabled("memory_enabled"):
        return None
    return cog.module("memory")


@router.get("/api/memory/core", dependencies=[Depends(user_guard)])
async def memory_core():
    """H314 — the long-term memory the model writes: both rings, and the newest writes
    that can still be undone (ref, time, targets)."""
    from agents.core.memory_tool import UNDO

    living = _living_memory()
    if living is None:
        return shown_json({"enabled": False, "memory": [], "user": [], "undoable": []})
    from agents.core.memory_tool import MemoryToolError, _read_rings

    # H423 review: reread the rings from their files first (another process's write, a
    # hand edit), off the event loop, so the refs listed are the ones undo accepts. A
    # hand edit that cannot be read back is named, and nothing is undoable over it.
    drift = None
    try:
        await asyncio.to_thread(_read_rings, living)
    except MemoryToolError as exc:
        drift = exc.detail
    memory, user = living.core.list(), living.user_core.list()
    body = {"enabled": True, "memory": memory, "user": user,
            "undoable": [] if drift else UNDO.recent(rings={"memory": memory, "user": user})}
    if drift:
        body["drift"] = drift
    return shown_json(body)


class SavedChatFact(BaseModel):
    entry_id: str
    store: Literal["memory", "user"]
    value: str


class SavedChatFacts(BaseModel):
    entries: list[SavedChatFact]


@router.get("/api/memory/core/facts", dependencies=[Depends(owner_web_principal)],
            response_model=SavedChatFacts)
async def chat_saved_facts(store: Literal["memory", "user"]):
    """The one curated store the owner chose when replacing a saved fact from chat."""
    from agents.core.memory.timeline import ring_fact_id
    from agents.core.memory_tool import TARGETS, MemoryToolError, _read_rings

    living = _memory_module(get_orch())
    if living is None:
        return shown_json({"error": "Curated memory is unavailable."}, status_code=503)

    def entries():
        _read_rings(living, only=store)
        return [{"entry_id": ring_fact_id(store, value), "store": store, "value": value}
                for value in getattr(living, TARGETS[store]).list()]

    try:
        return shown_json({"entries": await asyncio.to_thread(entries)})
    except MemoryToolError as exc:
        return shown_json({"error": "Cannot read the selected saved facts.", "reason": exc.reason},
                            status_code=409)


@router.post("/api/memory/core/undo", dependencies=[Depends(admin_guard)])
async def memory_core_undo(body: dict):
    """H314 — undo one write of the model's memory tool, while nothing has changed since."""
    from agents.core.memory_tool import MemoryToolError, undo

    orch = get_orch()
    try:
        # H423: undo waits for the ring files' cross-process lock; off the event loop.
        result = await asyncio.to_thread(
            undo, str((body or {}).get("ref") or ""), living=_living_memory(),
            audit=getattr(orch, "intent_log", None) if orch else None)
    except MemoryToolError as exc:
        status = 404 if exc.reason == "memory_undo_unknown" else 409
        return shown_json({"ok": False, "reason": exc.reason, "detail": exc.detail}, status_code=status)
    return shown_json(result)


def _memory_module(orch):
    """H422 — the LivingMemory module whatever ``cognition.memory_enabled`` says: its files
    are there with memory switched off too, so the status reports them and the owner may
    erase them."""
    cog = getattr(orch, "cognition", None) if orch else None
    return cog.module("memory") if cog is not None else None


def _memory_view(living) -> dict:
    """The rings reread from their files, then each one's size on disk, the characters it
    holds and its cost in the next prompt block, by target. Blocking file reads: run off
    the event loop."""
    from agents.core.learning.core_block import core_block_usage
    from agents.core.memory_tool import MemoryToolError, _read_rings, store_sizes

    drift = None
    try:
        _read_rings(living)
    except MemoryToolError as exc:
        drift = exc.detail
    sizes, usage = store_sizes(living), core_block_usage(living)
    view = {"stores": {target: {**sizes[target], **usage.get(target, {})} for target in sizes}}
    if drift:
        view["drift"] = drift
    return view


def _memory_tool_offered(orch) -> bool:
    """The model's ``memory`` tool is registered and the tool loop that offers it is on."""
    from agents.core.memory_tool import TOOL_NAME

    getter = getattr(orch, "get_setting", None)
    server = getattr(orch, "tool_rpc", None)
    try:
        loop_on = callable(getter) and getter("llm.tool_loop_enabled", False) is True
        return bool(loop_on and server is not None and server.allows(TOOL_NAME))
    except Exception:
        return False


async def _turn_indexing(orch) -> dict:
    """H424 — whether each turn is indexed for recall by itself: ``on`` (the setting),
    ``held`` (write approval is on, so none is), how many this run withheld for that, and
    how many it left out because they came from outside or answer in a conversation
    that is not clean (``untrusted``, H443)."""
    from agents.core.learning.memory_proposals import write_approval_required

    memory = getattr(orch, "memory", None)
    on = getattr(memory, "embed_turns", False) is True
    return {"on": on, "held": on and await asyncio.to_thread(write_approval_required),
            "withheld": int(getattr(memory, "turn_embeddings_withheld", 0) or 0),
            "untrusted": int(getattr(memory, "turn_embeddings_untrusted", 0) or 0)}


async def _memory_status_body(orch) -> dict:
    """H422 — what ``GET /api/memory`` answers (and ``POST /api/memory/switch`` after it
    writes): the effective state, read from the running hub's settings, and the stores."""
    from agents.core import safe_mode
    from agents.core.learning.core_block import CORE_BLOCK_MAX_CHARS
    from agents.core.memory_tool import switched_on

    backend = getattr(getattr(orch, "memory", None), "vector_backend", None)
    vector_backend = backend if isinstance(backend, str) else None
    try:
        revision, destination = await asyncio.to_thread(orch.memory.vector_review_destination)
        vector_destination = {**destination, "revision": revision}
    except Exception:
        # Curated facts remain available even if the separate recall store is offline.
        vector_destination = None
    asked = getattr(getattr(orch, "memory", None), "vector_problem", None)
    problem = asked() if callable(asked) else None
    problem = problem if isinstance(problem, str) else None
    # H045: what the next start uses. It differs from the store in use while a change waits for it.
    from agents.core.memory.provider_check import next_start

    saved, source = await asyncio.to_thread(next_start)
    saved_choice = {"vector_backend_saved": saved, "vector_backend_source": source}
    living = _memory_module(orch)
    switch = switched_on(getattr(orch, "get_setting", None))
    if living is None:
        return {"available": False, "enabled": False, "switch": switch, "cognition": False,
                "injected": False, "tool": False, "stores": {}, "builtin_files": {},
                "vector_backend": vector_backend, "vector_destination": vector_destination, **saved_choice,
                "turn_indexing": await _turn_indexing(orch),
                "vector_problem": problem}
    cog = getattr(orch, "cognition", None)
    cognition_on = bool(cog.sub_enabled("memory_enabled"))
    enabled = cognition_on and switch
    safe = bool(safe_mode.enabled())
    view = await asyncio.to_thread(_memory_view, living)
    stores = view["stores"]
    body = {
        "available": True, "enabled": enabled, "switch": switch, "cognition": cognition_on,
        "safe_mode": safe, "injected": enabled and not safe,
        "tool": enabled and not safe and _memory_tool_offered(orch),
        "stores": stores,
        "vector_backend": vector_backend,
        "vector_destination": vector_destination,
        **saved_choice,
        "turn_indexing": await _turn_indexing(orch),
        "vector_problem": problem,
        "builtin_files": {target: stores[target]["bytes"] for target in stores},
        "block_max_chars": CORE_BLOCK_MAX_CHARS,
    }
    if "drift" in view:
        body["drift"] = view["drift"]
    return body


@router.get("/api/memory", dependencies=[Depends(user_guard)])
async def memory_status():
    """H422 — the long-term memory's status (Hermes's ``GET /api/memory``): whether the
    curated memory is on (``enabled``: the owner's switch, ``switch``, and cognition
    memory, ``cognition``, as the running hub reads them, a product posture included),
    whether the core block reaches the prompt (``injected``) and the model's memory tool
    can write (``tool``), and per ring (``memory``: the agent's notes, ``user``: the user
    profile) the bytes its file holds, its entries, the characters it holds (``chars``: the
    figure every writer is refused past, ``core_block.stored_chars``) against the section's
    budget, what the next block shows, leaves out and blocks (``rendered_chars``: what the
    section takes in the prompt), and what else a reset erases with it (``copies``:
    hand-edit ``.bak`` files, ``undo_writes``). Reported
    with memory switched off too; ``builtin_files`` is Hermes's bytes-per-store shape."""
    return shown_json(await _memory_status_body(get_orch()))


@router.get("/api/memory/providers", dependencies=[Depends(user_guard)])
async def memory_providers():
    """H431 — the providers of search memory the owner can choose from: what each is, whether it
    keeps texts after a restart, what it needs, its address when it is a service, whether that is
    another computer, whether the owner agreed to it (``agreed``: ``setting``, ``environment`` or empty),
    and what this profile still has there. No text is read and no service asked."""
    from agents.core.memory import providers

    memory = getattr(get_orch(), "memory", None)
    used = getattr(memory, "vector_backend", None)
    return shown_json({"in_use": used, "providers": await asyncio.to_thread(
        providers.listed, used, getattr(memory, "_places", None) or providers.Places(),
        chosen_in_the_environment=getattr(memory, "_chosen_by", "") == "VECTOR_BACKEND")})


class MemoryGoneBody(BaseModel):
    #: The address of the service (``name:port``), or one of the places the list names.
    address: str = Field(min_length=1, max_length=300)


@router.post("/api/memory/provider/gone", dependencies=[Depends(admin_guard)])
async def memory_provider_gone(body: MemoryGoneBody):
    """The owner says a service that search memory was kept in is gone for good. It is forgotten with the
    deletions it owes, so that a later deletion does not wait for it. One that is in use, or that lets this
    profile read it, is not given up (409). Nothing is erased there. Admin-only, recorded in the intent log as ``memory.service_gone``."""
    from agents.core import safe_mode
    from agents.core.memory import providers

    memory = getattr(get_orch(), "memory", None)
    if not callable(getattr(memory, "give_up_service", None)):
        return shown_json({"ok": False, "reason": "memory_unavailable", "error": "the hub is not ready"}, status_code=503)
    if safe_mode.enabled():
        return shown_json({"ok": False, "reason": "safe_mode", "error": "safe mode changes no memory"}, status_code=409)
    try:
        gone = await memory.give_up_service(body.address)
    except providers.NotGone as exc:
        return shown_json({"ok": False, "reason": exc.reason, "error": str(exc)},
                          status_code=404 if exc.reason == "not_found" else 409)
    with contextlib.suppress(Exception):
        get_orch().intent_log.record(actor="owner", action="memory.service_gone", cause="",
                                     why="the owner said that a service with search memory is gone for good",
                                     metadata={"given_up": gone})
    return shown_json({"ok": True, "given_up": gone})


class MemoryMoveBody(BaseModel):
    provider: Literal["sqlite", "qdrant"]
    #: The address (``name:port``) of a service on another computer, repeated by the owner.
    allow: str = Field(default="", max_length=300)


@router.post("/api/memory/provider/move", dependencies=[Depends(admin_guard)])
async def memory_move(body: MemoryMoveBody):
    """H432/H600 — take search memory to another provider while the hub runs: every text is copied,
    both places are asked the same questions, the choice is saved, and the old place is erased.
    A failure before the choice is saved changes nothing. A service on another computer needs its
    address repeated in ``allow``. Admin-only, recorded in the intent log as ``memory.move`` (the two
    providers and how many texts, never a text)."""
    from agents.core import safe_mode
    from agents.core.memory import providers
    from agents.core.settings_db import get_value, put_category

    memory = getattr(get_orch(), "memory", None)
    if not callable(getattr(memory, "move_search_memory", None)):
        return shown_json({"ok": False, "reason": "memory_unavailable", "error": "the hub is not ready"}, status_code=503)
    if safe_mode.enabled():
        return shown_json({"ok": False, "reason": "safe_mode", "error": "safe mode changes no memory"}, status_code=409)
    host = providers.host_of(providers.address(body.provider)) if providers.provider(body.provider).service else ""
    if body.allow.strip():
        if body.allow.strip().lower() != host:
            return shown_json({"ok": False, "reason": "other_address", "address": host,
                                 "error": f"the service is at {host or 'no address'}, not at the one you named"}, status_code=409)
        before = await asyncio.to_thread(get_value, *providers.CONSENT, "")
        await asyncio.to_thread(put_category, "memory", {"provider_consent": host})
    refused = await asyncio.to_thread(providers.refusal, body.provider)
    if refused:
        return shown_json({"ok": False, "reason": "consent_needed", "address": host, "error": refused}, status_code=409)

    async def nothing_changed():
        if body.allow.strip():
            await asyncio.to_thread(providers.put_back, before, host)

    try:
        result = await memory.move_search_memory(body.provider)
    except ValueError as exc:
        await nothing_changed()
        return shown_json({"ok": False, "reason": "not_possible", "error": str(exc)}, status_code=409)
    except Exception as exc:
        logger.warning("search memory was not moved", exc_info=True)
        await nothing_changed()
        return shown_json({"ok": False, "reason": "not_moved",
                             "error": f"Nothing was changed: {exc}"}, status_code=502)
    with contextlib.suppress(Exception):
        get_orch().intent_log.record(actor="owner", action="memory.move", cause="",
                                     why=f"the owner moved search memory from {result['from']} to {result['to']}",
                                     metadata={k: result[k] for k in ("from", "to", "copied", "asked", "same", "erased")})
    _recall_forget(get_orch())
    return shown_json({"ok": True, **result})


class MemorySwitchBody(BaseModel):
    enabled: StrictBool


@router.post("/api/memory/switch", dependencies=[Depends(admin_guard)])
async def memory_switch(body: MemorySwitchBody):
    """H422 — the owner switches the curated memory off or on (``nerva memory off|on``,
    the Long-Term Memory panel). Off keeps the stores on disk and takes the core block out
    of every prompt from the next turn, the memory tool refusing, whatever product posture
    is selected (it writes ``memory.core_enabled``, which no posture sets); on brings them
    back. Admin-only, JSON only, recorded in the intent log as ``memory.switch``; the hub's
    runtime settings are reloaded at once, and the reply is the status as the hub now
    reads it, so ``enabled`` says whether memory is really on (switched on, it stays off
    while cognition memory is off)."""
    from agents.core.memory_tool import MemoryToolError, set_switch, switched_on

    orch = get_orch()
    if orch is None:
        return shown_json({"ok": False, "reason": "memory_unavailable",
                             "error": "the hub is not ready"}, status_code=503)
    try:
        result = await asyncio.to_thread(set_switch, body.enabled, audit=getattr(orch, "intent_log", None))
    except MemoryToolError as exc:
        return shown_json({"ok": False, "reason": exc.reason, "error": exc.detail}, status_code=400)
    except Exception:
        logger.warning("memory switch: the setting could not be written", exc_info=True)
        return shown_json({"ok": False, "reason": "memory_switch_failed",
                             "error": "the memory switch could not be saved; GET /api/memory says what the hub reads"}, status_code=503)
    # Apply it now, as the 30 s settings watcher would: the runtime reads the switch there.
    reload = getattr(orch, "load_runtime_settings", None)
    if callable(reload):
        try:
            reload()
        except Exception:
            logger.warning("memory switch: the runtime settings could not be reloaded", exc_info=True)
    status = await _memory_status_body(orch)
    applied = switched_on(getattr(orch, "get_setting", None)) is body.enabled
    reply = {"ok": applied, "switch": result["enabled"], "changed": result["changed"],
             "audited": result["audited"], "applied": applied, "enabled": status["enabled"], "status": status}
    if not applied:
        reply["error"] = ("the switch was saved, but the running hub still reads the old value; "
                          "it applies it within 30 s (the settings watcher)")
        return shown_json(reply, status_code=202)
    return shown_json(reply)


class MemoryApprovalBody(BaseModel):
    enabled: StrictBool


class MemoryProposalDecision(BaseModel):
    approved: StrictBool
    reason: Optional[str] = None


async def _memory_proposals_body(orch) -> dict:
    """H443 — the held memory writes as the admin reads them: the gate as the settings
    store holds it, the open proposals with their text, and the newest decided ones."""
    from agents.core.learning.memory_proposals import (
        PENDING_TTL_S, STATUS_APPLYING, STATUS_PENDING, public, write_approval_required,
    )

    store = getattr(orch, "memory_proposals", None) if orch else None
    gate = await asyncio.to_thread(write_approval_required)
    if store is None:
        return {"available": False, "write_approval": gate, "pending": [], "decided": []}
    # A card decided through the queue's own doors (a group reject, an expiry) closes its
    # proposal here, before the list is read.
    await orch.settle_memory_proposals()
    records = await asyncio.to_thread(store.list)
    open_ones = [public(rec) for rec in records if rec.get("status") in (STATUS_PENDING, STATUS_APPLYING)]
    decided = [public(rec) for rec in records if rec.get("status") not in (STATUS_PENDING, STATUS_APPLYING)]
    stats = await asyncio.to_thread(store.stats)
    return {"available": True, "write_approval": gate, "pending": open_ones, "decided": decided[-20:][::-1],
            "pending_ttl_days": int(PENDING_TTL_S // 86400), "stats": stats, "imports": store.imports}


@router.get("/api/memory/proposals", dependencies=[Depends(admin_guard)])
async def memory_proposals():
    """List held memory changes, their original destinations and recent outcomes.

    Only the administrator sees the proposed contents. The current write approval
    setting affects new requests. A pending request still needs a decision.
    """
    return shown_json(await _memory_proposals_body(get_orch()))


@router.post("/api/memory/proposals/{proposal_id}/decide", dependencies=[Depends(admin_guard)])
async def memory_proposal_decide(proposal_id: str, body: MemoryProposalDecision):
    """H443 — approve or reject one held memory write (Hermes's ``/memory approve|reject``).
    It decides the proposal's own approval card, and what the card then says is what
    happens. Approved writes recheck the original destination. Inspect the returned
    outcome before retrying. Rejection writes nothing to memory."""
    orch = get_orch()
    if orch is None or getattr(orch, "memory_proposals", None) is None:
        return shown_json({"ok": False, "reason": "unavailable",
                             "error": "held memory writes are not available on this hub"}, status_code=503)
    if len(proposal_id) > 64:
        return shown_json({"ok": False, "reason": "unknown_proposal"}, status_code=404)
    with responder_scope(Responder.owner_web()):
        result = await orch.decide_memory_proposal(proposal_id, body.approved, by="admin", reason=body.reason)
    reason = str(result.get("reason") or "")
    if reason == "unknown_proposal":
        return shown_json(result, status_code=404)
    if reason.startswith("not_pending") or reason in ("superseded", "card_missing", "card_not_decided",
                                                     "apply_incomplete"):
        return shown_json(result, status_code=409)
    if reason == "bad_reason":
        return shown_json(result, status_code=400)
    if reason in ("approval_queue_unavailable", "unavailable"):
        return shown_json(result, status_code=503)
    if getattr(orch, "_core_rings_reread", None) is not None and result.get("applied"):
        orch._core_rings_reread = None
    return shown_json(result)


@router.post("/api/memory/approval", dependencies=[Depends(admin_guard)])
async def memory_write_approval(body: MemoryApprovalBody):
    """H443 — the owner turns ``memory.write_approval`` on or off (Hermes's ``/memory
    approval on|off``). When enabled, post-turn learning, /refine, the nightly reflection,
    model memory changes, API or MCP remember requests, graph edits, consolidation, folder
    indexing, new message exports, vault notes, situation awareness and the names a turn
    mentions wait for owner approval. Existing proposals keep
    their decisions. Recorded in the intent log as ``memory.write_approval``.
    Switching it **off** is refused when that record cannot be written."""
    from agents.core.learning.memory_proposals import set_write_approval, write_approval_required

    orch = get_orch()
    if orch is None:
        return shown_json({"ok": False, "reason": "unavailable", "error": "the hub is not ready"}, status_code=503)
    try:
        result = await asyncio.to_thread(set_write_approval, body.enabled,
                                         audit=getattr(orch, "intent_log", None))
    except Exception:
        logger.warning("memory write approval: the gate could not be changed", exc_info=True)
        return shown_json({"ok": False, "reason": "memory_approval_not_saved",
                             "error": "the gate was not changed: the setting or its intent-log record could "
                                      "not be saved; GET /api/memory/proposals says what the hub reads",
                             "write_approval": await asyncio.to_thread(write_approval_required)},
                            status_code=503)
    return shown_json({"ok": True, **result, "write_approval": await asyncio.to_thread(write_approval_required)})


@router.post("/api/memory/reset", dependencies=[Depends(admin_guard)])
async def memory_reset(body: dict, request: Request = None):
    """H422 — erase the agent's notes, the user profile or both, for good (Hermes's
    ``POST /api/memory/reset``). Body ``{"target": "all"|"memory"|"user", "confirm":
    "RESET"}``: the target defaults to ``all``, and the word is required like the
    forget's ``FORGET``; without it nothing is erased and the reply says what would be
    (``would_erase``). Admin-only, an owner act on the owner's own memory: recorded in the
    intent log as ``memory.reset`` (no intent log, nothing erased). A conversation under
    way keeps its frozen prompt snapshot; the next one starts without the facts."""
    from agents.core.memory_tool import RESET_CONFIRM, MemoryToolError, reset, reset_targets

    body = body or {}
    try:
        targets = reset_targets(body.get("target", "all"))
    except MemoryToolError as exc:
        return shown_json({"ok": False, "reason": exc.reason, "error": exc.detail}, status_code=400)
    orch = get_orch()
    living = _memory_module(orch)
    if orch is None or living is None:
        return shown_json({"ok": False, "reason": "memory_unavailable",
                             "error": "this hub has no long-term memory module"}, status_code=503)
    if body.get("confirm") != RESET_CONFIRM:
        stores = (await asyncio.to_thread(_memory_view, living))["stores"]
        return shown_json({"ok": False, "reason": "memory_reset_unconfirmed",
                             "error": f'a reset erases memory for good — send {{"confirm": "{RESET_CONFIRM}"}}',
                             "would_erase": {target: stores[target] for target in targets}}, status_code=400)
    from agents.core.routers._maintenance import refused_by_kernel

    refused = refused_by_kernel(request, "memory_reset")      # H190
    if refused is not None:
        return refused
    try:
        # Each ring's clear waits for its cross-process file lock: off the event loop.
        result = await asyncio.to_thread(reset, body.get("target", "all"), living=living,
                                         audit=getattr(orch, "intent_log", None))
    except MemoryToolError as exc:
        return shown_json({"ok": False, "reason": exc.reason, "error": exc.detail}, status_code=503)
    # A reread a turn made before the reset (with notes on the files as they were) must
    # not reach a block rendered after it; the frozen block itself is left alone.
    if getattr(orch, "_core_rings_reread", None) is not None:
        orch._core_rings_reread = None
    result["note"] = ("a conversation under way keeps the memory it started with; "
                      "the next one (or /new) starts without the erased facts")
    if not result["ok"]:
        result["error"] = (f"{', '.join(result['not_erased'])} could not be erased (another writer holds "
                           "it, or it cannot be saved); the rest was; run the reset again")
        return shown_json(result, status_code=409)
    return shown_json(result)


@router.post("/api/memory/remember", dependencies=[Depends(user_guard)])
async def memory_remember(req: Request):
    """Store a vector fact or return HTTP 202 and its pending proposal ID for owner review."""
    from agents.core.learning.direct_memory import remember

    try:
        body = await req.json()
    except Exception:
        body = {}
    status, result = await remember(get_orch(), body, origin="remember_api")
    return shown_json(result, status)


@router.get("/api/memory/recall", dependencies=[Depends(user_guard)])
async def recall_memory(q: str = ""):
    """Search the structured memory store by query string.

    CDX-7: an injection-flagged value is redacted; SEC-B5: such a row raises the
    scoped ``action_origin`` and the response reports it.
    """
    from agents.core.memory.store import MemoryStore
    if not q:
        return {"results": [], "tainted": False}
    async with _recall_scope():
        store = await asyncio.to_thread(MemoryStore)  # opens SQLite (WAL) — off-loop
        rows = await store.search(q, limit=20)
        results = [_guard_store_row(r) for r in rows]
        tainted = _mark_if_tainted(results)
        return {"results": results, "query": q, "tainted": tainted,
                "action_origin": current_action_origin()}

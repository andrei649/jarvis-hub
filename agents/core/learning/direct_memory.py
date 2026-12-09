"""Owner review for direct memory writes, preserving the original store."""
from __future__ import annotations

import asyncio
import contextvars
import json
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from . import memory_proposals as proposals

# Settlement holds the ledger's apply lock. A vector write calls back into the
# hub loop, whose embedding and storage need the default thread pool to stay free.
_SETTLEMENT = ThreadPoolExecutor(max_workers=1, thread_name_prefix="memory-review")


async def settle_off_loop(fn, *args, **kwargs):
    call = partial(contextvars.copy_context().run, fn, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(_SETTLEMENT, call)


async def remember(orch, body, *, origin):
    """Both the HTTP route and the authorized MCP adapter use this intake."""
    if getattr(orch, "memory", None) is None:
        return 503, {"error": "not initialized"}
    text = body.get("text") if isinstance(body, dict) else None
    if not isinstance(text, str) or not text.strip():
        return 400, {"error": "text required"}
    text = text.strip()
    metadata = body.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    # The recall store otherwise permits metadata.text to replace the fact.
    if metadata.get("text", text) != text or "_record_id" in metadata:
        return 400, {"error": "metadata cannot override the reviewed text or record ID"}
    if getattr(orch.memory, "vector_backend", None) == "off":
        return 503, {"error": "Vector memory is off. Select a backend and restart before saving."}
    try:
        before, destination = await asyncio.to_thread(orch.memory.vector_review_destination)
    except Exception:
        return 503, {"error": "Cannot identify the memory destination"}
    if "destination_revision" in body and body["destination_revision"] != before:
        return 409, {"error": "memory destination changed"}
    if not await asyncio.to_thread(proposals.write_approval_required):
        try:
            rid = await orch.memory.remember(text, metadata=metadata)
        except Exception:
            return 503, {"ok": False, "id": None, "verified": False, **destination,
                         "error": "Memory write outcome uncertain; check before retrying."}
        try:
            verified = bool(rid and await orch.memory.remembered_matches(rid, text, metadata))
        except Exception:
            verified = False
        return 200, {"ok": verified, "id": rid, "verified": verified, **destination}

    op = {"target": "vector", "action": "add", "text": text, "metadata": metadata}
    try:
        # Keep the private review ledger bounded, including nested metadata.
        if len(json.dumps(op, allow_nan=False)) > 65536:
            return 413, {"error": "memory review exceeds 64 KiB of JSON"}
    except (ValueError, TypeError, RecursionError):
        return 400, {"error": "invalid memory metadata"}
    op.update(destination)
    result = await asyncio.to_thread(proposals.stage_direct, orch, origin=origin, operations=[op], before=before)
    if not result.get("pending"):
        return 503, {**result, "error": "Memory review unavailable. Nothing was saved."}
    return 202, {**result, "id": None, **destination}


def _mcp_still_allowed(orch, arguments):
    from ..kernel.binding import make_action_kernel
    from ..mcp.route_tools import build_mutating_route_tools

    # The original call passed the identity check. This later write belongs to
    # the approving owner. Never keep a caller credential on a proposal.
    tools = build_mutating_route_tools({"memory_remember": orch.memory.remember},
                                       auditor=orch.audit, kernel=make_action_kernel(orch))
    return any(tool.spec.name == "memory_remember" and tool.allow_reviewed_write(arguments)
               for tool in tools)


def apply_direct(orch, rec, *, loop, living, switched_on):
    from .. import memory_tool, safe_mode
    from ..security.quarantine import detect_injection

    if safe_mode.enabled():
        return {"outcome": "blocked"}
    ops = proposals.public(rec)["operations"]
    if rec["origin"] == "memory_tool":
        module = living() if switched_on() else None
        if module is None:
            return {"outcome": "memory_off"}
        return memory_tool.apply_reviewed_batch(
            module, ops, rec["direct"]["before"], audit=getattr(orch, "intent_log", None),
            actor=rec["direct"]["actor"])

    if rec["origin"] not in ("remember_api", "remember_mcp") or len(ops) != 1 or loop is None:
        return {"outcome": "refused"}
    op = ops[0]
    if op["target"] != "vector" or op["action"] != "add":
        return {"outcome": "refused"}
    text, metadata = op["text"], op["metadata"]
    if detect_injection(text) or detect_injection(json.dumps(metadata, ensure_ascii=False)):
        return {"outcome": "blocked"}
    if rec["origin"] == "remember_mcp" and not _mcp_still_allowed(orch, {"text": text, "metadata": metadata}):
        return {"outcome": "blocked"}
    memory = orch.memory
    try:
        before, _ = memory.vector_review_destination()
    except ValueError:
        return {"outcome": "stale"}
    if before != rec["direct"]["before"]:
        return {"outcome": "stale"}

    async def write():
        rid = await memory.remember(text, record_id="mem-" + rec["id"][3:], metadata=metadata)
        if not rid:
            return {"outcome": "refused"}
        verified = await memory.remembered_matches(rid, text, metadata)
        return {"outcome": "added" if verified else "uncertain", "record_id": rid}

    future = asyncio.run_coroutine_threadsafe(write(), loop)
    try:
        # Bound the wait while holding the proposal lock. Cancellation cannot
        # prove that a remote store did not commit, so settlement records uncertainty.
        return future.result(timeout=120)
    except TimeoutError:
        future.cancel()
        raise

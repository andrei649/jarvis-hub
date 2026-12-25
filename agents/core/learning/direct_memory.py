"""Owner review for direct memory writes, preserving the original store."""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from . import memory_proposals as proposals

logger = logging.getLogger("jarvis.learning.direct_memory")

#: The private ledger's bound on one held request, its nested values included. A note for
#: the vault may be longer: what the vault accepts (100,000 characters) can wait in full.
MAX_HELD_JSON = 64 * 1024
MAX_HELD_NOTE = 512 * 1024
#: How long an approval waits for a folder to be read in before it answers ``indexing``
#: (the rest is written in the background, and the receipt follows).
INDEX_WAIT_S = 20.0
#: File names shown with a held folder; the digest covers every file either way.
LISTED_FILES = 100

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
        if _held_size(op) > MAX_HELD_JSON:
            return 413, {"error": "memory review exceeds 64 KiB of JSON"}
    except (ValueError, TypeError, RecursionError):
        return 400, {"error": "invalid memory metadata"}
    op.update(destination)
    result = await asyncio.to_thread(proposals.stage_direct, orch, origin=origin, operations=[op], before=before)
    if not result.get("pending"):
        return 503, {**result, "error": "Memory review unavailable. Nothing was saved."}
    return 202, {**result, "id": None, **destination}


def _held_size(op: dict) -> int:
    """The UTF-8 bytes of *op* as JSON: a letter with a diacritic counts as the two bytes
    it is, not as a six-character escape."""
    return len(json.dumps(op, ensure_ascii=False, allow_nan=False).encode("utf-8", "surrogatepass"))


async def hold(orch, *, origin: str, op: dict, before: Callable[[], str]) -> tuple[int, dict] | None:
    """H424 / H488 — the reply for a direct memory change while ``memory.write_approval``
    is on: 202 and the proposal the owner decides, or the refusal when it cannot be held.
    None while the gate is off: the caller writes now. *before* digests what the change
    would touch (blocking), so an approval given after that changed is refused."""
    if not await asyncio.to_thread(proposals.write_approval_required):
        return None
    limit = MAX_HELD_NOTE if origin == "vault_note" else MAX_HELD_JSON
    try:
        if _held_size(op) > limit:
            return 413, {"ok": False, "reason": "too_large_to_review",
                         "error": f"Not saved: this is too large to keep for your approval (limit {limit // 1024} KiB)."}
    except (ValueError, TypeError, RecursionError):
        return 400, {"ok": False, "error": "this change cannot be kept for review"}
    try:
        digest = await asyncio.to_thread(before)
    except Exception:
        logger.warning("%s: what the change would touch could not be read; nothing was changed", origin,
                       exc_info=True)
        return 503, {"ok": False, "error": "Memory review unavailable. Nothing was changed."}
    result = await asyncio.to_thread(proposals.stage_direct, orch, origin=origin, operations=[op], before=digest)
    if not result.get("pending"):
        return 503, {**result, "error": "Memory review unavailable. Nothing was changed."}
    return 202, result


async def hold_consolidation(orch, plan: list[dict], existing: list[dict]) -> tuple[int, dict] | None:
    """:func:`hold` for a consolidation plan (already validated): its lines as the owner
    reads them, and the plan and the reviewed records as they are applied. A plan that
    changes nothing is not held."""
    from ..memory.consolidation import ADD, DELETE, UPDATE

    by_id = {str(row.get("id")): str(row.get("text") or "") for row in existing if isinstance(row, dict)}
    lines = []
    for step in plan:
        target = str(step.get("target_id") or "")
        old = by_id.get(target, "")
        if step.get("op") == ADD:
            lines.append(f"add: {step.get('text')}")
        elif step.get("op") == UPDATE:
            lines.append(f"change {target}: {old} \u2192 {step.get('text')}")
        elif step.get("op") == DELETE:
            lines.append(f"delete {target}: {old}")
    if not lines:
        return None
    return await hold(orch, origin="consolidate_api", before=lambda: orch.memory.vector_review_destination()[0],
                      op={"target": "vector", "action": "consolidate", "text": "\n".join(lines),
                          "plan": plan, "existing": existing})


async def index_folder(orch, folder, *, origin: str, key: str = "") -> tuple[int, dict]:
    """Read the owner's documents in *folder* into the recall store (``local_docs``, the
    folder configured under *key*; ``drive_import``): ``(HTTP status, body)``. With the gate
    on, the run is held: the owner sees which files and how many passages, and an approval
    stores exactly those."""
    from ..local_docs import LocalDocsIndexer

    async def remember(text: str, metadata: dict):
        return await orch.memory.remember(text, metadata=metadata)

    indexer = LocalDocsIndexer(remember)
    asked = origin == "drive_import" and await asyncio.to_thread(_asked_before, orch, origin)
    if not asked and not await asyncio.to_thread(proposals.write_approval_required):
        summary = await indexer.index(folder)
        return (400 if summary.get("error") else 200), summary
    found = await indexer.survey(folder)
    if found.get("error"):
        return 400, found
    files = found["files"]
    if not files:
        return 200, {"folder": found["folder"], "files_indexed": 0, "files_skipped": 0, "chunks": 0, "skipped": []}
    op = {"target": "documents", "action": "index", "key": key, "folder": found["folder"],
          "digest": found["digest"], "chunks": found["chunks"], "file_count": len(files),
          "files": files[:LISTED_FILES],
          "text": f"index {len(files)} file(s), {found['chunks']} passage(s) from {found['folder']}"}
    prior = await asyncio.to_thread(_same_request, orch, origin, op, ("key", "folder", "digest"))
    if prior and prior["status"] == proposals.STATUS_PENDING:         # asked already
        return 202, {"ok": True, "pending": True, "applied": False, "proposal_id": prior["id"]}
    if prior and origin == "drive_import":
        # Drive asks by itself at every start: a no stands until the files change. The
        # owner pressing "index" on a folder is a new request.
        return 409, {"ok": False, "reason": "rejected_before", "proposal_id": prior["id"]}
    held = await hold(orch, origin=origin, op=op, before=lambda: orch.memory.vector_review_destination()[0])
    if held is None and asked:                       # nothing was said about these files, and the switch is off
        summary = await indexer.index(folder)
        return (400 if summary.get("error") else 200), summary
    if held is None:                                 # switched off meanwhile: ask again next time
        return 503, {"error": "Memory review unavailable. Nothing was changed."}
    return held


#: A request the owner has not answered, is being carried out, or said no to.
_ANSWERED = frozenset({proposals.STATUS_PENDING, proposals.STATUS_APPLYING, proposals.STATUS_REJECTED})


def _asked_before(orch, origin: str) -> bool:
    store = getattr(orch, "memory_proposals", None)
    return store is not None and any(rec.get("origin") == origin and rec["status"] in _ANSWERED for rec in store.list())


def _same_request(orch, origin: str, op: dict, keys: tuple[str, ...]) -> dict | None:
    """The newest proposal that already asks for exactly this and still stands: it waits,
    is being carried out, or was rejected."""
    store = getattr(orch, "memory_proposals", None)
    for rec in reversed(store.list()) if store is not None else ():
        held = rec["operations"][0] if rec.get("origin") == origin and rec.get("operations") else {}
        if ((rec["status"] in _ANSWERED or rec.get("outcome") == "indexing")
                and all(held.get(key) == op[key] for key in keys)):
            return rec
    return None


def waiting_request(orch, origin: str, fields: dict) -> str:
    """The id of the proposal that already waits with exactly these *fields*, or ""."""
    prior = _same_request(orch, origin, fields, tuple(fields))
    return prior["id"] if prior and prior["status"] == proposals.STATUS_PENDING else ""


def archive_hold(orch):
    """``(watcher, files, removed) -> wait?`` for the message-archive importer, which looks
    for new exports every minute. With ``memory.write_approval`` on, an import waits for the
    owner. A set of files is asked about once: while it waits, runs or was rejected nothing
    is read or imported, whatever the switch says by then. Other names for the owner make it
    another question, which is asked and not taken as a yes. Blocking (the watcher's thread)."""

    def hold_import(watcher, files: dict, removed: int) -> bool:
        snapshot = files_key(files, watcher.pipeline.owner_names())
        if _same_request(orch, "archive_import", {"snapshot": snapshot}, ("snapshot",)):
            return True
        same_files = files_key(files)
        asked = any(_same_request(orch, "archive_import", {key: same_files}, (key,)) for key in ("files_key", "snapshot"))
        if not asked and not proposals.write_approval_required():
            return False
        store, queue = getattr(orch, "memory_proposals", None), getattr(orch, "action_approvals", None)
        if store is None or queue is None:
            logger.warning("new message exports need the owner's approval and cannot be held; not imported")
            return True
        store.withdraw("archive_import", queue)      # it asked about files or names that changed since
        if store.is_full():                          # looked at again at the next check, not read each time
            return True
        found = watcher.pipeline.survey()
        gone = f", {removed} earlier file(s) no longer there" if removed else ""
        proposals.stage_direct(orch, origin="archive_import", operations=[{
            "target": "archive", "action": "import", "snapshot": snapshot, "files_key": same_files,
            "digest": found["digest"],
            "messages": found["messages"], "file_count": len(files), "files": sorted(files)[:LISTED_FILES],
            "text": f"rebuild the message archive from {len(files)} file(s), {found['messages']} message(s), "
                    f"{found['mine']} of them yours{gone}"}])
        return True

    return hold_import


def files_key(files: dict, owner_names: tuple[str, ...] = ()) -> str:
    """One import request: the files, and the names that say which messages are the owner's."""
    asked = [files, list(owner_names)] if owner_names else files
    return hashlib.sha256(json.dumps(asked, sort_keys=True).encode()).hexdigest()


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

    if len(ops) != 1 or loop is None:
        return {"outcome": "refused"}
    op = ops[0]
    other = {"kg_api": _apply_kg, "consolidate_api": _apply_consolidation, "local_docs": _apply_folder,
             "drive_import": _apply_folder, "archive_import": _apply_archive, "vault_note": _apply_note,
             }.get(rec["origin"])
    if other is not None:
        from .. import safe_mode

        return {"outcome": "refused"} if safe_mode.enabled() else other(orch, rec, op, loop)
    if rec["origin"] not in ("remember_api", "remember_mcp"):
        return {"outcome": "refused"}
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

    return _on_loop(write(), loop)


def _on_loop(work, loop):
    future = asyncio.run_coroutine_threadsafe(work, loop)
    try:
        # Bound the wait while holding the proposal lock. Cancellation cannot
        # prove that a remote store did not commit, so settlement records uncertainty.
        return future.result(timeout=120)
    except TimeoutError:
        future.cancel()
        raise


def _apply_kg(orch, rec, op, loop):
    """A held ``/api/kg/*`` write: admitted again (contract and kernel, now the owner's
    act), refused when what it would change is not what was reviewed."""
    from ..routers import memory_kg
    from ..security.quarantine import detect_injection

    payload = {("target" if key == "to" else key): value for key, value in op.items()
               if key in ("name", "type", "source", "relation", "to", "subject", "predicate", "text_len")}
    payload["op"] = op["action"]
    fields = {key: op[key] for key in ("properties", "object", "valid_from", "ingested_at", "multi", "content")
              if key in op}
    if not op["action"].startswith("delete_") and detect_injection(json.dumps(op, ensure_ascii=False)):
        return {"outcome": "blocked"}
    if memory_kg._kg_contract_denial(payload) or memory_kg._kg_kernel_denial(orch, payload, ""):
        return {"outcome": "blocked"}
    if memory_kg.kg_before(orch, payload, fields) != rec["direct"]["before"]:
        return {"outcome": "stale"}
    status, body = _on_loop(memory_kg.kg_write(orch, payload, fields, by="approved"), loop)
    if status == 404:
        return {"outcome": "stale"}
    if status == 200 and body.get("held"):
        # A statement in the text contradicts what the owner confirmed or retracted: that one
        # waits in the timeline's own list (H447).
        return {"outcome": "partial"}
    return {"outcome": "changed" if status == 200 and body.get("ok") else "uncertain"}


def _same_destination(orch, rec) -> bool:
    try:
        return orch.memory.vector_review_destination()[0] == rec["direct"]["before"]
    except ValueError:
        return False


def _apply_consolidation(orch, rec, op, loop):
    from ..memory.consolidation import DELETE, UPDATE
    from ..routers import memory_kg
    from ..security.quarantine import detect_injection

    plan, existing = op["plan"], op["existing"]
    if detect_injection(json.dumps([step.get("text") for step in plan], ensure_ascii=False)):
        return {"outcome": "blocked"}
    if not _same_destination(orch, rec):
        return {"outcome": "stale"}
    touched = {str(step.get("target_id")) for step in plan if step.get("op") in (UPDATE, DELETE)}
    for row in existing:
        # A store that keeps memory checks the reviewed revision itself, when it makes the change.
        if str(row.get("id")) in touched and row.get("persistable") and not row.get("vector_revision"):
            now = orch.memory.vectors.get(str(row["id"]))
            text = (now.metadata or {}).get("text") if now is not None else None
            # The preview shows a flagged record redacted, so it is known by still being flagged.
            same = bool(detect_injection(str(text or ""))) if row.get("injection_flagged") else text == row.get("text")
            if now is None or not same:
                return {"outcome": "stale"}
    report = _on_loop(memory_kg._persist_consolidation(
        orch.memory, plan, existing, on_removed=lambda: memory_kg._recall_forget(orch)), loop)
    done = sum(report["persisted"].values())
    if not report["skipped"]:
        return {"outcome": "changed"}
    return {"outcome": "partial" if done else "stale"}


def _apply_folder(orch, rec, op, loop):
    """The documents the owner approved, read again and stored only if they are still the
    same."""
    from ..local_docs import LocalDocsIndexer
    from ..routers import onboarding

    folder = op["folder"]
    if rec["origin"] == "local_docs":
        from pathlib import Path

        configured = onboarding._configured_doc_folders().get(op["key"])
        if not isinstance(configured, str) or str(Path(configured).expanduser()) != folder:
            return {"outcome": "stale"}
    if not _same_destination(orch, rec):
        return {"outcome": "stale"}
    lost = 0

    async def remember(text: str, metadata: dict):
        nonlocal lost
        rid = await orch.memory.remember(text, metadata=metadata)
        lost += rid is None
        return rid

    async def run() -> dict:
        summary = await LocalDocsIndexer(remember).index(folder, expected=op["digest"])
        if summary.get("error"):
            return {"outcome": "stale"}
        if rec["origin"] == "local_docs":
            onboarding.note_indexed(summary)
        if not lost:
            return {"outcome": "added"}
        return {"outcome": "partial" if lost < summary["chunks"] else "refused"}

    return _long_run(orch, rec, run(), loop)


def _apply_archive(orch, rec, op, loop):
    """The message exports the owner approved, imported only if they are still the same."""
    watcher = getattr(orch, "ingestion_watcher", None)
    if watcher is None:
        return {"outcome": "refused"}

    async def run() -> dict:
        done = await asyncio.to_thread(watcher.import_reviewed, op["snapshot"], op["digest"])
        return {"outcome": "added" if done else "stale"}

    return _long_run(orch, rec, run(), loop)


def _apply_note(_orch, rec, op, _loop):
    from ..routers import jarvis_os

    return jarvis_os.save_reviewed(op, rec["direct"]["before"])


def _long_run(orch, rec, work, loop) -> dict:
    """The outcome of *work*, or ``indexing`` once it takes longer than :data:`INDEX_WAIT_S`:
    it goes on, and its receipt is written when it ends."""
    future = asyncio.run_coroutine_threadsafe(work, loop)
    try:
        return future.result(timeout=INDEX_WAIT_S)
    except TimeoutError:
        if future.done():
            raise
    future.add_done_callback(partial(_folder_receipt, orch.memory_proposals, rec["id"]))
    return {"outcome": "indexing"}


def _folder_receipt(store, proposal_id: str, future) -> None:
    """Write how a background run ended. Called on the hub loop, so the ledger's
    save goes to the settlement thread, after the settle that recorded ``indexing``."""
    try:
        result = future.result()
    except BaseException:  # noqa: BLE001 - a cancelled or failed run may have stored a part
        logger.warning("an approved import ended without a receipt", exc_info=True)
        result = {"outcome": "uncertain"}
    _SETTLEMENT.submit(store.finish_direct, proposal_id, result)

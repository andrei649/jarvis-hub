"""H427 — a fail-closed checkpoint before compaction discards a transcript.

When the context compressor summarises the middle of a conversation, the turns it evicts
leave the prompt for good; the conversation store keeps only the last ``memory.max_turns``.
Hermes lets memory providers mine those turns first (``on_pre_compress``) and, under
``compression.checkpoint_required``, refuses to compress unless one of them durably landed
them. Nerva does the same:

- **The hook.** :func:`run_checkpoint` is awaited by ``ContextCompressor.compress`` with
  exactly the turns about to be summarised away (``messages``) and the whole transcript
  (``evidence_messages``), before the summary is built. The contract is versioned: a provider
  declares ``checkpoint_api_version``, and only one at :data:`CHECKPOINT_API_VERSION` or above
  counts as a checkpoint. The optional keyword arguments are passed only when the provider's
  signature accepts them, so an older provider keeps working. A synchronous provider runs off
  the event loop and must return only once its write is durable.
- **The shipped provider.** :class:`TranscriptArchive` appends each evicted turn once (by its
  content hash) to a per-session JSONL file under the data folder (owner-only), flushed and
  fsynced before it returns, so what a summary replaced can always be read back. It is a raw
  copy, not an extraction into memory: recall never reads it (the conversation store keeps
  the same messages searchable). It runs only when
  ``memory.persist`` is on, and retention prunes it with its session.
- **The facts.** With ``memory.compression_extract_facts`` on (off by default) the hub adds
  ``precompress_facts.FactCheckpoint``: the strict-local model reads each evicted turn once, what
  it finds is held for the owner in the memory proposal ledger, and :class:`TranscriptArchive`
  keeps a receipt beside the turns. Each checkpoint provider has to land: one of the two failing
  keeps a required checkpoint from counting.
- **Fail closed.** With ``memory.compression_checkpoint_required`` on, a checkpoint provider
  that raises, or no checkpoint provider succeeding, aborts the compaction
  (:class:`CheckpointAborted`): the compressor keeps the uncompressed transcript, and a turn
  whose uncompressed prompt would not fit the model's window is refused instead of sent.
  With it off (the default), a failing provider is logged and compaction proceeds.
- **Read back.** Returning is not proof of a write. With the requirement on, a checkpoint
  provider that offers ``verify_pre_compress`` counts only once that hook, awaited after
  ``on_pre_compress`` with its own copy of the same evicted turns, answers ``True``: it read
  them back from its store. Any other answer, or an error, aborts like a failed write.
  :class:`TranscriptArchive` reads its file again from disk for it, never the index it keeps
  in memory, so a file emptied or replaced under a running hub (or removed after the write)
  keeps the transcript, and the next checkpoint writes the turns again. The hub asks for
  ``verified_only``: a provider that offers no read-back still sees the turns and does not
  count. With the requirement off nothing is read back.
- **Audited.** A checkpoint that landed turns not landed before (or had a provider fail)
  writes ``memory.precompress_checkpoint``, and every abort ``memory.precompress_abort``, to
  the signed intent log, off the event loop (turn counts, provider names and the reason —
  never the turns themselves). Over budget the same evicted turns come back every turn, so a
  checkpoint that landed nothing new writes nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from agents.core.security.store_scrub import scrub_stored_text

logger = logging.getLogger("jarvis.memory.precompress")

CHECKPOINT_API_VERSION = 2
SETTING_REQUIRED = "memory.compression_checkpoint_required"
AUDIT_CHECKPOINT = "memory.precompress_checkpoint"
AUDIT_ABORT = "memory.precompress_abort"
_OPTIONAL_KWARGS = ("evidence_messages", "require_checkpoint", "checkpoint_api_version", "session_id")
_APPEND = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
_READ_BACK = "verify_pre_compress"


class CheckpointAborted(RuntimeError):
    """A required pre-compression checkpoint did not land: keep the transcript uncompressed.
    ``why`` is what the provider itself said, when it said something a person can act on."""

    why = ""


class CheckpointProblem(RuntimeError):
    """Why a provider could not land the turns, in fixed words that hold no message text: the
    reason goes into the audit row and to the owner as it is."""


class CheckpointUnverified(RuntimeError):
    """A checkpoint provider returned, but its read-back did not confirm the evicted turns."""


def provider_name(provider: Any) -> str:
    return str(getattr(provider, "name", "") or type(provider).__name__)


def is_checkpoint_provider(provider: Any) -> bool:
    """Whether ``provider`` implements the current checkpoint contract."""
    version = getattr(provider, "checkpoint_api_version", 1)
    return isinstance(version, int) and version >= CHECKPOINT_API_VERSION   # True is 1: too old


def _accepted_kwargs(fn: Any, offered: dict) -> dict:
    """The subset of ``offered`` that ``fn``'s signature takes (all of it for ``**kwargs``)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(offered)
    return {k: v for k, v in offered.items() if k in params}


async def _call(provider: Any, messages: list, offered: dict, hook_name: str = "on_pre_compress") -> Any:
    hook = getattr(provider, hook_name, None)
    if not callable(hook):
        raise TypeError(f"{provider_name(provider)} has no {hook_name}")
    kwargs = _accepted_kwargs(hook, offered)
    if inspect.iscoroutinefunction(hook):
        return await hook(messages, **kwargs)
    return await asyncio.to_thread(hook, messages, **kwargs)


async def _read_back(provider: Any, evicted: list, offered: dict) -> None:
    """Have ``provider`` read the evicted turns back from its store (on its own copies):
    only a literal ``True`` proves they landed."""
    if await _call(provider, [dict(m) for m in evicted], offered, _READ_BACK) is not True:
        raise CheckpointUnverified(f"{provider_name(provider)} did not read the evicted turns back")


def _landed(result: Any, evicted: int) -> int:
    """How many turns a provider newly landed: its own ``archived`` count, else all of them."""
    count = result.get("archived") if isinstance(result, dict) else None
    return count if type(count) is int else evicted


async def _audit(audit: Any, event: str, fields: dict) -> None:
    """One intent-log row, off the event loop (the log rewrites its whole file)."""
    log = getattr(audit, "log", None)
    if not callable(log):
        return
    try:
        await asyncio.to_thread(log, event, fields)
    except Exception:
        logger.warning("pre-compress checkpoint: the audit row could not be written", exc_info=True)


async def run_checkpoint(providers, messages: list, evidence_messages: list, *, required: bool,
                         session_id: str = "", audit: Any = None, verified_only: bool = False) -> dict:
    """Hand the turns about to be summarised away to every provider; raise
    :class:`CheckpointAborted` when ``required`` and no checkpoint landed. When ``required``,
    a checkpoint provider that offers ``verify_pre_compress`` must also read the turns back
    (``verified`` in the answer names those that did), and with ``verified_only`` one that
    offers no read-back does not count. When not ``required``, a provider may answer
    ``{"pending": True}``: it goes on beside the turn and has landed nothing yet (it is named
    under ``pending``, and records its own outcome)."""
    messages = [dict(m) for m in (messages or [])]
    if not messages:
        return {"evicted": 0, "providers": [], "failed": []}
    evicted = [dict(m) for m in messages]       # what a read-back is asked for, whatever a provider did to its copy
    offered = {
        "evidence_messages": [dict(m) for m in (evidence_messages or [])],
        "require_checkpoint": bool(required),
        "checkpoint_api_version": CHECKPOINT_API_VERSION,
        "session_id": session_id,
    }
    landed: list[str] = []
    failed: list[str] = []
    verified: list[str] = []
    pending: list[str] = []
    fresh = 0
    for provider in list(providers or []):
        name = provider_name(provider)
        counts = is_checkpoint_provider(provider)
        reads_back = bool(required) and counts and getattr(provider, _READ_BACK, None) is not None
        try:
            result = await _call(provider, messages, offered)
            if reads_back:
                await _read_back(provider, evicted, offered)
                verified.append(name)
        except Exception as exc:
            failed.append(name)
            if required and counts:
                why = str(exc) if isinstance(exc, CheckpointProblem) else ""
                reason = f"{name} failed the pre-compress checkpoint: {why or type(exc).__name__}"
                await _audit(audit, AUDIT_ABORT, {"session": session_id, "evicted": len(messages),
                                                  "provider": name, "reason": reason, "required": True})
                logger.error("pre-compress checkpoint: %s; the transcript stays uncompressed", reason)
                aborted = CheckpointAborted(reason)
                aborted.why = why
                raise aborted from exc
            logger.warning("pre-compress checkpoint: %s failed (%s)", name,
                           exc if isinstance(exc, CheckpointProblem) else type(exc).__name__)
            continue
        if counts and required and verified_only and not reads_back:
            logger.warning("pre-compress checkpoint: %s offers no read-back of its write, so it does not count "
                           "while the checkpoint is required", name)
            continue
        if counts and not required and isinstance(result, dict) and result.get("pending") is True:
            pending.append(name)
            continue
        if counts:
            landed.append(name)
            fresh = max(fresh, _landed(result, len(messages)))
    if required and not landed:
        reason = f"No active memory provider completed pre-compress checkpoint API v{CHECKPOINT_API_VERSION}"
        await _audit(audit, AUDIT_ABORT, {"session": session_id, "evicted": len(messages),
                                          "provider": "", "reason": reason, "required": True})
        logger.error("pre-compress checkpoint: %s; the transcript stays uncompressed", reason)
        raise CheckpointAborted(reason)
    proof = {"verified": verified} if required else {}      # whose write was read back
    if fresh or failed:
        await _audit(audit, AUDIT_CHECKPOINT, {"session": session_id, "evicted": len(messages), "archived": fresh,
                                               "providers": landed, "failed": failed, "required": bool(required),
                                               **proof})
    return {"evicted": len(messages), "providers": landed, "failed": failed, **proof,
            **({"pending": pending} if pending else {})}


# ── the shipped provider ─────────────────────────────────────────────────────────

def turn_id(turn: dict) -> str:
    """A stable identity for one turn: its speaker, time and content."""
    content = turn.get("content", "")
    if not isinstance(content, str):
        content = json.dumps(content, sort_keys=True, default=str)
    raw = json.dumps([str(turn.get("role") or ""), str(turn.get("agent_id") or ""),
                      str(turn.get("timestamp") or ""), content], ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8", errors="replace")).hexdigest()


def _archived_content(content: Any) -> str:
    if isinstance(content, str):
        return "[image]" if content.startswith("data:image/") else scrub_stored_text(content)      # H495
    try:
        return scrub_stored_text(json.dumps(content, ensure_ascii=False, sort_keys=True, default=str))
    except (TypeError, ValueError):
        return scrub_stored_text(str(content))


class TranscriptArchive:
    """Append each evicted turn once to ``<root>/<session hash>.jsonl`` (0600 in a 0700
    folder), fsynced before returning; ``verify_pre_compress`` reads the file back."""

    name = "transcript_archive"
    checkpoint_api_version = CHECKPOINT_API_VERSION

    def __init__(self, root: str | Path | None = None) -> None:
        if root is None:
            from agents.core.paths import data_path
            root = data_path("compaction_archive")
        self.root = Path(root)
        self._seen: dict[str, set[str]] = {}
        self._lock = threading.Lock()

    def path_for(self, session_id: str) -> Path:
        digest = hashlib.sha256(str(session_id or "default").encode()).hexdigest()[:32]
        return self.root / f"{digest}.jsonl"

    def _known(self, path: Path) -> set[str]:
        key = str(path)
        if not path.exists():
            self._seen[key] = set()      # never written, or removed underneath (retention, a delete, forget)
        elif key not in self._seen:
            seen: set[str] = set()
            with path.open("rb") as handle:
                for line in handle:
                    try:
                        seen.add(str(json.loads(line)["id"]))
                    except (ValueError, KeyError, TypeError):   # also a line cut inside a character
                        continue
            self._seen[key] = seen
        return self._seen[key]

    def on_pre_compress(self, messages: list, *, session_id: str = "", **_kwargs: Any) -> dict:
        path = self.path_for(session_id)
        with self._lock:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            seen = self._known(path)
            fresh = []
            for turn in messages or []:
                tid = turn_id(turn)
                if tid in seen or any(tid == r["id"] for r in fresh):
                    continue
                fresh.append({
                    "id": tid,
                    "session": str(session_id or ""),
                    "role": str(turn.get("role") or ""),
                    "agent_id": str(turn.get("agent_id") or ""),
                    "timestamp": turn.get("timestamp"),
                    "content": _archived_content(turn.get("content", "")),
                    "archived_at": time.time(),
                })
            if fresh:
                self._append(path, fresh)
                seen.update(r["id"] for r in fresh)
        return {"archived": len(fresh), "known": len(seen)}

    @staticmethod
    def _append(path: Path, records: list[dict]) -> None:
        with os.fdopen(os.open(path, _APPEND, 0o600), "a+b") as handle:
            if handle.seek(0, os.SEEK_END):
                handle.seek(-1, os.SEEK_END)
                if handle.read(1) != b"\n":
                    handle.write(b"\n")    # a torn last line (a crash mid-append) ends here
            for record in records:
                handle.write((json.dumps(record, ensure_ascii=False, default=str) + "\n").encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())

    def add_receipt(self, session_id: str, name: str, *, turns: list[str], proposals: list[str],
                    facts: int) -> None:
        """Record in the session's file that provider *name* landed *turns* (their ids): how many
        facts it held for the owner and in which proposals, never a fact. Fsynced; deleted, pruned
        and backed up with the session like the turns beside it."""
        path = self.path_for(session_id)
        with self._lock:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._append(path, [{"receipt": name, "turns": list(turns), "proposals": list(proposals),
                                 "facts": facts, "at": time.time()}])

    def receipts(self, session_id: str, name: str) -> list[dict]:
        """Provider *name*'s receipts in the session's file, read from disk. A damaged one is no receipt."""
        def names(value: Any) -> bool:
            return isinstance(value, list) and all(isinstance(item, str) for item in value)

        return [line for line in self._lines(session_id)
                if line.get("receipt") == name and names(line.get("turns")) and names(line.get("proposals"))]

    def verify_pre_compress(self, messages: list, *, session_id: str = "", **_kwargs: Any) -> bool:
        """Whether the session's file, read again from disk, holds every turn of ``messages``.

        The index kept in memory is dropped first, so it never vouches for a file that was
        emptied or replaced underneath (or removed after the write), and the next
        ``on_pre_compress`` writes again what the file no longer holds. A file that cannot be
        read raises."""
        path = self.path_for(session_id)
        with self._lock:
            self._seen.pop(str(path), None)
            held = self._known(path)
            return all(turn_id(turn) in held for turn in messages or [])

    def read(self, session_id: str) -> list[dict]:
        """The archived turns of a session, oldest first."""
        return [line for line in self._lines(session_id) if "receipt" not in line]

    def _lines(self, session_id: str) -> list[dict]:
        path = self.path_for(session_id)
        if not path.exists():
            return []
        out = []
        with path.open("rb") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    out.append(record)
        return out


_default: list[Any] | None = None
_default_lock = threading.Lock()


def default_providers() -> list[Any]:
    """The providers a hub runs when none were registered: the transcript archive."""
    global _default
    with _default_lock:
        if _default is None:
            _default = [TranscriptArchive()]
        return list(_default)


def set_default_providers(providers: list[Any] | None) -> None:
    """Swap the default providers (tests; ``None`` rebuilds them on next use)."""
    global _default
    with _default_lock:
        _default = None if providers is None else list(providers)


__all__ = [
    "AUDIT_ABORT", "AUDIT_CHECKPOINT", "CHECKPOINT_API_VERSION", "CheckpointAborted", "CheckpointProblem",
    "CheckpointUnverified", "SETTING_REQUIRED", "TranscriptArchive", "default_providers", "is_checkpoint_provider",
    "run_checkpoint", "set_default_providers", "turn_id",
]

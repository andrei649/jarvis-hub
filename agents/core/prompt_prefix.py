"""Why a model could, or could not, start from what it read for the last request (H646, H669).

A model server keeps what it worked out for the beginning of a request, and uses it again when the
next request begins with the same bytes. One changed word near the top makes it read everything
after it anew, which is what a long conversation waits and pays for. This module says how much of a
request began like the one before it, and which part was the first to differ.

Nothing of the text is kept, logged or stored. :func:`observe` keeps a :class:`Request` per agent and
conversation: sizes, and keyed marks (``context_quality``: the key is made when the hub starts and
never leaves it) of every :data:`BLOCK` characters and of each part. :func:`compare` answers with
numbers and one of the names in :data:`REASONS`. After a restart there is nothing to compare with,
and the answer says so.

The marks follow the text as Nerva hands it to the model's adapter, tools first, then the system
prompt, then the message with what goes in front of it. Whether the server still had its copy is the
server's to say: ``cached`` is its own count, or None when it reported none.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from .context_quality import View

logger = logging.getLogger("jarvis.prompt_prefix")

#: How fine the comparison is, in characters: what is reported as the same is at most this much short.
BLOCK = 128
MAX_SESSIONS = 64
MAX_AGENTS = 8
MAX_CHARS = 2_000_000
#: A request longer than this is marked on a worker thread.
INLINE_CHARS = 40_000
#: How long Anthropic keeps a prompt that Nerva marks for its cache.
KEPT_SECONDS = {"anthropic": 300}
_KEY = os.urandom(32)

#: What the first part that differs means, in the words the owner reads.
REASONS = {
    "first": ("There was no earlier request to compare with: it was the first one here since Nerva started or since "
              "the conversation was cleared from memory."),
    "none": "Everything before your new message was the same as last time.",
    "model": "Another model answered than the time before, and each model keeps its own copy.",
    "agent": "Another agent answered than the time before, with instructions of its own.",
    "tools": "The list of tools changed, and it stands before everything else.",
    "identity": "The agent's own instructions (its persona file or the shared rules) changed.",
    "guidance": "The working instructions for this model and its tools changed.",
    "clock": "The line that says when this conversation started changed.",
    "date": "The date line changed: midnight passed, or older messages were compacted.",
    "pruned_skills": "The note about skills that were left out for length changed.",
    "skills": "The list of skills, or a skill this conversation loaded, changed.",
    "mood": "The agent's personality line changed.",
    "overlay": "The personality or the channel instructions you chose changed.",
    "place_skills": "The skills you set for this channel or chat changed.",
    "agent_notes": "What this agent keeps in its own notes changed.",
    "core_memory": "The curated memory (agent notes and user profile) changed.",
    "project": "The project files in the prompt changed.",
    "live_data": "Live data a plugin added for your message changed.",
    "recall": "Other memories were recalled for your message, and they stand before the conversation.",
    "runtime": "The hub's own notes (its state, the reply language, where figures come from) changed.",
    "second_brain": "Other pages of your notes were found for your message.",
    "approvals": "The note about how you answered this conversation's approvals changed.",
    "history": "Earlier messages of the conversation are not the same any more.",
    "window": "The oldest messages left the context window, so what stands after them moved up.",
    "summary": "Older messages were replaced by a summary, or the summary was written again.",
    "text": "The text that was sent with your message is another one.",
}

_HISTORY_ROW = re.compile(r"(?m)(?=^\[[^\]\r\n]+\]: )")


def _hash() -> Any:
    return hashlib.blake2b(digest_size=8, key=_KEY)


def _mark(text: str) -> bytes:
    digest = _hash()
    digest.update(text.encode("utf-8", "replace"))
    return digest.digest()


@dataclass
class Request:
    """One request as marks. ``repr`` shows its sizes only."""

    agent: str
    model: str
    provider: str
    at: float
    chars: int
    tokens: int
    chain: list[bytes] = field(repr=False)
    parts: list[tuple[str, int, bytes]] = field(repr=False)          # (name, where it ends, its mark)
    rows: list[bytes] = field(repr=False)                            # the conversation, a mark a message
    summarised: bool = False
    view: View | None = field(default=None, repr=False)
    prompt_tokens: int | None = None        # as the provider counted
    cached: int | None = None               # what the provider says it had already
    result: dict = field(default_factory=dict)


@dataclass
class _Session:
    agents: OrderedDict[str, Request] = field(default_factory=OrderedDict)
    last: str = ""
    folds: dict = field(default_factory=dict)
    side: dict = field(default_factory=dict)


_sessions: OrderedDict[str, _Session] = OrderedDict()
_lock = threading.Lock()


def _session(sid: str) -> _Session:
    """The caller holds the lock."""
    row = _sessions.setdefault(sid, _Session())
    _sessions.move_to_end(sid)
    while len(_sessions) > MAX_SESSIONS:
        _sessions.popitem(last=False)
    return row


def forget(sid: str | None = None) -> None:
    """Drop what is kept of one conversation, or of all."""
    from .token_calibration import CALIBRATION

    CALIBRATION.forget(sid)
    with _lock:
        if sid is None:
            _sessions.clear()
        else:
            _sessions.pop(str(sid), None)


# ── what stands in front of the message ──────────────────────────────────────────


@dataclass(frozen=True)
class Built:
    """The blocks one agent's turn text was put together from, in their order. Lives in the turn's
    own context, next to the text itself, and is dropped with it."""

    blocks: tuple[tuple[str, str], ...]
    history: str
    message: str


_built: ContextVar[dict[str, Built] | None] = ContextVar("nerva_prompt_parts", default=None)


def note_built(agent: str, blocks: Iterable[tuple[str, str]], history: str, message: str) -> None:
    rows = tuple((name, text) for name, text in blocks if text)
    _built.set({**(_built.get() or {}), agent: Built(rows, history, message)})


def built_for(agent: str) -> Built | None:
    return (_built.get() or {}).get(agent)


def history_span(prompt: str, built: Built | None) -> tuple[int, int] | None:
    """Where the conversation stands in *prompt*, or None when it is not in it as it was built."""
    if built is None or not built.history:
        return None
    at = prompt.find(f"Context:\n{built.history}\n\nUser: {built.message}")
    return None if at < 0 else (at + 9, at + 9 + len(built.history))


def _system_parts(system: str) -> list[tuple[str, str]]:
    from .operating_prompt import OperatingPrompt
    from .prompt_tiers import split_pruned_notice, strip_clock_lines

    text = str(system or "")
    without_notice, notice = split_pruned_notice(text)
    body, _start, today = strip_clock_lines(without_notice)
    base = strip_clock_lines(system.base)[0] if isinstance(system, OperatingPrompt) else body
    # The blank line in front of a part belongs to that part, or the one before it would change too.
    notice_at = len(without_notice) if notice else len(text)
    today_at = len(text[:text.rfind(today, 0, notice_at)].rstrip("\n")) if today else notice_at
    ends = [len(base) if body.startswith(base) else len(body), len(body), today_at, notice_at, len(text)]
    names = ("identity", "guidance", "clock", "date", "pruned_skills")
    return [(name, text[start:end]) for name, start, end in zip(names, [0, *ends], ends, strict=False)]


def _prompt_parts(prompt: str, built: Built | None) -> list[tuple[str, str]]:
    """What stands between two blocks belongs to the second one. The last part is "message" when
    everything in front of it is known, else "text"."""
    if prompt.startswith("[RESUMED FROM CHECKPOINT]"):
        return [("text", prompt)]
    span = history_span(prompt, built)
    until = span[0] if span is not None else len(prompt)
    parts: list[tuple[str, str]] = []
    at = 0
    said = prompt.find("User said: ", 0, until)
    if said > 0:
        parts.append(("skills", prompt[:said]))
        at = said
    for name, text in built.blocks if built is not None else ():
        found = prompt.find(text, at, until)
        if found >= 0:
            parts.append((name, prompt[at:found + len(text)]))
            at = found + len(text)
    if span is not None:
        parts.append(("history", prompt[at:span[1]]))
        at = span[1]
    known = built is not None and (span is not None or not built.history)
    return [*parts, ("message" if known else "text", prompt[at:])]


def _read(agent: str, model: str, provider: str, system: str, prompt: str, tools: Any,
          built: Built | None) -> Request:
    from .foreign_history import REFERENCE_ONLY
    from .llm.tokenizer import estimate_tokens

    listed = json.dumps(tools, sort_keys=True, default=str, ensure_ascii=False) if tools else ""
    named = [("tools", listed), *_system_parts(system), *_prompt_parts(prompt, built)]
    whole = "".join(text for _name, text in named)
    digest, chain = _hash(), []
    for at in range(0, min(len(whole), MAX_CHARS) // BLOCK * BLOCK, BLOCK):
        digest.update(whole[at:at + BLOCK].encode("utf-8", "replace"))
        chain.append(digest.copy().digest())
    parts, end = [], 0
    for name, text in named:
        end += len(text)
        if text:
            parts.append((name, end, _mark(text)))
    span = history_span(prompt, built)
    history = prompt[span[0]:span[1]] if span is not None else ""
    return Request(agent, model, provider, time.time(), len(whole), estimate_tokens(whole) if whole else 0,
                   chain, parts, [_mark(row.rstrip("\n")) for row in _HISTORY_ROW.split(history) if row.strip()],
                   summarised=REFERENCE_ONLY in history or "<untrusted-history-summary>" in history)


# ── the comparison ───────────────────────────────────────────────────────────────


def _shared_blocks(one: Request, two: Request) -> int:
    count = 0
    for left, right in zip(one.chain, two.chain, strict=False):
        if left != right:
            break
        count += 1
    return count


def _history_reason(before: Request, now: Request) -> str:
    if now.rows[:len(before.rows)] == before.rows:
        return "none"
    if now.summarised or before.summarised:
        return "summary"
    if any(before.rows[start:] == now.rows[:len(before.rows) - start] for start in range(1, len(before.rows))):
        return "window"
    return "history"


def _changed(before: Request, now: Request) -> str:
    """The first part of *now* that is not what *before* had in its place."""
    if (before.model, before.provider) != (now.model, now.provider):
        return "model"
    if before.agent != now.agent:
        return "agent"
    at = next((index for index, (old, new) in enumerate(zip(before.parts, now.parts, strict=False))
               if (old[0], old[2]) != (new[0], new[2])), min(len(before.parts), len(now.parts)))
    old, new = ([part[0] for part in request.parts[at:]] for request in (before, now))
    if not old or not new:
        return "none"
    # A block that was there and is not now, or the other way round, is the one that changed.
    name = old[0] if new[0] != old[0] and new[0] in old else new[0]
    if name == "history":
        return _history_reason(before, now)
    return "none" if name == "message" else name


def compare(before: Request | None, now: Request) -> dict:
    """How much of *now* began like *before*, and why it was not more. Numbers and names, no text."""
    if before is None:
        reused, reason = 0, "first"
    else:
        reason = _changed(before, now)
        blocks = 0 if reason == "model" else _shared_blocks(before, now)
        reused = round(now.tokens * min(1.0, blocks * BLOCK / now.chars)) if now.chars else 0
    says = REASONS[reason]
    gap = now.at - before.at if before is not None else 0
    kept = KEPT_SECONDS.get(now.provider)
    if reused and kept and gap > kept:
        says += f" {int(gap // 60)} minutes had passed, though, and Anthropic keeps a prompt for {kept // 60} minutes."
    return {"agent": now.agent, "model": now.model, "at": now.at, "prompt_tokens": now.tokens,
            "same_tokens": reused, "changed": reason, "says": says}


async def observe(sid: str | None, agent: str, *, model: str, backend: Any, system: str, prompt: str,
                  tools: Any = None) -> Request | None:
    """Keep the marks of a request that is about to be sent, compared with the one before it.
    Never raises: a turn does not end because of its diagnosis."""
    from .autonomy.jobs_guard import in_job_turn

    built = built_for(agent)
    # Only the conversation's own turns: a job or a sub-agent runs beside it with another text.
    if not sid or built is None or built.message not in prompt or in_job_turn():
        return None
    provider = str(getattr(getattr(native(backend), "profile", None), "id", "") or "")
    try:
        if len(prompt) + len(system) > INLINE_CHARS:
            return await asyncio.to_thread(_observe, str(sid), str(agent), str(model or ""), provider, system, prompt,
                                           tools)
        return _observe(str(sid), str(agent), str(model or ""), provider, system, prompt, tools)
    except Exception:  # noqa: BLE001
        logger.debug("a request was not compared", exc_info=True)
        return None


def native(backend: Any) -> Any:
    """The adapter behind the guardrails, or *backend* itself."""
    from .security.guardrails import GuardrailsEngine

    return backend._backend if type(backend) is GuardrailsEngine else backend


def _observe(sid: str, agent: str, model: str, provider: str, system: str, prompt: str, tools: Any) -> Request:
    now = _read(agent, model, provider, system, prompt, tools, built_for(agent))
    now.view = View(prompt)
    with _lock:
        row = _session(sid)
        before = row.agents.pop(agent, None) or row.agents.get(row.last)
        now.result = compare(before, now)
        row.agents[agent] = now
        row.last, row.folds = agent, {}
        while len(row.agents) > MAX_AGENTS:
            row.agents.popitem(last=False)
    return now


def note_usage(request: Request | None, usage: Any) -> None:
    """What the provider counted for *request*, when it did."""
    if request is None or request.prompt_tokens is not None:
        return
    counts = [getattr(usage, key, 0) for key in ("input_tokens", "cache_read", "cache_write")]
    if any(type(count) is not int or count < 0 for count in counts) or not sum(counts):
        return
    cached = counts[1] or getattr(usage, "observed_cache_read", None)
    request.prompt_tokens = sum(counts)
    request.cached = cached if type(cached) is int and 0 <= cached <= request.prompt_tokens else None


def answered_by(sid: str | None, agent: str, model: str) -> None:
    """Another model of the owner's list answered in the end; the next request is compared with that."""
    with _lock:
        row = _sessions.get(str(sid))
        request = row.agents.get(agent) if row is not None else None
        if request is not None and request.model != model:
            request.model, request.provider, request.prompt_tokens, request.cached = str(model), "", None, None


def note_folds(sid: str | None, folded: int, readable: int) -> None:
    """Older tool results of the running turn were shortened; *readable* of them can be read whole again."""
    if not sid or folded < 1:
        return
    with _lock:
        row = _session(str(sid)).folds
        row["folded"], row["readable"] = row.get("folded", 0) + folded, row.get("readable", 0) + readable


def last_request(sid: str) -> Request | None:
    with _lock:
        row = _sessions.get(str(sid))
        return row.agents.get(row.last) if row is not None else None


def last_folds(sid: str) -> dict:
    with _lock:
        row = _sessions.get(str(sid))
        return dict(row.folds) if row is not None else {}


# ── a question beside the conversation (H669) ────────────────────────────────────


def shared_tokens(sid: str, *, model: str, system: str, prompt: str) -> tuple[int, int]:
    """``(tokens that begin like the conversation's last request, tokens in all)`` of a request that
    is not one of its turns. Nothing is kept."""
    before = last_request(sid)
    now = _read(before.agent if before else "", model, before.provider if before else "", system, prompt, None, None)
    if before is None or before.model != model or not now.chars:
        return 0, now.tokens
    return round(now.tokens * min(1.0, _shared_blocks(before, now) * BLOCK / now.chars)), now.tokens


def note_side(sid: str, row: dict) -> None:
    with _lock:
        _session(str(sid)).side = dict(row)


def last_side(sid: str) -> dict:
    with _lock:
        row = _sessions.get(str(sid))
        return dict(row.side) if row is not None else {}

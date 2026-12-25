"""H669: a side question asked as the continuation of the conversation's last request.

``/btw`` answers beside the conversation. Asked as a transcript, its request shares nothing with what
the model just read, so a local model reads the whole conversation again before it answers. When the
last request of the conversation went to the same local model, this module puts the side question
after the very same bytes instead: the same system prompt, the same message with everything that
stood in front of it, and then what the request did not show (earlier messages, the reply, anything
said since) and the question.

That needs the text of the last request. It is held in this process only, for the newest request of
at most :data:`MAX_KEPT` conversations and at most :data:`KEEP_SECONDS`; it is never written or
logged, and it goes when the conversation is cleared or deleted. It is used only when

* the owner asks, on the kind of channel the request came from;
* the request read no private notes, held no recalled memory (each message looks that up anew) and
  offered no tools (a side question never does, and a list of tools stands before everything else);
* the curated memory in it is the one the next message would be sent with;
* the conversation still holds, word for word, every message the request showed, so nothing that
  was taken back, edited or summarised comes up again;
* masking credentials and personal data would change nothing in it;
* it fits the model's window together with all of the rest.

Otherwise the redacted transcript is asked, as before, and :func:`note` records which of the
:data:`WHY` it was.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass, field
from itertools import count
from typing import Any

from . import prompt_prefix

logger = logging.getLogger("jarvis.side_fork")

MAX_KEPT = 16
MAX_KEPT_CHARS = 480_000
KEEP_SECONDS = 1800.0

WHY = {
    "continued": "it went after the same text as the last message here",
    "nothing_kept": "the last message here got no answer, or was over half an hour ago or before Nerva started",
    "tools": "the last message offered the model tools, and a side question offers none",
    "elsewhere": "the last message went to another kind of model server than side questions use",
    "private": "the last request held recalled memories or private notes",
    "not_as_built": "the last request was not put together from the conversation in the usual way",
    "not_owner": "only the owner's own question continues a request",
    "other_model": "side questions use another model than the last message here",
    "memory": "the curated memory changed since the last request",
    "summarised": "older messages went with the last request as a summary",
    "imported": "the last request held imported messages",
    "changed": "the conversation is not what the last request showed any more",
    "masked": "the last request held a credential or personal data that is masked for a side question",
    "too_long": "the last request and the rest of the conversation do not fit this model together",
}

INSTRUCTIONS = (
    "Now one side question about this conversation. Answer it from the conversation only, briefly and "
    "plainly; if it does not say, say so. Do not continue the conversation, use no tool, hand nothing over "
    "to another agent and propose nothing to learn."
)


@dataclass(frozen=True)
class Kept:
    """The last request of one conversation. ``repr`` shows none of its text."""

    backend: Any = field(repr=False)
    model: str
    system: str = field(repr=False)
    prompt: str = field(repr=False)
    history: str = field(repr=False)
    message: str = field(repr=False)
    core_memory: str = field(repr=False)
    channel: str
    at: float


#: By conversation: a number of its own, and the last answered request or the :data:`WHY` it cannot be continued.
_kept: OrderedDict[str, tuple[int, Kept | str]] = OrderedDict()
_numbers = count(1)
_lock = threading.Lock()
#: The request this answer is being made from, until it is known that it was answered.
_sent: ContextVar[list | None] = ContextVar("nerva_side_fork_sent", default=None)


@contextmanager
def capture():
    """Around the making of one answer; :func:`sent` and :func:`answered` belong inside."""
    held: list = []
    token = _sent.set(held)
    try:
        yield
    finally:
        held.clear()            # a task started meanwhile has its own reference to the list
        _sent.reset(token)


def sent(agent: str, backend: Any, model: str, system: str, prompt: str) -> None:
    """The text request that goes out now. A later one of the same answer takes its place."""
    held = _sent.get()
    if held is None:
        return
    held.clear()
    try:
        held.append(_taken(agent, backend, model, system, prompt))
    except Exception:  # noqa: BLE001 — a turn never ends because of a question nobody asked yet
        logger.debug("a request was not kept for a side question", exc_info=True)


def with_tools() -> None:
    """This answer is made in the tool loop, so there is no request a side question could continue."""
    held = _sent.get()
    if held is not None:
        held[:] = ["tools"]


def _taken(agent: str, backend: Any, model: str, system: str, prompt: str) -> Kept | str:
    """The request, or which of :data:`WHY` keeps it from being continued."""
    from .autonomy.jobs_guard import in_job_turn
    from .llm.base import LMStudioBackend, OllamaBackend
    from .memory import turn_tools
    from .orchestrator import current_principal
    from .security.rag_guard import strip_egress_memory_fences

    built = prompt_prefix.built_for(agent)
    adapter = prompt_prefix.native(backend)
    span = prompt_prefix.history_span(prompt, built)
    if type(adapter) not in (LMStudioBackend, OllamaBackend):
        return "elsewhere"
    if turn_tools.private() or turn_tools.held_read() or strip_egress_memory_fences(prompt) != prompt:
        return "private"
    if (in_job_turn() or built is None or built.history and span is None or built.message not in prompt
            or prompt.startswith("[RESUMED FROM CHECKPOINT]")):
        return "not_as_built"
    if len(system) + len(prompt) > MAX_KEPT_CHARS:
        return "too_long"
    core = next((text for name, text in built.blocks if name == "core_memory"), "")
    return Kept(adapter, model, str(system), str(prompt), built.history, built.message, core,
                current_principal().channel, time.monotonic())


def answered(sid: str | None, response: Any, *, by_another: bool) -> None:
    """The answer is here. Kept is the request it came from: not one that failed, or that another
    model of the owner's list answered in the end (*by_another*)."""
    from .llm.base import THINKING_EXHAUSTED_REPLY, is_backend_failure_reply

    held = _sent.get()
    if held is None or not sid:
        return
    failed = (not isinstance(response, str) or not response.strip()
              or response == THINKING_EXHAUSTED_REPLY or is_backend_failure_reply(response.lstrip()))
    with _lock:
        _kept.pop(str(sid), None)
        if not held or failed:
            return
        number = next(_numbers)
        _kept[str(sid)] = number, "other_model" if by_another else held[-1]
        while len(_kept) > MAX_KEPT:
            _kept.popitem(last=False)
    try:
        # Neither the timer nor the context it runs in may hold the text: it outlives a clear.
        asyncio.get_running_loop().call_later(KEEP_SECONDS, _expire, str(sid), number, context=Context())
    except RuntimeError:
        forget(sid)             # nothing would drop it in time


def _expire(sid: str, number: int) -> None:
    with _lock:
        if sid in _kept and _kept[sid][0] == number:
            del _kept[sid]


def forget(sid: str | None = None) -> None:
    with _lock:
        if sid is None:
            _kept.clear()
        else:
            _kept.pop(str(sid), None)


@dataclass(frozen=True)
class Fork:
    system: str = field(repr=False)
    prompt: str = field(repr=False)


#: How a message starts in a request (``foreign_history.render_turn``), with or without its time.
_SPEAKER = re.compile(r"(?:^|(?<=\n))\[([^\]\n·]{1,64}?)(?: · [^\]\n]{1,64})?\]: \Z")


def _shown(rows: list[dict], kept: Kept) -> tuple[int, int] | None:
    """``(first, message)``: the rows ``first:message`` are the conversation the request showed and
    ``message`` is what it answered. None when the conversation does not have them so any more."""
    for at in range(len(rows) - 1, -1, -1):
        row = rows[at]
        if row.get("role") != "user" or not str(row.get("content") or "").strip():
            continue
        said = str(row["content"])
        if kept.message != said and not kept.message.startswith(said + "\n\n"):
            continue            # what follows a message is its attachments and the time it was sent
        rest = kept.history
        first = at
        while rest and first:
            earlier = rows[first - 1]
            content = str(earlier.get("content") or "")
            speaker = _SPEAKER.search(rest[:len(rest) - len(content)]) if rest.endswith(content) else None
            if speaker is None or speaker[1] != str(earlier.get("agent_id") or earlier.get("role")):
                break
            rest = rest[:speaker.start()].removesuffix("\n")
            first -= 1
        if not rest and (first < at or not kept.history):
            return first, at
    return None


def continued(sid: str, rows: list[dict], *, owner: bool, channel: str, backend: Any, model: str, question: str,
              core_memory: str, budget: int, redact: Callable[..., str],
              transcript: Callable[[Iterable[dict]], str]) -> tuple[Fork | None, str]:
    """The side question after the last request's own text, or None and why not (a :data:`WHY`).
    *transcript* writes rows as the redacted lines a side question reads."""
    with _lock:
        _number, kept = _kept.get(str(sid), (0, None))
    if isinstance(kept, str):
        return None, kept
    if kept is None or time.monotonic() - kept.at > KEEP_SECONDS:
        return None, "nothing_kept"
    if not owner or channel != kept.channel:
        return None, "not_owner"
    if backend is not kept.backend or model != kept.model:
        return None, "other_model"
    if core_memory != kept.core_memory:
        return None, "memory"
    from .foreign_history import REFERENCE_ONLY

    if REFERENCE_ONLY in kept.history or "<untrusted-history-summary>" in kept.history:
        return None, "summarised"
    if "<untrusted-history-data role=" in kept.history:
        return None, "imported"
    place = _shown(rows, kept)
    if place is None:
        return None, "changed"
    if len(kept.system) + len(kept.prompt) >= budget:
        return None, "too_long"
    for text in (kept.system, kept.prompt):
        if redact(text, limit=len(text) + 1) != " ".join(text.split()):
            return None, "masked"
    first, at = place
    before, since = transcript(rows[:first]), transcript(rows[at + 1:])
    parts = [kept.prompt, "---"]
    if before:
        parts.append(f"Said in this conversation before the messages above:\n{before}")
    if since:
        parts.append(f"Said after the message above:\n{since}")
    parts.append(f"{INSTRUCTIONS}\nSide question: {question}")
    prompt = "\n\n".join(parts)
    if len(kept.system) + len(prompt) > budget:
        return None, "too_long"
    return Fork(kept.system, prompt), "continued"


def note(sid: str, mode: str, why: str, *, model: str, system: str, prompt: str, transcript_prompt: str,
         transcript_system: str, usage: dict) -> None:
    """What one answered side question shared with the last request, beside what the other way of
    asking would have. Numbers only, and never a reason for the answer to fail."""
    try:
        same, tokens = prompt_prefix.shared_tokens(sid, model=model, system=system, prompt=prompt)
        cached = usage.get("cache_read_tokens")
        row = {"at": time.time(), "mode": mode, "why": why, "says": WHY[why], "same_tokens": same,
               "prompt_tokens": tokens, "cached_tokens": cached if type(cached) is int else None}
        if mode == "continued":
            other = prompt_prefix.shared_tokens(sid, model=model, system=transcript_system, prompt=transcript_prompt)
            row["as_transcript"] = {"same_tokens": other[0], "prompt_tokens": other[1]}
        prompt_prefix.note_side(sid, row)
    except Exception:  # noqa: BLE001
        logger.debug("a side question was not compared", exc_info=True)

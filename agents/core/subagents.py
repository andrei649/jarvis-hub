"""
subagents.py — H20.6 Dynamic sub-agent delegation (+ steerable workers).

Extends the author-defined parallelism of the WorkflowEngine (H5.6) to
**agent-initiated** spawning: at runtime an agent can delegate a piece of work to
an **isolated** sub-agent (its own session), **concurrently**, under a
configurable **cap** (the gate — an agent can't fork unbounded work). Each
sub-agent runs through an INJECTABLE runner (the orchestrator's dispatch in
prod; a stub offline), so the governance/isolation layer is offline-testable.

Company-mode additions (co-subagent-steer):

* **steer / stop** — a running child has a per-spawn :class:`SteerChannel`
  inbox. Runners that accept a ``steer`` kwarg receive it (additive contract,
  like ``blocked``); ``stop()`` cancels the child task. Steer messages carry a
  declared *origin* (``user`` from the guarded HTTP surface, ``agent`` for
  inter-agent messages) and are **never** an approval — see :meth:`decide`.
* **typed output** — ``spawn(..., output_schema=...)`` validates the runner's
  result with :func:`validate_output` (type / required / enum only, no new
  dependency); a violation surfaces as a ``failed`` spawn, not a silent pass.
* **cost per delegation** — tokens/cost are attributed per spawn from the
  runner's ``usage`` or, failing that, from the child's own requests
  (``subagent_budget``, H608), which also hold it to limits of its own.
* **spawn persistence (observability only)** — finished spawn records are
  appended to ``data_path("subagents", "spawns.jsonl")`` when the
  ``JARVIS_SUBAGENT_SPAWN_LOG`` flag is on (default off). Nothing is replayed
  from it: sub-agents remain NOT the company unit — child queue rows are.

Per-child API settings and honest failure (H681):

* **model / provider / overrides** — ``spawn(..., model=, provider=, overrides=)``
  runs the child inside ``selection_scope`` (the job pin's validation and router
  enforcement) and ``request_overrides_scope`` (``max_tokens``, ``temperature``,
  ``extra_body``, bounded). Precedence: an explicit pin, then the injected
  ``selection_defaults`` (``autonomy.subagent_model`` / ``autonomy.subagent_provider``
  in prod), then the parent's own route; the record's ``selection.source`` says which.
  An invalid selection is refused before anything is spent. Runners that accept a
  ``selection`` kwarg receive the resolved selection (additive, like ``steer``).
* **failure honesty** — a runner raising :class:`SubAgentProviderError`, or answering
  a blank ``output``, is recorded ``failed`` with ``error: provider_failed``, never
  ``done``.
* **batch** — :meth:`SubAgentManager.spawn_batch` runs up to ``BATCH_MAX`` children
  within the free slots and returns one ``subagent_model_rejected`` notice when every
  child failed because the provider does not know the model the setting chose.

The one spawn gate (H400). Every child starts in :meth:`SubAgentManager.spawn` — the
owner routes, the batch and the model's ``delegate_task`` tool all end there — and a
spawn is admitted under one lock that also serialises the pause writer:

* **emergency stop / spawn pause** — while the install's ESTOP is engaged, the kill
  switch is halted, or the owner paused spawning (a sentinel file in the data root, so
  a pause survives a restart), no new child starts. Running children are left alone:
  both switches stop *new* work only. A state that cannot be read counts as stopped.
* **caps** — depth and concurrency are checked and the slot is taken in the same
  critical section; a child's depth comes from the spawn it is running in (a context
  variable the manager sets), never from a caller's argument.
* **per-child timeout** — a child that outruns ``child_timeout`` is cancelled, and its
  slot is released only when its task has actually ended.
* **tools** — a child's tool allowlist is the registered tools (or, for a spawn made
  from a model turn, the tools that turn was offered) minus the tools the blocked
  capabilities stand for (:func:`child_tool_allowlist`); it is recorded on the spawn
  and handed to runners that accept a ``tools`` kwarg.
* **batch quality gate** — a batch with a placeholder goal (``todo``, ``task 3``), an
  unexpanded template marker, or (two or more tasks) a goal under ten characters is
  refused before any child starts.
* **typed answer** — ``answer_schema`` validates the JSON in the child's *text* on the
  parent's side; the child's text is data, never instructions.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import re
import threading
import time
import uuid
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from . import subagent_approvals, subagent_budget, subagent_delivery, subagent_files
from .env_config import env_flag
from .estop import SPAWN_PAUSE_SENTINEL
from .iteration_budget import IterationBudget, TurnBudget, budget_scope, time_for
from .security.log_redaction import scrub_record
from .security.store_scrub import scrub_stored_text
from .subagent_delivery import was_interrupted
from .tool_rpc import bind_sync_thread_sink, current_tool_turn, reset_sync_thread_sink
from .turn_approvals import child_approvals
from .whole_text import whole_text

logger = logging.getLogger("jarvis.subagents")

# Capabilities a sub-agent must NOT exercise, regardless of what the runner can
# do. Adapted from hermes-agent `DELEGATE_BLOCKED_TOOLS` (Nous Research, MIT):
# no recursive delegation, no writes to shared memory cores, no outbound
# channel sends, no skill authoring, no user clarification round-trips. The
# list is recorded on every spawn and handed to runners that accept a
# `blocked` kwarg; runners that don't are unchanged (additive contract).
DELEGATE_BLOCKED_CAPABILITIES = frozenset({
    "delegate", "memory_write", "channel_send", "skill_manage", "clarify",
})

# H400 — the model-facing tools each blocked capability stands for. The capability list
# above is what a spawn records; this is what enforces it for a runner that reaches
# tools by name (the production runner narrows the child's turn to the allowlist with
# ``job_toolsets.toolset_scope``, which both the offer and ``ToolRPCServer.handle``
# honour). ``cronjob`` sits under ``delegate``: a child that schedules a job starts work
# that outlives it. The board tools are withheld by prefix (Hermes strips ``kanban``
# from every child; ``kanban.runtime.delegate_scope`` withholds them as well).
BLOCKED_CAPABILITY_TOOLS: dict[str, tuple[str, ...]] = {
    "delegate": ("delegate_task", "cronjob", "outside_agent"),
    "memory_write": ("memory",),
    "channel_send": ("speak", "channel_send"),
    "skill_manage": ("skill_propose",),
    "clarify": ("clarify", "request_secret"),
}
BLOCKED_TOOL_PREFIXES: tuple[str, ...] = ("kanban_",)


def blocked_tool_names(blocked: Iterable[str], names: Iterable[str]) -> frozenset:
    """The tools in *names* a child with the *blocked* capabilities may not call."""
    denied = {tool for capability in blocked for tool in BLOCKED_CAPABILITY_TOOLS.get(capability, ())}
    return frozenset(name for name in names
                     if name in denied or name.startswith(BLOCKED_TOOL_PREFIXES))


def child_tool_allowlist(registered: Iterable[str], parent_offer: Optional[Iterable[str]],
                         blocked: Iterable[str]) -> frozenset:
    """A child's tools: the registered ones its parent holds, minus the blocked ones.

    *parent_offer* is the set a model turn was offered (``None`` for a spawn made
    outside any turn: then the registry is the bound, and the child's own tool profile
    narrows it). The result is a subset of both — a child never gains a tool."""
    names = frozenset(str(name) for name in registered)
    if parent_offer is not None:
        names &= frozenset(str(name) for name in parent_offer)
    return names - blocked_tool_names(blocked, names)


# The spawn the code in flight is running in (set by the manager around a child's run),
# or None. A child's own spawns are attributed to it from here, so depth is counted from
# what is running and not from what a caller says about itself.
_CURRENT_SPAWN: ContextVar[Optional[str]] = ContextVar("nerva_current_spawn", default=None)


def current_spawn_id() -> Optional[str]:
    """The id of the sub-agent spawn this code runs in, or None outside one."""
    return _CURRENT_SPAWN.get()


# H400 review (M2): which delegation the code in flight belongs to — the spawn, the agent
# that delegated, the model turn it delegated from and the goal it was given — so an
# approval a child asks for says, on the card, that a sub-agent asked and for what.
_CURRENT_DELEGATION: ContextVar[Optional[dict]] = ContextVar("nerva_current_delegation", default=None)
DELEGATION_GOAL_CHARS = 80


def current_delegation() -> Optional[dict]:
    """``{"spawn_id", "parent", "turn", "goal"}`` inside a sub-agent, else None. A copy."""
    found = _CURRENT_DELEGATION.get()
    return dict(found) if found else None


def card_safe(text: object) -> str:
    """Text that came from a model (a delegated goal) made safe to sit beside the action an
    approval card names: no control, format, separator, surrogate or private-use character
    (ANSI escapes, bidi overrides, zero-width marks), no bracket that could fake the end of
    the attribution, whitespace collapsed (second H400 review, B-1)."""
    import unicodedata

    kept = []
    for char in str(text or ""):
        if unicodedata.category(char) in {"Cc", "Cf", "Zl", "Zp", "Cs", "Co"}:
            kept.append(" ")
        elif char in "[]":
            kept.append("(" if char == "[" else ")")
        else:
            kept.append(char)
    return " ".join("".join(kept).split())


def delegation_label(delegation: Optional[dict]) -> str:
    """One bounded line for an approval card: who asked, on whose behalf, for what. Every
    part is passed through :func:`card_safe`; the card puts it AFTER the action's own
    title, so model-written text can never stand where the action is named."""
    if not delegation:
        return ""
    goal = card_safe(delegation.get("goal"))
    if len(goal) > DELEGATION_GOAL_CHARS:
        goal = goal[: DELEGATION_GOAL_CHARS - 1] + "…"
    spawn = card_safe(delegation.get("spawn_id") or "?")[:80]
    parent = card_safe(delegation.get("parent") or "?")[:64]
    return f"asked by sub-agent {spawn} of {parent}: {goal}"


def delegated_title(title: str) -> str:
    """*title* as the card will show it when a sub-agent asks (H287). An intake that takes
    its own kernel decision asks for it on this title: the queue refuses a decision that was
    made about another one. Applying it twice changes nothing."""
    label = delegation_label(current_delegation())
    suffix = f" — {label}"
    return title if not label or title.endswith(suffix) else title + suffix


# Declared provenance of a steer message. `user` = the guarded HTTP surface
# (an operator typing at a running worker); `agent` = another agent / the
# parent talking to its child. Neither is an approval — approvals only ever
# come from a human decision on a queue row (worker.apply_decision).
STEER_ORIGINS = frozenset({"user", "agent"})
STEER_MAX_CHARS = 4000

# Default-off persistence flag (observability only).
SPAWN_LOG_ENV = "JARVIS_SUBAGENT_SPAWN_LOG"

# H486: spawns one tool-loop turn may make (Hermes: 50 delegate_task calls per turn),
# the shipped value of ``llm.tool_loop_subagent_spawn_cap``; and how many finished
# turns' counts are kept before the oldest is dropped.
DEFAULT_TURN_SPAWN_CAP = 50
TURN_SPAWN_HISTORY = 64

# H400 — the per-child wall clock (``autonomy.subagent_timeout_seconds`` in prod). There
# is no "off": an unreadable value is the shipped one and every value is clamped.
DEFAULT_CHILD_TIMEOUT_SECONDS = 300.0
CHILD_TIMEOUT_MIN_SECONDS = 5.0
CHILD_TIMEOUT_MAX_SECONDS = 3600.0
# How long a cancelled child is waited for before its caller is answered. A child that
# has not ended by then keeps its slot until it does (`stopping`, never a freed slot).
UNWIND_GRACE_SECONDS = 5.0

#: H421: the kind of a run that another program does in its own agent loop.
RUNTIME_KIND = "runtime"

# H400 — the spawn pause: a sentinel file, so a pause outlives a restart. Its body is
# optional JSON; a file that cannot be read still pauses.
PAUSE_SENTINEL = SPAWN_PAUSE_SENTINEL
PAUSE_REASON_MAX = 200
# Why a spawn is refused when new spawns are stopped (as opposed to a cap being full).
HALT_REASONS = frozenset({"estop_engaged", "kill_switch_halted", "halt_state_unknown", "spawn_paused"})

# H400 — the batch quality gate (Hermes ``_validate_batch_tasks``).
_PLACEHOLDER_GOAL = re.compile(r"(todo|task\s*\d+)", re.IGNORECASE)
_TEMPLATE_MARKER = re.compile(
    r"<[A-Za-z][A-Za-z0-9]*(?:[ _-][A-Za-z0-9]+)+>|\{[A-Za-z][A-Za-z0-9]*(?:[ _-][A-Za-z0-9]+)+\}")
MIN_BATCH_GOAL_CHARS = 10

# H400 (B1) — what a record says when its outcome could not be recorded: fixed text,
# never the child's.
ANSWER_UNCHECKED = {"error": "answer_unchecked",
                    "detail": "the sub-agent's answer could not be checked and was discarded"}

# H400 — a typed answer: the schema a child's JSON answer must satisfy, bounded.
ANSWER_SCHEMA_MAX_BYTES = 8192
ANSWER_SCHEMA_MAX_DEPTH = 8
CONTEXT_MAX_CHARS = 8000

# Spawn lifecycle. `stopping` is the window between stop() (or a timeout) and the child
# task unwinding; every other move is a terminal write.
SPAWN_TRANSITIONS: dict[str, frozenset] = {
    "running": frozenset({"done", "failed", "stopping", "stopped", "waiting"}),
    # H491: its run is over and its slot is free; it goes on, in a run of its own, when the
    # owner has decided what it asked for (`resumed`), or is stopped before that.
    "waiting": frozenset({"resumed", "stopped", "failed", "done"}),
    "resumed": frozenset(),
    "stopping": frozenset({"stopped", "failed", "done"}),
    "done": frozenset(),
    "failed": frozenset(),
    "stopped": frozenset(),
}
TERMINAL_STATUSES = frozenset({"done", "failed", "stopped"})
#: Statuses in which a run has ended and is settled (its row, its tree, its log line).
ENDED_STATUSES = TERMINAL_STATUSES | {"waiting"}

# JSON-schema-ish type names the validator understands (no external dependency).
_TYPE_CHECKS: dict[str, Callable[[Any], bool]] = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


# H681 — the settings a child's model comes from when its spawn names none.
SUBAGENT_MODEL_SETTING = "autonomy.subagent_model"
SUBAGENT_PROVIDER_SETTING = "autonomy.subagent_provider"
BATCH_MAX = 16
DETAIL_MAX = 500
_BATCH_ITEM_KEYS = frozenset({"task", "agent", "output_schema", "model", "provider", "overrides",
                              "context", "answer_schema", "limits"})
# The row's rule for a provider's own words: a model phrase, then the failure.
_MODEL_MISSING_PHRASE = re.compile(r"model.*(not found|does not exist|unknown)", re.IGNORECASE)


class SubAgentProviderError(RuntimeError):
    """The child's model call failed: *detail* is what the turn answered (or why it never
    ran); *failures* are what the backends noted (``ProviderFailure`` or dicts)."""

    #: The word for it in the child's result.
    error = "provider_failed"

    def __init__(self, detail: str, failures: Any = ()) -> None:
        super().__init__(str(detail))
        self.detail = str(detail)
        self.failures = list(failures or ())


def _failure_dict(item: Any) -> Optional[dict]:
    if hasattr(item, "as_dict"):
        try:
            return item.as_dict()
        except Exception:
            return None
    return dict(item) if isinstance(item, dict) else None


def _names_model(text: str, model: str) -> bool:
    """*model* appears in *text* as a whole name (``foo`` is not in ``foo-large``)."""
    edge = r"[\w.:/@+-]"
    return re.search(rf"(?<!{edge}){re.escape(model)}(?!{edge})", text) is not None


def _rejected_for(result: Any, model: str) -> bool:
    """Whether a failed child's result says the provider does not know *model*."""
    if not isinstance(result, dict) or result.get("error") != "provider_failed":
        return False
    failures = [f for f in (result.get("failures") or []) if isinstance(f, dict)]
    if failures:
        # A backend may name the model without its vendor prefix (Gemini is asked for
        # "gemini-2.5-pro" when the setting says "google/gemini-2.5-pro").
        names = {model, model.rsplit("/", 1)[-1]}
        return all(f.get("kind") == "model_not_found" and f.get("model") in names for f in failures)
    detail = str(result.get("detail") or "")
    return bool(_MODEL_MISSING_PHRASE.search(detail)) and _names_model(detail, model)


class NullRunner:
    """Offline default — echoes the task without a real agent."""

    async def __call__(self, task: str, session_id: str, agent: str) -> dict:
        return {"output": f"[stub:{agent or 'sub'}] {task}", "session_id": session_id}


def _runner_accepts(runner, name: str) -> bool:
    """Whether the injected runner declares kwarg *name* (additive opt-in)."""
    try:
        if inspect.isfunction(runner) or inspect.ismethod(runner):
            target = runner
        elif callable(runner):
            target = runner.__call__
        else:
            target = runner
        params = inspect.signature(target).parameters
        return name in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        return False


def _runner_accepts_blocked(runner) -> bool:
    """Whether the injected runner declares a `blocked` kwarg (additive opt-in)."""
    return _runner_accepts(runner, "blocked")


@dataclass(frozen=True)
class SteerMessage:
    """One steer delivered to a running child. Immutable, origin-validated."""

    spawn_id: str
    text: str
    origin: str = "user"
    ts: float = field(default_factory=time.time)

    def __post_init__(self) -> None:
        if not isinstance(self.spawn_id, str) or not self.spawn_id:
            raise ValueError("steer requires a spawn_id")
        if not isinstance(self.text, str) or not self.text.strip():
            raise ValueError("steer text must be a non-empty string")
        if len(self.text) > STEER_MAX_CHARS:
            raise ValueError(f"steer text exceeds {STEER_MAX_CHARS} chars")
        if self.origin not in STEER_ORIGINS:
            raise ValueError(f"steer origin must be one of {sorted(STEER_ORIGINS)}")

    def to_dict(self) -> dict:
        # `can_approve` is a hard-coded False on purpose: a runner reading its
        # inbox can never mistake a steer for a human decision.
        return {"spawn_id": self.spawn_id, "text": self.text, "origin": self.origin,
                "ts": self.ts, "can_approve": False}


class SteerChannel:
    """Per-spawn inbox handed to runners that accept a ``steer`` kwarg.

    A runner drains it with :meth:`poll` (non-blocking) between its own steps,
    or awaits :meth:`get` when it wants to block for guidance. ``stop_requested``
    flips when the manager begins cancelling the child, so a cooperative runner
    can wind down before the CancelledError lands."""

    def __init__(self, spawn_id: str) -> None:
        from collections import deque

        self.spawn_id = spawn_id
        self._q: asyncio.Queue = asyncio.Queue()
        self._pending = deque()
        self.stop_requested = False
        self.delivered: list[dict] = []
        #: H236: the model requests in flight that a redirect may end, and the newest message that asked for
        #: one (``steering.redirectable``).
        self.requests: set = set()
        self.redirecting: dict | None = None

    def push(self, msg: SteerMessage) -> None:
        item = msg.to_dict()
        self._pending.append(item)
        self._q.put_nowait(item)

    def peek(self, *, max_messages: int = 32) -> list[dict]:
        """Read the FIFO prefix without acknowledging model delivery."""
        from itertools import islice

        if type(max_messages) is not int or max_messages < 1:
            raise ValueError("max_messages must be a positive integer")
        return [dict(item) for item in islice(self._pending, max_messages)]

    def poll(self, *, max_messages: int | None = None) -> list[dict]:
        if max_messages is not None and (type(max_messages) is not int or max_messages < 1):
            raise ValueError("max_messages must be a positive integer")
        out: list[dict] = []
        while max_messages is None or len(out) < max_messages:
            try:
                item = self._q.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._pending.popleft()
            self.delivered.append(item)
            out.append(item)
        return out

    async def get(self, timeout: Optional[float] = None) -> Optional[dict]:
        try:
            if timeout is None:
                item = await self._q.get()
            else:
                item = await asyncio.wait_for(self._q.get(), timeout)
        except TimeoutError:
            return None
        self._pending.popleft()
        self.delivered.append(item)
        return item

    @property
    def pending(self) -> int:
        return self._q.qsize()


#: H400 — bounds on checking a child's answer (B1): a check can never raise, never
#: recurse without bound and never report without bound.
VALIDATE_MAX_DEPTH = 32
VALIDATE_MAX_VIOLATIONS = 50
SCHEMA_UNUSABLE = "$: the output schema could not be applied"


def _shown(value: Any, limit: int = 80) -> str:
    """A bounded ``repr`` for a violation line."""
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001 — a repr that fails is not worth failing for
        text = f"<{type(value).__name__}>"
    return text if len(text) <= limit else text[: limit - 1] + "…"


def validate_output(value: Any, schema: Any, path: str = "$") -> list[str]:
    """Validate *value* against a minimal schema: ``type`` / ``required`` / ``enum``
    (plus nested ``properties`` and ``items``). Returns a list of violations —
    empty means valid. Unknown keywords are ignored; a non-dict schema is a
    single violation rather than an exception.

    H400 (B1): it never raises, whatever JSON the schema and the value are — a
    ``required`` member that is not a property name, an unhashable one, a schema nested
    past ``VALIDATE_MAX_DEPTH``, a value too deep to compare — each is a violation, and
    at most ``VALIDATE_MAX_VIOLATIONS`` are reported."""
    out: list[str] = []
    try:
        _validate(value, schema, path, out, 0)
    except Exception:  # noqa: BLE001 — RecursionError, a comparison that fails, …
        logger.warning("an output schema could not be applied", exc_info=True)
        return [SCHEMA_UNUSABLE]
    return out[:VALIDATE_MAX_VIOLATIONS]


def _validate(value: Any, schema: Any, path: str, out: list, depth: int) -> None:
    if len(out) >= VALIDATE_MAX_VIOLATIONS:
        return
    if depth > VALIDATE_MAX_DEPTH:
        out.append(f"{path}: the schema nests deeper than {VALIDATE_MAX_DEPTH} levels")
        return
    if not isinstance(schema, dict):
        out.append(f"{path}: schema must be an object")
        return
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        checks = [_TYPE_CHECKS.get(t) if isinstance(t, str) else None for t in types]
        if not checks or any(c is None for c in checks):
            out.append(f"{path}: unknown type {_shown(expected)}")
        elif not any(c(value) for c in checks if c is not None):
            out.append(f"{path}: expected type {_shown(expected)}, got {type(value).__name__}")
            return
    enum = schema.get("enum")
    if "enum" in schema:
        if not isinstance(enum, list):
            out.append(f"{path}: enum must be a list")
        elif value not in enum:
            out.append(f"{path}: value {_shown(value)} not in enum {_shown(enum)}")
    required = schema.get("required")
    if required is not None:
        if not isinstance(required, list) or any(not isinstance(key, str) for key in required):
            out.append(f"{path}: required must be a list of property names")
        elif isinstance(value, dict):
            for key in required:
                if key not in value:
                    out.append(f"{path}: missing required property {_shown(key)}")
        else:
            out.append(f"{path}: required properties on non-object")
    props = schema.get("properties")
    if isinstance(props, dict) and isinstance(value, dict):
        for key, sub in props.items():
            if isinstance(key, str) and key in value:
                _validate(value[key], sub, f"{path}.{key}", out, depth + 1)
    items = schema.get("items")
    if isinstance(items, dict) and isinstance(value, list):
        for i, item in enumerate(value):
            if len(out) >= VALIDATE_MAX_VIOLATIONS:
                return
            _validate(item, items, f"{path}[{i}]", out, depth + 1)


def schema_problem(schema: Any, _depth: int = 0) -> Optional[str]:
    """Why *schema* cannot be used as an output schema, or None. Never raises."""
    try:
        return _schema_problem(schema, _depth)
    except Exception:  # noqa: BLE001 — RecursionError on a hostile shape, …
        return "the schema could not be read"


def _schema_problem(schema: Any, _depth: int = 0) -> Optional[str]:
    """Why *schema* cannot be used as an ``answer_schema``, or None. Checked before a
    child is spent on: an object of bounded size and depth whose ``type`` names are
    ones :func:`validate_output` knows and whose ``required`` / ``enum`` /
    ``properties`` / ``items`` have the shapes it reads."""
    if not isinstance(schema, dict):
        return "a schema is a JSON object"
    if _depth == 0:
        try:
            size = len(json.dumps(schema, allow_nan=False))
        except (TypeError, ValueError):
            return "a schema is plain JSON"
        if size > ANSWER_SCHEMA_MAX_BYTES:
            return f"a schema is at most {ANSWER_SCHEMA_MAX_BYTES} bytes"
    if _depth > ANSWER_SCHEMA_MAX_DEPTH:
        return f"a schema nests at most {ANSWER_SCHEMA_MAX_DEPTH} levels"
    expected = schema.get("type")
    if expected is not None:
        types = expected if isinstance(expected, list) else [expected]
        if not types or any(not isinstance(t, str) or t not in _TYPE_CHECKS for t in types):
            return f"unknown type {expected!r}"
    required = schema.get("required")
    if required is not None and (not isinstance(required, list)
                                 or any(not isinstance(key, str) for key in required)):
        return "required is a list of property names"
    if "enum" in schema and not isinstance(schema["enum"], list):
        return "enum is a list"
    props = schema.get("properties")
    if props is not None:
        if not isinstance(props, dict):
            return "properties is an object"
        for sub in props.values():
            problem = _schema_problem(sub, _depth + 1)
            if problem:
                return problem
    if "items" in schema:
        return _schema_problem(schema["items"], _depth + 1)
    return None


#: H400 (B1): the longest answer whose JSON is looked for, and how deep that JSON may nest.
ANSWER_JSON_MAX_CHARS = 200_000
ANSWER_JSON_MAX_DEPTH = 32


def json_depth_exceeds(value: Any, limit: int) -> bool:
    """Whether *value* nests containers deeper than *limit* (iterative: never recurses)."""
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, (dict, list)):
            if depth > limit:
                return True
            children = item.values() if isinstance(item, dict) else item
            stack.extend((child, depth + 1) for child in children)
    return False


def extract_json_candidate(text: Any) -> tuple[bool, Any]:
    """``(found, value)``: the JSON a child answered with. The whole text, the body of a
    leading code fence, or the outermost ``{...}`` / ``[...]`` span is tried in turn.

    H400 (B1): it never raises. An answer over ``ANSWER_JSON_MAX_CHARS`` is not parsed,
    a parse that recurses too deep is no JSON, and a value nesting deeper than
    ``ANSWER_JSON_MAX_DEPTH`` is not returned (the caller checks, renders and logs it,
    and each of those walks it)."""
    if not isinstance(text, str) or len(text) > ANSWER_JSON_MAX_CHARS:
        return False, None
    body = text.strip()
    fence = re.match(r"```[A-Za-z0-9_-]*[ \t]*\r?\n(.*?)\r?\n?```", body, re.DOTALL)
    candidates = [body] + ([fence.group(1).strip()] if fence else [])
    for opener, closer in (("{", "}"), ("[", "]")):
        start, end = body.find(opener), body.rfind(closer)
        if 0 <= start < end:
            candidates.append(body[start:end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except (TypeError, ValueError, RecursionError):
            continue
        if json_depth_exceeds(value, ANSWER_JSON_MAX_DEPTH):
            return False, None
        return True, value
    return False, None


def goal_problem(goal: str, *, batch_size: int) -> Optional[str]:
    """The batch quality gate for one goal (Hermes ``_validate_batch_tasks``), or None.

    A placeholder (``todo``, ``task 3``), an unexpanded template marker (a multi-word
    name in ``<...>`` or ``{...}``; ``Vec<T>``, ``<div>`` and ``{"k": 1}`` are not one),
    or, in a batch of two or more, a goal under ten characters. Duplicate goals are
    allowed on purpose (best-of-N)."""
    normalized = " ".join(str(goal).split())
    shown = normalized[:60]
    if _PLACEHOLDER_GOAL.fullmatch(normalized):
        return (f"placeholder goal ('{shown}'): replace it with a specific, self-contained "
                "description of what the sub-agent should accomplish")
    marker = _TEMPLATE_MARKER.search(normalized)
    if marker:
        return (f"unexpanded template marker ('{marker.group(0)[:60]}'): substitute the real "
                "value, a sub-agent cannot resolve placeholders")
    if batch_size >= 2 and len(normalized) < MIN_BATCH_GOAL_CHARS:
        return (f"goal too short ('{shown}'): write a specific, self-contained goal of at "
                f"least {MIN_BATCH_GOAL_CHARS} characters")
    return None


def build_child_prompt(task: str, context: Optional[str] = None,
                       answer_schema: Optional[dict] = None) -> str:
    """The focused brief a delegated child is given instead of its parent's history."""
    parts = [
        "You are a sub-agent working on one delegated task for another agent. You cannot "
        "see its conversation: everything you are given is below.",
        "Work only on this task with the tools you are offered. You cannot ask the user a "
        "question, write long-term memory, propose skills, send messages, use the board or "
        "delegate further. Your whole final reply is handed back to the agent that "
        "delegated the task, as data: report what you did and what you found, concisely.",
        f"TASK:\n{task}",
    ]
    if context and context.strip():
        parts.append(f"CONTEXT:\n{context.strip()}")
    if answer_schema is not None:
        parts.append(
            "OUTPUT CONTRACT (machine-validated):\nYour final reply must be a single JSON value "
            "that validates against this schema. No prose before or after it; a ```json code "
            "fence is acceptable.\n" + json.dumps(answer_schema, indent=2, sort_keys=True))
    return "\n\n".join(parts)


# ── the spawn pause (H400): one sentinel file is the truth ───────────────────

def default_pause_path() -> Path:
    from .paths import data_path

    return data_path("subagents", PAUSE_SENTINEL)


def read_pause(path: Path) -> Optional[dict]:
    """``{"reason", "paused_at", "by"}`` when spawning is paused, else None. Blocking.

    Fail safe: a sentinel that cannot be stat'ed or read still pauses (all fields None)."""
    try:
        if not path.exists():
            return None
    except OSError:
        return {"reason": None, "paused_at": None, "by": None}
    state = {"reason": None, "paused_at": None, "by": None}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key in state:
                value = raw.get(key)
                state[key] = value if isinstance(value, (str, int, float)) and value != "" else None
    except (OSError, ValueError):
        pass
    return state


def write_pause(path: Path, paused: bool, *, reason: str = "", actor: str = "") -> None:
    """Create or remove the sentinel. Blocking; raises ``OSError`` when it could not."""
    if not paused:
        with contextlib.suppress(FileNotFoundError):
            path.unlink()
        return
    body = json.dumps({"reason": scrub_stored_text(str(reason or ""))[:PAUSE_REASON_MAX] or None,      # H495
                       "paused_at": time.time(), "by": str(actor or "")[:80] or None})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(body + "\n", encoding="utf-8")
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(OSError):      # already moved into place, or never written
            tmp.unlink()


def _estop_halt() -> Optional[str]:
    """The default halt probe: the install's emergency stop. Blocking (one stat)."""
    from . import estop

    return "estop_engaged" if estop.is_engaged() else None


def _cost_totals(summary: Any) -> Optional[dict]:
    agents = summary.get("agents") if isinstance(summary, dict) else None
    if not isinstance(agents, dict):
        return None
    tot = {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}
    for data in agents.values():
        if not isinstance(data, dict):
            continue
        for k in ("input_tokens", "output_tokens"):
            try:
                tot[k] += int(data.get(k, 0) or 0)
            except (TypeError, ValueError):
                continue
        try:
            tot["cost_usd"] += float(data.get("cost_usd", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
    return tot


def _usage_from_result(result: Any) -> Optional[dict]:
    usage = result.get("usage") if isinstance(result, dict) else None
    if not isinstance(usage, dict):
        return None
    try:
        return {"input_tokens": int(usage.get("input_tokens", 0) or 0),
                "output_tokens": int(usage.get("output_tokens", 0) or 0),
                "cost_usd": round(float(usage.get("cost_usd", 0.0) or 0.0), 6),
                "source": "runner_usage"}
    except (TypeError, ValueError):
        return None


def _compact_for_log(rec: dict, limit: int = 2000) -> dict:
    """Bound the persisted line: long outputs are previewed, not stored whole."""
    rec = scrub_record(rec)          # H495: before a preview could cut a credential in half
    if not isinstance(rec, dict):
        return {"result": rec}
    out = {k: v for k, v in rec.items() if k != "result"}
    result = rec.get("result")
    if isinstance(result, dict):
        preview = dict(result)
        for k, v in list(preview.items()):
            if isinstance(v, str) and len(v) > limit:
                preview[k] = v[:limit] + "…"
        out["result"] = preview
    elif isinstance(result, str):
        out["result"] = result[:limit]
    else:
        out["result"] = result
    return out


# G18 (H404) — the only tools a read-only reviewer may be given: reads of files in the
# folder it reviews. Everything networked (web, A2A, MCP), and every search over the
# owner's sessions or memory, is out: the reviewer reads private code and untrusted text,
# so it must have no channel that could carry either out.
REVIEWER_TOOLS = frozenset({"file_read", "file_list", "file_search"})

# ── G18 (H401): live transcripts, tool trace, timeout dumps ─────────────────────

#: How often a running child's durable row is touched, and how long a child may go
#: without any activity (a tool event, a steer) before it is marked stalled.
HEARTBEAT_SECONDS = 10.0
DEFAULT_STALL_SECONDS = 120.0
STALL_MIN_SECONDS = 10.0
STALL_MAX_SECONDS = 3600.0
#: H608: what follows a second such period: nothing (the time limit ends it), or the child is stopped.
STALL_ACTIONS = ("warn", "stop")
#: A transcript's bounds: events kept on disk, bytes on disk, events kept for a dump.
TRANSCRIPT_MAX_EVENTS = 2000
TRANSCRIPT_MAX_BYTES = 2_000_000
TRANSCRIPT_RECENT = 40
TRANSCRIPT_TEXT_CHARS = 2000
#: H197: of the text a child is writing, what is kept in memory and what the live line shows.
SAID_KEPT_CHARS = 4000
SAID_SHOWN_CHARS = 160
DUMP_STACK_FRAMES = 25
#: Transcripts and dumps kept on disk (the newest; pruned at each start).
STATE_FILES_KEPT = 500

_TRACE: ContextVar[Optional["Transcript"]] = ContextVar("nerva_subagent_trace", default=None)


class Transcript:
    """One child's live transcript: an append-only JSONL file the owner can tail.

    What goes in is bounded and never a tool's arguments or result: the start (goal,
    agent, tool count, worktree), the tool loop's own events for this child (tool name,
    status, call id, sizes and timings as ``observability.tool_events`` already bounds
    them — the ``tool_trace``), steer messages, a stall, and the end (status, error,
    an output preview). Past :data:`TRANSCRIPT_MAX_EVENTS` events or
    :data:`TRANSCRIPT_MAX_BYTES` bytes one ``truncated`` marker is written and the rest
    is dropped. Writes never raise into the child."""

    def __init__(
        self,
        path: Optional[Path],
        on_activity: Optional[Callable[[float], None]] = None,
        *,
        resume: bool = False,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self._lock = threading.Lock()
        self._count = 0
        self._bytes = 0
        self._truncated = False
        self.recent: list[dict] = []
        self.tool_calls = 0
        self._said = ""
        self._on_activity = on_activity
        if resume and self.path is not None:
            with contextlib.suppress(OSError):
                if self.path.is_file() and not self.path.is_symlink():
                    raw_bytes = self.path.read_bytes()
                    self._bytes = len(raw_bytes)
                    for raw_line in raw_bytes.decode("utf-8", errors="replace").splitlines():
                        try:
                            item = json.loads(raw_line)
                        except ValueError:
                            continue
                        if isinstance(item, dict):
                            seq = int(item.get("seq") or 0)
                            if seq > self._count:
                                self._count = seq
                            if item.get("type") == "truncated":
                                self._truncated = True

    def append(self, kind: str, **fields: Any) -> None:
        now = time.time()
        row = {"seq": 0, "at": round(now, 3), "type": str(kind)[:40]}
        for key, value in list(fields.items())[:16]:
            if isinstance(value, str):
                value = value[:TRANSCRIPT_TEXT_CHARS]
            elif not (value is None or isinstance(value, (bool, int, float))):
                try:
                    value = json.loads(json.dumps(value, default=str))
                except (TypeError, ValueError):
                    value = type(value).__name__
            row[str(key)[:40]] = value
        try:
            with self._lock:
                self._count += 1
                row["seq"] = self._count
                self.recent.append(row)
                if kind == "turn" or (kind == "tool" and row.get("event") == "tool_requested"):
                    self._said = ""             # its next words are another answer
                del self.recent[:-TRANSCRIPT_RECENT]
                if kind == "tool" and row.get("event") in {"tool_result", "tool_failed"}:
                    self.tool_calls += 1
                if self.path is None or self._truncated:
                    pass
                else:
                    line = whole_text(json.dumps(scrub_record(row), ensure_ascii=False, sort_keys=True, default=str)) + "\n"
                    if self._count > TRANSCRIPT_MAX_EVENTS or self._bytes + len(line) > TRANSCRIPT_MAX_BYTES:
                        self._truncated = True
                        line = json.dumps({"seq": self._count, "at": row["at"], "type": "truncated"}) + "\n"
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    with self.path.open("a", encoding="utf-8") as stream:
                        stream.write(line)
                    self._bytes += len(line)
        except Exception:  # noqa: BLE001 — observability never breaks the child
            logger.debug("sub-agent transcript write failed", exc_info=True)
        if self._on_activity is not None:
            with contextlib.suppress(Exception):
                self._on_activity(now)


    # ── H197: the live line. In memory only: the text itself is never in the file ──
    def says(self, piece: object) -> None:
        """The child's model wrote *piece* of its answer."""
        with self._lock:
            self._said = (self._said + str(piece or ""))[-SAID_KEPT_CHARS:]
        if self._on_activity is not None:
            with contextlib.suppress(Exception):
                self._on_activity(time.time())

    def live(self) -> dict:
        """What the child did last, and the end of what it is writing. A word that is not
        finished is left out: the beginning of a key is not recognised as one."""
        with self._lock:
            last = dict(self.recent[-1]) if self.recent else {}
            said = self._said
        whole = said[: max(said.rfind(" "), said.rfind("\n")) + 1]
        text = " ".join(scrub_stored_text(whole).split())
        return {"live": {key: last[key] for key in ("at", "type", "event", "tool", "status", "turn") if key in last},
                "live_text": ("…" if len(text) > SAID_SHOWN_CHARS else "") + text[-SAID_SHOWN_CHARS:]}


def child_text_sink() -> Optional[Callable[[str], Awaitable[None]]]:
    """Where the text of the sub-agent in flight goes as it is written; None outside one."""
    transcript = _TRACE.get()
    if transcript is None:
        return None

    async def said(piece: str) -> None:
        transcript.says(piece)

    return said


def trace_tool_event(row: Any) -> None:
    """Called by ``observability.tool_events`` for every tool-loop event: when the code
    in flight belongs to a sub-agent, the (already bounded) event joins its transcript."""
    transcript = _TRACE.get()
    if transcript is None or not isinstance(row, dict):
        return
    transcript.append("tool", **{k: v for k, v in row.items() if k not in {"at", "seq"}})


def read_transcript(path: Path, *, after: int = 0, limit: int = 200) -> list[dict]:
    """Events of a transcript file with ``seq`` > *after* (at most *limit*)."""
    bound = max(1, min(int(limit or 1), 1000))
    out: list[dict] = []
    try:
        with Path(path).open("r", encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and int(row.get("seq") or 0) > after:
                    out.append(row)
                    if len(out) >= bound:
                        break
    except FileNotFoundError:
        return []
    return out


def _parent_session() -> Optional[str]:
    """The conversation the spawn is made from (its results are delivered back to it)."""
    try:
        from .kernel.plan_mode import current_session

        return current_session()
    except Exception:  # noqa: BLE001
        return None


def conversation_origin() -> Optional[dict]:
    """H072: the owner conversation (desktop Chat or a Telegram DM) a background spawn is
    made from, so its completion can be announced there. None for a child's own child, a
    guest, a group or a caller outside any conversation."""
    if _CURRENT_SPAWN.get() is not None:
        return None
    try:
        from .orchestrator import _SESSION_UNSET, _active_session, current_principal
        from .session_heartbeat_route import HeartbeatRefused, owner_route

        session = _active_session.get()
        if session is _SESSION_UNSET:          # a message that named no conversation: it went into the hub's current one
            from .app_state import get_orch

            session = getattr(get_orch(), "session_id", None)
        try:
            route = owner_route(current_principal())
        except HeartbeatRefused:
            return None
        if not isinstance(session, str) or not session:
            return None
        # H401: an id can name another conversation later; what is said here is not for that one.
        from .approval_outcomes import current_approval_turn

        turn = current_approval_turn()
        instance = turn.session_instance if turn is not None and turn.session_id == session else None
        return {**route, "session": session, **({"instance": instance} if instance else {})}
    except Exception:  # noqa: BLE001
        logger.warning("sub-agent origin unavailable; its completion is not announced", exc_info=True)
        return None


def _worktree_view(report: Optional[dict]) -> Optional[dict]:
    """What the parent is told about a child's tree: its branch, whether it was kept, the
    commits and files it changed, and the stale-file reminder (H401) when it changed any."""
    if not isinstance(report, dict):
        return None
    view = {key: report[key] for key in ("branch", "path", "kept", "reason", "commits",
                                          "changed_files", "changed_files_total", "archive")
            if key in report}
    if report.get("changed_files"):
        view["stale_files_notice"] = (
            "The sub-agent changed these files on its own branch. Any copy of them you read "
            "earlier is stale: re-read them (or review the branch) before relying on or editing them.")
    return view


def _stack_of(task: Optional[asyncio.Future]) -> list[str]:
    """Where a hung child's coroutine waits (file:line function), outermost first: the
    task's coroutine and every coroutine it is awaiting, down to the innermost."""
    get_coro = getattr(task, "get_coro", None)
    coro = get_coro() if callable(get_coro) else None
    frames: list[str] = []
    with contextlib.suppress(Exception):
        while coro is not None and len(frames) < DUMP_STACK_FRAMES:
            frame = getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None)
            if frame is None:
                break
            code = frame.f_code
            frames.append(f"{code.co_filename}:{frame.f_lineno} {code.co_name}")
            coro = getattr(coro, "cr_await", None) or getattr(coro, "gi_yieldfrom", None)
    return frames


def _spent_by(row: dict) -> float:
    """What the runs of a task until *row* have spent or set aside (H608)."""
    meter = row.get("meter")
    used = meter.get("used") if isinstance(meter, dict) else None
    spent = used.get("spent_usd") if isinstance(used, dict) else None
    return float(spent) if type(spent) in (int, float) and spent > 0 else 0.0


def _why_cut(row: dict) -> str:
    """``timeout`` or ``stalled`` for a run that was interrupted, "" for one the hub's stop cut off."""
    return str(row["result"]["error"]) if was_interrupted(row.get("status"), row.get("result")) else ""


def _batch_of(kept: Any) -> Optional[dict]:
    """The batch a continued child was started in, from its record (None on an older one)."""
    batch = kept.get("batch") if isinstance(kept, dict) else None
    return batch if isinstance(batch, dict) and batch.get("id") and isinstance(batch.get("size"), int) else None


class SubAgentManager:
    """Gated, isolated, concurrent, steerable sub-agent spawning."""

    def __init__(self, runner: Optional[Callable[..., Awaitable[dict]]] = None,
                 max_concurrent: int = 3, parent_agent: str = "jarvis",
                 max_depth: Optional[int] = 8,
                 budget: Optional["IterationBudget"] = None,
                 blocked: Optional[frozenset] = None,
                 cost_probe: Optional[Callable[[], dict]] = None,
                 spawn_log: Optional[Path] = None,
                 persist: Optional[bool] = None,
                 decision_hook: Optional[Callable[..., Awaitable[Any]]] = None,
                 selection_defaults: Optional[Callable[[], dict]] = None,
                 fallback_probe: Optional[Callable[[str], Optional[str]]] = None,
                 turn_cap: Any = DEFAULT_TURN_SPAWN_CAP,
                 child_timeout: Any = DEFAULT_CHILD_TIMEOUT_SECONDS,
                 halt_probe: Optional[Callable[[], Optional[str]]] = None,
                 pause_path: Optional[Path] = None,
                 tool_registry: Optional[Callable[[], Iterable[str]]] = None,
                 store: Any = None,
                 worktree_provider: Optional[Callable[[str], Any]] = None,
                 read_only_probe: Optional[Callable[[str], bool]] = None,
                 stall_seconds: Any = DEFAULT_STALL_SECONDS,
                 stall_action: Any = "warn",
                 loop_turns: Any = None,
                 cost_limit: Any = 0,
                 heartbeat_seconds: float = HEARTBEAT_SECONDS,
                 state_dir: Optional[Path] = None,
                 admission_runtime: Any = None,
                 continue_gate: Optional[Callable[[str], Optional[tuple[str, bool]]]] = None) -> None:
        self._runner = runner or NullRunner()
        # H491 — the approvals each running child has asked for, what it would need to go on
        # after them, and why an agent's waiting child must not go on now: ``(reason, final)``,
        # where a final one ends it and any other keeps it waiting.
        self._asked: dict[str, list[int]] = {}
        self._to_go_on: dict[str, dict] = {}
        self._received_by: dict[str, Any] = {}      # H401: the turn that waits for a child
        self._files: dict[str, subagent_files.ChildFiles] = {}      # H197: what each child touched
        self._files_lock = threading.Lock()
        self._continue_gate = continue_gate
        # G18 (H401) — the durable delegation rows (the autonomy queue in prod: a
        # ``TaskQueue`` or a reader returning one), this boot's id, the per-child live
        # transcripts and timeout dumps under ``state_dir``, and the stall monitor.
        self._store = store
        self.boot_id = uuid.uuid4().hex[:16]
        self._state_dir = Path(state_dir) if state_dir is not None else None
        self._stall_seconds = stall_seconds
        # H608: what a stall leads to, the tool loop's own round limit and the most one child may
        # spend on cloud models (0: no limit of its own), each a value or a reader (the settings
        # in prod); what each child of this boot used; and why a running one is ended early.
        self._stall_action = stall_action
        self._loop_turns = loop_turns
        self._cost_limit = cost_limit
        self._meters: dict[str, subagent_budget.ChildMeter] = {}
        self._endings: dict[str, asyncio.Future] = {}
        self.heartbeat_seconds = max(0.05, float(heartbeat_seconds))
        self._background: set = set()
        self._pruned = False
        self._transcripts: dict[str, Transcript] = {}
        # G18 (H402) — a child's own git worktree (``autonomy.subagent_worktrees`` in
        # prod): called on a worker thread with the spawn id, it answers a
        # ``worktrees.ChildTree`` or None (no isolation for this child), or raises
        # ``WorktreeRefused`` (the spawn then fails, never runs unisolated).
        self._worktree_provider = worktree_provider
        # G18 (H404) — which registered tools only read (ToolRPC's declared effect in
        # prod); a read-only child (the /review reviewer) is given those and no others.
        self._read_only_probe = read_only_probe
        # H400 — the spawn gate. `halt_probe` answers why no new child may start (the
        # emergency stop by default; prod adds the kill switch), `pause_path` is the
        # owner's pause sentinel, and `_gate_lock` is held by every admission and by the
        # pause writer, so a pause that has been answered is in force for every spawn
        # admitted after it. Both reads block, so they run on a worker thread.
        self._halt_probe = halt_probe or _estop_halt
        self._pause_path = Path(pause_path) if pause_path is not None else None
        self._gate_lock = asyncio.Lock()
        # A restart drain owns this ephemeral gate in production. Standalone managers
        # retain their existing behavior when no runtime was supplied.
        self._admission_runtime = admission_runtime
        self._admission_leases: dict[str, Any] = {}
        self._admission_slots_done: set[str] = set()
        self._admission_settled: set[str] = set()
        self._told: dict[str, tuple[dict, float]] = {}      # H567: started, end not told yet
        self._settlement_tasks: dict[str, asyncio.Task] = {}
        # H400 — the per-child wall clock: a number or a reader (the setting in prod).
        self._child_timeout = child_timeout
        # H400 — the registered tool names (ToolRPC in prod). With it a spawn records
        # and hands its runner the child's allowlist; without it there is none to give.
        self._tool_registry = tool_registry
        self._runner_takes_tools = _runner_accepts(self._runner, "tools")
        self._settling: set = set()
        # H400 — the spawns holding a slot, and the sync tool threads each child started
        # (ToolRPC adds them through ``bind_sync_thread_sink``): a slot is given back only
        # when its child's task has ended AND its last tool thread has returned.
        self._held: set[str] = set()
        self._outside_held: set[str] = set()     # H648: those of them somebody outside set off
        self._threads: dict[str, set] = {}
        # H681: where a child's model comes from when its spawn names none (the
        # autonomy.subagent_* settings in prod), and what it would run on without it.
        self._selection_defaults = selection_defaults
        self._fallback_probe = fallback_probe
        self._runner_takes_selection = _runner_accepts(self._runner, "selection")
        self.max_concurrent = max(1, int(max_concurrent))
        self.parent_agent = parent_agent
        # H20.6 hardening: total-spawn budget (refundable IterationBudget) on top
        # of the concurrency cap — None keeps today's unbounded-total behavior.
        self.budget = budget
        self._outside_spawns = 0          # H648: the spawns somebody outside set off, of that budget
        # H486: how many spawns one tool-loop turn may make (Hermes caps delegate_task at
        # 50 per turn). Read at each spawn (a setting reader in prod); 0 = no ceiling, an
        # unreadable value = the shipped ceiling. Keyed on the tool loop's own turn token,
        # so a spawn outside any turn (the HTTP routes) is left to the per-boot budget; the
        # model's delegate_task tool (H400) spawns inside one and is counted.
        self._turn_cap = turn_cap
        self._turn_spawns: dict[str, int] = {}
        # Capability scoping for children (hermes DELEGATE_BLOCKED_TOOLS analog).
        self.blocked = frozenset(blocked) if blocked is not None else DELEGATE_BLOCKED_CAPABILITIES
        self._runner_takes_blocked = _runner_accepts_blocked(self._runner)
        self._runner_takes_steer = _runner_accepts(self._runner, "steer")
        # K3 (OWASP unbounded-consumption): cap the recursion DEPTH of agent-initiated
        # delegation — an agent spawning sub-agents that spawn sub-agents can't tower up
        # forever. None = unbounded. Depth is inferred from the recorded parent-chain, so
        # it needs no runner cooperation (the spawning sub-agent just passes its own id as
        # `parent`, which it already does to attribute the spawn).
        self.max_depth = max_depth if (max_depth is None or max_depth > 0) else None
        # Per-delegation cost: tracker snapshot around the run (injectable for tests).
        # H608: a child counts its own requests. Only a host that names a probe, because its
        # runner's requests are not seen here, has the difference of that probe's totals.
        self._cost_probe = cost_probe
        # Observability-only persistence (default off; env flag or explicit `persist`).
        self.persist = env_flag(SPAWN_LOG_ENV) if persist is None else bool(persist)
        self._spawn_log = Path(spawn_log) if spawn_log is not None else None
        self._log_lock = threading.Lock()
        # The only path from a spawn context to an approval decision. In prod the
        # integrator wires worker.apply_decision; `decide()` refuses agent-origin
        # requests before this hook is ever consulted.
        self._decision_hook = decision_hook
        self._spawns: dict[str, dict] = {}
        self._channels: dict[str, SteerChannel] = {}
        self._tasks: dict[str, asyncio.Future] = {}
        self._active = 0
        self._counter = 0

    # ── the per-turn ceiling (H486) ──────────────────────────────
    def turn_cap(self) -> int:
        """The spawns one tool-loop turn may make: a whole number, 0 = no ceiling; an
        unreadable or failing reader is the shipped ceiling, never "off"."""
        raw = self._turn_cap
        if callable(raw):
            try:
                raw = raw()
            except Exception:
                logger.warning("sub-agent turn ceiling unreadable; the shipped ceiling applies")
                return DEFAULT_TURN_SPAWN_CAP
        if isinstance(raw, bool):
            return DEFAULT_TURN_SPAWN_CAP
        try:
            return max(0, int(raw))
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_TURN_SPAWN_CAP

    def _note_turn_spawn(self, turn: str) -> None:
        # Re-insert so the table is ordered by recency of the last spawn.
        self._turn_spawns[turn] = self._turn_spawns.pop(turn, 0) + 1
        # Turn tokens are fresh per run; keep only the most recent few so a long-lived
        # process does not grow a table of finished turns.
        while len(self._turn_spawns) > TURN_SPAWN_HISTORY:
            del self._turn_spawns[next(iter(self._turn_spawns))]

    # ── the spawn gate: emergency stop, pause, timeout (H400) ────
    def child_timeout(self) -> float:
        """Seconds one child may run: the configured value clamped into
        ``CHILD_TIMEOUT_MIN_SECONDS``..``CHILD_TIMEOUT_MAX_SECONDS``; an unreadable,
        non-numeric, non-finite or non-positive one is the shipped default, never "off"."""
        raw = self._child_timeout
        if callable(raw):
            try:
                raw = raw()
            except Exception:
                logger.warning("sub-agent timeout unreadable; the shipped timeout applies")
                return DEFAULT_CHILD_TIMEOUT_SECONDS
        if isinstance(raw, bool):
            return DEFAULT_CHILD_TIMEOUT_SECONDS
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_CHILD_TIMEOUT_SECONDS
        if value != value or value in (float("inf"), float("-inf")) or value <= 0:
            return DEFAULT_CHILD_TIMEOUT_SECONDS
        return min(max(CHILD_TIMEOUT_MIN_SECONDS, value), CHILD_TIMEOUT_MAX_SECONDS)

    # ── one child's own limits (H608) ────────────────────────────
    def _read(self, value: Any) -> Any:
        return value() if callable(value) else value

    def _limits_for(self, named: dict) -> dict:
        """What one child may use: each limit that was named, never above the hub's own. A hub
        limit that cannot be read is the shipped one; for money it is nothing at all."""
        seconds = self.child_timeout()
        turns = None
        try:
            if self._loop_turns is not None:
                turns = max(1, min(subagent_budget.MAX_TURNS, int(self._read(self._loop_turns))))
        except Exception:  # noqa: BLE001 — the loop sanitizes its own setting
            logger.debug("the tool loop's round limit could not be read", exc_info=True)
        cost: Optional[float] = 0.0
        try:
            value = self._read(self._cost_limit)
            if type(value) in (int, float) and 0 <= value <= subagent_budget.MAX_COST_USD:
                cost = float(value) or None
        except Exception:  # noqa: BLE001
            logger.warning("the sub-agents' cost limit could not be read; they may ask no paid model", exc_info=True)

        def least(*values: Any) -> Any:
            return min((v for v in values if v is not None), default=None)

        return {"timeout_seconds": least(seconds, named.get("timeout_seconds")),
                "max_turns": least(turns, named.get("max_turns")),
                "max_cost_usd": least(cost, named.get("max_cost_usd"))}

    def _end_early(self, spawn_id: str, payload: dict) -> bool:
        """End a running child as ``failed`` with *payload*; :meth:`spawn`, which waits for it,
        does it. False when it is not running, or is being ended already."""
        ending = self._endings.get(spawn_id)
        if ending is None or ending.done():
            return False
        ending.set_result(payload)
        return True

    def stall_action(self) -> str:
        """``warn`` or ``stop``; unreadable is ``warn``."""
        try:
            value = self._read(self._stall_action)
        except Exception:  # noqa: BLE001
            return "warn"
        return value if value in STALL_ACTIONS else "warn"

    def pause_path(self) -> Path:
        if self._pause_path is None:
            self._pause_path = default_pause_path()
        return self._pause_path

    def _halt_state(self) -> dict:
        """What stops new spawns right now. Blocking: call it on a worker thread.

        Fail closed: a probe or a sentinel that cannot be read stops spawning."""
        try:
            halted = self._halt_probe()
        except Exception:
            logger.warning("sub-agent halt probe failed; new spawns are refused", exc_info=True)
            halted = "halt_state_unknown"
        if halted is not None and (not isinstance(halted, str) or halted not in HALT_REASONS):
            halted = "halt_state_unknown"
        try:
            pause = read_pause(self.pause_path())
        except Exception:
            logger.warning("sub-agent pause state unreadable; new spawns are refused", exc_info=True)
            pause = {"reason": None, "paused_at": None, "by": None}
        return {"halted": halted, "paused": pause is not None, "pause": pause}

    @staticmethod
    def _halt_refusal(state: dict) -> Optional[dict]:
        if state["halted"]:
            return {"ok": False, "reason": state["halted"],
                    "detail": "new sub-agents are stopped; running ones are not affected"}
        if state["paused"]:
            return {"ok": False, "reason": "spawn_paused", "pause": state["pause"],
                    "detail": "sub-agent spawning is paused; running ones are not affected"}
        return None

    async def gate_state(self) -> dict:
        """``{"halted", "paused", "pause", "accepting"}`` — read under the gate lock, so
        it is the state the next admitted spawn sees."""
        async with self._gate_lock:
            state = await asyncio.to_thread(self._halt_state)
        return {**state, "accepting": self._halt_refusal(state) is None}

    async def set_paused(self, paused: bool, *, reason: str = "", actor: str = "") -> dict:
        """Pause or resume NEW spawns and answer the state read back from the sentinel.

        Holds the gate lock, so no spawn is admitted between the write and the answer.
        Running children are not touched. A resume that could not remove the sentinel,
        or a pause that could not write it, raises ``OSError`` with nothing claimed."""
        async with self._gate_lock:
            await asyncio.to_thread(write_pause, self.pause_path(), bool(paused),
                                    reason=reason, actor=actor)
            state = await asyncio.to_thread(self._halt_state)
        logger.info("sub-agent spawning %s by %s", "paused" if state["paused"] else "resumed",
                    str(actor or "?")[:80])
        return {**state, "accepting": self._halt_refusal(state) is None}

    def _child_tools(self, parent_offer: Optional[Iterable[str]], agent: str = "") -> Optional[frozenset]:
        """The child's allowlist, or None when no registry was given to draw it from.
        A registry that cannot be read gives the child no tools at all."""
        if self._tool_registry is None:
            if parent_offer is None:
                return None
            return child_tool_allowlist(parent_offer, parent_offer, self.blocked)
        try:
            # H400 (minor 4): the registry reader is asked for what THIS child would be
            # offered (in prod: the tool profile for its agent, principal and surface),
            # so the record says what the child really gets.
            registered = list(self._tool_registry(agent))
        except Exception:
            logger.warning("tool registry unreadable; the sub-agent gets no tools", exc_info=True)
            return frozenset()
        return child_tool_allowlist(registered, parent_offer, self.blocked)

    # ── introspection ────────────────────────────────────────────
    def _active_count(self) -> int:
        return self._active

    def _depth_of(self, parent: str) -> int:
        """How deep a spawn under *parent* would sit (0 = top-level, i.e. parent is the
        root agent, not a recorded sub-agent). Walks the recorded parent links; the `seen`
        guard makes a malformed cycle terminate instead of spinning."""
        depth, cur, seen = 0, parent, set()
        while cur in self._spawns and cur not in seen:
            seen.add(cur)
            depth += 1
            if "resumed_depth" in self._spawns[cur]:      # H400: its parents ran before a restart
                return depth + self._spawns[cur]["resumed_depth"]
            cur = self._spawns[cur].get("parent", "")
        return depth

    def _set_status(self, rec: dict, new: str) -> None:
        cur = rec["status"]
        if new not in SPAWN_TRANSITIONS.get(cur, frozenset()):
            raise ValueError(f"illegal spawn transition {cur} -> {new}")
        rec["status"] = new

    # ── spawn ────────────────────────────────────────────────────
    def _read_defaults(self) -> dict:
        """The setting-chosen model and provider (empty when unset or unreadable)."""
        if self._selection_defaults is None:
            return {}
        try:
            got = self._selection_defaults()
        except Exception:
            logger.warning("could not read %s / %s; the child runs on the parent's model",
                           SUBAGENT_MODEL_SETTING, SUBAGENT_PROVIDER_SETTING, exc_info=True)
            return {}
        return got if isinstance(got, dict) else {}

    def _resolve_selection(self, model: Any, provider: Any, overrides: Any):
        """``(selection, overrides)`` for one child, or ValueError naming what is wrong.
        An explicit model or provider is taken as a pair; otherwise the setting's pair;
        otherwise none (the parent's route)."""
        from .llm.job_selection import validate_pins
        from .llm.request_context import validate_overrides

        ov = validate_overrides(overrides)
        pins = {k: v for k, v in (("model", model), ("provider", provider)) if v is not None and v != ""}
        if pins:
            validate_pins(pins)
            source = "explicit"
        else:
            defaults = self._read_defaults()
            pins = {k: defaults[k] for k in ("model", "provider") if defaults.get(k)}
            if pins:
                try:
                    validate_pins(pins)
                except ValueError as exc:
                    raise ValueError(f"{SUBAGENT_MODEL_SETTING} / {SUBAGENT_PROVIDER_SETTING}: {exc}") from exc
                source = "setting"
            else:
                source = "parent"
        selection = {"model": pins.get("model"), "provider": pins.get("provider"),
                     "overrides": ov.as_dict() if ov is not None else None, "source": source}
        return selection, ov

    async def spawn(self, task: str, agent: str = "", parent: str = "",
                    output_schema: Optional[dict] = None, *, model: Optional[str] = None,
                    provider: Optional[str] = None, overrides: Optional[dict] = None,
                    tools: Optional[Iterable[str]] = None, context: Optional[str] = None,
                    answer_schema: Optional[dict] = None, focused: bool = False,
                    read_only: bool = False, kind: str = "delegate", background: bool = False,
                    confine: Optional[str] = None, outside: bool = False,
                    runtime: Any = None, origin: Optional[dict] = None,
                    batch: Optional[dict] = None, limits: Optional[dict] = None,
                    _admitted: Optional[asyncio.Future] = None,
                    _resume_from: Optional[dict] = None) -> dict:
        """Spawn an isolated sub-agent for `task` — the one place a child starts.

        G18: every spawn has a durable row (``delegation_id``), a live transcript and a
        stall monitor; one past its timeout leaves a diagnostic dump. With the worktree
        provider on, it runs confined to its own git worktree (H402). `read_only`
        (H404, the /review reviewer) gives it only the tools that declared themselves
        read-only and runs it under the kernel's read-only floor. `background` marks a
        spawn whose result nobody waits for: it is delivered once, later, by a claim.
        `outside` marks a spawn somebody other than the owner set off (a webhook's sender,
        H648): together those may use half of the total-spawn budget, so a stranger cannot
        spend the owner's own delegations (``outside_budget_exhausted``), and all slots but one
        at a time, so one is left for the owner (``outside_concurrency_cap``).
        `runtime` (H421) is a program with an agent loop of its own (``outside_agents.py``)
        that does the task in place of Nerva's: it brings its own tree and time limit, and gets
        no tool, model or schema of Nerva's. `origin` is the conversation its end is told in when
        the spawn is made outside of one (an approved card). `batch` is ``{"id", "size"}`` of the
        batch it was started in (H197). `limits` (H608, ``subagent_budget``) is what this one
        child may use at most, below the hub's own limits: ``timeout_seconds``, ``max_turns``,
        ``max_cost_usd``. One that uses its turns or its money up ends ``failed`` with
        ``budget_turns`` or ``budget_cost``.

        Refused while new spawns are stopped (the emergency stop, the kill switch, the
        owner's pause: ``estop_engaged`` / ``kill_switch_halted`` / ``spawn_paused``, or
        ``halt_state_unknown`` when that cannot be read), when the concurrency cap is
        reached, the total-spawn budget is spent, or the parent-chain is already
        `max_depth` deep (recursion guard). The checks and the slot are taken under one
        lock. A child that outruns :meth:`child_timeout` is cancelled and recorded
        ``failed`` with ``error: timeout``.

        With `output_schema`, the runner's result must validate or the spawn is recorded
        as failed. With `answer_schema` (H400), the JSON in the child's ``output`` text
        must validate, and the parsed value is added as ``structured``. With `model` /
        `provider` / `overrides` (H681), the child runs pinned; an invalid one is refused
        (``invalid_selection``) before any budget is spent. `tools` is the set of tools
        the spawning model turn was offered (None outside a turn): the child's allowlist
        is drawn from it. `focused` gives the runner the brief built from `task`,
        `context` and `answer_schema` (:func:`build_child_prompt`) instead of the bare task.

        A spawn made from inside a running child is attributed to that child whatever
        `parent` says, so its depth cannot be understated."""
        parent = _CURRENT_SPAWN.get() or parent or self.parent_agent
        # H400 (B1): both schemas are checked before anything is spent, on every caller
        # (the routes, the batch, the tool): one the validator cannot apply is refused here.
        for schema in (output_schema, answer_schema):
            if isinstance(schema, dict):
                problem = schema_problem(schema)
                if problem:
                    return {"ok": False, "reason": "invalid_output_schema",
                            "detail": problem[:DETAIL_MAX]}
        if context is not None and (not isinstance(context, str) or len(context) > CONTEXT_MAX_CHARS):
            return {"ok": False, "reason": "invalid_context",
                    "detail": f"context is text of at most {CONTEXT_MAX_CHARS} characters"}
        problem = subagent_budget.limits_problem(limits)
        if problem:
            return {"ok": False, "reason": "invalid_limits", "detail": problem}
        named = subagent_budget.limits_of(limits)
        allowance = self._limits_for(named)
        timeout = own_timeout = runtime.seconds if runtime is not None else allowance["timeout_seconds"]
        if not background:
            # H416: a child somebody waits for ends before the answer that waits does, so that
            # there is time left to say what came of it. One in the background has its own time.
            timeout = time_for("child", own_timeout)
        # Built before a slot is taken: nothing between the reservation and the child's
        # task can fail and strand the slot.
        prompt = build_child_prompt(task, context, answer_schema) if focused else task
        # H491: a sub-agent the owner has answered goes on with the same brief and the answer;
        # H401: one that a restart cut off, with the same brief and what is known of that run.
        answered = _resume_from if isinstance(_resume_from, dict) and _resume_from.get("claim") else None
        if answered is not None:
            prompt = f"{prompt}\n\n{answered['said']}"
        caller_turn = current_tool_turn()
        # H401: a child somebody waits for is received when that turn's reply is saved.
        private = subagent_delivery.private_now()       # then its conversation keeps none of it
        receiver = (None if background or private or _CURRENT_SPAWN.get() is not None
                    else subagent_delivery.current_turn())
        asked_in = ((origin or conversation_origin()) if (background or receiver is not None) and not private
                    else None) if _resume_from is None else origin
        async with self._gate_lock:
            # Blocking reads (a stat each), off the loop; the lock keeps this admission
            # and the pause writer from interleaving.
            refusal = self._halt_refusal(await asyncio.to_thread(self._halt_state))
            if refusal is not None:
                return refusal
            earlier = int(answered.get("depth") or 0) if answered is not None else 0
            depth = max(self._depth_of(parent), earlier)
            if self.max_depth is not None and depth >= self.max_depth:
                return {"ok": False, "reason": "recursion_depth_cap",
                        "depth": depth, "max_depth": self.max_depth}
            if self._active >= self.max_concurrent:
                return {"ok": False, "reason": "concurrency_cap",
                        "active": self._active, "cap": self.max_concurrent}
            if outside and len(self._outside_held) >= self.outside_slots():
                return {"ok": False, "reason": "outside_concurrency_cap",
                        "active": len(self._outside_held), "cap": self.outside_slots()}
            if output_schema is not None and not isinstance(output_schema, dict):
                return {"ok": False, "reason": "invalid_output_schema"}
            try:
                selection, ov = self._resolve_selection(model, provider, overrides)
            except ValueError as exc:
                return {"ok": False, "reason": "invalid_selection", "detail": str(exc)[:DETAIL_MAX]}
            if runtime is not None:
                selection, ov, tools = None, None, ()
            turn, cap = current_tool_turn(), self.turn_cap()
            if turn is not None and cap > 0 and self._turn_spawns.get(turn, 0) >= cap:
                return {"ok": False, "reason": "turn_spawn_cap",
                        "spawned": self._turn_spawns[turn], "cap": cap}
            allowed = self._child_tools(tools, agent)
            if read_only:
                # G18 review: the reviewer reads files in the folder it reviews and
                # nothing else — no network, no session or memory search — so nothing it
                # read can leave the box. Without a folder to confine it to, no tools.
                allowed = (self._read_only_tools(allowed) & REVIEWER_TOOLS) if confine else frozenset()
            if outside and self.budget is not None and self._outside_spawns >= self.outside_cap():
                return {"ok": False, "reason": "outside_budget_exhausted",
                        "used": self._outside_spawns, "max_total": self.outside_cap()}
            # The halt read awaited above; close_admission can run while it waits.
            # Acquire synchronously under this gate immediately before consuming any
            # budget, slot or durable record. A live parent's ContextVar cannot admit a
            # new child during drain: child spawns are never reentrant.
            lease = None
            if self._admission_runtime is not None:
                try:
                    lease = self._admission_runtime.acquire("subagent", allow_reentrant=False)
                except Exception:
                    logger.warning("sub-agent restart admission could not be checked", exc_info=True)
                    return {"ok": False, "reason": "restart_admission_unavailable"}
                if lease is None:
                    return {"ok": False, "reason": "restart_draining"}
            registered = False
            try:
                if self.budget is not None and not self.budget.consume():
                    return {"ok": False, "reason": "spawn_budget_exhausted",
                            "used": self.budget.used, "max_total": self.budget.max_total}
                if outside:
                    self._outside_spawns += 1
                if turn is not None:
                    self._note_turn_spawn(turn)
                self._counter += 1
                # The boot id makes a spawn id unique across restarts: a counter alone would
                # repeat, and a repeated id would reuse an old child's tree, branch and record.
                spawn_id = f"sub-{parent}-{self._counter}-{self.boot_id[:6]}"
                session_id = f"session::{spawn_id}"   # isolated session
                delegation_id = uuid.uuid4().hex[:20]
                now = time.time()
                resumed_from_id = (
                    str(_resume_from["delegation_id"])
                    if isinstance(_resume_from, dict) and _resume_from.get("delegation_id")
                    else None
                )
                parent_session = (
                    _resume_from.get("parent_session")
                    if isinstance(_resume_from, dict) and _resume_from.get("parent_session") is not None
                    else _parent_session() or (origin or {}).get("session")
                )
                rec = {"id": spawn_id, "parent": parent, "agent": agent or "sub",
                   "task": task, "session_id": session_id, "status": "running",
                   "created_at": now, "finished_at": None, "result": None,
                   "blocked": sorted(self.blocked), "output_schema": output_schema,
                   "steers": [], "steerable": runtime is not None or self._runner_takes_steer,
                   "runtime": runtime.name if runtime is not None else None,
                   "stop_reason": None, "cost": None, "selection": selection,
                   "tools": sorted(allowed) if allowed is not None else None,
                   "timeout_seconds": timeout,
                   # G18
                   "delegation_id": delegation_id, "kind": str(kind or "delegate")[:20],
                   "read_only": bool(read_only), "background": bool(background),
                   "parent_session": parent_session, "activity_at": now, "stalled": False,
                   "worktree": None, "transcript": None, "resumed_from": resumed_from_id,
                   "batch_id": str(batch["id"]) if batch else None,
                   "batch_size": int(batch["size"]) if batch else None,
                   "limits": None if runtime is not None else allowance, "used": None}
                self._spawns[spawn_id] = rec
                self._files[spawn_id] = subagent_files.ChildFiles(lambda: self._keep_files_soon(spawn_id))
                self._asked[spawn_id] = []
                self._to_go_on[spawn_id] = {
                    "task": task, "context": context, "output_schema": output_schema,
                    "answer_schema": answer_schema, "focused": bool(focused), "tools": rec["tools"],
                    "model": model, "provider": provider,
                    "overrides": ov.as_dict() if ov is not None else None, "depth": depth,
                    "batch": dict(batch) if batch else None, "limits": named,
                    "round": int(answered["round"]) if answered is not None else 0}
                if depth and answered is not None:
                    rec["resumed_depth"] = depth
                if answered is not None and answered.get("decisions"):
                    rec["decisions"] = answered["decisions"]
                if isinstance(_resume_from, dict) and _resume_from.get("after"):
                    rec["continues_after"] = _resume_from["after"]
                if receiver is not None:
                    self._received_by[spawn_id] = receiver
                chan = SteerChannel(spawn_id)
                self._channels[spawn_id] = chan
                self._active += 1
                self._held.add(spawn_id)
                if outside:
                    self._outside_held.add(spawn_id)
                if lease is not None:
                    self._admission_leases[spawn_id] = lease
                registered = True
            finally:
                if lease is not None and not registered:
                    lease.release()
        # H400 (B1): from here on the slot is taken. Whatever goes wrong below — the
        # answer's check, the accounting, the log — the record ends terminal and the
        # slot is released exactly once (``_close_on_error``); nothing escapes with a
        # record left running.
        child: Optional[asyncio.Future] = None
        before: Optional[dict] = None
        monitor: Optional[asyncio.Future] = None
        try:
            before = _cost_totals(self._safe_probe()) if self._cost_probe is not None else None
            transcript = self._open_transcript(rec, resume_from=_resume_from)
            ending: asyncio.Future = asyncio.get_running_loop().create_future()
            self._endings[spawn_id] = ending
            if runtime is None:
                self._meters[spawn_id] = self._meter_of(rec, transcript, answered, named)
            tree = None
            kept = answered.get("tree") if answered is not None else None
            if kept:
                # H491: it goes on in the tree it was working in, never unisolated without it.
                if await asyncio.to_thread(Path(kept["path"]).is_dir):
                    rec["worktree"] = {k: v for k, v in kept.items() if k not in ("kept", "reason")}
                elif rec["status"] == "running":
                    self._set_status(rec, "failed")
                    rec["result"] = {"error": "worktree_unavailable",
                                     "detail": "the worktree it was working in no longer exists"}
            elif not read_only and (runtime is not None or self._worktree_provider is not None):
                try:
                    tree = await asyncio.to_thread(runtime.tree if runtime is not None else self._worktree_provider,
                                                   spawn_id)
                except Exception as exc:  # noqa: BLE001 — refused isolation never runs unisolated
                    if rec["status"] == "running":
                        detail = str(exc)[:DETAIL_MAX] or type(exc).__name__
                        self._set_status(rec, "failed")
                        rec["result"] = {"error": "worktree_unavailable", "detail": detail}
                        transcript.append("end", status="failed", error="worktree_unavailable", detail=detail)
                if tree is not None:
                    rec["worktree"] = tree.to_dict() if hasattr(tree, "to_dict") else dict(tree)
            started = await self._durable_start(
                rec, task, asked_in, claim=answered["claim"] if answered is not None else None,
                confine=confine)
            if answered is not None and started is not True and rec["status"] == "running":
                # H491, H401: another process continued it, or its record cannot be written. It must
                # not run twice, so it does not run here.
                self._set_status(rec, "failed")
                rec["result"] = {"error": "not_continued", "detail": "the record it continues could not be taken"}
            if rec["status"] != "running":
                if rec["status"] == "stopping":
                    self._set_status(rec, "stopped")
                    rec["result"] = {"error": "stopped", "reason": rec["stop_reason"]}
                self._finish(rec, before, None)
                await self._persist(rec)
                await self._settle_owned(rec, child)
                return await self._answer(rec, selection, child)
            if isinstance(_resume_from, dict) and _resume_from.get("delegation_id"):
                transcript.append(
                    "resumed",
                    from_delegation_id=str(_resume_from["delegation_id"]),
                    delegation_id=delegation_id,
                    consumer=str(_resume_from.get("consumer") or "dispatcher"),
                    goal=task,
                    agent=rec["agent"],
                )
            else:
                transcript.append("start", goal=task, agent=rec["agent"], read_only=bool(read_only),
                                  tools=len(allowed) if allowed is not None else None,
                                  worktree=(rec["worktree"] or {}).get("path"), background=bool(background))
            if _admitted is not None and not _admitted.done():
                _admitted.set_result(rec)
            child = asyncio.ensure_future(
                self._run(prompt, session_id, agent or "sub", chan, selection, ov, spawn_id, allowed,
                      {"spawn_id": spawn_id, "parent": parent, "turn": caller_turn,
                       "goal": task[:DELEGATION_GOAL_CHARS * 4]},
                      isolation={"tree": (rec["worktree"] or {}).get("path") or (confine if read_only else None),
                                 "own_tree": rec["worktree"],
                                 "read_only": bool(read_only), "tools": allowed, "transcript": transcript,
                                 "runtime": runtime,
                                 "session": await self._conversation_of(parent_session)}))
            self._tasks[spawn_id] = child
            self._tell_started(rec, parent_session)
            monitor = asyncio.ensure_future(self._monitor(rec, transcript))
            try:
                await asyncio.wait({child, ending}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
                # A child that ended in the same moment has its own result, unless what it lacked was money.
                cut = ending.result() if ending.done() else None
                finished = child.done() and (cut is None or cut["error"] == "stalled")
                # Its turn ends a little before its time does (H416): that is its time limit too.
                meter = self._meters.get(spawn_id)
                late = (finished and cut is None and rec["status"] != "stopping" and meter is not None
                        and meter.out_of_time and meter.over is None and not self._asked_for(rec))
                finished = finished and not late
            except asyncio.CancelledError:
                # The *parent* was cancelled (the awaiting task went away): stop the child,
                # record it honestly and let the cancellation keep propagating upward.
                rec["stop_reason"] = rec.get("stop_reason") or "parent_cancelled"
                await self._end_cancelled(rec, child, chan, before, final="stopped",
                                          result={"error": "stopped", "reason": rec["stop_reason"]})
                self._settle_later(rec, child, monitor)
                raise
            if not finished:
                # The wall clock ran out: cancel the child's work, not just the wait for it.
                payload = dict(cut) if cut is not None else {
                    "error": "timeout", "timeout_seconds": timeout,
                    "detail": self._why_stopped(rec, timeout, own_timeout, transcript)}
                rec["stop_reason"] = payload["error"]
                if late and not child.cancelled() and child.exception() is None:
                    ran = child.result()                # what its turn says of the tools that ran
                    if isinstance(ran, dict) and isinstance(ran.get("output"), str):
                        payload["output"] = ran["output"]
                # G18 (H401): what the hung child was doing, written before it is cancelled.
                dump = await self._timeout_dump(rec, child, transcript) if payload["error"] != "budget_cost" else None
                if dump is not None:
                    payload["dump"] = dump
                    rec["dump"] = dump
                if not await self._end_cancelled(rec, child, chan, before, final="failed", result=payload):
                    logger.warning("sub-agent %s was ended (%s) and has not stopped yet; its slot stays taken",
                                   spawn_id, payload["error"])
            else:
                try:
                    result = self._record_outcome(rec, child, output_schema, answer_schema)
                except Exception:  # noqa: BLE001 — fail closed with a fixed message
                    logger.warning("sub-agent %s: its answer could not be checked", spawn_id,
                                   exc_info=True)
                    self._mark_unchecked(rec)
                    result = None
                if ov is not None:
                    rec["overrides_applied"] = sorted(ov.taken())
                    rec["overrides_ignored"] = sorted(ov.requested() - ov.taken())
                self._finish(rec, before, result)
        except asyncio.CancelledError:
            # A child still unwinding is closed by the callback _end_cancelled attached.
            if rec.get("finished_at") is None and (child is None or child.done()):
                self._close_on_error(rec, child, before)
            self._settle_later(rec, child, monitor)
            raise
        except Exception:  # noqa: BLE001 — the slot must never be stranded
            logger.warning("sub-agent %s: the spawn failed after its slot was taken", spawn_id,
                           exc_info=True)
            self._close_on_error(rec, child, before)
        if monitor is not None:
            monitor.cancel()
        if rec["status"] in ENDED_STATUSES:         # a child still unwinding is logged when it ends
            await self._persist(rec)
            await self._settle_owned(rec, child)
        return await self._answer(rec, selection, child)

    async def _answer(self, rec: dict, selection: Optional[dict], child: Optional[asyncio.Future]) -> dict:
        out = {"ok": rec["status"] == "done", "id": rec["id"],
               "session_id": rec["session_id"], "status": rec["status"],
               "result": rec["result"], "cost": rec["cost"], "selection": selection,
               "delegation_id": rec.get("delegation_id")}
        if rec.get("worktree"):
            out["worktree"] = rec["worktree"]
        if "overrides_applied" in rec:
            out["overrides_applied"] = rec["overrides_applied"]
            out["overrides_ignored"] = rec["overrides_ignored"]
        return out

    # ── G18: durability, the stall monitor, worktrees, transcripts ───────────
    def stall_seconds(self) -> float:
        """How long a running child may show no activity before it is marked stalled:
        the configured value clamped into 10..3600 s; unreadable is the shipped 120 s."""
        raw = self._stall_seconds
        if callable(raw):
            try:
                raw = raw()
            except Exception:
                return DEFAULT_STALL_SECONDS
        if isinstance(raw, bool):
            return DEFAULT_STALL_SECONDS
        try:
            value = float(raw)
        except (TypeError, ValueError, OverflowError):
            return DEFAULT_STALL_SECONDS
        if value != value or value <= 0 or value == float("inf"):
            return DEFAULT_STALL_SECONDS
        return min(max(STALL_MIN_SECONDS, value), STALL_MAX_SECONDS)

    def _get_store(self) -> Any:
        store = self._store
        if store is None:
            return None
        if hasattr(store, "delegation_start"):
            return store
        if callable(store):
            try:
                found = store()
            except Exception:
                return None
            return found if hasattr(found, "delegation_start") else None
        return None

    async def _store_call(self, name: str, *args: Any, **kwargs: Any) -> Any:
        store = self._get_store()
        method = getattr(store, name, None) if store is not None else None
        if not callable(method):
            return None
        try:
            return await asyncio.to_thread(method, *args, **kwargs)
        except Exception:  # noqa: BLE001 — logged; the child's own outcome stands
            logger.warning("sub-agent delegation store: %s failed", name, exc_info=True)
            return None

    async def _conversation_of(self, session: Optional[str]) -> Optional[str]:
        """The conversation *session* works for: itself, or for a sub-agent's own session
        (one resumed after a restart) the conversation at the start of its chain."""
        for _ in range(16):
            if not (session or "").startswith("session::"):
                break
            row = await self._store_call("delegation_by_spawn", session.removeprefix("session::"))
            session = row.get("parent_session") if row else None
        return session

    def state_dir(self) -> Path:
        if self._state_dir is None:
            from .paths import data_path

            self._state_dir = data_path("subagents")
        return self._state_dir

    def transcript_path(self, rec: dict) -> Path:
        return self.state_dir() / "transcripts" / f"{rec['delegation_id']}.jsonl"

    def _open_transcript(self, rec: dict, *, resume_from: Optional[dict] = None) -> Transcript:
        def activity(ts: float) -> None:
            rec["activity_at"] = ts
            if rec.get("stalled"):
                rec["stalled"] = False

        prior_path = (
            resume_from.get("transcript_path")
            if isinstance(resume_from, dict) and resume_from.get("transcript_path")
            else None
        )
        if prior_path:
            path = Path(prior_path)
            transcript = Transcript(path, on_activity=activity, resume=True)
        else:
            path = self.transcript_path(rec)
            transcript = Transcript(path, on_activity=activity)
        rec["transcript"] = str(path)
        self._transcripts[rec["id"]] = transcript
        return transcript

    def transcript(self, spawn_id: str, *, after: int = 0, limit: int = 200) -> Optional[dict]:
        """A child's live transcript (H401): ``{"id", "status", "events", "next"}``, read
        from its file — a running child's as far as it has got. None when unknown here;
        a past boot's child is found through its durable row."""
        rec = self._spawns.get(spawn_id)
        path: Optional[str] = rec.get("transcript") if rec else None
        status = rec.get("status") if rec else None
        if path is None:
            row = None
            store = self._get_store()
            if store is not None:
                with contextlib.suppress(Exception):
                    row = store.delegation_get(spawn_id) or store.delegation_by_spawn(spawn_id)
                    if row and row.get("status") in ("lost", "failed") and row.get("resumed_by"):
                        cont = store.delegation_get(str(row["resumed_by"]))
                        if cont is not None and cont.get("status"):
                            row = {**row, "status": cont["status"]}
            if not row or not row.get("transcript_path"):
                return None
            path, status = row["transcript_path"], row.get("status")
        events = read_transcript(Path(path), after=after, limit=limit)
        return {"id": spawn_id, "status": status, "events": events,
                "next": events[-1]["seq"] if events else after}

    # ── H197: the files a child touched ──────────────────────────────────────

    def _keep_files_soon(self, spawn_id: str) -> None:
        """Write the list to the durable row off the loop. The newest list is the one written,
        whatever order the writes run in."""
        try:
            asyncio.get_running_loop().run_in_executor(None, self._keep_files, spawn_id)
        except RuntimeError:            # a worker thread, or the hub is ending
            self._keep_files(spawn_id)

    def _keep_files(self, spawn_id: str) -> None:
        store, rec = self._get_store(), self._spawns.get(spawn_id)
        files, write = self._files.get(spawn_id), getattr(store, "delegation_files", None)
        if rec is None or files is None or not callable(write):
            return
        try:
            with self._files_lock:
                write(rec["delegation_id"], scrub_record(files.kept()))
        except Exception:  # noqa: BLE001 — the list in memory stands
            logger.warning("the files of sub-agent %s were not saved", spawn_id, exc_info=True)

    def files(self, target_id: str, *, checkouts: Any = None) -> Optional[dict]:
        """``{"files", "files_more"}`` of a child of this boot or an earlier one, with what
        became of each edit and command it asked for. None when it is unknown. Blocking."""
        store = self._get_store()
        rec = self._find(target_id)
        if rec is not None:
            mine = self._files.get(rec["id"])
            kept, tree, spawn_id = mine.kept() if mine is not None else None, rec.get("worktree"), rec["id"]
        else:
            row = (store.delegation_get(target_id) or store.delegation_by_spawn(target_id)) if store is not None else None
            if row is None:
                return None
            kept, tree, spawn_id = row.get("files"), row.get("worktree"), str(row["spawn_id"])
        return subagent_files.view(kept, queue=store, checkouts=checkouts, spawn_id=spawn_id, worktree=tree)

    async def _durable_start(self, rec: dict, task: str, origin: Optional[dict] = None, *,
                             claim: Optional[str] = None, confine: Optional[str] = None) -> bool:
        # H400: what this run may do, for the one that continues it if this process dies.
        contract = {**self._to_go_on.get(rec["id"], {}), "read_only": rec["read_only"], "confine": confine}
        with contextlib.suppress(Exception):       # without a standing the next run gets no tools
            contract["standing"] = subagent_approvals.standing()
        started = await self._store_call("delegation_start", {
            "delegation_id": rec["delegation_id"], "spawn_id": rec["id"], "boot_id": self.boot_id,
            "kind": rec["kind"], "parent": rec["parent"], "agent": rec["agent"],
            "parent_session": rec.get("parent_session"), "child_session": rec["session_id"],
            "goal": task, "background": rec["background"], "created_at": rec["created_at"],
            "worktree": rec.get("worktree"), "transcript_path": rec.get("transcript"),
            "resumed_from": rec.get("resumed_from"), "origin": origin, "continues": claim,
            "contract": contract if rec["kind"] != RUNTIME_KIND else None})
        return started is True

    # ── H491: waiting for the owner, and going on once ───────────────────────

    def _asked_for(self, rec: dict) -> list[dict]:
        """The approvals this child queued, when it can wait for them: it has a durable row to
        wait in. Reads the queue."""
        asked, store = self._asked.get(rec["id"]) or [], self._get_store()
        if not asked or rec.get("read_only") or not callable(getattr(store, "delegation_wait", None)):
            return []
        try:
            return subagent_approvals.requests(store, asked)
        except Exception:  # noqa: BLE001 — it then ends like any child, its requests named to nobody
            logger.warning("sub-agent %s: its approval requests could not be read", rec["id"], exc_info=True)
            return []

    async def _wait_for_owner(self, rec: dict, to_go_on: Optional[dict], transcript: Optional[Transcript]) -> bool:
        """Record that *rec* waits. When that cannot be written nothing would continue it, so
        it ends as what it did until now, and its result says that it does not go on."""
        asked = rec["result"]["pending_approvals"]
        tree = rec.get("worktree")
        if tree and tree.get("path"):
            rec["worktree"] = {**tree, "kept": True, "reason": "waiting_for_approval"}
        try:
            waiting = {**(to_go_on or {}), "tasks": asked, "standing": subagent_approvals.standing()}
            kept = to_go_on is not None and await self._store_call(
                "delegation_wait", rec["delegation_id"], waiting, rec["result"],
                worktree=rec.get("worktree"),
                origin=None if rec.get("kept_out") else conversation_origin()) is True
        except Exception:  # noqa: BLE001
            logger.warning("sub-agent %s: it cannot wait for its approval", rec["id"], exc_info=True)
            kept = False
        if kept:
            if transcript is not None:
                transcript.append("waiting", requests=[row["task_id"] for row in asked])
            return True
        rec["worktree"] = tree
        self._set_status(rec, "done")
        rec["result"] = {**rec["result"], "continues": False}
        return False

    async def resume_decided(self) -> list[str]:
        """Continue every waiting sub-agent whose approval requests are all settled, each in a
        new background run (its result is delivered once, like any background one). Run on
        every coordinator tick; answers the ids started. While new sub-agents are stopped,
        every slot is taken, or ``continue_gate`` holds the agent, they keep waiting."""
        store = self._get_store()
        if store is None or not callable(getattr(store, "delegations_waiting", None)):
            return []
        started, seen = [], None
        while rows := await self._store_call("delegations_waiting", subagent_approvals.PASS_LIMIT, seen):
            for row in rows:
                if (self._active >= self.max_concurrent or (self.budget is not None and self.budget.remaining <= 0)
                        or self._halt_refusal(await asyncio.to_thread(self._halt_state)) is not None):
                    return started
                try:
                    spawned = await self._go_on(store, row)
                except Exception:  # noqa: BLE001 — one that cannot go on never holds the others
                    logger.warning("sub-agent %s could not be continued", row.get("spawn_id"), exc_info=True)
                    continue
                if spawned:
                    started.append(spawned)
            seen = (rows[-1]["created_at"], rows[-1]["delegation_id"])
        return started

    async def _go_on(self, store: Any, row: dict) -> Optional[str]:
        from .autonomy.mode import room_scope

        key, waiting = row["delegation_id"], row.get("waiting") or {}
        tasks = waiting.get("tasks")
        if not isinstance(tasks, list) or not tasks or not isinstance(waiting.get("standing"), dict):
            await self._cannot_go_on(row, "waiting_record_unreadable", "what it waited for could not be read")
            return None
        settled = await asyncio.to_thread(subagent_approvals.decisions, store, tasks)
        if settled is None:
            return None
        with room_scope(waiting["standing"].get("room")):
            held = self._continue_gate(row["agent"]) if self._continue_gate is not None else None
        if held is not None:
            reason, final = held
            if final:
                await self._cannot_go_on(row, reason, f"it cannot go on: {reason.replace('_', ' ')}", settled)
            return None
        claim = f"go-on:{uuid.uuid4().hex}"
        if await self._store_call("delegation_claim_wait", key, claim) is not True:
            return None
        said = [decision for decision, _result in settled]
        # A recorded allowlist of None had no registry to be drawn from: nothing, never all.
        tools = waiting.get("tools") if isinstance(waiting.get("tools"), list) else []
        out: Any = None
        try:
            with subagent_approvals.as_before(waiting["standing"]):
                out = await self.spawn_background(
                    str(waiting.get("task") or row["goal"]), agent="" if row["agent"] == "sub" else row["agent"],
                    parent=row["parent"], output_schema=waiting.get("output_schema"), model=waiting.get("model"),
                    provider=waiting.get("provider"), overrides=waiting.get("overrides"), tools=tools,
                    context=waiting.get("context"), answer_schema=waiting.get("answer_schema"),
                    focused=waiting.get("focused") is True, kind=row["kind"], batch=_batch_of(waiting),
                    limits=subagent_budget.limits_of(waiting.get("limits")),
                    _resume_from={"delegation_id": key, "parent_session": row.get("parent_session"),
                                  "transcript_path": row.get("transcript_path"), "consumer": "owner-decision",
                                  "claim": claim, "said": subagent_approvals.continuation(settled),
                                  "decisions": said, "round": int(waiting.get("round") or 0) + 1,
                                  "depth": waiting.get("depth"), "spent_usd": _spent_by(row),
                                  "tree": row.get("worktree")})
        finally:
            if not isinstance(out, dict) or out.get("status") != "running":
                await self._store_call("delegation_release_wait", key, claim)
        if out.get("status") == "running":
            before = self._spawns.get(row["spawn_id"])
            if before is not None and before["status"] == "waiting":
                self._set_status(before, "resumed")
                before["resumed_by"] = out["id"]
            return out["id"]
        if out.get("reason") in subagent_approvals.FINAL_REFUSALS:
            await self._cannot_go_on(row, out["reason"], str(out.get("detail") or "")[:DETAIL_MAX], settled)
        return None

    async def _cannot_go_on(self, row: dict, reason: str, detail: str, settled: Optional[list] = None) -> None:
        """End a waiting sub-agent that no later pass could continue. What the owner decided,
        and whether the action ran, is in the result its parent receives."""
        result = {"error": reason, "detail": detail,
                  **({"decisions": [decision for decision, _result in settled]} if settled else {})}
        if await self._store_call("delegation_close_wait", row["delegation_id"], "failed", result) is True:
            rec = self._spawns.get(row["spawn_id"])
            if rec is not None and rec["status"] == "waiting":
                self._set_status(rec, "failed")
                rec["result"] = result

    async def _monitor(self, rec: dict, transcript: Transcript) -> None:
        """Heartbeat the durable row and mark a child that has shown no activity for
        :meth:`stall_seconds` as ``stalled``. With :meth:`stall_action` ``stop`` (H608) it is
        ended after another such period; otherwise its time limit does that."""
        while rec["status"] in ("running", "stopping"):
            await asyncio.sleep(self.heartbeat_seconds)
            now = time.time()
            activity = float(rec.get("activity_at") or rec["created_at"])
            stalled_at = None
            if not rec.get("stalled") and now - activity > self.stall_seconds():
                rec["stalled"] = True
                rec["stalled_at"] = stalled_at = now
                logger.warning("sub-agent %s shows no activity for %.0f s: stalled", rec["id"], now - activity)
                on_activity, transcript._on_activity = transcript._on_activity, None
                transcript.append("stalled", idle_seconds=round(now - activity, 1))
                transcript._on_activity = on_activity
            elif rec.get("stalled") and now - float(rec.get("stalled_at") or now) > self.stall_seconds() \
                    and self.stall_action() == "stop":
                self._end_early(rec["id"], self._stalled_payload(rec, transcript))
            await self._store_call("delegation_touch", rec["delegation_id"], heartbeat_at=now,
                                   activity_at=activity, stalled_at=stalled_at)
            await self._keep_meter(rec)

    def _stalled_payload(self, rec: dict, transcript: Optional[Transcript]) -> dict:
        idle = time.time() - float(rec.get("activity_at") or rec["created_at"])
        last = transcript.live()["live"] if transcript is not None else {}
        doing = (f"the last thing it did was {last['tool']} ({last.get('status') or last.get('event')})" if last.get("tool")
                 else "it was waiting for its model")
        return {"error": "stalled", "idle_seconds": round(idle, 1),
                "detail": f"the sub-agent showed no activity for {idle:.0f} s and was stopped; {doing}"}

    # ── H608: what a child used ──────────────────────────────────────────────

    def _meter_of(self, rec: dict, transcript: Transcript, answered: Optional[dict],
                  named: dict) -> subagent_budget.ChildMeter:
        loop, spawn_id = asyncio.get_running_loop(), rec["id"]

        def over(payload: dict) -> None:            # a synchronous client asks on its own thread
            loop.call_soon_threadsafe(self._end_early, spawn_id, payload)

        return subagent_budget.ChildMeter(
            max_turns=named.get("max_turns"), max_cost_usd=rec["limits"]["max_cost_usd"],
            spent_before=float((answered or {}).get("spent_usd") or 0.0),
            on_turn=lambda number: transcript.append("turn", turn=number), on_over=over,
            on_spend=lambda: self._keep_meter(rec))

    async def _keep_meter(self, rec: dict) -> None:
        meter = self._meters.get(rec["id"])
        if meter is not None:
            await self._store_call("delegation_meter", rec["delegation_id"],
                                   {"limits": rec["limits"], "used": meter.used()})

    def _why_stopped(self, rec: dict, timeout: float, own_timeout: float, transcript: Transcript) -> str:
        """H286: which limit ended a child, and whether it was still doing anything."""
        limit = (f"all that the answer waiting for it had left; its own limit is {own_timeout:g} s"
                 if timeout < own_timeout else "the limit of its program" if rec.get("runtime")
                 else "the time it was given" if own_timeout < self.child_timeout()       # H608
                 else "autonomy.subagent_timeout_seconds")
        said = f"the sub-agent did not finish within {timeout:.4g} s and was cancelled ({limit})"
        idle = time.time() - float(rec.get("activity_at") or rec["created_at"])
        if idle <= min(self.stall_seconds(), timeout / 2):
            return said
        last = next((row for row in reversed(list(transcript.recent)) if row.get("type") == "tool"), None)
        since = f"since {card_safe(last['tool'])[:64]}" if last and last.get("tool") else "and had called no tool"
        return f"{said}; it was silent for the last {idle:.3g} s, {since}"

    async def _timeout_dump(self, rec: dict, child: asyncio.Future, transcript: Transcript) -> Optional[str]:
        """Write what a timed-out child was doing — where its coroutine waits, its last
        transcript events, its steers and tool-thread count — before it is cancelled."""
        body = {"delegation_id": rec["delegation_id"], "spawn_id": rec["id"], "goal": rec["task"][:2000],
                "timeout_seconds": rec.get("timeout_seconds"), "started_at": rec["created_at"],
                "dumped_at": time.time(), "stack": _stack_of(child),
                "recent_events": list(transcript.recent), "tool_calls": transcript.tool_calls,
                "steers": list(rec.get("steers") or [])[-10:],
                "threads_running": sum(1 for f in self._threads.get(rec["id"], set()) if not f.done()),
                "worktree": (rec.get("worktree") or {}).get("path")}
        path = self.state_dir() / "dumps" / f"{rec['delegation_id']}.json"

        def write() -> None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(whole_text(json.dumps(scrub_record(body), ensure_ascii=False, indent=1, default=str)),
                            encoding="utf-8")

        try:
            await asyncio.to_thread(write)
        except Exception:  # noqa: BLE001
            logger.warning("sub-agent %s: timeout dump not written", rec["id"], exc_info=True)
            return None
        transcript.append("timeout_dump", path=str(path))
        return str(path)

    def _settle_later(self, rec: dict, child: Optional[asyncio.Future],
                      monitor: Optional[asyncio.Future]) -> None:
        if monitor is not None:
            monitor.cancel()
        try:
            task = asyncio.ensure_future(self._settle_owned(rec, child))
        except RuntimeError:
            return
        self._settling.add(task)
        task.add_done_callback(self._settling.discard)

    def _maybe_release_admission(self, spawn_id: str) -> None:
        if spawn_id not in self._admission_slots_done or spawn_id not in self._admission_settled:
            return
        lease = self._admission_leases.pop(spawn_id, None)
        self._admission_slots_done.discard(spawn_id)
        self._admission_settled.discard(spawn_id)
        if lease is not None:
            lease.release()

    async def _settle_owned(self, rec: dict, child: Optional[asyncio.Future]) -> None:
        """Keep admission live through the actual durable/worktree settlement task."""
        if rec["status"] not in ENDED_STATUSES:
            return
        spawn_id = rec["id"]
        task = self._settlement_tasks.get(spawn_id)
        if task is None:
            task = asyncio.create_task(self._settle(rec, child))
            self._settlement_tasks[spawn_id] = task

            def completed(done: asyncio.Task) -> None:
                try:
                    done.result()
                except BaseException:
                    # Keep the failed task and its admission lease: a later caller must
                    # not mistake _settle's early marker for completed durable cleanup.
                    logger.warning("sub-agent %s settlement did not finish", spawn_id, exc_info=True)
                    return
                self._settlement_tasks.pop(spawn_id, None)
                if rec.get("settled") and spawn_id in self._admission_leases:
                    self._admission_settled.add(spawn_id)
                    self._maybe_release_admission(spawn_id)

            task.add_done_callback(completed)
        await asyncio.shield(task)

    async def _settle(self, rec: dict, child: Optional[asyncio.Future]) -> None:
        """Once per spawn, after it ends: close the transcript, reclaim or keep its
        worktree (the kept branch is the reviewable artefact; its changed files are the
        stale-file reminder), and close the durable row — delivered in line unless the
        spawn ran in the background."""
        if rec.get("settled") or rec["status"] not in ENDED_STATUSES:
            return
        rec["settled"] = True
        await asyncio.to_thread(self._keep_files, rec["id"])
        await self._keep_meter(rec)
        transcript = self._transcripts.pop(rec["id"], None)
        self._asked.pop(rec["id"], None)
        receiver = self._received_by.pop(rec["id"], None)
        to_go_on = self._to_go_on.pop(rec["id"], None)
        if rec["status"] == "waiting" and await self._wait_for_owner(rec, to_go_on, transcript):
            return
        tree = rec.get("worktree")
        if tree and tree.get("path") and (rec.get("runtime") or self._worktree_provider is not None):
            if child is not None and not child.done() or rec.get("threads_running"):
                rec["worktree"] = {**tree, "kept": True, "reason": "child_still_running"}
            else:
                from . import worktrees

                def finish() -> dict:
                    return worktrees.finish_child_tree(
                        worktrees.ChildTree(repo=tree["repo"], path=tree["path"], branch=tree["branch"],
                                            base=tree["base"]),
                        waiting=worktrees.waiting_paths(self._get_store()))   # D23: an unanswered edit's tree

                try:
                    report = await asyncio.to_thread(finish)
                except Exception as exc:  # noqa: BLE001
                    report = {**tree, "kept": True, "reason": f"finish_failed: {type(exc).__name__}"}
                rec["worktree"] = {**tree, **report}
            if isinstance(rec.get("result"), dict):
                rec["result"] = {**rec["result"], "worktree": _worktree_view(rec["worktree"])}
        if rec.get("continues_after") and isinstance(rec.get("result"), dict):
            rec["result"] = {**rec["result"], "continues_after": rec["continues_after"]}
        if rec.get("kept_out") and isinstance(rec.get("result"), dict):
            rec["result"] = {**rec["result"], "kept_out": True}
        result = rec.get("result")
        if transcript is not None:
            preview = result.get("output") if isinstance(result, dict) else None
            transcript.append("end", status=rec["status"],
                              error=result.get("error") if isinstance(result, dict) else None,
                              output=preview if isinstance(preview, str) else None)
        store = self._get_store()
        held = None
        if receiver is not None and not receiver.closed and hasattr(store, "delegation_ack"):
            held = receiver.hold(store)
        await self._store_call("delegation_finish", rec["delegation_id"], rec["status"], result,
                               worktree=rec.get("worktree"), dump_path=rec.get("dump"),
                               delivered_to=None if rec.get("background") else "inline",
                               **({"leased_by": held} if held else {}))

    def _read_only_tools(self, allowed: Optional[frozenset]) -> frozenset:
        """The tools of *allowed* that declared themselves read-only; none without a probe."""
        if not allowed or self._read_only_probe is None:
            return frozenset()
        kept = set()
        for name in allowed:
            try:
                read_only = self._read_only_probe(name) is True
            except Exception:  # noqa: BLE001 — an unreadable tool is not read-only
                read_only = False
            if read_only:
                kept.add(name)
        return frozenset(kept)

    def recover(self, *, now: Optional[float] = None) -> list[dict]:
        """At start and on every autonomy tick (blocking): close as ``lost`` each durable
        row another boot left running whose heartbeat has gone stale — its process died;
        it is reported once, never re-run. A live second process keeps heartbeating and is
        left alone."""
        if not self._pruned:
            self._pruned = True
            self._prune_state()
        store = self._get_store()
        if store is None:
            return []
        try:
            kwargs = {"now": now} if now is not None else {}
            lost = store.delegation_recover(self.boot_id, **kwargs)
        except Exception:  # noqa: BLE001
            logger.warning("sub-agent recovery failed", exc_info=True)
            return []
        if lost:
            logger.warning("%d sub-agent(s) stopped with their process; reported as lost", len(lost))
        return lost

    async def resume_lost(
        self,
        target_id: str,
        *,
        consumer: str = "dispatcher",
        background: bool = False,
        continuation: Optional[str] = None,
    ) -> dict:
        """Explicitly resume a ``lost`` child, or one that was stopped at its time limit or in a
        stall (H608), once across competing dispatchers, as the child it
        was: the brief it was given, its answer's schema, its model pin, who it worked for, how
        deep it stood, and no tool it did not have (H400). It is told that it runs again and
        which tools the lost run had called. A row from before its rights were recorded goes on
        without any tool. Its result is the one the parent receives, in the place of the loss
        when nobody had been told of that yet (H401). One that is stalled and still running is
        ended first, so that never two of them work.

        An outside agent's (H421) is not resumed: the owner approved one run of that program, and
        Nerva's own loop is another worker with other rights."""
        at_work = self._find(target_id)
        if at_work is not None and at_work["status"] == "running" and at_work.get("stalled"):
            # What would refuse the continuation is asked before the child is ended for it.
            if at_work.get("runtime"):
                return {"ok": False, "reason": "outside_agent", "id": target_id}
            if self._get_store() is None:
                return {"ok": False, "reason": "store_unavailable", "id": target_id}
            if self.budget is not None and self.budget.remaining <= 0:
                return {"ok": False, "reason": "spawn_budget_exhausted", "id": target_id,
                        "used": self.budget.used, "max_total": self.budget.max_total}
            refusal = self._halt_refusal(await asyncio.to_thread(self._halt_state))
            held = self._continue_gate(str(at_work["agent"])) if self._continue_gate is not None else None
            if refusal is not None or held is not None:
                return {**(refusal or {"ok": False, "reason": held[0]}), "id": target_id}
        if await self._end_stalled(target_id):
            return {"ok": False, "reason": "still_unwinding", "id": target_id}
        lost = await self._store_call("delegation_get", target_id) or await self._store_call("delegation_by_spawn", target_id)
        if isinstance(lost, dict) and lost.get("kind") == RUNTIME_KIND:
            return {"ok": False, "reason": "outside_agent", "id": target_id}
        if isinstance(lost, dict) and lost.get("status") in ("lost", "failed") and self._continue_gate is not None:
            held = self._continue_gate(str(lost.get("agent") or "sub"))
            if held is not None:
                return {"ok": False, "reason": held[0], "id": target_id}
        claim = f"{str(consumer or 'dispatcher')[:40]}:{uuid.uuid4().hex}"
        claimed = await self._store_call("delegation_claim_resume", target_id, claim)
        if not isinstance(claimed, tuple) or len(claimed) != 2:
            return {"ok": False, "reason": "store_unavailable", "id": target_id}
        verdict, row = claimed
        if verdict != "claimed" or not isinstance(row, dict):
            orig_id = row.get("delegation_id") if isinstance(row, dict) else None
            return {
                "ok": False,
                "reason": verdict,
                "id": target_id,
                **({"original_delegation_id": orig_id} if orig_id else {}),
            }
        orig_id = str(row["delegation_id"])
        out: Any = None
        try:
            out = await self._run_again(row, claim, consumer, background, continuation)
        finally:
            if not isinstance(out, dict) or not out.get("delegation_id"):      # it did not start
                await self._store_call("delegation_release_resume", orig_id, claim)
        rec = self._spawns.get(str(row.get("spawn_id") or ""))
        if rec is not None and out.get("id"):
            rec["resumed_by"] = out["id"]
        return {**out, "original_delegation_id": orig_id}

    async def _end_stalled(self, target_id: str) -> bool:
        """End a child of this boot that is stalled, and wait until its row is closed. True when
        it, or a tool thread it started, still runs: it must not be continued beside itself."""
        rec = self._find(target_id)
        if rec is None:
            return False
        if rec["status"] == "running" and rec.get("stalled"):
            self._end_early(rec["id"], self._stalled_payload(rec, self._transcripts.get(rec["id"])))
            until = time.monotonic() + UNWIND_GRACE_SECONDS + 5.0
            while time.monotonic() < until and rec["status"] in ("running", "stopping") and "unwound" not in (
                    rec.get("result") or {}):
                await asyncio.sleep(0.02)
        settling = self._settlement_tasks.get(rec["id"])
        if settling is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(settling)
        return bool(rec.get("stalled") and rec["status"] in ("running", "stopping")) or bool(rec.get("threads_running"))

    def _find(self, target_id: str) -> Optional[dict]:
        """A child of this boot, by its spawn id or its delegation id."""
        return self._spawns.get(target_id) or next(
            (r for r in list(self._spawns.values()) if r.get("delegation_id") == target_id), None)

    async def _run_again(self, row: dict, claim: str, consumer: str, background: bool,
                         continuation: Optional[str]) -> dict:
        kept = subagent_delivery.contract_of(row.get("contract"))
        confine = kept.get("confine") if isinstance(kept.get("confine"), str) else None
        if confine and not await asyncio.to_thread(Path(confine).is_dir):
            return {"ok": False, "reason": "folder_gone", "detail": "the folder it was reading no longer exists"}
        tree = row.get("worktree") if isinstance(row.get("worktree"), dict) and row["worktree"].get("path") else None
        if tree and self._worktree_provider is not None and not await asyncio.to_thread(Path(tree["path"]).is_dir):
            tree = None                       # nothing of it is left: it starts in a new one
        goal = continuation if isinstance(continuation, str) and continuation.strip() else \
            str(kept.get("task") or row.get("goal") or "")
        trace: list[dict] = []
        while row.get("transcript_path") and (more := await asyncio.to_thread(
                read_transcript, Path(row["transcript_path"]), after=trace[-1]["seq"] if trace else 0, limit=1000)):
            trace += more
        start = self.spawn_background if background else self.spawn
        origin = None if row.get("has_origin") else conversation_origin()      # of who asks now, not of the first run
        with subagent_approvals.as_before(kept["standing"]):
            return await start(
                goal, agent="" if row.get("agent") == "sub" else str(row.get("agent") or ""),
                parent=str(row.get("parent") or ""), output_schema=kept.get("output_schema"),
                model=kept.get("model"), provider=kept.get("provider"), overrides=kept.get("overrides"),
                tools=kept["tools"], context=kept.get("context"), answer_schema=kept.get("answer_schema"),
                focused=kept.get("focused") is True, read_only=kept["read_only"], confine=confine,
                kind=str(row.get("kind") or "delegate"),
                origin=origin, batch=_batch_of(kept), limits=subagent_budget.limits_of(kept.get("limits")),
                _resume_from={**row, "consumer": consumer, "claim": claim,
                              "said": subagent_delivery.cut_off_note(trace, _why_cut(row)), "tree": tree,
                              "spent_usd": _spent_by(row), "after": _why_cut(row),
                              "round": int(kept.get("round") or 0), "depth": kept.get("depth")})

    def forget(self) -> int:
        """The owner forgets everything: what this process holds of the children that have ended.
        Returns how many still run; the ended ones stay with them then, for they may be their parents."""
        running = sum(rec.get("finished_at") is None for rec in self._spawns.values())
        if not running:
            for held in (self._spawns, self._files, self._meters):
                held.clear()
        return running

    def _prune_state(self, keep: int = STATE_FILES_KEPT) -> None:
        """Keep the newest *keep* transcripts and dumps; older files are removed (they
        are observability, not the record: the durable row and the audit log are)."""
        for folder in ("transcripts", "dumps"):
            directory = self.state_dir() / folder
            try:
                files = sorted((p for p in directory.iterdir() if p.is_file() and not p.is_symlink()),
                               key=lambda p: p.stat().st_mtime, reverse=True)
            except OSError:
                continue
            for stale in files[keep:]:
                with contextlib.suppress(OSError):
                    stale.unlink()

    async def claim_completions(self, consumer: str, *, parent: Optional[str] = None,
                                parent_session: Optional[str] = None, limit: int = 20) -> list[dict]:
        """Finished results nobody has received yet, each handed to exactly one consumer. An
        agent or a plugin names itself as *parent* and gets only its own conversation's;
        without *parent* (the owner's routes and commands) any result may be handed out.

        H401: inside a chat turn they count as received when the turn's reply is saved; a turn
        that fails, or a hub that dies before that, leaves them to be received again."""
        from .approval_outcomes import current_approval_turn

        extra: dict[str, Any] = {}
        turn, store = subagent_delivery.current_turn(), self._get_store()
        if turn is not None and hasattr(store, "delegation_ack"):
            extra["lease"] = turn.hold(store)
        chat = current_approval_turn()
        if parent is not None and chat is not None and chat.session_id == parent_session:
            extra["session_instance"] = chat.session_instance
        rows = await self._store_call("delegation_claim", consumer, parent=parent,
                                      parent_session=parent_session, limit=limit, **extra)
        return list(rows or [])

    async def kept_result(self, target_id: str, *, parent: str, parent_session: Optional[str]) -> Optional[dict]:
        """The durable row of a child *parent* started in *parent_session*, this boot's or an
        earlier one's. Reading it receives nothing. None when there is no such child."""
        row = (await self._store_call("delegation_by_spawn", target_id)
               or await self._store_call("delegation_get", target_id))
        mine = isinstance(row, dict) and row.get("parent") == parent and row.get("parent_session") == parent_session
        return row if mine else None

    async def spawn_background(self, task: str, **kwargs: Any) -> dict:
        """Start a child and answer as soon as it is admitted (H401 background fan-out):
        ``{"ok": True, "id", "delegation_id", "status": "running", "background": True}``,
        or the refusal. Its result is delivered once, later, by :meth:`claim_completions`."""
        loop = asyncio.get_running_loop()
        admitted: asyncio.Future = loop.create_future()

        async def apart():
            # It works on when the turn that started it has ended, and that end revokes these.
            from .conversation_clock import clock_of_its_own
            from .llm.provider_replay import replay_of_its_own
            from .llm.request_context import reasoning_of_its_own

            with clock_of_its_own(), replay_of_its_own(), reasoning_of_its_own():
                return await self.spawn(task, background=True, _admitted=admitted, **kwargs)

        runner = asyncio.ensure_future(apart())
        self._background.add(runner)
        runner.add_done_callback(self._background.discard)
        await asyncio.wait({admitted, runner}, return_when=asyncio.FIRST_COMPLETED)
        if admitted.done():
            rec = admitted.result()
            return {"ok": True, "id": rec["id"], "delegation_id": rec["delegation_id"],
                    "session_id": rec["session_id"], "status": "running", "background": True}
        admitted.cancel()
        out = runner.result()
        return {**out, "background": True} if isinstance(out, dict) else out

    @staticmethod
    def _mark_unchecked(rec: dict) -> None:
        """Fail a record whose outcome could not be recorded. Assigned, not transitioned:
        whatever state the failed step left, the record ends ``failed`` with a fixed
        message that carries none of the child's text."""
        rec["status"] = "failed"
        rec["result"] = dict(ANSWER_UNCHECKED)

    def _close_on_error(self, rec: dict, child: Optional[asyncio.Future],
                        before: Optional[dict]) -> None:
        """The fail-closed end of a spawn whose normal path raised (B1): the record is
        terminal and the slot released once — now, or when the child's task ends."""
        if rec.get("finished_at") is not None:
            return
        if rec.get("status") not in TERMINAL_STATUSES:
            self._mark_unchecked(rec)
        if child is not None and not child.done():
            child.cancel()
            child.add_done_callback(lambda _fut: self._finish(rec, before, None))
            return
        self._finish(rec, before, None)

    def _record_outcome(self, rec: dict, child: asyncio.Future, output_schema: Optional[dict],
                        answer_schema: Optional[dict]) -> Any:
        """Write a finished child's status and result onto its record; returns what the
        runner answered (None when it did not)."""
        spawn_id = rec["id"]
        meter = self._meters.get(spawn_id)
        over = meter.over if meter is not None else None
        if over is not None and over["error"] == "budget_cost":
            # H608: the request was not sent, so what the turn made of that is not its answer.
            if not child.cancelled():
                child.exception()               # retrieved, so the loop does not log it
            self._set_status(rec, "failed")
            rec["result"] = dict(over)
            return None
        try:
            result = child.result()
        except asyncio.CancelledError:
            if rec["status"] != "stopping":           # cancelled by something other than stop()
                rec["stop_reason"] = rec.get("stop_reason") or "cancelled"
                self._set_status(rec, "stopping")
            self._set_status(rec, "stopped")
            rec["result"] = {"error": "stopped", "reason": rec.get("stop_reason")}
            return None
        except SubAgentProviderError as exc:
            logger.warning("sub-agent %s: its model call failed: %s", spawn_id, exc.detail[:200])
            self._set_status(rec, "failed")
            rec["result"] = {"error": exc.error, "detail": exc.detail[:DETAIL_MAX]}
            failures = [d for d in (_failure_dict(f) for f in exc.failures) if d is not None]
            if failures:
                rec["result"]["failures"] = failures
            return None
        except Exception:
            logger.warning("sub-agent run failed", exc_info=True)
            self._set_status(rec, "failed")
            rec["result"] = {"error": "run failed"}
            return None
        asked = self._asked_for(rec)
        if asked:
            # H491: it stopped for the owner. What it said until now is not its answer, so no
            # schema is held against it.
            said = result if isinstance(result, dict) else {"output": str(result)}
            rec["result"] = {**said, "pending_approvals": asked}
            if self._to_go_on[spawn_id]["round"] >= subagent_approvals.MAX_ROUNDS:
                self._set_status(rec, "failed")
                rec["result"].update(error="too_many_approvals", detail=(
                    f"it stopped for an approval more than {subagent_approvals.MAX_ROUNDS} times; it does not "
                    "go on after this one"))
            else:
                self._set_status(rec, "waiting")
            return result
        if over is not None:
            # H608: the loop's sentence about its own limit is not an answer. What its model still
            # wrote when it was asked for its last word (H416) is kept beside the reason.
            self._set_status(rec, "failed")
            rec["result"] = {**over, "max_turns": rec["limits"]["max_turns"]}
            if meter.last_word and isinstance(result, dict) and isinstance(result.get("output"), str):
                rec["result"]["output"] = result["output"]
            return result
        violations = (validate_output(result, output_schema)
                      if output_schema is not None else [])
        blank = (isinstance(result, dict) and isinstance(result.get("output"), str)
                 and not result["output"].strip())
        structured: Any = None
        if not blank and not violations and answer_schema is not None:
            answer = result.get("output") if isinstance(result, dict) else result
            found, structured = extract_json_candidate(answer)
            if found:
                violations = validate_output(structured, answer_schema)[:10]
            elif isinstance(answer, str) and len(answer) > ANSWER_JSON_MAX_CHARS:
                violations = [f"$: the answer is longer than {ANSWER_JSON_MAX_CHARS} characters"]
            else:
                violations = [f"$: the answer is not JSON (or nests deeper than "
                              f"{ANSWER_JSON_MAX_DEPTH} levels)"]
        if blank:
            # A turn that answered nothing is not a child that finished its task.
            self._set_status(rec, "failed")
            rec["result"] = {"error": "provider_failed", "detail": "empty output"}
        elif violations:
            self._set_status(rec, "failed")
            rec["result"] = {"error": "output_schema_violation",
                             "violations": violations, "output": result}
        else:
            self._set_status(rec, "done")
            rec["result"] = ({**result, "structured": structured}
                             if answer_schema is not None and isinstance(result, dict) else result)
        if rec.get("decisions") and isinstance(rec["result"], dict):
            rec["result"] = {**rec["result"], "decisions": rec["decisions"]}
        return result

    async def _end_cancelled(self, rec: dict, child: asyncio.Future, chan: SteerChannel,
                             before: Optional[dict], *, final: str, result: dict) -> bool:
        """Cancel a child and close its record as *final* once its task has ended.

        The child is waited for (``UNWIND_GRACE_SECONDS``). If it has ended, the record
        is closed and the slot released now. If it has not — its code is holding the
        cancellation off — the record stays ``stopping`` and keeps its slot, and a
        done-callback closes it when the task does end: the count of taken slots never
        drops below the tasks that are still running. Returns whether it has ended."""
        if rec["status"] == "running":
            self._set_status(rec, "stopping")
        chan.stop_requested = True
        rec["result"] = dict(result)

        def close(_fut: Any = None) -> None:
            if not child.cancelled():
                with contextlib.suppress(BaseException):
                    child.exception()         # retrieved, so the loop does not log it
            if rec["status"] == "stopping":
                self._set_status(rec, final)
            self._finish(rec, before, None)

        recancelled = False
        if not child.done():
            child.cancel()
            try:
                await asyncio.wait({child}, timeout=UNWIND_GRACE_SECONDS)
            except asyncio.CancelledError:
                recancelled = True
        if child.done():
            close()
        else:
            rec["result"]["unwound"] = False

            def later(fut: Any) -> None:
                rec["result"].pop("unwound", None)
                close(fut)
                try:
                    task = asyncio.ensure_future(self._persist(rec))
                    settle = asyncio.ensure_future(self._settle_owned(rec, child))
                except RuntimeError:
                    return
                for pending in (task, settle):
                    self._settling.add(pending)
                    pending.add_done_callback(self._settling.discard)

            child.add_done_callback(later)
        if recancelled:
            raise asyncio.CancelledError
        return child.done()

    async def _run(self, task: str, session_id: str, agent: str, chan: SteerChannel,
                   selection: Optional[dict] = None, ov: Any = None,
                   spawn_id: Optional[str] = None, tools: Optional[frozenset] = None,
                   delegation: Optional[dict] = None, isolation: Optional[dict] = None):
        from .llm.job_selection import selection_scope
        from .llm.request_context import request_overrides_scope

        kwargs: dict[str, Any] = {}
        if self._runner_takes_blocked:
            kwargs["blocked"] = self.blocked
        if self._runner_takes_steer:
            kwargs["steer"] = chan
        if self._runner_takes_selection:
            kwargs["selection"] = selection
        if self._runner_takes_tools:
            kwargs["tools"] = tools
        pins = {k: selection[k] for k in ("model", "provider") if selection and selection.get(k)}
        # This coroutine is the child's own task: what it binds here is the child's.
        marker = _CURRENT_SPAWN.set(spawn_id)
        delegated = _CURRENT_DELEGATION.set(dict(delegation) if delegation else None)
        sink = bind_sync_thread_sink(self._threads.setdefault(spawn_id, set()) if spawn_id else None)
        isolation = isolation or {}
        trace = _TRACE.set(isolation.get("transcript"))
        touched = subagent_files.bind(self._files.get(spawn_id) if spawn_id else None)
        try:
            with contextlib.ExitStack() as stack:
                # H416: what the child's own turn may take, and no longer the time of the turn
                # that started it.
                seconds = (self._spawns.get(spawn_id) or {}).get("timeout_seconds") if spawn_id else None
                own_time = stack.enter_context(budget_scope(TurnBudget(seconds if seconds else self.child_timeout())))
                lease = self._admission_leases.get(spawn_id) if spawn_id else None
                if lease is not None:
                    stack.enter_context(lease.bind())
                # D05: what the child changes counts for the conversation it works for.
                from .session_checkouts import child_scope

                stack.enter_context(child_scope(isolation.get("session"), spawn_id))
                # G18 (H402): a child with its own worktree has its file tools and its commands
                # confined to it (and the tree is held in use, so no reclaim takes it meanwhile).
                if isolation.get("tree"):
                    from .worktrees import child_tree_scope, tree_scope

                    own = isolation.get("own_tree")
                    stack.enter_context(child_tree_scope(own) if own else tree_scope(isolation["tree"]))
                # G18 (H404): the reviewer runs under the kernel's read-only floor.
                if isolation.get("read_only"):
                    from .kernel.plan_mode import read_only_floor

                    stack.enter_context(read_only_floor("review", allowed=isolation.get("tools") or frozenset()))
                stack.enter_context(subagent_budget.meter_scope(self._meters.get(spawn_id) if spawn_id else None, own_time))
                if spawn_id in self._asked:       # H491: what this child asks the owner for
                    stack.enter_context(child_approvals(self._asked[spawn_id]))
                if isolation.get("runtime") is not None:
                    return await isolation["runtime"].run(task, tree=isolation["tree"], steer=chan,
                                                          transcript=isolation.get("transcript"))
                stack.enter_context(selection_scope(pins))
                stack.enter_context(request_overrides_scope(ov))
                return await self._runner(task, session_id, agent, **kwargs)
        finally:
            if spawn_id in self._spawns and isolation.get("runtime") is None and subagent_delivery.private_now():
                self._spawns[spawn_id]["kept_out"] = True
            subagent_files.reset(touched)
            _TRACE.reset(trace)
            reset_sync_thread_sink(sink)
            _CURRENT_DELEGATION.reset(delegated)
            _CURRENT_SPAWN.reset(marker)

    # ── batch (H681) ─────────────────────────────────────────────
    async def spawn_batch(self, tasks: Any, parent: str = "", *,
                          tools: Optional[Iterable[str]] = None, model_authored: bool = False,
                          queue: bool = True, background: bool = False) -> dict:
        """Run up to ``BATCH_MAX`` children, at most as many at once as there are free
        slots, and report each. Every item is validated before any runs: its shape, its
        schemas and its selection. A batch a model wrote (``model_authored``: the
        ``delegate_task`` tool, the only way a model reaches this) also passes the batch
        quality gate (:func:`goal_problem`, H400): a placeholder goal, an unexpanded
        template marker or, with two or more tasks, a goal under ten characters refuses
        the whole batch as ``invalid_goal``, and each child is given the focused brief
        (:func:`build_child_prompt`). The owner's own batch (the HTTP route) is the
        owner's words and is not judged. A batch
        is refused whole while new spawns are stopped. With ``queue=False`` a batch that
        does not fit the free slots right now is refused (``concurrency_cap``) instead
        of waiting for them. The result's ``notice`` is one ``subagent_model_rejected``
        when every child failed because the provider does not know the model
        ``autonomy.subagent_model`` chose."""
        if not isinstance(tasks, list):
            return {"ok": False, "reason": "invalid_batch", "detail": "tasks must be a list"}
        if not tasks:
            return {"ok": False, "reason": "empty_batch"}
        if len(tasks) > BATCH_MAX:
            return {"ok": False, "reason": "batch_too_large", "max": BATCH_MAX}
        for i, item in enumerate(tasks):
            if (not isinstance(item, dict) or not isinstance(item.get("task"), str)
                    or not item["task"].strip() or set(item) - _BATCH_ITEM_KEYS):
                return {"ok": False, "reason": "invalid_batch", "index": i,
                        "detail": f"each task is an object with a non-empty 'task' and only {sorted(_BATCH_ITEM_KEYS)}"}
            if item.get("output_schema") is not None and not isinstance(item["output_schema"], dict):
                return {"ok": False, "reason": "invalid_output_schema", "index": i}
            if isinstance(item.get("output_schema"), dict):
                problem = schema_problem(item["output_schema"])
                if problem:
                    return {"ok": False, "reason": "invalid_output_schema", "index": i,
                            "detail": problem[:DETAIL_MAX]}
            if item.get("answer_schema") is not None:
                problem = schema_problem(item["answer_schema"])
                if problem:
                    return {"ok": False, "reason": "invalid_output_schema", "index": i,
                            "detail": problem[:DETAIL_MAX]}
            problem = subagent_budget.limits_problem(item.get("limits"))
            if problem:
                return {"ok": False, "reason": "invalid_limits", "index": i, "detail": problem}
            context = item.get("context")
            if context is not None and (not isinstance(context, str) or len(context) > CONTEXT_MAX_CHARS):
                return {"ok": False, "reason": "invalid_context", "index": i,
                        "detail": f"context is text of at most {CONTEXT_MAX_CHARS} characters"}
            problem = goal_problem(item["task"], batch_size=len(tasks)) if model_authored else None
            if problem:
                return {"ok": False, "reason": "invalid_goal", "index": i,
                        "detail": f"task {i}: {problem}"[:DETAIL_MAX]}
            try:
                self._resolve_selection(item.get("model"), item.get("provider"), item.get("overrides"))
            except ValueError as exc:
                return {"ok": False, "reason": "invalid_selection", "index": i, "detail": str(exc)[:DETAIL_MAX]}
        state = await self.gate_state()
        refusal = self._halt_refusal(state)
        if refusal is not None:
            return refusal
        free = self.max_concurrent - self._active
        if (background or not queue) and len(tasks) > free:
            return {"ok": False, "reason": "concurrency_cap", "active": self._active,
                    "cap": self.max_concurrent, "requested": len(tasks)}
        gate = asyncio.Semaphore(max(1, free))
        batch = {"id": uuid.uuid4().hex[:12], "size": len(tasks)}

        async def one(item: dict) -> dict:
            async with gate:
                return await self.spawn(item["task"], agent=str(item.get("agent") or ""), parent=parent,
                                        output_schema=item.get("output_schema"), model=item.get("model"),
                                        provider=item.get("provider"), overrides=item.get("overrides"),
                                        tools=tools, context=item.get("context"),
                                        answer_schema=item.get("answer_schema"), focused=model_authored,
                                        batch=batch, limits=item.get("limits"))

        if background:
            # G18 (H401): every child is admitted now and runs on; nobody waits. Each
            # result is delivered exactly once, later (claim_completions).
            started = []
            for item in tasks:
                started.append(await self.spawn_background(
                    item["task"], agent=str(item.get("agent") or ""), parent=parent,
                    output_schema=item.get("output_schema"), model=item.get("model"),
                    provider=item.get("provider"), overrides=item.get("overrides"), tools=tools,
                    context=item.get("context"), answer_schema=item.get("answer_schema"),
                    focused=model_authored, batch=batch, limits=item.get("limits")))
            dispatched = sum(1 for c in started if c.get("status") == "running")
            return {"ok": dispatched == len(started), "background": True, "children": started,
                    "summary": {"total": len(started), "dispatched": dispatched,
                                "failed": sum(1 for c in started if c.get("status") in ("failed", "stopped")),
                                "refused": sum(1 for c in started if "status" not in c)}}
        children = list(await asyncio.gather(*(one(item) for item in tasks)))
        summary = {"total": len(children),
                   "done": sum(1 for c in children if c.get("status") == "done"),
                   "failed": sum(1 for c in children if c.get("status") in ("failed", "stopped", "stopping")),
                   "refused": sum(1 for c in children if "status" not in c)}
        if waiting := sum(1 for c in children if c.get("status") == "waiting"):      # H491
            summary["waiting"] = waiting
        return {"ok": summary["done"] == summary["total"], "children": children, "summary": summary,
                "notice": self._batch_notice(children)}

    def _batch_notice(self, children: list) -> Optional[dict]:
        if not children or any(c.get("status") != "failed" for c in children):
            return None
        defaults = self._read_defaults()
        model = defaults.get("model") if isinstance(defaults.get("model"), str) else ""
        if not model:
            return None
        for child in children:
            selection = child.get("selection") or {}
            if selection.get("source") != "setting" or selection.get("model") != model:
                return None
            if not _rejected_for(child.get("result"), model):
                return None
        provider = defaults.get("provider") or next(
            (f.get("provider") for c in children for f in (c["result"].get("failures") or [])
             if isinstance(f, dict) and f.get("provider")), None)
        fallback_model = None
        if self._fallback_probe is not None:
            try:
                candidate = self._fallback_probe(model)
            except Exception:
                logger.debug("no fallback model could be named", exc_info=True)
                candidate = None
            if isinstance(candidate, str) and candidate and candidate != model:
                fallback_model = candidate
        who = provider or "the provider"
        message = (f"Every sub-agent in this batch failed: {who} does not know the model '{model}' "
                   f"that {SUBAGENT_MODEL_SETTING} chooses. ")
        message += (f"Clear the setting to run them on '{fallback_model}', or choose another model."
                    if fallback_model else "There is no other model to fall back to: choose another model.")
        return {"kind": "subagent_model_rejected", "model": model, "provider": provider,
                "setting": SUBAGENT_MODEL_SETTING, "fallback": fallback_model is not None,
                "fallback_model": fallback_model, "children": len(children), "message": message}

    def _safe_probe(self) -> dict:
        try:
            return (self._cost_probe() if self._cost_probe is not None else None) or {}
        except Exception:
            logger.debug("cost probe failed", exc_info=True)
            return {}

    def _finish(self, rec: dict, before: Optional[dict], result: Any) -> None:
        """Close the record, close the channel, attribute cost — exactly once — and
        release the slot when the child's last tool thread has returned."""
        if rec.get("finished_at") is not None:
            return
        rec["finished_at"] = time.time()
        self._channels.pop(rec["id"], None)
        self._tasks.pop(rec["id"], None)
        self._endings.pop(rec["id"], None)
        try:
            meter = self._meters.get(rec["id"])
            rec["used"] = used = meter.used() if meter is not None else None
            cost = _usage_from_result(result)
            if cost is None and used is not None and (used["model_calls"] or self._cost_probe is None):
                cost = {**{key: used[key] for key in ("input_tokens", "output_tokens", "cost_usd", "complete")},
                        "source": "child_meter"}
            elif cost is None and before is not None and not rec.get("runtime"):   # what an outside agent spends, the hub cannot see
                after = _cost_totals(self._safe_probe())
                if after is not None:
                    cost = {"input_tokens": max(0, after["input_tokens"] - before["input_tokens"]),
                            "output_tokens": max(0, after["output_tokens"] - before["output_tokens"]),
                            "cost_usd": round(max(0.0, after["cost_usd"] - before["cost_usd"]), 6),
                            "source": "tracker_delta"}
        except Exception:  # noqa: BLE001 — accounting never strands a slot
            logger.warning("sub-agent %s: its cost could not be attributed", rec["id"], exc_info=True)
            cost = None
        rec["cost"] = cost
        self._tell_stopped(rec)
        self._release_after_threads(rec)

    def _tell_started(self, rec: dict, parent_session: Optional[str]) -> None:
        """H567: whoever watches ``subagent.started`` is told, by ids; never the task."""
        from .extensions.events import tell

        names = {"subagent_id": rec["id"], "agent_id": rec["agent"], "session_id": parent_session,
                 "child_session_id": rec["session_id"]}
        self._told[rec["id"]] = (names, time.monotonic())
        tell("subagent.started", **names)

    def _tell_stopped(self, rec: dict) -> None:
        """The end of every sub-agent whose start was told, once: how, and after how long."""
        from .extensions.events import tell

        told = self._told.pop(rec["id"], None)
        if told is not None:
            tell("subagent.stopped", **told[0], status=rec["status"],
                 duration_ms=int((time.monotonic() - told[1]) * 1000))

    def _release(self, spawn_id: str) -> None:
        """Give back one slot — once per spawn, whoever calls."""
        if spawn_id in self._held:
            self._held.discard(spawn_id)
            self._outside_held.discard(spawn_id)
            self._active -= 1
            if spawn_id in self._admission_leases:
                self._admission_slots_done.add(spawn_id)
                self._maybe_release_admission(spawn_id)

    def _release_after_threads(self, rec: dict) -> None:
        """Release *rec*'s slot now, or — when a sync tool handler the child started is
        still running on its worker thread (ToolRPC cannot interrupt one) — when the last
        such thread returns. Until then the slot stays taken and the record says how
        many threads are still running, so real concurrency never exceeds the cap."""
        spawn_id = rec["id"]
        threads = self._threads.pop(spawn_id, set())
        live = {future for future in threads if not future.done()}
        if not live:
            self._release(spawn_id)
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self._release(spawn_id)
            return
        rec["threads_running"] = len(live)

        def check() -> None:
            remaining = sum(1 for future in live if not future.done())
            if remaining:
                rec["threads_running"] = remaining
                return
            rec.pop("threads_running", None)
            self._release(spawn_id)

        for future in live:
            # A concurrent future calls back on its worker thread: hop to the loop.
            future.add_done_callback(lambda _f: loop.call_soon_threadsafe(check))

    # ── persistence (observability only) ─────────────────────────
    def spawn_log_path(self) -> Path:
        if self._spawn_log is None:
            from .paths import data_path
            self._spawn_log = data_path("subagents", "spawns.jsonl")
        return self._spawn_log

    def _append_log(self, line: str) -> None:
        path = self.spawn_log_path()
        with self._log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")

    async def _persist(self, rec: dict) -> None:
        if not self.persist:
            return
        try:
            line = json.dumps(_compact_for_log(rec), ensure_ascii=False, sort_keys=True,
                              default=str)
            await asyncio.to_thread(self._append_log, line)
        except Exception:
            logger.debug("spawn record not persisted", exc_info=True)

    # ── steer / stop ─────────────────────────────────────────────
    def steer(self, spawn_id: str, message: str, origin: str = "user") -> dict:
        """Deliver a steer message to a running child. Returns `delivered=False`
        (still ok) when the runner never opted into the `steer` kwarg — the
        message is recorded on the spawn either way."""
        rec = self._spawns.get(spawn_id)
        if rec is None:
            return {"ok": False, "reason": "unknown_spawn", "id": spawn_id}
        if rec["status"] != "running":
            return {"ok": False, "reason": "not_running", "id": spawn_id,
                    "status": rec["status"]}
        if rec.get("runtime") and origin != "user":
            return {"ok": False, "reason": "owner_only", "id": spawn_id,
                    "detail": "the owner approved the task this program was given; only they tell it more"}
        try:
            msg = SteerMessage(spawn_id=spawn_id, text=message, origin=origin)
        except ValueError as e:
            return {"ok": False, "reason": "invalid_steer", "detail": str(e), "id": spawn_id}
        rec["steers"].append(msg.to_dict())
        transcript = self._transcripts.get(spawn_id)
        if transcript is not None:
            transcript.append("steer", origin=origin, text=msg.text)
        chan = self._channels.get(spawn_id)
        delivered = chan is not None and rec["steerable"]
        if chan is not None:
            chan.push(msg)
        return {"ok": True, "id": spawn_id, "delivered": delivered,
                "origin": origin, "pending": chan.pending if chan else 0}

    def stop(self, spawn_id: str, reason: str = "operator") -> dict:
        """Cancel a running child. The status is `stopping` until the child task
        unwinds (its awaiting `spawn()` records `stopped`). One that waits for the owner
        (H491, this boot's or an earlier one's) will not go on; its request stays in the
        inbox, where approving it still runs the action."""
        rec = self._spawns.get(spawn_id)
        if rec is None or rec["status"] == "waiting":
            stopped = self._stop_waiting(spawn_id, rec, str(reason or "operator")[:80])
            if stopped is not None:
                return stopped
        if rec is None:
            return {"ok": False, "reason": "unknown_spawn", "id": spawn_id}
        if rec["status"] != "running":
            return {"ok": False, "reason": "not_running", "id": spawn_id,
                    "status": rec["status"]}
        rec["stop_reason"] = str(reason or "operator")[:80]
        self._set_status(rec, "stopping")
        chan = self._channels.get(spawn_id)
        if chan is not None:
            chan.stop_requested = True
        fut = self._tasks.get(spawn_id)
        if fut is not None and not fut.done():
            fut.cancel()
        return {"ok": True, "id": spawn_id, "status": rec["status"]}

    def _stop_waiting(self, spawn_id: str, rec: Optional[dict], reason: str) -> Optional[dict]:
        store = self._get_store()
        if not callable(getattr(store, "delegation_close_wait", None)):
            return None
        try:
            row = store.delegation_by_spawn(spawn_id) or store.delegation_get(spawn_id)
            result = {"error": "stopped", "reason": reason}
            if row is None or not store.delegation_close_wait(row["delegation_id"], "stopped", result):
                return None
        except Exception:  # noqa: BLE001
            logger.warning("sub-agent %s could not be stopped", spawn_id, exc_info=True)
            return {"ok": False, "reason": "store_unavailable", "id": spawn_id}
        if rec is not None:
            rec["stop_reason"], rec["result"] = reason, result
            self._set_status(rec, "stopped")
        return {"ok": True, "id": spawn_id, "status": "stopped",
                "detail": "it will not go on; its request stays in the inbox until you decide it"}

    # ── approval seam ────────────────────────────────────────────
    async def decide(self, spawn_id: str, task_id: int, action: str,
                     origin: str = "agent") -> dict:
        """The ONLY route from a spawn context to a queue decision. Agent-origin
        requests (inter-agent steers, a child's own output) are refused before the
        injected `decision_hook` is consulted: a sub-agent can never approve, and a
        message from another agent can never stand in for the human. `user`-origin
        requests are forwarded to the hook, which in prod is the worker's
        `apply_decision` — the same human-decision path the inbox uses."""
        if origin != "user":
            return {"ok": False, "reason": "agent_origin_cannot_approve",
                    "origin": origin, "task_id": task_id, "action": action}
        if self._decision_hook is None:
            return {"ok": False, "reason": "decision_hook_unavailable",
                    "task_id": task_id, "action": action}
        if spawn_id not in self._spawns:
            return {"ok": False, "reason": "unknown_spawn", "id": spawn_id}
        try:
            out = await self._decision_hook(task_id, action,
                                            decided_by=f"user:via-subagent:{spawn_id}")
        except Exception as e:
            logger.warning("decision hook failed", exc_info=True)
            return {"ok": False, "reason": "decision_failed", "detail": str(e)[:200]}
        return {"ok": True, "task_id": task_id, "action": action,
                "status": getattr(out, "status", None)}

    # ── read model ───────────────────────────────────────────────
    def list(self) -> "list[dict]":
        """Every spawn without its result, plus a failed child's reason (H681), how many files it
        touched and, while it runs, what it is doing (H197)."""
        out = []
        for r in self._spawns.values():
            row = {k: v for k, v in r.items() if k != "result"}
            row["files_total"] = len(self._files.get(r["id"], ()))
            meter = self._meters.get(r["id"])
            if r.get("used") is None and meter is not None:
                row["used"] = meter.used()
            row["can_resume"] = self._can_resume(r)
            transcript = self._transcripts.get(r["id"])
            if transcript is not None and r.get("status") in ("running", "stopping"):
                row.update(transcript.live())
            result = r.get("result")
            if r.get("status") == "failed" and isinstance(result, dict):
                row["failure"] = {"error": str(result.get("error") or "failed"),
                                  "detail": str(result.get("detail") or "")[:200]}
            if r.get("status") == "waiting" and isinstance(result, dict):
                row["pending_approvals"] = list(result.get("pending_approvals") or [])      # H491
            out.append(row)
        return out

    def _can_resume(self, rec: dict) -> bool:
        """H608: whether :meth:`resume_lost` would take this child of this boot now."""
        if rec.get("runtime") or rec.get("resumed_by") or self._get_store() is None:
            return False
        if rec["status"] == "running":
            return rec.get("stalled") is True
        return was_interrupted(rec["status"], rec.get("result")) and not rec.get("threads_running")

    def outside_cap(self) -> int:
        """How many spawns of the budget people outside may set off: half of it, rounded up."""
        return (self.budget.max_total + 1) // 2 if self.budget is not None else 0

    def outside_slots(self) -> int:
        """How many children people outside may have running at once: all slots but one. With a
        single slot (``autonomy.max_subagents`` 1) they may use that one, or nothing of theirs
        would ever run."""
        return max(1, self.max_concurrent - 1)

    def get(self, spawn_id: str) -> Optional[dict]:
        r = self._spawns.get(spawn_id)
        return dict(r) if r else None

    def stats(self) -> dict:
        by_status: dict[str, int] = {}
        cost_usd = 0.0
        for r in self._spawns.values():
            by_status[r["status"]] = by_status.get(r["status"], 0) + 1
            if isinstance(r.get("cost"), dict):
                cost_usd += float(r["cost"].get("cost_usd", 0.0) or 0.0)
        out = {"total": len(self._spawns), "active": self._active,
               "cap": self.max_concurrent, "max_depth": self.max_depth,
               "blocked": sorted(self.blocked), "by_status": by_status,
               "steerable": self._runner_takes_steer, "persist": self.persist,
               "cost_usd": round(cost_usd, 6), "timeout_seconds": self.child_timeout()}
        if self.budget is not None:
            out["budget"] = self.budget.status()
        turn = current_tool_turn()
        out["turn_cap"] = {"cap": self.turn_cap(),
                           "spawned_this_turn": self._turn_spawns.get(turn, 0) if turn else 0}
        return out

    # ── H237: delegation spawn-tree archive, reload & side-by-side diff ──────
    def save_tree(self, tree_id: Optional[str] = None, *, root_spawn_id: Optional[str] = None,
                  parent_session: Optional[str] = None, label: Optional[str] = None,
                  base_dir: Optional[Path] = None) -> dict:
        """Archive a completed delegation tree to disk (H237)."""
        from . import spawn_tree_archive

        return spawn_tree_archive.save_tree(
            self,
            tree_id,
            root_spawn_id=root_spawn_id,
            parent_session=parent_session,
            label=label,
            base_dir=base_dir,
        )

    def list_trees(self, *, limit: int = 50, base_dir: Optional[Path] = None) -> "list[dict]":
        """List archived delegation trees newest-first (H237)."""
        from . import spawn_tree_archive

        return spawn_tree_archive.list_trees(limit=limit, base_dir=base_dir)

    def load_tree(self, tree_id: str, *, base_dir: Optional[Path] = None) -> dict:
        """Reload an archived delegation tree from disk (H237)."""
        from . import spawn_tree_archive

        return spawn_tree_archive.load_tree(tree_id, base_dir=base_dir)

    def diff_trees(self, left_id: str, right_id: str, *, base_dir: Optional[Path] = None) -> dict:
        """Compare two archived delegation trees side-by-side (H237)."""
        from . import spawn_tree_archive

        return spawn_tree_archive.diff_trees(left_id, right_id, base_dir=base_dir)


__all__ = [
    "BATCH_MAX", "BLOCKED_CAPABILITY_TOOLS", "CHILD_TIMEOUT_MAX_SECONDS", "CHILD_TIMEOUT_MIN_SECONDS",
    "DEFAULT_CHILD_TIMEOUT_SECONDS", "DELEGATE_BLOCKED_CAPABILITIES", "HALT_REASONS", "NullRunner",
    "STEER_ORIGINS", "SPAWN_LOG_ENV", "SPAWN_TRANSITIONS", "SUBAGENT_MODEL_SETTING",
    "SUBAGENT_PROVIDER_SETTING", "SteerChannel", "SteerMessage", "SubAgentManager",
    "SubAgentProviderError", "blocked_tool_names", "build_child_prompt", "child_tool_allowlist",
    "current_delegation", "current_spawn_id", "delegation_label", "extract_json_candidate", "goal_problem", "read_pause", "schema_problem",
    "DEFAULT_STALL_SECONDS", "Transcript", "read_transcript", "trace_tool_event",
    "validate_output", "write_pause",
]

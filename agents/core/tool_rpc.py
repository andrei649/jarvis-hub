"""
tool_rpc.py — H20.1 Governed Tool-RPC (`execute_code`).

The agent writes a Python script that orchestrates many Jarvis tool calls and
runs it in the sandbox; inside, the script reaches the tools through a local RPC
surface instead of round-tripping every step through the LLM context →
"zero-context-cost pipelines" (the biggest net capability from hermes-agent).

This module is the **governed RPC surface** — the security-critical core:

  * **Allowlist:** only explicitly registered tools are callable; anything else
    is denied (the sandbox can't reach arbitrary host functions). A registered
    name is one registration (H294): a second ``register_tool`` under it is
    refused and changes nothing unless the registrar passes ``replace=True``.
  * **Risk gating:** read-only tools run inline; *gated* (external/mutating)
    tools never execute from the sandbox — they enqueue an ask-tier governed
    task and return ``approval_required`` (the script can't escalate).
  * **Call classes (H506):** a gated tool may register a *classifier* saying that
    some of its calls are a distinct class the owner must be told about — a
    ``file_write`` to ``SOUL.md`` is not the ask a ``file_write`` to a scratch note
    is. The class is stamped on the approval card (payload and title), and
    ``execute`` re-derives it and refuses (``approval_class_mismatch``) unless the
    approved card carried it: a classed call runs only off an approval that named
    the class. The classifier is registrar-owned, so call data can neither label
    its own call nor strip the label off.
  * **Secret containment:** the sandbox never sees secrets — handlers resolve
    credentials host-side, and every response is run through the secret-scrubber
    (defense-in-depth) before it crosses back.
  * **Bounded, well-formed results (H297):** a handler may be a coroutine or a
    plain function (run on the server's bounded worker pool; a sync call cannot be
    cancelled, so its thread outlives a timeout or a revoke); a failure answers ``tool_error`` with
    a sanitised, length-bounded ``error`` line; a :class:`ToolContent` result
    becomes a validated ``content`` envelope of text and image parts.

The Unix-socket transport + the sandbox-side client + actually running the
agent's code in the sandbox are the host seam; the governance core here is pure
and offline-testable. The injected sink/secret-broker keep it decoupled.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import contextvars
import functools
import inspect
import logging
import threading
import time
import uuid
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextvars import ContextVar
from copy import deepcopy
from typing import Any, Awaitable, Callable, Optional

from . import project_context
from .action_origin import INBOUND_ACTION_ORIGIN, current_action_origin
from .automation_contracts import ContractTemplate, predicate
from .autonomy.consent_registration import trusted_registration_key
from .autonomy.queue import KernelRefused, TaskNotSignable, TaskQueueError, UnattendedRefused
from .capability_manifests import RISK_LEVELS, RollbackContract
from .kernel.unattended import closed_door
from .security.quarantine import (
    IRREVERSIBLE_DEFAULT,
    QuarantinePolicy,
    TaintedValue,
    strip_invisible,
    strip_invisible_deep,
)
from .security.taint import TAINTED_RECALL_ORIGIN, is_tainted
from .tool_search import BRIDGE_TOOL_NAMES
from .turn_approvals import record_pending_approval

logger = logging.getLogger("jarvis.tool_rpc")
#: Tools whose override failed, so the WARNING is logged once per failing tool, not
#: on every tool-list build; a hook that recovers is cleared and warns again if it fails.
_OVERRIDE_WARNED: set[str] = set()

#: Who the call in flight is being made *as*. ``handle`` and ``execute`` resolve the actor
#: once and publish it here for the length of the preflight and of the handler, so that either
#: one that has to make an authority decision of its own (``execute_code`` binds a sandbox
#: invocation) reads the identity the server settled on instead of guessing the server's
#: default agent. Written by this server only, and reset in a ``finally``: nothing leaks to
#: the next call.
_tool_actor: ContextVar[str] = ContextVar("jarvis_tool_actor", default="")
#: H342 — the preflight in flight is of an approved card, not of a request for one.
_of_a_card: ContextVar[bool] = ContextVar("jarvis_tool_of_a_card", default=False)


def current_tool_actor() -> str:
    """The actor of the ToolRPC call in flight, or ``""`` outside one."""
    return _tool_actor.get()


def checking_a_card() -> bool:
    """Whether the preflight that asks is for a card about to run. Its arguments are then what
    the owner approved, so a tool that adds to a call what the owner must see can require it."""
    return _of_a_card.get()


@contextlib.contextmanager
def _preflight_scope(actor: str, *, card: bool):
    actor_token, card_token = _tool_actor.set(str(actor or "")), _of_a_card.set(card)
    try:
        yield
    finally:
        _of_a_card.reset(card_token)
        _tool_actor.reset(actor_token)


_RUNNING_CARD: ContextVar[Optional[int]] = ContextVar("nerva_running_card", default=None)


def running_card() -> Optional[int]:
    """The number of the card whose approved call is running (H246), or None. It names the request and proves
    nothing: what a person decided is read from the queue."""
    return _RUNNING_CARD.get()


#: Which model turn a call belongs to (H315 second review): the tool loop binds a fresh
#: token for each run and a script's calls run with none, so a tool can tell text the
#: model itself sent in this turn (it is in the transcript already) from text an earlier
#: turn or a script wrote. ``None`` outside a loop run.
_tool_turn: ContextVar[Optional[str]] = ContextVar("jarvis_tool_turn", default=None)


def bind_tool_turn(token: Optional[str]):
    """Bind the turn the next calls belong to; returns the reset token."""
    return _tool_turn.set(token)


def reset_tool_turn(token) -> None:
    _tool_turn.reset(token)


def current_tool_turn() -> Optional[str]:
    """The model turn of the call in flight, or ``None`` (no loop run, or a script)."""
    return _tool_turn.get()


#: Whether the model that made the calls of this step sees an image in a tool result (H311).
_turn_images: ContextVar[bool] = ContextVar("jarvis_turn_images", default=False)


@contextlib.contextmanager
def answering_with_images(seen: bool):
    """The calls inside belong to a model that sees (or does not see) images in their results."""
    token = _turn_images.set(seen is True)
    try:
        yield
    finally:
        _turn_images.reset(token)


def caller_sees_images() -> bool:
    """Will the model that made this call see an image in its result? Never a script: it reads
    the result itself, as JSON, whatever the model that wrote it can see."""
    return _turn_images.get() and current_tool_turn() is not None


def _quarantine_inputs_for_call(args: object, *, _depth: int = 0) -> list[TaintedValue]:
    """TASK-3: collect tainted values from tool arguments and inbound turn origin."""
    found: list[TaintedValue] = []

    def _walk(item: object, depth: int) -> None:
        if depth > 4 or len(found) >= 16:
            return
        if isinstance(item, TaintedValue):
            if item.tainted:
                found.append(item)
            return
        if is_tainted(item):
            source = getattr(item, "taint_source", None)
            if not source and isinstance(item, Mapping):
                source = item.get("taint_source")
            found.append(TaintedValue.from_untrusted(item, source=str(source or "untrusted")))
        if isinstance(item, Mapping):
            for val in item.values():
                _walk(val, depth + 1)
        elif isinstance(item, (list, tuple)):
            for val in item:
                _walk(val, depth + 1)

    _walk(args, _depth)
    if _depth == 0:
        origin = current_action_origin()
        if origin in (INBOUND_ACTION_ORIGIN, TAINTED_RECALL_ORIGIN):
            found.append(TaintedValue.from_untrusted("<turn>", source=origin))
    return found


#: H400 — where a sync handler's worker-thread future is also noted, when the call runs
#: inside a sub-agent: the manager keeps the child's slot until those threads return
#: (a thread cannot be interrupted, so a cancelled child's tool may still be running).
_sync_thread_sink: ContextVar[Optional[set]] = ContextVar("nerva_sync_thread_sink", default=None)


def bind_sync_thread_sink(sink: Optional[set]):
    """Note every sync-handler thread started in this context in *sink*; returns the token."""
    return _sync_thread_sink.set(sink)


def reset_sync_thread_sink(token) -> None:
    _sync_thread_sink.reset(token)


#: A coroutine function, or (H297) a plain function: a sync handler runs on a worker
#: thread (``asyncio.to_thread``, the call's context copied) so it never blocks the loop.
Handler = Callable[[dict], object]
Preflight = Callable[[dict], Mapping]
GatedIntake = Callable[[str, dict], int]
GatedReview = Callable[[str, dict, int], Awaitable[dict | None]]
#: H506 — a *registrar-supplied* look at one call's arguments that answers "is this
#: call a distinct class of thing the owner must be told about?". Returns a small
#: mapping of labels (``class``, ``notice``, plus flat scalars) or ``None``. It is
#: server-owned like :data:`Preflight`: call data selects the tool, never the
#: classifier, so a script cannot label its own call — or unlabel it.
Classifier = Callable[[dict], Optional[Mapping]]
#: H296 — a zero-argument hook that states what the live install can do, merged over a
#: tool's static schema every time the tool list is built (see ``advertised_schema``).
SchemaOverrides = Callable[[], Optional[Mapping]]
#: The longest description an override may advertise.
MAX_OVERRIDE_DESCRIPTION = 2048
_OVERRIDE_KEYS = frozenset({"description", "properties", "required", "omit"})
#: Declared bounds an override may only tighten: a maximum may fall, a minimum may rise.
_UPPER_BOUNDS = ("maxLength", "maxItems", "maxProperties", "maximum")
_LOWER_BOUNDS = ("minLength", "minItems", "minProperties", "minimum")


def _narrows(declared: Mapping, merged: Mapping) -> bool:
    """Whether *merged* keeps *declared*'s type and does not loosen a bound or an enum
    it declares. Keys it cannot compare (a pattern, nested items) are the hook's to keep."""
    if "type" in declared and merged.get("type") != declared["type"]:
        return False
    for key in _UPPER_BOUNDS:
        if key in declared and not (isinstance(merged.get(key), (int, float)) and merged[key] <= declared[key]):
            return False
    for key in _LOWER_BOUNDS:
        if key in declared and not (isinstance(merged.get(key), (int, float)) and merged[key] >= declared[key]):
            return False
    if "enum" in declared:
        enum = merged.get("enum")
        return isinstance(enum, list) and all(value in declared["enum"] for value in enum)
    return True


def _apply_override(description: str, schema: dict, patch: object) -> tuple[str, dict]:
    """Merge one hook answer over a static (description, schema); raise on anything else.

    An answer may carry ``description`` (text), ``properties`` (per-property keys
    merged over properties the static schema already declares: an override never
    invents an argument, changes one's type or loosens a bound or enum it declares)
    ``required`` (declared names, keeping every name the schema requires) and ``omit``
    (declared arguments this install has no use for now, such as another provider's
    options; never a required one). ``None`` or ``{}`` means "nothing to change".
    """
    import json

    if patch is None:
        return description, schema
    if not isinstance(patch, Mapping):
        raise TypeError("an override must be a mapping")
    unknown = set(patch) - _OVERRIDE_KEYS
    if unknown:
        raise ValueError(f"unknown override keys: {sorted(unknown)}")
    if "description" in patch:
        text = patch["description"]
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_OVERRIDE_DESCRIPTION:
            raise ValueError("an override description must be non-empty text")
        description = text
    declared = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    props = patch.get("properties")
    if props is not None:
        if not isinstance(props, Mapping):
            raise TypeError("override properties must be a mapping")
        merged = dict(declared)
        for key, value in props.items():
            if key not in declared or not isinstance(value, Mapping) or not isinstance(declared[key], Mapping):
                raise ValueError(f"override for an undeclared or malformed property: {key!r}")
            merged[key] = {**declared[key], **deepcopy(dict(value))}
            if not _narrows(declared[key], merged[key]):
                raise ValueError(f"override widens property {key!r}")
        schema = {**schema, "properties": merged}
    if "required" in patch:
        names = patch["required"]
        if not isinstance(names, list) or any(n not in declared for n in names):
            raise ValueError("override required must name declared properties")
        if not set(names) >= set(schema.get("required") or ()):
            raise ValueError("override required must keep every required property")
        schema = {**schema, "required": list(names)}
    if "omit" in patch:
        names = patch["omit"]
        if (not isinstance(names, list) or any(n not in declared for n in names)
                or set(names) & {*(schema.get("required") or ()), *(props or ())}):
            raise ValueError("override omit must name declared properties that are optional and unchanged")
        schema = {**schema, "properties": {
            key: value for key, value in schema["properties"].items() if key not in names}}
    json.dumps(schema)            # plain JSON only: a set, a NaN or an object cannot reach a model
    return description, schema


#: The model a tool list is being built for (H296): some tools speak to one family in the
#: form it was trained on. None outside a model's turn (an admin list, the registry).
_offer_model: ContextVar[str | None] = ContextVar("nerva_tool_offer_model", default=None)


def offered_model() -> str | None:
    return _offer_model.get()


@contextlib.contextmanager
def offer_for_model(model: str | None):
    token = _offer_model.set(str(model) if model else None)
    try:
        yield
    finally:
        _offer_model.reset(token)


def advertised_schema(name: str, description: str, schema: Mapping,
                      overrides: SchemaOverrides | None) -> tuple[str, dict]:
    """What a tool tells the model it accepts, now (H296): its static description and
    schema with the live override merged in, or the static ones when the hook raises
    or answers something malformed (logged once per tool until it recovers)."""
    static_description, static_schema = description, deepcopy(dict(schema))
    if overrides is None:
        return static_description, static_schema
    try:
        merged = _apply_override(static_description, static_schema, overrides())   # it never mutates
    except Exception as exc:  # noqa: BLE001 - a hook never breaks the tool list
        if name not in _OVERRIDE_WARNED:
            _OVERRIDE_WARNED.add(name)
            logger.warning("tool %s: its live schema could not be built (%s); advertising its "
                           "static schema", name, type(exc).__name__)
        return static_description, static_schema
    _OVERRIDE_WARNED.discard(name)
    return merged

#: Label keys a classifier may not set: they are the card's own identity.
_RESERVED_LABEL_KEYS = frozenset({"tool", "args", "target"})
_MAX_LABELS = 8
_MAX_LABEL_CHARS = 200
#: H507 — labels the approval answer carries as well as the card: the code-pattern
#: warnings on a gated write, which the model would otherwise never read.
_ANSWER_LABEL_KEYS = ("code_warnings", "code_warning_count")

#: Ungated, for they only propose, but what they propose is put to the owner to decide.
_PROPOSING_TOOLS = frozenset({"skill_propose", "propose_job"})

_KIND_PREFIX = "toolrpc."
#: H321 — a write on an MCP server whose definition, peer or grant cannot be told.
_NO_AUTHORITY = "mcp_authority_unknown"
_RISK_TIER = 2

# ── H297: the result envelope ────────────────────────────────────────────────

#: The longest handler-error message the model is shown beside ``tool_error``.
MAX_ERROR_CHARS = 240
#: Content-part bounds for a multimodal result (:class:`ToolContent`).
MAX_CONTENT_PARTS = 16
MAX_IMAGE_PARTS = 4
MAX_TEXT_PART_CHARS = 200_000
#: Per image, as base64 — the form a provider measures: Anthropic refuses an image
#: whose base64 data passes 5 MB, so the decoded cap is three quarters of that
#: (3,750,000 bytes encode to exactly 5,000,000 characters).
MAX_IMAGE_B64_CHARS = 5_000_000
MAX_IMAGE_BYTES = MAX_IMAGE_B64_CHARS // 4 * 3
#: Worker threads a server's sync handlers may occupy at once. A sync handler cannot
#: be cancelled — a timed-out or revoked call keeps its thread until it returns — so
#: the pool is the server's own (never the loop's default executor, which DNS and
#: every ``run_in_executor(None)`` share) and a call past the bound is refused as
#: ``tool_busy`` instead of queueing behind threads that may never come back.
SYNC_HANDLER_WORKERS = 4
#: The only image types a part may claim, each with the leading bytes it must carry:
#: a part whose bytes are not what it says it is never reaches a provider.
_IMAGE_SIGNATURES: dict[str, tuple[bytes, ...]] = {
    "image/png": (b"\x89PNG\r\n\x1a\n",),
    "image/jpeg": (b"\xff\xd8\xff",),
    "image/gif": (b"GIF87a", b"GIF89a"),
    "image/webp": (b"RIFF",),
}


class ToolContent:
    """A multimodal tool result: ordered ``text`` and ``image`` content parts.

    A handler returns one of these (never a plain dict, so a passthrough of external
    JSON cannot promote itself into image parts) when its answer is more than JSON —
    a screenshot, a rendered chart. ``structured`` is an optional JSON payload the
    caller also reads as the envelope's ``result``. Parts are validated when the
    server builds the envelope (:func:`normalize_content_parts`).
    """

    __slots__ = ("parts", "structured")

    def __init__(self, parts, *, structured=None) -> None:
        self.parts = list(parts or [])
        self.structured = structured

    @staticmethod
    def text(text: str) -> dict:
        return {"type": "text", "text": text}

    @staticmethod
    def image(data, media_type: str) -> dict:
        """An image part from raw bytes or an already base64-encoded string."""
        return {"type": "image", "media_type": media_type, "data": data}


class ContentError(ValueError):
    """A :class:`ToolContent` part is malformed or over its bounds."""


def image_signature_ok(raw: bytes, media_type: str) -> bool:
    """Do *raw*'s leading bytes carry the signature of the allowed *media_type*?"""
    signatures = _IMAGE_SIGNATURES.get(media_type) if isinstance(media_type, str) else None
    if signatures is None or not raw.startswith(signatures):
        return False
    return media_type != "image/webp" or raw[8:12] == b"WEBP"


def _image_bytes(data) -> bytes:
    if isinstance(data, (bytes, bytearray, memoryview)):
        return bytes(data)
    if isinstance(data, str):
        if len(data) > MAX_IMAGE_B64_CHARS:
            raise ContentError("image_too_large")
        try:
            return base64.b64decode(data.encode("ascii"), validate=True)
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ContentError("image_not_base64") from exc
    raise ContentError("image_data_type")


def normalize_content_parts(parts) -> list[dict]:
    """Validate and canonicalize content parts, or raise :class:`ContentError`.

    Text parts are stripped of invisible characters and bounded; image parts must
    name an allowed type, decode, carry that type's signature and fit the size cap.
    The output is plain JSON: ``{"type": "image", "media_type", "data": <base64>,
    "bytes": n}``.
    """
    if not isinstance(parts, list) or not parts:
        raise ContentError("content_empty")
    if len(parts) > MAX_CONTENT_PARTS:
        raise ContentError("too_many_parts")
    out: list[dict] = []
    images = 0
    for part in parts:
        if not isinstance(part, Mapping):
            raise ContentError("part_not_mapping")
        kind = part.get("type")
        if kind == "text":
            text = part.get("text")
            if not isinstance(text, str):
                raise ContentError("text_not_string")
            if len(text) > MAX_TEXT_PART_CHARS:
                raise ContentError("text_too_long")
            out.append({"type": "text", "text": strip_invisible(text)})
        elif kind == "image":
            images += 1
            if images > MAX_IMAGE_PARTS:
                raise ContentError("too_many_images")
            media_type = part.get("media_type")
            signatures = _IMAGE_SIGNATURES.get(media_type) if isinstance(media_type, str) else None
            if signatures is None:
                raise ContentError("image_media_type")
            raw = _image_bytes(part.get("data"))
            if not raw:
                raise ContentError("image_empty")
            if len(raw) > MAX_IMAGE_BYTES:
                raise ContentError("image_too_large")
            if not image_signature_ok(raw, media_type):
                raise ContentError("image_signature_mismatch")
            out.append({
                "type": "image",
                "media_type": media_type,
                "data": base64.b64encode(raw).decode("ascii"),
                "bytes": len(raw),
            })
        else:
            raise ContentError("part_type")
    return out


def sanitize_error(exc: BaseException, *, scrub: Callable[[str], str] | None = None,
                   limit: int = MAX_ERROR_CHARS) -> str:
    """A handler failure as one bounded, secret-free line the model may read.

    ``ExceptionType: message`` with control and invisible characters removed,
    known-pattern secrets redacted (and the broker's values, via ``scrub``), cut to
    ``limit`` characters. Never the traceback, never a frame or a local.
    """
    try:
        message = str(exc)
    except Exception:
        message = ""
    text = type(exc).__name__ + (f": {message}" if message else "")
    text = strip_invisible(text)
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = " ".join(text.split())
    # Redact the whole line before cutting it, so a secret is never half-kept.
    try:
        from .security.scanner import SecretScanner
        text = SecretScanner().redact(text)
    except Exception:
        logger.debug("tool-rpc error redaction unavailable", exc_info=True)
        text = type(exc).__name__
    if scrub is not None:
        try:
            text = scrub(text)
        except Exception:
            text = type(exc).__name__
    if len(text) > limit:
        text = text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _live(futures) -> set:
    """The futures in *futures* whose thread has not returned yet."""
    return {future for future in tuple(futures or ()) if not future.done()}


class AskedInstead(Exception):
    """An ungated tool did not act: the hub put its own card for this call to the owner (H305). ``answer`` is what
    :meth:`ToolRPCServer.handle` said of that card, and becomes the answer of the call."""

    def __init__(self, answer: Mapping) -> None:
        super().__init__(str(answer.get("reason") or ""))
        self.answer = dict(answer)


class SyncHandlerBusy(RuntimeError):
    """Every sync-handler worker of this server is still running a call (H297)."""


def _is_async_callable(handler) -> bool:
    target = handler
    while isinstance(target, functools.partial):
        target = target.func
    return (inspect.iscoroutinefunction(target)
            or (callable(target) and inspect.iscoroutinefunction(type(target).__call__)))


def _tool_rpc_call_contract_template() -> ContractTemplate:
    """Contract form of the existing gated Tool-RPC approval path."""
    def tool_kind(view, now):
        tool = view.get("tool")
        kind = view.get("kind")
        return isinstance(tool, str) and bool(tool) and kind == f"{_KIND_PREFIX}{tool}"

    def gated_tool(view, now):
        return view.get("gated") is True

    def target_matches_tool(view, now):
        return view.get("target") == view.get("tool")

    def args_keys_are_safe(view, now):
        keys = view.get("args_keys")
        return (
            isinstance(keys, list)
            and all(isinstance(k, str) for k in keys)
            and keys == sorted(keys)
        )

    return ContractTemplate(kind="tool_rpc_call", constraints=(
        predicate("tool_kind", tool_kind, reason="invalid_kind"),
        predicate("gated_tool", gated_tool, reason="not_gated"),
        predicate("target_matches_tool", target_matches_tool,
                  reason="target_mismatch"),
        predicate("args_keys_are_safe", args_keys_are_safe,
                  reason="bad_args_keys"),
    ), description="Admissibility for governed gated Tool-RPC calls.")


TOOL_RPC_CALL_CONTRACT = _tool_rpc_call_contract_template()


class ToolRPCValidationError(ValueError):
    """Bounded public denial raised by a tool-specific argument preflight."""

    def __init__(self, reason: str = "validation_failed", *, detail: str = "") -> None:
        #: One sentence beside the code, for a refusal the owner can act on.
        self.detail = str(detail or "")[:300]
        normalized = str(reason or "validation_failed")
        if (
            len(normalized) > 80
            or not normalized.replace("_", "").isalnum()
        ):
            normalized = "validation_failed"
        self.reason = normalized
        super().__init__(normalized)


def _effect_declaration(
    risk: str | None, rollback: RollbackContract | None, *, gated: bool,
) -> tuple[str, RollbackContract | None] | None:
    """H325 — check one ``register_tool(risk=…, rollback=…)`` declaration.

    A rollback without a risk, an unknown risk, a gated tool that calls itself
    read-only, a read-only tool that claims to roll something back, and a tool that
    changes state without saying how it is rolled back are all refused at
    registration, so the capability registry never has to guess."""
    if risk is None:
        if rollback is not None:
            raise ValueError("a rollback contract needs a declared risk")
        return None
    if type(risk) is not str or risk not in RISK_LEVELS:
        raise ValueError(f"risk must be one of {sorted(RISK_LEVELS)}")
    if rollback is not None and not isinstance(rollback, RollbackContract):
        raise ValueError("rollback must be a RollbackContract")
    if risk == "read_only":
        if gated:
            raise ValueError("a gated tool is external or mutating, never read_only")
        if rollback is not None and rollback.mode != "none":
            raise ValueError("a read_only tool has nothing to roll back")
    elif rollback is None or rollback.mode == "none":
        raise ValueError("a tool that changes state declares how it is rolled back")
    return risk, rollback


def _callable_identity(fn) -> str:
    """``module:qualname`` of a callable (a partial or bound method reads through)."""
    inner = getattr(fn, "func", fn)
    inner = getattr(inner, "__func__", inner)
    module = getattr(inner, "__module__", None) or type(inner).__module__
    qualname = getattr(inner, "__qualname__", None) or type(inner).__qualname__
    return f"{module}:{qualname}"


class ToolRPCServer:
    """Allowlisted, risk-gated, secret-scrubbed tool surface for sandboxed code."""

    def __init__(self, secret_broker=None, enqueue: Optional[Callable] = None,
                 audit=None, agent: str = "jarvis", kernel=None,
                 execution_context_check: Optional[Callable] = None,
                 file_origin_lookup: Optional[Callable] = None,
                 conversation_lookup: Optional[Callable] = None) -> None:
        self._tools: dict[str, dict] = {}
        # H399 — the registrar's word on whether calls to a tool may overlap other
        # calls of the same model step. Kept beside the spec, not in it: the spec is
        # hashed for consent registration and the offer rows are snapshotted, and a
        # scheduling hint must move neither.
        self._parallel_safe: dict[str, bool] = {}
        # H325 — what a call does to state, in the capability vocabulary. Beside the
        # spec for the same reason as ``_parallel_safe``: the consent hash and the
        # snapshotted offer rows must not move when a tool says what it writes.
        self._effects: dict[str, tuple[str, RollbackContract | None]] = {}
        # G11 (H545) — a tool offered to one conversation only (an MCP server an editor
        # handed over for that session): absent from :meth:`tools` and refused by
        # :meth:`handle` whenever its predicate is not true. Beside the spec, like the two
        # above, so the consent hash and the snapshotted offer rows do not move.
        self._visible: dict[str, Callable[[], bool]] = {}
        # H294 — what each registrar declared its tool stands on; read by the tool profile.
        self._available: dict[str, Callable[[], bool]] = {}
        self._on_queued: dict[str, Callable[[int], None]] = {}
        self._places: dict[str, Callable[[dict, Any], Optional[dict]]] = {}
        # H321 — the MCP server and the server's own tool a name stands for.
        self._mcp_targets: dict[str, tuple[str, str]] = {}
        self._secrets = secret_broker
        self._enqueue = enqueue
        # H672 — set by the hub: ``ToolProfileResolver.refusal_for`` and the reader of who asked for
        # a card's call. Without them an approved call is held to its registration alone.
        self.refusal_for: Callable[[Mapping, Mapping], str | None] | None = None
        self.asked_under: Callable[[object], Mapping | None] | None = None
        self._audit = audit
        self.agent = agent
        self._kernel = kernel   # ORIZONT-24 K1 wave-3: bound kernel.authorize (default-off)
        self._execution_context_check = execution_context_check
        self._file_origin_lookup = file_origin_lookup
        # H554: task -> the conversation an approved MCP call's consent and spend count for.
        self._conversation_lookup = conversation_lookup
        #: D05: ``session_checkouts.SessionCheckouts``, set by the hub that owns the conversations.
        self.checkouts = None
        # H297: sync handlers run on this server's own bounded pool (created on the
        # first sync call); `_sync_slots` counts threads still running, including a
        # call whose caller timed out or was cancelled, and `_sync_threads` keeps each
        # name's running threads — registered or revoked — so a name cannot be
        # re-registered while an old handler under it can still act. Kept beside the
        # spec, not in it: the spec's keys are the consent registration's contract.
        self._sync_executor: ThreadPoolExecutor | None = None
        self._sync_slots = threading.BoundedSemaphore(SYNC_HANDLER_WORKERS)
        self._sync_threads: dict[str, set[Future]] = {}

    # ── registration (the allowlist) ─────────────────────────────────────────

    def register_tool(
        self,
        name: str,
        handler: Handler,
        gated: bool = False,
        description: str = "",
        input_schema: Optional[dict] = None,
        capability_id: str | None = None,
        preflight: Preflight | None = None,
        trusted_execution: bool = False,
        untrusted_output: bool = False,
        gated_intake: GatedIntake | None = None,
        classifier: Classifier | None = None,
        max_result_bytes: int | None = None,
        schema_overrides: SchemaOverrides | None = None,
        gated_review: GatedReview | None = None,
        consent_revision: str | None = None,
        parallel_safe: bool | None = None,
        risk: str | None = None,
        rollback: RollbackContract | None = None,
        visible: Callable[[], bool] | None = None,
        replace: bool = False,
        available: Callable[[], bool] | None = None,
        mcp_target: tuple[str, str] | None = None,
        on_queued: Callable[[int], None] | None = None,
        place: Callable[[dict, Any], Optional[dict]] | None = None,
    ) -> "ToolRPCServer":
        """Expose one tool. ``gated=True`` ⇒ external/mutating ⇒ needs approval.

        ``replace`` (H294) is the registrar's explicit word that it means to take over
        a name that is already registered. Without it a registered name is refused
        (``ValueError``) and the standing registration stays exactly as it was: its
        handler, its gate, its ``visible`` rule, its declared effect and the
        registration id approvals and room grants are bound to. So the last writer
        does not win, and a second registrar cannot turn a gated tool into an inline
        one by reusing its name. ``replace=True`` swaps the whole registration
        (nothing of the old one is inherited), is logged, and is still refused while
        a call to the tool is in flight. It must be a real ``bool``. A name revoked
        with :meth:`unregister_tool` is free again and needs no such word. A
        registration refused for any reason changes nothing.

        ``untrusted_output=True`` declares that what the handler returns is content
        from outside the box (a web page, a search result, an OSINT lookup). The tool
        loop fences such a result as DATA before the model reads it and raises the
        turn's recall taint so an action built from it queues for approval
        (Hermes absorption 5a). The declaration is per tool, never per call.

        ``classifier`` (H506) lets the registrar say that *some* calls to this tool
        are a distinct class the owner must be told about — a ``file_write`` whose
        target steers a future run (``SOUL.md``, ``AGENTS.md``, ...) is not the same
        ask as a ``file_write`` to a scratch note. Its labels are stamped onto the
        approval card the owner reads, and :meth:`execute` re-derives them and
        refuses a call whose approved card did not carry the class it belongs to —
        so a classed call can only ever run off an approval that named the class.
        Gated tools only: an ungated tool never produces a card to label.

        ``mcp_target`` (H321) is ``(server, tool)`` for a tool that runs on a connected MCP
        server. A gated one crosses the Action Kernel as ``mcp.mutating`` under that server's
        name, with the class its classifier gave as the authority: the digest of the tool's
        definition, its peer and the owner's grant that the approval card is bound to. A call
        whose authority cannot be told is refused.

        ``gated_review`` is an async, registrar-owned continuation for a trusted
        custom intake. It sees the finalized arguments and persisted task id
        before the turn records a pending manual approval. A returned dict is
        the registrar's result; ``None`` or an error keeps manual handling.

        ``max_result_bytes`` is this tool's own statement of how much it may put in
        the context window (H298). It is the fourth rung of the threshold ladder —
        below a pinned tool and the owner's override, above the global default — and
        is the rung only the registrar can fill: a tool that knows its output is
        always small says so here rather than waiting for someone to configure it.

        ``schema_overrides`` (H296) is a zero-argument hook that tells the model what
        this install can do right now: the targets actually registered, the actions
        this driver accepts, the rooms that have a speaker. It is called every time
        the tool list is built and merged over the static schema (see
        :func:`advertised_schema`); a hook that raises or answers something
        malformed is logged and the static schema is advertised instead. It narrows
        what is advertised; the handler's own checks still decide every call.

        ``parallel_safe`` (H399) says whether a call to this tool may overlap other
        calls of the same model step. ``False`` makes every call to it a barrier the
        tool loop runs alone, in provider order (a writer that two concurrent calls
        could interleave on). ``True`` keeps the concurrent default. ``None``
        (undeclared) fails closed for a gated tool — the loop treats it as a barrier,
        since a gated review may run the effect inside the step — and stays
        concurrent for an ungated one. Like ``max_result_bytes`` it is not part of
        :meth:`tools`.

        ``risk`` and ``rollback`` (H325) say what a call does to state, in the
        capability vocabulary (``capability_manifests.RISK_LEVELS`` and
        :class:`RollbackContract`). The capability registry labels the tool with them,
        so an ungated tool that writes (the owner's memory, the board, a pending
        proposal) is not described as read-only. ``read_only`` takes no rollback, or a
        ``none`` one; any other risk names how its effect is rolled back; a gated tool
        is never ``read_only``. Every ungated built-in declares one
        (``tests/test_tool_surface.py``). Like ``parallel_safe`` it is not part of
        :meth:`tools` or of the consent registration: read it with
        :meth:`declared_effect`.

        ``visible`` (G11, H545) narrows who is offered the tool: when given, the tool is
        left out of :meth:`tools` and refused by :meth:`handle` (as if not registered)
        unless the predicate answers ``True``; a predicate that raises hides it. An
        approved card still runs through :meth:`execute`, which the owner decided.
        A ``visible`` that is not callable refuses the whole registration (H294), so a
        tool is never left on the allowlist without the gate it asked for.

        ``available`` (H294) is the registrar's check of what the tool stands on: a
        sandbox, a peer, a memory. While it does not answer true the tool profile
        withholds the tool from a model turn with the code ``backend_unavailable``, which the
        Inspector shows, and refuses the model's call to it. The tool stays registered
        and listed by :meth:`tools`: a caller outside a model turn reaches the handler,
        whose own refusal names what is missing. Checks are read with
        :meth:`availability_checks` and cached by the profile (H295). Like ``visible``
        it must be callable, and belongs to this registration only.

        ``on_queued`` (H246) is called with the number of the card when a call waits for
        approval, still in the turn that asked: the approved call runs outside any turn, and a
        tool whose answer comes much later has to know the conversation it belongs to.
        While that call runs, :func:`running_card` is the same number.
        """
        if name in BRIDGE_TOOL_NAMES:
            # G8 (H585): the tool-search bridge names are the loop's, unwrapped before a
            # call reaches this server; a tool registered under one would make the bridge
            # itself an authorizable action.
            raise ValueError(f"tool name is reserved for the tool-search bridge: {name}")
        if type(replace) is not bool:
            raise ValueError("replace must be a bool")
        if parallel_safe is not None and type(parallel_safe) is not bool:
            raise ValueError("parallel_safe must be a bool or None")
        effect = _effect_declaration(risk, rollback, gated=bool(gated))
        if max_result_bytes is not None:
            try:
                max_result_bytes = int(max_result_bytes)
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError("max_result_bytes must be a byte count") from exc
            if max_result_bytes <= 0:
                raise ValueError("max_result_bytes must be positive")
        if consent_revision is not None and (
            type(consent_revision) is not str or not 0 < len(consent_revision) <= 128
            or not all(char.isascii() and (char.isalnum() or char in "._:-")
                       for char in consent_revision)
        ):
            raise ValueError("consent_revision must be a bounded machine identifier")
        if trusted_execution and not gated:
            raise ValueError("trusted execution is only valid for gated tools")
        if gated_intake is not None and (
            not callable(gated_intake) or not gated or not trusted_execution
        ):
            raise ValueError("custom intake requires a trusted gated tool")
        if gated_review is not None and (
            not gated or not trusted_execution or gated_intake is None
            or not callable(gated_review)
            or not (inspect.iscoroutinefunction(gated_review)
                    or inspect.iscoroutinefunction(type(gated_review).__call__))
        ):
            raise ValueError("gated review requires async trusted custom intake")
        if classifier is not None and (not callable(classifier) or not gated):
            raise ValueError("a call classifier requires a gated tool")
        if schema_overrides is not None and not callable(schema_overrides):
            raise ValueError("schema_overrides must be a zero-argument callable")
        if visible is not None and not callable(visible):
            # H294: checked before anything is installed, so a refused registration
            # never leaves the tool on the allowlist without its availability rule.
            raise ValueError("visible must be a zero-argument callable")
        if available is not None and not callable(available):
            raise ValueError("available must be a zero-argument callable")
        if mcp_target is not None and not (
                isinstance(mcp_target, tuple) and len(mcp_target) == 2
                and all(isinstance(part, str) and part for part in mcp_target)):
            raise ValueError("mcp_target must be the server's name and the tool's")
        if capability_id is not None:
            if (
                not isinstance(capability_id, str)
                or not capability_id
                or len(capability_id) > 128
                or any(not (char.isalnum() or char in ":._-*") for char in capability_id)
            ):
                raise ValueError("capability_id must be a bounded machine identifier")
            if any(
                existing_name != name and spec.get("capability_id") == capability_id
                for existing_name, spec in self._tools.items()
            ):
                raise ValueError(f"capability_id already registered: {capability_id}")
        schema = input_schema if input_schema is not None else {
            "type": "object",
            "properties": {},
        }
        existing = self._tools.get(name)
        if existing is not None and not replace:
            # H294: the name is someone's registration. Refused before anything is
            # touched, so a registrar that merely reuses the name cannot swap the
            # standing handler, gate, availability rule or declared effect.
            raise ValueError(f"tool name already registered: {name}")
        if existing is not None and existing.get("active_tasks"):
            raise RuntimeError(f"tool has in-flight calls: {name}")
        if _live(self._sync_threads.get(name)):
            # H297: a sync handler still running on its thread (a revoked one too)
            # can still act; a new handler under the same name waits until it returns.
            raise RuntimeError(f"tool has in-flight calls: {name}")
        self._sync_threads.pop(name, None)
        spec = {
            "handler": handler,
            "_grouping_epoch": uuid.uuid4().hex,
            "gated": bool(gated),
            "description": description,
            "input_schema": deepcopy(schema),
            "capability_id": capability_id,
            "preflight": preflight,
            "trusted_execution": bool(trusted_execution),
            "untrusted_output": bool(untrusted_output),
            "gated_intake": gated_intake,
            "gated_review": gated_review,
            "classifier": classifier,
            "max_result_bytes": max_result_bytes,
            "schema_overrides": schema_overrides,
            "consent_revision": consent_revision,
            "active_tasks": set(),
        }
        spec["_consent_registration_key"] = trusted_registration_key(name, spec)
        if existing is not None:
            # H294: only reached with replace=True. Approvals and room grants bound to
            # the old registration stop being live here, so the swap leaves a trace.
            logger.warning("tool-rpc: tool %r replaced by its registrar (replace=True), now %s",
                           name, _callable_identity(handler))
        self._tools[name] = spec
        if parallel_safe is None:
            self._parallel_safe.pop(name, None)
        else:
            self._parallel_safe[name] = parallel_safe
        if effect is None:
            self._effects.pop(name, None)
        else:
            self._effects[name] = effect
        if visible is None:
            self._visible.pop(name, None)
        else:
            self._visible[name] = visible
        if on_queued is None:
            self._on_queued.pop(name, None)
        else:
            self._on_queued[name] = on_queued
        if place is None:
            self._places.pop(name, None)
        else:
            self._places[name] = place
        if available is None:
            self._available.pop(name, None)
        else:
            self._available[name] = available
        if mcp_target is None:
            self._mcp_targets.pop(name, None)
        else:
            self._mcp_targets[name] = mcp_target
        return self

    def availability_checks(self) -> dict[str, Callable[[], bool]]:
        """H294 — ``{tool: check}`` for the registered tools that declared ``available``."""
        return dict(self._available)

    def _is_visible(self, name: str) -> bool:
        predicate = getattr(self, "_visible", {}).get(name)
        if predicate is None:
            return True
        try:
            return predicate() is True
        except Exception:
            return False

    async def unregister_tool(
        self,
        name: str,
        *,
        cancel_inflight: bool = False,
        timeout: float = 5.0,
    ) -> bool:
        """Deny new calls immediately, then drain or cancel calls already running.

        A sync handler (H297) cannot be cancelled: its thread runs until the function
        returns. Its call is waited for up to ``timeout`` like any other; a thread
        still alive after that is kept under the name, so :meth:`register_tool`
        refuses the same name until it has returned (:meth:`inflight_threads`).
        """
        key = str(name or "")
        spec = self._tools.pop(key, None)
        if spec is None:
            return False
        self._parallel_safe.pop(str(name or ""), None)
        self._effects.pop(key, None)
        getattr(self, "_visible", {}).pop(key, None)
        self._available.pop(key, None)
        self._on_queued.pop(key, None)
        self._places.pop(key, None)
        self._mcp_targets.pop(key, None)
        current = asyncio.current_task()
        tasks = [task for task in tuple(spec.get("active_tasks", ())) if task is not current]
        if cancel_inflight:
            for task in tasks:
                task.cancel()
        if tasks:
            try:
                await asyncio.wait_for(
                    asyncio.gather(*tasks, return_exceptions=True),
                    timeout=max(0.01, min(30.0, float(timeout))),
                )
            except TimeoutError:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        threads = _live(self._sync_threads.get(key))
        if threads:
            _done, pending = await asyncio.wait(
                [asyncio.wrap_future(future) for future in threads],
                timeout=max(0.01, min(30.0, float(timeout))),
            )
            for waiter in pending:
                waiter.cancel()
            alive = _live(threads)
            if alive:
                logger.warning("tool-rpc: %d sync call(s) of revoked tool %s still running",
                               len(alive), key)
        return True

    def inflight_threads(self, name: str) -> int:
        """Sync-handler threads of *name* still running, registered or revoked (H297)."""
        return len(_live(self._sync_threads.get(str(name or ""))))

    def tools(self, *, live: bool = True) -> "list[dict]":
        """The registered tools as the model is offered them. ``live=False`` leaves the
        H296 overrides out: their answers name the owner's speakers, rooms and machines,
        so a surface that answers without a token serves the static schema."""
        tools = []
        for name, spec in sorted(self._tools.items()):
            if not self._is_visible(name):
                continue
            description, schema = advertised_schema(
                name, spec["description"], spec["input_schema"],
                spec.get("schema_overrides") if live else None)
            row = {
                "name": name,
                "gated": spec["gated"],
                "description": description,
                "input_schema": schema,
            }
            if spec.get("capability_id"):
                row["capability_id"] = spec["capability_id"]
            if spec.get("untrusted_output"):
                # Only when declared: rows of trusted tools stay byte-identical, so the
                # tool-profile snapshot and the pinned allowlists do not move.
                row["untrusted_output"] = True
            tools.append(row)
        return tools

    def mcp_target(self, name: str) -> tuple[str, str] | None:
        """``(server, tool)`` of a tool that runs on a connected MCP server, else None."""
        return self._mcp_targets.get(str(name or ""))

    def declared_result_bytes(self, name: str) -> int | None:
        """What this tool said about its own output size, if it said anything.

        Deliberately not part of :meth:`tools`: that list is snapshotted and shipped
        to the model, and a budgeting detail is neither the model's business nor
        something that should move a pinned allowlist.
        """
        spec = self._tools.get(str(name or ""))
        return None if spec is None else spec.get("max_result_bytes")

    def declares_parallel_safe(self, name: str) -> bool | None:
        """H399 — the tool's declared parallel safety, or None when it said nothing."""
        return getattr(self, "_parallel_safe", {}).get(str(name or ""))

    def declared_effect(self, name: str) -> tuple[str, RollbackContract | None] | None:
        """H325 — the ``(risk, rollback)`` the tool declared, or None when it said nothing."""
        return getattr(self, "_effects", {}).get(str(name or ""))

    def declares_untrusted_output(self, name: str) -> bool:
        """Whether this tool said what it returns comes from outside the box."""
        spec = self._tools.get(str(name or ""))
        return bool(spec and spec.get("untrusted_output"))

    def allows(self, name: str) -> bool:
        return name in self._tools

    def is_gated(self, name: str) -> bool:
        """Whether *name* asks for approval; a tool that is not registered counts as one that does."""
        spec = self._tools.get(name)
        return spec is None or bool(spec["gated"])

    def queues_as_tool_call(self, name: str) -> bool:
        """Whether *name* is registered right now as a gated tool whose approval card is
        ``toolrpc.<name>`` (a tool with an intake of its own queues a kind of its own).
        A tool hidden from this conversation counts: its card is still its card."""
        spec = self._tools.get(name)
        return spec is not None and spec["gated"] is True and spec.get("gated_intake") is None

    def registered_capabilities(self) -> dict[str, str | None]:
        """Every registered tool name and its capability id (``None`` when it declared
        none), hidden tools included. Read-only; H566 uses it to keep an extension from
        taking a core tool's name or tearing one down."""
        return {name: spec.get("capability_id") for name, spec in self._tools.items()}

    def remote_profile(self, name: str) -> Optional[dict]:
        """H658 — what a room grant must know about a registered tool: whether it is
        gated and whether it runs only from a trusted execution context (such a tool is
        never offered to a member on another machine). ``None`` when not registered."""
        spec = self._tools.get(name)
        if spec is None:
            return None
        handler = spec.get("handler")
        predicate = getattr(self, "_visible", {}).get(name)
        return {"gated": bool(spec["gated"]),
                "trusted_execution": bool(spec.get("trusted_execution")),
                # review m3: what stands behind the name. The registration id changes on
                # every ``register_tool``, so a handler swapped under the same name moves
                # a room grant's policy digest even when module and qualname match.
                "handler": _callable_identity(handler),
                "registration": str(spec.get("_grouping_epoch") or ""),
                # G11: the visibility rule (its identity) and whether it holds right now.
                "visibility": _callable_identity(predicate) if predicate is not None else "",
                "visible": self._is_visible(name)}

    def place_of(self, name: str, args: dict, answer: Any = None) -> Optional[dict]:
        """H544 — which file, and which lines of it, a call is about, for the client of the turn that
        shows it; None for a tool that names no file. With *answer*, of the call that has run. It may
        read the file: never on the event loop."""
        find = self._places.get(name)
        return find(args, answer) if find is not None else None

    def classify_call(self, name: str, args: dict):
        """H658 — the H506 labels for one call (``(labels, None)``/``(None, reason)``),
        so an approval card raised elsewhere carries the class ``execute`` re-derives."""
        spec = self._tools.get(name)
        if spec is None:
            return None, "tool_not_allowed"
        return self._classify(spec, args)

    # ── the RPC entry point ──────────────────────────────────────────────────

    async def handle(self, request: dict, *, actor: Optional[str] = None,
                     _execution_check: Callable[[str, Mapping], bool] | None = None) -> dict:
        from .tool_recovery import active_capture, track

        draft = active_capture.get()
        if draft is not None and draft.tools and not draft.closed:
            # Await the durable marker before reading the registration or checking admission.
            name = str((request or {}).get("tool", ""))
            registration = self._tools.get(name)
            async with track(draft, name) as attempt:
                if (str((request or {}).get("tool", "")) != name
                        or self._tools.get(name) is not registration):
                    return {"ok": False, "reason": "registration_changed", "tool": name}
                return await self._handle(request, actor, _execution_check, attempt)
        return await self._handle(request, actor, _execution_check, None)

    async def _handle(self, request, actor, _execution_check, attempt):
        effective_actor = actor or self.agent
        name = str((request or {}).get("tool", ""))
        args = (request or {}).get("args") or {}
        def refused(reason: str, **extra) -> dict:
            from .turn_outcome import record_tool_refused

            record_tool_refused()
            return {"ok": False, "reason": reason, "tool": name, **extra}

        from .llm.auxiliary_routes import note_tool_answer
        from .turn_runtime import run_stopped

        if run_stopped():
            return refused("turn_abandoned")      # H061: the hub ended the turn this call belongs to
        if not isinstance(args, dict):
            return refused("bad_args")
        if name in BRIDGE_TOOL_NAMES:
            # G8 (H585): the agent loop unwraps ``tool_call`` into the real tool before it
            # calls here, so every gate below sees the real name. A bridge name arriving
            # here was not unwrapped (a script, a stale caller): never dispatch it.
            return refused("bridge_not_unwrapped")

        from .job_toolsets import allows, still_allows
        if not allows(name):
            return refused("job_toolset_not_allowed")
        if not still_allows(name):
            return refused("tool_not_allowed")

        spec = self._tools.get(name)
        if spec is None or not self._is_visible(name):
            # Not on the allowlist — the sandbox cannot reach it. A tool scoped to another
            # conversation (G11) answers exactly like one that does not exist.
            return refused("tool_not_allowed")

        if spec.get("gated_review") is not None:
            # Preflight may rewrite nested values; it must not mutate a caller's
            # request while finalizing a reviewed operation.
            try:
                args = deepcopy(args)
            except Exception:
                return refused("validation_failed")

        # The agent loop alone supplies this private callback out of band. It
        # rechecks the current profile synchronously, after the independent job
        # restriction and before preflight, approval intake, or a handler can act.
        if _execution_check is not None:
            try:
                allowed = _execution_check(name, {"name": name, "gated": spec["gated"]})
            except Exception:
                allowed = False
            if allowed is not True:
                return refused("tool_not_allowed")
        # H668 — plan mode: while the owner keeps this conversation in plan mode only a
        # tool that declared itself read_only runs; a gated tool is refused before its
        # preflight, intake or approval card, with the Action Kernel on or off.
        from .kernel.plan_mode import tool_denial as _plan_mode_tool_denial

        effect = self.declared_effect(name)
        try:
            planned = _plan_mode_tool_denial(name, gated=bool(spec["gated"]),
                                             risk=effect[0] if effect else None)
        except Exception:  # noqa: BLE001 — fail closed
            planned = "plan mode: state unavailable"
        if planned is not None:
            self._record("toolrpc.plan_mode_denied", f"{name}: {planned}", agent=effective_actor)
            return refused("plan_mode", detail=planned)
        asked = args
        with _preflight_scope(effective_actor, card=False):
            args, denial = self._run_preflight(spec, args, name)
        if denial is not None:
            from .turn_outcome import record_tool_refused
            record_tool_refused()
            return denial
        if spec["gated"]:
            # The owner's yes is asked only for a call that the tool can take. The names are read as
            # they came, the values as the tool's own preflight leaves them for the card.
            wrong = self._argument_problem(name, spec, asked, args)
            if wrong is not None:
                return refused("bad_args", detail=f"{name} {wrong}. The owner was not asked and nothing ran.")

        if spec["gated"] or name in _PROPOSING_TOOLS:
            from .approval_outcomes import DENIAL_STOP_NOTICE, denial_stop

            stopped = denial_stop()
            if stopped is not None:        # H486: before the kernel, an intake or a card
                self._record("toolrpc.denial_stop", name, agent=effective_actor)
                return refused("guardian_denied", guardian=stopped, notice=DENIAL_STOP_NOTICE)
        if spec["gated"]:
            # External/mutating tool: never runs from the sandbox. Enqueue an
            # ask-tier governed task; the script gets back "approval_required".
            contract_payload = {
                "kind": f"{_KIND_PREFIX}{name}",
                "tool": name,
                "target": name,
                "agent": effective_actor,
                "risk_tier": _RISK_TIER,
                "gated": True,
                "args_keys": sorted(args.keys()),
            }
            try:
                decision = TOOL_RPC_CALL_CONTRACT.evaluate(
                    contract_payload, now=time.time())
            except Exception:
                logger.warning("tool-rpc contract evaluation failed", exc_info=True)
                return refused("contract_error")
            if not decision.admissible:
                reason = decision.reason or "contract_denied"
                self._record(
                    "toolrpc.contract_denied",
                    f"{name}: {reason}",
                    agent=effective_actor,
                )
                return refused(reason)

            # A server-owned intake can bind one finalized action/task tuple
            # through the production mediation bridge. It owns BOTH the kernel
            # gate and governed enqueue; call data cannot select this callback.
            intake = spec.get("gated_intake")
            if intake is not None:
                labels, denial = self._classify(spec, args)
                if denial is not None:
                    self._record(
                        "toolrpc.classify_failed", f"{name}: {denial}", agent=effective_actor)
                    return refused(denial)
                review = spec.get("gated_review")
                if review is not None:
                    try:
                        finalized_args = deepcopy(args)
                        intake_args = deepcopy(finalized_args)
                    except Exception:
                        return refused("validation_failed")
                else:
                    intake_args = args
                try:
                    from .approval_outcomes import tool_approval_scope
                    from .live_changes import card_of
                    # H300: tie the queued card to this turn, so a stopped chat can say on
                    # reopen whether it ran. An intake that opens its own scope replaces this.
                    with tool_approval_scope(name), card_of(name):
                        if attempt:
                            attempt.dispatch()
                        task_id = intake(effective_actor, intake_args)
                        if attempt:
                            attempt.task_id = task_id
                except ToolRPCValidationError as exc:
                    return refused(exc.reason)
                except TaskNotSignable as exc:
                    return refused("request_cannot_be_signed", detail=str(exc))
                except UnattendedRefused as exc:   # H676: the model reads why, and what to do instead
                    return refused(UnattendedRefused.REASON, detail=str(exc))
                except KernelRefused as exc:
                    self._record("toolrpc.kernel_denied", f"{name}: {exc.kernel_reason}", agent=effective_actor)
                    return refused("kernel_denied", detail=str(exc))
                except TaskQueueError as exc:
                    logger.warning("tool-rpc bound intake queue refused: %s", exc)
                    return refused("enqueue_failed", detail=str(exc))
                except Exception:
                    logger.warning("tool-rpc bound intake failed", exc_info=True)
                    return refused("enqueue_failed")
                self._record("toolrpc.gated", name, agent=effective_actor)
                if review is not None:
                    if attempt:
                        # Review can wait for an owner decision. Keep the task link across a crash.
                        await attempt.save()
                    if self._tools.get(name) is not spec:
                        return {"ok": False, "reason": "registration_changed", "tool": name,
                                "task_id": task_id}
                    if type(task_id) is int and task_id > 0:
                        try:
                            reviewed = await review(effective_actor, deepcopy(finalized_args), task_id)
                        except asyncio.CancelledError:
                            raise
                        except Exception:
                            logger.warning("tool-rpc gated review unavailable; manual approval retained")
                            reviewed = None
                        if self._tools.get(name) is not spec:
                            return {"ok": False, "reason": "registration_changed", "tool": name,
                                    "task_id": task_id}
                        if type(reviewed) is dict:
                            note_tool_answer(name, reviewed)
                            return reviewed
                decided = await self._decided_in_turn(name, spec, task_id, attempt)
                if decided is not None:
                    return decided
                # The caller of the *turn* only ever sees the loop's prose reply, so
                # the id is noted here too — where it is known — for the collector the
                # turn holds. Reporting only: the row stays proposed either way.
                record_pending_approval(task_id)
                from .turn_outcome import record_tool_queued

                if type(task_id) is int and task_id > 0:
                    record_tool_queued()
                answer = {"ok": False, "reason": "approval_required", "tool": name, "task_id": task_id}
                answer.update({key: labels[key] for key in _ANSWER_LABEL_KEYS if key in labels})
                return answer

            # ORIZONT-24 K1 wave-3: mediate the gated tool through the Action Kernel
            # first (default-off). A DENY (halted kill-switch / over-budget / runaway
            # loop) refuses it before it even reaches the approval queue.
            authority = None
            if self._is_mcp(name, spec):
                bound, unknown = self._classify(spec, args)
                if unknown is not None:
                    self._record("toolrpc.classify_failed", f"{name}: {unknown}", agent=effective_actor)
                    return refused(unknown)
                authority = bound.get("class")
                if authority is None or name not in self._mcp_targets:
                    return refused(_NO_AUTHORITY)
            denied = self._kernel_denial(name, args, effective_actor, authority=authority)
            if denied is not None:
                self._record(
                    "toolrpc.kernel_denied",
                    f"{name}: {denied}",
                    agent=effective_actor,
                )
                if closed_door(denied):      # H676: the answer the intake gives with the kernel off
                    return refused(UnattendedRefused.REASON, detail=str(UnattendedRefused.at(denied)))
                return refused("kernel_denied", detail=denied)
            if self._enqueue is None:
                return {"ok": False, "reason": "approval_required", "tool": name}
            # H506 — the card the owner reads must say what class of thing this is.
            # A file_write to SOUL.md and one to notes.txt used to be byte-identical
            # asks; the classifier's labels ride on the payload and, when it names a
            # class, in the title, so the owner decides knowing.
            labels, denial = self._classify(spec, args)
            if denial is not None:
                self._record(
                    "toolrpc.classify_failed", f"{name}: {denial}", agent=effective_actor)
                return refused(denial)
            payload = {"tool": name, "args": args, "target": name}
            payload.update(labels)
            q_inputs = _quarantine_inputs_for_call(args)
            if q_inputs:
                irrev = IRREVERSIBLE_DEFAULT | ({name} if spec.get("irreversible") else set())
                q_verdict = QuarantinePolicy(irreversible=irrev).check_step(name, q_inputs)
                if q_verdict["requires_approval"]:
                    payload["quarantine_reason"] = q_verdict["reason"]
            title = f"Tool '{name}' via RPC"
            notice = labels.get("notice")
            if isinstance(notice, str) and notice:
                title = f"{title} — {notice}"
            try:
                from .approval_outcomes import tool_approval_scope
                from .autonomy.approval_grouping import model_request_scope
                with tool_approval_scope(name), model_request_scope(
                    actor=effective_actor, tool=name, args=args, epoch=spec.get('_grouping_epoch'),
                    registration_is_live=lambda: self._tools.get(name) is spec,
                    registration_key=spec.get('_consent_registration_key'),
                    registration_key_is_live=lambda candidate: (
                        self._tools.get(name) is spec
                        and trusted_registration_key(name, spec) == candidate),
                ):
                    if attempt:
                        attempt.dispatch()
                    task_id = self._enqueue(
                        effective_actor, f"toolrpc.{name}", title,
                        payload=payload,
                        risk_tier=_RISK_TIER, autonomy_level="ask", origin="generated")
                    if attempt:
                        attempt.task_id = task_id
            except TaskNotSignable as exc:
                return refused("request_cannot_be_signed", detail=str(exc))
            except UnattendedRefused as exc:
                return refused(UnattendedRefused.REASON, detail=str(exc))
            except KernelRefused as exc:
                self._record("toolrpc.kernel_denied", f"{name}: {exc.kernel_reason}", agent=effective_actor)
                return refused("kernel_denied", detail=str(exc))
            except TaskQueueError as exc:
                logger.warning("tool-rpc gated enqueue queue refused: %s", exc)
                return refused("enqueue_failed", detail=str(exc))
            except Exception:
                logger.warning("tool-rpc gated enqueue failed", exc_info=True)
                return refused("enqueue_failed")
            self._record("toolrpc.gated", name, agent=effective_actor)
            # H594: once approved it runs outside any turn; what it touches counts for this session.
            project_context.note_task(task_id)
            on_queued = self._on_queued.get(name)
            if on_queued is not None and type(task_id) is int and task_id > 0:
                try:
                    on_queued(task_id)
                except Exception:
                    logger.warning("tool '%s' could not note the chat its request came from", name, exc_info=True)
            decided = await self._decided_in_turn(name, spec, task_id, attempt)
            if decided is not None:
                return decided
            record_pending_approval(task_id)
            from .turn_outcome import record_tool_queued

            if type(task_id) is int and task_id > 0:
                record_tool_queued()
            answer = {"ok": False, "reason": "approval_required", "tool": name, "task_id": task_id}
            # H507: the caller is told the code warnings too, not only the owner's card —
            # a gated call ends the model's turn, so this answer is where it reads them.
            answer.update({key: labels[key] for key in _ANSWER_LABEL_KEYS if key in labels})
            return answer

        # TASK-3: block tainted data / inbound turn origins from auto-executing an
        # ungated irreversible tool without explicit human approval.
        q_inputs = _quarantine_inputs_for_call(args)
        if q_inputs:
            irrev = IRREVERSIBLE_DEFAULT | ({name} if spec.get("irreversible") else set())
            q_verdict = QuarantinePolicy(irreversible=irrev).check_step(name, q_inputs)
            if q_verdict["requires_approval"]:
                self._record(
                    "toolrpc.quarantine_blocked",
                    f"{name}: {q_verdict['reason']}",
                    agent=effective_actor,
                )
                return {
                    "ok": False,
                    "reason": "approval_required",
                    "tool": name,
                    "quarantine_reason": q_verdict["reason"],
                }

        # Before the handler, not after: a script that calls tools writes files while it runs.
        note_tool_answer(name, None)
        try:
            if attempt:
                attempt.dispatch(spec["handler"])
            result = await self._invoke_handler(spec, args, effective_actor, name=name)
        except SyncHandlerBusy:
            return refused("tool_busy")
        except AskedInstead as asked:
            return asked.answer
        except Exception as exc:
            logger.warning("tool-rpc handler failed: %s", name, exc_info=True)
            # H297: the model is told what went wrong, in one bounded, secret-free line.
            return {"ok": False, "reason": "tool_error", "tool": name,
                    "error": sanitize_error(exc, scrub=self._scrub_text)}

        self._record("toolrpc.call", name, agent=effective_actor)
        if isinstance(result, ToolContent):
            return self._content_envelope(result, name, ok_key="ok", ok_value=True)
        return self.result_envelope(name, result)

    def result_envelope(self, name: str, result: object) -> dict:
        """The answer :meth:`handle` gives for a handler's (non-content) ``result``.

        Invisible Unicode TAG characters never cross to the model or the sandbox: a tool
        result (an MCP bridge, a fetched page, a file) can carry instructions the owner
        cannot see on screen (Hermes absorption 4a); known secret values are masked. A
        handler that must know what the loop will read of its answer asks here (H389:
        ``skill_view`` picks its reload notice on it)."""
        return {"ok": True, "tool": name, "result": self._scrub(strip_invisible_deep(result))}

    async def run_pipeline(self, requests: "list[dict]") -> "list[dict]":
        """Run a sequence of tool calls (what a sandboxed script does), returning
        each response. No LLM round-trip happens between steps."""
        return [await self.handle(r) for r in (requests or [])]

    def taken_away(self, task, name: str = "") -> dict | None:
        """H672 — the answer of an approved call that whoever asked for it may not make now, or None.
        Nobody recorded (the owner's own command, a card older than the record) asks nothing.
        *name* is the tool the card names; a paid image's or video's card names none."""
        from .live_changes import PERMISSION_REVOKED
        from .tool_profiles import withheld_feedback
        from .turn_outcome import record_tool_refused

        if self.refusal_for is None or self.asked_under is None:
            return None
        try:
            authority = self.asked_under(task)
            if authority is None or (name and authority.get("tool") != name):
                return None
            name = str(authority["tool"])
            spec = self._tools.get(name)         # it was here when it was asked for
            rule = ("not_registered" if spec is None
                    else self.refusal_for(authority, {"name": name, "gated": spec["gated"]}))
        except Exception:
            logger.warning("who asked for an approved call could not be read; it does not run", exc_info=True)
            rule = "unavailable"
        if rule is None:
            return None
        name = name or "this"
        record_tool_refused()
        self._record("toolrpc.permission_revoked", f"{name}: {rule}", agent=getattr(task, "agent", None) or self.agent)
        return {"status": "failed", "reason": PERMISSION_REVOKED, "tool": name,
                "detail": f"Nothing ran. The agent or chat that asked for {name} may not use it now: "
                          f"{withheld_feedback(rule)}. Allow it there again, then ask again."}

    async def execute(self, task, *, execution_context=None) -> dict:
        """Executor handler: run a gated tool AFTER its approval task is approved."""
        from .turn_outcome import record_tool_refused

        effective_actor = getattr(task, "agent", None) or self.agent
        payload = getattr(task, "payload", None)
        if not isinstance(payload, Mapping):
            record_tool_refused()
            return {"status": "failed", "reason": "bad_args", "tool": ""}
        name = payload.get("tool")
        if not isinstance(name, str):
            record_tool_refused()
            return {"status": "failed", "reason": "bad_args", "tool": ""}
        raw_args = payload.get("args", {})
        if not isinstance(raw_args, Mapping):
            record_tool_refused()
            return {"status": "failed", "reason": "bad_args", "tool": name}
        # The card's kind is what the rules, the risk tier and the person read; one filed for
        # another tool than it holds runs neither. The owner's own request can say both apart.
        kind = str(getattr(task, "kind", None) or "")
        if kind.lower().startswith("toolrpc") and kind != f"toolrpc.{name}":
            record_tool_refused()
            self._record("toolrpc.approval_tool_mismatch", f"{kind} approved, {name} in the card",
                         agent=effective_actor)
            return {"status": "failed", "reason": "approval_tool_mismatch", "tool": name,
                    "detail": f"Nothing ran. The request was filed as {kind}, but the tool in it is {name}. "
                              f"File it again as toolrpc.{name}."}
        args = dict(raw_args)
        spec = self._tools.get(name)
        if name and (gone := self.taken_away(task, name)) is not None:
            return gone
        if spec is None:
            record_tool_refused()
            return {"status": "failed", "reason": "tool_not_allowed", "tool": name}
        if self._is_mcp(name, spec) and not spec["gated"]:
            record_tool_refused()
            return {"status": "failed", "reason": "approval_class_mismatch", "tool": name}
        with _preflight_scope(effective_actor, card=True):
            args, denial = self._run_preflight(spec, args, name)
        if denial is not None:
            record_tool_refused()
            return {
                "status": "failed",
                "reason": denial["reason"],
                "tool": name,
                **({"detail": denial["detail"]} if "detail" in denial else {}),
            }
        # H506 — bind the approval to the class. The labels are re-derived here from
        # the args that are actually about to run, and must match the class the card
        # carried: a call that belongs to a class executes only off an approval that
        # named that class. This is not bypassable by the handler — the handler is
        # never reached — and it holds with the kernel off, which is the default.
        labels, classify_denial = self._classify(spec, args)
        if classify_denial is not None:
            record_tool_refused()
            self._record(
                "toolrpc.classify_failed", f"{name}: {classify_denial}",
                agent=effective_actor)
            return {"status": "failed", "reason": classify_denial, "tool": name}
        if labels.get("class") != payload.get("class"):
            record_tool_refused()
            self._record(
                "toolrpc.approval_class_mismatch",
                f"{name}: {payload.get('class')!r} approved, {labels.get('class')!r} now",
                agent=effective_actor)
            return {
                "status": "failed",
                "reason": "approval_class_mismatch",
                "tool": name,
            }
        if spec.get("trusted_execution"):
            try:
                trusted = (
                    self._execution_context_check is not None
                    and self._execution_context_check(execution_context, task) is True
                )
            except Exception:
                trusted = False
            if not trusted:
                record_tool_refused()
                return {
                    "status": "failed",
                    "reason": "trusted_execution_required",
                    "tool": name,
                }
        if spec["gated"]:
            authority = labels.get("class") if self._is_mcp(name, spec) else None
            if self._is_mcp(name, spec) and (authority is None or name not in self._mcp_targets):
                record_tool_refused()
                return {"status": "failed", "reason": _NO_AUTHORITY, "tool": name}
            denied = self._kernel_denial(name, args, effective_actor, authority=authority)
            if denied is not None:
                record_tool_refused()
                self._record(
                    "toolrpc.kernel_denied",
                    f"{name}: {denied}",
                    agent=effective_actor,
                )
                return {
                    "status": "failed",
                    "reason": "kernel_denied",
                    "tool": name,
                    "detail": denied,
                }
        try:
            from .approval_outcomes import approved_conversation_scope
            from .turn_outcome import file_child_scope, file_execution_scope

            conversation = None
            if self._is_mcp(name, spec):
                # A card no conversation asked for counts for none, whatever the worker runs in.
                conversation = ("", "")
                try:
                    if callable(self._conversation_lookup):
                        conversation = self._conversation_lookup(task) or conversation
                except Exception:
                    # Without its conversation a call has no conversation's consent.
                    logger.warning("conversation of an approved call unavailable", exc_info=True)
            origin, child = None, ""
            if name in {'file_write', 'file_patch', 'file_delete'} and callable(self._file_origin_lookup):
                try:
                    origin = self._file_origin_lookup(task)
                except Exception:
                    logger.warning('file origin lookup unavailable', exc_info=True)
                if self.checkouts is not None:       # H643: a sub-agent's changes are undone together
                    child = await asyncio.to_thread(self.checkouts.asking_child, getattr(task, "id", None))
            card = _RUNNING_CARD.set(getattr(task, "id", None))
            try:
                with file_execution_scope(origin), file_child_scope(child), approved_conversation_scope(conversation):
                    result = await self._invoke_handler(spec, args, effective_actor, name=name)
            finally:
                _RUNNING_CARD.reset(card)
        except SyncHandlerBusy:
            record_tool_refused()
            return {"status": "failed", "reason": "tool_busy", "tool": name}
        except AskedInstead as asked:
            return {**asked.answer, "status": "failed"}
        except Exception as exc:
            logger.warning("tool-rpc approved execute failed: %s", name, exc_info=True)
            return {"status": "failed", "reason": "tool_error", "tool": name,
                    "error": sanitize_error(exc, scrub=self._scrub_text)}
        if isinstance(result, ToolContent) and not spec.get("trusted_execution"):
            self._record("toolrpc.execute", name, agent=effective_actor)
            return self._content_envelope(result, name, ok_key="status", ok_value="ok")
        if spec.get("trusted_execution") and not isinstance(result, Mapping):
            return {
                "status": "failed",
                "reason": "invalid_result",
                "tool": name,
            }
        if spec.get("trusted_execution") and result.get("ok") is not True:
            reason = result.get("reason")
            if not isinstance(reason, str) or not reason:
                reason = "invalid_result"
            failed = {
                "status": "failed",
                "reason": reason,
                "tool": name,
                "result": self._scrub(result),
            }
            # The specific cause behind a general reason (e.g. the gate that withheld a
            # generated image: round 4, item 3), beside it like the kernel denial's —
            # through the same scrub as the nested copy (round 5, item 4).
            detail = result.get("detail")
            if isinstance(detail, str) and detail:
                failed["detail"] = self._scrub(detail)
            return failed
        self._record("toolrpc.execute", name, agent=effective_actor)
        if name in {"file_write", "file_patch", "file_delete"} and isinstance(result, Mapping):
            # G5 — an applied edit makes the project's verification evidence stale.
            from .verify.evidence import mark_edited

            try:
                await asyncio.to_thread(mark_edited, getattr(task, "id", None),
                                        result.get("path") or args.get("path"))
            except Exception:
                logger.warning("verify evidence: edit not recorded", exc_info=True)
            if self.checkouts is not None:       # D05: the checkout and branch it changed
                await asyncio.to_thread(self.checkouts.record_edit, getattr(task, "id", None),
                                        result.get("path") or args.get("path"), result)
        return {"status": "ok", "tool": name, "result": self._scrub(result)}

    # ── internals ────────────────────────────────────────────────────────────

    async def _decided_in_turn(self, name: str, spec: dict, task_id: object, attempt) -> dict | None:
        """H226: what the card just queued became, when the owner decides it in the terminal the
        turn runs from. ``None``: it waits in the queue, and the call says so."""
        from .channels.pending_owner import decide_in_turn, waits_for_card

        try:
            if not waits_for_card():
                return None
            if attempt:
                await attempt.save()        # the task link outlives a crash while the owner reads
            decided = await decide_in_turn(task_id, name, live=lambda: self._tools.get(name) is spec)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("the card of a tool call could not be waited for in its turn", exc_info=True)
            return None
        if decided is not None:
            from .llm.auxiliary_routes import note_tool_answer

            decided = strip_invisible_deep(decided)      # as the answer of a call that needs no card
            ran = decided.get("result")
            if decided.get("ok") is not True and spec.get("untrusted_output") and isinstance(ran, dict):
                ran["tainted"] = True                    # a run that failed: no refusal of the hub's own words
            note_tool_answer(name, decided)
        return decided

    async def _invoke_handler(self, spec: dict, args: dict, actor: str = "", *, name: str = ""):
        task = asyncio.current_task()
        active = spec["active_tasks"]
        if task is not None:
            active.add(task)
        token = _tool_actor.set(str(actor or ""))
        try:
            handler = spec["handler"]
            if _is_async_callable(handler):
                result = await handler(args)
            else:
                result = await self._run_sync_handler(name, handler, args)
                # A sync callable that hands back an awaitable (a lambda over a
                # coroutine) is awaited here, on the loop.
                if inspect.isawaitable(result):
                    result = await result
            from .turn_outcome import record_tool_executed

            # A returned handler was invoked, but its structured disposition
            # may still refuse the effect. Unknown status is not proof of a
            # successful execution or an attributable failure.
            success: bool | None = None
            disposition = result.structured if isinstance(result, ToolContent) else result
            if isinstance(disposition, Mapping):
                status = disposition.get('status')
                known_status = status if isinstance(status, str) else None
                if disposition.get('ok') is False or known_status in {
                        'failed', 'refused', 'error', 'blocked', 'denied',
                        'rejected', 'cancelled', 'canceled'}:
                    success = False
                elif (disposition.get('ok') is True
                      or known_status in {'ok', 'completed', 'success', 'succeeded', 'done'}):
                    success = True
            record_tool_executed(success=success)
            return result
        except (SyncHandlerBusy, AskedInstead):
            raise
        except asyncio.CancelledError:
            from .turn_outcome import record_tool_executed

            record_tool_executed(success=None, known_invocation=False)
            raise
        except BaseException:
            from .turn_outcome import record_tool_executed

            record_tool_executed(success=False)
            raise
        finally:
            _tool_actor.reset(token)
            if task is not None:
                active.discard(task)

    async def _run_sync_handler(self, name: str, handler, args: dict):
        """H297: a plain-function handler, on this server's bounded worker pool.

        The call's context is copied, so the actor and turn bindings are what the
        handler reads, and a blocking handler never stalls the loop. The thread
        cannot be interrupted: when the awaiting call is cancelled (``tool_timeout``
        in the tool loop, ``unregister_tool(cancel_inflight=True)``) the caller stops
        waiting, but the function runs to its end and any side effect it makes still
        happens. Its slot and its entry under the tool's name are released
        only when it returns, so a pool full of such threads refuses new sync calls
        (:class:`SyncHandlerBusy`, answered as ``tool_busy``) and a revoked name stays
        reserved until they finish. A handler that must stop with its caller has to be
        a coroutine.
        """
        if not self._sync_slots.acquire(blocking=False):
            raise SyncHandlerBusy("sync handler pool saturated")
        try:
            if self._sync_executor is None:
                self._sync_executor = ThreadPoolExecutor(
                    max_workers=SYNC_HANDLER_WORKERS, thread_name_prefix="toolrpc-sync")
            context = contextvars.copy_context()
            future = self._sync_executor.submit(context.run, handler, args)
        except BaseException:
            self._sync_slots.release()
            raise
        threads = self._sync_threads.setdefault(name, set())
        threads.add(future)
        sink = _sync_thread_sink.get()
        if sink is not None:
            sink.add(future)

        def _finished(done: Future) -> None:
            threads.discard(done)
            self._sync_slots.release()

        future.add_done_callback(_finished)
        return await asyncio.wrap_future(future)

    def _classify(self, spec: dict, args: dict):
        """H506: the registrar's labels for this call, or a bounded denial.

        Returns ``(labels, None)`` or ``(None, reason)``. A classifier that blows up
        refuses the call rather than letting it through unlabelled: an unlabelled
        classed call is exactly the failure the class exists to prevent.
        """
        classifier = spec.get("classifier")
        if classifier is None:
            return {}, None
        try:
            raw = classifier(dict(args))
        except Exception:
            logger.warning("tool-rpc classifier failed", exc_info=True)
            return None, "classify_failed"
        if raw is None:
            return {}, None
        if not isinstance(raw, Mapping):
            return None, "classify_failed"
        labels: dict = {}
        for key, value in raw.items():
            if not isinstance(key, str) or key in _RESERVED_LABEL_KEYS:
                continue
            if isinstance(value, str):
                if len(value) > _MAX_LABEL_CHARS:
                    return None, "classify_failed"
            elif not isinstance(value, (bool, int, float)):
                continue
            labels[key] = value
            if len(labels) > _MAX_LABELS:
                return None, "classify_failed"
        cls = labels.get("class")
        if cls is not None and (
            not isinstance(cls, str) or not cls or len(cls) > 64
            or not cls.replace("_", "").replace(".", "").isalnum()
        ):
            return None, "classify_failed"
        return labels, None

    def _argument_problem(self, name: str, spec: dict, asked: Mapping, args: Mapping) -> Optional[str]:
        """What of a gated call does not fit the schema the tool was registered with, or None."""
        from .tool_arguments import problem

        schema = spec["input_schema"] if isinstance(spec["input_schema"], Mapping) else {}
        declared = schema.get("properties") if isinstance(schema.get("properties"), Mapping) else {}
        required = schema.get("required") if isinstance(schema.get("required"), (list, tuple)) else ()
        # Only what the caller sent is judged: a preflight adds its own defaults (an empty list of
        # references), and an optional list that is sent empty says nothing either.
        sent = {key: value for key, value in args.items() if key in asked and (value != [] or key in required)}
        return problem({"properties": dict.fromkeys(declared), "required": required,
                        "additionalProperties": schema.get("additionalProperties")}, asked) or problem(
            {"properties": declared, "required": [key for key in required if key in sent]}, sent,
            patterns=not self._is_mcp(name, spec))

    def _run_preflight(self, spec: dict, args: dict, name: str):
        preflight = spec.get("preflight")
        if preflight is None:
            return dict(args), None
        try:
            sanitized = preflight(dict(args))
        except ToolRPCValidationError as exc:
            return None, {"ok": False, "reason": exc.reason, "tool": name,
                          **({"detail": exc.detail} if exc.detail else {})}
        except Exception:
            logger.warning("tool-rpc preflight failed: %s", name, exc_info=True)
            return None, {"ok": False, "reason": "validation_failed", "tool": name}
        if not isinstance(sanitized, Mapping):
            return None, {"ok": False, "reason": "validation_failed", "tool": name}
        return dict(sanitized), None

    def _scrub_text(self, text: str) -> str:
        return self._secrets.redact(text) if self._secrets is not None else text

    def _content_envelope(self, content: "ToolContent", name: str, *,
                          ok_key: str, ok_value) -> dict:
        """H297: a :class:`ToolContent` as a well-formed, bounded envelope.

        ``{ok_key: ok_value, "tool", "result": <structured or None>, "content": [...]}``
        — or ``invalid_result`` (with the bounded cause) when a part is malformed.
        Text and structured data are scrubbed like any result; image bytes are
        validated against their declared type, never rewritten.
        """
        failed_value = False if ok_key == "ok" else "failed"
        try:
            parts = normalize_content_parts(content.parts)
        except ContentError as exc:
            return {ok_key: failed_value, "reason": "invalid_result", "tool": name,
                    "error": str(exc)}
        scrubbed = [
            {**part, "text": self._scrub_text(part["text"])} if part["type"] == "text" else part
            for part in parts
        ]
        return {
            ok_key: ok_value,
            "tool": name,
            "result": self._scrub(strip_invisible_deep(content.structured)),
            "content": scrubbed,
        }

    def _scrub(self, obj):
        """Recursively mask any known secret value before it crosses to the sandbox."""
        if self._secrets is None:
            return obj
        if isinstance(obj, str):
            return self._secrets.redact(obj)
        if isinstance(obj, dict):
            return {self._scrub(k): self._scrub(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._scrub(v) for v in obj]
        if isinstance(obj, tuple):
            return tuple(self._scrub(v) for v in obj)
        if isinstance(obj, set):
            return {self._scrub(v) for v in obj}
        if isinstance(obj, frozenset):
            return frozenset(self._scrub(v) for v in obj)
        return obj

    def _is_mcp(self, name: str, spec: dict) -> bool:
        return name in self._mcp_targets or spec.get("capability_id") == f"tool:mcp.{name}"

    def _kernel_denial(self, name: str, args: dict, actor: str, *,
                       authority: str | None = None) -> Optional[str]:
        """ORIZONT-24 K1 wave-3: ask the Action Kernel whether this gated tool may run.

        Returns a deny-reason string (block) or ``None`` (allow). Default-off: no kernel
        bound, or ``JARVIS_ACTION_KERNEL`` unset → ``None`` (unchanged behavior). Only the
        arg *keys* go in the payload, never values (which may carry secrets/PII).

        H321: with *authority*, the call is a write on a connected MCP server. It crosses as
        ``mcp.mutating``, in that server's own kill-switch scope, and names the server, its
        tool and the authority the owner's card is bound to.
        """
        if self._kernel is None:
            return None
        from agents.core.action_origin import current_action_origin
        from agents.core.kernel import Action, Verdict, kernel_enabled
        if not kernel_enabled():
            return None
        payload = {"tool": name, "args_keys": sorted((args or {}).keys()), "target": name}
        if authority is not None:
            server, tool = self._mcp_targets[name]
            decision = self._kernel(Action(
                kind="mcp.mutating", agent=actor,
                title=f"mcp write {server}: {tool}",
                payload={**payload, "server": server, "mcp_tool": tool, "authority": authority},
                scope=f"mcp:{server}",
                origin=current_action_origin()))
        else:
            decision = self._kernel(Action(
                kind="tool.rpc", agent=actor,
                title=f"tool-rpc {name}",
                payload=payload,
                origin=current_action_origin()))
        return decision.reason if decision.verdict is Verdict.DENY else None

    def _record(self, action: str, why: str, **meta) -> None:
        if self._audit is None:
            return
        try:
            if hasattr(self._audit, "record"):
                self._audit.record(actor="tool_rpc", action=action, why=why, metadata=meta)
            elif hasattr(self._audit, "log"):
                self._audit.log({"event": action, "why": why, **meta})
        except Exception:  # best-effort observability must not break the tool path
            logger.debug("tool-rpc audit sink failed", exc_info=True)

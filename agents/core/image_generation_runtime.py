"""Durably approved, single-use local image ToolRPC execution.

The backend transport is reachable only from the MediaGenManager local guard.
Neither a tool argument nor an HTTP request can supply approval authority.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
from collections.abc import Mapping
from pathlib import Path

from . import image_cancel, image_origin
from .autonomy.queue import MediationStateUnavailable
from .env_config import env_str
from .llm.gpu_handoff import NotHandedOver
from .media_backends.comfyui import (
    _HISTORY_ERROR_MARKER,
    _HISTORY_ERROR_REASON,
    _PROMPT_REFUSED_MARKER,
    _PROMPT_REFUSED_REASON,
    ComfyUIBackend,
    ComfyUIConfig,
    ImageEditRegion,
    ImageGenerationError,
    _ComfyHistoryError,
    _ComfyPromptRefused,
    artifact_bytes,
    checked_region_box,
    validate_png,
)
from .media_backends.local_openai_image import (
    _RESPONSE_FAILURE_MARKER,
    _RESPONSE_FAILURE_REASONS,
    LocalOpenAIImageBackend,
    _ProviderResponseFailure,
)
from .media_backends.registry import configuration_status as configuration_status
from .media_backends.registry import (
    normalize_options,
    registry_fingerprint,
    resolve_config,
    resolve_provider,
)
from .paths import data_path
from .tool_rpc import ToolRPCValidationError

_SOURCE_SHA = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
DIR_FSYNC_SUPPORTED = os.name == "posix"
TOOL = "image_generate"
KIND = "tool.rpc"
TITLE = "Tool 'image_generate' via RPC"
INPUT_SCHEMA = {
    "type": "object", "required": ["prompt"], "additionalProperties": False,
    "properties": {
        "prompt": {"type": "string", "minLength": 1, "maxLength": 4000},
        "seed": {"type": "integer", "minimum": 0, "maximum": 2**63 - 1},
        "width": {"type": "integer", "minimum": 64, "maximum": 1024, "multipleOf": 64},
        "height": {"type": "integer", "minimum": 64, "maximum": 1024, "multipleOf": 64},
        "steps": {"type": "integer", "minimum": 1, "maximum": 40},
        # An edit of an artifact this hub already generated. The reference is an
        # opaque id, never a path or a URL, and `strength` is how much of the
        # original survives (percent of denoise). Both are refused together with
        # width/height, which an edit takes from the reference itself.
        "reference": {"type": "string", "pattern": "^[a-f0-9]{32}$"},
        "strength": {"type": "integer", "minimum": 1, "maximum": 100},
        "region": ImageEditRegion.model_json_schema(),
        "references": {"type": "array", "items": {"type": "string", "pattern": "^[a-f0-9]{32}$"}, "minItems": 1, "maxItems": 4, "uniqueItems": True},
        "upscale": {"type": "integer", "enum": [2]},
        "backend": {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,31}$"},
        "model": {"type": "string", "maxLength": 173},
    },
}


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _task_binding(task):
    """Immutable proposal tuple, independent of subsequent worker status changes."""
    return _digest({key: getattr(task, key) for key in (
        "id", "agent", "kind", "title", "payload", "origin", "risk_tier", "autonomy_level",
    )})


def is_image_task(task):
    """Only this image tuple may use the canonical ToolRPC executor."""
    payload = getattr(task, "payload", None)
    return (
        getattr(task, "kind", None) == KIND
        and isinstance(payload, Mapping)
        and payload.get("tool") == TOOL and payload.get("target") == TOOL
    )


def _write_exclusive(path, value):
    # An incomplete file remains a refusal after a crash. It is never erased to
    # create permission for another attempt. No model data selects this path.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    # The marker's inode alone is insufficient: persist its directory entry and
    # the chain containing newly-created parents before allowing any transport.
    # Sync ancestors even when they already exist: a previous failed call may
    # have created them without durably recording their entries. Never remove
    # the marker after failure; a surviving entry continues to refuse replay.
    if os.name != "posix":
        # Windows cannot open a directory with os.open (PermissionError), so a directory entry
        # cannot be fsync'd there; the marker's own fsync above is all the host offers.
        return
    directory = path.parent.resolve()
    for parent in (directory, *directory.parents):
        fd = os.open(str(parent), os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("authority parent is not a directory")
            os.fsync(fd)
        finally:
            os.close(fd)


def record_path(task, suffix):
    """The durable record *suffix* of one image task: ``proposal``, ``attempt`` or ``cancel``."""
    nonce = task.payload["args"]["_binding"]["nonce"]
    if type(task.id) is not int or task.id <= 0 or not isinstance(nonce, str) or not re.fullmatch(r"[a-f0-9]{32}", nonce):
        raise ImageGenerationError("invalid_binding")
    return data_path("media", "image_approvals", f"{task.id}-{nonce}.{suffix}")


class LocalImageRuntime:
    def __init__(self, *, queue, approved_task, authorizer, enqueue, handoff=None):
        # H515: ``handoff(program=, job=)`` gives the graphics card from the chat model to one
        # picture and back, or is None (switched off, or no local model server).
        self._handoff = handoff
        self._queue = queue
        self._approved_task = approved_task
        self._authorizer = authorizer
        self._enqueue = enqueue

    def _config(self, options=None):
        from .kernel import kernel_enabled
        from .system_profiles import heavy_features_enabled
        config = resolve_config(options)
        if config is None:
            raise ImageGenerationError("local_image_disabled")
        if self._authorizer is None or not kernel_enabled():
            raise ImageGenerationError("kernel_required")
        if not heavy_features_enabled():
            raise ImageGenerationError("heavy_features_paused")
        if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != _SOURCE_SHA:
            raise ImageGenerationError("runtime_changed_restart_required")
        return config

    def offer(self) -> dict[str, dict]:
        """H296 — the local backends a proposal may name now, each with its models, whether it
        takes edits and whether it is the one used when none is named (that one first); empty
        while local generation is off, refused or not set up."""
        from .media_backends.registry import configured_provider_registry, resolve_provider

        found = {}
        try:
            unnamed = resolve_provider({}).name
        except (ImageGenerationError, AttributeError):       # none is configured under that name, or at all
            unnamed = None
        try:
            for provider in configured_provider_registry().list("image"):
                self._config({"backend": provider.name})
                found[provider.name] = {"models": list(provider.models), "edit": provider.protocol == "comfyui",
                                        "default": provider.name == unnamed}
        except (ImageGenerationError, OSError):
            return {}
        return dict(sorted(found.items(), key=lambda item: not item[1]["default"]))

    def _head(self, config):
        return _digest({"backend": config.fingerprint(), "registry": registry_fingerprint(), "runtime": _SOURCE_SHA})

    def _record_path(self, task, suffix):
        return record_path(task, suffix)

    def preflight(self, args):
        try:
            config = self._config(args)
            task = self._approved_task()
            allowed = set(INPUT_SCHEMA["properties"])
            if task is not None:
                allowed.add("_binding")
            if set(args) - allowed:
                raise ImageGenerationError("invalid_args")
            prompt = args.get("prompt")
            options = normalize_options(prompt, {k: v for k, v in args.items() if k not in {"prompt", "_binding"}}, config)
            if "region" in options and task is None:
                source = artifact_bytes(options["reference"], config.output_root)
                checked_region_box(source, options["region"], validate_png(source))
            normalized = {"prompt": prompt, **options}
            if task is None:
                if isinstance(config, ComfyUIConfig) and "seed" not in args:
                    normalized["seed"] = secrets.randbits(63)
                normalized["_binding"] = {"nonce": secrets.token_hex(16), "head": self._head(config)}
            else:
                binding = args.get("_binding")
                if not isinstance(binding, dict) or set(binding) != {"nonce", "head"} or binding.get("head") != self._head(config):
                    raise ImageGenerationError("backend_binding_changed")
                normalized["_binding"] = dict(binding)
                if normalized != args:
                    raise ImageGenerationError("approved_payload_changed")
            return normalized
        except ImageGenerationError as exc:
            raise ToolRPCValidationError(exc.reason) from None

    def intake(self, agent, args):
        """Authorize and enqueue the identical full image tuple exactly once."""
        from .action_origin import current_action_origin
        from .kernel import Action, Decision, Verdict
        from .security.taint import mark_if_untrusted
        from .subagents import delegated_title

        self._config(args)
        if self._queue is None:
            raise ImageGenerationError("queue_required")
        origin = current_action_origin()
        payload = mark_if_untrusted({"tool": TOOL, "args": args, "target": TOOL}, origin)
        title = delegated_title(TITLE)
        decision = self._authorizer(Action(
            kind=KIND, agent=agent, title=title, payload=payload, origin=origin,
        ))
        if not isinstance(decision, Decision) or decision.verdict not in {Verdict.GRANT, Verdict.QUEUE}:
            raise ToolRPCValidationError("kernel_denied")
        task_id = self._enqueue(
            agent, KIND, title, payload=payload, risk_tier=2,
            autonomy_level="ask", origin=origin,
        )
        task = self._queue.get(task_id)
        if not is_image_task(task) or task.payload.get("args") != args:
            raise ImageGenerationError("proposal_binding_failed")
        # Bind AFTER governed intake has raised risk/provenance/taint, before the
        # caller receives a task id. A failed write leaves a non-executable row.
        _write_exclusive(self._record_path(task, "proposal"), {"digest": _task_binding(task)})
        return task_id

    def _approval(self, args, config):
        task = self._approved_task()
        if task is None or self._queue is None:
            raise ImageGenerationError("trusted_execution_required")
        persisted = self._queue.get(getattr(task, "id", None))
        if persisted is None or not (
            is_image_task(persisted) and persisted.status == "running"
            and persisted.autonomy_level == "ask"
            and persisted.decision in {"accept", "edit"}
            and persisted.decided_by and str(persisted.decided_by).strip().lower() != "policy"
            and _task_binding(task) == _task_binding(persisted)
            and persisted.payload.get("args") == args
        ):
            raise ImageGenerationError("approval_binding_invalid")
        if image_cancel.marked(self._record_path(persisted, "cancel")) is not None:
            raise ImageGenerationError(image_cancel.CANCELLED)
        proposal = self._record_path(persisted, "proposal")
        try:
            oversized = proposal.stat().st_size > 1024
            recorded = None if oversized else json.loads(proposal.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ImageGenerationError("approval_binding_invalid") from None
        # Outside the try: ImageGenerationError is a ValueError, and a changed record
        # must be reported as changed, not as an unreadable binding (round 4, item 3).
        if oversized or recorded != {"digest": _task_binding(persisted)}:
            raise ImageGenerationError("approved_payload_changed")
        # The approved provider binding, checked after the approval record (round 6,
        # item 1): an intact approval whose provider the owner reconfigured since is the
        # governance change ``backend_binding_changed`` — a refusal before the request,
        # a withheld image after it — never the unreadable binding
        # ``approval_binding_invalid`` (a failure), which stays for a record that is
        # missing, unreadable or corrupt. A backend whose source changed raises its own
        # error from ``_head`` (``backend_source_changed``, a failure).
        if args["_binding"]["head"] != self._head(config):
            raise ImageGenerationError("backend_binding_changed")
        mode = getattr(self._queue, "mediation_mode", None)
        if mode == "enforce":
            # The worker has already consumed its private dispatch permit.
            # Recheck the presented snapshot against current authenticated
            # storage at each guard, including immediately before the attempt.
            # A store that could not be read is the machinery failing (round 6, item
            # 2): ``mediation_state_unavailable``, a failure — not the governance hold.
            try:
                mediated = self._queue.validate_mediated_execution(
                    task, self._queue.execution_fingerprint(task),
                )
            except MediationStateUnavailable:
                raise ImageGenerationError("mediation_state_unavailable") from None
            if not mediated:
                raise ImageGenerationError("mediation_execution_required")
        elif mode != "off":
            raise ImageGenerationError("mediation_execution_required")
        return persisted

    async def execute(self, args):
        """One approved picture, which the owner can stop (H598)."""
        task = self._approved_task()
        try:
            marker = self._record_path(task, "cancel")
        except (ImageGenerationError, AttributeError, KeyError, TypeError):
            return await self._make(args, {})           # it refuses this, and says why
        begun = {}

        def ending():
            if begun.get("program") is not None:
                begun["program"].stopping()

        return await image_cancel.stoppable(marker, self._make(args, begun), on_stop=ending,
                                            ended=lambda: self._cancelled(task, begun))

    async def _cancelled(self, task, begun):
        """What the task keeps: whether the image program had the job, and whether it ended it."""
        program, handoff = begun.get("program"), begun.get("handoff")
        sent = self._record_path(task, "attempt").exists() and (program is None or program.sent)
        stopped = await program.stop(self._STOP_SECONDS) if sent and program is not None else not sent
        result = {"ok": False, "reason": image_cancel.CANCELLED, "sent": sent, "stopped": stopped}
        if handoff is not None:
            await handoff.given_back()                  # the chat model comes back also after a cancel
            if handoff.receipt:
                result["handoff"] = handoff.receipt
        return result

    #: How long the image program may take to end a job: it looks for a stop between two steps.
    _STOP_SECONDS = 10.0

    async def _make(self, args, begun):
        from .action_origin import current_action_origin
        from .kernel import Action, Verdict
        from .media_catalog import default_catalog_if_enabled
        from .media_gen import MediaGenManager
        from .security.taint import is_untrusted_source

        reason = "local_refused"
        detail = None
        provider_response_failed = None
        try:
            config = self._config(args)
            task = self._approval(args, config)
        except (ImageGenerationError, OSError, KeyError, TypeError, ValueError) as exc:
            return {"ok": False, "reason": getattr(exc, "reason", "approval_binding_invalid")}
        # Whatever `validate_options` normalized, minus the two keys that are not
        # options: a text-to-image tuple and an edit tuple both round-trip exactly.
        options = {key: value for key, value in args.items() if key not in {"prompt", "_binding"}}

        def guard(kind, prompt, opts, *, consume=True):
            nonlocal reason
            try:
                if kind != "image" or prompt != args["prompt"] or opts != options:
                    raise ImageGenerationError("approved_payload_changed")
                live_config = self._config(args)
                persisted = self._approval(args, live_config)
                if live_config != config:
                    raise ImageGenerationError("backend_binding_changed")
                origin = persisted.origin
                active = current_action_origin()
                if is_untrusted_source(active):
                    origin = active
                decision = self._authorizer(Action(
                    kind="tool.rpc", agent=persisted.agent, title="Generate one local image",
                    payload={**persisted.payload, "risk_tier": max(2, persisted.risk_tier),
                             "effect": "local_image", "task_id": persisted.id,
                             "approved_digest": _task_binding(persisted)},
                    origin=origin,
                ))
                verdict = getattr(decision, "verdict", None)
                if verdict is Verdict.DENY:
                    raise ImageGenerationError("kernel_denied")
                if verdict not in {Verdict.GRANT, Verdict.QUEUE}:
                    raise ImageGenerationError("kernel_error")
                # FileTools semantics: QUEUE is satisfied by this exact durable
                # human approval; it is not rewritten to GRANT. The exclusive
                # durable marker consumes that authority before the only POST.
                self._approval(args, self._config(args))
                if consume:
                    try:
                        _write_exclusive(self._record_path(persisted, "attempt"), {
                            "task_id": persisted.id, "digest": _task_binding(persisted),
                            "head": args["_binding"]["head"], "verdict": verdict.value,
                            "origin": origin, "risk_tier": max(2, persisted.risk_tier),
                            "decided_by": persisted.decided_by,
                            "state": "consumed_result_may_be_unknown",
                        })
                    except FileExistsError:
                        raise ImageGenerationError("approval_consumed_result_may_be_unknown") from None
                    except OSError:
                        raise ImageGenerationError("durable_attempt_unavailable") from None
                return True, ""
            except Exception as exc:
                reason = getattr(exc, "reason", "local_guard_failed")
                return False, reason

        # One instance per picture: it also knows whether its job is over when the card goes back.
        program = begun["program"] = ComfyUIBackend(config) if isinstance(config, ComfyUIConfig) else None

        async def comfyui(prompt, opts):
            nonlocal reason, detail, provider_response_failed
            try:
                def recheck():
                    allowed, why = guard("image", prompt, opts, consume=False)
                    if not allowed:
                        raise ImageGenerationError(why)
                provider = resolve_provider(args)
                if provider is None or provider.config(args) != config:
                    raise ImageGenerationError("backend_binding_changed")
                comfyui.__name__ = provider.name      # what the gallery calls it, also when nobody named one (H517)
                sources = image_origin.sources(opts, config.output_root)
                made = await provider.generate(config, prompt, opts, guard=recheck,
                                               backend_factories={"comfyui": lambda _config: program,
                                                                  "openai_images": LocalOpenAIImageBackend})
                image_origin.write(made["artifact_id"], sha256=made.get("sha256"), task=task, where="local",
                                   provider=provider.name, model=provider.selected_model(args), sources=sources)
                return made
            except ImageGenerationError as exc:
                # A governance gate that declined after the request completed withholds
                # a generated image: ``withheld_after_generation``, its cause in
                # ``detail`` (round 4, item 3). A guard that BROKE there keeps its own
                # reason — a failure, as before the request (round 5, item 1).
                reason = exc.reason
                detail = getattr(exc, "cause", None)
                if type(exc) is _ProviderResponseFailure and exc.reason in _RESPONSE_FAILURE_REASONS:
                    provider_response_failed = _RESPONSE_FAILURE_MARKER
                elif type(exc) is _ComfyHistoryError and exc.reason == _HISTORY_ERROR_REASON:
                    provider_response_failed = _HISTORY_ERROR_MARKER
                elif type(exc) is _ComfyPromptRefused and exc.reason == _PROMPT_REFUSED_REASON:
                    provider_response_failed = _PROMPT_REFUSED_MARKER
                raise

        comfyui.__name__ = args.get("backend", env_str("JARVIS_LOCAL_IMAGE_DEFAULT_BACKEND", "comfyui"))
        manager = MediaGenManager(backends={"image": comfyui}, agent=task.agent,
                                  local_guard=guard, catalog=default_catalog_if_enabled())
        handoff = self._handoff(program=program, job=str(task.id)) if self._handoff is not None else None
        begun["handoff"] = handoff
        try:
            if handoff is None:
                result = await manager.generate("image", args["prompt"], opts=options)
            else:
                # The approval is checked before a model is unloaded for it, and used up after.
                allowed, why = guard("image", args["prompt"], options, consume=False)
                if allowed and self._record_path(task, "attempt").exists():
                    allowed, why = False, "approval_consumed_result_may_be_unknown"
                if not allowed:
                    return {"ok": False, "reason": why}
                async with handoff:
                    result = await manager.generate("image", args["prompt"], opts=options)
        except (NotHandedOver, ImageGenerationError) as exc:
            result, reason = {"ok": False}, exc.reason
        if handoff is not None and handoff.receipt:
            result["handoff"] = handoff.receipt
        if not result.get("ok"):
            result["reason"] = reason
            if provider_response_failed:
                result["provider_response_failed"] = provider_response_failed
            if isinstance(detail, str) and detail:
                result["detail"] = detail
        elif isinstance(result.get("result"), dict):
            artifact = result["result"]
            artifact.pop("path", None)
            artifact["url"] = "/api/media/generated/" + artifact["artifact_id"]
        return result

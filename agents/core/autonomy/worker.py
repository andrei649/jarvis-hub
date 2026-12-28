"""
worker.py — Autonomy Worker (H6.1 glue + H6.2/H6.3 integration).

Ties the queue, policy and decision inbox together:

  submit()  → enqueue (proposed) → policy.decide → auto-approve (act/notify)
              or block + push a decision card to the inbox (ask), within the
              daily interruption budget.
  tick()    → run approved tasks via the injected executor, with a retry cap.
  apply_decision() → resolve a blocked task from a human's inbox tap.

Executor and notifier are injected (set by web.py at startup) so this module
stays free of orchestrator/Telegram imports and is unit-testable offline.
"""

from __future__ import annotations

if __name__ != "agents.core.autonomy.worker":
    raise ImportError("AutonomyWorker authority must be imported as agents.core.autonomy.worker")

import asyncio
import concurrent.futures
import inspect
import logging
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from typing import Awaitable, Callable, Optional

from ..action_origin import current_action_origin
from ..ambient.policy import AttentionDeliveryBroker, AttentionLedger
from ..first_action import note_decision
from ..security import store_seal, taint
from . import irreversible
from .decision_reasons import responder_fields
from .mediation import (
    CANNOT_BE_SIGNED,
    DetachedHMACSigner,
    ReceiptExpectation,
    canonical_digest,
    issue_intake_evidence,
    issue_receipt,
)
from .owner_once import OwnerOnceClaim, OwnerOnceOffer
from .owner_once_execution import _worker_scope, owner_once_current
from .policy import ACT, ASK, NOTIFY, AutonomyPolicy, RiskTier
from .queue import (
    MAX_ATTEMPTS,
    EditHoldsMask,
    EditNeedsNewRequest,
    KernelRefused,
    KernelRefusedDecision,
    MediationStateUnavailable,
    Task,
    TaskNotSignable,
    TaskQueue,
    TaskQueueError,
    TaskStatus,
    UnattendedRefused,
    approved_before_expiry,
)

logger = logging.getLogger("jarvis.autonomy.worker")
_PARALLEL_REFILL_SECONDS = 1.0

INTERRUPT_BUDGET_PER_DAY = 4

# H462 — the hub's event loop, for a governed intake that runs in a worker thread.
# ``govern_enqueue`` is sync, so a caller that keeps the event loop free runs it under
# ``asyncio.to_thread``; there ``get_running_loop()`` raises and an interrupt card's
# push used to be dropped ("waits in the inbox") although the card asked to
# interrupt. Such a caller captures the running loop BEFORE ``to_thread`` and runs the
# intake inside :func:`decision_push_loop`; the push is then scheduled on that loop,
# thread-safely. Unset (the default), the behaviour is unchanged.
_DECISION_PUSH_LOOP: ContextVar[asyncio.AbstractEventLoop | None] = ContextVar(
    "autonomy_decision_push_loop", default=None
)


class decision_push_loop:  # noqa: N801 - a context manager used like a function
    """``with decision_push_loop(loop): worker.govern_enqueue(...)`` — from a worker
    thread, push an interrupt card on *loop* (the hub's, captured on it before
    ``asyncio.to_thread``). It schedules a push and nothing else: the card, the
    kernel decision and the policy are exactly what they would be on the loop."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop
        self._token = None

    def __enter__(self) -> decision_push_loop:
        self._token = _DECISION_PUSH_LOOP.set(self._loop)
        return self

    def __exit__(self, *_exc) -> None:
        _DECISION_PUSH_LOOP.reset(self._token)

# ── the refusal vocabulary (review round 2, MINOR 2) ─────────────────────────
#
# A refusal ran nothing, so it says nothing about how well a capability works and
# records no capability outcome (``_record_capability_outcome``). A handler that
# says so in its status (``refused``; ``blocked`` for a contract denial) is taken at
# its word whatever the reason. But many handlers return a refusal as
# ``{"status": "failed", "reason": ...}``, the same shape as an attempt that broke,
# so for ``failed`` the REASON decides: a reason listed for the task's kind is a
# refusal; any other reason — including one nobody listed yet — is a failure, the
# conservative direction (it lowers confidence, it can never earn autonomy).
#
# The principle (review round 3): a reason is a refusal only when it can ONLY mean
# "nothing was attempted" — a gate declined BEFORE any attempt. An ambiguous reason,
# one that can also follow an attempt that began, is a failure until its handler
# splits it into two reasons.
#
# Per kind (review round 4, item 4): the vocabulary maps each ACTION_CAPABILITY_MANIFESTS
# kind to the refusal reasons ITS handler returns (and the parameterised prefixes, the
# same way). A reason one handler uses as a refusal is not a refusal when another
# kind's handler returns it: ``kernel_denied`` from tool.rpc ran nothing, from a
# call handler (which never says it) it is an unknown reason, a failure. A kind resolves
# like the manifests do: its exact key, else a ``prefix.*`` pattern.
#
# Over ALL of a task's attempts (review round 4, item 1): the worker retries a task
# whose handler raised, and a gate can refuse the retry — the kill switch engaged, the
# kernel now denies, a budget was spent in between — after the first attempt broke (a
# database that was locked, a store it could not read). That refusal is true of the
# retry, not of the task: the capability WAS attempted and broke. So a task whose
# final attempt would record nothing (a refusal, a withheld result, a no-op or a mock)
# records ONE failure when an earlier attempt of it failed (its handler raised an
# error whose reason is not a refusal of its kind; the retry records that durably on
# the task). A first-attempt refusal, or a refusal on every attempt, still records
# nothing; a later success records the one success.
#
# Only the HANDLER's error is an attempt of the capability (review round 5, item 3).
# The worker's own bookkeeping after the handler returned — ``queue.transition(DONE)``
# raising — is not: that attempt's own outcome is recorded then and there (a success
# once, marked durably on the task so no later attempt records again; a returned
# failure counts as an attempt that broke; a refusal counts as nothing), and the task
# is retried or failed as before.
#
# The one class that is neither (review round 4, item 3; round 5, items 1 and 8):
# ATTEMPTED BUT WITHHELD BY GOVERNANCE. tool.rpc's local image runtime and the cloud
# image runtime (plugin.egress) re-check their gates after the backend request has
# completed; when a GOVERNANCE cause (a refusal of the kind: a kernel denial, a
# mediation hold, a changed approval, a gate switched off, the emergency stop) withholds
# an image that was already generated, they report ``withheld_after_generation`` (the
# cause in ``detail``). The capability ran and worked — governance withheld the result
# — so it is not a refusal (something was attempted) and not a failure (nothing broke):
# it records NOTHING (WITHHELD_REASONS_BY_KIND). A post-request check that BROKE (the
# kernel raising, a verdict that is not one, a record it cannot read, the backend's own
# source changing) is the machinery failing: a failure under its own reason, the same
# as before the request. Before the request the same gates stay refusals.
#
# A success is EXPLICIT (review round 5, item 8): a returned result records a success
# only when its status is one a handler uses for a success (SUCCESS_STATUSES), or when
# it carries no status but ``ok: True``. Any other status — the cloud image runtime's
# ``unknown`` (the submission may have happened, the result is not known), a status
# nobody listed — is a failure, the conservative direction.
#
# A capability that was never exercised records nothing (review round 5, item 9): a
# task whose kind has no registered handler runs through the executor's generic LLM
# fallback (``TaskExecutor.handles`` is False) — the capability its manifest names did
# not run, whatever the fallback returned or raised.
#
# Review round 6 — the three-way rule, path by path:
#   * A DEFERRAL is not work done (item 4). The default (offline) rails — call.outbound,
#     social.*, writeback.* with no credential and no live flag, node.dispatch with no
#     node transport — return their client's ``degraded({"status": "deferred"})``; each
#     broker lifts that marker and its reason to the top level (keeping ``status`` and
#     the nested key for its readers), and ``_attempt_outcome`` never counts a success
#     status wrapped around a degraded value (defence in depth). The record follows the
#     rule for a deferral: a credential or a transport this hub has not configured is
#     "nothing attempted", a configuration refusal of its kind
#     (``call_credential_not_configured``, ``social_credential_not_configured``,
#     ``writeback_credential_not_configured``, ``node_transport_not_built`` are listed
#     below): nothing is recorded. A nested degraded reason nobody listed is a failure.
#     A top-level mock (ADV-094) still records nothing: the handler itself says it did
#     nothing.
#   * The EXECUTION GUARD (item 6) runs before any attempt. A guard that declined for a
#     gate it can name raises ``ExecutionGuardDeclined(reason)``; the task still fails
#     (``mediation_execution_context_required``, a TaskQueueError, the reason kept as
#     ``guard_reason``), and the capability records NOTHING when the reason is a refusal
#     of the kind (the cloud image and URL monitor guards: the plugin or heavy features
#     off, mediation or the kernel switched off, the credential missing, the key, the
#     job or the approval record changed, a secret in the prompt). A guard that returned
#     a bare False, raised anything else, or named an unlisted reason is a failure.
#   * A MEDIATION STORE that cannot be read (item 2) is machinery:
#     ``TaskQueue.validate_mediated_execution`` raises ``MediationStateUnavailable``
#     instead of answering False, and every caller reports it as a failure
#     (``mediation_state_unavailable`` in the image, cloud image and URL monitor
#     runtimes; the worker's own pre-dispatch check fails the task before the handler,
#     recording nothing — no handler ran). False stays the governance hold
#     ``mediation_execution_required``.
#   * A PROVIDER the owner reconfigured during a local image request (item 1) reaches
#     the guard as ``backend_binding_changed`` — governance, the image withheld (0,0);
#     ``approval_binding_invalid`` is only an approval record that is missing,
#     unreadable or does not match the running row (a failure).
#   * A cloud image whose bytes and completion record are durable but whose CATALOG row
#     failed (item 3) is a success with ``warning: catalog_record_failed``; ``unknown``
#     is only an image that may exist remotely and is not durably kept here.
#   * The URL monitor (item 7) splits like the cloud image runtime: a gate declining
#     at the dial is ``refused`` (0,0); a gate declining on a check after the response
#     arrived withholds it (``withheld_after_fetch``, 0,0); a fetch or kernel that broke
#     is a failure.
#
# What counts as a refusal: a governance decision (kernel, capability token, kill
# switch, allowlist, approval binding, a human decision the handler needs), a spent
# budget, a guard against a concurrent or changed request, or a capability this hub
# has not configured. What does not: a malformed request the handler could not carry
# out (``invalid_call``, ``bad_args``, ``unknown_target_action``), an error of the
# capability's own machinery — even one before the attempt, such as a classifier that
# crashed or a store that could not be read (``client_error``, ``send_failed``,
# ``tool_error``, ``apply_failed``, ``verification_failed``, ``classify_failed``,
# ``provider_store_unavailable``, ``install_failed``, ``promotion_store_unavailable``,
# ``attention_ledger_unavailable``, ``work_run_ledger_unavailable``,
# ``wall_time_budget_exceeded``, ``capability_broker_unavailable``,
# ``mediation_state_unavailable``, ``driver_failed``, a kernel that raised or answered
# with no Decision — ``kernel_error``, ``local_guard_failed`` — or is not there —
# ``kernel_unavailable``).
#
# Known gap (review round 4, closure C; not fixed here): ``credential_not_configured``
# (call.outbound, social.*, writeback.*) also covers a secret that is configured but
# cannot be decrypted — ``SecretBroker._safe_get`` swallows ``SecretStoreError`` and
# the lookup reads as not found. That is a store failure reported as a refusal; the
# broker lives in a protected module (agents/core/security/secret_broker.py), so the
# split is the owner's change to make.
#
# Known gaps (review round 5, item 5; not fixed here): duplicate EFFECTS the net above
# cannot prevent. It records one outcome per task; it cannot undo what a broken attempt
# left behind when the handler's own write is not idempotent and the retry repeats it:
#   * goal.approve — CLOSED by H464c: ``open_run`` checks and inserts in one write
#     transaction that rolls back on any failure (a commit that raised leaves no row for
#     the next commit to write), and a ``task:<id>:…`` approval opens ONE run, ever — the
#     retry gets the run the first attempt opened (same pinned fingerprint), with that
#     run's goal id, or ``approval_already_used``.
#   * permission.grant — ``apply_grant`` runs ``_insert`` then ``_audit``/``commit`` with
#     no rollback; one of those raising lets the retry insert a SECOND grant.
#   * channel.reply — narrowed by H081: the broker keys the send and the inbox record to
#     the task and the approval it runs under (``channel_reply.reply_delivery_key``), so
#     a retry after ``record_outbound`` raised, or after DONE failed, finds the reply
#     already sent and records it once, and a reply that may have arrived is withheld.
#     Still open: the ledger recognises a key only within
#     ``delivery_ledger.IDEMPOTENCY_WINDOW_S`` (24 h) of the first send, so a later retry
#     sends the reply again; and a task that went back to the decision inbox (e.g.
#     ``_recalled_by_mode``) and that the owner approves again, edited or not, runs under
#     a new key, so a reply that already went out is sent and recorded again.
# Each needs its handler to key the write to the task (or roll back before raising).
#
# Known gaps (review round 6; documented, not fixed here):
#   * The ComfyUI local image provider drops the post-request ``guard``
#     (``media_backends/registry.py:134``, ``ComfyImageProvider.generate``): a
#     governance change during a ComfyUI generation is not rechecked after the request,
#     so the image is published and a success recorded.
#   * A task whose DONE transition failed is retried, so its handler runs again (only
#     the record is kept right: round 5, item 3); with a duplicate-effect gap above that
#     is not closed, that retry can repeat the effect.
#
# Collected by reading the executor of every ACTION_CAPABILITY_MANIFESTS kind the
# worker runs. The kinds with an empty entry (kg.write, media.image/thumbnail/video,
# terminal.exec, file.write, browser.step, desktop.step, host.control,
# repo.sync, admin.*, payment, mcp.mutating) have no worker executor
# of their own that returns a refusal as ``failed``; their implementations run at a
# route or the unified action API.
_REFUSALS_BY_KIND: dict[str, tuple[str, ...]] = {
    # Hermes is consumed by its own signed, one-use runtime bridge. The generic
    # autonomy executor cannot run this kind and therefore has no handler-returned
    # `failed` reason to classify as an unattempted refusal here.
    "hermes.runtime": (),
    # Signed provider admission runs in ProviderPackageStore.promote through the
    # Action Kernel. This worker has no plugin.load executor returning `failed`.
    "plugin.load": (),
    # Owner credential, selection and named endpoint mutations run in their
    # dedicated owner services under exact Kernel receipts. This worker runs
    # none of these actions or their handler-returned refusal vocabularies.
    "provider.credential": (),
    "provider.selection": (),
    "provider.custom_endpoint": (),
    # node.dispatch — NodeMesh.execute re-authorises at action time: NodeMesh._authorize
    # and security.capability.authorize (``kill-switch engaged for scope '<scope>'``
    # matches by prefix, below). ``capability_broker_unavailable`` is not one: the
    # broker (``orch.capabilities``) is None only when its component failed to start —
    # machinery, a failure (round 5, item 7).
    # ``node_transport_not_built`` is the deferral every dispatch returns while no node
    # transport exists (round 6, item 4): nothing was attempted.
    "node.dispatch": ("unknown_node", "no_valid_capability",
                      "no valid capability token for this action", "denied",
                      "node_transport_not_built"),
    # call.outbound — CallBroker.execute (budget ledger, credential, live-rail config,
    # interrupt budget; ``call_config_missing:<keys>`` matches by prefix, below).
    # ``interrupt_budget_exhausted`` is only an attention ledger that declined to admit
    # the call (a spent budget, or a delivery it already settled before dispatch); a
    # ledger that cannot be read is ``attention_ledger_unavailable``, a failure
    # (round 4, item 5).
    # ``call_credential_not_configured`` is the default (offline) rail's deferral with no
    # credential (round 6, item 4), like ``social_…`` and ``writeback_…`` below.
    "call.outbound": ("budget_exceeded", "credential_not_configured", "call_config_missing",
                      "interrupt_budget_exhausted", "call_credential_not_configured"),
    # social.* — SocialBroker.execute / _execute_postiz.
    "social.*": ("credential_not_configured", "postiz_not_configured",
                 "social_credential_not_configured"),
    # writeback.* — WriteBackBroker.execute.
    "writeback.*": ("credential_not_configured", "writeback_credential_not_configured"),
    "payment": (),
    # plugin.egress — the coordinator's URL monitor routing, the URL monitor and cloud
    # image executors, all ``refused``; and the gates their EXECUTION GUARDS report
    # before any attempt (round 6, item 6: ``ExecutionGuardDeclined`` — the plugin or a
    # heavy feature switched off, mediation not enforced or the kernel switched off, the
    # credential missing, the key or the monitored job changed since the approval, the
    # approval record no longer binding the task, a secret in the prompt). The same gates
    # in ``execute`` return ``refused``; after the request they withhold (below).
    "plugin.egress": ("URL monitor unavailable", "unsupported egress operation",
                      "URL monitor execution claim required",
                      "cloud image execution claim required",
                      "cloud_image_unavailable", "enforced_mediation_unavailable",
                      "credential_not_configured", "configuration_changed",
                      "approved_payload_changed", "prompt_screening_refused",
                      "provider_routing_changed", "provider_routing_invalid", "cancelled_by_owner"),
    "mcp.mutating": (),
    # host.control — the hub's own restart asked for in the HUD (H160): its card, the stops and
    # the control gate are read before anything stops. Model control and keep-awake run at
    # their own callers.
    "host.control": ("edit_not_supported", "not_requested", "payload_changed", "hub_applies_restart",
                     "estop_engaged", "kill_switch_engaged", "kernel_denied", "action_running", "manual"),
    # tool.rpc — the coordinator's image-only gate, ToolRPCServer.execute (allowlist,
    # H506 class binding, trusted execution, kernel), the image dispatcher's cloud
    # routing guard and the local image runtime's own guard BEFORE the backend request
    # (after it, each of these gates is ``withheld_after_generation``: round 4, item 3;
    # this list is also what decides that — ``media_backends.comfyui.governance_withholds``,
    # round 5, item 1). The runtime gates ``local_image_disabled``, ``kernel_required``
    # and ``heavy_features_paused`` are refusals since that split. Failures, not listed
    # (before OR after the request): ``classify_failed`` (the classifier crashed:
    # machinery), ``approval_binding_invalid`` (an approval record missing, unreadable
    # or not matching the running row — a provider changed since the approval is
    # ``backend_binding_changed``, round 6, item 1), ``mediation_state_unavailable`` (the
    # queue's mediation state could not be read, round 6, item 2),
    # ``validation_failed`` (also a preflight that raised),
    # ``runtime_changed_restart_required`` / ``backend_source_changed`` (the code itself
    # changed), ``local_guard_failed`` / ``kernel_error`` (the kernel raised or gave no
    # verdict). ``gpu_busy`` (H515) is a deferral: a local model was answering, nothing was
    # attempted. A model that would not unload (``gpu_unload_failed``) and an image program
    # that does not answer (``image_program_unavailable``) are failures. A picture that the
    # owner cancelled (``cancelled_by_owner``, H598) says nothing about the capability.
    "tool.rpc": ("image_task_required", "tool_not_allowed", "permission_revoked",
                 "approval_class_mismatch", "approval_tool_mismatch", "trusted_execution_required", "kernel_denied",
                 "cloud_worker_required", "approved_payload_changed", "backend_binding_changed",
                 "mediation_execution_required", "local_image_disabled", "kernel_required",
                 "heavy_features_paused", "gpu_busy", "cancelled_by_owner"),
    "repo.sync": (),
    # session.loop_tick — a /loop wakeup is a turn, never an autonomy-worker task.
    "session.loop_tick": (),
    # session.board_wake — so is the turn a finished card starts in the chat that asked (H472).
    "session.board_wake": (),
    # room.discussion_turn — and so is an agent's turn in a room's discussion (H656).
    "room.discussion_turn": (),
    "admin.kill_switch": (),
    "admin.capability_issue": (),
    # admin.agent_roster — H202's roster changes run only from admin routes and the CLI,
    # never as an autonomy task, so no handler here returns a refusal for it.
    "admin.agent_roster": (),
    # admin.provider_key_pool — H372's key pool changes run only from admin routes, the HUD and
    # the CLI, never as an autonomy task.
    "admin.provider_key_pool": (),
    # admin.maintenance — H190's maintenance operations run only from admin routes.
    "admin.maintenance": (),
    # admin.execution_target — H219's choice of where commands run is made only from admin routes.
    "admin.execution_target": (),
    # skill.generation — H330's gate on every write of a skill's bytes runs inline in the
    # batch, proposal and loader paths (they answer ``kernel_denied`` themselves), never as
    # an autonomy task, so no handler here returns a refusal for it.
    "skill.generation": (),
    "kg.write": (),
    # channel.reply — ChannelReplyBroker.execute (its contract denial is ``blocked``).
    "channel.reply": ("channel_manager_unavailable", "reply_transport_unavailable"),
    # skill.install — approval.apply_approved (which answers ``refused`` for what it
    # declined itself; H353), AcquisitionRuntime.execute_install_task and
    # PromotionBroker.execute_task. ``promotion_refused`` is only a check that declined
    # before any install work (disabled, no approved proposal, the quarantine's package
    # hash check, receipt tamper); once the journal began — whatever raised — it is
    # ``install_failed``, and a store unreadable before any write (proposals, quarantine,
    # the journal inside ``begin``) is ``promotion_store_unavailable``: both failures
    # (round 3, item 1; round 4, item 2).
    "skill.install": ("acquisition_unavailable", "promotion_refused"),
    # media.present / media.restore — media_approval.apply_approved answers ``refused`` for
    # what declined before the device was driven; a device that failed is ``failed``.
    "media.present": (),
    "media.restore": (),
    "desktop.step": (),
    "browser.step": (),
    # permission.grant — PermissionLedger.apply_grant, all ``refused`` (a contract
    # denial carries the contract's own reason).
    "permission.grant": ("kind_mismatch", "human_decision_required", "decision_not_approval",
                         "payload_required", "contract_denied", "never_entry"),
    "terminal.exec": (),
    # These handlers return an explicit refusal/partial result, never `failed`
    # with a governance reason. Post-claim partial effects remain failures.
    # The board handler's preflight refusals use status=refused; execution
    # failures raise. It never returns a failed/refusal reason to classify here.
    "kanban.worker": (),
    "checkpoint.restore": (),
    "checkpoint.maintenance": (),
    "file.write": (),
    # model_setup.apply_approved returns ``refused`` for what declined before a download
    # started; an Ollama that does not answer is ``failed``, a failure.
    "model.pull": (),
    # session_save.apply_approved returns ``refused`` for what declined before a write; a
    # write that broke is ``failed`` / ``write_failed``, a failure.
    "report.export": (),
    # session_prune.apply_approved returns ``refused`` for what declined before a copy was
    # erased; a copy that could not be removed is ``failed`` / ``copies_left``, a failure.
    "session.purge": (),
    "memory.forget": (
        "human_decision_required", "decision_not_approval", "payload_required",
        "unchanged_human_approval_required", "payload_changed", "removal_not_allowed",
        "review_changed", "record_missing",
    ),
    # settings.voice_command — irreversible.execute and command_settings.apply_approved,
    # returned as ``refused``; a store that fails while applying is returned as
    # ``failed`` / ``provider_store_unavailable``, a failure (round 3, item 5).
    "settings.voice_command": (
        "unknown_kind", "human_decision_required", "decision_not_approval", "payload_required",
        "edit_not_supported", "decision_not_accept", "not_requested", "payload_changed",
        "invalid_provider_id", "payload_invalid", "invalid_command", "not_armed", "safe_mode",
        "changed_since_request", "provider_revision_conflict", "provider_capacity_full"),
    # hub.update — the irreversible human guard and recorded-card checks can
    # refuse before the updater begins. `authority_changed` is intentionally
    # excluded: it can also follow a completed merge and bounded rollback.
    "hub.update": (
        "human_decision_required", "decision_not_approval", "payload_required",
        "edit_not_supported", "not_requested", "payload_changed",
        "hub_applies_update", "update_in_progress", "action_running"),
    # hub.restart arming guards return explicit refused status; an unexpected
    # apply_failed or DONE bookkeeping error remains a real execution failure.
    "hub.restart": (),
    # goal.approve — the coordinator's _open_approved_goal: its refusals are all
    # ``refused`` (the GoalContractError / WorkRunError reason). A work-run ledger that
    # failed to construct is ``failed`` / ``work_run_ledger_unavailable``, a failure
    # (round 4, item 5).
    "goal.approve": (),
    # research — unavailable/configuration paths return ``noop``; a websearch
    # exception returns ``failed`` and remains a genuine execution failure.
    "research": (),
    # a2a.outbound — checked by the A2A runtime when an approved call sends; its refusals
    # come back from the tool as ``ok: False`` reasons, never as a worker ``failed``.
    "a2a.outbound": (),
    # hook.exec — G17's owner hooks cross the kernel inline in hooks.runner (its refusals
    # are named reasons of the run, e.g. ``kernel_denied``), never as an autonomy task;
    # the approval card is ``hooks.define`` (irreversible tier), so no handler here
    # returns a refusal for it.
    "hook.exec": (),
    # DRA-59 — ordinary coordinator task kinds: refusals return explicit ``noop``/``refused``
    # statuses, while uncaught handler exceptions remain genuine ``failed`` outcomes.
    "search": (),
    "monitor": (),
    "scan": (),
    "lookup": (),
    "check": (),
    "summarize": (),
    "analyze": (),
    "review": (),
    "draft": (),
    "plan": (),
    "prepare": (),
    "note": (),
    "reminder": (),
    "memory_write": (),
    "prompt_optimization": (),
    "agent_promotion": (),
    "calendar_event": (),
    "restart_service": (),
    "email_send": (),
    "message": (),
    "channel_send": (),
    "skill_install": (),
    # The recorded notices — record_notice always returns ``noop``.
    "monitor.alert": (),
    "monitor.recovery": (),
    "monitor.log_spike": (),
    "monitor.log_trend": (),
    "monitor.log_daily": (),
    "tech_scout.finding": (),
    # What an ambient monitor proposes: its handlers never return ``failed``.
    "ambient.decision": (),
    "ambient.action": (),
    # create_task — WriteBackBroker.execute, as for ``writeback.*``.
    "create_task": ("credential_not_configured", "writeback_credential_not_configured"),
    # media.* — refuse_without_a_maker always answers ``refused``.
    "media.image": (),
    "media.thumbnail": (),
    "media.video": (),
    # a2a.task — A2ATasks.execute reads the task, its peer and its state before an agent begins.
    "a2a.task": ("unknown_task", "peer_not_allowed", "already_decided"),
    # roompeer.* — RoomPeerService.approve_invitation, confirm_member and execute read the
    # invitation, the membership, the grant and the kill switch before anything happens. A
    # call then runs ToolRPCServer.execute, so its own refusals (``tool.rpc``) count too.
    "roompeer.invite": ("unknown_invitation", "invitation_approved", "invitation_accepted",
                        "invitation_expired", "terms_changed"),
    "roompeer.confirm": ("unknown_member", "membership_active", "membership_revoked",
                         "membership_refused", "key_changed", "room_gone", "member_id_in_use"),
    "roompeer.call": ("membership_revoked", "principal_mismatch", "tool_not_granted",
                      "room_reauthorization_required", "room_gone", "kernel_denied",
                      "tool_unavailable", "tool_not_offerable", "tool_not_allowed",
                      "approval_class_mismatch", "approval_tool_mismatch", "trusted_execution_required"),
    # The owner's irreversible requests: ``irreversible.execute`` and every apply function
    # answer ``refused`` when they declined; ``failed`` from them is a real failure.
    "backup.restore": (),
    # The promotion it runs declines before any install work (as for ``skill.install``).
    "extensions.install": ("promotion_refused",),
    "extensions.source_add": (),
    "files.delete": (),
    "files.move": (),
    "files.rename": (),
    "files.trash": (),
    "hooks.define": (),
    "hub.update_channel": (),
    "hub.update_rollback": (),
    "hub.update_trust": (),
    "lsp.install": (),
    "settings.retention": (),
    "skills.publish": (),
    "skills.publish_target": (),
    "skills.tap_add": (),
    "system.uninstall": (),
    "ui_plugins.install": (),
    "git.action": (),
}
REFUSAL_REASONS_BY_KIND: dict[str, frozenset[str]] = {
    kind: frozenset(reasons) for kind, reasons in _REFUSALS_BY_KIND.items()}
# The refusal reasons that carry a parameter, per kind.
REFUSAL_REASON_PREFIXES_BY_KIND: dict[str, tuple[str, ...]] = {
    "call.outbound": ("call_config_missing:",),
    "node.dispatch": ("kill-switch engaged for scope ",),
}
# Attempted, then withheld by governance: records nothing (see above). plugin.egress:
# the cloud image runtime's recheck after the provider answered (round 5, item 8), and
# the URL monitor's check after the response arrived (round 6, item 7).
WITHHELD_REASONS_BY_KIND: dict[str, frozenset[str]] = {
    "tool.rpc": frozenset({"withheld_after_generation"}),
    "plugin.egress": frozenset({"withheld_after_generation", "withheld_after_fetch"}),
}
# Statuses by which a handler itself says it declined.
REFUSAL_STATUSES = frozenset({"refused", "blocked"})
# Statuses by which a handler says its capability did the work (round 5, item 8),
# collected from the executor of every manifest kind: ``ok`` (node, call, social,
# writeback, channel.reply, permission.grant, goal.approve, settings.voice_command,
# tool.rpc, plugin.egress — the URL monitor and the cloud image completion; the
# executor's own wrapping of a non-dict result), ``redirect`` (the URL monitor's hop
# answered with a redirect for the job to follow), ``verified`` (house),
# ``installed`` (skill.install) and ``started`` (a2a.task: an agent began to answer).
# Every other status is a failure.
SUCCESS_STATUSES = frozenset({"ok", "redirect", "verified", "installed", "started"})


def _vocabulary_kind(kind: object) -> str | None:
    """The vocabulary entry for a task kind: its exact key, else a ``prefix.*`` pattern
    (the resolution ``capability_manifests.manifest_for_action`` uses)."""
    if not isinstance(kind, str) or not kind:
        return None
    if kind in REFUSAL_REASONS_BY_KIND:
        return kind
    return next((pattern for pattern in REFUSAL_REASONS_BY_KIND
                 if pattern.endswith(".*") and kind.startswith(pattern[:-1])), None)


def is_refusal_reason(kind: object, reason: object) -> bool:
    """Whether a ``failed`` result's (or a raised error's) reason names a refusal of the
    handler of *kind*."""
    entry = _vocabulary_kind(kind)
    if entry is None or not isinstance(reason, str) or not reason:
        return False
    return (reason in REFUSAL_REASONS_BY_KIND[entry]
            or reason.startswith(REFUSAL_REASON_PREFIXES_BY_KIND.get(entry, ())))


def is_refusal(kind: object, result: object) -> bool:
    """Whether a handler's returned result is a refusal: nothing ran, nothing to record."""
    if not isinstance(result, dict):
        return False
    status = result.get("status")
    if status in REFUSAL_STATUSES:
        return True
    return status == "failed" and is_refusal_reason(kind, result.get("reason"))


def is_withheld(kind: object, result: object) -> bool:
    """Whether a returned ``failed`` result is an attempt governance withheld the result
    of (the capability ran and worked): nothing to record."""
    entry = _vocabulary_kind(kind)
    return (entry is not None and isinstance(result, dict) and result.get("status") == "failed"
            and result.get("reason") in WITHHELD_REASONS_BY_KIND.get(entry, ()))


# A retry marks the task with the failed attempts before it (round 4, item 1), and
# with the outcome an earlier attempt already recorded (round 5, item 3: a success
# whose DONE transition raised), in the task's ``result`` (outside every execution
# fingerprint; DONE/FAILED overwrite it).
_FAILED_ATTEMPTS_KEY = "failed_attempts"
_OUTCOME_RECORDED_KEY = "outcome_recorded"


def _earlier_failed_attempts(task: Task) -> int:
    result = task.result if isinstance(task.result, dict) else {}
    count = result.get(_FAILED_ATTEMPTS_KEY)
    return count if type(count) is int and count > 0 else 0


def _outcome_already_recorded(task: Task) -> bool:
    return isinstance(task.result, dict) and task.result.get(_OUTCOME_RECORDED_KEY) is True


def _retry_record(error: BaseException, *, failures: int, recorded: bool) -> dict | None:
    """The task's ``result`` while it waits for its retry: the error, with the marks the
    next attempt reads. None (the result is left as it is) when there is nothing to mark."""
    if not failures and not recorded:
        return None
    record = _failure_record(error)
    if failures:
        record[_FAILED_ATTEMPTS_KEY] = failures
    if recorded:
        record[_OUTCOME_RECORDED_KEY] = True
    return record


def _guard_refusal(result: dict) -> TaskQueueError:
    """The error that fails a task whose execution guard declined (the executor's
    ``mediation_execution_context_required``). When the guard named its reason
    (``ExecutionGuardDeclined``, review round 6, item 6) the error carries it as
    ``reason`` — so a governance decline in the kind's refusal vocabulary records
    nothing, like any refusal raised before an attempt — and the FAILED task keeps it
    (``guard_reason``). A guard that declined without a reason, or broke, stays a
    failure."""
    error = TaskQueueError("mediation execution context refused")
    reason = result.get("guard_reason")
    if isinstance(reason, str) and reason:
        error.reason = reason
        error.task_record = {"guard_reason": reason}
    return error


def _permission_gone(result: object) -> bool:
    """H672 — the approved tool call did not run: whoever asked for it may not use the tool now."""
    from ..live_changes import PERMISSION_REVOKED

    return (isinstance(result, dict) and result.get("status") == "failed"
            and result.get("reason") == PERMISSION_REVOKED)


def _raise_if_permission_gone(result: object) -> None:
    if _permission_gone(result):
        error = TaskQueueError(str(result.get("detail") or "the tool was taken away since it was asked for"))
        error.reason = result["reason"]
        error.task_record = {"status": "failed", "reason": result["reason"], "tool": str(result.get("tool") or "")}
        raise error


#: Cards that exist only to ask a person, besides every tool call card (``toolrpc.<name>``).
_PERSON_CARDS = frozenset({"create_task", "media.image", "media.thumbnail", "media.video",
                           "roompeer.invite", "roompeer.confirm", "roompeer.call", "a2a.task"})


def _asks_a_person(kind: str) -> bool:
    """Whether a mediated card waits for a person whatever the policy reads in its name.

    The producers of these cards always ask. Someone else can propose the same kind (a posted
    task, a scheduled job, a step of a goal), and the policy would approve a tool called
    ``..._search`` by itself."""
    return kind.startswith("toolrpc.") or kind in _PERSON_CARDS


def _failure_record(error: BaseException) -> dict:
    """The FAILED task's result: the error, plus the flags a handler's error carries for
    the record (``task_record``, e.g. house's ``manual_recovery_required``)."""
    record: dict = {"error": str(error)}
    extra = getattr(error, "task_record", None)
    if isinstance(extra, dict):
        for key, value in extra.items():
            if isinstance(key, str) and key != "error" and isinstance(value, (bool, int, str)):
                record[key] = value
    return record


# executor(task) -> dict result ; notifier(task) -> bool (pushed ok)
Executor = Callable[[Task], Awaitable[dict]]
Notifier = Callable[[Task], Awaitable[bool]]


#: H484 — deciders that are not a person. Under the approval mode ``off`` an approval by
#: one of these (or by a decider not listed anywhere: unknown is a machine) does not run.
#: The checkpoint controller's set, plus the auxiliary model and the runtime.
MACHINE_DECIDERS = frozenset({"", "policy", "system", "kernel", "auto", "worker", "scheduler",
                              "smart_approval", "owner_once", "consent", "aux_llm", "runtime",
                              "session_grant", "command_rule"})
#: The decisions that are a person's approval.
HUMAN_APPROVALS = frozenset({"accept", "approve", "edit"})


class _ExecutionPermit:
    """Shared one-use permit that cannot be replayed by a copied ContextVar."""

    def __init__(self, task: Task) -> None:
        self._fingerprint = TaskQueue.execution_fingerprint(task)
        self._active = True
        self._consumed = False
        self._lock = threading.Lock()

    def consume(self, task: Task, *, validate: Callable[[Task, str], bool]) -> bool:
        with self._lock:
            if not self._active:
                return False
            self._active = False
            fingerprint = TaskQueue.execution_fingerprint(task)
            if (
                not self._fingerprint
                or fingerprint != self._fingerprint
                or task.status != TaskStatus.RUNNING.value
            ):
                return False
        allowed = validate(task, self._fingerprint)
        if allowed:
            with self._lock:
                self._consumed = True
        return allowed

    @property
    def consumed(self) -> bool:
        with self._lock:
            return self._consumed

    def revoke(self) -> None:
        with self._lock:
            self._active = False


def is_night_window(hour: int, start: int = 23, end: int = 6) -> bool:
    """True if `hour` falls in the night window (handles wrap past midnight)."""
    if start == end:
        return False
    if start < end:
        return start <= hour < end
    return hour >= start or hour < end  # wraps midnight, e.g. 23→6


#: The highest risk tier the night shift runs: reversible work. Above it waits for day.
NIGHT_MAX_TIER = int(RiskTier.REVERSIBLE)


def night_tier_cap(get_setting: Callable[..., object], hour: int) -> int | None:
    """The risk-tier limit in force at local `hour` (H6.6), or None when there is none:
    the night shift is off, or `hour` is outside autonomy.night_start/night_end."""
    if not get_setting("autonomy.night_shift", False):
        return None
    start = int(get_setting("autonomy.night_start", 23) or 23)
    end = int(get_setting("autonomy.night_end", 6) or 6)
    return NIGHT_MAX_TIER if is_night_window(hour, start, end) else None


class InterruptBudget:
    """Compatibility view over H33's durable global attention ledger."""

    def __init__(
        self,
        per_day: int = INTERRUPT_BUDGET_PER_DAY,
        *,
        ledger=None,
        dimension: str = "interrupts/day",
        attention_ledger: AttentionLedger | None = None,
        timezone_name: str = "UTC",
    ):
        self._k3 = ledger
        self._dimension = dimension
        self._timezone_name = timezone_name
        self._owns_attention_ledger = attention_ledger is None
        self.attention_ledger = attention_ledger or AttentionLedger(
            ":memory:",
            timezone_name=timezone_name,
            per_day=per_day,
            k3=ledger,
        )
        self.attention_ledger.per_day = per_day
        self.delivery_broker = AttentionDeliveryBroker(self.attention_ledger)
        self._day = date.today()
        self._counter = 0

    @property
    def per_day(self) -> int:
        return self.attention_ledger.per_day

    @per_day.setter
    def per_day(self, value: int) -> None:
        self.attention_ledger.per_day = value

    def _roll(self) -> None:
        # Kept solely for the old public test/API that mutates ``_day``. Real
        # rollover is owner-timezone aware and persistent inside AttentionLedger.
        today = date.today()
        if today != self._day and self._owns_attention_ledger:
            self.attention_ledger.close()
            self.attention_ledger = AttentionLedger(
                ":memory:",
                timezone_name=self._timezone_name,
                per_day=self.per_day,
                k3=self._k3,
            )
            self.delivery_broker = AttentionDeliveryBroker(self.attention_ledger)
            self._day = today
            self._counter = 0

    def remaining(self) -> int:
        self._roll()
        return self.attention_ledger.remaining()

    def consume(
        self,
        *,
        delivery_id: str | None = None,
        channel_class: str = "legacy",
    ) -> bool:
        self._roll()
        self._counter += 1
        delivery_id = delivery_id or f"legacy-{self._day.isoformat()}-{self._counter}"
        reservation = self.attention_ledger.reserve(delivery_id, channel_class)
        if reservation.admitted and reservation.state == "reserved":
            self.attention_ledger.start_dispatch(delivery_id)
            self.attention_ledger.delivered(delivery_id)
        return reservation.admitted


class AutonomyWorker:
    #: H065 — seconds a new ASK waits for the owner before it expires, or None: no limit.
    approval_expiry: Optional[Callable[[], float | None]] = None
    #: H676 — reads the owner's choice per unattended door (``kernel/unattended.py``).
    unattended_policy: Optional[Callable[[], object]] = None

    def __init__(
        self,
        queue: TaskQueue,
        policy: Optional[AutonomyPolicy] = None,
        executor: Optional[Executor] = None,
        notifier: Optional[Notifier] = None,
        budget: Optional[InterruptBudget] = None,
        audit=None,
        prefs=None,
        kill_switch=None,
        delivery_broker: AttentionDeliveryBroker | None = None,
        clock: Optional[Callable[[], float]] = None,
        running_ttl_seconds: float = 3600.0,
        kernel=None,
        mediation_signer: DetachedHMACSigner | None = None,
        mediation_clock_ms: Optional[Callable[[], int]] = None,
        mediation_receipt_ttl_ms: int = 86_400_000,
        restart_runtime=None,
        restart_completed=None,
    ):
        self.queue = queue
        self.policy = policy or AutonomyPolicy()
        if hasattr(self.policy, "outcome_provider"):
            self.policy.outcome_provider = self._capability_outcome_stats
        self.executor = executor
        self._parallel_tick_lock = asyncio.Lock()
        self._recall_refused: set[int] = set()     # H484: logged once, not every tick
        #: H037: by kind, whether an approved row has to wait although it could run.
        self._kind_holds: dict[str, Callable[[Task], bool]] = {}
        self.notifier = notifier
        self.budget = budget or InterruptBudget()
        self.delivery_broker = delivery_broker or getattr(self.budget, "delivery_broker", None)
        self.audit = audit
        self.prefs = prefs
        # O26-P0.7 (F3): the executor seam honors the global kill-switch
        # KERNEL-INDEPENDENTLY — before this, engaging the halt did not stop an
        # already-approved broker task from executing on a default install.
        self._kill_switch = kill_switch
        import time as _time

        self._clock = clock or _time.time
        # Q6: TTL for the stuck-RUNNING reaper; <=0 disables it.
        self.running_ttl_seconds = float(running_ttl_seconds)
        # Strong refs to fire-and-forget push tasks so they aren't GC'd mid-flight.
        self._bg_tasks: set = set()
        # H462 — a push a worker thread scheduled onto the hub loop
        # (``decision_push_loop``), registered BEFORE that thread returns and
        # resolved when the push has finished, so :meth:`settle_pushes` can await it
        # even while the loop has not yet run the callback that starts it.
        self._scheduled_pushes: set[concurrent.futures.Future] = set()
        self._scheduled_pushes_lock = threading.Lock()
        # E5.0 — the work-run ledger, when company mode has one. A seam rather
        # than a constructor argument: the worker predates company mode and must
        # keep working with no ledger at all, which is also the default.
        self.work_run_ledger = None
        self.approval_judge = None
        self.chat_edits = None   # H066: the owner's timed file-edit permission, bound at boot
        self.command_rules = None   # H482: the owner's command rules, bound at boot
        self.sudo_passwords = None  # H226: typed with the yes to a `sudo` command, bound at boot
        self.chat_trust = None   # H485: a chat's standing (``session_trust``), bound at boot
        self._mediation_kernel = kernel
        self._mediation_signer = mediation_signer or DetachedHMACSigner(None)
        self._mediation_clock_ms = mediation_clock_ms or (lambda: int(time.time() * 1000))
        self._mediation_receipt_ttl_ms = int(mediation_receipt_ttl_ms)
        self._restart_runtime = restart_runtime
        self._restart_completed = restart_completed
        self._execution_context = ContextVar(
            f"autonomy_mediated_execution_{id(self)}", default=None
        )

    def attach_approval_judge(self, judge, *, loop=None, capacity=None, audit=None) -> None:
        """Bind default advisory review and optional sealed smart terminal decisions."""
        from .task_approval_judge import TaskApprovalJudge

        adapter = TaskApprovalJudge(self.queue, worker=self)
        adapter.attach_judge(judge, loop=loop, capacity=capacity)
        adapter.attach_audit(audit)
        self.approval_judge = adapter

    def hold_kind(self, kind: str, held: Callable[[Task], bool]) -> None:
        """Let *held* say which approved rows of *kind* wait. They stay approved, take no place in a
        tick from other work, and run on the first tick after it says no."""
        self._kind_holds[kind] = held

    def _on_hold(self, task: Task) -> bool:
        held = self._kind_holds.get(task.kind)
        return held is not None and held(task)

    def _rows_on_hold(self) -> tuple[int, ...]:
        return tuple(task.id for kind in self._kind_holds for task in self.queue.active_kind_tasks(kind)
                     if task.status == TaskStatus.APPROVED.value and self._on_hold(task))

    def smart_terminal_approved(self, task_id: int) -> bool:
        adapter = self.approval_judge
        return adapter is not None and adapter.verify_smart_approval(task_id)

    def _schedule_approval_judge(self, task: Task) -> None:
        adapter = self.approval_judge
        if adapter is not None:
            adapter.schedule(task.id)

    def bind_mediation(self, kernel, signer: DetachedHMACSigner | None) -> None:
        """Bind the existing Action Kernel and detached owner signer to this worker."""

        from ..kernel.binding import MediationKernelBridge

        if kernel is not None and not isinstance(kernel, MediationKernelBridge):
            kernel = MediationKernelBridge(kernel)
        self._mediation_kernel = kernel
        self._mediation_signer = signer or DetachedHMACSigner(None)

    def kernel_gate(self, action, capability=None, budget=None, *, approval_check=None):
        """Broker-facing kernel hook that preserves the exact decision for enqueue."""

        kernel = self._mediation_kernel
        if not callable(kernel):
            raise RuntimeError("action kernel is unavailable")
        from ..kernel import Action

        origin = self._effective_origin(getattr(action, "origin", "generated"))
        payload, _tainted = self._mark_payload_for_origin(getattr(action, "payload", None), origin)
        finalized_action = Action(
            kind=action.kind,
            agent=action.agent,
            title=action.title,
            payload=payload,
            scope=action.scope,
            origin=origin,
        )
        if approval_check is None:
            decision = kernel(finalized_action, capability=capability, budget=budget)
        else:
            decision = kernel(finalized_action, capability=capability, budget=budget,
                              approval_check=approval_check)
        try:
            from ..kernel import Verdict

            if (
                decision.verdict is Verdict.DENY
                and self.queue.mediation_mode in {"enforce", "hold"}
                and self.queue.classify_mediation(finalized_action.kind) is not False
            ):
                self.queue.record_mediation_refusal(finalized_action.kind)
        except Exception:
            logger.warning("could not persist kernel refusal evidence", exc_info=True)
        return decision

    def kernel_admission(self, action):
        """Ask the kernel about a tool call, not about the card it may leave.

        The generic ``tool.rpc`` check names only the argument names, so its decision
        never stands for the task queued next: it is not handed over, and intake asks
        the kernel again about the exact task.
        """
        decision = self.kernel_gate(action)
        consume = getattr(self._mediation_kernel, "consume", None)
        if callable(consume):
            consume(action)
        return decision

    def kernel_dispatch_current(self, action, capability=None, *, approval_check=None):
        """Recheck live kernel floors without consuming the intake decision."""
        from ..kernel import Decision, Verdict

        kernel = getattr(self._mediation_kernel, "revalidate", None)
        if not callable(kernel):
            return Decision(Verdict.DENY, reason="kernel revalidation unavailable")
        try:
            if approval_check is None:
                decision = kernel(action, capability=capability)
            else:
                decision = kernel(action, capability=capability,
                                  approval_check=approval_check)
            return decision if isinstance(decision, Decision) else Decision(
                Verdict.DENY, reason="kernel revalidation unavailable")
        except Exception:
            return Decision(Verdict.DENY, reason="kernel revalidation unavailable")

    def execution_allowed(self, task: Task) -> bool:
        """Guard a TaskExecutor call with the worker's private validated-claim context."""

        if task.unopened():
            return False                       # H495: these are not the arguments that were approved
        try:
            persisted = self.queue.get(getattr(task, 'id', 0))
            marker = getattr(self.queue, 'consent_task_marker', None)
            consent = any(
                value is not None and (
                    value.decided_by == 'consent'
                    or str(value.decision or '').startswith(('consent-', 'auto-consent-'))
                ) for value in (task, persisted)
            ) or (callable(marker) and marker(task.id))
            if consent:
                from .consent_execution import consent_current

                fingerprint = TaskQueue.execution_fingerprint(task)
                if (persisted is None or persisted.status != TaskStatus.RUNNING.value
                        or fingerprint is None
                        or fingerprint != TaskQueue.execution_fingerprint(persisted)
                        or not consent_current(task.id)):
                    return False
        except Exception:
            return False

        if self.queue.mediation_mode == "off":
            try:
                persisted = self.queue.get(getattr(task, "id", 0))
            except Exception:
                return False
            owner_once = (
                task.decided_by == "owner_once" or task.decision == "owner-once"
                or (persisted is not None and (
                    persisted.decided_by == "owner_once" or persisted.decision == "owner-once"
                ))
            )
            if owner_once:
                fingerprint = TaskQueue.execution_fingerprint(task)
                return bool(
                    persisted is not None
                    and persisted.status == TaskStatus.RUNNING.value
                    and fingerprint is not None
                    and fingerprint == TaskQueue.execution_fingerprint(persisted)
                    and owner_once_current(task.id)
                )
            return True
        persisted, mediated = self.queue.execution_snapshot(
            getattr(task, "id", 0), presented_kind=getattr(task, "kind", "")
        )
        persisted_fingerprint = (
            TaskQueue.execution_fingerprint(persisted) if persisted is not None else None
        )
        presented_fingerprint = TaskQueue.execution_fingerprint(task)
        if (
            persisted is None
            or not persisted_fingerprint
            or persisted_fingerprint != presented_fingerprint
        ):
            return False
        if ((persisted.decided_by == "owner_once" or persisted.decision == "owner-once")
                and (not mediated or not owner_once_current(task.id))):
            return False
        if not mediated:
            return True
        if self.queue.mediation_mode != "enforce":
            return False
        permit = self._execution_context.get()
        return isinstance(permit, _ExecutionPermit) and permit.consume(
            task, validate=self.queue.validate_mediated_execution
        )

    def _kernel_action(self, agent: str, kind: str, title: str, payload: dict, origin: str):
        from ..kernel import Action

        return Action(
            kind=kind,
            agent=agent,
            title=title,
            payload=payload,
            scope="global",
            origin=origin,
        )

    def _kernel_decision(self, action):
        from ..kernel import Decision, Verdict, kernel_enabled

        if not kernel_enabled() or not callable(self._mediation_kernel):
            return None
        try:
            consume = getattr(self._mediation_kernel, "consume", None)
            decision = consume(action) if callable(consume) else None
            if decision is None:
                decision = self._mediation_kernel(action)
                decision = consume(action) if callable(consume) else decision
            return self._validated_kernel_decision(decision, Decision, Verdict)
        except Exception:
            logger.warning("Action Kernel mediation failed closed", exc_info=True)
            return None

    @staticmethod
    def _validated_kernel_decision(decision, decision_type=None, verdict_type=None):
        if decision_type is None or verdict_type is None:
            from ..kernel import Decision as decision_type
            from ..kernel import Verdict as verdict_type

        if not isinstance(decision, decision_type) or decision.verdict not in {
            verdict_type.DENY,
            verdict_type.QUEUE,
            verdict_type.GRANT,
        }:
            return None
        if decision.verdict is not verdict_type.DENY and (
            isinstance(decision.tier, bool)
            or not isinstance(decision.tier, int)
            or not 0 <= decision.tier <= int(RiskTier.IRREVERSIBLE_OR_MONEY)
        ):
            return None
        return decision

    def _action_and_decision_for_enqueue(
        self, *, agent: str, kind: str, title: str, payload: dict, origin: str,
        asked_title: str | None = None,
    ):
        """The finalized action and its kernel decision. *asked_title* is the title a broker
        put to the kernel before :meth:`_delegated_title` added who asked: its decision is
        taken under that title and bound to the finalized one."""
        from ..kernel import kernel_enabled
        from ..kernel.binding import MediationDecisionMismatch

        kernel = self._mediation_kernel
        consume = getattr(kernel, "take_intake_evidence", None)
        asked_title = title if asked_title is None else asked_title
        try:
            if not kernel_enabled():
                if callable(consume):
                    consume(agent=agent, kind=kind, title=asked_title, payload=payload, origin=origin)
                action = self._kernel_action(agent, kind, title, payload, origin)
                return action, None
            if callable(consume):
                pending = consume(
                    agent=agent,
                    kind=kind,
                    title=asked_title,
                    payload=payload,
                    origin=origin,
                )
                if pending is not None:
                    action, decision = pending
                    if title != asked_title:
                        action = replace(action, title=title)
                    return action, self._validated_kernel_decision(decision)
        except MediationDecisionMismatch as exc:
            self.queue.record_mediation_refusal(kind)
            raise TaskQueueError("pending kernel decision does not match finalized task") from exc
        action = self._kernel_action(agent, kind, title, payload, origin)
        try:
            if not callable(kernel):
                return action, None
            decision = kernel(action)
            if callable(consume):
                pending = consume(
                    agent=agent, kind=kind, title=title, payload=payload, origin=origin
                )
                if pending is not None:
                    taken_action, taken_decision = pending
                    return taken_action, self._validated_kernel_decision(taken_decision)
            return action, self._validated_kernel_decision(decision)
        except MediationDecisionMismatch as exc:
            self.queue.record_mediation_refusal(kind)
            raise TaskQueueError("pending kernel decision does not match finalized task") from exc
        except Exception:
            logger.warning("Action Kernel mediation failed closed", exc_info=True)
            from ..kernel import Decision, Verdict

            return action, Decision(Verdict.DENY, reason="the kernel could not decide")

    @staticmethod
    def _apply_kernel_floor(kernel_decision, tier: int, effective: str) -> tuple[int, str]:
        if kernel_decision is None:
            return tier, effective
        from ..kernel import Verdict

        tier = max(tier, int(kernel_decision.tier or 0))
        if kernel_decision.verdict is Verdict.QUEUE:
            effective = ASK
        return tier, effective

    @staticmethod
    def _refuse_denied(kernel_decision) -> None:
        """Raise the kernel's denial of this request, before anything is stored."""
        if kernel_decision is None:
            return
        from ..kernel import Verdict

        if kernel_decision.verdict is Verdict.DENY:
            raise KernelRefused(kernel_decision.reason)

    def _classified_mediated_enqueue(
        self,
        *,
        action,
        decision,
        payload: dict,
        risk_tier: int,
        autonomy_level: str,
        attention_mode: str,
        approval_deadline_at: str | None = None,
    ) -> int:
        from ..kernel import Verdict

        if decision is None:
            self.queue.record_mediation_refusal(action.kind)
            raise TaskQueueError("classified task mediation authority is unavailable")
        if decision.verdict is Verdict.DENY:
            self.queue.record_mediation_refusal(action.kind)
            raise KernelRefused(decision.reason)
        try:
            # The queue signs exactly these fields; a task over its bounds is named as such.
            canonical_digest(self.queue._task_binding(
                agent=action.agent, kind=action.kind, title=action.title, origin=action.origin,
                scope=action.scope, payload=payload, effective_tier=risk_tier,
                policy_revision=self.queue.mediation_policy_revision, enqueue_revision=1,
            ))
        except ValueError as exc:
            self.queue.record_mediation_refusal(action.kind)
            raise TaskNotSignable(CANNOT_BE_SIGNED) from exc
        now_ms = self._mediation_clock_ms()
        enqueue_id = str(uuid.uuid4())
        expectation = ReceiptExpectation(
            enqueue_id=enqueue_id,
            agent=action.agent,
            kind=action.kind,
            title=action.title,
            origin=action.origin,
            scope=action.scope,
            payload=payload,
            effective_tier=risk_tier,
            policy_revision=self.queue.mediation_policy_revision,
            enqueue_revision=1,
        )
        receipt = issue_receipt(
            self._mediation_signer,
            receipt_id=str(uuid.uuid4()),
            expectation=expectation,
            verdict=decision.verdict.value,
            tier=int(decision.tier),
            reason=str(decision.reason or ""),
            issued_at_ms=now_ms,
            expires_at_ms=now_ms + self._mediation_receipt_ttl_ms,
        )
        if receipt is None:
            self.queue.record_mediation_refusal(action.kind)
            raise TaskQueueError("classified task mediation receipt is unavailable")
        return self.queue.enqueue_mediated(
            action.agent,
            action.kind,
            action.title,
            payload,
            receipt=receipt,
            approval_deadline_at=approval_deadline_at,
            scope=action.scope,
            autonomy_level=autonomy_level,
            origin=action.origin,
            attention_mode=attention_mode,
        )

    def _seal_kernel_answer(self, task_id: int, action, decision, payload: dict, task_tier: int):
        """The kernel's yes about these exact bytes, signed; None when it cannot be signed."""
        from ..kernel import Verdict

        if decision.verdict not in {Verdict.GRANT, Verdict.QUEUE}:
            return None
        return issue_intake_evidence(
            self._mediation_signer,
            intake_id=str(uuid.uuid4()),
            agent=action.agent,
            kind=action.kind,
            title=action.title,
            origin=action.origin,
            payload=payload,
            verdict=decision.verdict.value,
            tier=int(decision.tier),
            task_tier=task_tier,
            issued_at_ms=self._mediation_clock_ms(),
            task_id=task_id,
        )

    def _kernel_answers_for(self, kind: str) -> bool:
        """Whether the kernel's answer about a task of *kind* is kept as QA4 evidence. A task with
        a signed mediation receipt has that instead."""
        from ..kernel import kernel_enabled

        return (kernel_enabled() and callable(self._mediation_kernel)
                and (self.queue.mediation_mode == "off" or self.queue.classify_mediation(kind) is False))

    @contextmanager
    def _about_the_request_alone(self, task: Task):
        """Neither the door nor the plan mode of the turn the owner answers from says anything about
        a waiting request, and the loop breaker counted it when it was made."""
        from ..kernel.budget import already_counted
        from ..kernel.unattended import check_only, through_door
        from ..llm.request_context import session_scope
        from .mode import room_scope

        with (session_scope(None), through_door(""), check_only(), already_counted(),
              room_scope(self._room_of(task))):
            yield

    def _ask_kernel_again(self, task: Task, *, payload: dict | None = None, tier: int | None = None):
        """``(decision, sealed answer)`` of the kernel about this waiting or approved request as it
        would run. The answer signs what was asked, so a row that changes meanwhile does not match it."""
        from ..kernel import Decision, Verdict

        payload = task.payload if payload is None else payload
        action = self._kernel_action(task.agent, task.kind, task.title, payload, task.origin)
        kernel = self._mediation_kernel
        try:
            with self._about_the_request_alone(task):
                decision = self._validated_kernel_decision(kernel(action))
            consume = getattr(kernel, "consume", None)
            if callable(consume):
                consume(action)                       # an answer about this row is for no later intake
        except Exception:
            logger.warning("Action Kernel could not be asked again", exc_info=True)
            decision = None
        if decision is None:
            decision = Decision(Verdict.DENY, reason="the kernel could not decide")
        return decision, self._seal_kernel_answer(
            task.id, action, decision, payload, task.risk_tier if tier is None else tier)

    def _kernel_answer_at_decision(self, task: Task, *, payload: dict | None = None, tier: int | None = None):
        """``(decision, sealed answer)`` for the owner's yes or edit, or ``(None, None)`` when the
        answer the request already has stands. Raises when the kernel denies one that has none, or
        none that is less than a day old: a yes does not run what it denied."""
        from ..kernel import Verdict

        if (not self._kernel_answers_for(task.kind)
                or task.status not in {"proposed", "blocked", "deferred"}):
            return None, None
        state = self.queue.kernel_answer_state(task, self._mediation_signer, now_ms=self._mediation_clock_ms())
        if state == "broken":
            # Changed outside a decision. No new answer covers that up: it counts when it runs.
            logger.warning("task #%s is not what the Action Kernel answered; it is not asked again", task.id)
            return None, None
        if payload is None and state != "none":
            if self._halted() or self._halted(task.agent):
                return None, None  # held by the emergency stop: an answer too old by then is renewed at the start
            if state == "fresh":
                # A stop that came after the kernel's answer holds new requests, not this one.
                with self._about_the_request_alone(task):
                    now = self.kernel_dispatch_current(self._kernel_action(
                        task.agent, task.kind, task.title, task.payload, task.origin))
                if now.verdict is Verdict.DENY:
                    return None, None
        decision, sealed = self._ask_kernel_again(task, payload=payload, tier=tier)
        if decision.verdict is Verdict.DENY:
            raise KernelRefusedDecision(decision.reason)
        return decision, sealed

    def _refused_at_start(self, task: Task) -> str | None:
        """Put a request the kernel answered more than a day ago to it again, before it runs.
        Returns why the kernel denies it, else None."""
        from ..kernel import Verdict

        # An owner-once reply is the owner's yes and starts the task at once, so this is where it is asked.
        unanswered = {"stale", "none"} if task.decided_by == "owner_once" else {"stale"}
        if (not self._kernel_answers_for(task.kind)
                or self.queue.kernel_answer_state(
                    task, self._mediation_signer, now_ms=self._mediation_clock_ms()) not in unanswered):
            return None
        decision, sealed = self._ask_kernel_again(task)
        if decision.verdict is Verdict.DENY:
            return KernelRefused.told(decision.reason, "It was not run. Make the request again.")
        if decision.verdict is Verdict.QUEUE and task.decided_by == "policy":
            return None            # it wants a person now, and only the policy approved: that counts
        if sealed is not None:
            self.queue.record_kernel_answer(task.id, sealed)
        return None

    def _persist_intake_evidence(
        self, task_id: int, action, decision, payload: dict, task_tier: int
    ) -> None:
        if action is None or decision is None:
            return
        try:
            evidence = self._seal_kernel_answer(task_id, action, decision, payload, task_tier)
            if evidence is not None and self.queue.attach_kernel_intake_evidence(task_id, evidence):
                return
        except Exception:
            logger.warning("could not seal QA4 intake evidence", exc_info=True)
            return
        logger.warning("could not persist QA4 intake evidence")

    def _halted(self, scope: Optional[str] = None) -> bool:
        if self._kill_switch is None:
            try:
                from ..security.capability import KillSwitch

                self._kill_switch = KillSwitch()
            except Exception:
                return False
        try:
            if scope is None:
                return bool(self._kill_switch.is_halted())
            return bool(self._kill_switch.is_halted(scope))
        except Exception:
            return False

    def _reap_stuck(self) -> int:
        """Fail tasks stranded in RUNNING by a crash, past the TTL (Q6)."""
        ttl = float(getattr(self, "running_ttl_seconds", 0.0) or 0.0)
        if ttl <= 0:
            return 0
        from ..channel_reply import left_for_the_hub_to_settle

        try:
            reaped = self.queue.reap_stuck_running(ttl, now=self._clock(), leave=left_for_the_hub_to_settle)
        except Exception:
            logger.warning("stuck-running reaper failed", exc_info=True)
            return 0
        for task in reaped:
            self._audit(
                "autonomy.reaped", task, f"stuck in running > {int(ttl)}s — failed by the reaper"
            )
        return len(reaped)

    # O26-P0.7 (F3): the governed intake brokers use as their enqueue sink.
    # Before this, social/writeback/call/node/tool-rpc proposals went straight
    # to TaskQueue.enqueue as status='proposed' — bypassing the risk policy
    # (AUTO/ASK/OFF dial + money caps) AND invisible to the decision inbox
    # (pending_decisions filtered status='blocked' only).
    _LEVEL_RANK = {ACT: 0, NOTIFY: 1, ASK: 2}

    def _effective_origin(self, origin: str | None) -> str:
        from ..kernel.unattended import unattended_door

        explicit = str(origin or "generated")
        try:
            active = current_action_origin()
        except Exception:
            active = explicit
        if taint.is_untrusted_source(active):
            return active
        if taint.is_untrusted_source(explicit):
            return explicit
        # H676: a proposal made while a scheduler door's origin is bound cannot relabel
        # itself as the hub's own; an explicit door label is kept as it is.
        if unattended_door(explicit) is None and unattended_door(active) is not None:
            return active
        return explicit or "generated"

    def _unattended_intake(self, origin: str, *, claimed: object = None, agent: str, kind: str):
        """H676 — the door this request comes through (``kernel/unattended.py``) with the
        owner's choice for it, or ``None``.

        Every label the request carries is read: *origin*, the one it is filed under; the
        label its caller passed (*claimed*); and the origin bound on the context. Then the
        door bound on the turn. A bound or passed untrusted origin (``inbound``) can take the
        filing's place for taint marking, but it never hides a label that names no door: a
        ``deny`` in any of them is refused here, before anything is persisted, with an audit
        row. The caller forces every held door to ``ask``, so the policy alone never approves
        it; the owner's own work is refused only once it is known to need an answer
        (:meth:`_refuse_unanswerable`).
        """
        from ..kernel.unattended import (
            DENY,
            FULL,
            MAX_WAITING,
            QUEUE,
            TURN_DOORS,
            bound_door,
            unattended_door,
            with_policy,
        )

        try:
            bound = current_action_origin()
        except Exception:
            bound = None
        doors = [(label, with_policy(door, self.unattended_policy)) for label, door in (
            *((label, unattended_door(label)) for label in (origin, claimed, bound)),
            (bound, bound_door())) if door is not None]
        for label, door in doors:
            if door.disposition != QUEUE and not door.own_work:
                self._refuse_unattended(door, label, origin, agent=agent, kind=kind)
        for label, door in doors:
            if door.name in TURN_DOORS and not door.own_work and self._waiting_from(door.name) >= MAX_WAITING:
                self._refuse_unattended(replace(door, disposition=DENY, why=FULL), label, origin,
                                        agent=agent, kind=kind)
        return next((door for _label, door in doors if not door.own_work), doors[0][1] if doors else None)

    def _waiting_from(self, door: str) -> int:
        waiting = getattr(self.queue, "waiting_from_door", None)
        return waiting(door) if callable(waiting) else 0

    def _refuse_unanswerable(self, door, effective: str, origin: str, *, agent: str, kind: str) -> None:
        """H676: refuse what would wait for an answer (*effective* is ``ask``) at a door the
        owner set to ``deny``. Before anything is persisted."""
        from ..kernel.unattended import QUEUE

        if effective == ASK and door is not None and door.disposition != QUEUE:
            self._refuse_unattended(door, origin, origin, agent=agent, kind=kind)

    def refuse_at_closed_door(self, agent: str, kind: str) -> None:
        """H676: raise the refusal a request of *kind* would get at the door the current turn
        came through, when the owner set that door to ``deny``; else nothing. For a caller that
        would otherwise do work first, or hear only that the kernel refused."""
        from ..kernel.unattended import bound_door, with_policy

        origin = current_action_origin()
        self._refuse_unanswerable(with_policy(bound_door(), self.unattended_policy), ASK, origin,
                                  agent=agent, kind=kind)

    def _refuse_unattended(self, door, label, origin: str, *, agent: str, kind: str) -> None:
        if self.audit:
            try:
                self.audit.log("autonomy.unattended.refused", {
                    "agent": agent, "kind": kind, "origin": label, "effective_origin": origin,
                    "door": door.name, "detail": door.reason,
                })
            except Exception:
                logger.warning("Autonomy audit log failed for an unattended refusal", exc_info=True)
        raise UnattendedRefused.at(door.reason)

    def _mark_payload_for_origin(self, payload: dict | None, origin: str) -> tuple[dict, bool]:
        # This legacy caller-controlled marker has no authority and must never
        # enter a signed QA4 payload digest or a persisted task payload.
        clean_payload = dict(payload or {})
        clean_payload.pop("kernel_mediation", None)
        marked = taint.mark_if_untrusted(clean_payload, origin)
        return marked, taint.is_tainted(marked)

    def _has_valid_b7_receipt(self, task: Task) -> bool:
        """Exempt only a receipt the B7 execution boundary reauthenticates."""

        fingerprint = TaskQueue.execution_fingerprint(task)
        try:
            return bool(fingerprint) and self.queue.validate_mediated_execution(task, fingerprint)
        except MediationStateUnavailable:
            # Not exempt (round 6, item 2): an unreadable store proves no receipt, and
            # this observation never changes the task's execution.
            return False

    def _observe_qa4_intake(self, task: Task) -> None:
        """Record missing QA4 evidence, while leaving task execution unchanged."""

        if self._has_valid_b7_receipt(task):
            return
        if self.queue.validate_kernel_intake_evidence(
            task, self._mediation_signer, now_ms=self._mediation_clock_ms()
        ):
            return
        try:
            from ..kernel.metrics import KERNEL_METRICS

            KERNEL_METRICS.record_ungoverned(task.kind)
        except Exception:
            logger.warning("QA4 intake observation failed", exc_info=True)

    def _policy_action(
        self,
        agent: str,
        kind: str,
        payload: dict | None,
        origin: str,
    ) -> dict:
        """Build a policy view with server-owned identity fields authoritative."""
        action = dict(payload or {})
        action.pop("risk_tier", None)
        action["agent"] = agent
        action["kind"] = kind
        action["origin"] = origin
        return action

    @staticmethod
    def _normalize_trusted_tier(tier_floor: int | RiskTier | None) -> tuple[int | None, bool]:
        """Normalize a server-owned tier floor; invalid values fail closed."""
        if tier_floor is None:
            return None, False
        if isinstance(tier_floor, bool):
            return int(RiskTier.IRREVERSIBLE_OR_MONEY), True
        if isinstance(tier_floor, RiskTier):
            return int(tier_floor), False
        if isinstance(tier_floor, int) and 0 <= tier_floor <= int(RiskTier.IRREVERSIBLE_OR_MONEY):
            return tier_floor, False
        return int(RiskTier.IRREVERSIBLE_OR_MONEY), True

    def _policy_accepts_tier_floor(self) -> bool:
        """Detect legacy policy doubles without swallowing policy failures."""
        try:
            parameters = inspect.signature(self.policy.decide).parameters.values()
        except (TypeError, ValueError):
            return False
        return any(
            parameter.kind is inspect.Parameter.VAR_KEYWORD or parameter.name == "tier_floor"
            for parameter in parameters
        )

    def _policy_decision(
        self,
        action: dict,
        tier_floor: int | RiskTier | None,
    ) -> tuple[object, int, bool]:
        """Call new and legacy policy interfaces without weakening a tier floor."""
        trusted_tier, invalid_tier = self._normalize_trusted_tier(tier_floor)
        if self._policy_accepts_tier_floor():
            decision = self.policy.decide(action, tier_floor=tier_floor)
        else:
            decision = self.policy.decide(action)

        try:
            decided_tier = int(decision.tier)
        except (AttributeError, TypeError, ValueError):
            return decision, int(RiskTier.IRREVERSIBLE_OR_MONEY), True
        if not 0 <= decided_tier <= int(RiskTier.IRREVERSIBLE_OR_MONEY):
            return decision, int(RiskTier.IRREVERSIBLE_OR_MONEY), True

        effective_tier = max(decided_tier, trusted_tier or 0)
        must_ask = invalid_tier or (trusted_tier is not None and decided_tier < trusted_tier)
        return decision, effective_tier, must_ask

    @staticmethod
    def _delegated_title(title: str) -> tuple[str, Optional[dict]]:
        """H400 review (M2): a task a sub-agent asked for says so in its title — the line
        the HUD card and ``nerva approvals list`` show — and the delegation is recorded
        with the card's ask context. Nothing else changes: not the kind, not the payload
        (exact payload shapes gate smart approval), not the policy decision."""
        try:
            from ..subagents import current_delegation, delegated_title

            delegated = current_delegation()
        except Exception:  # noqa: BLE001 — provenance never blocks an intake
            return title, None
        return (delegated_title(title), delegated) if delegated else (title, None)   # the action first

    @staticmethod
    def _door_title(title: str, door) -> str:
        from ..kernel.unattended import door_title

        return door_title(title, door)

    def _record_ask_context(self, task: Task, decision=None, *, recalled: bool = False,
                            delegated: Optional[dict] = None, door=None) -> None:
        """H484 — remember, for the approval card, the mode this task was held under and
        whether the mode itself (not its risk tier or a floor) is why it asks."""
        try:
            from .policy import MODE_REASON

            in_force = getattr(self.policy, "in_force", None)
            record = getattr(self.queue, "record_ask_context", None)
            if not callable(in_force) or not callable(record):
                return
            found = in_force(task.agent, room=self._room_of(task))
            mode, source, overall = found.mode, found.source, found.overall
            by_mode = recalled or (
                decision is not None and decision.outcome == ASK
                and str(getattr(decision, "reason", "")).startswith(MODE_REASON))
            context = {"mode": mode, "source": source, "global": overall, "by_mode": by_mode,
                       "recalled": recalled}
            if door is not None:
                context["door"] = door.name
            if delegated:
                context["delegated"] = delegated
            elif recalled:
                kept = getattr(self.queue, "ask_context", None)
                earlier = kept(task.id) if callable(kept) else None
                if isinstance(earlier, dict) and earlier.get("door"):
                    context["door"] = earlier["door"]
                if isinstance(earlier, dict) and isinstance(earlier.get("delegated"), dict):
                    context["delegated"] = earlier["delegated"]   # a recall keeps who asked
            record(task.id, context)
        except Exception:
            logger.warning("ask context unavailable for task %s", getattr(task, "id", "?"), exc_info=True)

    @staticmethod
    def _human_approved(task: Task) -> bool:
        """H484 — whether a person approved *task*: a decider that is not a machine
        (``MACHINE_DECIDERS``; an empty or unknown one counts as a machine) whose decision
        is an approval, or one the queue recorded a human decision for."""
        decider = str(task.decided_by or "").strip().lower()
        if decider in MACHINE_DECIDERS:
            return False
        return task.decision in HUMAN_APPROVALS or bool(task.human_decision)

    def _room_of(self, task: Task) -> str | None:
        """H484 — the room *task* was asked in; None for a queue double without rooms."""
        lookup = getattr(self.queue, "task_room", None)
        return lookup(task.id) if callable(lookup) else None

    def _recalled_by_mode(self, task: Task) -> bool:
        """H484 — True when *task* must not run now: no person approved it, and the approval
        mode that applies to its agent (in the room it was asked in) is ``off`` — whoever
        else approved it, the policy, the smart reviewer, a standing consent or a decider
        this code does not know — or a policy above the owner's dial (the administrator's,
        the hub's or the room's floor) asks for what the risk policy alone let through. The
        task returns to the decision inbox, whatever its attention mode; if the store will
        not take that transition it stays approved and does not run while that holds, nor
        while the mode cannot be read."""
        in_force = getattr(self.policy, "in_force", None)
        try:
            if callable(in_force):
                found = in_force(task.agent, room=self._room_of(task))
                mode, floor = found.mode, found.floor
            else:
                effective = getattr(self.policy, "effective_mode", None)
                mode, floor = (effective(task.agent) if callable(effective) else "auto"), "auto"
        except Exception:
            logger.warning("approval mode: task %s is held, its mode could not be read", task.id, exc_info=True)
            return True
        by_floor = (floor != "auto" and task.decided_by == "policy"
                    and int(task.risk_tier) != int(RiskTier.READ_ONLY))
        if self._human_approved(task):
            return False
        if callable(in_force) and found.source == "unreadable":
            return True                         # held as it is until the mode can be read
        if mode != "off" and not by_floor:
            return False
        try:
            blocked = self.queue.transition(
                task.id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval",
                expected_status=TaskStatus.APPROVED,
            )
        except Exception as exc:  # noqa: BLE001 — whatever refused it, the task does not run
            if task.id not in self._recall_refused:
                self._recall_refused.add(task.id)
                logger.warning("approval mode %s: task %s is held, not run (%s: it could not be "
                               "returned to the inbox)", mode, task.id, type(exc).__name__)
            return True
        self._recall_refused.discard(task.id)
        self._record_ask_context(blocked, recalled=True)
        if mode == "off":
            self._audit("autonomy.recalled_by_off", blocked, "approval mode off — returned to the owner")
        else:
            self._audit("autonomy.recalled_by_floor", blocked,
                        f"a policy asks for {floor} since it was approved — returned to the owner")
        self._tell_waiting(blocked)
        if blocked.attention_mode == "interrupt":
            self._schedule_push(blocked)
        return True

    def _allowed_by_chat_edits(self, task: Task) -> bool:
        """H066 — approve *task* when the owner's timed permission for file edits in this
        chat covers it (``chat_edits.py``). Any doubt or failure leaves it waiting."""
        if self.chat_edits is None or self._halted() or self._halted(task.agent):
            return False
        try:
            if self.chat_edits.allow(task) is not True:
                return False
            approved = self.queue.transition(
                task.id, TaskStatus.APPROVED, decided_by="session_grant", decision="session-grant",
                expected_status=TaskStatus.BLOCKED,
            )
        except Exception:
            logger.warning("the file-edit permission could not be used; the edit asks", exc_info=True)
            return False
        self._audit("autonomy.chat_edits.allowed", approved, "the owner's timed permission for this chat")
        return True

    def _allowed_by_command_rule(self, task: Task) -> bool:
        """H482 — approve *task* when a command rule of the owner's covers it
        (``command_rules.py``). Any doubt or failure leaves it waiting."""
        if self.command_rules is None or self._halted() or self._halted(task.agent):
            return False
        try:
            rule = self.command_rules.allow(task)
            if rule is None:
                return False
            approved = self.queue.transition(
                task.id, TaskStatus.APPROVED, decided_by="command_rule", decision="command-rule",
                expected_status=TaskStatus.BLOCKED,
            )
        except Exception:
            logger.warning("a command rule could not be used; the command asks", exc_info=True)
            return False
        self._audit("autonomy.command_rule.allowed", approved, f"the owner's command rule {rule}")
        return True

    def _recalled_from_command_rule(self, task: Task) -> bool:
        """H482 — True when *task* was let through by a command rule that no longer covers
        it. The command goes back to the owner's inbox and does not run."""
        if task.decided_by != "command_rule" and task.decision != "command-rule":
            return False
        if self.command_rules is not None and self.command_rules.still_allowed(task):
            return False
        try:
            blocked = self.queue.transition(
                task.id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval",
                expected_status=TaskStatus.APPROVED,
            )
        except Exception as exc:  # noqa: BLE001 — whatever refused it, the command does not run
            logger.warning("task %s is held: its command rule ended (%s)", task.id, type(exc).__name__)
            return True
        self._audit("autonomy.command_rule.recalled", blocked,
                    "the command rule no longer covers it — returned to the owner")
        self._tell_waiting(blocked)
        if blocked.attention_mode == "interrupt":
            self._schedule_push(blocked)
        return True

    def _recalled_from_chat_edits(self, task: Task) -> bool:
        """H066 — True when *task* was let through by the timed permission and that no longer
        holds: it ended, was revoked, or the file, the chat or the mode changed since. The
        edit goes back to the owner's inbox and does not run."""
        if task.decided_by != "session_grant" and task.decision != "session-grant":
            return False
        if self.chat_edits is not None and self.chat_edits.still_allowed(task):
            return False
        try:
            blocked = self.queue.transition(
                task.id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval",
                expected_status=TaskStatus.APPROVED,
            )
        except Exception as exc:  # noqa: BLE001 — whatever refused it, the edit does not run
            logger.warning("task %s is held: its permission ended (%s)", task.id, type(exc).__name__)
            return True
        self._audit("autonomy.chat_edits.recalled", blocked,
                    "the timed permission ended before the edit ran — returned to the owner")
        self._tell_waiting(blocked)
        if blocked.attention_mode == "interrupt":
            self._schedule_push(blocked)
        return True

    def _recalled_from_guardian(self, task: Task) -> bool:
        """H485 — True when the guardian approved *task* and that approval no longer holds:
        the owner switched it off, changed its rules, its model or the approval mode, or the
        file changed since. The request goes back to the owner's inbox and does not run."""
        if task.decided_by != "smart_approval" and task.decision != "smart-approve":
            return False
        if self.smart_terminal_approved(task.id):
            return False
        try:
            blocked = self.queue.transition(
                task.id, TaskStatus.BLOCKED, decided_by="policy", decision="needs-approval",
                expected_status=TaskStatus.APPROVED,
            )
        except Exception as exc:  # noqa: BLE001 — whatever refused it, the request does not run
            logger.warning("task %s is held: the guardian's approval ended (%s)", task.id, type(exc).__name__)
            return True
        self._audit("autonomy.smart_approve.recalled", blocked,
                    "the guardian's approval no longer holds — returned to the owner")
        self._tell_waiting(blocked)
        if blocked.attention_mode == "interrupt":
            self._schedule_push(blocked)
        return True

    def _receipt_refused(self, task: Task, result) -> dict | None:
        """H484 — the failure record for an approved task whose handler ran nothing because
        the kernel queued its action instead of honouring the approval (it honours an
        approval receipt only while the approval mode is ``auto``). Such a task is not
        done: it failed, and its result says why and what to do. H672 — so does a tool call
        whose permission was taken away since it was asked for. None otherwise."""
        if _permission_gone(result):
            return {**result, "error": str(result.get("detail") or "")}
        if not (isinstance(result, dict) and result.get("status") == "failed"
                and result.get("reason") == "kernel_queued"):
            return None
        effective = getattr(self.policy, "effective_mode", None)
        try:
            mode = effective(task.agent) if callable(effective) else None
        except Exception:
            mode = None
        if mode not in ("ask", "off"):
            return None
        return {**result, "error": (
            f"not run: the approval mode is {mode}, and an approval of this kind of action takes "
            "effect only in auto. Set the approval mode to auto and propose it again.")}

    def _strictest_level(self, requested: str, decided: str) -> str:
        rank = self._LEVEL_RANK
        return requested if rank.get(requested, 2) >= rank.get(decided, 2) else decided

    def _force_ask_for_taint(self, level: str, tainted: bool) -> str:
        return ASK if tainted and level in (ACT, NOTIFY) else level

    def _capability_outcome_stats(self, kind: str) -> dict | None:
        """Resolve a non-spoofable policy confidence input from the durable ledger."""
        try:
            from agents.core.capability_manifests import manifest_for_action

            manifest = manifest_for_action(str(kind or ""))
            stats = getattr(self.queue, "capability_outcome_stats", None)
            if manifest is not None and callable(stats):
                return stats(manifest.id)
        except Exception:
            logger.warning("capability outcome lookup failed closed", exc_info=True)
        return None

    def govern_enqueue(
        self,
        agent: str,
        kind: str,
        title: str,
        payload: dict = None,
        risk_tier: int = 2,
        autonomy_level: str = ASK,
        origin: str = "generated",
        attention_mode: str = "interrupt",
    ) -> int:
        """Sync governed intake (drop-in for ``TaskQueue.enqueue``).

        Runs ``policy.decide`` and applies the STRICTER of the caller's
        requested level and the policy outcome (a broker's always-ask can
        never be weakened; a kernel-granted ``act`` can still be tightened
        by the policy's money caps). ``ask`` tasks land BLOCKED so they enter
        the decision inbox; the Telegram push is best-effort (scheduled when
        an event loop is running, else the card waits in the inbox).
        """
        claimed, origin = origin, self._effective_origin(origin)
        unattended = self._unattended_intake(origin, claimed=claimed, agent=agent, kind=kind)
        asked_title = title
        title, delegated = self._delegated_title(title)
        title = self._door_title(title, unattended)
        proposed_payload = payload or {}
        payload, tainted = self._mark_payload_for_origin(proposed_payload, origin)
        classification = self.queue.classify_mediation(kind)
        mediated = self.queue.mediation_mode in {"enforce", "hold"} and classification is not False
        action = kernel_decision = None
        if mediated and (self.queue.mediation_mode != "enforce" or classification is not True):
            return self.queue.enqueue(
                agent=agent,
                kind=kind,
                title=title,
                payload=proposed_payload,
                risk_tier=risk_tier,
                autonomy_level=autonomy_level,
                origin=origin,
                attention_mode=attention_mode,
            )
        if mediated or self._mediation_kernel is not None:
            action, kernel_decision = self._action_and_decision_for_enqueue(
                agent=agent, kind=kind, title=title, payload=payload, origin=origin,
                asked_title=asked_title,
            )
        try:
            decision, tier, must_ask = self._policy_decision(
                self._policy_action(agent, kind, payload, origin),
                risk_tier,
            )
        except Exception as exc:
            if mediated:
                self.queue.record_mediation_refusal(kind)
                raise TaskQueueError("classified task policy is unavailable") from exc
            raise
        effective = self._strictest_level(autonomy_level, decision.outcome)
        held = unattended is not None and not unattended.own_work
        if must_ask or held:   # H676: never approved on the policy alone
            effective = ASK
        effective = self._force_ask_for_taint(effective, tainted)
        if mediated:
            tier, effective = self._apply_kernel_floor(kernel_decision, tier, effective)
            if _asks_a_person(kind):
                effective = ASK
        elif kernel_decision is not None:
            from ..kernel import Verdict

            if kernel_decision.verdict is Verdict.QUEUE:
                effective = ASK
        self._refuse_unanswerable(unattended, effective, origin, agent=agent, kind=kind)
        if not mediated:                # with mediation on, the signed enqueue refuses it
            self._refuse_denied(kernel_decision)
        deadline = self._ask_deadline(effective)
        if mediated:
            task_id = self._classified_mediated_enqueue(
                action=action,
                decision=kernel_decision,
                payload=payload,
                risk_tier=tier,
                autonomy_level=effective,
                attention_mode=attention_mode,
                approval_deadline_at=deadline,
            )
        else:
            task_id = self.queue.enqueue(
                agent=agent,
                kind=kind,
                title=title,
                payload=payload,
                risk_tier=tier,
                autonomy_level=effective,
                origin=origin,
                attention_mode=attention_mode,
                **({"approval_deadline_at": deadline} if deadline is not None else {}),
            )
            self._persist_intake_evidence(task_id, action, kernel_decision, payload, tier)
        if effective in (ACT, NOTIFY):
            task = self.queue.transition(
                task_id,
                TaskStatus.APPROVED,
                decided_by="policy",
                decision=f"auto-{effective}",
            )
            self._audit("autonomy.auto_approve", task, decision.reason)
            return task_id
        task = self.queue.transition(
            task_id,
            TaskStatus.BLOCKED,
            decided_by="policy",
            decision="needs-approval",
            expected_status=TaskStatus.PROPOSED,
        )
        self._record_ask_context(task, decision, delegated=delegated, door=unattended)
        if (not held and not tainted and not must_ask and not delegated
                and (self._allowed_by_chat_edits(task) or self._allowed_by_command_rule(task))):
            return task_id
        # Metadata cannot turn a successfully persisted ask into enqueue_failed.
        try:
            from .approval_grouping import current_model_producer
            context = current_model_producer()
            if context is not None and type(self.policy) is AutonomyPolicy:
                policy = {key: getattr(self.policy, key) for key in (
                    'mode', 'agent_modes', 'cap_per_action', 'daily_ceiling',
                    'earned_autonomy_enabled', 'tier_outcomes', '_spent_today',
                )}
                # Canonical signed JSON requires string keys; risk tiers are IntEnums.
                policy['tier_outcomes'] = {str(int(tier)): outcome for tier, outcome
                                           in self.policy.tier_outcomes.items()}
                policy['decision'] = decision.to_dict()
                capture_source = getattr(self.queue, '_capture_consent_source', None)
                if callable(capture_source):
                    try:
                        capture_source(task.id, policy=policy)
                    except Exception:
                        logger.warning('consent provenance unavailable; ordinary approval retained')
                self.queue.register_pending_group(task.id, context=context, policy=policy)
                if self.queue.approve_with_current_consent(task.id):
                    task = self.queue.get(task.id)
                    self._audit('autonomy.consent.reuse', task, 'current owner category consent')
                    return task.id
        except Exception:
            logger.warning('model approval grouping unavailable; independent task retained')
        self._tell_waiting(task)
        self._schedule_approval_judge(task)
        if attention_mode == "interrupt":
            self._schedule_push(task)
        return task_id

    @staticmethod
    def _tell_waiting(task: Task) -> None:
        """H408 — tell the owner's hooks, the extensions and the outbound webhooks that *task* waits in
        the decision inbox now: which one and of what kind, never what it asks for."""
        from ..extensions.events import tell

        tell("approval.waiting", task_id=task.id, kind=str(task.kind), agent_id=str(task.agent or ""),
             risk_tier=int(task.risk_tier))

    def _spawn_push(self, task: Task) -> asyncio.Task:
        """Start the decision push on the running loop. Loop thread only."""
        # Keep a reference (else the task can be GC'd mid-flight) and log any
        # failure — otherwise the push exception vanishes silently.
        t = asyncio.get_running_loop().create_task(self._maybe_push(task))
        self._bg_tasks.add(t)
        t.add_done_callback(self._bg_tasks.discard)
        t.add_done_callback(
            lambda d: (
                logger.error(
                    "decision push failed: %s", d.exception(), exc_info=d.exception()
                )
                if not d.cancelled() and d.exception()
                else None
            )
        )
        return t

    def _schedule_push(self, task: Task) -> asyncio.Task | concurrent.futures.Future | None:
        """Push an interrupt card: on this thread's running loop, else on the hub
        loop a worker-thread caller named (:func:`decision_push_loop`), scheduled
        thread-safely. With neither, the card waits in the inbox, as before.

        Answers the push's handle: the loop task, or — from a worker thread — a
        ``concurrent.futures.Future`` that is registered before this returns and
        resolves once the push has finished on the hub loop. ``None`` when nothing
        was scheduled."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            hub = _DECISION_PUSH_LOOP.get()
            if hub is None or hub.is_closed() or not hub.is_running():
                logger.debug("no running loop — decision card waits in the inbox")
                return None
            handle: concurrent.futures.Future = concurrent.futures.Future()
            with self._scheduled_pushes_lock:
                self._scheduled_pushes.add(handle)
            handle.add_done_callback(self._forget_scheduled_push)
            try:
                hub.call_soon_threadsafe(self._start_scheduled_push, task, handle)
            except RuntimeError:   # the loop closed in between
                handle.cancel()
                logger.debug("hub loop closed — decision card waits in the inbox")
                return None
            return handle
        return self._spawn_push(task)

    def _forget_scheduled_push(self, handle: concurrent.futures.Future) -> None:
        with self._scheduled_pushes_lock:
            self._scheduled_pushes.discard(handle)

    def _start_scheduled_push(self, task: Task, handle: concurrent.futures.Future) -> None:
        """On the hub loop: start a push a worker thread scheduled, and resolve its
        handle when the push has finished (the push logs its own failure)."""
        if not handle.set_running_or_notify_cancel():
            return
        try:
            push = self._spawn_push(task)
        except BaseException as exc:
            handle.set_exception(exc)
            raise
        push.add_done_callback(lambda _done: handle.set_result(None))

    async def settle_pushes(self) -> None:
        """Wait until every decision push in flight has finished: the ones started on
        this loop, and the ones a worker thread scheduled onto it — including a push
        whose start the loop has not run yet. A failed push is logged where it ran;
        this never raises for it. Call it on the loop the pushes were scheduled on."""
        while True:
            with self._scheduled_pushes_lock:
                scheduled = [h for h in self._scheduled_pushes if not h.done()]
            running = [t for t in self._bg_tasks if not t.done()]
            if not scheduled and not running:
                return
            await asyncio.gather(*(asyncio.wrap_future(h) for h in scheduled), *running,
                                 return_exceptions=True)

    # ── intake ────────────────────────────────────────────────────
    def _ask_deadline(self, effective: str, explicit: str | None = None) -> str | None:
        """H065 — when an ASK expires unanswered: what the caller asked for, else the owner's
        limit on new requests (``approval_expiry``, seconds). A limit that cannot be read is
        none: the request then waits, and still never runs without an answer."""
        if effective != ASK:
            return None
        if explicit is not None or not callable(self.approval_expiry):
            return explicit
        try:
            seconds = self.approval_expiry()
        except Exception:
            logger.warning("the approval time limit could not be read; the request has none", exc_info=True)
            return None
        if type(seconds) not in (int, float) or not seconds > 0:
            return None
        return (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="microseconds")

    async def submit(
        self,
        agent: str,
        kind: str,
        title: str,
        payload: dict = None,
        origin: str = "generated",
        attention_mode: str = "interrupt",
        risk_tier: int | None = None,
        *, grouping_context=None, approval_deadline_at: str | None = None,
    ) -> Task:
        """Propose a task, gate it through the policy, and route it."""
        claimed, origin = origin, self._effective_origin(origin)
        unattended = self._unattended_intake(origin, claimed=claimed, agent=agent, kind=kind)
        asked_title = title
        title, delegated = self._delegated_title(title)
        title = self._door_title(title, unattended)
        proposed_payload = payload or {}
        payload, tainted = self._mark_payload_for_origin(proposed_payload, origin)
        classification = self.queue.classify_mediation(kind)
        mediated = self.queue.mediation_mode in {"enforce", "hold"} and classification is not False
        action = kernel_decision = None
        if mediated and (self.queue.mediation_mode != "enforce" or classification is not True):
            self.queue.enqueue(
                agent=agent,
                kind=kind,
                title=title,
                payload=proposed_payload,
                risk_tier=risk_tier if risk_tier is not None else 3,
                autonomy_level=ASK,
                origin=origin,
                attention_mode=attention_mode,
            )
            raise TaskQueueError("classified task mediation is unavailable")
        if mediated or self._mediation_kernel is not None:
            action, kernel_decision = self._action_and_decision_for_enqueue(
                agent=agent,
                kind=kind,
                title=title,
                payload=payload,
                origin=origin,
                asked_title=asked_title,
            )
        try:
            decision, tier, must_ask = self._policy_decision(
                self._policy_action(agent, kind, payload, origin),
                risk_tier,
            )
        except Exception as exc:
            if mediated:
                self.queue.record_mediation_refusal(kind)
                raise TaskQueueError("classified task policy is unavailable") from exc
            raise
        effective = self._force_ask_for_taint(decision.outcome, tainted)
        held = unattended is not None and not unattended.own_work
        if must_ask or held:   # H676: never approved on the policy alone
            effective = ASK
        if mediated:
            tier, effective = self._apply_kernel_floor(kernel_decision, tier, effective)
            if _asks_a_person(kind):
                effective = ASK
        elif kernel_decision is not None:
            from ..kernel import Verdict

            if kernel_decision.verdict is Verdict.QUEUE:
                effective = ASK
        self._refuse_unanswerable(unattended, effective, origin, agent=agent, kind=kind)
        if not mediated:                # with mediation on, the signed enqueue refuses it
            self._refuse_denied(kernel_decision)
        deadline = self._ask_deadline(effective, approval_deadline_at)
        if mediated:
            task_id = self._classified_mediated_enqueue(
                action=action,
                decision=kernel_decision,
                payload=payload,
                risk_tier=tier,
                autonomy_level=effective,
                attention_mode=attention_mode,
                approval_deadline_at=deadline,
            )
        else:
            task_id = self.queue.enqueue(
                agent=agent,
                kind=kind,
                title=title,
                payload=payload,
                risk_tier=tier,
                autonomy_level=effective,
                origin=origin,
                attention_mode=attention_mode,
                approval_deadline_at=deadline,
            )
            self._persist_intake_evidence(task_id, action, kernel_decision, payload, tier)

        if effective in (ACT, NOTIFY):
            task = self.queue.transition(
                task_id,
                TaskStatus.APPROVED,
                decided_by="policy",
                decision=f"auto-{effective}",
            )
            self._audit("autonomy.auto_approve", task, decision.reason)
            return task

        # ASK → block, then push a decision card if budget allows.
        task = self.queue.transition(
            task_id,
            TaskStatus.BLOCKED,
            decided_by="policy",
            decision="needs-approval",
        )
        self._record_ask_context(task, decision, delegated=delegated, door=unattended)
        if grouping_context is not None and type(self.policy) is AutonomyPolicy:
            policy = {key: getattr(self.policy, key) for key in (
                'mode', 'agent_modes', 'cap_per_action', 'daily_ceiling',
                'earned_autonomy_enabled', 'tier_outcomes', '_spent_today',
            )}
            policy['decision'] = decision.to_dict()
            self.queue.register_pending_group(task.id, context=grouping_context, policy=policy)
        self._tell_waiting(task)
        self._schedule_approval_judge(task)
        if attention_mode == "interrupt":
            await self._maybe_push(task)
        return task

    async def _await_smart_notification_review(self, task: Task) -> None:
        """Hold only a card the guardian may decide for its already scheduled review.

        Completion is not authority: the caller still reads current queue state
        before dispatch. The trusted role timeout also bounds waiting for a slot.
        """
        from .smart_approvals import smart_policy
        from .task_approval_judge import TaskApprovalJudge

        adapter = self.approval_judge
        if type(adapter) is not TaskApprovalJudge:
            return
        try:
            current = self.queue.get(task.id)
            snapshot = adapter._snapshot(current) if current is not None else None
            judge = adapter._judge
            status = judge.status() if judge is not None else None
            if (snapshot is None or status is None or not status.configured
                    or smart_policy(getattr(judge, '_env', None)).guarded(snapshot) is None
                    or not judge.wants(snapshot, status)):
                return
            await adapter.wait_for_review(task.id, snapshot['snapshot_sha256'], timeout=status.timeout)
        except Exception:
            logger.warning('guardian notification wait unavailable; manual handling retained')

    def _settle_terminal_denial(self, task_id: int) -> bool:
        """Suppress generic DENY controls and settle unattended exact refusals."""
        from .task_approval_judge import TaskApprovalJudge

        adapter = self.approval_judge
        denial = (adapter.current_terminal_denial(task_id)
                  if type(adapter) is TaskApprovalJudge else None)
        if denial is None:
            return False
        snapshot, _result, current = denial
        prompts = getattr(self, '_owner_once_prompts', None)
        if prompts is None or not prompts.reply_available(task_id):
            self.queue.reject_smart_terminal_denial(
                task_id, snapshot['snapshot_sha256'],
                check=lambda: self.approval_judge is adapter and current(),
            )
        return True

    async def _maybe_push(self, task: Task, *, delivery_id: str | None = None,
                          expected_group_id: str | None = None,
                          edited_revision: str | None = None) -> bool:
        if not self.notifier:
            return False
        from .inbox import is_decision_notification_leader
        from .queue import approval_is_pending

        def pending_leader() -> Task | None:
            if expected_group_id is not None:
                current = self.queue.pending_group_leader(expected_group_id)
                valid = (current is not None and current.id == task.id
                         and current.status == TaskStatus.BLOCKED.value and not current.pushed)
            else:
                current = self.queue.get(task.id)
                valid = (current is not None and current.status == TaskStatus.BLOCKED.value
                         and (not current.pushed or edited_revision is not None)
                         and (edited_revision is None or edited_revision == current.updated_at)
                         and is_decision_notification_leader(self.queue, current))
            return current if valid and approval_is_pending(current) else None

        if pending_leader() is None:
            return False
        await self._await_smart_notification_review(task)
        if self._settle_terminal_denial(task.id):
            # A DENY never consumes a generic four-choice notification/budget.
            # A live originating invocation owns its separate once/deny prompt.
            return False
        notifier = self.notifier
        if not callable(notifier) or pending_leader() is None:
            return False
        if self.delivery_broker is None:
            logger.warning(
                "Decision push held for #%s: durable delivery broker unavailable",
                task.id,
            )
            return False
        stale_at_dispatch = False

        async def dispatch_current() -> object:
            nonlocal stale_at_dispatch
            # Waiting can span an owner edit. Send the row checked above, never
            # the intake-time payload captured before guardian review.
            if self._settle_terminal_denial(task.id):
                # A live owner invocation can keep DENY BLOCKED while this
                # broker waits; that is not a generic approval opportunity.
                stale_at_dispatch = True
                return False
            current = pending_leader()
            if current is None or self.notifier is not notifier:
                stale_at_dispatch = True
                return False
            return await notifier(current)

        result = await self.delivery_broker.dispatch(
            delivery_id or f"task-{task.id}",
            "decision_push",
            dispatch_current,
        )
        # A delivered/idempotent broker receipt can recover a crash after send;
        # a callback skipped for a settled card must never mark it pushed.
        ok = result.get("status") == "delivered" and not stale_at_dispatch and pending_leader() is not None
        if ok:
            self.queue.mark_pushed(task.id)
            self._audit("autonomy.push_decision", task, "pushed to inbox")
        elif result.get("status") == "downgraded":
            logger.info("Interrupt budget exhausted — task #%s held for daily review", task.id)
        else:
            logger.warning("Decision push failed for #%s: %s", task.id, result.get("reason"))
        return ok

    # ── execution ─────────────────────────────────────────────────
    def _current_expiry_task(self, effect):
        task = self.queue.get(effect.task_id)
        return task if (task is not None and task.status == TaskStatus.EXPIRED.value
                        and task.expired_at == effect.expired_at) else None

    def _clear_expiry_judges(self, batch) -> set[int]:
        cleared = set()
        if self.approval_judge is not None:
            for effect in batch.effects:
                try:
                    if self._current_expiry_task(effect) is not None:
                        self.approval_judge.clear_pending(effect.task_id)
                        cleared.add(effect.task_id)
                except Exception:
                    logger.warning("Expired judge pending cleanup held for #%s", effect.task_id, exc_info=True)
        return cleared

    async def _drain_approval_expiry(self, batch, *, limit=100, notify_promotions=True,
                                    already_cleared=frozenset()) -> int:
        from agents.core.env_config import env_flag

        from .pending_requests import FLAG, PendingRequests
        from .queue import ApprovalExpiryBatch, approval_is_pending

        def ack(effect, task=None):
            one = ApprovalExpiryBatch((task,) if task is not None else (),
                                      (effect.group_id,) if effect.group_id else (), effects=(effect,))
            return self.queue.ack_approval_expiry_effects(one)

        acknowledged = 0
        for effect in batch.effects:
            if self._halted():
                break
            try:
                # Batch rows are detached evidence, never fresh authorization.
                task = self._current_expiry_task(effect)
                if task is None:
                    acknowledged += ack(effect)
                    continue
                if self.approval_judge is not None and task.id not in already_cleared:
                    self.approval_judge.clear_pending(task.id)
                if self.audit is not None:
                    self.audit.log("autonomy.approval.expired", {
                        "task_id": task.id, "agent": task.agent, "kind": task.kind,
                        "expired_at": effect.expired_at,
                        "resolution": ("expired_after_approval" if approved_before_expiry(task)
                                       else "expired_unanswered"),
                    })
                if self._current_expiry_task(effect) is None:
                    acknowledged += ack(effect)
                    continue
                ledger = self.work_run_ledger
                if ledger is not None:
                    # This ledger can be attached for read-only past-run access
                    # even while company mode is disabled. Keep relevant effects.
                    sources = ledger.pending_asks_for_task(task.id, limit=limit)
                    if sources and not env_flag(FLAG):
                        continue
                    reconciler = PendingRequests(ledger, read_task=self.queue.get)
                    for source in sources:
                        if not env_flag(FLAG):
                            break
                        reconciler.reconcile(source.run_id)
                    if ledger.pending_asks_for_task(task.id, limit=1):
                        continue
                if self._current_expiry_task(effect) is None:
                    acknowledged += ack(effect)
                    continue
                if notify_promotions and effect.group_id is not None:
                    candidate = self.queue.pending_group_leader(effect.group_id)
                    if (self.notifier is not None and candidate
                            and candidate.attention_mode == "interrupt" and not candidate.pushed
                            and (not approval_is_pending(candidate) or not await self._maybe_push(
                                candidate, expected_group_id=effect.group_id))):
                        continue
                acknowledged += ack(effect, task)
            except Exception:
                logger.warning("Approval expiry effects held for #%s", effect.task_id, exc_info=True)
        return acknowledged

    async def approval_housekeeping(self, *, limit: int = 100, now=None,
                                    reconcile: bool = True, notify_promotions: bool = True) -> dict:
        """Sweep metadata and clear judges; other effects stay held under e-stop."""
        from datetime import datetime

        now = now or datetime.fromtimestamp(self._clock(), UTC)
        changed = self.queue.expire_pending_approvals(now=now, limit=limit)
        cleared = self._clear_expiry_judges(changed)
        result = {"expired": len(changed.tasks), "expiry_effects_acked": 0,
                  "promotion_effects_acked": 0}
        if not reconcile or self._halted():
            return result
        batch = self.queue.pending_approval_expiry_effects(limit=limit)
        result["expiry_effects_acked"] = await self._drain_approval_expiry(
            batch, limit=limit, notify_promotions=notify_promotions, already_cleared=cleared,
        )
        if notify_promotions:
            effects = self.queue.pending_approval_promotion_effects(limit=limit)
            result["promotion_effects_acked"] = await self._drain_approval_promotions(effects)
        return result

    async def _consume_committed_expiry(self, batch) -> None:
        cleared = self._clear_expiry_judges(batch)
        if not self._halted():
            await self._drain_approval_expiry(batch, already_cleared=cleared)

    async def tick(self, limit: int = 10, max_tier: Optional[int] = None, *,
                   task_id: int | None = None, parallel_kind: str | None = None,
                   parallel_limit: int = 1, parallel_agent_limit: int = 1,
                   parallel_admission: Callable[[], tuple[int, int, int | None]] | None = None) -> dict:
        """Run approved tasks. Returns a small summary dict.

        `max_tier` caps which risk tiers run this pass — used by the night shift
        to batch only reversible/read-only work (max_tier=1).
        Optional concurrency applies only to one named kind; other kinds stay serial.
        Zero capacity holds that kind's approvals without holding unrelated tasks.
        """
        if parallel_kind is None:
            if parallel_admission is not None:
                raise ValueError("parallel_admission requires parallel_kind")
            return await self._tick(limit, max_tier, task_id=task_id)
        if not isinstance(parallel_kind, str) or not parallel_kind.strip():
            raise ValueError("parallel_kind must be a nonempty string")
        if any(type(value) is not int or not 0 <= value <= 16
               for value in (parallel_limit, parallel_agent_limit)):
            raise ValueError("parallel capacities must be integers from 0 through 16")
        # Serialize selection with execution for competing configured ticks. Queue
        # CAS and signed permits remain the authority for each individual row.
        async with self._parallel_tick_lock:
            return await self._tick(
                limit, max_tier, task_id=task_id, parallel_kind=parallel_kind,
                parallel_limit=parallel_limit, parallel_agent_limit=parallel_agent_limit,
                parallel_admission=parallel_admission if task_id is None else None,
            )

    async def _tick(self, limit, max_tier, *, task_id=None, parallel_kind=None,
                    parallel_limit=1, parallel_agent_limit=1, parallel_admission=None):
        if task_id is not None and (type(task_id) is not int or task_id <= 0):
            raise ValueError("task_id must be a positive integer")
        await self.approval_housekeeping(limit=limit, reconcile=not self._halted())
        # Q6: reap crash-stranded RUNNING tasks first — bookkeeping, not an
        # action, so it runs even under a halt (the stuck state is honest).
        reaped = 0 if self.queue.mediation_mode == "hold" else self._reap_stuck()
        # O26-P0.7 (F3): an engaged kill-switch stops execution at THIS seam,
        # kernel-independently — approved tasks stay approved (nothing is lost)
        # and run on the first tick after release.
        if self._halted():
            logger.warning("kill-switch engaged — autonomy tick skipped (tasks held)")
            return {"ran": 0, "done": 0, "failed": 0, "halted": True, "held": 0, "reaped": reaped}
        waiting = self._rows_on_hold() if task_id is None else ()
        runnable = (self.queue.runnable(limit=limit, max_tier=max_tier, **({"exclude": waiting} if waiting else {}))
                    if task_id is None
                    else self.queue.runnable(limit=limit, max_tier=max_tier, task_id=task_id))
        if parallel_kind is None:
            summary = await self._run_runnable(runnable)
        else:
            summary = await self._run_parallel(
                runnable, parallel_kind, parallel_limit, parallel_agent_limit,
                refill_limit=max(0, limit - len(runnable)), admission=parallel_admission,
                max_tier=max_tier,
            )
        summary["held"] += len(waiting)
        return {**summary, "reaped": reaped}

    async def _run_parallel(self, runnable, kind, total_cap, agent_cap, *,
                            refill_limit=0, admission=None, max_tier=None):
        running = [t for t in self.queue.active_kind_tasks(kind) if t.status == "running"]
        counts = Counter(t.agent for t in running)
        slots = max(0, total_cap - len(running))
        selected, ordinary = [], []
        held = 0
        for task in runnable:
            if task.kind != kind:
                ordinary.append(task)
            elif (self._halted(task.agent)
                  or (task.mediation_scope and self._halted(task.mediation_scope))
                  or slots <= 0 or counts[task.agent] >= agent_cap):
                held += 1
            else:
                selected.append(task)
                counts[task.agent] += 1
                slots -= 1
        # Finish the ordinary serial batch before potentially long board turns;
        # opting into background workers must not delay the hub's other queue work.
        summary = await self._run_runnable(ordinary)
        # Each child reaches the original guard/claim/permit path, with independent
        # ContextVars. TaskGroup awaits all cleanup when the parent is cancelled.
        initial_ids = {task.id for task in runnable}
        async with asyncio.TaskGroup() as group:
            children = [group.create_task(self._run_runnable([task])) for task in selected]
            inflight = {task.id: (task, child) for task, child in zip(selected, children, strict=True)}
            last_refill_error = None
            while admission is not None and refill_limit > 0 and any(not child.done() for child in children):
                live = {child for child in children if not child.done()}
                await asyncio.wait(live, timeout=_PARALLEL_REFILL_SECONDS,
                                   return_when=asyncio.FIRST_COMPLETED)
                if not any(not child.done() for child in children):
                    break
                if self._halted():
                    continue
                try:
                    current_total, current_agent, current_tier = admission()
                    if (any(type(cap) is not int or not 0 <= cap <= 16
                            for cap in (current_total, current_agent))
                            or current_tier is not None and type(current_tier) is not int):
                        continue
                    effective_tier = (max_tier if current_tier is None else current_tier
                                      if max_tier is None else min(max_tier, current_tier))
                    active = [t for t in self.queue.active_kind_tasks(kind) if t.status == "running"]
                    active_ids = {t.id for t in active}
                    pending = [task for task, child in inflight.values()
                               if not child.done() and task.id not in active_ids]
                    counts = Counter(t.agent for t in active + pending)
                    slots = max(0, current_total - len(active) - len(pending))
                    if slots == 0 or current_agent == 0:
                        continue
                    waiting = self._rows_on_hold()
                    candidates = self.queue.runnable(limit=16, max_tier=effective_tier, kind=kind,
                                                     **({"exclude": waiting} if waiting else {}))
                    for task in candidates:
                        if (refill_limit == 0 or slots == 0):
                            break
                        if (task.id in initial_ids or task.id in inflight or self._halted(task.agent)
                                or task.mediation_scope and self._halted(task.mediation_scope)
                                or self._recalled_by_mode(task)
                                or counts[task.agent] >= current_agent):
                            continue
                        child = group.create_task(self._run_runnable([task]))
                        children.append(child)
                        inflight[task.id] = (task, child)
                        counts[task.agent] += 1
                        slots -= 1
                        refill_limit -= 1
                except Exception as exc:
                    if str(exc) != last_refill_error:
                        logger.warning("parallel approval refill unavailable", exc_info=True)
                        last_refill_error = str(exc)
        summary["held"] += held
        for child in children:
            for key, value in child.result().items():
                summary[key] += value
        return summary

    async def _run_runnable(self, runnable):
        """Admit one row, commit it, release its lease, then run an exact restart hook. The
        row runs in the room it was asked in, so what it asks for is held to that room's
        policy too (H484)."""
        from contextlib import nullcontext

        from .mode import room_scope

        runtime = self._restart_runtime
        summary = {"ran": 0, "done": 0, "failed": 0, "held": 0}
        for task in runnable:
            lease = runtime.acquire("worker", allow_reentrant=True) if runtime is not None else None
            if runtime is not None and lease is None:
                summary["held"] += 1
                continue
            completions = []
            completion_queue = self.queue

            def refuse_unspent(completed, bound_queue=completion_queue):
                try:
                    bound_queue.refuse_restart_physical(
                        completed.task_id, completed.intent_digest, completed.boot_id)
                except Exception:
                    logger.warning("restart pre-effect refusal could not be recorded", exc_info=True)

            try:
                with lease.bind() if lease is not None else nullcontext(), room_scope(self._room_of(task)):
                    result = await self._run_runnable_admitted([task], restart_completions=completions)
            except BaseException:
                for completed in completions:
                    refuse_unspent(completed)
                raise
            finally:
                if lease is not None:
                    lease.release()
            for key in summary:
                summary[key] += result[key]
            # Outside execution-permit scope, worker lease and every retry catch.
            # A failed hook cannot replay an already committed physical intent.
            if callable(self._restart_completed):
                for completed in completions:
                    try:
                        outcome = await self._restart_completed(completed.task_id, completed.intent_digest)
                        if isinstance(outcome, dict) and outcome.get("status") in {"refused", "unknown"}:
                            refuse_unspent(completed)
                    except asyncio.CancelledError:
                        refuse_unspent(completed)
                        raise
                    except Exception:
                        refuse_unspent(completed)
                        logger.warning("restart post-completion hook failed", exc_info=True)
            else:
                for completed in completions:
                    refuse_unspent(completed)
        return summary

    async def _run_runnable_admitted(self, runnable, *, restart_completions=None):
        """Original serial execution path, shared by ordinary and parallel rows."""
        ran = done = failed = held = 0
        for task in runnable:
            # Q6: a per-agent halt (scope = the agent's name, ch07 GOV-178)
            # holds that agent's tasks at this same kernel-independent seam —
            # they stay APPROVED and run on the first tick after release.
            if self._halted(task.agent):
                held += 1
                continue
            # H010 review r6: a kind another process must apply (an accepted
            # backup.restore is the hub's: it can restart itself) stays APPROVED,
            # unclaimed, for that process's worker.
            if irreversible.held_here(task):
                held += 1
                continue
            if self._on_hold(task):          # H037: the owner paused its board since it was picked
                held += 1
                continue
            # H484: in OFF, or under a floor raised since, nothing the policy approved on its
            # own runs — the task goes back to waiting for the owner. What a human approved
            # still runs.
            if (self._recalled_by_mode(task) or self._recalled_from_chat_edits(task)
                    or self._recalled_from_command_rule(task) or self._recalled_from_guardian(task)):
                held += 1
                continue
            if self.queue.expire_lapsed_approval(task.id):
                continue           # approved in time, and held until its signed record was too old
            if self.queue.consent_task_marker(task.id):
                summary = await self._run_consent_admitted(task)
                ran += summary['ran']
                done += summary['done']
                failed += summary['failed']
                held += summary['held']
                continue
            if self.queue.mediation_mode == "off":
                mediated = False
            else:
                persisted, mediated = self.queue.execution_snapshot(
                    task.id, presented_kind=task.kind
                )
                if persisted is None:
                    held += 1
                    continue
                task = persisted
            if mediated and self.queue.mediation_mode == "hold":
                held += 1
                continue
            if mediated and task.mediation_scope and self._halted(task.mediation_scope):
                held += 1
                continue
            if mediated:
                claimed = self.queue.claim_mediated(task.id, execution_id=str(uuid.uuid4()))
                if claimed is None:
                    continue
                task = claimed
            else:
                try:
                    self.queue.transition(task.id, TaskStatus.RUNNING,
                                          expected_status=TaskStatus.APPROVED)
                except TaskQueueError as exc:
                    # A competing tick may claim the same approved row between
                    # runnable() and this transactional transition. Only that
                    # exact expected-status loss is benign; store errors propagate.
                    stale = any(
                        str(exc) == f"unexpected task status {state.value} (task {task.id})"
                        for state in TaskStatus if state is not TaskStatus.APPROVED
                    )
                    if stale:
                        continue
                    raise
                task = self.queue.get(task.id)
            ran += 1
            attempts = self.queue.increment_attempts(task.id)
            # Bind the permit to the exact durable snapshot after the attempt
            # counter/update timestamp mutation and before handler dispatch.
            task = self.queue.get(task.id)
            if self.queue.mediation_mode != "off":
                persisted, still_mediated = self.queue.execution_snapshot(
                    task.id, presented_kind=task.kind
                )
                fingerprint = TaskQueue.execution_fingerprint(task)
                valid = (
                    persisted is not None
                    and still_mediated == mediated
                    and fingerprint is not None
                    and TaskQueue.execution_fingerprint(persisted) == fingerprint
                    and persisted.status == TaskStatus.RUNNING.value
                )
                unreadable = False
                if valid and mediated:
                    try:
                        valid = self.queue.validate_mediated_execution(task, fingerprint)
                    except MediationStateUnavailable:
                        # The store could not be read (round 6, item 2): the task fails
                        # before any handler, as a refused validation does, and says why.
                        valid, unreadable = False, True
                if not valid:
                    if mediated:
                        self.queue.transition(
                            task.id,
                            TaskStatus.FAILED,
                            result={"error": "mediation state unavailable" if unreadable
                                    else "mediation execution validation failed"},
                        )
                        failed += 1
                    else:
                        self.queue.transition(task.id, TaskStatus.APPROVED)
                        held += 1
                    continue
                task = persisted
            refusal = self._refused_at_start(task)
            if refusal is not None:
                self.queue.transition(task.id, TaskStatus.FAILED,
                                      result={"status": "refused", "reason": "kernel_refused", "error": refusal})
                self._audit("autonomy.failed", task, "the Action Kernel denied it when it was to start")
                failed += 1
                continue
            self._observe_qa4_intake(task)
            # Round 4, item 1: the failed attempts before this one, as the retry that
            # followed each recorded them on the task (durable across workers). Round 5:
            # whether an earlier attempt already recorded the task's outcome (item 3),
            # and whether this attempt exercises the kind's capability at all (item 9).
            earlier_failures = _earlier_failed_attempts(task)
            recorded_before = _outcome_already_recorded(task)
            records = not recorded_before and self._exercises_capability(task)
            final = mediated or attempts >= MAX_ATTEMPTS
            execution_permit = _ExecutionPermit(task) if mediated else None
            execution_token = self._execution_context.set(execution_permit)
            try:
                try:
                    result = await self._execute(task)
                    if result.get("status") == "refused" and result.get("reason") == (
                        "mediation_execution_context_required"
                    ):
                        raise _guard_refusal(result)
                except Exception as e:
                    # The capability's handler raised: a failed attempt, unless its
                    # reason is a refusal of this kind.
                    if final:
                        self.queue.transition(task.id, TaskStatus.FAILED, result=_failure_record(e))
                        if records:
                            self._record_capability_outcome(task, success=False, error=e,
                                                            earlier_failures=earlier_failures)
                        self._audit("autonomy.failed", task, f"giving up after {attempts}: {e}")
                        failed += 1
                    else:
                        # Back to approved for another attempt. An attempt that broke is
                        # counted on the task, so a retry that then refuses still records
                        # the failure (round 4, item 1).
                        failures = earlier_failures + (
                            0 if is_refusal_reason(task.kind, getattr(e, "reason", None)) else 1)
                        self.queue.transition(
                            task.id, TaskStatus.APPROVED,
                            result=_retry_record(e, failures=failures, recorded=recorded_before),
                        )
                        logger.info(f"Task #{task.id} failed (attempt {attempts}), will retry: {e}")
                    continue
                refused = self._receipt_refused(task, result)
                if refused is not None:
                    # Nothing ran: never "done". Not an attempt of the capability either.
                    self.queue.transition(task.id, TaskStatus.FAILED, result=refused)
                    self._audit("autonomy.failed", task, "the tool was taken away since it was asked for"
                                if _permission_gone(refused) else "approval not honoured: approval mode is not auto")
                    failed += 1
                    continue
                try:
                    if task.decided_by == "smart_approval" and task.decision == "smart-approve":
                        result = self.queue.issue_smart_terminal_result(task, result)
                    if task.kind == "hub.restart":
                        completed = self.queue.complete_restart(task, result)
                        if completed is None:
                            raise TaskQueueError("restart completion refused")
                        if restart_completions is not None:
                            restart_completions.append(completed)
                    else:
                        self.queue.transition(task.id, TaskStatus.DONE, result=result)
                except Exception as e:
                    # The handler returned; the WORKER's own bookkeeping raised (round 5,
                    # item 3). Not an attempt of the capability that broke: this
                    # attempt's own outcome is recorded now — a success once, marked on
                    # the task so no later attempt records again — and the task is
                    # retried or failed as any attempt whose DONE could not be written.
                    if final:
                        self.queue.transition(task.id, TaskStatus.FAILED, result=_failure_record(e))
                        if records:
                            self._record_capability_outcome(task, success=True, result=result,
                                                            earlier_failures=earlier_failures)
                        self._audit("autonomy.failed", task, f"giving up after {attempts}: {e}")
                        failed += 1
                    else:
                        outcome = (self._attempt_outcome(task, success=True, result=result,
                                                         error=None) if records else None)
                        if outcome is True:
                            self._record_capability_outcome(task, success=True, result=result)
                        self.queue.transition(
                            task.id, TaskStatus.APPROVED,
                            result=_retry_record(
                                e, failures=earlier_failures + (outcome is False),
                                recorded=recorded_before or outcome is True),
                        )
                        logger.info(f"Task #{task.id} ran (attempt {attempts}) but could not "
                                    f"be marked done, will retry: {e}")
                    continue
                if records:
                    self._record_capability_outcome(task, success=True, result=result,
                                                    earlier_failures=earlier_failures)
                self._settle_spend(task)
                self._audit("autonomy.done", task, "executed")
                done += 1
            finally:
                if execution_permit is not None:
                    execution_permit.revoke()
                self._execution_context.reset(execution_token)
        return {"ran": ran, "done": done, "failed": failed, "held": held}

    async def _run_consent(self, task: Task) -> dict:
        runtime = self._restart_runtime
        if runtime is None:
            return await self._run_consent_admitted(task)
        lease = runtime.acquire("worker", allow_reentrant=True)
        if lease is None:
            return {"ran": 0, "done": 0, "failed": 0, "held": 1}
        try:
            with lease.bind():
                return await self._run_consent_admitted(task)
        finally:
            lease.release()

    async def _run_consent_admitted(self, task: Task) -> dict:
        """Spend one private consent claim; every exit settles one attempt."""
        from .consent_execution import _worker_scope as consent_worker_scope
        from .consent_execution import consent_current
        from .executor import TaskExecutor

        empty = {'ran': 0, 'done': 0, 'failed': 0, 'held': 1}
        executor = getattr(self.executor, '__self__', None)
        trusted_execute = self.executor
        trusted_guard = getattr(executor, 'execution_guard', None)
        if (self.queue.mediation_mode not in {'off', 'enforce'}
                or task.status != TaskStatus.APPROVED.value or task.attempts != 0
                or type(executor) is not TaskExecutor
                or not callable(trusted_guard)):
            return empty

        def worker_live():
            return (self.executor == trusted_execute and executor.execution_guard is trusted_guard
                    and not (self._halted() or self._halted(task.agent)
                             or (task.mediation_scope and self._halted(task.mediation_scope))))

        if not worker_live() or asyncio.current_task().cancelling():
            return empty
        claim = self.queue.claim_consent(task.id, execution_id=str(uuid.uuid4()),
                                         live_check=worker_live)
        if claim is None:
            return empty
        execution_permit = None
        try:
            attempt = self.queue.increment_attempts(task.id)
            task = self.queue.get(task.id)
            if task is None or task.status != TaskStatus.RUNNING.value or attempt != 1:
                raise TaskQueueError('consent attempt state changed')
            if self.queue.mediation_mode == 'enforce':
                fingerprint = TaskQueue.execution_fingerprint(task)
                if not fingerprint or not self.queue.validate_mediated_execution(task, fingerprint):
                    raise TaskQueueError('consent mediation unavailable')
                execution_permit = _ExecutionPermit(task)
            refusal = self._refused_at_start(task)
            if refusal is not None:
                raise TaskQueueError(refusal)
            self._observe_qa4_intake(task)
            token = self._execution_context.set(execution_permit)
            try:
                with consent_worker_scope(
                    self.queue, claim, worker_live, trusted_executor=self.executor,
                    dispatch_check=lambda: execution_permit is None or execution_permit.consumed,
                ) as scope:
                    if not consent_current(task.id):
                        raise TaskQueueError('consent claim unavailable')
                    result = await self._execute(task)
                    _raise_if_permission_gone(result)
                    dispatched = self.queue.consent_execution_dispatched(
                        task.id, claim, live_check=scope.live,
                    )
                    live_after = scope.live()
                    scope.close()
            finally:
                if execution_permit is not None:
                    execution_permit.revoke()
                self._execution_context.reset(token)
            if (not live_after or not dispatched or type(result) is not dict
                    or result.get('status') in {'refused', 'failed', 'noop'}):
                raise TaskQueueError('consent execution did not complete with a physical dispatch proof')
            self.queue.transition(task.id, TaskStatus.DONE, result=result)
            if self._exercises_capability(task):
                self._record_capability_outcome(task, success=True, result=result)
            self._settle_spend(task)
            self._audit('autonomy.done', task, 'owner category consent executed')
            return {'ran': 1, 'done': 1, 'failed': 0, 'held': 0}
        except asyncio.CancelledError:
            current = self.queue.get(claim.task_id)
            if current is not None and current.status == TaskStatus.RUNNING.value:
                self.queue.transition(current.id, TaskStatus.FAILED,
                                      result={'error': 'consent execution cancelled'})
            raise
        except Exception as exc:
            current = self.queue.get(claim.task_id)
            if current is not None and current.status == TaskStatus.RUNNING.value:
                self.queue.transition(current.id, TaskStatus.FAILED, result=_failure_record(exc))
            if current is not None:
                if self._exercises_capability(current):
                    self._record_capability_outcome(current, success=False, error=exc)
                self._audit('autonomy.failed', current, 'owner category consent execution failed')
            return {'ran': 1, 'done': 0, 'failed': 1, 'held': 0}

    async def _run_owner_once(self, claim: OwnerOnceClaim, *,
                              live_check: Callable[[], bool]) -> dict:
        runtime = self._restart_runtime
        if runtime is None:
            return await self._run_owner_once_admitted(claim, live_check=live_check)
        lease = runtime.acquire("worker", allow_reentrant=True)
        if lease is None:
            return {"ran": 0, "done": 0, "failed": 0, "held": 1}
        try:
            with lease.bind():
                return await self._run_owner_once_admitted(claim, live_check=live_check)
        finally:
            lease.release()

    async def _run_owner_once_admitted(self, claim: OwnerOnceClaim, *,
                                       live_check: Callable[[], bool]) -> dict:
        """Run one exact owner claim outside the scheduler's approved-task lane."""
        empty = {"ran": 0, "done": 0, "failed": 0, "held": 1}
        if type(claim) is not OwnerOnceClaim or not callable(live_check):
            return empty
        task = self.queue.get(claim.task_id)
        if (task is None or task.status != TaskStatus.APPROVED.value
                or task.decided_by != "owner_once" or task.decision != "owner-once"
                or task.attempts != 0 or self.queue.mediation_mode not in {"off", "enforce"}
                or self._halted() or self._halted(task.agent)
                or (task.mediation_scope and self._halted(task.mediation_scope))):
            return empty

        def worker_live() -> bool:
            if (self._halted() or self._halted(task.agent)
                    or (task.mediation_scope and self._halted(task.mediation_scope))):
                return False
            try:
                return live_check() is True
            except Exception:
                return False

        if not worker_live() or asyncio.current_task().cancelling():
            return empty
        running = self.queue.claim_owner_once(
            claim.task_id, claim, execution_id=str(uuid.uuid4()), live_check=worker_live,
        )
        if running is None:
            return empty
        # From this point the claim is spent. Every exit fails or completes this
        # single attempt; no path returns the row to APPROVED for a retry.
        task = running
        execution_permit = None
        try:
            attempt = self.queue.increment_attempts(task.id)
            refreshed = self.queue.get(task.id)
            if refreshed is None or refreshed.status != TaskStatus.RUNNING.value or attempt != 1:
                raise TaskQueueError("owner-once attempt state changed")
            task = refreshed
            if self.queue.mediation_mode == "enforce":
                persisted, mediated = self.queue.execution_snapshot(
                    task.id, presented_kind=task.kind,
                )
                fingerprint = TaskQueue.execution_fingerprint(task)
                if (persisted is None or not mediated or fingerprint is None
                        or TaskQueue.execution_fingerprint(persisted) != fingerprint
                        or not self.queue.validate_mediated_execution(task, fingerprint)):
                    raise TaskQueueError("owner-once mediation unavailable")
                task = persisted
                execution_permit = _ExecutionPermit(task)
            refusal = self._refused_at_start(task)
            if refusal is not None:
                raise TaskQueueError(refusal)
            self._observe_qa4_intake(task)
            execution_token = self._execution_context.set(execution_permit)
            try:
                with _worker_scope(
                    self.queue, claim, worker_live,
                    dispatch_check=lambda: execution_permit is None or execution_permit.consumed,
                ) as scope:
                    if not owner_once_current(task.id):
                        raise TaskQueueError("owner-once approval unavailable")
                    result = await self._execute(task)
                    _raise_if_permission_gone(result)
                    live_after = scope.live()
                    scope.close()  # copied child contexts cannot dispatch after return
            finally:
                if execution_permit is not None:
                    execution_permit.revoke()
                self._execution_context.reset(execution_token)
            if not live_after and asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if not live_after or type(result) is not dict:
                raise TaskQueueError("owner-once execution did not complete live")
            signed = self.queue.issue_owner_once_terminal_result(task, result)
            if type(signed.get("_owner_once_execution")) is not dict:
                raise TaskQueueError("owner-once dispatch or completion proof missing")
            self.queue.transition(task.id, TaskStatus.DONE, result=signed)
            if self._exercises_capability(task):
                self._record_capability_outcome(task, success=True, result=result)
            self._settle_spend(task)
            self._audit("autonomy.done", task, "owner-once executed")
            return {"ran": 1, "done": 1, "failed": 0, "held": 0}
        except asyncio.CancelledError:
            current = self.queue.get(task.id)
            if current is not None and current.status == TaskStatus.RUNNING.value:
                self.queue.transition(task.id, TaskStatus.FAILED,
                                      result={"error": "owner-once execution cancelled"})
            raise
        except Exception as exc:
            current = self.queue.get(task.id)
            if current is not None and current.status == TaskStatus.RUNNING.value:
                self.queue.transition(task.id, TaskStatus.FAILED, result=_failure_record(exc))
            if self._exercises_capability(task):
                self._record_capability_outcome(task, success=False, error=exc)
            self._audit("autonomy.failed", task, "owner-once execution failed")
            return {"ran": 1, "done": 0, "failed": 1, "held": 0}
        finally:
            # The queue's accepted/claimed state can be withdrawn before a
            # physical dispatch. A dispatching row remains for DONE evidence.
            self.queue.revoke_owner_once(OwnerOnceOffer(
                claim.task_id, claim.nonce, "", claim._turn, claim._queue_key,
            ))

    def _exercises_capability(self, task: Task) -> bool:
        """False when the injected executor says no handler of its own is registered for
        the task's kind (``TaskExecutor.handles``): it would run the task through its
        generic fallback — the LLM pipeline — so the capability the kind's manifest names
        is not exercised and nothing is recorded for it (review round 5, item 9). An
        executor that cannot say is taken at its word: its result is the capability's."""
        handles = getattr(getattr(self.executor, "__self__", None), "handles", None)
        return not callable(handles) or handles(task.kind) is not False

    async def _execute(self, task: Task) -> dict:
        if task.unopened():
            raise TaskQueueError(
                "this task holds a credential that was encrypted with a key this hub no longer has "
                "(security/secrets.enc.key or JARVIS_SECRET_KEY), so it did not run; ask for it again")
        if self.executor is None:
            # No executor wired → no-op success so the loop is observable.
            return {"status": "noop", "note": "no executor configured"}
        from ..kernel.unattended import check_only, through_door

        # H676: a decision released this task, so it runs outside the door that asked for it,
        # and the kernel's checks on the way are of that approved action, not a new request.
        with through_door(""), check_only():
            if self.queue.mediation_mode == "off":
                return await self.executor(task)
            dispatch_task = TaskQueue.detach_execution_task(task)
            if dispatch_task is None:
                raise TaskQueueError("could not snapshot execution task")
            return await self.executor(dispatch_task)

    def _settle_spend(self, task: Task) -> None:
        amount = task.payload.get("amount") if task.payload else None
        if amount:
            try:
                self.policy.record_spend(float(amount))
            except (TypeError, ValueError):
                pass

    def _record_capability_outcome(
        self,
        task: Task,
        *,
        success: bool,
        result: dict | None = None,
        error: BaseException | None = None,
        earlier_failures: int = 0,
    ) -> None:
        """Record one terminal REAL execution; ignore no-ops, mocks, refusals and unknown actions.

        ADV-094 (adversarial audit 2026-07-25): this skipped only a literal
        ``status == "noop"``, while ``is_degraded()`` — which recognises the ``_mock`` /
        ``_degraded`` markers every mock-falling-back plugin stamps on its return — had
        zero production callers. So a capability that returned a MOCK recorded a success,
        and ``GET /api/capabilities`` showed ``success_rate: 1.0`` and rising confidence
        for capabilities that had never delivered anything.

        Grade it as the audit did, and the correction matters: this is a misleading
        dashboard, NOT a live loosening of governance. The claimed autonomy escalation
        does not occur — every degraded seam hardcodes ``autonomy_level = "ask"`` and
        ``govern_enqueue`` takes the stricter of the two — so a rising score could not
        widen what an agent may do. It could only mislead the human reading the board.

        Review F2 (Codex sprint): handlers report a refusal or an apply error as a
        returned dict, not an exception, and the worker moves any returned dict to DONE.
        A ``refused`` result executed nothing (a machine decider, a card changed since
        the request, a gate that was off), so it records nothing; a ``failed`` result
        is a failure, never a success.

        Review round 2 (MINOR 2): many handlers return a refusal as ``failed`` too (a
        spent interrupt budget, a kernel denial, a missing credential), and the house
        handler raises one. :func:`is_refusal` / :data:`REFUSAL_REASONS_BY_KIND` name
        those, per kind (round 4), so a refusal records nothing whichever shape it
        takes; every other ``failed`` result, and every other raised error, is a
        failure. A result governance withheld after the capability ran
        (:func:`is_withheld`) records nothing either.

        Review round 4 (item 1): the outcome is the TASK's, over all its attempts. When
        this final attempt would record nothing but *earlier_failures* attempts of the
        task broke, it records one failure.

        Review round 5: the caller records at most one outcome per task (item 3 — an
        attempt whose DONE transition raised records its own outcome then and marks the
        task), and none for a task the executor ran through its generic fallback (item
        9); a success needs an explicit success status (item 8, :meth:`_attempt_outcome`).
        """
        outcome = self._attempt_outcome(task, success=success, result=result, error=error)
        if outcome is None and earlier_failures > 0:
            outcome = False
        if outcome is None:
            return
        try:
            from agents.core.capability_manifests import manifest_for_action

            manifest = manifest_for_action(task.kind)
            record = getattr(self.queue, "record_capability_outcome", None)
            if manifest is not None and callable(record):
                record(manifest.id, success=outcome)
        except Exception:
            logger.warning("capability outcome record failed", exc_info=True)

    @classmethod
    def task_succeeded(cls, task: Task) -> bool:
        """A finished handler can still report refusal, failure or no work."""
        if task.status != TaskStatus.DONE or not isinstance(task.result, dict):
            return False
        if task.result.get("disposition") == "completed" and "status" not in task.result:
            return True     # what the Hermes runtime stores for a tool that ran (hermes_runtime.approvals)
        if task.result.get("ok", True) is not True:
            return False
        answer = task.result.get("result") if "tool" in task.result else None
        if isinstance(answer, dict) and answer.get("ok") is False:
            return False    # a tool call that returned (ToolRPCServer.execute), and the tool itself says no
        return cls._attempt_outcome(task, success=True, result=task.result, error=None) is True

    @staticmethod
    def _attempt_outcome(
        task: Task,
        *,
        success: bool,
        result: dict | None,
        error: BaseException | None,
    ) -> bool | None:
        """What this attempt alone says: True a success, False a failure, None nothing
        to record (a no-op, a refusal, a result governance withheld, a mock).

        A success is explicit (review round 5, item 8): a status a handler uses for one
        (:data:`SUCCESS_STATUSES`), or no status and ``ok: True``. Any other returned
        status — ``unknown``, one nobody listed — is a failure."""
        if success:
            if not isinstance(result, dict):
                return False
            status = result.get("status")
            if status == "noop" or is_refusal(task.kind, result) or is_withheld(task.kind, result):
                return None
            from agents.core.plugins.degradation import is_degraded, nested_degraded

            if is_degraded(result):
                logger.debug("capability outcome skipped: degraded/mock result for %s", task.kind)
                return None
            if not (status in SUCCESS_STATUSES or (status is None and result.get("ok") is True)):
                return False
            nested = nested_degraded(result)
            if nested is not None:
                # A success status wrapped around a degraded client result (round 6, item
                # 4 — defence in depth; the brokers lift the marker themselves): the work
                # was not done, so it is not a success. Nothing when its reason is a
                # refusal of the kind (a credential or transport this hub has not
                # configured: nothing was attempted), a failure otherwise.
                reason = nested["_degraded"].get("reason") if isinstance(
                    nested.get("_degraded"), dict) else None
                return None if is_refusal_reason(task.kind, reason) else False
            return True
        if error is not None and is_refusal_reason(task.kind, getattr(error, "reason", None)):
            return None
        return False

    # ── human decisions ───────────────────────────────────────────
    async def _drain_approval_promotions(self, effects) -> int:
        acknowledged = 0
        for effect in effects:
            if self._halted():
                break
            try:
                candidate = self.queue.pending_group_leader(effect.group_id)
                if (candidate is not None and candidate.attention_mode == 'interrupt'
                        and not candidate.pushed and not await self._maybe_push(
                            candidate, expected_group_id=effect.group_id)):
                    continue
                acknowledged += self.queue.ack_approval_promotion_effects((effect,))
            except Exception:
                logger.warning('Promoted decision notification held for group %s',
                               effect.group_id, exc_info=True)
        return acknowledged

    async def _push_promoted_group(self, group_id: str | None) -> None:
        if group_id is None:
            return
        try:
            effects = self.queue.pending_approval_promotion_effects(group_id=group_id)
            await self._drain_approval_promotions(effects)
        except Exception:
            logger.warning('Promoted decision notification failed for group %s',
                           group_id, exc_info=True)

    async def reject_group(self, group_id: str, *, snapshot: str, member_ids: list[int],
                           decided_by: str = 'admin', reason: str | None = None) -> list[Task] | None:
        from .queue import TaskApprovalExpired

        try:
            return await self._reject_group(group_id, snapshot=snapshot, member_ids=member_ids,
                                            decided_by=decided_by, reason=reason)
        except TaskApprovalExpired as exc:
            await self._consume_committed_expiry(exc.batch)
            return None

    async def _reject_group(self, group_id: str, *, snapshot: str, member_ids: list[int],
                           decided_by: str = 'admin', reason: str | None = None) -> list[Task] | None:
        """Commit an exact group rejection before any per-task observations."""
        rejected = self.queue.reject_pending_group(group_id, snapshot=snapshot, member_ids=member_ids,
                                                   decided_by=decided_by, reason=reason)
        if rejected is None:
            return None
        for task in rejected:
            if self.approval_judge is not None:
                self.approval_judge.clear_pending(task.id)
            self._audit('autonomy.decision.reject', task, f'by {decided_by} (group {group_id})')
            if self.prefs:
                try:
                    self.prefs.record(task, 'reject', decided_by=decided_by)
                except Exception:
                    logger.warning('Preference record failed for #%s', task.id, exc_info=True)
            self._reconcile_waiting_run(task)
        return rejected

    async def apply_consent_decision(self, task_id: int, revision: str, *,
                                     choice: str, actor, reason: str | None = None):
        """Apply one authenticated owner choice before per-task observations."""
        from .queue import TaskApprovalExpired

        try:
            result = self.queue.decide_reusable_consent(
                task_id, revision, choice=choice, actor=actor, reason=reason,
            )
        except TaskApprovalExpired as exc:
            await self._consume_committed_expiry(exc.batch)
            return None
        if result is None:
            return None
        prompts = getattr(self, '_consent_prompts', None)
        notify = getattr(prompts, 'decision_committed', None)
        if callable(notify):
            try:
                notify(task_id, revision, result)
            except Exception:
                logger.warning('Committed consent native notification failed', exc_info=True)
        for task in result.tasks:
            if self.approval_judge is not None:
                self.approval_judge.clear_pending(task.id)
            self._audit(f'autonomy.decision.consent.{choice}', task, f'by {actor.decided_by}')
            if self.prefs:
                try:
                    self.prefs.record(task, 'reject' if choice == 'deny' else 'accept',
                                      decided_by=actor.decided_by)
                except Exception:
                    logger.warning('Preference record failed for #%s', task.id, exc_info=True)
            note_decision(task)
            self._reconcile_waiting_run(task)
        for group_id in result.group_ids:
            await self._push_promoted_group(group_id)
        return result

    async def withdraw(self, task_id: int, *, by: str, reason: str) -> Task:
        """Take back a request that has not begun, waiting or approved (H598). It is not the
        owner's "no" to what was asked: no denial is counted and no preference learned."""
        from .queue import TaskApprovalExpired

        try:
            task, group_id = self.queue.withdraw(task_id, by=by, reason=reason)
        except TaskApprovalExpired as exc:
            await self._consume_committed_expiry(exc.batch)
            raise
        if self.approval_judge is not None:
            self.approval_judge.clear_pending(task_id)
        self._audit("autonomy.withdrawn", task, f"by {by}: {reason}")
        self._reconcile_waiting_run(task)
        await self._push_promoted_group(group_id)
        return task

    async def apply_decision(
        self, task_id: int, action: str, decided_by: str = "user", payload: dict = None,
        *, reason: str | None = None,
    ) -> Task:
        from .queue import TaskApprovalExpired, approval_is_pending

        if action != "accept" and self.sudo_passwords is not None:
            self.sudo_passwords.forget(task_id)         # H226: typed for a yes that is not given
        try:
            current = self.queue.get(task_id)
            if (action in {"accept", "edit", "reject", "defer"} and current is not None
                    and current.status in {"proposed", "blocked"}
                    and (not approval_is_pending(current) or self.queue.approval_lapsed(task_id))):
                # Also fence paths which refuse mediated edits before reaching
                # their ordinary queue mutation. The queue fresh due CAS wins.
                self.queue.transition_with_group(task_id, TaskStatus(current.status),
                                                 expected_status=TaskStatus(current.status))
            return await self._apply_decision(task_id, action, decided_by, payload, reason=reason)
        except TaskApprovalExpired as exc:
            await self._consume_committed_expiry(exc.batch)
            raise

    async def _apply_decision(
        self, task_id: int, action: str, decided_by: str = "user", payload: dict = None,
        *, reason: str | None = None,
    ) -> Task:
        """Resolve a task; an optional human explanation is separate metadata."""
        from .decision_reasons import normalize_reason

        reason = normalize_reason(reason)
        current = self.queue.get(task_id)
        promotion_group_id = None
        if (
            action == "edit"
            and payload is not None
            and current is not None
            and self.queue.mediation_mode in {"enforce", "hold"}
            and self.queue.classify_mediation(current.kind) is not False
        ):
            raise EditNeedsNewRequest("mediated edit requires a new enqueue revision")
        answer = None
        if current is not None and (action == "accept" or (action == "edit" and payload is None)):
            _decision, answer = self._kernel_answer_at_decision(current)
        if action == "accept":
            task, promotion_group_id = self.queue.transition_with_group(
                task_id, TaskStatus.APPROVED, decided_by=decided_by, decision="accept",
                human_reason=reason, kernel_answer=answer,
            )
        elif action == "edit":
            if payload is not None:
                edited = self.queue.get(task_id)
                try:
                    # H495: the screen showed the arguments with their credentials masked.
                    payload = store_seal.restore_edit(edited.payload, payload)
                except store_seal.MaskedEdit:
                    raise EditHoldsMask(EditHoldsMask.__doc__) from None
                edited_origin = self._effective_origin(edited.origin)
                marked_payload, tainted = self._mark_payload_for_origin(
                    payload,
                    edited_origin,
                )
                # BUG-11: an edit must not be auto-approved under the *original*
                # (lower-risk) decision. Re-gate the FULL edited payload — not
                # just the amount — so changing kind/target/reversible/risk_tier
                # (e.g. READ_ONLY → an irreversible kind), or an amount under the
                # per-action cap but over the remaining daily ceiling, is caught.
                action_payload = self._policy_action(
                    edited.agent,
                    edited.kind,
                    marked_payload,
                    edited_origin,
                )
                from .mode import room_scope

                with room_scope(self._room_of(edited)):      # H484: held to its room's policy too
                    decision, tier, must_ask = self._policy_decision(
                        action_payload,
                        edited.risk_tier,
                    )
                effective = self._force_ask_for_taint(decision.outcome, tainted)
                effective = self._strictest_level(edited.autonomy_level, effective)
                if must_ask:
                    effective = ASK
                kernel_decision, answer = self._kernel_answer_at_decision(
                    edited, payload=marked_payload, tier=tier)
                if kernel_decision is not None:
                    from ..kernel import Verdict

                    if kernel_decision.verdict is Verdict.QUEUE:
                        effective = ASK
                edited, promotion_group_id = self.queue.update_payload_policy_with_group(
                    task_id,
                    marked_payload,
                    risk_tier=tier,
                    autonomy_level=effective,
                    decided_by=decided_by,
                    human_reason=reason,
                    approve=effective != ASK,
                    kernel_answer=answer,
                )
                if effective == ASK:
                    if self.approval_judge is not None:
                        self.approval_judge.clear_pending(task_id)
                    self._schedule_approval_judge(edited)
                    # Edited payload still needs explicit approval — keep the task
                    # in its current BLOCKED state (no transition: BLOCKED→BLOCKED
                    # is illegal) and re-push a fresh decision card to the inbox.
                    logger.warning(
                        "apply_decision: edited payload on task %s still requires "
                        "approval (%s) — kept blocked, re-pushed for re-approval",
                        task_id,
                        decision.reason,
                    )
                    await self._maybe_push(
                        edited,
                        delivery_id=f"task-{edited.id}-edit-{edited.updated_at}",
                        edited_revision=edited.updated_at,
                    )
                    self._audit(
                        "autonomy.decision.edit", edited, f"by {decided_by} (re-gated, blocked)"
                    )
                    if self.prefs:
                        try:
                            self.prefs.record(edited, action, decided_by=decided_by)
                        except Exception as e:
                            logger.warning(f"Preference record failed for #{task_id}: {e}")
                    await self._push_promoted_group(promotion_group_id)
                    return edited
                task = edited
            else:
                task, promotion_group_id = self.queue.transition_with_group(
                    task_id, TaskStatus.APPROVED, decided_by=decided_by, decision="edit",
                    human_reason=reason, kernel_answer=answer,
                )
        elif action == "reject":
            task, promotion_group_id = self.queue.transition_with_group(
                task_id, TaskStatus.REJECTED, decided_by=decided_by, decision="reject",
                human_reason=reason
            )
        elif action == "defer":
            task, promotion_group_id = self.queue.transition_with_group(
                task_id, TaskStatus.DEFERRED, decided_by=decided_by, decision="defer",
                human_reason=reason
            )
        else:
            raise TaskQueueError(f"unknown decision action: {action}")
        if self.approval_judge is not None:
            self.approval_judge.clear_pending(task_id)
        self._audit(f"autonomy.decision.{action}", task, f"by {decided_by}")
        if self.prefs:
            try:
                self.prefs.record(task, action, decided_by=decided_by)
            except Exception as e:
                logger.warning(f"Preference record failed for #{task_id}: {e}")
        # S8 / GAP-0 — time to first governed action. Called on every decision;
        # first_action owns the rules (owner-decided, accepted, once only), so
        # there is one place to read them and no chance of two callers disagreeing.
        # A metric write must never be able to fail a decision that already landed.
        note_decision(task)
        # E5.0 — a company-mode run blocked on this task learns the answer now,
        # rather than on the scheduler's next sweep. Reconciling reads the task's
        # own record, so this hook cannot smuggle in a decision the queue did not
        # make; and like the metric above, it can never fail a decision that has
        # already landed.
        self._reconcile_waiting_run(task)
        await self._push_promoted_group(promotion_group_id)
        return task

    def _reconcile_waiting_run(self, task: Task) -> None:
        """Tell a blocked work run that its ask has been answered. Best effort."""
        ledger = self.work_run_ledger
        if ledger is None:
            return
        try:
            from agents.core.env_config import env_flag

            from .pending_requests import FLAG, PendingRequests

            if not env_flag(FLAG):
                return
            run_id = ledger.run_waiting_on(getattr(task, "id", 0))
            if not run_id:
                return
            PendingRequests(ledger, read_task=self.queue.get).reconcile(run_id)
        except Exception:
            logger.debug("work-run reconcile skipped", exc_info=True)

    # ── audit ─────────────────────────────────────────────────────
    def _audit(self, event: str, task: Task, detail: str) -> None:
        if not self.audit:
            return
        # H226: a decision says on which surface it was given (the terminal, a page, Telegram).
        where = responder_fields().get("surface") if event.startswith("autonomy.decision.") else None
        try:
            self.audit.log(
                event,
                {"task_id": task.id, "agent": task.agent, "kind": task.kind, "detail": detail,
                 **({"surface": where} if where else {}),
                 **({"human_decision": dict(task.human_decision)}
                    if event.startswith("autonomy.decision.") and task.human_decision
                    and task.human_decision.get("reason") else {})},
            )
        except Exception:
            logger.warning(
                "Autonomy audit log failed for event '%s' task #%s", event, task.id, exc_info=True
            )

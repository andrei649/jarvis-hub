"""Machine-readable capability manifests for the Nerva action plane.

The action-auth registry remains the source of truth for mediation.  This module
adds the product metadata an agent needs to reason about those actions without
introducing another authorization registry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agents.core.capability_verification import (
    action_verification_ref,
    plugin_verification_ref,
)

RISK_LEVELS = frozenset({"read_only", "reversible", "sensitive", "irreversible_or_money"})
ROLLBACK_MODES = frozenset({
    "none",
    "cancel",
    "compensate",
    "restore",
    "revoke",
    "disable",
    "implementation_specific",
})


@dataclass(frozen=True)
class RollbackContract:
    """Bounded rollback promise exposed to planners and approval clients."""

    mode: str
    description: str
    automatic: bool = False
    handler_ref: str | None = None
    limitations: str = ""

    def __post_init__(self) -> None:
        if self.mode not in ROLLBACK_MODES:
            raise ValueError(f"unsupported rollback mode: {self.mode}")
        if not self.description.strip():
            raise ValueError("rollback description is required")
        if self.automatic and not self.handler_ref:
            raise ValueError("automatic rollback requires a handler reference")
        if self.mode == "none" and (self.automatic or self.handler_ref):
            raise ValueError("rollback mode none cannot declare a handler")


@dataclass(frozen=True)
class CapabilityManifest:
    id: str
    description: str
    inputs: dict[str, Any]
    risk: str
    requires: tuple[str, ...]
    supports: tuple[str, ...]
    verification: str
    rollback: RollbackContract
    confidence: float
    implementation: str
    action_kind: str | None = None
    contract_ref: str | None = None

    def __post_init__(self) -> None:
        validate_manifest(self)


def validate_manifest(manifest: CapabilityManifest) -> CapabilityManifest:
    """Validate the stable fields shared by action and derived manifests."""
    if not manifest.id or not manifest.description.strip():
        raise ValueError("capability id and description are required")
    if not isinstance(manifest.inputs, dict) or manifest.inputs.get("type") != "object":
        raise ValueError("capability inputs must be an object schema")
    if manifest.risk not in RISK_LEVELS:
        raise ValueError(f"unsupported capability risk: {manifest.risk}")
    if isinstance(manifest.confidence, bool) or not isinstance(manifest.confidence, (int, float)):
        raise ValueError("capability confidence must be numeric")
    if not 0.0 <= float(manifest.confidence) <= 1.0:
        raise ValueError("capability confidence must be between 0 and 1")
    if not manifest.requires or not manifest.supports:
        raise ValueError("capability requires and supports must be non-empty")
    if (not manifest.verification or not isinstance(manifest.rollback, RollbackContract)
            or ":" not in manifest.implementation):
        raise ValueError("capability verification, rollback and implementation are required")
    return manifest


def _action(
    kind: str,
    description: str,
    *,
    required: tuple[str, ...] = (),
    risk: str = "sensitive",
    supports: tuple[str, ...] = ("execute",),
    rollback: RollbackContract,
    implementation: str,
    contract_ref: str | None = None,
    verification: str | None = None,
) -> CapabilityManifest:
    return CapabilityManifest(
        id=f"action:{kind}",
        description=description,
        inputs={"type": "object", "required": list(required), "additionalProperties": True},
        risk=risk,
        requires=("action-kernel",),
        supports=supports,
        verification=verification or action_verification_ref(kind),
        rollback=rollback,
        confidence=0.0,
        implementation=implementation,
        action_kind=kind,
        contract_ref=contract_ref,
    )


# Explicit product decisions.  A drift test pins this key set to ACTION_REGISTRY.
ACTION_CAPABILITY_MANIFESTS: dict[str, CapabilityManifest] = {
    "hermes.runtime": _action(
        "hermes.runtime",
        "Run one exact governed operation in the pinned private Hermes runtime.",
        required=("operation", "target", "arguments", "generation", "owner", "risk_tier"),
        risk="irreversible_or_money",
        supports=("execute", "approve", "deny"),
        rollback=RollbackContract(
            mode="cancel",
            description="Stop the runtime to revoke waiting operations before dispatch.",
            limitations="Completed upstream effects have their own rollback contracts and are never automatically repeated.",
        ),
        implementation="agents.core.hermes_runtime.policy:HermesGate.authorize",
    ),
    "kanban.worker": _action(
        "kanban.worker",
        "Run an exact approved board prompt in its isolated agent session and claimed run.",
        required=("submission_id", "task_id", "board", "input_sha256", "prompt", "prompt_sha256"),
        risk="sensitive",
        supports=("execute", "review"),
        rollback=RollbackContract(
            mode="none",
            description="A failed or cancelled turn releases only its own current board claim.",
            limitations="Board bookkeeping does not undo tool effects; each tool retains its own authorization and rollback contract.",
        ),
        implementation="agents.core.kanban.dispatcher:KanbanDispatcher.execute",
    ),
    "research": _action(
        "research",
        "Run a read-only research task through configured websearch network egress; "
        "the optional payload query falls back to the task title.",
        risk="read_only",
        supports=("search",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject a blocked research task before websearch dispatch.",
            limitations=(
                "Approved or running work has no guaranteed cancellation; a dispatched "
                "network request and its returned results cannot be retracted or reversed."
            ),
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
    ),
    "node.dispatch": _action(
        "node.dispatch",
        "Dispatch an allowlisted operation to a registered execution node.",
        required=("node_id", "operation"),
        rollback=RollbackContract(
            mode="cancel",
            description="Cancel the dispatch while it is still queued.",
            limitations="After remote acceptance, rollback is implementation-specific.",
        ),
        implementation="agents.core.node_mesh:NodeMesh.dispatch",
    ),
    "call.outbound": _action(
        "call.outbound",
        "Place a governed outbound call through a configured provider.",
        required=("to", "message"),
        rollback=RollbackContract(
            mode="cancel",
            description="Cancel before the provider accepts the call.",
            limitations="An accepted call cannot be undone.",
        ),
        implementation="agents.core.autonomy.call_broker:CallBroker.request",
    ),
    "a2a.outbound": _action(
        "a2a.outbound",
        "Send the owner's task to a configured A2A peer agent (call or fan-out) after approval.",
        required=("tool", "peers"),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject the approval card before the message is sent.",
            limitations="A message a peer has received cannot be recalled.",
        ),
        implementation="agents.core.a2a_outbound:A2AOutbound.run",
    ),
    "social.*": _action(
        "social.*",
        "Publish or mutate content through a governed social provider.",
        required=("provider", "action"),
        risk="irreversible_or_money",
        supports=("publish", "mutate"),
        rollback=RollbackContract(
            mode="compensate",
            description="Delete the remote item when the provider supports deletion.",
            limitations="Deletion support and retention are provider-specific.",
        ),
        implementation="agents.core.social:SocialBroker.request",
    ),
    "writeback.*": _action(
        "writeback.*",
        "Write an attributed update to an allowlisted external target.",
        required=("target", "action"),
        risk="reversible",
        supports=("create", "update"),
        rollback=RollbackContract(
            mode="restore",
            description="Restore the previous target value from the audit snapshot.",
            limitations="Requires a complete pre-write audit snapshot and a writable target.",
        ),
        implementation="agents.core.writeback:WriteBackBroker.request",
    ),
    "payment": _action(
        "payment",
        "Request a payment within an active mandate and hard spending caps.",
        required=("mandate_id", "payee", "amount", "currency"),
        risk="irreversible_or_money",
        supports=("request", "approve"),
        rollback=RollbackContract(
            mode="cancel",
            description="Cancel the payment before settlement.",
            limitations="A settled payment cannot be undone.",
        ),
        implementation="agents.core.payments:PaymentBroker.request_payment",
        contract_ref="agents.core.payments:PAYMENT_CONTRACT",
    ),
    "plugin.egress": _action(
        "plugin.egress",
        "Send a policy-admitted outbound request for a governed plugin.",
        required=("plugin", "method", "url"),
        supports=("http",),
        rollback=RollbackContract(
            mode="cancel",
            description="Abort the request before transmission.",
            limitations="A transmitted external request may already have side effects.",
        ),
        implementation="agents.core.http_client:PluginHTTPClient.request",
        contract_ref="agents.core.plugin_gate:PLUGIN_CALL_CONTRACT",
    ),
    "mcp.mutating": _action(
        "mcp.mutating",
        "Make a change through MCP: a connected server's tool after its approval card, or a hub "
        "route for an identified MCP client.",
        required=("tool", "args"),
        supports=("tool-rpc", "mutate"),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="Use the adapter rollback declared by the route specification.",
            limitations=("Unavailable when the adapter declares no compensating operation, and for a "
                         "connected server, whose own effects Nerva cannot undo."),
        ),
        implementation="agents.core.mcp.route_tools:MutatingRouteTool.call",
    ),
    "host.control": _action(
        "host.control",
        "Start a local model server or load/unload a local LM Studio or Ollama model.",
        required=("provider", "action"),
        risk="reversible",
        supports=("start", "load", "unload"),
        rollback=RollbackContract(
            mode="restore",
            description="Unload the selected model or stop the separately managed local server.",
            limitations=(
                "The controller does not kill a server process; process shutdown remains an "
                "explicit owner/host operation."
            ),
        ),
        implementation="agents.core.llm_control:run_llm_control",
        contract_ref="agents.core.autonomy.remediation:HOST_CONTROL_CONTRACT",
    ),
    "tool.rpc": _action(
        "tool.rpc",
        "Invoke a gated ToolRPC tool through its approval and sandbox boundary.",
        required=("tool", "args"),
        supports=("tool-rpc",),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="Use the rollback declared by the selected tool.",
            limitations="The action is not reversible when the tool declares no rollback.",
        ),
        implementation="agents.core.tool_rpc:ToolRPCServer.handle",
    ),
    "session.loop_tick": _action(
        "session.loop_tick",
        "Start one /loop wakeup: the owner's repeating prompt as an ordinary turn in its session.",
        required=("session_id", "tick"),
        risk="reversible",
        supports=("loop",),
        rollback=RollbackContract(
            mode="cancel",
            description="Pause or stop the loop (/loop pause, /loop stop, the emergency stop).",
            limitations="A wakeup already running finishes; what its tools did has their own rollback.",
        ),
        implementation="agents.core.session_loops:run_tick",
    ),
    "session.board_wake": _action(
        "session.board_wake",
        "Start one local turn in the conversation that asked to be woken when a board card ends or stops.",
        required=("session_id", "tick"),
        risk="reversible",
        supports=("kanban",),
        rollback=RollbackContract(
            mode="cancel",
            description="End the subscription (/kanban notify-unsubscribe) or engage the emergency stop.",
            limitations="A turn already running finishes; what its tools did has their own rollback.",
        ),
        implementation="agents.core.kanban.chats:scan",
    ),
    "room.discussion_turn": _action(
        "room.discussion_turn",
        "Give an agent of a room its local turn in a discussion the owner started there.",
        required=("session_id", "tick"),
        risk="reversible",
        supports=("rooms",),
        rollback=RollbackContract(
            mode="cancel",
            description="Stop the discussion (Stop in the room, nerva rooms stop) or engage the emergency stop.",
            limitations="What the tools of a turn already did has their own rollback.",
        ),
        implementation="agents.core.room_discussion:scan",
    ),
    "repo.sync": _action(
        "repo.sync",
        "Pull and validate an externally triggered repository update.",
        required=("commit",),
        supports=("git", "test"),
        rollback=RollbackContract(
            mode="restore",
            description="Restore the recorded pre-sync commit.",
            limitations="Local changes after the sync require a separate reconciliation.",
        ),
        implementation="agents.core.plugins.oracle_bridge:OracleBridgePlugin._process_claude_commit",
    ),
    "admin.kill_switch": _action(
        "admin.kill_switch",
        "Engage the persisted action kill-switch for an authenticated scope.",
        required=("scope",),
        supports=("halt",),
        rollback=RollbackContract(
            mode="restore",
            description="Disengage through the admin-only recovery path.",
            limitations="Recovery requires an authenticated administrator.",
        ),
        implementation="agents.core.routers.security:kill_switch_set",
    ),
    "admin.capability_issue": _action(
        "admin.capability_issue",
        "Issue a bounded capability token to an authenticated operator.",
        required=("capabilities",),
        supports=("issue",),
        rollback=RollbackContract(
            mode="revoke",
            description="Revoke the issued capability token.",
            limitations="Already completed operations are not reversed by token revocation.",
        ),
        implementation="agents.core.routers.security:capabilities_issue",
    ),
    # H202 — the owner's roster. Every change is a numbered roster revision and nothing is
    # deleted, so each one is undone by its opposite change (agent_roster.py).
    "admin.agent_roster": _action(
        "admin.agent_roster",
        "Create, rename, retire or restore an agent in the owner's persisted roster.",
        required=("op", "target"),
        supports=("create", "rename", "retire", "restore"),
        rollback=RollbackContract(
            mode="compensate",
            description="Apply the opposite roster change: retire a created agent, restore "
                        "a retired one, rename back to the previous name.",
            limitations="A created agent's persona folder and versions stay after a retire; "
                        "nothing in the roster is ever deleted.",
        ),
        implementation="agents.core.routers.agents_api:_roster_change",
    ),
    # H372 — a provider's key pool. A removed key's value is gone from the hub, so only the
    # owner, who holds the key, can put it back.
    "admin.provider_key_pool": _action(
        "admin.provider_key_pool",
        "Add, remove, reset or reorder the API keys the hub uses for a model provider.",
        required=("op", "target"),
        supports=("add", "remove", "logout", "reset", "strategy"),
        rollback=RollbackContract(
            mode="compensate",
            description="Remove an added key, add a removed key again, or choose the previous strategy.",
            limitations="The hub keeps no copy of a removed key: the owner has to supply it again.",
        ),
        implementation="agents.core.routers.key_pools:_change",
    ),
    # H190 — maintenance the owner starts by hand. What can be undone differs by operation:
    # the Command Center says it for each one before the press.
    "admin.maintenance": _action(
        "admin.maintenance",
        "Close the open conversations, forget the owner's content, reset the long-term memory or "
        "rebuild the code index.",
        required=("op",),
        risk="irreversible_or_money",
        supports=("memory_clear", "forget", "memory_reset", "code_reindex"),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="A forget keeps one copy of the data beside the data folder, made before it "
                        "erases anything. A rebuilt index is rebuilt again.",
            limitations="A memory reset and what closing the conversations drops do not come back.",
        ),
        implementation="agents.core.routers._maintenance:refused_by_kernel",
    ),
    # H219 — where approved commands run. The choice is a setting, so the one before is set again.
    "admin.execution_target": _action(
        "admin.execution_target",
        "Choose the execution target of terminal commands, switch one off or on, set its limits, or end its container session.",
        required=("op", "target"),
        supports=("choose", "switch", "limits", "end_session"),
        rollback=RollbackContract(
            mode="compensate",
            description="Choose the target from before, switch it the other way, or set the limits from before.",
            limitations="A command that ran on another target meanwhile is not undone, and the files of a session do not come "
                        "back once they were removed with it.",
        ),
        implementation="agents.core.routers.environments:_change",
    ),
    "memory.forget": _action(
        "memory.forget",
        "Remove an owner-reviewed set of tracking and matching living memory records.",
        required=("id", "review", "ids", "tier_ids"),
        risk="irreversible_or_money",
        supports=("delete", "approve", "deny"),
        rollback=RollbackContract(
            mode="none",
            description="Cancel the request before approval. Completed removal has no undo.",
            limitations="Source chats, separate memory stores and backups remain.",
        ),
        implementation="agents.core.memory.removal:apply_approved",
    ),
    "kg.write": _action(
        "kg.write",
        "Apply an externally requested mutation to the governed knowledge graph.",
        required=("operation",),
        risk="reversible",
        supports=("create", "update", "delete"),
        rollback=RollbackContract(
            mode="restore",
            description="Restore the entity or relation from the audit snapshot.",
            limitations="Requires a complete pre-write audit snapshot.",
        ),
        implementation="agents.core.routers.memory_kg:kg_upsert_entity",
    ),
    "channel.reply": _action(
        "channel.reply",
        "Send a governed reply to a live channel inbox thread after approval.",
        required=("thread_id", "text"),
        risk="sensitive",
        supports=("reply", "send"),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject or cancel the queued draft before the approved send.",
            limitations="A delivered message cannot be recalled from the channel.",
        ),
        implementation="agents.core.channel_reply:ChannelReplyBroker.request",
        contract_ref="agents.core.channel_reply:CHANNEL_REPLY_CONTRACT",
    ),
    "skill.install": _action(
        "skill.install",
        "Install a verified acquired capability package after permanent owner approval.",
        required=("name", "package_hash", "receipt_hash"),
        risk="irreversible_or_money",
        supports=("propose", "install"),
        rollback=RollbackContract(
            mode="restore",
            description="Roll the acquired package back to its previous installed version.",
            limitations="A first install has no previous version; the package is disabled instead.",
        ),
        implementation="agents.core.acquisition.promotion:PromotionBroker.propose",
        contract_ref="agents.core.skills.marketplace:SKILL_INSTALL_CONTRACT",
    ),
    # H330 — every write of a skill's bytes (a batch's create/patch/file write, a migrated
    # related_skills entry, a bundle rewrite, an approved SKILL.md proposal, a generated
    # skill, the owner's promotion of one) crosses the kernel before anything moves.
    "skill.generation": _action(
        "skill.generation",
        "Write a skill's files: a batch operation, an approved proposal, a generated skill or "
        "its promotion to executable.",
        required=("action",),
        supports=("write", "patch", "generate", "approve"),
        rollback=RollbackContract(
            mode="restore",
            description="Put back the skill's previous folder from the batch archive the write "
                        "left beside it.",
            limitations="A created skill has no previous folder: it is archived instead. A "
                        "generated skill stays quarantined until the owner approves it.",
        ),
        implementation="agents.core.acquisition.promotion:make_skill_generation_kernel_gate",
        contract_ref="agents.core.skills.loader:SKILL_GENERATION_CONTRACT",
    ),
    "plugin.load": _action(
        "plugin.load",
        "Admit a signed model-provider package after permanent owner approval.",
        required=("provider_id", "artifact_id", "package_hash", "profile", "hooks", "sandbox"),
        risk="irreversible_or_money",
        supports=("promote", "execute"),
        rollback=RollbackContract(
            mode="cancel",
            description="Revoke the package and discard pending hook results before dispatch.",
            limitations="Already completed provider requests cannot be recalled.",
        ),
        implementation="agents.core.llm.providers.packages:ProviderPackageStore.promote",
        contract_ref="agents.core.llm.providers.admission_contract:PROVIDER_LOAD_CONTRACT",
    ),
    "provider.credential": _action(
        "provider.credential",
        "Write or delete one exact owner-managed signed provider credential.",
        required=("provider_id", "artifact_id", "package_hash", "operation"),
        risk="irreversible_or_money",
        supports=("write", "delete"),
        rollback=RollbackContract(
            mode="revoke",
            description="Delete the encrypted credential envelope.",
            limitations="A previously sent request cannot be recalled.",
        ),
        implementation="agents.core.llm.providers.install_service:ProviderInstallService.put_credential",
        contract_ref="agents.core.llm.providers.admission_contract:PROVIDER_CREDENTIAL_CONTRACT",
    ),
    "provider.selection": _action(
        "provider.selection",
        "Select or clear one exact owner-managed signed provider binding.",
        required=("provider_id", "artifact_id", "package_hash", "model", "operation"),
        risk="irreversible_or_money",
        supports=("select", "clear"),
        rollback=RollbackContract(
            mode="revoke",
            description="Clear the selected signed provider binding.",
            limitations="A previously sent request cannot be recalled.",
        ),
        implementation="agents.core.llm.providers.install_service:ProviderInstallService.select_provider",
        contract_ref="agents.core.llm.providers.admission_contract:PROVIDER_SELECTION_CONTRACT",
    ),
    "provider.custom_endpoint": _action(
        "provider.custom_endpoint",
        "Create or use one exact owner-managed named compatible endpoint.",
        required=("key", "base_url", "model", "operation"),
        risk="irreversible_or_money",
        supports=("create", "activate", "rename", "delete", "clear",
                  "credential_write", "credential_delete", "validate"),
        rollback=RollbackContract(
            mode="revoke",
            description="Clear the named custom endpoint choice.",
            limitations="A previously sent request cannot be recalled.",
        ),
        implementation="agents.core.llm.custom_endpoint_service:CustomEndpointService.activate",
        contract_ref="agents.core.llm.custom_endpoint_contract:CUSTOM_ENDPOINT_CONTRACT",
        verification="reality-v1:action-provider-custom_endpoint-owner-receipt-unavailable",
    ),
    "media.present": _action(
        "media.present",
        "Present content (media, webpage, camera, dashboard) on a registered output device.",
        required=("content", "target"),
        risk="reversible",
        supports=("play", "show", "announce"),
        rollback=RollbackContract(
            mode="restore",
            description="Replay the pre-present session snapshot (or stop to idle).",
            automatic=True,
            handler_ref="agents.core.media_director:MediaDirector.restore",
            limitations="Restores playback state only; a live announce cannot be unsaid.",
        ),
        implementation="agents.core.media_director:MediaDirector.present",
        contract_ref="agents.core.media_director:MEDIA_PRESENT_CONTRACT",
    ),
    "media.restore": _action(
        "media.restore",
        "Restore the pre-present media session (or stop the registered device to idle).",
        required=("device_id",),
        risk="reversible",
        supports=("restore", "stop"),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="Present the desired media state again through the governed facade.",
            limitations="An idle restore clears its snapshot; a later replay needs a new request.",
        ),
        implementation="agents.core.media_director:MediaDirector.restore",
    ),
    "desktop.step": _action(
        "desktop.step",
        "Perform one governed step through an isolated desktop host driver.",
        required=("action", "args"),
        risk="sensitive",
        supports=("observe", "mutate"),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="Use an application-specific compensating desktop action when available.",
            limitations="Host UI effects may be irreversible and require manual recovery.",
        ),
        implementation="agents.core.desktop_operator:DesktopActionExecutor.perform",
        contract_ref="agents.core.desktop_operator:DESKTOP_STEP_CONTRACT",
    ),
    "browser.step": _action(
        "browser.step",
        "Perform one mutating browser step through a governed, allowlisted driver.",
        required=("action", "args"),
        risk="sensitive",
        supports=("mutate",),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="Navigate back or re-submit the prior form state where the site allows it.",
            limitations=(
                "A submitted form, a sent message or a completed purchase cannot be "
                "undone by the browser; recovery is site-specific and often manual."
            ),
        ),
        implementation="agents.core.browser_kernel:BrowserActionExecutor.perform",
        contract_ref="agents.core.browser_kernel:BROWSER_STEP_CONTRACT",
    ),
    "permission.grant": _action(
        "permission.grant",
        "Widen one consent-ledger grant or apply one exact skill-switch request after human approval.",
        required=("surface", "key", "scope", "requested_by"),
        risk="sensitive",
        supports=("once", "session", "always"),
        rollback=RollbackContract(
            mode="revoke",
            description="Revoke the grant row; an applied skill switch must be disabled separately.",
            automatic=False,
            handler_ref="agents.core.permission_ledger:PermissionLedger.revoke",
            limitations="Revocation stops future grant use but cannot undo an action already taken; "
                        "an applied skill switch must be disabled separately.",
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
        contract_ref="agents.core.permission_ledger:PERMISSION_GRANT_CONTRACT",
    ),
    "checkpoint.restore": _action(
        "checkpoint.restore",
        "Restore one owner-selected file checkpoint after human approval and a fresh exact-target check.",
        required=("approved_task_id",),
        risk="reversible",
        supports=("restore",),
        rollback=RollbackContract(
            mode="restore",
            description="A successful restore captures a pre-restore undo snapshot when available.",
            automatic=False,
            handler_ref="agents.core.file_checkpoint_history:FileCheckpointHistory.restore",
            limitations="Instruction-sensitive restores require irreversible-tier approval; an undo snapshot is bounded by retention, and partial file/chat failure needs owner review.",
        ),
        implementation="agents.core.file_checkpoint_history:FileCheckpointHistory.restore",
    ),
    "checkpoint.maintenance": _action(
        "checkpoint.maintenance",
        "Prune or clear only owner-approved checkpoint index rows selected by a fresh scoped preview.",
        required=("approved_task_id", "action"),
        risk="irreversible_or_money",
        supports=("prune", "clear", "clear-legacy"),
        rollback=RollbackContract(
            mode="none",
            description="Deleted checkpoint index rows cannot be restored by this operation.",
            limitations="Maintenance is index-scoped; shared snapshot blobs are retained, so success does not promise full storage erasure or recovered blob bytes.",
        ),
        implementation="agents.core.checkpoint_maintenance:CheckpointMaintenance.apply",
    ),
    "terminal.exec": _action(
        "terminal.exec",
        "Run one governed shell command on the host inside an approved working root.",
        required=("argv", "cwd", "approved_task_id"),
        risk="irreversible_or_money",
        supports=("execute",),
        rollback=RollbackContract(
            mode="none",
            description="A completed process cannot be undone; recovery is the owner's, per command.",
            limitations="The hardline denylist and the durable approval floor are the only guards before execution.",
        ),
        implementation="agents.core.environments.execution:GovernedTargetRunner.run",
        contract_ref="agents.core.environments.terminal_contract:TERMINAL_EXEC_CONTRACT",
    ),
    "hook.exec": _action(
        "hook.exec",
        "Run one owner-approved hook program on an agent event, argv fixed, the event as JSON on stdin.",
        required=("hook_id", "event", "argv_sha256", "binding_sha256", "approved_task_id"),
        risk="irreversible_or_money",
        supports=("execute",),
        rollback=RollbackContract(
            mode="disable",
            description="Switch the hook off (or remove it) to stop future runs.",
            handler_ref="agents.core.hooks.store:disable",
            limitations="A finished run cannot be undone; switching a hook off does not stop a run already started.",
        ),
        implementation="agents.core.hooks.runner:run_hook",
        contract_ref="agents.core.hooks.store:HOOK_EXEC_CONTRACT",
    ),
    "file.write": _action(
        "file.write",
        "Write or delete one file inside the owner's declared file roots, under a byte cap.",
        required=("path", "op"),
        risk="sensitive",
        supports=("write", "delete"),
        rollback=RollbackContract(
            mode="restore",
            description="Restore the pre-write bytes from the snapshot taken before the write.",
            automatic=False,
            handler_ref="agents.core.file_tools:restore_snapshot",
            limitations="A snapshot older than its retention window is pruned; a create has no previous bytes to restore.",
        ),
        implementation="agents.core.file_tools:FileTools.write_file",
        contract_ref="agents.core.file_tools:FILE_WRITE_CONTRACT",
    ),
    "model.pull": _action(
        "model.pull",
        "Pull a hardware-tiered local model into the loopback Ollama store, under a size cap.",
        required=("model",),
        risk="reversible",
        supports=("execute",),
        rollback=RollbackContract(
            mode="compensate",
            description="Delete the pulled model from the local Ollama store (ollama rm); disk is reclaimed.",
            automatic=False,
            handler_ref="agents.core.llm.model_setup:ollama_delete",
            limitations="Bandwidth already spent is not recoverable; a partial blob is removed by Ollama's own cleanup.",
        ),
        implementation="agents.core.llm.model_setup:ModelSetupService.handle_pull",
        contract_ref="agents.core.llm.model_setup:MODEL_PULL_CONTRACT",
    ),
    "report.export": _action(
        "report.export",
        "Write the redacted day report, or a conversation saved with /save, to the owner's reports directory as JSON or HTML.",
        required=("date", "format", "path"),
        risk="sensitive",
        supports=("json", "html"),
        rollback=RollbackContract(
            mode="restore",
            description="Delete the exported file; the report itself is rebuilt on demand from the intent log.",
            limitations="A copy the owner moved or shared before deletion is outside Nerva's reach.",
        ),
        implementation="agents.core.day_report:DayReportExporter.export",
        contract_ref="agents.core.day_report:EXPORT_CONTRACT",
    ),
    "settings.voice_command": CapabilityManifest(
        id="action:settings.voice_command",
        description="Install one recorded speech command only after tier-three human acceptance.",
        inputs={
            "type": "object",
            "required": ["side", "argv", "fingerprint", "exe_identity", "bound",
                         "before_fingerprint", "preview"],
            "additionalProperties": True,
        },
        risk="irreversible_or_money",
        requires=("action-kernel", "human-approval", "recorded-request"),
        supports=("register",),
        verification=action_verification_ref("settings.voice_command"),
        rollback=RollbackContract(
            mode="revoke",
            description="Clear the approved command to stop future invocations.",
            handler_ref="agents.core.voice.command_settings:clear",
            limitations="Already executed effects are not undone; clearing does not stop an already running command.",
        ),
        confidence=0.0,
        implementation="agents.core.voice.command_settings:apply_approved",
        action_kind="settings.voice_command",
    ),
    "hub.update": CapabilityManifest(
        id="action:hub.update",
        description="Apply one recorded, trusted, pinned hub update after tier-three human acceptance.",
        inputs={
            "type": "object",
            "required": ["operation", "from", "to", "target_ref", "tag", "dirty_policy",
                         "from_version", "to_version", "dependencies_changed", "migrations",
                         "signer", "preview"],
            "additionalProperties": True,
        },
        risk="irreversible_or_money",
        requires=("action-kernel", "human-approval", "recorded-request", "trusted-target",
                  "verified-backup"),
        supports=("fast_forward",),
        verification=action_verification_ref("hub.update"),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="The restarted hub attempts automatic checkout rollback when verification fails.",
            automatic=True,
            handler_ref="agents.core.hub_update_apply:on_boot",
            limitations="Automatic rollback cannot run when the new code prevents the boot guard from starting; "
                        "data and dependency recovery can be incomplete. A later owner rollback needs a separate card.",
        ),
        confidence=0.0,
        implementation="agents.core.hub_update_apply:apply_approved",
        action_kind="hub.update",
    ),
    "hub.restart": CapabilityManifest(
        id="action:hub.restart",
        description="Arm one owner-approved hub restart after the current work drains.",
        inputs={
            "type": "object",
            "required": ["operation", "requester", "risk_tier", "reversible",
                         "preview", "source_ticket"],
            "additionalProperties": False,
        },
        risk="irreversible_or_money",
        requires=("action-kernel", "human-approval", "original-owner-request",
                  "signed-completion", "bounded-drain"),
        supports=("owner_telegram_dm",),
        verification=action_verification_ref("hub.restart"),
        rollback=RollbackContract(
            mode="none",
            description="An already requested process stop cannot be rolled back.",
            automatic=False,
            limitations="Completion attests the queued intent, not a successful service restart or notice.",
        ),
        confidence=0.0,
        implementation="agents.core.hub_restart_apply:apply_approved",
        action_kind="hub.restart",
    ),
    "goal.approve": _action(
        "goal.approve",
        "Ask the owner to approve one bounded goal for a company-mode work run.",
        required=("title", "scope_kinds", "budget", "deadline_at", "stop_conditions", "checks"),
        risk="sensitive",
        supports=("propose",),
        rollback=RollbackContract(
            mode="cancel",
            description="Stop the run the goal opened; the goal itself becomes inert.",
            automatic=False,
            handler_ref="agents.core.autonomy.work_runs:WorkRunLedger.request_stop",
            limitations="Steps the run already took are not undone by stopping it; each had its own rollback.",
        ),
        implementation="agents.core.autonomy.goal_contract:propose",
        contract_ref="agents.core.autonomy.goal_contract:SCHEMA",
    ),
    **{
        _kind: _action(
            _kind,
            f"Run a read-only {_kind} autonomy task through configured websearch network egress.",
            risk="read_only",
            supports=("search",),
            rollback=RollbackContract(
                mode="cancel",
                description=f"Reject a blocked {_kind} task before websearch dispatch.",
                limitations="Approved or running work has no guaranteed cancellation after dispatch.",
            ),
            implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
        )
        for _kind in ("search", "monitor", "scan", "lookup", "check")
    },
    **{
        _kind: _action(
            _kind,
            f"Run a governed {_kind} autonomy task through the coordinator LLM executor.",
            risk="read_only",
            supports=("execute",),
            rollback=RollbackContract(
                mode="cancel",
                description=f"Reject or cancel a queued {_kind} task before worker execution.",
                limitations="Completed synthesis output is recorded in the task result.",
            ),
            implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
        )
        for _kind in (
            "summarize",
            "analyze",
            "review",
            "draft",
            "plan",
            "prepare",
            "note",
            "reminder",
            "memory_write",
            "calendar_event",
        )
    },
    "prompt_optimization": _action(
        "prompt_optimization",
        "Record approval of a private prompt proposal. Saving a version requires a separate manual commit.",
        supports=("review",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject the proposal while it is waiting for review.",
            limitations="Approval leaves the active prompt unchanged. A manual commit records a separate version.",
        ),
        implementation="agents.core.autonomy_coordinator:ack_learning_proposal",
    ),
    "agent_promotion": _action(
        "agent_promotion",
        "Record approval of a promotion proposal. Activate the agent separately in Learning.",
        supports=("review",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject the proposal while it is waiting for review.",
            limitations="Approval records a decision. Activation is a separate action.",
        ),
        implementation="agents.core.autonomy_coordinator:ack_learning_proposal",
    ),
    **{
        _kind: _action(
            _kind,
            f"Record {_notice} for the owner. Running it does nothing else.",
            risk="read_only",
            supports=("record",),
            rollback=RollbackContract(
                mode="none",
                description="A notice changes nothing but its own row, so there is nothing to roll back.",
            ),
            implementation="agents.core.autonomy_coordinator:record_notice",
        )
        for _kind, _notice in (
            ("monitor.alert", "a health or personal event alert"),
            ("monitor.recovery", "that an alerted condition cleared"),
            ("monitor.log_spike", "a burst of errors or a new error code in the log"),
            ("monitor.log_trend", "the hourly log trend"),
            ("monitor.log_daily", "the daily log digest"),
            ("tech_scout.finding", "a web result found by the technology scout"),
        )
    },
    "ambient.decision": _action(
        "ambient.decision",
        "Show the owner what an ambient monitor noticed. Running it does nothing else.",
        risk="read_only",
        supports=("record",),
        rollback=RollbackContract(
            mode="none",
            description="The card changes nothing but its own row, so there is nothing to roll back.",
        ),
        implementation="agents.core.ambient.execution:register_ambient_refusal_handlers",
    ),
    "ambient.action": _action(
        "ambient.action",
        "Run the action the owner bound to an ambient monitor. The hub refuses it while none is bound.",
        rollback=RollbackContract(
            mode="none",
            description="The hub binds no silent action, so an accepted row is refused and nothing changes.",
        ),
        implementation="agents.core.ambient.execution:register_ambient_refusal_handlers",
    ),
    "create_task": _action(
        "create_task",
        "Create one task from a meeting's action item in Todoist or Notion, after a person accepts.",
        required=("system", "text"),
        supports=("create",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject the card to create nothing.",
            limitations="A task already created is deleted by hand in Todoist or Notion.",
        ),
        implementation="agents.core.writeback:WriteBackBroker.execute",
    ),
    **{
        _kind: _action(
            _kind,
            f"Ask for one cloud {_kind.partition('.')[2]}. No provider makes one from this card yet, "
            "so an accepted card generates and pays nothing.",
            required=("kind", "prompt"),
            supports=("propose",),
            rollback=RollbackContract(
                mode="none",
                description="An accepted card is refused with the reason, so there is nothing to roll back.",
            ),
            implementation="agents.core.media_gen:refuse_without_a_maker",
        )
        for _kind in ("media.image", "media.thumbnail")
    },
    "media.video": _action(
        "media.video",
        "Join the pictures and clips of a storyboard into one video on this computer. A card that asks a "
        "cloud provider for a video is refused: no provider makes one from it, and nothing is paid.",
        supports=("propose", "render"),
        rollback=RollbackContract(
            mode="none",
            description="The video is a new local file beside its pictures and clips; none of them is changed.",
        ),
        implementation="agents.core.creative.render_job:RenderJobs.run",
    ),
    "a2a.task": _action(
        "a2a.task",
        "Let an agent of this hub answer a task that another agent sent, as a guest from outside.",
        required=("inbox_id", "peer_id", "text"),
        supports=("a2a",),
        rollback=RollbackContract(
            mode="none",
            description="Stop the answer while it is written, or suspend the peer.",
            limitations="An answer that the peer has fetched cannot be taken back.",
        ),
        implementation="agents.core.a2a_tasks:A2ATasks.execute",
    ),
    "roompeer.invite": _action(
        "roompeer.invite",
        "Let one member on another machine be invited into a room, with the listed tools.",
        required=("invite_id", "room_id", "member_id", "policy", "target_url", "terms"),
        supports=("invite",),
        rollback=RollbackContract(
            mode="revoke",
            description="Revoke the member; its waiting cards are withdrawn.",
            limitations="Calls that already ran keep their effects.",
        ),
        implementation="agents.core.room_peers:RoomPeerService.approve_invitation",
    ),
    "roompeer.confirm": _action(
        "roompeer.confirm",
        "Activate a room member after a person compared the fingerprint of its machine's key.",
        required=("membership_id", "key_fingerprint"),
        supports=("confirm",),
        rollback=RollbackContract(
            mode="revoke",
            description="Revoke the member; its waiting cards are withdrawn.",
            limitations="Calls that already ran keep their effects.",
        ),
        implementation="agents.core.room_peers:RoomPeerService.confirm_member",
    ),
    "roompeer.call": _action(
        "roompeer.call",
        "Run one tool for a room member on another machine, with that member's arguments.",
        required=("membership_id", "tool", "args", "pd"),
        supports=("tool-rpc",),
        rollback=RollbackContract(
            mode="implementation_specific",
            description="Use the rollback declared by the selected tool.",
            limitations="The action is not reversible when the tool declares no rollback.",
        ),
        implementation="agents.core.room_peers:RoomPeerService.execute",
    ),
    # DRA-59 — the owner's own requests that cannot be undone (``autonomy/irreversible.py``).
    **{
        _kind: CapabilityManifest(
            id=f"action:{_kind}",
            description=_what,
            inputs={"type": "object", "required": [*_required, "preview"], "additionalProperties": True},
            risk="irreversible_or_money",
            requires=("action-kernel", "human-approval", "recorded-request"),
            supports=(_verb,),
            verification=action_verification_ref(_kind),
            rollback=RollbackContract(mode=_mode, description=_undo),
            confidence=0.0,
            implementation=_apply,
            action_kind=_kind,
        )
        for _kind, _verb, _apply, _required, _mode, _undo, _what in (
            ("backup.restore", "restore", "agents.core.backup:apply_approved",
             ("name", "bytes", "mtime", "sha256", "replace_credentials"), "restore",
             "A rollback snapshot of the current state is taken first; restoring it needs a card of its own.",
             "Stage one recorded backup over the live data after a person accepts; a hub restart applies it."),
            ("extensions.install", "install", "agents.core.extensions.submission:apply_approved",
             ("proposal_id", "package_hash", "receipt_hash", "source_sha256"), "revoke",
             "An installed extension runs only with the owner's separate consent, which can be revoked.",
             "Install one verified extension package after a person accepts it."),
            ("extensions.source_add", "register", "agents.core.extensions.catalog:apply_approved",
             ("source", "url", "commit", "index_sha256"), "revoke",
             "Remove the source. Extensions already installed from it stay.",
             "List the extensions of one repository at one commit after a person accepts."),
            ("files.delete", "delete", "agents.core.file_browser:apply_approved",
             ("op", "root_id", "root_path", "path", "target"), "none",
             "Decline the card to keep the file. A completed delete has no undo.",
             "Delete one unchanged file, link or empty folder from an approved folder after a person accepts."),
            ("files.move", "move", "agents.core.file_browser:apply_approved",
             ("op", "root_id", "root_path", "path", "source", "dest_root_id", "dest_root_path", "dest_path",
              "new_name"), "compensate",
             "Move it back; that needs a card of its own. A replaced file is in the trash until it is emptied.",
             "Move one unchanged file or folder to another approved folder after a person accepts."),
            ("files.rename", "rename", "agents.core.file_browser:apply_approved",
             ("op", "root_id", "root_path", "path", "new_name", "target"), "compensate",
             "Rename it back; that needs a card of its own.",
             "Rename one unchanged file or folder in its approved folder after a person accepts."),
            ("files.trash", "trash", "agents.core.file_browser:apply_approved",
             ("op", "root_id", "root_path", "path", "source"), "restore",
             "Put it back from the trash of the computer, until the trash is emptied.",
             "Move one unchanged file or folder to the trash of the computer after a person accepts."),
            ("hooks.define", "register", "agents.core.hooks.store:apply_approved",
             ("hook_id", "event", "argv", "files"), "disable",
             "Turn the hook off or remove it. What its past runs did is not undone.",
             "Activate one owner hook with its exact command and files after a person accepts."),
            ("hub.update_channel", "register", "agents.core.hub_update_apply:apply_approved",
             ("remote", "branch"), "compensate",
             "Choose the earlier branch again; that needs a card of its own.",
             "Set which branch hub updates come from, after a person accepts. It changes no code by itself."),
            ("hub.update_rollback", "rollback", "agents.core.hub_update_apply:apply_approved",
             ("from", "to", "backup", "restore_data"), "none",
             "Update again to return to the newer code. Data written since the update is not kept "
             "when the card restores the earlier backup.",
             "Move the hub back to the commit before its last verified update after a person accepts."),
            ("hub.update_trust", "register", "agents.core.hub_update_apply:apply_approved",
             ("trust", "trust_sha256"), "compensate",
             "Pin the earlier trust again; that needs a card of its own.",
             "Set which signing keys, or which one commit, a hub update may apply, after a person accepts."),
            ("lsp.install", "install", "agents.core.codeintel.lsp.install:apply_approved",
             ("server", "packages", "registry", "target", "commands"), "disable",
             "Turn the language server off. The downloaded packages stay in the tools folder.",
             "Install one language server at its pinned versions after a person accepts."),
            ("session.purge", "delete", "agents.core.session_prune:apply_approved",
             ("set_id", "copies", "copies_sha256"), "none",
             "Decline the card to keep the copies. After they are erased the chats cannot come back.",
             "Erase the kept copies of one delete of chats after a person accepts."),
            ("settings.retention", "update", "agents.core.retention:apply_approved",
             ("values", "before"), "none",
             "Longer retention can be set again, but data a sweep has deleted does not come back.",
             "Let retention delete deeper, as far as the card shows, after a person accepts."),
            ("skills.publish", "publish", "agents.core.skills.remote_publish:apply_approved",
             ("publication", "action", "repo", "base", "target"), "compensate",
             "Take the publication back: close its pull request, or open one that restores the earlier "
             "folder. Each needs a card of its own. Who has read the files keeps them.",
             "Open or close one pull request with an approved skill package after a person accepts."),
            ("skills.publish_target", "register", "agents.core.skills.publish_targets:apply_target",
             ("target_id", "repo", "base", "path", "key_name"), "revoke",
             "Remove the target. Pull requests already opened there stay.",
             "Allow skills to be published to one GitHub repository after a person accepts."),
            ("skills.tap_add", "register", "agents.core.skills.taps:apply_approved",
             ("tap_id", "source_url", "trust"), "revoke",
             "Remove the source. Skills already installed from it stay.",
             "Trust one skill source (a repository at a commit, or a website or registry at the sha256 of what it "
             "served) after a person accepts."),
            ("system.uninstall", "delete", "agents.core.uninstall_app:apply_approved",
             ("mode", "target", "removes", "list_id"), "none",
             "Decline the card to keep Nerva. Afterwards it can only be installed again; erased data comes back "
             "from the encrypted safety copy made first.",
             "Remove the desktop app, or the installed program with or without the data, exactly as listed, "
             "after a person accepts."),
            ("ui_plugins.install", "install", "agents.core.ui_plugins.store:apply_approved",
             ("plugin", "version", "package_sha256", "source", "reads", "actions", "replaces_sha256"), "revoke",
             "Turn the plugin off or remove it with its files, at once.",
             "Install the reviewed files of one UI plugin, shown in a sealed frame, after a person accepts."),
            ("git.action", "git", "agents.core.git_actions:apply_approved",
             ("action", "repo", "digest", "receipt"), "restore",
             "Each action leaves a receipt whose undo restores the files, the branch or the remote's branch, or closes the "
             "pull request, while nothing moved since.",
             "Discard changes, commit, push or open a pull request exactly as shown, after a person accepts."),
        )
    },
    "restart_service": _action(
        "restart_service",
        "Run a governed RemediationRunner service restart for an allowlisted local service.",
        risk="reversible",
        supports=("execute",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject a blocked service-restart task before remediation dispatch.",
            limitations="Once the service restart runs, state reflects the restarted service.",
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
    ),
    "email_send": _action(
        "email_send",
        "Send a governed outbound email message after explicit owner approval.",
        required=("to", "subject", "body"),
        risk="irreversible_or_money",
        supports=("send",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject or cancel the queued email before SMTP or provider transmission.",
            limitations="Once transmitted to the mail provider, an email cannot be recalled.",
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
    ),
    "message": _action(
        "message",
        "Send a governed outbound message to a configured recipient after explicit approval.",
        required=("to", "text"),
        risk="irreversible_or_money",
        supports=("send",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject or cancel the queued message before channel delivery.",
            limitations="Once delivered to the remote recipient, a message cannot be unsent.",
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
    ),
    "channel_send": _action(
        "channel_send",
        "Send a governed outbound reply or notification through a configured messaging channel.",
        required=("channel", "text"),
        risk="irreversible_or_money",
        supports=("send",),
        rollback=RollbackContract(
            mode="cancel",
            description="Reject or cancel the queued channel message before adapter dispatch.",
            limitations="Once accepted by the external messaging transport, delivery cannot be undone.",
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
    ),
    "skill_install": _action(
        "skill_install",
        "Install or promote an external skill bundle into the owner's skills directory after approval.",
        required=("name",),
        risk="sensitive",
        supports=("install",),
        rollback=RollbackContract(
            mode="disable",
            description="Disable or delete the installed skill from the owner's skills directory.",
            limitations="Effects of turns that already ran with the skill are not automatically undone.",
        ),
        implementation="agents.core.autonomy_coordinator:AutonomyCoordinator.build_executor",
    ),
}


def manifest_for_action(kind: str) -> CapabilityManifest | None:
    """Resolve a concrete action kind using the action-auth exact/wildcard rules."""
    exact = ACTION_CAPABILITY_MANIFESTS.get(kind)
    if exact is not None:
        return exact
    for pattern, manifest in ACTION_CAPABILITY_MANIFESTS.items():
        if pattern.endswith(".*") and kind.startswith(pattern[:-1]):
            return manifest
    return None


def plugin_capability_manifest(plugin: Any) -> CapabilityManifest:
    """Derive executable metadata without duplicating plugin network policy."""
    network = getattr(getattr(plugin, "network_access", None), "value", "none")
    data_scope = getattr(getattr(plugin, "data_scope", None), "value", "local_only")
    plugin_id = str(getattr(plugin, "id", "")).strip()
    # Network/data scope cannot prove an operation is read-only: a NONE/LAN plugin
    # may still restart a service or actuate a device.  Stay conservative until a
    # future native manifest explicitly earns a lower tier.
    risk = "sensitive"
    domains = tuple(str(item) for item in (getattr(plugin, "allowed_domains", None) or ()))
    requires = ("plugin.enabled", f"network:{network}", f"data:{data_scope}") + tuple(
        f"domain:{domain}" for domain in domains
    )
    return CapabilityManifest(
        id=f"plugin:{plugin_id}",
        description=str(getattr(plugin, "description", "")).strip(),
        inputs={"type": "object", "additionalProperties": True},
        risk=risk,
        requires=requires,
        supports=("plugin-call", f"egress:{network}"),
        verification=plugin_verification_ref(plugin_id),
        rollback=RollbackContract(
            mode="disable",
            description=f"Disable plugin {plugin_id}.",
            limitations="Disabling prevents future calls but cannot undo completed external effects.",
        ),
        confidence=0.0,
        implementation=f"agents.core.plugin_gate:BUILTIN_PLUGINS[{plugin_id}]",
    )

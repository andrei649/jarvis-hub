"""registry.py — the action-auth mediation registry (ORIZONT-24 Gate K seed).

Routes have a runtime registry (``app.routes``) that ``test_route_auth_matrix``
introspects; privileged **actions** do not. So their kinds are read from the source
(``tests/support/task_kind_producers.py``: every ``Action``, queue intake, gated tool and
executor handler of the program), and their *classification* is curated + snapshotted:

  * a kind the source names that is in neither ``ACTION_REGISTRY`` nor
    ``UNREGISTERED_KINDS`` fails ``tests/test_action_auth_matrix.py`` by name. A kind chosen at
    run time needs an entry in ``tests/support/action_kind_accounts.py``.
  * ``ACTION_REGISTRY`` pins each kind to a ``Mediation`` state, snapshotted in
    ``tests/_snapshots/action_auth.json`` and gated by ``tests/test_action_auth_matrix.py``.

As waves K1→K4 land, entries move ``PENDING_KERNEL → KERNEL``; the honest-pending
test makes that shrinkage CI-visible (the SEC-3 → empty-``PENDING_GUARD`` discipline).
"""

from __future__ import annotations

from enum import StrEnum


class Mediation(StrEnum):
    KERNEL = "kernel"                  # routed through kernel.authorize
    INTENTIONALLY_DIRECT = "direct"    # safe by design — never needs the kernel
    PENDING_KERNEL = "pending"         # not-yet-migrated; the shrinking debt set


# Curated classification. Wave-1 wires the 4 TaskQueue-backed brokers below;
# everything else is PENDING_KERNEL until its wave lands (see the design spec's
# migration order: brokers → plugin egress → MCP+KG → admin routes).
ACTION_REGISTRY: dict[str, Mediation] = {
    "hermes.runtime": Mediation.KERNEL,
    "kanban.worker": Mediation.KERNEL,
    # The autonomy research handler reads through configured websearch egress.
    # Its exact task kind needs persisted kernel authority before dispatch;
    # related/prefixed kinds remain unclassified until their effects are audited.
    "research": Mediation.KERNEL,
    # Wave 1 — kernel-mediated.
    "node.dispatch": Mediation.KERNEL,
    "call.outbound": Mediation.KERNEL,
    # G14 — a message to an A2A peer sends the owner's text off the box. The outbound
    # runtime asks the kernel at send time (a DENY — halt, budget, loop — refuses it) after
    # the owner approved the gated tool call; its egress also crosses plugin.egress.
    "a2a.outbound": Mediation.KERNEL,
    "social.*": Mediation.KERNEL,
    "writeback.*": Mediation.KERNEL,
    # Payment micro-wave — admissible requests routed through kernel.authorize
    # (a DENY blocks before the payment becomes pending; PaymentBroker carries a
    # `kernel` hook, bound in web.py via kernel.binding.make_action_kernel).
    "payment": Mediation.KERNEL,
    # Wave 2 — policy-passing plugin egress is mediated by the kernel via an injected
    # hook in http_client (a DENY blocks otherwise-allowed egress: kill-switch / budget /
    # loop). The B3 strict-egress-downgrade audit landed earlier; this is the routing half.
    "plugin.egress": Mediation.KERNEL,
    # Wave 3 (in progress) — MCP mutating tools route through kernel.authorize after
    # the per-identity gate (a DENY blocks the write: kill-switch / budget / loop). A write
    # on a connected MCP server crosses under it too, at the ask and at the run (H321).
    "mcp.mutating": Mediation.KERNEL,
    # Owner-authorized local-model autonomy. Chat/MCP start-load-unload requests
    # fail closed unless the kernel is enabled and explicitly GRANTs this
    # reversible host effect; identity/contract/audit gates wrap the same call.
    "host.control": Mediation.KERNEL,
    # Wave 3 — a gated Tool-RPC call is mediated by the kernel before it can enqueue
    # an approval task (a DENY blocks it: kill-switch / budget / loop).
    "tool.rpc": Mediation.KERNEL,
    # H460/H578 — every /loop wakeup crosses the kernel before its turn runs (kill
    # switch, plan mode, approval mode, the loop's own budget); a denial pauses the loop.
    "session.loop_tick": Mediation.KERNEL,
    "session.board_wake": Mediation.KERNEL,      # H472: a finished card wakes the chat that asked
    "room.discussion_turn": Mediation.KERNEL,    # H656: each turn the hub gives an agent of a room
    # R1 residual hardening — an external GitHub trigger asking Oracle to pull/rebase
    # and run tests is host execution. It is default-refused when the kernel is off,
    # and when enabled it crosses kernel.authorize before any git/pytest subprocess.
    "repo.sync": Mediation.KERNEL,
    # Wave 4a/4b — admin escalations cross the kernel front door (in addition to admin_guard):
    # engaging a halt and minting a capability are mediated; a capability token is now
    # MANDATORY (kernel.TOKEN_MANDATORY_KINDS) — the router mints one for an already-
    # admin_guard-authenticated caller when none is presented, so the kernel's real
    # capability nucleus runs instead of tolerating an empty token. (Disengage is NOT
    # mediated — it must always be able to release a halt.)
    "admin.kill_switch": Mediation.KERNEL,
    "admin.capability_issue": Mediation.KERNEL,
    # H202 — the owner's roster: creating, renaming, retiring or restoring an agent changes
    # who answers, so each crosses the kernel (in addition to admin_guard) through the same
    # admin helper: a halt or a refused token denies it before the roster is touched.
    "admin.agent_roster": Mediation.KERNEL,
    # H372 — the owner's provider key pools: adding or removing an inference key changes which
    # account the hub acts as, so each change crosses the kernel through the same admin helper
    # before the encrypted store is written. The payload never holds the key.
    "admin.provider_key_pool": Mediation.KERNEL,
    # H190 — the owner's maintenance operations that had only the admin guard before them:
    # closing the open conversations, "forget me", a reset of the long-term memory and a
    # rebuild of the code index. Each asks through the same admin helper before it starts.
    "admin.maintenance": Mediation.KERNEL,
    # H219/H280 — where approved terminal commands run and what they may use: choosing an execution
    # target, switching one, setting its limits or ending its session crosses the kernel through the
    # same admin helper before anything is changed.
    "admin.execution_target": Mediation.KERNEL,
    # Wave 3/4b — externally-driven KG writes (the /api/kg/* mutating HTTP handlers) are
    # mediated with a MANDATORY capability token (kernel.TOKEN_MANDATORY_KINDS); the
    # high-frequency *internal* ingestion path (incremental.ingest from
    # _record_interactions, seed_graph, reflection) writes graph methods directly and is
    # NOT gated (a halt must not freeze per-turn memory). Memory.remember (vector write)
    # and /consolidate (plan-only) are outside this KG write scope.
    "kg.write": Mediation.KERNEL,
    # Reviewed tracking and living memory removal has its own irreversible approval.
    "memory.forget": Mediation.KERNEL,
    # H218: erasing the kept copies of deleted chats, after which they cannot come back.
    "session.purge": Mediation.KERNEL,
    # ORIZONT 29 wave 1 — the Media Director's present() capability is mediated at
    # the CapabilityActionAPI facade (reversible tier; contract-gated before the
    # kernel; NullMediaDriver default until the owner wires real device drivers).
    "media.present": Mediation.KERNEL,
    # Restore can stop playback or replay a previous session, so it is a distinct
    # privileged action and crosses the same facade/kernel boundary as present().
    "media.restore": Mediation.KERNEL,
    # ORIZONT 28 — any optional real desktop host driver crosses the unified
    # action facade immediately before actuation. Null/manual offline drivers
    # keep their legacy direct path; a requires_kernel driver cannot use it.
    "desktop.step": Mediation.KERNEL,
    # A mutating browser step is a governed step on the owner's machine, and it
    # was the one that never crossed here: the allowlist stops it going somewhere
    # it should not, and the approval queue stops it happening unasked, but only
    # the kernel applies the kill switch, taint escalation and the policy floor.
    # A plan assembled from a page the agent just read is precisely the case that
    # has to be forced back to ASK, and the browser's own queue cannot know that.
    "browser.step": Mediation.KERNEL,
    # Safe Comms — a governed reply to a live channel inbox thread crosses the
    # kernel at request time (ChannelReplyBroker); a GRANT lifts the draft from
    # ask→act, a DENY refuses before the approval queue sees it (GAP-3).
    "channel.reply": Mediation.KERNEL,
    # ORIZONT 32 — installing an acquired capability crosses the kernel before a
    # PromotionProposal exists (make_skill_install_kernel_gate); even a kernel
    # GRANT cannot bypass the permanent owner-approval floor (GAP-3).
    "skill.install": Mediation.KERNEL,
    # H330 — every write of a skill's bytes crosses the kernel before they move: a skill
    # batch's create/patch/file write/related_skills migration/bundle rewrite, an approved
    # SKILL.md proposal, a generated (quarantined) skill, and the owner's promotion of one
    # to executable (approve_generated_skill), which until now was admin_guard'd only.
    # The skill.generation contract, the CDX-8 quarantine and the owner's approval stay
    # around it (make_skill_generation_kernel_gate).
    "skill.generation": Mediation.KERNEL,
    "plugin.load": Mediation.KERNEL,
    "provider.credential": Mediation.KERNEL,
    "provider.selection": Mediation.KERNEL,
    "provider.custom_endpoint": Mediation.KERNEL,
    # 1.1.0 operator wave — widening what Nerva may touch is itself a privileged
    # act: the consent ledger crosses the kernel at request time and the grant is
    # written only from the approved task's execution (never by the requester).
    "permission.grant": Mediation.KERNEL,
    # Governed host shell. The hardline denylist and TERMINAL_EXEC_CONTRACT run
    # first; a durable accepted task is required before any process exists, and
    # the irreversible tier keeps this at the approval QUEUE floor.
    "terminal.exec": Mediation.KERNEL,
    # G17 owner hooks: each run of an owner-approved hook program crosses the kernel.
    # It is granted only through the receipt of the human-accepted ``hooks.define``
    # task that activated that exact hook (argv + file digests), never by policy alone.
    "hook.exec": Mediation.KERNEL,
    # Owner checkpoint effects still require an exact human task at the producer
    # and executor; this classification makes their kernel crossing visible.
    "checkpoint.restore": Mediation.KERNEL,
    "checkpoint.maintenance": Mediation.KERNEL,
    # A governed file write/delete crosses the kernel before the bytes move; the
    # previous bytes are snapshotted so the rollback contract is real.
    "file.write": Mediation.KERNEL,
    # Pulling a local model is reversible (ollama rm) but spends disk and
    # bandwidth on the owner's box, so it crosses the facade like any actuation.
    "model.pull": Mediation.KERNEL,
    # Writing the redacted day report to disk leaves the process, so the export
    # crosses the kernel before the file is created; a QUEUE refuses it outright.
    "report.export": Mediation.KERNEL,
    # E5.0 company mode — approving a goal authorises a night of work, which is
    # capability growth in the same sense as widening a permission. Each step the
    # run later takes crosses the kernel again on its own; this hop is about the
    # decision to spend the night at all, and a DENY refuses it before the
    # decision inbox ever sees the card.
    "goal.approve": Mediation.KERNEL,
    # Owner-approved resident speech commands widen host-exec capability. Strict
    # intake persists kernel evidence; irreversible policy still requires a human.
    "settings.voice_command": Mediation.KERNEL,
    # H084/H624 — the recorded hub update card enters the signed queue only
    # after an exact Kernel decision. The tier-three human floor remains.
    "hub.update": Mediation.KERNEL,
    "hub.restart": Mediation.KERNEL,
    # DRA-59 — exact coordinator task kinds (`build_executor`) mediated under
    # JARVIS_TASK_MEDIATION=enforce; unknown/suffixed kinds stay unclassified.
    "search": Mediation.KERNEL,
    "monitor": Mediation.KERNEL,
    "scan": Mediation.KERNEL,
    "lookup": Mediation.KERNEL,
    "check": Mediation.KERNEL,
    "summarize": Mediation.KERNEL,
    "analyze": Mediation.KERNEL,
    "review": Mediation.KERNEL,
    "draft": Mediation.KERNEL,
    "plan": Mediation.KERNEL,
    "prepare": Mediation.KERNEL,
    "note": Mediation.KERNEL,
    "reminder": Mediation.KERNEL,
    "memory_write": Mediation.KERNEL,
    "prompt_optimization": Mediation.KERNEL,
    "agent_promotion": Mediation.KERNEL,
    "calendar_event": Mediation.KERNEL,
    "restart_service": Mediation.KERNEL,
    "email_send": Mediation.KERNEL,
    "message": Mediation.KERNEL,
    "channel_send": Mediation.KERNEL,
    "skill_install": Mediation.KERNEL,
    # DRA-59 — the notices the hub files on its own: health alerts and recoveries, the log
    # scans, the technology scout. Exact kinds; their handler only records them
    # (``autonomy_coordinator.record_notice``), so no other ``monitor.*`` kind is implied.
    "monitor.alert": Mediation.KERNEL,
    "monitor.recovery": Mediation.KERNEL,
    "monitor.log_spike": Mediation.KERNEL,
    "monitor.log_trend": Mediation.KERNEL,
    "monitor.log_daily": Mediation.KERNEL,
    "tech_scout.finding": Mediation.KERNEL,
    # DRA-59 — what an ambient monitor proposes (``ambient/proposals.py``): a card that only
    # records the decision, and the silent action, refused until an action is bound to it.
    "ambient.decision": Mediation.KERNEL,
    "ambient.action": Mediation.KERNEL,
    # DRA-59 — a meeting's action item (``autonomy/transcript_watcher.py``) and the media
    # request that no provider runs yet (``media_gen.py``).
    "create_task": Mediation.KERNEL,
    "media.image": Mediation.KERNEL,
    "media.thumbnail": Mediation.KERNEL,
    "media.video": Mediation.KERNEL,
    # H246 — a task that another agent sent (``a2a_tasks.py``): the owner lets an agent answer it.
    "a2a.task": Mediation.KERNEL,
    # DRA-59 — a room member on another machine (``room_peers.py``): the owner's invitation,
    # the confirmation of its key, and each call that waits for the owner.
    "roompeer.invite": Mediation.KERNEL,
    "roompeer.confirm": Mediation.KERNEL,
    "roompeer.call": Mediation.KERNEL,
    # DRA-59 — the owner's own requests that cannot be undone (``autonomy/irreversible.py``).
    # The kernel decides whether the card may enter the signed queue; the tier-three human
    # decision stays whatever the kernel answers. Exact kinds: no ``files.*`` or ``hub.*``
    # is implied.
    "backup.restore": Mediation.KERNEL,
    "extensions.install": Mediation.KERNEL,
    "extensions.source_add": Mediation.KERNEL,
    "files.delete": Mediation.KERNEL,
    "files.move": Mediation.KERNEL,
    "files.rename": Mediation.KERNEL,
    "files.trash": Mediation.KERNEL,
    "hooks.define": Mediation.KERNEL,
    "hub.update_channel": Mediation.KERNEL,
    "hub.update_rollback": Mediation.KERNEL,
    "hub.update_trust": Mediation.KERNEL,
    "lsp.install": Mediation.KERNEL,
    "settings.retention": Mediation.KERNEL,
    "skills.publish": Mediation.KERNEL,
    "skills.publish_target": Mediation.KERNEL,
    "skills.tap_add": Mediation.KERNEL,
    "system.uninstall": Mediation.KERNEL,
    "ui_plugins.install": Mediation.KERNEL,
    "git.action": Mediation.KERNEL,
}


# Kinds the source names that have no classification, each with the reason. This list is read
# by the tests alone: ``classify`` answers None for them, so a task of such a kind is refused
# under ``JARVIS_TASK_MEDIATION=enforce``. A kind that starts to reach the queue belongs above.
UNREGISTERED_KINDS: dict[str, str] = {
    "identity.change": "Nothing in the hub proposes one yet. The change that wires it registers "
                       "the kind together with its handler.",
    "desktop.control": "DesktopControl asks the kernel about each planned step. Nothing in the hub "
                       "builds one (only the module's plan, allowlist and app list are used); the "
                       "live desktop path asks under desktop.step. It is never a task.",
    "room.remote_call": "RoomPeerService asks the kernel about each call of a remote room member "
                        "before the tool server sees it. A call that waits for the owner becomes "
                        "a roompeer.call task, which is registered.",
    "creative.draft": "The export renderer asks the kernel before it starts ffmpeg and renders on "
                      "a GRANT alone. It is never a task.",
    "task.create": "A second name the write-back handler accepts for create_task, which is "
                   "registered. No producer uses it.",
    "market.monitor": "Made up by a reality check, which asks a kernel of its own.",
    "trade.buy": "Made up by a reality check, which asks a kernel of its own.",
    "release.publish": "Made up by a reality check, which asks a kernel of its own.",
}


def known_broker_action_kinds() -> set[str]:
    """The privileged action kinds owned by the in-process brokers, read from
    their own ``KIND`` / ``KIND_PREFIX`` constants. A new broker added without a
    classification in ``ACTION_REGISTRY`` makes ``test_action_auth_matrix`` fail.

    Imports are lazy so the registry module stays cheap and cycle-free.
    """
    kinds: set[str] = set()
    from ..hermes_runtime.policy import KIND as HERMES_KIND
    kinds.add(HERMES_KIND)
    from ..kanban.dispatcher import KanbanDispatcher
    kinds.add(KanbanDispatcher.KIND)
    from ..node_mesh import KIND as NODE_KIND
    kinds.add(NODE_KIND)
    from ..autonomy.call_broker import CallBroker
    kinds.add(CallBroker.KIND)
    from ..social import SocialBroker
    kinds.add(SocialBroker.KIND_PREFIX + "*")
    from ..writeback import WriteBackBroker
    kinds.add(WriteBackBroker.KIND_PREFIX + "*")
    from ..payments import PaymentBroker
    kinds.add(getattr(PaymentBroker, "KIND", "payment"))
    from ..channel_reply import CHANNEL_REPLY_TASK_KIND
    kinds.add(CHANNEL_REPLY_TASK_KIND)
    from ..skills.marketplace import SKILL_INSTALL_CONTRACT_KIND
    kinds.add(SKILL_INSTALL_CONTRACT_KIND)
    from ..skills.loader import SKILL_GENERATION_CONTRACT_KIND
    kinds.add(SKILL_GENERATION_CONTRACT_KIND)
    from ..llm.providers.packages import KIND as PROVIDER_LOAD_KIND
    kinds.add(PROVIDER_LOAD_KIND)
    from ..voice.command_settings import APPROVAL_KIND as VOICE_COMMAND_KIND
    kinds.add(VOICE_COMMAND_KIND)
    from ..hub_update_apply import APPROVAL_KIND as HUB_UPDATE_KIND
    kinds.add(HUB_UPDATE_KIND)
    from ..autonomy.restart_records import KIND as HUB_RESTART_KIND
    kinds.add(HUB_RESTART_KIND)
    from ..checkpoint_controller import CHECKPOINT_KINDS
    kinds.update(CHECKPOINT_KINDS)
    return kinds


def classify(kind: str) -> Mediation | None:
    """Classify a concrete action kind: exact match, else a ``prefix.*`` pattern."""
    if kind in ACTION_REGISTRY:
        return ACTION_REGISTRY[kind]
    for pat, med in ACTION_REGISTRY.items():
        if pat.endswith(".*") and kind.startswith(pat[:-1]):
            return med
    return None

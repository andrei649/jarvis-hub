"""autonomy_coordinator.py — autonomy wiring + worker loop extracted from the Orchestrator (CLN-2).

Owns the decision-inbox→Telegram wiring (``wire`` + the ``_on_callback`` handler),
the executor construction that maps task kinds to real capabilities (``build_executor``),
and the periodic self-tasking worker (``loop``, async). It holds a back-reference to the
orchestrator and reads/writes its live state (``autonomy``, ``channels``, ``plugins``,
``observer``, ``event_watcher``, ``reflector``, ``autonomy_queue``, …) at call time — the
same delegation pattern as SchedulerService / PluginGatherer.

``build_executor`` deliberately assigns several brokers BACK onto the orchestrator
(``writeback``, ``social``, ``call_broker``, ``node_mesh``, ``tool_rpc``, ``subagents``)
because ``agents/web.py`` reads them as ``getattr(orch, …)``; the coordinator writes them
via the back-ref so the public surface stays byte-compatible.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import logging
import math
# Telegram destinations use the shared channels.outbound resolver.
import time
from collections.abc import Mapping
from functools import partial

from . import child_terminal, owner_clock, subagent_files, worktrees
from .autonomy import TaskExecutor
from .autonomy.inbox import UNBOUND_APPROVALS, build_decision_card, chosen_language
from .autonomy.queue import LEARNING_PROPOSAL_KINDS
from .autonomy.worker import is_night_window, night_tier_cap
from .environments import terminal_sessions
from .environments.processes import MAX_MINUTES
from .environments.remote_jobs import MAX_OUTPUT_MB, OUTPUT_MB
from .orchestrator_bindings import bind_external_orchestrator_attribute
from .system_profiles import active_posture
from .workflows.pending_queue import WorkflowPendingQueue

# The durable approved task for the turn the trusted executor is running. Set only
# by the TaskExecutor handler below and read by the gated tools that need to prove a
# human accepted THIS row; deliberately not a model-facing tool argument, so a model
# can never forge an approval id through the input schema.
#: K2 switches, read at composition. Kept next to the coordinator's other wiring
#: constants so the two settings that arm a resident interpreter are visible in one
#: place rather than spelled out at the call site.
CODE_SESSIONS_SETTING = "llm.execute_code_sessions"
CHILD_RPC_ROOT = "/nerva-rpc"

_APPROVED_TASK: contextvars.ContextVar = contextvars.ContextVar(
    "nerva_approved_task", default=None
)

# H661 — the tool names the profile offered the turn in flight. Written by the resolver
# the tool loop calls at the top of each run, which happens inside that run's own copied
# context (so concurrent turns never see each other's offer), and read by the spill
# store's read-back probe: a spilled result's notice may name `file_read` only when this
# turn was offered it — otherwise the model's call is refused with tool_not_allowed.
# None outside a loop; then the registry decides, and execute_code adds its own run's
# offer on top.
_TURN_TOOL_OFFER: contextvars.ContextVar = contextvars.ContextVar(
    "nerva_turn_tool_offer", default=None
)

# Gated ToolRPC tools whose approved tasks may reach trusted execution. Every
# entry actuates only through its own governed rail (desktop kernel steps, target
# policy plane, file scope + snapshot) after durable ask-tier approval.
_TRUSTED_TOOL_RPC_KINDS = frozenset({
    "toolrpc.desktop_run",
    "toolrpc.terminal_run",
    "toolrpc.file_write",
    "toolrpc.file_patch",
    "toolrpc.file_delete",
    # H313 — speaking into a room presents through the kernel-mediated
    # media.present facade, only from the owner-accepted durable row.
    "toolrpc.speak",
    # H524 — a sound clip whose text leaves this computer, only from the row the owner accepted.
    "toolrpc.text_to_speech",
    "toolrpc.browser_run",
})
#: Seen on the owner's screen, heard in the house or sent to a speech service: only a person's accept runs these.
_PERSON_ACCEPTED_KINDS = frozenset({"toolrpc.desktop_run", "toolrpc.speak", "toolrpc.text_to_speech"})
#: One card, a bounded list of steps the owner read: the loop breaker counts each plan, not each of its steps.
_PLAN_KINDS = frozenset({"toolrpc.desktop_run", "toolrpc.browser_run"})

logger = logging.getLogger("jarvis.orchestrator")
# Hermes absorption 5a — rows one research task hands back from the web search plugin.
_RESEARCH_MAX_RESULTS = 5


async def ack_learning_proposal(task) -> dict:
    """Record an owner's approval without applying a learning proposal."""
    if task.kind == "prompt_optimization":
        return {"status": "noop", "kind": task.kind, "applied": False,
                "note": "Proposal approved. Prompt unchanged. Commit it manually in Prompt VC."}
    if task.kind == "agent_promotion":
        return {"status": "noop", "kind": task.kind, "applied": False,
                "activated": False,
                "note": "Review recorded. Activate the agent separately through Learning."}
    return {"status": "refused", "reason": "unsupported_learning_proposal_kind", "applied": False}


#: Notices the hub files on its own (observer, event watchers, log scans, technology scout).
#: Their text can come from a mailbox or a web page, so nothing may act on it: without a
#: handler of their own ``monitor.*`` would match the ``monitor`` web search and a scout
#: finding would become a model turn.
NOTICE_KINDS = ("monitor.alert", "monitor.recovery", "monitor.log_spike",
                "monitor.log_trend", "monitor.log_daily", "tech_scout.finding")


async def record_notice(task) -> dict:
    """The task row is the notice; running it does nothing else."""
    return {"status": "noop", "kind": task.kind, "note": "Notice recorded. Nothing else ran."}


_DESKTOP_RUN_SCHEMA = {
    "type": "object",
    "properties": {
        "steps": {
            "type": "array",
            "maxItems": 100,
            "items": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "maxLength": 64},
                    "args": {
                        "type": "object",
                        "maxProperties": 32,
                        "additionalProperties": True,
                    },
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["steps"],
    "additionalProperties": False,
}


_DESKTOP_RUN_DESCRIPTION = "Propose bounded governed desktop steps for approval."
#: H296 — how long desktop_run trusts one look at this host's desktop driver: the tool
#: list is built several times a turn, and the host probe touches the OS.
_DESKTOP_DRIVER_TTL = 60.0
#: That look: (when, the refusal reason or "", the actions the driver performs).
_desktop_driver_seen: tuple[float, str, frozenset] | None = None


def _desktop_driver_actions() -> tuple[str, frozenset]:
    """Why this host has no desktop driver ("" when it has one) and what its driver
    performs, from the same ``driver_for_host`` the approved run binds."""
    global _desktop_driver_seen
    import time

    from .desktop_drivers import SUPPORTED_ACTIONS
    from .routers import multimodal

    now = time.monotonic()
    seen = _desktop_driver_seen
    if seen is None or now - seen[0] >= _DESKTOP_DRIVER_TTL:
        choice = multimodal.driver_for_host()
        if choice.ok and choice.driver is not None:
            seen = (now, "", frozenset(getattr(choice.driver, "supported_actions", SUPPORTED_ACTIONS)))
        else:
            seen = (now, choice.reason or "desktop_dependency_unavailable", frozenset())
        _desktop_driver_seen = seen
    return seen[1], seen[2]


def _refuse_at_closed_door(worker, actor: str, kind: str) -> None:
    """H676: at a door the owner set to refuse, say so before the Action Kernel's shorter no."""
    refuse = getattr(worker, 'refuse_at_closed_door', None)
    if callable(refuse):
        refuse(actor, kind)


def _desktop_run_overrides() -> dict:
    """H296 — desktop_run names the step actions both its validator (the table
    ``validate_desktop_run_args`` checks) and this host's driver accept, or says why
    every call is refused: the desktop flags are off, or the host has no driver."""
    from copy import deepcopy

    from .desktop_operator import _DESKTOP_ARG_RULES, DESKTOP_ARGS_HELP
    from .routers.multimodal import desktop_host_enabled

    if not desktop_host_enabled():
        return {"description": _DESKTOP_RUN_DESCRIPTION + " The desktop operator is switched off on this "
                               "hub (JARVIS_DESKTOP_HOST, JARVIS_DESKTOP_ISOLATED), so every call is refused."}
    refusal, actions = _desktop_driver_actions()
    if refusal:
        return {"description": _DESKTOP_RUN_DESCRIPTION + f" This host has no desktop driver ({refusal}), "
                               "so every call is refused."}
    steps = deepcopy(_DESKTOP_RUN_SCHEMA["properties"]["steps"])
    steps["items"]["properties"]["action"]["enum"] = sorted(set(_DESKTOP_ARG_RULES) & actions)
    steps["items"]["properties"]["args"]["description"] = DESKTOP_ARGS_HELP
    return {"properties": {"steps": steps}}


def autonomy_tick_seconds(orch) -> int:
    """Seconds ``AutonomyCoordinator.loop`` sleeps before each tick: ``system.autonomy_tick``
    (60 by default), never under 15. An accepted task waits up to this long to run, which
    ``GET /api/admin/backup`` reports for a restore (H010 review r7)."""
    return max(15, int(orch.get_setting("system.autonomy_tick", 60) or 60))


class AutonomyCoordinator:
    def __init__(self, orchestrator):
        self._orch = orchestrator
        self._kanban_dispatcher = None
        self._kanban_network_adapter = None
        self._board_updates = None
        self._reason_windows = {}
        self._reason_prompts = {}
        self._reason_clock = time.monotonic
        # 0.34 (opt-in): lazily-built durable workflow pending-queue, drained each
        # tick only when JARVIS_WORKFLOW_PERSIST is set (else stays None, no drain).
        self._pending_queue = None

    def kanban_dispatcher(self):
        """One controller shared by intake, the admin route, and approved execution."""
        if self._kanban_dispatcher is None:
            from .kanban.dispatcher import KanbanDispatcher

            self._kanban_dispatcher = KanbanDispatcher(self._orch)
        return self._kanban_dispatcher

    def board_updates(self):
        """What tells the owner about the cards a chat subscribed to."""
        dispatcher = self.kanban_dispatcher()
        if self._board_updates is None or self._board_updates.dispatcher is not dispatcher:
            from .kanban.notifier import BoardUpdates

            self._board_updates = BoardUpdates(dispatcher)
        return self._board_updates

    def kanban_network(self):
        """Share the URL approval adapter between ToolRPC and queued execution."""
        if self._kanban_network_adapter is None:
            from .kanban.network import NetworkAttachmentAdapter
            from .paths import data_path

            self._kanban_network_adapter = NetworkAttachmentAdapter(
                self._orch, home=data_path("kanban")
            )
        return self._kanban_network_adapter

    async def _drain_workflow_pending(self) -> None:
        """Drain due durable workflow runs once per tick (0.34 wiring).

        **Opt-in / default-off:** gated on ``JARVIS_WORKFLOW_PERSIST`` — when unset
        this returns immediately having touched nothing (the tick is byte-identical
        to before). When set, due items from the persistent queue are run via
        ``WorkflowEngine.drain_pending`` (resolving pipeline ids through the live
        registry); a failed run retries with backoff until its cap, then parks
        ``dead`` — the queue/engine mechanics are covered by the 0.34 tests. A
        drain hiccup is swallowed so it can never break the autonomy tick."""
        # O26-P2.1: same parse as the engine's persist_enabled() — pre-P2.1 this
        # was a presence check, so JARVIS_WORKFLOW_PERSIST=0 ENABLED the drain
        # while the engine read the same var as off.
        from .workflows.engine import persist_enabled

        if not persist_enabled():
            return
        engine = getattr(self._orch, "workflow_engine", None)
        registry = getattr(self._orch, "workflow_registry", None)
        if engine is None or registry is None:
            return
        if self._pending_queue is None:
            self._pending_queue = WorkflowPendingQueue()
        try:
            await engine.drain_pending(self._pending_queue, registry.get)
        except Exception as e:
            logger.warning(f"Workflow pending-drain failed: {e}")

    # ── Autonomy / Proactive Cortex (H6.1–H6.3) ────────────────────
    def wire(self):
        """Wire the decision inbox to Telegram if a bot + owner chat are set.

        H34.2: the Telegram notifier is wrapped in an ``AwayNotifier`` so that,
        when the owner is away from the desk (``owner_presence.is_away()``), the
        same decision card is ALSO fanned out to the governed escalation channels.
        That wrap runs *inside* the worker's single
        budget-gated push, so away-notify stays within the same ≤4/day interrupt
        budget; Telegram is excluded from the away fan-out to avoid a duplicate
        plain-text card on the channel that already got the rich one.
        """
        from .channels.outbound import _owner_chat_id

        self._wire_owner_once_prompts()
        self._wire_consent_prompts()
        owner = _owner_chat_id(self._orch, configured_owner=self._owner_settings().get("autonomy.owner_chat_id"))
        tg = self._orch.channels.get("telegram")
        if tg and owner and hasattr(tg, "send_card"):

            async def base(task):
                queue = getattr(self._orch, 'autonomy_queue', None)
                prompts = getattr(self._orch.autonomy, '_consent_prompts', None)
                offer = getattr(queue, 'pending_consent_offer', None)
                if prompts is not None and callable(offer) and offer(task.id) is not None:
                    return await prompts.notify(task, tg, int(owner))
                pending_group = getattr(queue, 'pending_group', None)
                group = pending_group(task.id) if callable(pending_group) else None
                card = build_decision_card(task, group=group, lang=await asyncio.to_thread(chosen_language))
                return await tg.send_card(int(owner), card)

            self._orch.autonomy.notifier = self._away_notifier(base, exclude={"telegram"})
            tg.on_callback = self._on_callback
            self._wire_card_prompts(tg)
            tg.on_decision_reason = self._on_reason_reply
            # H117: the poll loop asks this (it has no side effects) whether a reply is a
            # reason, and runs the hook above in the chat's lane only when it is.
            tg.decision_reason_pending = self.would_consume_reason_reply
            # ...and reads this clock once per getUpdates page, stamping a claimed reply from
            # its page (credited by Telegram's date, never before the previous page came back),
            # so the hook judges the reason window by that stamp, not by when the chat's lane
            # reached the reply.
            tg.decision_reason_clock = self.reason_clock
            logger.info(
                "Autonomy decision inbox wired to Telegram (H34.2 away-notify via escalation)"
            )

    def _wire_card_prompts(self, channel):
        """H487: the owner's taps on a tool card, and (off by default) its announcement."""
        from .autonomy.card_prompts import ToolCardPrompts

        prompts = getattr(self, "_card_prompts", None)
        if prompts is None:
            prompts = self._card_prompts = ToolCardPrompts(self)
        prompts.install(channel)

    def _wire_owner_once_prompts(self):
        """Enroll the current reply transport before native intake can settle DENY."""
        from .autonomy.owner_once_prompts import OwnerOncePrompts
        from .channels.telegram import TelegramChannel

        worker = getattr(self._orch, 'autonomy', None)
        channel = (getattr(self._orch, 'channels', {}) or {}).get('telegram')
        previous = getattr(self, '_owner_once_prompts', None)
        old_channel = getattr(self, '_owner_once_channel', None)
        if (previous is not None and (previous.worker is not worker
                or previous.queue is not getattr(worker, 'queue', None)
                or old_channel is not channel)):
            previous.stop(getattr(old_channel, '_owner_once_generation', None))
            if getattr(previous.worker, '_owner_once_prompts', None) is previous:
                previous.worker._owner_once_prompts = None
            self._owner_once_prompts = previous = None
        if worker is None or not isinstance(channel, TelegramChannel):
            return
        if previous is None:
            previous = OwnerOncePrompts(self)
            self._owner_once_prompts = previous
            self._owner_once_channel = channel
        # Retain stable hooks/registrations across ordinary runtime rewiring.
        previous.install(channel)
        worker._owner_once_prompts = previous

    def _wire_consent_prompts(self):
        """Retain reusable reply registrations only for the current transport."""
        from .autonomy.consent_prompts import ConsentPrompts
        from .channels.telegram import TelegramChannel

        worker = getattr(self._orch, 'autonomy', None)
        channel = (getattr(self._orch, 'channels', {}) or {}).get('telegram')
        previous = getattr(self, '_consent_prompts', None)
        old_channel = getattr(self, '_consent_channel', None)
        if previous is not None and (previous.worker is not worker
                or previous.queue is not getattr(worker, 'queue', None)
                or old_channel is not channel):
            previous.stop(getattr(old_channel, '_owner_once_generation', None))
            if getattr(previous.worker, '_consent_prompts', None) is previous:
                previous.worker._consent_prompts = None
            self._consent_prompts = previous = None
        if worker is None or not isinstance(channel, TelegramChannel):
            return
        if previous is None:
            previous = ConsentPrompts(self)
            self._consent_prompts = previous
            self._consent_channel = channel
        previous.install(channel)
        worker._consent_prompts = previous

    def _escalation_router(self):
        """Build a live ``EscalationRouter`` over the current channels + allowlist.

        Mirrors ``GET/POST /api/autonomy/escalate`` exactly (same channel set +
        the ``autonomy.escalation_channels`` allowlist), rebuilt per call so
        channel (re)starts and setting changes are always reflected.
        """
        from .autonomy.escalation import EscalationRouter, chosen_channels

        return EscalationRouter(getattr(self._orch, "channels", {}) or {}, allow=chosen_channels(self._orch))

    def _away_notifier(self, base, *, exclude=None):
        """Wrap a base decision-card notifier with presence-aware away routing."""
        from .autonomy.escalation import AwayNotifier

        return AwayNotifier(
            base,
            getattr(self._orch, "owner_presence", None),
            self._escalation_router,
            exclude=exclude,
        )

    async def _on_callback(self, task_id: int, action: str, **kwargs):
        """Handle a decision-inbox button tap from Telegram, bound to the owner.

        SEC-B3. This used to discard the ``user_id`` and ``chat_id`` the channel passes
        and apply the decision unconditionally — an approval with no owner check at all.
        The blast radius was genuinely narrow (the card sender has one caller and targets
        the configured owner chat, and a callback query cannot be synthesised by someone
        who cannot see the button), but "narrow" was an accident of the surrounding wiring
        rather than a property of this function, and approving an autonomy task is the
        single most privileged thing a channel can do.

        Both dimensions are checked, because either alone is weak: the chat proves the
        button came from the conversation we sent it to, and the user proves it was tapped
        by the owner rather than by another member if that chat is a group.
        """
        chat_id = kwargs.get("chat_id")
        user_id = kwargs.get("user_id")
        if not self._callback_is_owner(chat_id, user_id):
            logger.warning(
                "Rejected Telegram decision for task #%s: sender is not the owner",
                task_id,
            )
            return None
        if action in UNBOUND_APPROVALS:
            # H065: this tap names no exact request, only a task id; approving is the shown
            # request's own button (card_prompts), bound to what the owner read.
            logger.info("Telegram approval of task #%s without its request shown: not applied", task_id)
            return None
        from .autonomy.decision_reasons import Responder, responder_scope

        try:
            with responder_scope(Responder.telegram(user_id, chat_id)):
                task = await self._orch.autonomy.apply_decision(task_id, action, decided_by="telegram")
            windows = getattr(self, "_reason_windows", {})
            windows.pop((str(chat_id), str(user_id)), None)
            if action == "reject" and isinstance(getattr(task, "human_decision", None), dict):
                await self._offer_reason(task, chat_id, user_id)
            return f"Task #{task_id}: {action}"
        except Exception as e:
            logger.warning(f"Autonomy decision callback failed: {e}")
            return None

    async def _offer_reason(self, task, chat_id, user_id):
        channel = self._telegram_channel()
        record = task.human_decision
        if (record.get("action") != "reject" or record.get("by") != "telegram"
                or record.get("reason") is not None or not record.get("id")):
            return
        try:
            prompt = await channel.request_decision_reason(task.id, chat_id=chat_id)
            if type(prompt) is not int or prompt <= 0:
                return
        except Exception:
            logger.warning("Telegram decision reason prompt unavailable")
            return
        now = self._reason_clock()
        # Expired windows are pruned only to make room: a reply that arrived in time may still
        # be waiting in the chat's lane behind this rejection (another member of a group owner
        # chat), and it is judged by when it arrived, so its window must still be there (H117).
        if len(self._reason_windows) >= 32:
            self._reason_windows = {key: window for key, window in self._reason_windows.items()
                                    if window["deadline"] > now}
        if len(self._reason_windows) >= 32:
            self._reason_windows.pop(next(iter(self._reason_windows)))
        self._reason_windows[(str(chat_id), str(user_id))] = {
            "task_id": task.id, "prompt": prompt, "expected": dict(record), "deadline": now + 120,
        }
        self._reason_prompts[(str(chat_id), str(user_id), prompt)] = True
        if len(self._reason_prompts) > 64:
            self._reason_prompts.pop(next(iter(self._reason_prompts)))

    def _reason_reply_target(self, chat_id, user_id, reply_to_message_id):
        """What a reply answers, read without side effects: ``None`` when it is no reason
        reply (it stays a chat message); ``("window", key, window)`` when it answers the
        owner's open window (live or expired); ``("stale", key, None)`` when it answers an
        earlier prompt of this owner (superseded, answered, or expired and pruned)."""
        if type(reply_to_message_id) is not int or reply_to_message_id <= 0:
            return None
        if not self._callback_is_owner(chat_id, user_id):
            return None
        key = (str(chat_id), str(user_id))
        window = self._reason_windows.get(key)
        if window is not None and window["prompt"] == reply_to_message_id:
            return "window", key, window
        if (*key, reply_to_message_id) in self._reason_prompts:
            return "stale", key, None
        return None

    def reason_clock(self) -> float:
        """Now, on the clock reason windows are opened and closed with (read live, so a clock
        swapped after :meth:`wire` counts). Telegram's poll loop reads it once per getUpdates
        page and hands a claimed reply's stamp, taken from that reading, to
        :meth:`_on_reason_reply` as ``received_at`` (H117)."""
        return self._reason_clock()

    def would_consume_reason_reply(self, chat_id, user_id, reply_to_message_id) -> bool:
        """Would :meth:`_on_reason_reply` consume this reply right now? Exactly the same
        test (the owner, in the owner chat, replying to one of their reason prompts), with
        no side effect: nothing is saved, sent or closed. Telegram's poll loop asks this to
        decide, and runs the reply through ``_on_reason_reply`` in the chat's lane (H117)."""
        return self._reason_reply_target(chat_id, user_id, reply_to_message_id) is not None

    async def _reason_ack(self, chat_id, text) -> None:
        """Answer a consumed reason reply with a service line. Never spoken (``voice=False``:
        it neither goes to TTS nor takes the voice-for-voice mark of a turn in that chat),
        and best effort: once a reply is consumed, and above all once its reason is saved,
        a failed acknowledgement never turns it back into a chat turn."""
        try:
            await self._telegram_channel().send(text, chat_id=chat_id, voice=False)
        except Exception:
            logger.warning("Telegram decision reason acknowledgement failed", exc_info=True)

    async def _on_reason_reply(self, text, *, chat_id, user_id, reply_to_message_id, received_at=None):
        """Consume only the owner's reply to a live prompt for an exact decision.

        Returns False, before any side effect, only for a reply that is no reason reply
        (see :meth:`would_consume_reason_reply`); every other outcome is True. It never
        raises once the reason is saved, so a caller's fallback on an exception (running the
        reply as a turn) can only follow a failure before anything was saved.

        ``received_at`` is the channel's stamp of when the reply arrived, on
        :meth:`reason_clock`. Telegram stamps it from the getUpdates page that carried the
        reply: never later than when that page came back, never earlier than when the page
        before it did (the first bound wins should this clock step back between pages), and
        within those bounds moved back by Telegram's date for the reply, as far as the host's
        clock and Telegram's agree (see ``TelegramChannel._reason_arrival``); the reply may
        then wait in the chat's lane behind a slow turn. The deadline is checked against the
        stamp, so the time the reply waits after its page came back never counts against it,
        and a reply stamped at or after the deadline is refused however soon it runs. Missing,
        or not a finite instant, it is now (an older caller). Whether the prompt is still the
        live one is decided here, when the lane reaches the reply: a tap read before the reply
        runs before it and supersedes the prompt."""
        target = self._reason_reply_target(chat_id, user_id, reply_to_message_id)
        if target is None:
            return False
        kind, key, window = target
        if kind == "stale":
            await self._reason_ack(chat_id, "That reason prompt is no longer active; no decision changed.")
            return True
        arrived = (received_at if type(received_at) in (int, float) and math.isfinite(received_at)
                   else self._reason_clock())
        if arrived >= window["deadline"]:
            self._reason_windows.pop(key, None)
            await self._reason_ack(chat_id, "The reason window expired; the rejection is unchanged.")
            return True
        try:
            task = self._orch.autonomy_queue.attach_human_reason(
                window["task_id"], text, expected_decision=window["expected"],
            )
        except ValueError:
            await self._reason_ack(chat_id, "Use a nonempty reason of at most 280 characters.")
            return True
        except Exception:
            logger.warning("Telegram decision reason could not be saved")
            await self._reason_ack(chat_id, "The reason could not be saved; the rejection is unchanged.")
            return True
        self._reason_windows.pop(key, None)
        if task is not None:
            try:
                self._orch.autonomy._audit("autonomy.decision.reason", task,
                                          "by telegram: " + task.human_decision["reason"])
            except Exception:
                logger.warning("Telegram decision reason audit failed after the save", exc_info=True)
        await self._reason_ack(chat_id, "Reason saved." if task is not None else "That decision no longer accepts a reason.")
        return True

    def _callback_is_owner(self, chat_id, user_id) -> bool:
        """Is this button tap the owner's?

        A configured destination must match. Sender identity comes from the explicit
        owner allowlist or the exact private owner chat; a group destination alone
        identifies no owner.
        """
        from .telegram_owner import is_telegram_owner_sender, telegram_owner_user_ids
        from .channels.outbound import _owner_chat_id

        owner_settings = self._owner_settings()
        owner_chat = _owner_chat_id(self._orch, configured_owner=owner_settings.get("autonomy.owner_chat_id"))
        if not owner_chat or str(chat_id or "") != owner_chat:
            return False
        return is_telegram_owner_sender(
            user_id, chat_id=chat_id, owner_chat_id=owner_chat,
            allowed_user_ids=telegram_owner_user_ids(
                owner_settings.get("autonomy.owner_user_ids"),
                allowed_user_ids=getattr(self._telegram_channel(), "allowed_users", None),
            ),
        )

    def _owner_settings(self) -> dict:
        provider = getattr(self._orch, "_telegram_owner_settings", None)
        if callable(provider):
            return provider()
        return {key: self._orch.get_setting(key, None)
                for key in ("autonomy.owner_chat_id", "autonomy.owner_user_ids")}

    def _telegram_channel(self):
        for channel in (getattr(self._orch, "channels", {}) or {}).values():
            if (
                getattr(channel, "name", "") == "telegram"
                or type(channel).__name__ == "TelegramChannel"
            ):
                return channel
        return None

    def _record_cycle(self, *, amode: str, max_tier: int | None, ok: bool, error: str = "") -> None:
        """Best-effort structured run-log entry (H23-tail: coordinator/heartbeat/night-shift
        supervisor observability). Absent ``runtime_log`` is the default, byte-identical
        no-op; a logging failure never turns a successful tick into a reported failure."""
        run_log = getattr(self._orch, "runtime_log", None)
        if run_log is None:
            return
        try:
            scheduler = getattr(self._orch, "heartbeat_scheduler", None)
            heartbeat = scheduler.get_status() if scheduler is not None else {"scheduler_running": False}
            run_log.record_cycle(
                heartbeat=heartbeat,
                coordinator={"mode": amode, "max_tier": max_tier},
                night_shift={
                    "enabled": bool(self._orch.get_setting("autonomy.night_shift", False)),
                    "active_window": max_tier == 1,
                },
                ok=ok,
                error=error,
            )
        except Exception:
            logger.warning("Runtime run-log cycle recording failed", exc_info=True)

    def _sync_approval_mode(self) -> str:
        """H484 — the stored mode and overrides onto the live policy; a failure changes nothing."""
        try:
            from agents.core.autonomy.mode import sync_policy

            return sync_policy(self._orch)
        except Exception:
            logger.warning("approval mode sync failed; the live policy is unchanged", exc_info=True)
            return "unknown"

    async def watch_boards(self):
        """Look after the Kanban boards once a tick: lost workers, parked cards whose date has come,
        cards that no longer wait for another one (H037), and what subscribers have not heard (H323).
        Apart from :meth:`loop`, which waits for the work it starts: a card's date comes while a worker
        is busy too. It starts no work."""
        while True:
            await asyncio.sleep(autonomy_tick_seconds(self._orch))
            from agents.core import estop
            if estop.check_paused("kanban", logger):
                continue
            try:
                if self._orch.get_setting("llm.kanban", False) is True:
                    await self.kanban_dispatcher().watch()
                    await self.board_updates().deliver()
            except Exception:
                logger.warning("The Kanban boards could not be looked after", exc_info=True)

    async def loop(self):
        """Periodically run approved autonomy tasks (the self-tasking worker).

        During the night window (H6.6) only reversible/read-only work runs, so
        external/irreversible tasks always wait for a waking human.
        """
        while True:
            await asyncio.sleep(autonomy_tick_seconds(self._orch))
            # H484: synced before the e-stop check — the stored mode governs while paused too.
            amode = await asyncio.to_thread(self._sync_approval_mode)   # the write lock, off the loop
            from agents.core import estop
            if estop.check_paused("autonomy", logger):
                # Expiry is queue metadata only under e-stop. Ledger resume and
                # notifications stay in the durable outbox until release.
                worker = getattr(self._orch, "autonomy", None)
                if worker is not None:
                    try:
                        await worker.approval_housekeeping(reconcile=False, notify_promotions=False)
                    except Exception:
                        logger.warning("Approval expiry metadata sweep failed under e-stop", exc_info=True)
                continue
            max_tier = None
            try:
                # Sync the live autonomy knobs (/admin) onto the policy each tick: the
                # money caps + the interrupt budget (the mode and the per-agent overrides
                # were synced above, by _sync_approval_mode).
                if self._orch.autonomy:
                    pol = self._orch.autonomy.policy
                    pol.cap_per_action = float(
                        self._orch.get_setting("autonomy.cap_per_action", 50.0) or 50.0
                    )
                    pol.daily_ceiling = float(
                        self._orch.get_setting("autonomy.daily_ceiling", 200.0) or 200.0
                    )
                    try:
                        self._orch.autonomy.running_ttl_seconds = float(
                            self._orch.get_setting("autonomy.running_ttl_seconds", 3600)
                        )
                    except (TypeError, ValueError):
                        self._orch.autonomy.running_ttl_seconds = 3600.0
                    pol.earned_autonomy_enabled = (
                        self._orch.get_setting("autonomy.earned_autonomy_enabled", False) is True
                    )
                    bud = getattr(self._orch.autonomy, "budget", None)
                    if bud is not None:
                        from .ambient.policy import bounded_attention_allowance

                        bud.per_day = bounded_attention_allowance(
                            self._orch.get_setting("autonomy.interrupt_budget", 4)
                        )
                max_tier = None
                await self._maybe_reclaim_worktrees()      # G18 (H474): at most hourly, off by default
                # Reversible/read-only only during the night shift.
                max_tier = night_tier_cap(self._orch.get_setting, owner_clock.at().hour)
                dispatch_settings_unavailable = False
                try:
                    dispatch_enabled = amode not in ("off", "unknown") and all(
                        self._orch.get_setting(key, False) is True
                        for key in ("llm.kanban", "llm.kanban_dispatch", "llm.tool_loop_enabled")
                    )
                except Exception:
                    logger.warning("Kanban dispatch settings unavailable", exc_info=True)
                    dispatch_enabled = False
                    dispatch_settings_unavailable = True
                if dispatch_enabled:
                    await self.kanban_dispatcher().approved_tick(max_tier=max_tier)
                elif dispatch_settings_unavailable:
                    from .kanban.dispatcher import KanbanDispatcher

                    await self._orch.autonomy.tick(
                        max_tier=max_tier,
                        parallel_kind=KanbanDispatcher.KIND,
                        parallel_limit=0,
                        parallel_agent_limit=0,
                    )
                else:
                    await self._orch.autonomy.tick(max_tier=max_tier)
                await self._continue_subagents()
                try:
                    if dispatch_enabled:
                        board = self.kanban_dispatcher()
                        board.plans_beside = True
                        await board.tick()
                except Exception:
                    logger.warning("Kanban dispatcher intake failed", exc_info=True)
                # Proactive passes self-generate new tasks — paused entirely in OFF mode.
                if amode not in ("off", "unknown"):
                    # Sample the host and turn state changes into gated tasks.
                    if self._orch.observer and self._orch.get_setting(
                        "system.observer_enabled", True
                    ):
                        await self._orch.observer.observe()
                    # Sample personal events (Antigravity watchers)
                    if self._orch.event_watcher and self._orch.get_setting(
                        "system.watchers_enabled", True
                    ):
                        await self._orch.event_watcher.observe()
                # Nightly reflection & graph consolidation (H5.15)
                if self._orch.reflector and self._orch.get_setting(
                    "system.reflection_enabled", True
                ):
                    if is_night_window(owner_clock.at().hour, start=22, end=7):
                        await self._orch.reflector.run(enabled=True)
                # Nightly skill curator (H20.5) — same night window as reflection,
                # additionally gated by the learning-loop master flag (default OFF).
                _cur = getattr(self._orch, "curator", None)
                _cog = getattr(self._orch, "cognition", None)
                if (
                    _cur is not None
                    and _cog is not None
                    and _cog.sub_enabled("review_enabled")
                    and is_night_window(owner_clock.at().hour, start=22, end=7)
                ):
                    # H027: lifecycle effects use the same journal and live kernel
                    # as owner operations. Pause affects scheduling; already
                    # approved patch decisions remain independent of that pause.
                    _ops = getattr(self._orch, "curator_operations", None)
                    if _ops is not None:
                        from .skills.curator_authority import curator_authorize

                        await asyncio.to_thread(
                            _ops.run_scheduled, authorize=curator_authorize(self._orch)
                        )
                    if _ops is not None:
                        await asyncio.to_thread(_ops.apply_proposals)
                    else:
                        await asyncio.to_thread(_cur.apply_decisions)
                # Continuous Ingestion Watcher (H5.1)
                if self._orch.ingestion_watcher and self._orch.get_setting(
                    "system.ingestion_watcher_enabled", True
                ):
                    await asyncio.to_thread(self._orch.ingestion_watcher.check_and_run)
                # Sync error/problem log to the git-ignored memory_logs/diagnostics.md
                # (never the tracked BACKLOG.md — that caused git conflicts).
                if self._orch.get_setting("system.error_backlog_sync_enabled", True):
                    from .autonomy.error_logger import sync_problems_to_diagnostics

                    sync_problems_to_diagnostics()
                # 0.34: drain any due durable workflow runs (opt-in; no-op unless
                # JARVIS_WORKFLOW_PERSIST is set).
                await self._drain_workflow_pending()
                self._record_cycle(amode=amode, max_tier=max_tier, ok=True)
            except Exception as e:
                logger.warning(f"Autonomy tick failed: {e}")
                self._record_cycle(amode=amode, max_tier=max_tier, ok=False, error=str(e)[:500])

    def _governed_enqueue(self, *args, **kwargs) -> int:
        """O26-P0.7 (F3): broker proposals go through the worker's governed
        intake (risk policy + decision inbox + best-effort push) instead of
        raw TaskQueue.enqueue. Falls back to the raw queue only if the worker
        is somehow absent (fail-safe: the task is still persisted)."""
        worker = getattr(self._orch, "autonomy", None)
        if worker is not None and hasattr(worker, "govern_enqueue"):
            return worker.govern_enqueue(*args, **kwargs)
        # H400 review (M2): the raw fallback says so too when a sub-agent asked.
        from .autonomy.worker import AutonomyWorker

        if len(args) >= 3:
            args = (*args[:2], AutonomyWorker._delegated_title(args[2])[0], *args[3:])
        elif "title" in kwargs:
            kwargs["title"] = AutonomyWorker._delegated_title(kwargs["title"])[0]
        return self._orch.autonomy_queue.enqueue(*args, **kwargs)

    def _job_script_problem(self):
        """Why no scheduled script can run, or None. Asked before a run is spent (H452): the
        approved command is refused without the Action Kernel, so asking for it would be pointless."""
        from .env_config import env_flag

        off = [flag for flag in ('JARVIS_TERMINAL_TARGETS', 'JARVIS_TERMINAL_LOCAL_HOST', 'JARVIS_ACTION_KERNEL')
               if not env_flag(flag)]
        if off:
            return f'scheduled scripts need {" and ".join(off)} set to 1 in the hub environment, then a restart'
        return self._job_task_problem() and 'governed local terminal script intake is unavailable'

    def _job_task_problem(self):
        if callable(getattr(getattr(self._orch, 'autonomy', None), 'govern_enqueue', None)):
            return None
        return 'governed scheduled-task intake is unavailable'

    def _bind_job_intake(self):
        """Give the owner's jobs their way into the approval queue, and the question whether it is open."""
        jobs = getattr(self._orch, 'jobs', None)
        queue = getattr(self._orch, 'autonomy_queue', None)
        if callable(getattr(jobs, 'bind_scripts', None)) and queue is not None:
            jobs.bind_scripts(submit=self._submit_job_script, get=queue.get,
                              find=lambda origin: queue.list(origin=origin, limit=2),
                              problem=self._job_script_problem)
        if callable(getattr(jobs, 'bind_task_intake', None)):
            jobs.bind_task_intake(submit=self._submit_job_task, problem=self._job_task_problem)

    def _submit_job_script(self, payload, origin):
        """A scheduler proposal gets a new ask-tier task, never a standing grant."""
        from .autonomy.jobs_scripts import ScriptSubmissionRefused
        from .env_config import env_flag

        if (not env_flag('JARVIS_TERMINAL_TARGETS') or not env_flag('JARVIS_TERMINAL_LOCAL_HOST')
                or self._job_task_problem()):
            raise ScriptSubmissionRefused('governed local terminal script intake is unavailable')
        worker = self._orch.autonomy
        if payload.get('tool') != 'terminal_run' or payload.get('args', {}).get('target') != 'local-host':
            raise ScriptSubmissionRefused('scheduled scripts require the governed local terminal')
        return worker.govern_enqueue(agent='jarvis', kind='toolrpc.terminal_run',
            title='Scheduled Python script awaiting this run approval', payload=payload,
            risk_tier=3, autonomy_level='ask', origin=origin)

    def _submit_job_task(self, **kwargs):
        """An unattended job may propose one ASK task through the live worker only."""
        problem = self._job_task_problem()
        if problem:
            raise RuntimeError(problem)
        return self._orch.autonomy.govern_enqueue(**kwargs)

    def _session_trust_check(self):
        """H443 — ``session_id -> "clean" | "unproven" | "unclean"``: a conversation's
        standing for a search hit, read per call from the hub (its review ledger and its
        own records). Only "unclean" taints the turn's actions. Blocking: callers run it
        off the event loop."""
        def trust(session_id: str) -> str:
            check = getattr(self._orch, "session_trust", None)
            if not callable(check):
                return "unproven"
            return check(session_id)

        return trust

    def _wire_agent_tool_runtime(self, action_kernel=None, *, _browser_fixture_origin=None):
        """Build the shared, default-off governed tool loop for loaded agents."""
        # Keep imports local: AgentToolRuntime imports ToolRPCServer, while the
        # orchestrator imports this coordinator during boot.
        import time as _t

        from .agent_runtime import AgentToolRuntime
        from .tool_profiles import ToolProfileResolver
        from .tool_result_store import ToolResultStore
        from .acquisition.runtime import AcquisitionRuntime
        from .desktop_operator import DesktopProposalError, validate_desktop_run_args
        from .observability import capability_registry
        from .tool_rpc import ToolRPCServer, ToolRPCValidationError

        execution_token = object()

        def _smart_terminal_approved(task_id):
            worker = getattr(self._orch, 'autonomy', None)
            check = getattr(worker, 'smart_terminal_approved', None)
            try:
                return callable(check) and check(task_id) is True
            except Exception:
                return False

        def _human_terminal_approval(task):
            metadata = task.human_decision
            return (task.decision in {'accept', 'edit'}
                    and str(task.decided_by).lower() not in {'policy', 'smart_approval'}
                    and isinstance(metadata, dict) and metadata.get('action') == task.decision
                    and metadata.get('by') == task.decided_by)

        def _smart_terminal_marker(task_id):
            # Classification is independent of live consent. Revocation must
            # refuse a machine operation, never downgrade it to legacy Docker.
            task = self._orch.autonomy_queue.get(task_id)
            return task is not None and (task.decision == 'smart-approve'
                                        or task.decided_by == 'smart_approval')

        def _owner_terminal_marker(task_id):
            task = self._orch.autonomy_queue.get(task_id)
            return task is not None and (task.decision == 'owner-once'
                                        or task.decided_by == 'owner_once')

        def _owner_terminal_approved(task_id):
            from .autonomy.owner_once_execution import owner_once_current

            return owner_once_current(task_id)

        def _consent_terminal_marker(task_id):
            queue = getattr(self._orch, 'autonomy_queue', None)
            marker = getattr(queue, 'consent_task_marker', None)
            return callable(marker) and marker(task_id)

        def _consent_terminal_approved(task_id):
            from .autonomy.consent_execution import consent_current

            return _consent_terminal_marker(task_id) and consent_current(task_id)

        def _rule_terminal_approval(task):
            # H482: a command rule's approval counts only while the rule still covers the
            # exact command, read again each time this is asked.
            rules = getattr(getattr(self._orch, 'autonomy', None), 'command_rules', None)
            return rules is not None and rules.still_allowed(task) is True

        def _chat_edit_allowed(task):
            # H066: read again at the last moment, so a permission revoked or ended while the
            # edit was on its way does not run it.
            edits = getattr(getattr(self._orch, 'autonomy', None), 'chat_edits', None)
            return edits is not None and edits.still_allowed(task) is True

        def _approved_execution_context(context, task):
            """Trust only the TaskExecutor turn whose durable row is running."""
            if context is not execution_token:
                return False
            task_id = getattr(task, "id", None)
            queue = getattr(self._orch, "autonomy_queue", None)
            if not isinstance(task_id, int) or queue is None:
                return False
            persisted = queue.get(task_id)
            if persisted is None:
                return False
            if persisted.kind == 'toolrpc.browser_run':
                worker = getattr(self._orch, 'autonomy', None)
                spec = server._tools.get('browser_run')
                if (queue.mediation_mode != 'enforce' or getattr(worker, 'queue', None) is not queue
                        or spec is None or spec.get('capability_id') != 'tool:browser_run'
                        or persisted.status != 'running' or persisted.autonomy_level != 'ask'
                        or persisted.decision != 'accept'
                        or not persisted.decided_by
                        or str(persisted.decided_by).lower() in {'policy', 'smart_approval'}
                        or persisted.kind != getattr(task, 'kind', None)
                        or persisted.payload != getattr(task, 'payload', None)
                        or persisted.payload.get('tool') != 'browser_run'):
                    return False
                try:
                    from .autonomy.consent_registration import trusted_registration_key
                    permit = worker._execution_context.get()
                    fingerprint = queue.execution_fingerprint(task)
                    return bool(
                        permit is not None and permit.consumed and fingerprint
                        and getattr(permit, '_fingerprint', None) == fingerprint
                        and trusted_registration_key('browser_run', spec)
                            == spec.get('_consent_registration_key')
                        and queue.validate_mediated_execution(task, fingerprint))
                except Exception:
                    return False
            if persisted.kind in _PERSON_ACCEPTED_KINDS:
                from .autonomy.worker import MACHINE_DECIDERS

                if str(persisted.decided_by or "").strip().lower() in MACHINE_DECIDERS:
                    return False
            if (persisted.kind in _PERSON_ACCEPTED_KINDS | {
                    'toolrpc.file_write', 'toolrpc.file_patch', 'toolrpc.file_delete'}
                    and queue.mediation_mode != 'off'):
                worker = getattr(self._orch, 'autonomy', None)
                if queue.mediation_mode != 'enforce' or getattr(worker, 'queue', None) is not queue:
                    return False
                try:
                    permit = worker._execution_context.get()
                    fingerprint = queue.execution_fingerprint(task)
                    if (permit is None or not permit.consumed or not fingerprint
                            or getattr(permit, '_fingerprint', None) != fingerprint
                            or not queue.validate_mediated_execution(task, fingerprint)):
                        return False
                except Exception:
                    return False
            if is_video_task(persisted):
                if queue.mediation_mode != "enforce":
                    return False
                try:
                    if not queue.validate_mediated_execution(
                            task, queue.execution_fingerprint(task)):
                        return False
                except Exception:
                    return False
            return (
                persisted.status == "running"
                and (persisted.kind in _TRUSTED_TOOL_RPC_KINDS or is_image_task(persisted)
                     or is_video_task(persisted))
                and persisted.autonomy_level == "ask"
                and ((persisted.decision in {"accept", "edit"}
                      and (persisted.kind != 'toolrpc.terminal_run' or _human_terminal_approval(persisted)))
                     or (persisted.kind == 'toolrpc.terminal_run'
                         and persisted.decision == 'smart-approve'
                         and queue.execution_fingerprint(persisted) == queue.execution_fingerprint(task)
                         and _smart_terminal_approved(task_id))
                     or (persisted.kind == 'toolrpc.terminal_run'
                         and _owner_terminal_marker(task_id)
                         and queue.execution_fingerprint(persisted) == queue.execution_fingerprint(task)
                         and _owner_terminal_approved(task_id))
                     or (persisted.kind == 'toolrpc.terminal_run'
                         and _consent_terminal_marker(task_id)
                         and queue.execution_fingerprint(persisted) == queue.execution_fingerprint(task)
                         and _consent_terminal_approved(task_id))
                     or (persisted.kind == 'toolrpc.terminal_run'
                         and persisted.decision == 'command-rule'
                         and queue.execution_fingerprint(persisted) == queue.execution_fingerprint(task)
                         and _rule_terminal_approval(persisted))
                     or (persisted.kind in {'toolrpc.file_write', 'toolrpc.file_patch'}
                         and persisted.decision == 'smart-approve'
                         and queue.execution_fingerprint(persisted) == queue.execution_fingerprint(task)
                         and _smart_terminal_approved(task_id))
                     or (persisted.kind in {'toolrpc.file_write', 'toolrpc.file_patch'}
                         and persisted.decision == 'session-grant'
                         and queue.execution_fingerprint(persisted) == queue.execution_fingerprint(task)
                         and _chat_edit_allowed(persisted)))
                and bool(persisted.decided_by)
                and str(persisted.decided_by).lower() != "policy"
                and persisted.payload == getattr(task, "payload", None)
                and persisted.kind == getattr(task, "kind", None)
            )

        def _get_setting(key, default):
            getter = getattr(self._orch, "get_setting", None)
            if not callable(getter):
                return default
            try:
                return getter(key, default)
            except Exception:
                logger.warning("agent tool runtime setting read failed closed")
                return default

        from .image_generation_runtime import LocalImageRuntime, is_image_task
        from .video_analysis import is_video_task
        from .image_tool_dispatcher import INPUT_SCHEMA, ImageToolDispatcher
        from .llm import gpu_handoff

        image_runtime = LocalImageRuntime(
            queue=getattr(self._orch, "autonomy_queue", None),
            approved_task=_APPROVED_TASK.get,
            authorizer=action_kernel,
            enqueue=self._governed_enqueue,
            handoff=lambda **picture: gpu_handoff.for_picture(self._orch, **picture),
        )
        image_dispatcher = ImageToolDispatcher(
            image_runtime, cloud_runtime=lambda: getattr(self._orch, "cloud_images", None),
            approved_task=_APPROVED_TASK.get,
        )
        def _file_origin_lookup(task):
            from .turn_outcome import FileExecutionOrigin

            queue = getattr(self._orch, 'autonomy_queue', None)
            if queue is None:
                return None
            origin_id = queue.file_execution_origin(task)
            if origin_id is None:
                return None
            return FileExecutionOrigin(
                origin_id,
                lambda attempt, target, operation, outcome: queue.record_file_mutation_outcome(
                    task, origin_id, attempt, target, operation, outcome),
            )
        # A gated call is checked as ``tool.rpc`` and queued as ``toolrpc.<name>``. Behind the
        # worker's bridge the check must not be left as the decision for that card.
        worker = getattr(self._orch, "autonomy", None)
        call_kernel = action_kernel
        if action_kernel is not None and action_kernel == getattr(worker, "kernel_gate", None):
            call_kernel = getattr(worker, "kernel_admission", action_kernel)
        def _conversation_lookup(task):
            from .session_continuation import current_instance

            queue = getattr(self._orch, 'autonomy_queue', None)
            asked = queue.execution_conversation(task) if queue is not None else None
            if asked is None:
                return None
            session, instance = asked
            # A conversation that ended since keeps its spend, and its consent is over.
            live = current_instance(getattr(self._orch, 'checkpoints', None), session) == instance
            return session, instance if live else ''
        server = ToolRPCServer(
            secret_broker=getattr(self._orch, "secret_broker", None),
            enqueue=self._governed_enqueue,
            audit=getattr(self._orch, "intent_log", None),
            kernel=call_kernel,
            execution_context_check=_approved_execution_context,
            file_origin_lookup=_file_origin_lookup,
            conversation_lookup=_conversation_lookup,
        )
        from .session_checkouts import SessionCheckouts

        server.checkouts = SessionCheckouts(self._orch)
        from .channels.pending_input_runtime import register_clarify_tool

        register_clarify_tool(server, self._orch)
        from .channels.send_tool import register_channel_send_tool

        register_channel_send_tool(server, self._orch)
        server.register_tool(
            "image_generate", image_dispatcher.execute, gated=True,
            description="Propose one image: local ComfyUI by default, or explicit paid OpenAI cloud generation; human approval required.",
            input_schema=INPUT_SCHEMA, capability_id="tool:image_generate",
            preflight=image_dispatcher.preflight, trusted_execution=True,
            gated_intake=image_dispatcher.intake,
            schema_overrides=image_dispatcher.schema_overrides,       # H296
        )
        from .creative.video_generation import register_video_tool  # G19 (H516)
        register_video_tool(server, lambda: getattr(self._orch, "cloud_videos", None), _APPROVED_TASK.get)
        from .browser_runtime import (
            BrowserRuntime, INPUT_SCHEMA as BROWSER_RUN_SCHEMA, local_browser_ready,
        )

        def _browser_control_current(task):
            from .kernel import kernel_enabled

            try:
                worker = getattr(self._orch, 'autonomy', None)
                policy = getattr(worker, 'policy', None)
                kill = getattr(self._orch, 'kill_switch', None)
                return (kernel_enabled() and policy is not None
                        and policy.effective_mode(task.agent) == 'auto'
                        and (kill is None or not kill.is_halted('global')))
            except Exception:
                return False

        def _browser_emergency_stopped():
            from .estop import is_engaged

            kill = getattr(self._orch, 'kill_switch', None)
            try:
                return is_engaged() or (kill is not None and bool(kill.is_halted('global')))
            except Exception:
                return True

        browser_tool = BrowserRuntime(
            queue=getattr(self._orch, 'autonomy_queue', None),
            approved_task=_APPROVED_TASK.get,
            authorizer=action_kernel,
            enqueue=self._governed_enqueue,
            execution_check=lambda task: _approved_execution_context(execution_token, task),
            registration=lambda: server._tools.get('browser_run'),
            fixture_origin=_browser_fixture_origin,
            control_current=_browser_control_current,
            revalidator=getattr(getattr(self._orch, 'autonomy', None),
                                'kernel_dispatch_current', None),
            attached_browsers=lambda: getattr(self._orch, 'browser_broker', None),
            emergency_stopped=_browser_emergency_stopped,
        )
        if local_browser_ready(kernel=action_kernel, queue=browser_tool.queue,
                               fixture_origin=_browser_fixture_origin):
            server.register_tool(
                'browser_run', browser_tool.execute, gated=True,
                description='Propose one bounded browser plan on server-allowed public domains; owner approval required.',
                input_schema=BROWSER_RUN_SCHEMA, capability_id="tool:browser_run",
                consent_revision="nerva.browser_run.v1",
                preflight=browser_tool.preflight, trusted_execution=True,
                gated_intake=browser_tool.intake, parallel_safe=False,
                schema_overrides=browser_tool.schema_overrides,       # H296
                untrusted_output=True, max_result_bytes=20_000,
            )
        from .env_config import env_flag
        if env_flag("JARVIS_VIDEO_ANALYSIS"):
            from .video_analysis import INPUT_SCHEMA as VIDEO_INPUT_SCHEMA, VideoAnalysisTool

            video_tool = VideoAnalysisTool(
                approved_task=_APPROVED_TASK.get,
                execution_check=lambda task: _approved_execution_context(execution_token, task),
                kernel_check=lambda args, task: server._kernel_denial(
                    "video_analyze", args, getattr(task, "agent", None) or server.agent),
                enqueue=self._governed_enqueue,
                queue=getattr(self._orch, "autonomy_queue", None),
                router=getattr(self._orch, "llm_router", None), stt=getattr(self._orch, "stt", None),
            )
            server.register_tool(
                "video_analyze", video_tool.execute, gated=True,
                description="Analyze one scoped workspace video or public video URL with the configured video model; owner approval required.",
                input_schema=VIDEO_INPUT_SCHEMA, capability_id="tool:video_analyze",
                preflight=video_tool.preflight, classifier=video_tool.classifier,
                trusted_execution=True, gated_intake=video_tool.intake,
                schema_overrides=video_tool.schema_overrides,         # H296
                untrusted_output=True,
                max_result_bytes=16_384,
            )
        # H313 — the model may decide to say one thing aloud on one room's speaker.
        # Default-off (registered only with the Media Director on) and gated like
        # image_generate, with its own intake so the kernel sees the exact row the
        # card becomes; the approved run presents the clip through
        # CapabilityActionAPI("action:media.present", mode announce), so the kernel
        # authorizes the effect and the tool itself never reaches a driver.
        from .voice.speak_tool import register_speak_tool

        def _media_director():
            from .routers.media_director import get_director

            return get_director()

        register_speak_tool(
            server,
            director=_media_director,
            approved_task=_APPROVED_TASK.get,
            authorizer=action_kernel,
            enqueue=self._governed_enqueue,
            interrupt_budget=lambda: getattr(
                getattr(self._orch, "autonomy", None), "budget", None),
            audit=lambda: getattr(self._orch, "intent_log", None),
        )
        # H524 — a sound clip as a file: at once with a voice of this computer, on a card with any other.
        from .paths import data_path
        from .voice.clip_tool import Clips, register_clip_tool

        clips = server.sound_clips = Clips(data_path("media") / "clips_asked.json")     # read by session_background
        register_clip_tool(
            server, approved_task=_APPROVED_TASK.get,
            execution_check=lambda task: _approved_execution_context(execution_token, task),
            authorizer=action_kernel, enqueue=self._governed_enqueue, clips=clips,
        )

        from .tool_recovery import reviewed_read

        @reviewed_read
        async def _rpc_echo(args):
            return {"echo": args}

        @reviewed_read
        async def _rpc_time(args):
            return {"now": _t.time()}

        async def _rpc_desktop_run(args):
            """Actuate only after the trusted executor verifies durable approval."""
            from .capability_actions import PerformContext
            from .kernel import Decision, Verdict
            from .routers.multimodal import desktop_host_enabled, execute_desktop_steps
            from .tool_rpc import current_tool_actor

            if not desktop_host_enabled():
                return {"ok": False, "reason": "desktop_host_disabled"}
            # H287 — who asked is what the durable row says: its agent, and the origin
            # of the turn it was asked in. Each step's kernel decision is made for that
            # requester, and a run whose in-flight identity is anything else is refused
            # here, before the desktop is observed or a step reaches the kernel.
            approved = _APPROVED_TASK.get()
            queue = getattr(self._orch, "autonomy_queue", None)
            task_id = getattr(approved, "id", None)
            persisted = queue.get(task_id) if queue is not None and type(task_id) is int else None
            asked_by = getattr(persisted, "agent", None)
            asked_from = getattr(persisted, "origin", None)
            if (not isinstance(asked_by, str) or not asked_by
                    or not isinstance(asked_from, str) or not asked_from
                    or getattr(approved, "agent", None) != asked_by
                    or getattr(approved, "origin", None) != asked_from
                    or current_tool_actor() != asked_by):
                return {"ok": False, "reason": "desktop_identity_mismatch"}

            def approved_authorizer(action, capability=None):
                decision = action_kernel(action, capability=capability)
                if decision.verdict is Verdict.QUEUE:
                    return Decision(
                        Verdict.GRANT,
                        reason="durably_approved",
                        tier=decision.tier,
                        card=decision.card,
                        task_id=decision.task_id,
                    )
                return decision

            async def approved_step(_action, _args):
                return True

            return await execute_desktop_steps(
                self._orch,
                args["steps"],
                approver=approved_step,
                authorizer=approved_authorizer,
                context=PerformContext(agent=asked_by, origin=asked_from),
            )

        def _desktop_preflight(args):
            from .desktop_drivers.contract import DETAILS
            from .desktop_session import desktop_session
            from .routers.multimodal import desktop_launch_refusal
            from .tool_rpc import checking_a_card

            try:
                proposal = validate_desktop_run_args(args)
            except DesktopProposalError as exc:
                raise ToolRPCValidationError(exc.reason, detail=exc.detail) from None
            # Before a card is raised only: an accepted one answers for each of its steps.
            if desktop_session().human and not checking_a_card():
                raise ToolRPCValidationError("human_control", detail=DETAILS["human_control"])
            refused = desktop_launch_refusal(proposal["steps"])
            if refused is not None:
                raise ToolRPCValidationError(refused["reason"], detail=refused.get("detail", ""))
            return proposal

        server.register_tool(
            "desktop_run",
            _rpc_desktop_run,
            gated=True,
            parallel_safe=False,  # H399 — drives the shared desktop; never overlaps
            description=_DESKTOP_RUN_DESCRIPTION,
            # H296: the actions the step validator and this host's driver accept.
            schema_overrides=_desktop_run_overrides,
            input_schema=_DESKTOP_RUN_SCHEMA,
            capability_id="tool:desktop_run",
            preflight=_desktop_preflight,
            trusted_execution=True,
        )

        def _durable_terminal_approval(task_id):
            """True only for a running terminal row with owner or sealed machine approval.

            The local-host backend refuses to spawn anything without this, so the
            check re-reads the durable queue rather than trusting the caller —
            same shape as ``_approved_execution_context``.
            """
            queue = getattr(self._orch, "autonomy_queue", None)
            if queue is None or isinstance(task_id, bool) or not isinstance(task_id, int):
                return False
            persisted = queue.get(task_id)
            if persisted is None:
                return False
            return (
                persisted.status == "running"
                and persisted.kind == "toolrpc.terminal_run"
                and persisted.autonomy_level == "ask"
                and (_human_terminal_approval(persisted) or _rule_terminal_approval(persisted)
                     or (persisted.decision == 'smart-approve' and _smart_terminal_approved(task_id))
                     or (_owner_terminal_marker(task_id) and _owner_terminal_approved(task_id))
                     or (_consent_terminal_marker(task_id) and _consent_terminal_approved(task_id)))
                and bool(persisted.decided_by)
                and str(persisted.decided_by).lower() != "policy"
            )

        def _terminal_request_check(task_id, request):
            from .autonomy.smart_approvals import smart_policy
            from .env_config import env_flag
            from .kernel import kernel_enabled

            queue = getattr(self._orch, 'autonomy_queue', None)
            if (queue is None or not env_flag('JARVIS_TERMINAL_TARGETS')
                    or not smart_policy().command_allowed(request.get('command'))):
                return False
            task = queue.get(task_id)
            from .tool_rpc import current_tool_actor

            if task is not None and (_smart_terminal_marker(task_id) or _owner_terminal_marker(task_id)
                                     or _consent_terminal_marker(task_id)
                                     or task.decision == 'command-rule'):
                from .autonomy.approval_judge import action_is_tainted

                if (not kernel_enabled()
                        or action_is_tainted({'origin': task.origin, 'payload': task.payload})):
                    return False

            return (task is not None and task.payload.get('args') == request
                    and task.agent == current_tool_actor()
                    and _durable_terminal_approval(task_id))

        async def _rpc_terminal_run(args):
            """Run a command on a named target AFTER durable approval (GAP-9).

            Policy layers, outermost first: JARVIS_TERMINAL_TARGETS default-off
            flag → this gated tool's kernel/approval rail → the target policy
            plane (audit-chained authorize) → the transport (docker, or the
            local host behind JARVIS_TERMINAL_LOCAL_HOST). The durable task id
            comes from the executor's contextvar, never from the model's args.
            """
            from .env_config import env_flag
            from .environments import GovernedTargetRunner

            if not env_flag("JARVIS_TERMINAL_TARGETS"):
                return {"ok": False, "reason": "terminal_targets_disabled"}
            approved = _APPROVED_TASK.get()
            approved_task_id = getattr(approved, "id", None) if approved is not None else None
            from .autonomy.consent_registration import trusted_registration_key

            worker = getattr(self._orch, 'autonomy', None)
            terminal_spec = server._tools.get('terminal_run')
            registration_snapshot = (trusted_registration_key('terminal_run', terminal_spec)
                                     if terminal_spec is not None else None)
            manual_task = (approved if approved is not None
                           and (_human_terminal_approval(approved)
                                or _rule_terminal_approval(approved)) else None)
            manual_queue = getattr(self._orch, 'autonomy_queue', None)
            manual_mode = getattr(manual_queue, 'mediation_mode', None)
            manual_fingerprint = (manual_queue.execution_fingerprint(manual_task)
                                  if manual_task is not None and manual_queue is not None else None)
            manual_mediated = (manual_task is not None and any(
                getattr(manual_task, name, None) not in (None, '')
                for name in ('mediation_enqueue_id', 'mediation_enqueue_revision',
                             'mediation_scope', 'mediation_policy_revision',
                             'mediation_receipt', 'mediation_task_sha256',
                             'mediation_execution_id')
            ))

            def manual_execution_current(task_id):
                if manual_task is None:
                    return True
                if (task_id != manual_task.id or not manual_fingerprint
                        or manual_mode not in {'off', 'enforce'}
                        or (manual_mediated and manual_mode != 'enforce')
                        or self._orch.autonomy_queue is not manual_queue
                        or getattr(worker, 'queue', None) is not manual_queue
                        or manual_queue.mediation_mode != manual_mode):
                    return False
                try:
                    if manual_queue.execution_fingerprint(manual_task) != manual_fingerprint:
                        return False
                    if manual_mode == 'enforce':
                        return manual_queue.validate_mediated_execution(
                            manual_task, manual_fingerprint) is True
                    persisted = manual_queue.get(task_id)
                    return (persisted is not None and persisted.status == 'running'
                            and manual_queue.execution_fingerprint(persisted)
                            == manual_fingerprint
                            and manual_queue.mediation_mode == 'off')
                except Exception:
                    return False

            stored = getattr(approved, 'payload', None)
            child_tree = (stored[child_terminal.KEY] or {}) if isinstance(stored, dict) and child_terminal.KEY in stored else None

            def current_request(task_id, request):
                if child_tree is not None and not child_terminal.current(child_tree):
                    return False
                if approved is not None and isinstance(approved.payload, dict) and 'kanban_child' in approved.payload:
                    from .kanban.workspace_context import current_workspace

                    try:
                        binding = current_workspace()
                        if binding is None or str(binding.cwd) != approved.payload['kanban_child']['cwd']:
                            return False
                        binding.check()
                    except Exception:
                        return False
                return (self._orch.autonomy is worker
                        and self._orch.tool_rpc is server
                        and terminal_spec is not None
                        and server._tools.get('terminal_run') is terminal_spec
                        and registration_snapshot is not None
                        and trusted_registration_key('terminal_run', terminal_spec)
                        == registration_snapshot
                        and manual_execution_current(task_id)
                        and _terminal_request_check(task_id, request))

            def checkpoint_origin_lookup(task_id):
                """Read only the exact executing birth's durable provenance."""
                import uuid

                if (type(task_id) is not int or task_id <= 0 or approved is None
                        or task_id != approved.id or manual_queue is None
                        or self._orch.autonomy is not worker
                        or self._orch.autonomy_queue is not manual_queue
                        or getattr(worker, 'queue', None) is not manual_queue):
                    return None
                try:
                    task = manual_queue.get(task_id)
                    if (task is None or task.kind != 'toolrpc.terminal_run'
                            or task.created_at != approved.created_at):
                        return None
                    origin = manual_queue.checkpoint_origin_turn(task_id, task.created_at)
                    return task.created_at, str(uuid.UUID(hex=origin)) if origin else None
                except Exception:
                    return None

            child_transport = None
            if approved is not None and isinstance(approved.payload, dict) and 'kanban_child' in approved.payload:
                from .environments.local_transport import LocalHostTransport, default_timeout
                from .kanban.workspace_context import current_workspace

                binding = current_workspace()
                if binding is None or args.get('target') != 'local-host' or args.get('cwd') != str(binding.cwd):
                    return {'ok': False, 'reason': 'kanban_terminal_execution_unbound'}
                child_transport = LocalHostTransport([binding.cwd], default_timeout=default_timeout())
            elif child_tree is not None:                    # H402: the card named the sub-agent's own tree
                from .environments.local_transport import default_timeout

                if getattr(self._target_registry().snapshot(args.get("target")), "backend", "") != "local":
                    return {"ok": False, "reason": "child_tree_target",
                            "detail": "A sub-agent's command runs only in its own copy of the project, on this computer. Nothing ran."}
                if not await asyncio.to_thread(child_terminal.current, child_tree):
                    return {"ok": False, "reason": child_terminal.CHANGED, "detail": child_terminal.CHANGED_DETAIL}
                child_transport = child_terminal.transport(child_tree, timeout=default_timeout())

            # H138: a line of a terminal the owner has open gets a terminal around it and shows there.
            line = None
            if isinstance(stored, dict) and terminal_sessions.KEY in stored:
                try:
                    line = terminal_sessions.of(self._orch).run_of(approved)
                except terminal_sessions.TerminalRefused as refused:
                    return {"ok": False, "reason": refused.reason, "detail": str(refused)}

            runner = GovernedTargetRunner(
                self._target_registry(),
                getattr(self._orch, "sandbox", None),
                local_transport=child_transport if line is None else line.transport,
                authorizer=action_kernel,
                approval_check=_durable_terminal_approval,
                request_check=current_request,
                smart_approval_check=_smart_terminal_marker,
                owner_approval_check=_owner_terminal_marker,
                owner_kernel_check=getattr(worker, 'kernel_dispatch_current', None),
                consent_approval_check=_consent_terminal_marker,
                consent_kernel_check=getattr(worker, 'kernel_dispatch_current', None),
                legacy_kernel_check=getattr(worker, 'kernel_dispatch_current', None),
                checkpoint_origin_lookup=checkpoint_origin_lookup,
                holds_key=getattr(getattr(self._orch, "credential_boundary", None),
                                  "holds_known_value", None),
                processes=getattr(self._orch, "processes", None) if line is None else line,
                password=partial(worker.sudo_passwords.take, approved)
                if approved is not None and getattr(worker, "sudo_passwords", None) is not None else None,
            )
            from .action_origin import bind_action_origin, reset_action_origin

            # D05: which checkouts it changes is known by comparing them; only this computer's.
            local = getattr(self._target_registry().snapshot(args["target"]), "backend", "") == "local"
            before = await asyncio.to_thread(server.checkouts.before_command, approved_task_id, args["command"],
                                             args.get("cwd"), child_tree) if local else None
            origin_token = bind_action_origin(getattr(approved, 'origin', 'generated'))
            result = {}
            try:
                # A sub-agent may have ended by now: no reclaim takes its tree while the command runs.
                with (worktrees.lease(child_tree["path"]) if child_tree is not None else
                      terminal_sessions.counted() if line is not None else contextlib.nullcontext()):
                    result = await runner.run(
                        target=args["target"], agent=getattr(approved, 'agent', ''),
                        command=args["command"], approved_task_id=approved_task_id,
                        cwd=args.get("cwd"), timeout=args.get("timeout"),
                        background_minutes=args.get("background_minutes"), ready_port=args.get("ready_port"),
                        ready_path=args.get("ready_path"), background_output_mb=args.get("background_output_mb"),
                    )
                if child_tree is not None and "exit_code" in result:
                    result = {**result, "branch": child_tree["branch"], "confined": child_terminal.RAN}
            finally:
                reset_action_origin(origin_token)
                if line is not None:
                    line.finish(result)
                if result.get("process_id"):           # H302: what it changed is known once it ended
                    self._orch.processes.when_ended(result["process_id"], lambda _record: asyncio.ensure_future(
                        asyncio.to_thread(server.checkouts.record_command, approved_task_id, before)))
                else:
                    await asyncio.to_thread(server.checkouts.record_command, approved_task_id, before)
            from .security.log_redaction import SecretRedactionFilter

            output_redactor = SecretRedactionFilter()
            for stream in ("stdout", "stderr"):
                if isinstance(result.get(stream), str):
                    # The transport already exposes this validated directory as
                    # metadata. Do not mistake its exact pwd echo for a secret;
                    # broker redaction still applies before ToolRPC returns it.
                    if (stream == "stdout" and result.get("cwd")
                            and result[stream].rstrip("\r\n") == result["cwd"]):
                        continue
                    result[stream] = output_redactor.redact_text(result[stream])
            from . import project_context   # H594: the terminal moved into a project directory

            if approved_task_id is not None and args.get("cwd"):
                await asyncio.to_thread(project_context.note_terminal, approved_task_id, result, args["cwd"])
            if approved_task_id is not None:
                # G5 — a finished verify command is evidence (passive; never changes the result).
                from .environments.local_transport import default_roots
                from .verify import evidence as verify_evidence

                args = {**args, "cwd": args.get("cwd") or (str(default_roots()[0]) if local else None)}
                try:
                    await asyncio.to_thread(verify_evidence.record_terminal, approved_task_id, args, result,
                                            audit=getattr(self._orch, "intent_log", None))
                except Exception:
                    logger.warning("verify evidence not recorded", exc_info=True)
            return result

        def _terminal_intake(actor, args):
            """Finalize the typed terminal task before its kernel/intake decision."""
            from .kanban.context import current_context, scope_is_bound

            board_scope = current_context()
            from .kanban.child_tools import ChildToolAdapter

            child_adapter = ChildToolAdapter(self.kanban_dispatcher())
            if scope_is_bound() and (board_scope is None or board_scope.task_id is not None
                                     or board_scope.run_id is not None):
                try:
                    child = child_adapter.prepare(actor, 'terminal_run', args, {})
                except ToolRPCValidationError as exc:
                    raise ToolRPCValidationError('kanban_terminal_execution_unbound') from exc
            else:
                child = None
            if child is not None and args.get("background_minutes") is not None:
                raise ToolRPCValidationError("background_unsupported", detail="A board worker's command ends with its card, so it "
                                                                              "cannot stay in the background. Nothing ran.")
            from .approval_outcomes import tool_approval_scope
            from .autonomy.approval_grouping import model_request_scope
            from .autonomy.consent_registration import trusted_registration_key
            from .kernel import Action, Decision, Verdict, kernel_enabled

            worker = getattr(self._orch, 'autonomy', None)
            if not callable(getattr(worker, 'govern_enqueue', None)):
                raise ToolRPCValidationError('terminal_intake_unavailable')
            self._wire_owner_once_prompts()
            self._wire_consent_prompts()
            from .subagents import delegated_title

            title = delegated_title("Tool 'terminal_run' via RPC")
            payload = {'tool': 'terminal_run', 'target': 'terminal_run', 'args': dict(args),
                       **child_adapter.payload(child), **(child_terminal.request_facts() if child is None else {}),
                       **terminal_sessions.request_facts()}
            _refuse_at_closed_door(worker, actor, 'toolrpc.terminal_run')
            # Production worker intake owns the bridge and creates one exact
            # typed Action; do not leave a broad tool.rpc decision for that CAS.
            if action_kernel is not None and kernel_enabled():
                decision = action_kernel(Action(kind='toolrpc.terminal_run', agent=actor,
                                                title=title, payload=payload))
                if not isinstance(decision, Decision) or decision.verdict is Verdict.DENY:
                    raise ToolRPCValidationError('kernel_denied')
            spec = server._tools.get('terminal_run')
            with tool_approval_scope('terminal_run'), model_request_scope(
                actor=actor, tool='terminal_run', args=args,
                epoch=spec.get('_grouping_epoch') if spec else None,
                registration_is_live=lambda: server._tools.get('terminal_run') is spec,
                registration_key=spec.get('_consent_registration_key') if spec else None,
                registration_key_is_live=lambda candidate: (
                    server._tools.get('terminal_run') is spec
                    and trusted_registration_key('terminal_run', spec) == candidate
                ),
            ):
                task_id = worker.govern_enqueue(actor, 'toolrpc.terminal_run', title,
                                                payload=payload, risk_tier=3,
                                                autonomy_level='ask', origin='generated')
            child_adapter.bind(child, task_id)
            prompts = getattr(worker, '_owner_once_prompts', None)
            if prompts is not None:
                prompts.register_invocation(
                    task_id, check=lambda: (server._tools.get('terminal_run') is spec
                                              and getattr(self._orch, 'autonomy', None) is worker),
                )
            consent_prompts = getattr(worker, '_consent_prompts', None)
            if consent_prompts is not None:
                consent_prompts.register_invocation(
                    task_id, check=lambda: (server._tools.get('terminal_run') is spec
                                              and getattr(self._orch, 'autonomy', None) is worker),
                )
            from . import project_context
            from .verify import evidence as verify_evidence

            project_context.note_task(task_id)
            verify_evidence.note_task(task_id)   # G5: its result counts for this session
            server.checkouts.note_task(task_id)
            subagent_files.note_asked("terminal_run", args, task_id)        # H197
            if args.get("background_minutes") is not None:
                from .subagents import conversation_origin

                from .environments.local_transport import default_roots
                from .verify.project import app_root

                # H588: a folder of another machine is no project of this one.
                here = getattr(self._target_registry().snapshot(args.get("target")), "backend", "") == "local"
                self._orch.processes.asked_in(task_id, conversation_origin(), app_root(
                    args["command"], args.get("cwd") or default_roots()[0]) if here else "")
            return task_id

        async def _terminal_review(actor, args, task_id):
            from .autonomy.terminal_review import review_terminal_task

            worker = getattr(self._orch, 'autonomy', None)
            spec = server._tools.get('terminal_run')
            try:
                from .autonomy.chat_edits import run_permitted
                from .autonomy.command_rules import DECISION, RUN_WAIT_SECONDS

                ran = await run_permitted(worker, 'terminal_run', task_id, DECISION, RUN_WAIT_SECONDS)
                if ran is not None:
                    return ran
                return await review_terminal_task(
                    worker, actor=actor, args=args, task_id=task_id,
                    registration_is_live=lambda: (server._tools.get('terminal_run') is spec
                                                   and getattr(self._orch, 'autonomy', None) is worker),
                )
            finally:
                prompts = getattr(worker, '_owner_once_prompts', None)
                if prompts is not None:
                    prompts.release_invocation(task_id)
                consent_prompts = getattr(worker, '_consent_prompts', None)
                if consent_prompts is not None:
                    consent_prompts.release_invocation(task_id)
                worker._settle_terminal_denial(task_id)

        def _terminal_screen(args):
            """Refused before a card or a reviewing model sees it: a command the runner finds too
            long or the floor never runs (H481), and one that spells out a key the hub holds (H493)."""
            from .environments.execution import _MAX_COMMAND_CHARS
            from .tool_rpc import ToolRPCValidationError, checking_a_card

            if len(str(args.get("command") or "")) > _MAX_COMMAND_CHARS:
                # The runner refuses it even once approved, and reading it would hold the hub.
                raise ToolRPCValidationError(
                    "command_too_long", detail=f"A terminal command has at most {_MAX_COMMAND_CHARS} characters. "
                                               "Nothing ran.")
            # What the command itself is refused for comes first: no target changes it, so the
            # answer is not to switch one on and ask again.
            from .environments.terminal_contract import hardline_match

            rule = hardline_match(args.get("command") or "")
            if rule is not None:
                raise ToolRPCValidationError(
                    "hardline_denied",
                    detail=f"The terminal never runs this command ({rule}), and no approval can. "
                           "It was not put to the owner and nothing ran.")
            if not checking_a_card():
                args = self._with_target(args)      # H219: settled now, and read on the card
                # H402: what a sub-agent asks for is held to its own tree
                args = child_terminal.bind_request(
                    args, is_local=getattr(self._target_registry().snapshot(args.get("target")), "backend", "") == "local",
                    local_target=self._background_target())
            elif not args.get("target"):            # changed on its card: nobody saw where it would run
                raise ToolRPCValidationError("target_missing", detail="This request names no execution target. Nothing ran.")
            boundary = getattr(self._orch, "credential_boundary", None)
            if boundary is not None and boundary.holds_known_value(
                    f"{args.get('command') or ''}\n{args.get('cwd') or ''}"):
                raise ToolRPCValidationError("raw_credential_refused")
            if any(args.get(key) is not None for key in ("background_minutes", "ready_port", "ready_path", "background_output_mb")):
                backend = getattr(self._target_registry().snapshot(args.get("target")), "backend", "")
                wrong = ("Only a command on this computer or on a machine declared for SSH can stay in the background."
                         if backend not in ("local", "ssh", "") else         # "": gone since the card; the runner says so
                         f"{'background_output_mb' if args.get('ready_port') is None else 'ready_port'} goes with background_minutes."
                         if args.get("background_minutes") is None else
                         "ready_port is a port of this computer, and the program would be on another one. Leave it out."
                         if backend == "ssh" and args.get("ready_port") is not None else
                         "ready_path goes with ready_port." if args.get("ready_path") and not args.get("ready_port") else
                         "A program in the background ends after background_minutes. Leave timeout out."
                         if args.get("timeout") is not None else "")
                if wrong:
                    raise ToolRPCValidationError("background_unsupported", detail=f"{wrong} Nothing ran.")
                if backend == "ssh" and args.get("background_output_mb") is None and not checking_a_card():
                    args = {**args, "background_output_mb": OUTPUT_MB}         # H588: the card names it
            return args

        server.register_tool(
            "terminal_run",
            _rpc_terminal_run,
            gated=True,
            preflight=_terminal_screen,
            gated_intake=_terminal_intake,
            gated_review=_terminal_review,
            # H399 — its review runs the command inside the model step, so no other
            # call of that step (a read of the tree it changes) may overlap it.
            parallel_safe=False,
            description="Run one bounded shell command on a named governed target. For a build, a server or "
                        "another program that takes longer than ten minutes, give background_minutes: it goes on "
                        "while you do other work, and the process tool reads, waits for and stops it. On an SSH target "
                        "it goes on also when this hub is off or the connection is lost.",
            input_schema={
                "type": "object",
                "properties": {
                    "target": {"type": "string", "maxLength": 64,
                               "description": "Where it runs. Leave it out for the target the owner chose."},
                    "command": {"type": "string", "maxLength": 4000},
                    "cwd": {"type": "string", "maxLength": 1024},
                    "timeout": {"type": "integer", "minimum": 1, "maximum": 600},
                    "background_minutes": {
                        "type": "integer", "minimum": 1, "maximum": MAX_MINUTES,
                        "description": "Keep it running in the background for at most this long, on this computer or an SSH "
                                       "target."},
                    "background_output_mb": {
                        "type": "integer", "minimum": 1, "maximum": MAX_OUTPUT_MB,
                        "description": "With background_minutes: end it once it printed more than this "
                                       f"({OUTPUT_MB} on an SSH target when absent)."},
                    "ready_port": {
                        "type": "integer", "minimum": 1, "maximum": 65535,
                        "description": "With background_minutes: the local port the program serves HTTP on. "
                                       "The hub says when it answers."},
                    "ready_path": {
                        "type": "string", "maxLength": 201, "pattern": "^/[!-~]{0,200}$",
                        "description": "With ready_port: the page that answers once the program is ready (/ when absent)."},
                },
                "required": ["command"],
                "additionalProperties": False,
            },
            capability_id="tool:terminal_run",
            trusted_execution=True,
            schema_overrides=self._terminal_run_overrides,
            consent_revision="nerva.terminal_run.v1",
        )

        queue = getattr(self._orch, 'autonomy_queue', None)
        bind_consent = getattr(queue, 'bind_consent_resolver', None)
        if callable(bind_consent):
            from .autonomy.terminal_consent_runtime import build_terminal_consent_resolver

            bind_consent(build_terminal_consent_resolver(
                self._orch, self._target_registry, server, server._tools['terminal_run'],
            ))

        async def _rpc_desktop_plan(args):
            """T-0.25 / DRA-43 — the row's own "model ToolRPC registration".

            Ungated for the same reason as operator_plan: it plans and never
            executes. Running a returned step still means desktop_run, which is
            gated and approval-railed.
            """
            from .desktop_control import plan

            return plan(
                args.get("kind"),
                app=args.get("app"),
                action=args.get("action"),
                value=args.get("value"),
            )

        server.register_tool(
            "desktop_plan",
            _rpc_desktop_plan,
            description="Plan an allowlisted app launch (kind launch, app) or system action (kind os_action, "
                        "action, value) as a step for desktop_run; never executes it. Actions: volume_set and "
                        "brightness_set (value 0-100), volume_mute (value true or false), media_playpause, "
                        "media_next, media_prev, lock_screen, sleep_display, screenshot.",
            input_schema={
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "maxLength": 16},
                    "app": {"type": "string", "maxLength": 64},
                    "action": {"type": "string", "maxLength": 32},
                    "value": {},
                },
                "required": ["kind"],
                "additionalProperties": False,
            },
            capability_id="tool:desktop_plan", risk="read_only",  # H325: plans; desktop_run acts
        )

        async def _rpc_operator_plan(args):
            """H28.2 / DRA-22 / DRA-42 — choose API → CLI → structured UI for a goal.

            Ungated because it selects and never executes: the returned id still
            has to be run through its own governed surface, which keeps the kernel
            and approval boundaries intact.
            """
            from .operator_router import plan_payload

            try:
                return plan_payload(
                    args["goal"],
                    orch=self._orch,
                    params=args.get("params") or {},
                    allow_visual_fallback=bool(args.get("allow_visual_fallback")),
                )
            except ValueError as exc:
                return {"ok": False, "reason": str(exc)}

        server.register_tool(
            "operator_plan",
            _rpc_operator_plan,
            description="Select the governed operator surface for a goal; never executes it.",
            input_schema={
                "type": "object",
                "properties": {
                    "goal": {"type": "string", "maxLength": 4000},
                    "params": {
                        "type": "object",
                        "maxProperties": 32,
                        "additionalProperties": True,
                    },
                    "allow_visual_fallback": {"type": "boolean"},
                },
                "required": ["goal"],
                "additionalProperties": False,
            },
            capability_id="tool:operator_plan", risk="read_only",  # H325: selects; never acts
        )

        server.register_tool(
            "echo",
            _rpc_echo,
            description="Return the provided values.",
            input_schema={
                "type": "object",
                "properties": {"value": {"type": "string"}},
                "required": ["value"],
                "additionalProperties": False,
            },
            capability_id="tool:echo", risk="read_only",
        )
        server.register_tool(
            "time",
            _rpc_time,
            description="Return the current Unix timestamp.",
            input_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            capability_id="tool:time", risk="read_only",
        )
        # Hermes absorption 3a — the model may search what was actually said. Read-only,
        # inside the data root, bounded, and every hit is scanned for injection before it
        # reaches the model. Guest exclusion applies at offer and again at execution.
        from .memory.session_search import register_session_search

        # H443: a hit from a conversation known to be unclean taints the turn.
        register_session_search(server, trust=self._session_trust_check(), orch=self._orch)
        # 1.1.0 operator wave — governed file read/list/search/write/delete. Default-off:
        # register_file_tools returns [] and touches nothing unless JARVIS_FILE_TOOLS
        # is set. The two mutating tools are gated, so they can only run from an
        # owner-approved durable task, and each write crosses the Action Kernel with
        # a snapshot already taken so the rollback contract is real.
        from .file_tools import FileTools, register_file_tools
        from .tool_result_store import default_root as spill_root

        # H661 — `file_read` also gets the tool-result spill directory as a read-only
        # door for exact spill names, so an owner's JARVIS_FILE_ROOTS cannot strand the
        # file a spilled result's notice tells the model to page. Inert while the file
        # tools are off: nothing is registered, and the probe below says no.
        file_tools = FileTools.from_env(
            authorizer=action_kernel,
            audit=getattr(self._orch, "intent_log", None),
            spill_dirs=(spill_root(),),
        )
        def _file_mutation_intake(actor, name, args, labels):
            """Queue the registered, finalized file operation under its exact kind."""
            from .kanban.child_tools import ChildToolAdapter
            from .kernel import Action, Decision, Verdict, kernel_enabled
            from .approval_outcomes import tool_approval_scope

            child_adapter = ChildToolAdapter(self.kanban_dispatcher())
            child = child_adapter.prepare(actor, name, args, labels)
            worker = getattr(self._orch, 'autonomy', None)
            if name not in {'file_write', 'file_patch', 'file_delete'} or not callable(getattr(worker, 'govern_enqueue', None)):
                raise ToolRPCValidationError('file_intake_unavailable')
            title = f"Tool '{name}' via RPC"
            notice = (labels or {}).get('notice')
            if isinstance(notice, str) and notice:
                title += f" — {notice}"
            edits = getattr(worker, 'chat_edits', None)
            if edits is not None and (why := edits.why_asks()):
                title += f" — {why}"         # H066: the card says why the permission was not used
            from .subagents import delegated_title

            title = delegated_title(title)
            payload = {'tool': name, 'target': name, 'args': dict(args),
                       **dict(labels or {}), **child_adapter.payload(child)}
            _refuse_at_closed_door(worker, actor, 'toolrpc.' + name)
            if action_kernel is not None and kernel_enabled():
                decision = action_kernel(Action(kind='toolrpc.' + name, agent=actor,
                                                title=title, payload=payload))
                if not isinstance(decision, Decision) or decision.verdict is Verdict.DENY:
                    raise ToolRPCValidationError('kernel_denied')
            from .autonomy.approval_grouping import model_request_scope
            from .autonomy.consent_registration import trusted_registration_key

            spec = server._tools.get(name)
            with tool_approval_scope(name), model_request_scope(
                actor=actor, tool=name, args=args,
                epoch=spec.get('_grouping_epoch') if spec else None,
                registration_is_live=lambda: server._tools.get(name) is spec,
                registration_key=spec.get('_consent_registration_key') if spec else None,
                registration_key_is_live=lambda candidate: (
                    server._tools.get(name) is spec and trusted_registration_key(name, spec) == candidate
                ),
            ):
                task_id = worker.govern_enqueue(actor, 'toolrpc.' + name, title,
                                               payload=payload, risk_tier=3,
                                               autonomy_level='ask', origin='generated')
            child_adapter.bind(child, task_id)
            from .verify import evidence as verify_evidence   # G5: the edit counts for this session

            verify_evidence.note_task(task_id)
            server.checkouts.note_task(task_id)
            subagent_files.note_asked(name, args, task_id)                  # H197
            return task_id

        worker = getattr(self._orch, 'autonomy', None)
        if worker is not None:
            # H066, H192: the owner's timed permission for file edits in one chat and folder.
            from .autonomy.chat_edits import ChatEdits

            worker.chat_edits = ChatEdits(self._orch, file_tools,
                                          enabled=lambda: server.allows("file_write"))
            # H482: the owner's command rules, and the ones the audited history suggests.
            from .autonomy.command_rules import CommandRules

            worker.command_rules = CommandRules(self._orch, self._target_registry)
            # H226: the password the owner types with the yes to a `sudo` command.
            from .environments.sudo_password import SudoPasswords

            worker.sudo_passwords = SudoPasswords(self._target_registry)
            worker.chat_trust = self._session_trust_check()   # H485: read by the guardian

        async def _file_mutation_review(name, task_id):
            current = getattr(self._orch, 'autonomy', None)
            edits = getattr(current, 'chat_edits', None)
            ran = await edits.run_now(current, name, task_id) if edits is not None else None
            if ran is not None or current is None:
                return ran
            from .autonomy.terminal_review import review_file_edit

            spec = server._tools.get(name)
            return await review_file_edit(
                current, tool=name, task_id=task_id,
                registration_is_live=lambda: (server._tools.get(name) is spec
                                              and getattr(self._orch, 'autonomy', None) is current))

        register_file_tools(server, file_tools, mutation_intake=_file_mutation_intake,
                            mutation_review=_file_mutation_review)

        def _spill_readable(path: str) -> bool:
            # H661 — a spill notice names `file_read(path=…)` only when that call would
            # be answered: the tool is registered and not fenced off by a job toolset,
            # the turn in flight was offered it, and the live scope (or the spill door)
            # opens this very path. Registered alone is not reachable.
            from .job_toolsets import allows

            if not server.allows("file_read") or not allows("file_read"):
                return False
            offer = _TURN_TOOL_OFFER.get()
            if offer is not None and "file_read" not in offer:
                return False
            return file_tools.reaches(path)
        # Hermes absorption 5a — the model can look things up and search its own memory.
        # What it reads is declared data: the two web tools are registered
        # untrusted_output, search_memory declares taint per hit, and the tool loop fences
        # every such result and marks the turn. Who may ask is still the tool profile's
        # decision (3b); the plugin and the memory manager are read per call, so a plugin
        # that appears or disappears after boot is honoured without a re-wire.
        from .web_tools import register_web_tools

        register_web_tools(
            server,
            lambda: (getattr(self._orch, "plugins", None) or {}).get("websearch"),
        )
        # H311, H519 — the model asks about a picture it names, or a part of it. A picture leaves
        # this computer for an image model only from an approved card.
        from .kanban.workspace_context import file_tools_for_workspace
        from .vision_tool import LOOP_SECONDS as LOOK_LOOP_SECONDS
        from .vision_tool import generated_picture, register_vision_tools

        register_vision_tools(
            server,
            files=lambda: file_tools_for_workspace(file_tools),
            generated=lambda artifact_id: generated_picture(self._orch, artifact_id),
            queue=lambda: getattr(self._orch, "autonomy_queue", None),
            secret_broker=getattr(self._orch, "secret_broker", None),
        )
        # G14 — the owner's A2A peers as tools (the adopted Hermes client tools). Off unless
        # JARVIS_A2A_ENABLED; a2a_call / a2a_orchestrate are gated (they send the owner's
        # text off the box), every answer is untrusted output.
        from .a2a_outbound import A2AOutbound, register_a2a_tools
        from .routers.a2a import _get_a2a_registry

        def _a2a_kernel():
            from .kernel.binding import make_action_kernel

            return make_action_kernel(self._orch)

        outbound = A2AOutbound(
            _get_a2a_registry,
            secret_broker=lambda: getattr(self._orch, "secret_broker", None),
            kernel=_a2a_kernel,
        )
        # H246: what was asked of other agents; the answer of another Nerva comes later.
        bind_external_orchestrator_attribute(self._orch, "a2a_outbound", outbound)
        register_a2a_tools(server, outbound)
        # H421 — a coding agent that is not Nerva's, shut into a tree of its own: a run is a sub-agent with
        # another runtime. Offered while the owner has added one; every start is a card.
        from . import outside_agents

        bind_external_orchestrator_attribute(
            self._orch, "outside_agents", outside_agents.OutsideAgents(
                halted=self._subagent_halt, tree=lambda ident: self._project_tree(ident, approved=True)))
        outside_agents.register(server, lambda: self._orch.outside_agents, lambda: self._orch.subagents, outside_agents.Origins())
        from .memory.rag_tool import register_search_memory

        register_search_memory(
            server,
            lambda: getattr(getattr(self._orch, "memory", None), "recall", None),
            trust=self._session_trust_check(),
        )
        from .memory.second_brain import register_second_brain_tools
        from .memory.second_brain import sources_configured, tool_backend_local
        from .orchestrator import current_principal

        register_second_brain_tools(
            server,
            local_only=lambda: (current_principal().admin is True
                                and current_principal().channel == "web"
                                and tool_backend_local()),
            visible=lambda: (sources_configured()
                             and current_principal().admin is True
                             and current_principal().channel == "web"),
        )

        previous_acquisition = getattr(self._orch, "acquisition", None)
        retire_routes = getattr(previous_acquisition, "retire_extension_command_routes", None)
        if callable(retire_routes):
            retire_routes()
        acquisition = AcquisitionRuntime(
            enabled=lambda: (getattr(self._orch, "acquisition", None) is acquisition
                             and _get_setting("acquisition.enabled", False) is True),
            commands=getattr(self._orch, "commands", None),
        )
        bind_external_orchestrator_attribute(self._orch, "acquisition", acquisition)
        # Read routing metadata only; no sandbox runs during startup.
        acquisition.restore_extension_commands()

        # Hermes absorption 3b — least privilege at the moment of offering: the profile
        # (agent × surface × principal) decides which registered tools this turn's model
        # even sees. Principal and origin are read per call, so a Telegram guest's turn and
        # the owner's HUD turn resolve differently on the same runtime.
        def _turn_principal():
            from .orchestrator import current_principal

            return current_principal()

        from .kanban import chats as kanban_chats
        from .kanban.runtime import register_kanban_tools
        from .paths import data_path
        register_kanban_tools(
            server,
            home=lambda: data_path("kanban"),
            enabled=lambda: _get_setting("llm.kanban", False) is True,
            principal=_turn_principal,
            session_id=lambda: str(getattr(self._orch, "session_id", "") or "") or None,
            profiles=lambda: tuple(getattr(self._orch, "agents", {}) or {}),
            network=self.kanban_network,
            router=lambda: getattr(self._orch, "llm_router", None),
            subscriber=lambda who, session: kanban_chats.on_create(self._orch, who, session),
        )

        def _agent_tool_patterns(agent_id):
            config = getattr(self._orch, "config", None)
            live = getattr(config, "live_tools", None)       # H672: the list as the file says now
            if callable(live):
                return live(agent_id)
            agents = getattr(config, "agents", None) or {}
            return getattr(agents.get(agent_id), "tools", None)

        def _on_shared_session() -> bool:
            # H315 review — what a session-scoped tool keeps on the HUD's shared session is the
            # owner's (no probe: fail closed). H435: a public door's caller keeps nothing either.
            from .session_access import public_session
            probe = getattr(self._orch, "on_shared_session", None)
            return not callable(probe) or bool(probe()) or public_session(getattr(self._orch, "session_id", None))

        # K1 — the model may write one script that orchestrates many tool calls. Off
        # unless `llm.execute_code` is on, and registered last on purpose: the tool
        # offers a script exactly the tools registered above, minus itself, narrowed by
        # this same profile. It is composed with the two resolvers rather than reading
        # them itself so the authority it binds (K0) comes from the host, never from an
        # argument.
        from .code_tools import register_code_tools
        from .code_env import CodeEnvRegistry

        code_environment = CodeEnvRegistry()
        # H026 — a /<bundle> load declares its members' required_env through the same
        # registry skill_view uses (Orchestrator._bundle_prompt_block reads it here).
        bind_external_orchestrator_attribute(self._orch, "code_environment", code_environment)

        def _redact_code_project(text):
            # Secret sources may be initialized lazily after tool composition.
            redact = getattr(getattr(self._orch, "secret_broker", None), "redact", None)
            if not callable(redact):
                from .code_context import ProjectSnapshotError
                raise ProjectSnapshotError("redactor_unavailable")
            return redact(text)

        def _execute_code_usable() -> bool:
            # H295 — hide execute_code from the turn's offer when no isolated Docker/WASM
            # sandbox backend is reachable, instead of offering it and refusing at call time
            # with sandbox_not_isolated. Cached (~30 s TTL + ~60 s last-known-good grace).
            # A machine the owner chose instead (H540) is not asked here: a call names what it lacks.
            if code_requests.chosen():
                return True
            box = getattr(self._orch, "sandbox", None)
            probe = getattr(box, "is_isolated", None)
            if not callable(probe):
                return False
            return bool(probe())

        # H302 — what an approved terminal_run left running on this computer, and the ungated tool
        # that reads, waits for and stops it.
        from .environments.processes import Processes
        from .estop import is_engaged
        from . import session_processes
        from .process_commands import note_check, note_server, register_process_tool

        processes = getattr(self._orch, "processes", None)
        if processes is None:
            def _process_stop(row) -> str:
                if is_engaged():
                    return "estop"
                kill = getattr(self._orch, "kill_switch", None)
                if kill is not None:
                    agent = str((row.get("agent") if isinstance(row, dict) else "") or "").strip()
                    if kill.is_halted(agent or "global"):
                        return "kill_switch"
                return ""

            processes = Processes(estop=_process_stop)
            bind_external_orchestrator_attribute(self._orch, "processes", processes)
        processes.on_ready.append(partial(note_server, self._orch))
        processes.on_end.append(partial(note_server, self._orch))
        processes.on_end.append(partial(note_check, self._orch))
        register_process_tool(server, processes=lambda: getattr(self._orch, "processes", None),
                              usable=lambda: bool(self._background_target() or self._background_elsewhere()),
                              elsewhere=lambda record: session_processes.elsewhere(
                                  self._orch, record, str(getattr(self._orch, "session_id", "") or "")))

        kernels = self._session_kernels(_get_setting)
        # H305/H540 — the card that asks the owner for code, and the machine the owner may have named for it.
        from .code_requests import CodeRequests

        code_requests = CodeRequests(
            server, settings=_get_setting, registry=self._target_registry,
            image=str(_get_setting("llm.execute_code_image", "") or "").strip(),
            cell_seconds=float(getattr(getattr(self._orch, "sandbox", None), "timeout", 30) or 30),
            idle_seconds=float(_get_setting("llm.execute_code_idle_ttl", 900) or 900),
            queue=lambda: getattr(self._orch, "autonomy_queue", None),
        )
        register_code_tools(
            server,
            requests=code_requests,
            available=_execute_code_usable,
            refusal_for=lambda who, row: self._tool_profile.refusal_for(who, row),     # H672, wired below
            sandbox=lambda: getattr(self._orch, "sandbox", None),
            settings=_get_setting,
            agent_patterns=_agent_tool_patterns,
            principal=_turn_principal,
            session_id=lambda: str(getattr(self._orch, "session_id", "") or ""),
            # A script's reach is narrowed as the turn's offer is, the shared session included.
            shared_session=_on_shared_session,
            # K2 — a resident interpreter per authorized session, behind its own
            # switch. Docker only and pinned by digest: a kernel that survives an
            # hour deserves the pin the acquisition profile already demands, and a
            # moving tag is a different program tomorrow.
            kernels=kernels,
            authorizer=action_kernel,
            environment_registry=code_environment,
            project_redactor=_redact_code_project,
            credential_boundary=getattr(self._orch, "credential_boundary", None),
            # H305/H595 — a run's stdout over the ceiling is spooled to disk as it
            # arrives and the result names the file, instead of the bytes being
            # dropped. Same store and same retention as a spilled tool result.
            result_store=ToolResultStore(
                retention_seconds=float(
                    _get_setting("llm.tool_result_retention_seconds", 86400) or 86400),
                max_files=int(_get_setting("llm.tool_result_max_files", 512) or 512),
                # H661 — the notice names `file_read` only when it can page this file
                # from this turn; a call that would be refused is no recipe.
                read_back=_spill_readable,
            ),
        )
        # K3 — the operator surface reads and resets what K2 owns, so the manager has
        # to be reachable from a route. Bound even when it is None: "sessions are off"
        # is a state the status route has to be able to report honestly.
        bind_external_orchestrator_attribute(self._orch, "session_kernels", kernels)

        def _browser_session_bound() -> bool:
            session_id = str(getattr(self._orch, "session_id", "") or "")
            broker = getattr(self._orch, "browser_broker", None)
            has_session = getattr(broker, "has_bound_session", None)
            if callable(has_session) and session_id:
                return bool(has_session(session_id))
            return False

        tool_profile = self._tool_profile = ToolProfileResolver(
            settings=_get_setting,
            agent_patterns=_agent_tool_patterns,
            principal=_turn_principal,
            shared_session=_on_shared_session,
            session=lambda: None if _on_shared_session() else getattr(self._orch, "session_id", None),
            as_stored=getattr(self._orch, "settings_as_stored", None),   # H672: another process's write counts
            check_fns=server.availability_checks,  # H294: what each registrar declared
            bypass_check_cache=_browser_session_bound,
        )
        # H315 — the model keeps a checklist of the turn's work and re-reads it on every
        # call. Ungated: it writes the session's own list, which the owner reads next to
        # the approval queue with each item's posture and taint. On the shared session
        # only an owner's turn keeps one.
        from .todo_tool import register_todo_tool

        register_todo_tool(
            server,
            session_id=lambda: str(getattr(self._orch, "session_id", "") or ""),
            posture=lambda: tool_profile.posture().key,
            shared_session=_on_shared_session,
        )
        from .job_proposal_tool import register_job_proposal_tool

        register_job_proposal_tool(server, runner=lambda: getattr(self._orch, "jobs", None))
        # H314 — the model writes its long-term memory (the LivingMemory core and user
        # rings): owner-operator turns only, audited in the intent log, undoable.
        from .memory_tool import register_memory_tool, switched_on

        def _living_memory():
            cog = getattr(self._orch, "cognition", None)
            if cog is None or not cog.sub_enabled("memory_enabled"):
                return None
            return cog.module("memory")

        register_memory_tool(
            server,
            living=_living_memory,
            orchestrator=lambda: self._orch,
            # H422: the owner's memory switch (memory.core_enabled), which no posture sets.
            switch=lambda: switched_on(getattr(self._orch, "get_setting", None)),
            audit=lambda: getattr(self._orch, "intent_log", None),
            posture=lambda: tool_profile.posture().key,
        )
        # H318 + H340 — the model lists and reads its skills under the catalog's trust
        # gates (the body rendered with its template variables) and proposes changes into
        # the governed pipeline; nothing here writes a live SKILL.md.
        from .skills.tools import register_skill_tools

        register_skill_tools(
            server,
            loader=lambda: getattr(self._orch, "skills", None),
            proposals=lambda: getattr(self._orch, "skill_proposals", None),
            batches=lambda: getattr(self._orch, "skill_batches", None),
            approvals=lambda: getattr(self._orch, "action_approvals", None),
            session_id=lambda: str(getattr(self._orch, "session_id", "") or ""),
            posture=lambda: tool_profile.posture().key,
            settings=_get_setting,
            environment_registry=code_environment,
            principal=_turn_principal, shared_session=_on_shared_session,
        )
        # H342 — a skill's own script in the closed sandbox, with the values the owner stored
        # for it. Gated: every run is a card that names all of it.
        from .skills.isolated_run import register_skill_run_tool

        register_skill_run_tool(server, loader=lambda: getattr(self._orch, "skills", None),
                                sandbox=lambda: getattr(self._orch, "sandbox", None),
                                audit=lambda: getattr(self._orch, "intent_log", None))
        # H309 — the model points at the owner's HUD (a tip, or a short tour) through
        # the canvas; ungated, named anchors only, marked when an untrusted turn wrote it.
        from .pointer_tool import register_pointer_tool

        register_pointer_tool(server, canvas=lambda: getattr(self._orch, "canvas", None),
                              posture=lambda: tool_profile.posture().key)
        # H400 — the model hands self-contained tasks to isolated sub-agents. Off unless
        # `llm.delegate_task` is on (off = not registered). It adds no second way to
        # start a child: it calls the SubAgentManager the owner routes call, so the
        # emergency stop, the spawn pause, the caps and the timeout are the same gate.
        # Who is calling, what the turn was offered, the approval mode and the agent
        # roster are read from the host at each call, never from an argument.
        from .delegate_tool import loop_timeout_seconds, register_delegate_tool

        def _delegate_mode(agent_id):
            from .autonomy.mode import describe

            return describe(self._orch, agent_id)["effective"]

        register_delegate_tool(
            server,
            settings=_get_setting,
            manager=lambda: getattr(self._orch, "subagents", None),
            principal=_turn_principal,
            offer=_TURN_TOOL_OFFER.get,
            mode=_delegate_mode,
            agents=lambda: getattr(self._orch, "agents", None) or {},
            authorizer=action_kernel,
        )

        def _profile_and_note_offer(agent_id, tools):
            # H661 — the same decision, unchanged, plus a note of what it offered in the
            # turn's context, so a spilled result further down this turn names
            # `file_read` only if the turn can call it (see _TURN_TOOL_OFFER). Noted
            # only from inside a task — the loop always runs in one, in its own copied
            # context — so a synchronous caller cannot leave an offer behind in a
            # context that outlives it.
            offered, decision = tool_profile(agent_id, tools)
            try:
                in_task = asyncio.current_task() is not None
            except RuntimeError:
                in_task = False
            if in_task:
                _TURN_TOOL_OFFER.set(
                    frozenset(str(tool.get("name") or "") for tool in offered))
            return offered, decision

        def _guidance_context(agent_id):
            # Presentation follows the authenticated turn, never the prompt text.
            # Missing/unreadable advice does not change the profiled tool offer.
            config = _get_setting("llm.operating_guidance", None)
            if not isinstance(config, dict) or config.get("enabled") is not True:
                return None
            agents = config.get("agents", {})
            if not isinstance(agents, dict) or len(agents) > 256:
                return None
            specific = agents.get(agent_id, {})
            if not isinstance(specific, dict) or specific.get("enabled", True) is not True:
                return None
            flags, overrides = config.get("flags", {}), specific.get("flags", {})
            if not isinstance(flags, dict) or not isinstance(overrides, dict):
                return None
            from . import reply_attachments, session_runtime
            from .execution_guidance_context import execution_guidance_context

            surface = _turn_principal().channel
            adapter = (getattr(self._orch, "channels", None) or {}).get(surface)
            attachments = getattr(adapter, "attachment_guidance", None)
            return {
                "surface": session_runtime.presentation(surface),
                # H580: else the turn is read on a page of the hub or in the terminal, or is a job's.
                "attachments": (attachments() if callable(attachments) else "") or reply_attachments.guidance(),
                "enabled": {**flags, **overrides},
                "platform_overrides": config.get("platform_overrides"),
                "profile": agent_id,
                "execution_context": lambda: execution_guidance_context(self, agent_id),
            }

        # H557 — the MCP client's tools reach the model through the same governed
        # allowlist: provider-legal mcp__ names, the registration-normalized schema,
        # gated unless declared read-only, output fenced as untrusted; a built-in name
        # is reserved against them on every sync. The loop syncs at each turn's start.
        from .mcp.model_bridge import MCPModelBridge
        from .kanban.judge import HAND_IN_SECONDS
        from .mcp.schema_normalize import PROVIDER_NAME_PREFIX
        from .tool_search import config_from_settings as tool_search_config

        mcp_bridge = MCPModelBridge(server, lambda: getattr(self._orch, "mcp", None))
        runtime = AgentToolRuntime(
            server,
            tool_sync=mcp_bridge.sync,
            enabled=lambda: _get_setting("llm.tool_loop_enabled", False) is True,
            registry_enabled=lambda: _get_setting("llm.registry_planning_enabled", False) is True,
            capability_snapshot=lambda: capability_registry.snapshot(self._orch),
            max_iterations=lambda: _get_setting("llm.tool_loop_max_iterations", 8),
            gap_callback=acquisition.capture_gap,
            context_budget_tokens=lambda: _get_setting("llm.tool_loop_context_tokens", 0),
            per_tool_limit=lambda: _get_setting("llm.tool_loop_per_tool_cap", 0),
            # H486 — the web-search ceiling ships on at 50; the runtime sanitizes the value.
            tool_turn_caps=lambda: {"web_search": _get_setting("llm.tool_loop_web_search_cap", 50),
                                    # H400 — every delegate_task CALL counts, refused or not
                                    # (the children each call starts are counted by the manager).
                                    "delegate_task": _get_setting("llm.tool_loop_subagent_spawn_cap", 50)},
            # H400 — one delegate_task call waits for its sub-agents: its deadline is the
            # child timeout plus a grace (the manager cancels a slow child first).
            # H323: a goal card is handed in through a judge, a local model that may be slow.
            tool_timeouts=lambda: {"delegate_task": loop_timeout_seconds(
                getattr(self._orch, "subagents", None)),
                "kanban_complete": HAND_IN_SECONDS, "kanban_request_review": HAND_IN_SECONDS,
                "vision_analyze": LOOK_LOOP_SECONDS},     # H311: a local image model may be slow
            stall_halt_enabled=lambda: _get_setting("llm.tool_loop_stall_halt_enabled", False) is True,
            # H298 — an oversized tool result is spilled to disk instead of being
            # thrown away, and the caps scale to the model's real context window.
            # The store writes under the file tools' default root, so the path in a
            # preview footer is one `file_read` can actually open.
            result_store=ToolResultStore(
                retention_seconds=float(
                    _get_setting("llm.tool_result_retention_seconds", 86400) or 86400),
                max_files=int(_get_setting("llm.tool_result_max_files", 512) or 512),
                read_back=_spill_readable,
            ),
            result_thresholds=lambda: _get_setting("llm.tool_result_thresholds", {}) or {},
            # Left at 0 the window comes from the model the turn is running on.
            # `llm.tool_loop_context_tokens` is deliberately NOT reused here: that
            # setting is the transcript budget compaction folds against, not the
            # size of the window, and borrowing it made the scaling read a number
            # that means something else — and stay inert whenever it was unset.
            context_window_tokens=lambda: int(
                _get_setting("llm.tool_result_context_window", 0) or 0),
            tool_profile=_profile_and_note_offer,
            guidance_context=_guidance_context,
            execution_profile=tool_profile,
            authority=tool_profile.authority,
            # G8 (H585) — a large offer's MCP tools go behind tool_search/tool_call; the
            # loop unwraps a bridge call before any gate, so authority is unchanged.
            tool_search=lambda: tool_search_config(_get_setting),
        )
        # H672 — an approved call is judged once more by the settings of the moment it runs,
        # for the caller recorded with its card.
        server.refusal_for = tool_profile.refusal_for
        server.asked_under = self._asked_under
        bind_external_orchestrator_attribute(self._orch, "tool_rpc", server)
        bind_external_orchestrator_attribute(self._orch, "agent_tool_runtime", runtime)
        self._bind_job_intake()
        # Under JARVIS_TASK_MEDIATION=enforce the queue asks which gated tools exist right now:
        # the names of MCP tools come from the servers the owner connects.
        bind_gated_tools = getattr(getattr(self._orch, "autonomy_queue", None), "bind_gated_tools", None)
        if callable(bind_gated_tools):
            bind_gated_tools(server.queues_as_tool_call)

        async def _tool_call_execute(task):
            """An approved card may run before any chat turn since the hub started, and only a
            turn registers the MCP tools: a missing one is looked for first."""
            name = task.payload.get("tool") if isinstance(task.payload, dict) else None
            if isinstance(name, str) and name.startswith(PROVIDER_NAME_PREFIX) and not server.allows(name):
                await mcp_bridge.sync()
            return await server.execute(task)

        self._tool_call_execute = _tool_call_execute

        async def _approved_desktop_tool_rpc_execute(task):
            # Publish the durable row for the length of this turn so a gated tool can
            # prove a human accepted *this* task without the id passing through the
            # model-facing schema. Reset in `finally` so nothing leaks to the next turn.
            from .kernel.budget import one_request

            token = _APPROVED_TASK.set(task)
            try:
                with one_request() if task.kind in _PLAN_KINDS else contextlib.nullcontext():
                    if isinstance(task.payload, dict) and 'kanban_child' in task.payload:
                        from .kanban.child_tools import ChildToolAdapter

                        async def invoke(child):
                            return await server.execute(child, execution_context=execution_token)

                        return await ChildToolAdapter(self.kanban_dispatcher()).execute(task, invoke)
                    return await server.execute(task, execution_context=execution_token)
            finally:
                _APPROVED_TASK.reset(token)

        self._approved_desktop_tool_rpc_execute = _approved_desktop_tool_rpc_execute

        async def _approved_clip_execute(task):
            from .voice.clip_tool import outcome

            return outcome(await _approved_desktop_tool_rpc_execute(task), server.sound_clips, task.id)

        self._approved_clip_execute = _approved_clip_execute

        async def _approved_image_tool_rpc_execute(task):
            # Canonical tool.rpc admits only these server-owned media tuples.
            if not (is_image_task(task) or is_video_task(task)):
                return {"status": "failed", "reason": "image_task_required"}
            return await _approved_desktop_tool_rpc_execute(task)

        self._approved_image_tool_rpc_execute = _approved_image_tool_rpc_execute
        self._targets = None
        for agent in getattr(self._orch, "agents", {}).values():
            agent.tool_runtime = runtime
        return runtime

    def _asked_under(self, task):
        """H672 — who asked for the tool call *task* holds, as the queue recorded it."""
        read = getattr(getattr(self._orch, "autonomy_queue", None), "tool_authority", None)
        ident = getattr(task, "id", None)
        return read(ident) if callable(read) and type(ident) is int else None

    def _session_kernels(self, get_setting):
        """Compose the K2 kernel manager, or None when it cannot be real.

        None is the honest answer whenever code execution is off, the owner opts
        out or the pinned image is missing: `code_tools` stays on K1 and says so,
        than advertising persistence it cannot keep.
        """
        from .code_tools import SETTING

        if (get_setting(SETTING, False) is not True
                or get_setting(CODE_SESSIONS_SETTING, True) is not True):
            return None
        image = str(get_setting("llm.execute_code_image", "") or "").strip()
        if "@sha256:" not in image:
            logger.warning(
                "session kernels need llm.execute_code_image pinned by digest; staying off")
            return None
        from .estop import is_engaged
        from .paths import data_path
        from .session_kernels import SessionKernelManager
        from .detached_kernel import DetachedDockerBackend
        from .remote_kernel import KernelBackends, RemoteDockerBackend

        sandbox = getattr(self._orch, "sandbox", None)
        idle = float(get_setting("llm.execute_code_idle_ttl", 900) or 900)
        seconds = float(getattr(sandbox, "timeout", 30) or 30)
        backend = KernelBackends(
            DetachedDockerBackend(
                image,
                available=lambda: getattr(sandbox, "active_backend", lambda: "")() == "docker",
            ),
            RemoteDockerBackend(image, idle_ttl_seconds=idle, cell_timeout_seconds=seconds, estop=is_engaged),
        )
        return SessionKernelManager(
            backend,
            max_kernels=int(get_setting("llm.execute_code_max_kernels", 4) or 4),
            idle_ttl_seconds=idle,
            cell_timeout_seconds=seconds,
            estop=is_engaged,
            rpc_root=str(data_path("code_sessions")),
            max_tool_calls=int(get_setting("security.sandbox_max_tool_calls", 50) or 50),
        )

    def _background_target(self) -> str:
        """The target on this computer that takes a background program (H302), or ""."""
        from .env_config import env_flag
        from .environments.execution import LOCAL_HOST_FLAG

        if not env_flag("JARVIS_TERMINAL_TARGETS") or not env_flag(LOCAL_HOST_FLAG):
            return ""
        registry = self._target_registry()
        return next((name for name in registry.usable_names("jarvis", "terminal.exec")
                     if getattr(registry.snapshot(name), "backend", "") == "local"), "")

    def _background_elsewhere(self) -> bool:
        """Whether a declared machine takes one (H588)."""
        from .env_config import env_flag
        from .environments.execution import SSH_HOST_FLAG

        if not env_flag("JARVIS_TERMINAL_TARGETS") or not env_flag(SSH_HOST_FLAG):
            return False
        registry = self._target_registry()
        return any(getattr(registry.snapshot(name), "backend", "") == "ssh"
                   for name in registry.usable_names("jarvis", "terminal.exec"))

    def _with_target(self, args: dict) -> dict:
        """*args* of a ``terminal_run`` that is asked for, with the owner's target where it names none (H219).
        Raises for one that no command can run on: the owner is not asked for a yes that would do nothing."""
        from .env_config import env_flag
        from .environments import target_config
        from .environments.target_config import TARGETS_FLAG
        from .kanban.context import current_context
        from .tool_rpc import ToolRPCValidationError, current_tool_actor

        named = args.get("target")
        if not env_flag(TARGETS_FLAG) or named is not None and not isinstance(named, str):
            return args if named is not None else {**args, "target": target_config.UNCHOSEN}
        try:
            # Work with a folder of its own on this computer stays there, whatever the owner chose for the rest.
            board = getattr(current_context(), "task_id", None) is not None
            bound = target_config.UNCHOSEN if board else self._background_target() if worktrees.bound_child_tree() else ""
            target = named or bound or target_config.chosen_target()
            # H402: another place than this computer is refused to a sub-agent with its own copy by the
            # binding that follows, which says where its commands run.
            if worktrees.bound_child_tree() is not None and not target_config.on_this_computer(target):
                return {**args, "target": target}
            refused = target_config.refusal(target, current_tool_actor(), sandbox=getattr(self._orch, "sandbox", None),
                                            chosen=not named or named == target_config.chosen_target())
            args = target_config.within_limits(target, args)
        except Exception as exc:
            logger.warning("the saved execution targets cannot be used", exc_info=True)
            raise ToolRPCValidationError("target_config_unreadable", detail="Where commands run could not be read from the "
                                                                            "settings, so nothing ran.") from exc
        if refused is not None:
            raise ToolRPCValidationError(refused.reason, detail=str(refused))
        return {**args, "target": target}

    def _terminal_run_overrides(self) -> dict:
        """H296 — terminal_run names the targets its runner would run on (enabled, open to
        this agent, granting terminal.exec — the handler's own agent and capability), or
        says it is off."""
        from .env_config import env_flag

        if not env_flag("JARVIS_TERMINAL_TARGETS"):
            return {"description": "Run one bounded shell command on a named governed target. "
                                   "Terminal targets are switched off on this hub "
                                   "(JARVIS_TERMINAL_TARGETS), so every call is refused."}
        names = self._target_registry().usable_names("jarvis", "terminal.exec")
        if not names:
            return {"description": "Run one bounded shell command on a named governed target. "
                                   "No target it can run on is enabled, so every call is refused."}
        offered = {"properties": {"target": {"enum": names[:64]}}}
        try:
            from .environments.target_config import chosen_target

            chosen = chosen_target()
            if chosen in names:            # one that no command runs on is not offered as the way to leave it out
                offered["properties"]["target"]["description"] = f"Where it runs. Leave it out for {chosen}, the owner's choice."
        except Exception:
            logger.debug("the chosen execution target is not named to the model", exc_info=True)
        child = worktrees.bound_child_tree()
        if child is not None and (own := self._background_target()):      # H402
            return {"description": "Run one bounded shell command in your own copy of the project. It can write only there, has no "
                                   "network, and cannot commit: report what you changed instead.",
                    "properties": {"target": {"enum": [own]},
                                   "cwd": {"description": f"A folder inside {child['path']}, which is the default."},
                                   **{key: {"description": "Not available to a sub-agent."}
                                      for key in ("background_minutes", "ready_port", "ready_path", "background_output_mb")}}}
        if not self._background_target():          # H302
            elsewhere = self._background_elsewhere()                    # H588
            if not elsewhere:
                offered["description"] = "Run one bounded shell command on a named governed target."
            for key in ("ready_port", "ready_path", *(() if elsewhere else ("background_minutes", "background_output_mb"))):
                offered["properties"][key] = {"description": "Not available: no target on this computer is on."}
        return offered

    def _target_registry(self):
        """Build the named-target registry once, with a durable audit chain.

        First production consumer of the H28.3 policy plane (GAP-9). The
        chain file re-verifies on load and refuses tampered history; if the
        durable file is corrupt we fail closed to in-memory auditing rather
        than executing without a verified chain.
        """
        if self._targets is None:
            from .environments import TargetAuditChain, TargetRegistry
            from .environments.target_config import effective_targets
            from .paths import data_path

            try:
                audit = TargetAuditChain(path=data_path("environments", "target-audit.jsonl"))
            except Exception:
                logger.warning(
                    "Durable target-audit chain unavailable; using in-memory chain",
                    exc_info=True,
                )
                audit = TargetAuditChain()
            self._targets = TargetRegistry(audit=audit, source=effective_targets)
        return self._targets

    def _wire_url_monitor(self, executor):
        """An exact approved URL hop, never the generic plugin/LLM fallback."""
        from .autonomy.jobs_url import URLMonitorExecutor, url_payload_current
        worker = getattr(self._orch, 'autonomy', None)
        jobs = getattr(self._orch, 'jobs', None)
        redact = getattr(getattr(self._orch, 'secret_broker', None), 'redact', None)
        async def unavailable(task):
            return {'status': 'refused', 'reason': 'URL monitor unavailable'}
        executor.register('plugin.egress', unavailable)
        if (worker is None or not callable(getattr(jobs, 'bind_url_monitor', None))
                or not callable(redact)):
            return
        adapter = URLMonitorExecutor(worker, kernel=getattr(worker, 'kernel_gate', None),
            redact=redact, current=lambda payload: url_payload_current(jobs.store, payload))
        executor.execution_guard = adapter.guard
        executor.register('plugin.egress', adapter.execute)
        jobs.bind_url_monitor(adapter)

    def _wire_cloud_image(self, executor):
        """Compose exact egress domains before consuming one worker permit."""
        from .cloud_image_runtime import CloudImageRuntime, matches
        worker = getattr(self._orch, 'autonomy', None)
        redact = getattr(getattr(self._orch, 'secret_broker', None), 'redact', None)
        if worker is None or not callable(redact):
            return
        runtime = CloudImageRuntime(worker, kernel=getattr(worker, 'kernel_gate', None), redact=redact,
                                    gate=getattr(self._orch, 'permission_gate', None))
        previous_guard, previous_execute = executor.execution_guard, executor.resolve('plugin.egress')

        def guard(task):
            if matches(task):
                return runtime.guard(task)
            if task.kind == 'plugin.egress' and (not isinstance(task.payload, dict)
                    or task.payload.get('plugin') != 'job-url-monitor'):
                return False
            return callable(previous_guard) and previous_guard(task)

        async def execute(task):
            if matches(task):
                return await runtime.execute(task)
            if (isinstance(task.payload, dict) and task.payload.get('plugin') == 'job-url-monitor'
                    and callable(previous_execute)):
                return await previous_execute(task)
            return {'status': 'refused', 'reason': 'unsupported egress operation'}

        executor.execution_guard = guard
        executor.register('plugin.egress', execute)
        bind_external_orchestrator_attribute(self._orch, "cloud_images", runtime)

    def _wire_kanban_network(self, executor):
        """Compose the attachment domain without bypassing other egress guards."""
        redact = getattr(getattr(self._orch, "secret_broker", None), "redact", None)
        if getattr(self._orch, "autonomy", None) is None or not callable(redact):
            return
        adapter = self.kanban_network()
        previous_guard = executor.execution_guard
        previous_execute = executor.resolve("plugin.egress")

        def guard(task):
            if adapter.matches(task):
                return adapter.guard(task)
            return callable(previous_guard) and previous_guard(task)

        async def execute(task):
            if adapter.matches(task):
                return await adapter.execute(task)
            if callable(previous_execute):
                return await previous_execute(task)
            return {"status": "refused", "reason": "unsupported egress operation"}

        executor.execution_guard = guard
        executor.register("plugin.egress", execute)

    def _hold_egress_cards_to_who_asked(self, executor):
        """H672 — a paid image or video that a model asked for runs outside ``ToolRPCServer.execute``,
        so what that caller may use now is asked here, before anything is sent."""
        run = executor.resolve("plugin.egress")

        async def execute(task):
            taken_away = getattr(getattr(self._orch, "tool_rpc", None), "taken_away", None)
            gone = taken_away(task) if callable(taken_away) else None
            return gone if gone is not None else await run(task)

        executor.register("plugin.egress", execute)

    def build_executor(self) -> TaskExecutor:
        """Wire task kinds to real capabilities, degrading gracefully."""

        async def _research(task):
            # Hermes absorption 5a — the branch used to test for a ``handle`` attribute the
            # plugin never had, so every research/search/monitor/scan/lookup/check task was
            # a permanent noop. The plugin's ``search`` is the real surface; its rows keep
            # the plugin's taint marks so a consumer still treats them as data. The log
            # carries the exception type only, never the query or a result.
            query = (task.payload or {}).get("query") or task.title
            ws = (getattr(self._orch, "plugins", None) or {}).get("websearch")
            if ws is None or not callable(getattr(ws, "search", None)):
                return {"status": "noop", "note": "websearch unavailable"}
            # A research task auto-runs under policy (read-only tier) with nobody in the
            # turn, so its egress must be one the owner set up: a configured backend
            # (TAVILY_API_KEY / SEARXNG_URL). The keyless fallback stays with the
            # interactive tool, where the owner asked and the tool loop is opt-in.
            available = getattr(ws, "available", None)
            if callable(available) and not available():
                return {"status": "noop", "note": "websearch backend not configured"}
            try:
                results = await ws.search(query, max_results=_RESEARCH_MAX_RESULTS)
            except Exception as exc:
                logger.warning("research task search failed (type=%s)", type(exc).__name__)
                return {"status": "failed", "note": "websearch error"}
            rows = list(results or [])[:_RESEARCH_MAX_RESULTS]
            return {
                "status": "ok",
                "kind": "research",
                "output": {"query": query, "results": rows, "count": len(rows)},
            }

        from .turn_runtime import not_answered, nothing_sent

        async def _llm(task):
            prompt = (task.payload or {}).get("prompt") or task.title
            out = await self._orch.process(prompt, channel="autonomy")
            if nothing_sent(out):   # H260: the hub refused the turn; the worker ends the task as failed
                raise RuntimeError(out)
            if not_answered(out):   # no model answered: its error text is not the work
                return {"status": "failed", "kind": task.kind, "reason": "no_answer", "output": out}
            return _mark_task_output({"status": "ok", "kind": task.kind, "output": out}, out)

        # K3 + H288: a finite per-task wall-time budget out of the box (JARVIS_TASK_MAX_SECONDS
        # > 0 overrides the validated autonomy.task_max_seconds setting; never unbounded).
        from .autonomy.executor import resolve_task_budget

        _task_budget = resolve_task_budget(getattr(self._orch, "get_setting", None))
        try:
            _reaper_ttl = float(self._orch.get_setting("autonomy.running_ttl_seconds", 3600))
        except Exception:
            _reaper_ttl = 0.0
        if _reaper_ttl > 0 and _task_budget >= _reaper_ttl:
            logger.warning(
                "autonomy.task_max_seconds (%.0fs) is not below autonomy.running_ttl_seconds "
                "(%.0fs): the stuck-running reaper fails an overrunning task first",
                _task_budget, _reaper_ttl,
            )
        _budget_ledger = getattr(self._orch, "budget_ledger", None)
        from .restart_runtime import runtime_for

        executor = TaskExecutor(
            fallback=_llm,
            restart_runtime=runtime_for(self._orch),
            max_wall_seconds=_task_budget,
            budget_ledger=_budget_ledger,
            execution_guard=getattr(self._orch.autonomy, "execution_allowed", None),
        )
        for kind in LEARNING_PROPOSAL_KINDS:
            executor.register(kind, ack_learning_proposal)
        for kind in NOTICE_KINDS:
            executor.register(kind, record_notice)
        from .kanban.dispatcher import KanbanDispatcher

        async def _kanban_worker(task):
            return await self.kanban_dispatcher().execute(task)

        # H288 review: the Kanban worker enforces the card's own max_runtime_seconds
        # (asyncio.timeout(max_runtime_seconds or 1800) in KanbanDispatcher.execute) and
        # records the card's own outcome, so the global task budget must not pre-empt it.
        # The queue's stuck-running reaper (autonomy.running_ttl_seconds, default 3600 s)
        # still applies: the worker's 30 s heartbeat does not refresh the queue row, so a
        # card capped above that TTL has its queue row reaped at the TTL and the heartbeat
        # then stops the worker (KanbanExecutionRefused). Raise running_ttl_seconds above
        # the largest card cap to let such a card run to its own cap.
        executor.register(KanbanDispatcher.KIND, _kanban_worker, self_bounded=True)
        hold_kind = getattr(self._orch.autonomy, "hold_kind", None)
        if hold_kind is not None:
            hold_kind(KanbanDispatcher.KIND, lambda task: self.kanban_dispatcher().held(task))
        self._wire_url_monitor(executor)
        self._wire_cloud_image(executor)
        self._wire_kanban_network(executor)
        from .creative.video_generation import wire_cloud_video  # G19 (H516): outermost plugin.egress
        wire_cloud_video(self._orch, executor)
        self._hold_egress_cards_to_who_asked(executor)
        for kw in ("research", "search", "monitor", "scan", "lookup", "check"):
            executor.register(kw, _research)
        for kw in ("summarize", "analyze", "review", "draft", "plan", "prepare"):
            executor.register(kw, _llm)

        # H33 ambient tasks must never fall through to the generic LLM handler.
        # A domain binding can replace the longer exact prefix later; until then
        # silent action fails closed and an accepted ask is only acknowledged.
        from .ambient.execution import register_ambient_refusal_handlers

        register_ambient_refusal_handlers(executor)

        from .media_gen import KINDS as media_kinds
        from .media_gen import refuse_without_a_maker

        for kind in media_kinds:
            executor.register(f"media.{kind}", refuse_without_a_maker)
        from .creative.render_job import wire_storyboard_render  # H516: this one card has a maker, on this computer

        wire_storyboard_render(self._orch, executor)

        # Safe system recovery remediation handler (H6 / Antigravity recovery)
        from .autonomy.remediation import RemediationRunner

        # `orch.audit` is the guardrails AuditLogger, whose log() takes a
        # SecurityEvent — RemediationRunner calls log(event_str, dict), so every
        # remediation record silently failed into its except branch. Same sink as
        # the autonomy worker: signed action records with intent attribution.
        runner = RemediationRunner(
            permission_gate=self._orch.permission_gate,
            audit=getattr(self._orch, "action_audit", None),
        )

        async def _restart_service(task):
            service = (task.payload or {}).get("service")
            agent = getattr(task, "agent", "steve")
            return await runner.restart(service, agent=agent)

        executor.register("restart_service", _restart_service)

        # H10.30 — governed write-back integrations (Notion/GitHub/Calendar).
        # Approved `writeback.*` tasks resolve credentials at action time (behind
        # approval) and call an injectable client (offline NullWriteBackClient by
        # default; the live HTTP rail is a host-side seam).
        # ORIZONT-24 K1: one bound kernel.authorize, injected into the wave-1 brokers
        # (default-off behind JARVIS_ACTION_KERNEL). Audit → intent_log (IntentLog.record),
        # not orch.audit. None if the policy isn't available → brokers stay kernel-less.
        # The binding lives in kernel.binding (shared with web.py's payment broker), so
        # there's one definition of what the kernel front door is bound to.
        # K3: the loop circuit breaker is bound ONLY here (the broker action path) — routes/
        # egress omit it (they legitimately repeat the same action.kind and would false-trip).
        from .kernel.binding import make_action_kernel

        _action_kernel = make_action_kernel(
            self._orch,
            loop_detector=getattr(self._orch, "loop_detector", None),
            budget_ledger=_budget_ledger,
        )
        from .autonomy.mediation import DetachedHMACSigner

        _intent_log = getattr(self._orch, "intent_log", None)
        _mediation_signer = DetachedHMACSigner(getattr(_intent_log, "sign_detached", None))
        _bind_mediation = getattr(self._orch.autonomy, "bind_mediation", None)
        _worker_kernel_gate = getattr(self._orch.autonomy, "kernel_gate", None)
        if callable(_bind_mediation):
            _bind_mediation(_action_kernel, _mediation_signer)
        _broker_kernel = (
            _worker_kernel_gate
            if _action_kernel is not None and callable(_worker_kernel_gate)
            else _action_kernel
        )

        from .writeback import WriteBackBroker

        bind_external_orchestrator_attribute(
            self._orch,
            "writeback",
            WriteBackBroker(
                enqueue=self._governed_enqueue,  # O26-P0.7 (F3): policy + inbox
                secret_broker=getattr(self._orch, "secret_broker", None),
                audit=getattr(self._orch, "audit", None),
                kernel=_broker_kernel,
            ),
        )
        executor.register("writeback", self._orch.writeback.execute)
        # TranscriptWatcher enqueues `create_task`; WriteBackBroker.execute accepts
        # both spellings. Without these two rows an approved transcript task fell
        # through to the generic LLM fallback instead of creating anything.
        executor.register("create_task", self._orch.writeback.execute)
        executor.register("task.create", self._orch.writeback.execute)

        # H12.21 — governed social actions (X/Twitter post/reply/DM). Same
        # governance: approved `social.*` tasks resolve OAuth/bearer credentials
        # at action time (behind approval) and post via an injectable client.
        from .social import SocialBroker

        bind_external_orchestrator_attribute(
            self._orch,
            "social",
            SocialBroker(
                enqueue=self._governed_enqueue,  # O26-P0.7 (F3): policy + inbox
                secret_broker=getattr(self._orch, "secret_broker", None),
                audit=getattr(self._orch, "audit", None),
                kernel=_broker_kernel,
                # 0.69: approved postiz.schedule tasks execute through the live
                # PostizPlugin (resolved lazily — plugins may rebuild at runtime).
                postiz_resolver=lambda: self._orch.plugins.get("postiz"),
            ),
        )
        executor.register("social", self._orch.social.execute)

        # Safe Comms v0 — governed replies to live telegram/web inbox threads.
        # Request time only queues a draft; approved tasks send through the
        # already-registered ChannelManager and record the outbound message in
        # the same bounded inbox thread.
        from .channel_reply import ChannelReplyBroker, reply_mirror

        bind_external_orchestrator_attribute(
            self._orch,
            "channel_replies",
            ChannelReplyBroker(
                inbox=getattr(self._orch, "channel_inbox", None),
                enqueue=self._governed_enqueue,
                channel_manager=getattr(self._orch, "channel_manager", None),
                audit=getattr(self._orch, "audit", None),
                kernel=_broker_kernel, mirror=reply_mirror(self._orch),
            ),
        )
        executor.register("channel.reply", self._orch.channel_replies.execute)

        # H12.22 — governed outbound voice / call-back. A call is an interruption,
        # so it's gated by BOTH the approval queue and the daily interrupt budget;
        # live telephony (Twilio/Telnyx) is deferred to a host-side client.
        from .autonomy.call_broker import CallBroker
        from .env_config import env_json_object

        _call_cfg = env_json_object("JARVIS_CALL_CONFIG", {})
        bind_external_orchestrator_attribute(
            self._orch,
            "call_broker",
            CallBroker(
                enqueue=self._governed_enqueue,  # O26-P0.7 (F3): policy + inbox
                secret_broker=getattr(self._orch, "secret_broker", None),
                audit=getattr(self._orch, "audit", None),
                budget=getattr(self._orch.autonomy, "budget", None),
                config=_call_cfg,
                kernel=_broker_kernel,
                ledger=_budget_ledger,
            ),
        )
        executor.register("call", self._orch.call_broker.execute)

        # H12.17 — governed node mesh (phone/desktop execution nodes). Capability-
        # scoped (H17.3 broker + kill-switch) + approval-gated; the on-device run
        # is a host seam (Tauri/phone client).
        from .node_mesh import NodeMesh

        bind_external_orchestrator_attribute(
            self._orch,
            "node_mesh",
            NodeMesh(
                capability_broker=getattr(self._orch, "capabilities", None),
                kill_switch=getattr(self._orch, "kill_switch", None),
                enqueue=self._governed_enqueue,  # O26-P0.7 (F3): policy + inbox
                audit=getattr(self._orch, "audit", None),
                kernel=_broker_kernel,
            ),
        )
        executor.register("node", self._orch.node_mesh.execute)

        # H658 — remote room members: a member on another machine runs here under a
        # grant this hub issued (signed, expiring, bound to an execution-policy digest)
        # and can revoke. Every call crosses the plain bound kernel (never the B7
        # mediation bridge: its intake is a separate card) as the member's own principal;
        # gated calls and invitations are approval cards on this hub. Off unless
        # JARVIS_ROOM_PEERS; the peer routes answer 404 until then.
        # A member is a guest here: its turn binds a non-admin `room_peer` principal and
        # the inbound origin, so the H496 credential seams and the tool-profile posture
        # treat it as one (`llm.guest_tools` read live), and revoking it withdraws its
        # cards that have not run.
        from .room_peers import RoomPeerService, withdraw_queued_task

        _orch = self._orch

        def _room_setting(key, default):
            getter = getattr(_orch, "get_setting", None)
            try:
                return getter(key, default) if callable(getter) else default
            except Exception:
                return default

        bind_external_orchestrator_attribute(
            self._orch,
            "room_peers",
            RoomPeerService(
                rooms=lambda: getattr(_orch, "rooms", None),
                tool_rpc=lambda: getattr(_orch, "tool_rpc", None),
                kernel=lambda: _action_kernel,
                capability_broker=getattr(self._orch, "capabilities", None),
                kill_switch=getattr(self._orch, "kill_switch", None),
                enqueue=self._governed_enqueue,
                task_reader=getattr(getattr(self._orch, "autonomy_queue", None), "get", None),
                withdraw=lambda task_id, why: withdraw_queued_task(
                    _orch.autonomy_queue, task_id, why),
                settings=_room_setting,
                audit=getattr(self._orch, "audit", None),
            ),
        )
        executor.register("roompeer.",self._orch.room_peers.execute)
        # H246: what becomes of a task that another agent sent here: a card, an answer, or the
        # owner's own hands. Off with A2A itself.
        from .a2a_tasks import KIND as A2A_TASK
        from .a2a_tasks import A2ATasks
        from .routers import a2a as a2a_routes

        bind_external_orchestrator_attribute(
            self._orch, "a2a_tasks",
            A2ATasks(lambda: _orch, lambda: a2a_routes._get_a2a_registry(), enqueue=self._governed_enqueue))
        executor.register(A2A_TASK, self._orch.a2a_tasks.execute)
        # H245: a copy of a room on another hub, and which of the two holds the room.
        from .room_follow import RoomFollow

        bind_external_orchestrator_attribute(
            self._orch, "room_follow", RoomFollow(lambda: _orch, self._orch.room_peers))
        # H085: a chat of this hub that another hub answers.
        from .room_relay import RoomRelay

        bind_external_orchestrator_attribute(
            self._orch, "room_relay", RoomRelay(lambda: _orch, self._orch.room_peers))
        # H085: a conversation that goes on at another hub, and comes back.
        from .session_moves import SessionMoves

        bind_external_orchestrator_attribute(
            self._orch, "session_moves", SessionMoves(lambda: _orch, self._orch.room_peers))

        # H20.1 — governed Tool-RPC surface for sandboxed zero-context pipelines.
        # Read-only tools run inline; gated tools enqueue an ask-tier task (and
        # run via this executor only after approval). Starter allowlist is safe
        # built-ins; integrations register more (incl. gated) over time.
        self._wire_agent_tool_runtime(action_kernel=_broker_kernel)
        executor.register("toolrpc", self._tool_call_execute)
        executor.register(
            "toolrpc.desktop_run",
            self._approved_desktop_tool_rpc_execute,
        )
        executor.register(
            "toolrpc.terminal_run",
            self._approved_desktop_tool_rpc_execute,
        )
        # 1.1.0 operator wave — the two mutating file tools take the same trusted
        # execution path: a gated tool only runs from the durable approved task.
        executor.register(
            "toolrpc.file_write",
            self._approved_desktop_tool_rpc_execute,
        )
        executor.register(
            "toolrpc.file_patch",
            self._approved_desktop_tool_rpc_execute,
        )
        executor.register(
            "toolrpc.file_delete",
            self._approved_desktop_tool_rpc_execute,
        )
        # H313 — an approved `speak` row takes the same trusted execution path.
        executor.register(
            "toolrpc.speak",
            self._approved_desktop_tool_rpc_execute,
        )
        executor.register("toolrpc.text_to_speech", self._approved_clip_execute)      # H524
        executor.register('toolrpc.browser_run', self._approved_desktop_tool_rpc_execute)
        executor.register(
            "tool.rpc",
            self._approved_image_tool_rpc_execute,
        )
        # 1.1.0 operator wave — the durable consent ledger. The request half runs at
        # the routers/brokers (crossing the kernel first); the grant row itself is
        # only ever written from here, out of the owner-approved task's execution, so
        # a requester can never widen its own permissions.
        from .permission_ledger import PermissionLedger

        try:
            bind_external_orchestrator_attribute(
                self._orch,
                "permission_ledger",
                # secret_store stays default: os_input restore tokens go to the
                # encrypted SecretStore (set/get/delete), not the handle-shaped
                # SecretBroker facade.
                PermissionLedger(authorizer=_broker_kernel),
            )
        except Exception:
            logger.warning("permission ledger unavailable; consent stays default-deny",
                           exc_info=True)
        ledger = getattr(self._orch, "permission_ledger", None)
        if ledger is not None:
            async def _apply_permission_grant(task):
                payload = getattr(task, "payload", None)
                if isinstance(payload, Mapping) and payload.get("surface") == "skill_switch":
                    from .skills.switch_approval import apply_approved

                    return await apply_approved(
                        task,
                        ledger=ledger,
                        loader=getattr(self._orch, "skills", None),
                        usage=getattr(self._orch, "skill_usage", None),
                        intent_log=getattr(self._orch, "intent_log", None),
                    )
                return await ledger.apply_grant(task)

            executor.register("permission.grant", _apply_permission_grant)

        # The work-run ledger. Bound whatever the flag says, because reading past
        # runs is honest with company mode off — what it must never do is open one,
        # and only an owner-approved goal.approve task can do that.
        from .autonomy.work_runs import WorkRunLedger

        try:
            bind_external_orchestrator_attribute(
                self._orch, "work_runs", WorkRunLedger()
            )
        except Exception:
            logger.warning("work-run ledger unavailable; company mode stays inert",
                           exc_info=True)

        # E5.0 — the worker reconciles a blocked run the moment its ask is decided.
        # Bound as a seam rather than a constructor argument so a worker built
        # without company mode keeps working exactly as it did; the hook itself
        # still checks the flag before doing anything.
        _autonomy_worker = getattr(self._orch, "autonomy", None)
        if _autonomy_worker is not None and hasattr(_autonomy_worker, "work_run_ledger"):
            _autonomy_worker.work_run_ledger = getattr(self._orch, "work_runs", None)

        # E5.0 company mode — an approved goal becomes a work run here and only
        # here. Like permission.grant, the mint runs out of the owner's own
        # decision: goal_contract refuses any task a human did not accept, and the
        # ledger refuses a goal with no approval ref, so there is no path from a
        # policy auto-decision to a night of autonomous work.
        async def _open_approved_goal(task):
            from .autonomy.goal_contract import GoalContractError, approve_from_task
            from .autonomy.work_runs import WorkRunError, WorkRunLedger

            try:
                goal = approve_from_task(task)
            except GoalContractError as exc:
                return {"status": "refused", "reason": exc.reason}
            if goal.repeats:
                # H073: a standing card opens no run now; its job opens one each time.
                from .autonomy import goal_repeats

                try:
                    job = goal_repeats.start(self._orch, goal, task.id)
                except ValueError as exc:
                    return {"status": "refused", "reason": f"goal_not_scheduled: {exc}"[:200]}
                return {"status": "ok", "kind": "goal.approve", "job_id": job.id,
                        "repeats": goal_repeats.said(goal.repeats)}
            runs = getattr(self._orch, "work_runs", None)
            if not isinstance(runs, WorkRunLedger):
                # The ledger is bound above whatever the flag says, so its absence
                # means it failed to construct: machinery, a failure — never a
                # ``refused`` that ran nothing (review round 4, item 5).
                return {"status": "failed", "reason": "work_run_ledger_unavailable"}
            try:
                run = await asyncio.to_thread(
                    runs.open_run, goal, budget=goal.budget, deadline_at=goal.deadline_at
                )
            except WorkRunError as exc:
                return {"status": "refused", "reason": exc.reason}
            # H464c: one approval opens one run, so a retry gets the run the first
            # attempt opened — reported with that run's goal id, not the retry's.
            return {"status": "ok", "kind": "goal.approve", "run_id": run.id,
                    "goal_id": run.goal_id}

        executor.register("goal.approve", _open_approved_goal)

        # H262 — the irreversible tier (settings.retention, …): applied only out of a
        # human's accept on the task itself. Registered here because an unhandled kind
        # would fall to the LLM fallback and run its title as a prompt.
        from .autonomy import irreversible

        async def _apply_irreversible(task):
            return await irreversible.execute(task, orch=self._orch)

        for kind in irreversible.kinds():
            executor.register(kind, _apply_irreversible)

        from .checkpoint_controller import CHECKPOINT_KINDS, CheckpointController

        checkpoints = CheckpointController(self._orch)
        for kind in CHECKPOINT_KINDS:
            executor.register(kind, checkpoints.execute)

        acquisition = getattr(self._orch, "acquisition", None)
        if acquisition is not None:
            from .acquisition.promotion import make_skill_install_kernel_gate

            acquisition.bind_promotion(
                tool_rpc=self._orch.tool_rpc,
                marketplace=getattr(self._orch, "marketplace", None),
                kernel_gate=make_skill_install_kernel_gate(_action_kernel),
            )
            acquisition.restore_installed_tools()

        # H21.4: wire the calibration-gated autonomy hook (gated; no-op unless
        # cognition.learning_enabled — and it only ever ADDS caution).
        def _calibration_hook(action):
            cog = getattr(self._orch, "cognition", None)
            if cog is None or not cog.sub_enabled("learning_enabled"):
                return 0
            lm = cog.module("learning")
            if lm is None:
                return 0
            try:
                return lm.autonomy_adjustment(str(action.get("kind", "")))
            except Exception:
                return 0

        try:
            self._orch.autonomy.policy.calibration_hook = _calibration_hook
        except Exception:
            logger.debug("calibration hook wiring skipped", exc_info=True)

        # H20.6 — agent-initiated sub-agent delegation (isolated session, capped).
        from .subagents import SubAgentManager

        bind_external_orchestrator_attribute(
            self._orch,
            "subagents",
            SubAgentManager(
                runner=make_subagent_runner(self._orch),
                # H681: a child names no model → autonomy.subagent_model / _provider.
                selection_defaults=self._subagent_selection_defaults,
                fallback_probe=self._subagent_fallback_model,
                max_concurrent=self._subagent_concurrency(),
                max_depth=int(self._orch.get_setting("autonomy.max_subagent_depth", 8) or 8),
                # Concurrency caps how many run at once; this caps how many may be
                # spawned in total for the life of the process, so a delegation loop
                # burns out instead of running all night. 0 keeps it unbounded.
                budget=self._subagent_spawn_budget(),
                # H486 — and this caps how many one tool-loop turn may spawn (Hermes: 50).
                turn_cap=self._subagent_turn_cap,
                # H400 — one child's wall clock, the emergency stop and kill switch at
                # the spawn gate, and the registry a child's tool allowlist is drawn from.
                child_timeout=self._subagent_timeout,
                halt_probe=self._subagent_halt,
                tool_registry=self._registered_tool_names,
                # G18 — durable delegation rows on the autonomy queue (H401), a child's
                # own worktree (H402), the read-only reviewer's tools (H404) and the
                # stall monitor's threshold.
                store=lambda: getattr(self._orch, "autonomy_queue", None),
                worktree_provider=self._subagent_worktree,
                read_only_probe=self._tool_is_read_only,
                stall_seconds=lambda: self._orch.get_setting("autonomy.subagent_stall_seconds", 120),
                # H608 — what follows a stall, and the hub's side of each child's own limits.
                stall_action=lambda: self._orch.get_setting("autonomy.subagent_stall_action", "warn"),
                loop_turns=lambda: self._orch.get_setting("llm.tool_loop_max_iterations", 8),
                cost_limit=lambda: self._orch.get_setting("autonomy.subagent_max_cost_usd", 0),
                admission_runtime=runtime_for(self._orch),
                continue_gate=self._subagent_may_go_on,      # H491
            ),
        )
        self._g18_kernel = _action_kernel
        try:
            # H401: children a previous boot left running died with it: reported once, never re-run.
            self._orch.subagents.recover()
        except Exception:
            logger.warning("sub-agent recovery at start failed", exc_info=True)

        # Domain routers may register late-bound host handlers (for example the
        # default-off House Brain after owner configuration is available). Keep
        # the concrete executor; the worker still receives only ``execute``.
        bind_external_orchestrator_attribute(self._orch, "task_executor", executor)
        return executor

    def _subagent_selection_defaults(self) -> dict:
        """``autonomy.subagent_model`` / ``autonomy.subagent_provider``, read at each
        spawn (empty = the child runs on its agent's own route)."""
        def read(key):
            value = self._orch.get_setting(key, "")
            return value.strip() if isinstance(value, str) else ""

        return {"model": read("autonomy.subagent_model"), "provider": read("autonomy.subagent_provider")}

    def _subagent_fallback_model(self, rejected: str):
        """The model children would run on with the setting cleared: what the governed
        router picks for the default agent, asked outside any pin. None when it cannot
        say, or picks the rejected model."""
        router = getattr(self._orch, "llm_router", None)
        select = getattr(router, "select_backend", None)
        if not callable(select):
            return None
        try:
            _backend, model, _route = select("jarvis", "")
        except Exception:
            logger.debug("no fallback model for the sub-agent notice", exc_info=True)
            return None
        return model if isinstance(model, str) and model and model != rejected else None

    def _subagent_may_go_on(self, agent: str):
        """H491 — why a sub-agent the owner has answered must not go on now, or None. An
        agent this hub no longer has ends it: its work is never handed to another agent, which
        may run on another model. While the approval mode is off nothing goes on by itself."""
        if agent != "sub" and agent not in (getattr(self._orch, "agents", None) or {}):
            return "agent_no_longer_here", True
        policy = getattr(getattr(self._orch, "autonomy", None), "policy", None)
        try:
            mode = policy.effective_mode("jarvis" if agent == "sub" else agent)
        except Exception:
            logger.warning("the approval mode is unreadable; waiting sub-agents keep waiting", exc_info=True)
            return "approval_mode_unknown", False
        return ("approval_mode_off", False) if mode not in ("auto", "ask") else None

    async def _continue_subagents(self) -> None:
        """H491 — let the sub-agents whose approvals are settled go on."""
        manager = getattr(self._orch, "subagents", None)
        if callable(getattr(manager, "resume_decided", None)):
            try:
                await manager.resume_decided()
            except Exception:
                logger.warning("waiting sub-agents could not be looked at", exc_info=True)

    def _subagent_spawn_budget(self):
        """Total-spawn budget for one boot, or ``None`` when the setting is 0.

        Reads ``autonomy.max_subagent_spawns_per_boot``; an unreadable or
        non-positive value means unbounded, which is the pre-1.1.0 behaviour."""
        from .iteration_budget import IterationBudget

        try:
            cap = int(self._orch.get_setting("autonomy.max_subagent_spawns_per_boot", 50) or 0)
        except (TypeError, ValueError):
            return None
        return IterationBudget(cap) if cap > 0 else None

    def _subagent_timeout(self):
        """``autonomy.subagent_timeout_seconds`` as stored, read at each spawn; the
        manager sanitizes it (an unreadable value is the shipped 300 s, never "off")."""
        return self._orch.get_setting("autonomy.subagent_timeout_seconds", 300)

    def _subagent_halt(self):
        """H400 — why no new sub-agent may start, or None: the install's emergency stop,
        then the kill switch. Blocking (a stat each); the manager calls it on a worker
        thread, and reads a failure as "stopped"."""
        from . import estop

        if estop.is_engaged():
            return "estop_engaged"
        switch = getattr(self._orch, "kill_switch", None)
        if switch is not None and switch.is_halted():
            return "kill_switch_halted"
        return None

    def _subagent_worktree(self, spawn_id):
        """G18 (H402) — a delegated child's own worktree, or None: off unless
        ``autonomy.subagent_worktrees`` is on."""
        if self._orch.get_setting("autonomy.subagent_worktrees", False) is not True:
            return None
        return self._project_tree(spawn_id)

    def _project_tree(self, spawn_id, *, approved=False):
        """A worktree of the owner's project for one sub-agent. Blocking; the manager calls it on a worker thread.
        *approved*: the owner has approved this very run, on a card that names the copy (H421).

        None when no project folder
        (``llm.project_dir``) is set or it is not a repository: there is nothing to
        isolate. A project outside the owner's file roots, a repository whose config could
        make the version-control tool run a program, the emergency stop, plan mode on the
        delegating session, or (kernel on) anything but a ``file.write`` grant at the reversible tier raises
        ``WorktreeRefused``: the spawn fails rather than run unisolated."""
        from pathlib import Path

        from . import worktrees
        from .file_tools import FileScope

        raw = self._orch.get_setting("llm.project_dir", "")
        if not isinstance(raw, str) or not raw.strip() or not Path(raw).expanduser().is_dir():
            return None
        top = worktrees.repo_root(Path(raw).expanduser())
        if top is None:
            return None
        repo = worktrees.main_repo(top) or top
        if FileScope.from_env().root_for(repo.resolve()) is None:
            raise worktrees.WorktreeRefused("the project is outside the owner's file roots")
        from .kernel.plan_mode import current_session

        refusal = worktrees.write_refusal(
            session_id=current_session(), authorizer=None if approved else getattr(self, "_g18_kernel", None),
            title="Create a worktree for a sub-agent",
            payload={"path": str(repo / worktrees.TREES_DIR), "operation": "worktree_add"},
            reversible=True)       # a folder and a branch of its own; nothing that exists is changed
        if refusal is not None:
            raise worktrees.WorktreeRefused(refusal)
        return worktrees.create_child_tree(repo, spawn_id)

    def _tool_is_read_only(self, name):
        """G18 (H404) — whether a registered tool declared itself read-only and ungated
        (ToolRPC's own declaration; an undeclared tool is not read-only)."""
        server = getattr(self._orch, "tool_rpc", None)
        if server is None:
            return False
        spec = getattr(server, "_tools", {}).get(name)
        if not spec or spec.get("gated") or spec.get("untrusted_output"):
            return False
        effect = server.declared_effect(name)
        return bool(effect) and effect[0] == "read_only"

    async def _maybe_reclaim_worktrees(self):
        """H474 — the opportunistic worktree reclaim on the tick (off by default); and
        H401 — close delegation rows another process left running with a stale heartbeat."""
        manager = getattr(self._orch, "subagents", None)
        if manager is not None:
            try:
                await asyncio.to_thread(manager.recover)
            except Exception:
                logger.warning("sub-agent recovery on the tick failed", exc_info=True)
        try:
            from .worktree_commands import opportunistic_reclaim

            await opportunistic_reclaim(self._orch, authorizer=getattr(self, "_g18_kernel", None))
        except Exception:
            logger.warning("worktree reclaim failed", exc_info=True)

    def _registered_tool_names(self, agent=""):
        """The tools a sub-agent of *agent* would be offered now: the registered rows
        (static: no live override is consulted) through the same tool profile its turn
        resolves — principal, surface, shared session, the agent's ``tools:`` list and a
        job's toolset bound, all read from the spawning context, which the child
        inherits. The manager subtracts the blocked tools (H400 minor 4)."""
        server = getattr(self._orch, "tool_rpc", None)
        if server is None:
            return ()
        rows = server.tools(live=False)
        profile = getattr(self, "_tool_profile", None)
        if profile is None:
            return tuple(row["name"] for row in rows)
        roster = getattr(self._orch, "agents", None) or {}
        picked = agent if agent in roster else "jarvis"
        offered, _decision = profile(picked, rows)
        return tuple(str(row.get("name") or "") for row in offered)

    def _subagent_turn_cap(self):
        """``llm.tool_loop_subagent_spawn_cap`` as stored, read at each spawn; the manager
        sanitizes it (an unreadable value is the shipped 50, 0 is no ceiling)."""
        return self._orch.get_setting("llm.tool_loop_subagent_spawn_cap", 50)

    def _subagent_concurrency(self) -> int:
        """Effective subagent concurrency cap (0.62 system-profile consumer).

        The ``autonomy.max_subagents`` setting, **further capped** by the active
        system profile's ``max_parallel_agents`` posture hint when it sets one — so
        a constrained profile (e.g. a low-power box) can't be overridden upward by
        the setting. The default profile leaves the hint ``None`` → the cap is the
        setting unchanged (byte-identical). A bad profile read falls back to the
        setting, never raising."""
        base = int(self._orch.get_setting("autonomy.max_subagents", 3) or 3)
        hint = None
        try:
            hint = active_posture().get("max_parallel_agents")
        except Exception:
            logger.debug("system-profile concurrency hint unavailable", exc_info=True)
        if isinstance(hint, int) and not isinstance(hint, bool) and hint > 0:
            return min(base, hint)
        return base


def make_subagent_runner(orch):
    """The production sub-agent runner (H681): one turn through the orchestrator, with
    the child's pin checked against the governed router before it runs, and a failed
    turn raised as :class:`SubAgentProviderError` (with what the backends noted), never
    answered as an empty success. The manager has already opened the child's selection
    and override scopes around this call."""
    from .llm.job_selection import current_selection
    from .llm.provider_errors import provider_failure_scope
    from .subagents import SubAgentProviderError

    async def _subagent_runner(task, session_id, agent, *, steer=None, tools=None):
        picked = agent if agent in orch.agents else "jarvis"
        from .steering import steering_scope
        from .job_toolsets import toolset_scope
        from .kanban.runtime import delegate_scope
        from .orchestrator import child_turn_scope
        from .session_runtime import surface_scope

        # H400 — the child's turn is narrowed to its allowlist for as long as it runs:
        # the offer and every ToolRPC call honour the scope, it intersects with a job's
        # own bound, and it expires with this block, so a tool call that outlives a
        # cancelled child is refused. No allowlist handed in is no tools, never all.
        allowed = frozenset(tools) if tools is not None else frozenset()
        # H672 — and it loses what its parent loses while it runs. The parent is the
        # delegate_task call this runner was started in; one the owner started has none.
        from .live_changes import asked_now, sub_agent_of

        parent = asked_now()
        parent = parent if parent is not None and parent["tool"] == "delegate_task" else None
        server = getattr(orch, "tool_rpc", None)
        refusal_for = getattr(server, "refusal_for", None) if parent is not None else None

        def still(name):
            row = {"name": name, "gated": server.is_gated(name)}
            return (refusal_for(parent, {"name": parent["tool"], "gated": False})
                    or refusal_for({**parent, "tool": name}, row)) is None

        with sub_agent_of(parent), provider_failure_scope() as failures, steering_scope(steer, agent_id=picked), \
                delegate_scope(), toolset_scope(allowed, still=still if refusal_for else None), \
                child_turn_scope(session_id):
            if current_selection() is not None:
                router = getattr(orch, "llm_router", None)
                if not callable(getattr(router, "select_backend", None)):
                    raise SubAgentProviderError(
                        "selection refused: a model or provider pin requires the governed model router")
                try:
                    with surface_scope("subagent"):   # H260: the agent's switch for sub-agents
                        router.select_backend(picked, task)
                except Exception as exc:
                    raise SubAgentProviderError(f"selection refused: {exc}") from exc
            detailed = getattr(orch, "process_detailed", None)
            if callable(detailed):
                text, error = await detailed(task, agent=picked, channel="subagent")
            else:
                text = await orch.process(task, agent=picked, channel="subagent")
                error = None if (text or "").strip() else "empty reply"
        if error is not None:
            raise SubAgentProviderError(error, failures=list(failures))
        return _propagate_subagent_taint({"output": text, "session_id": session_id}, text)

    return _subagent_runner


def _mark_task_output(payload: dict, out: object) -> dict:
    from .security.taint import TAINTED_RECALL_ORIGIN, is_tainted, mark

    if is_tainted(out):
        return mark(payload, getattr(out, "taint_source", TAINTED_RECALL_ORIGIN))
    return payload


def _propagate_subagent_taint(payload: dict, out: object) -> dict:
    from .security.recall_taint import mark_turn_recall_tainted
    from .security.taint import TAINTED_RECALL_ORIGIN, TaintedDict, is_tainted

    if is_tainted(out):
        mark_turn_recall_tainted()
        return TaintedDict(payload, source=getattr(out, "taint_source", TAINTED_RECALL_ORIGIN))
    return payload

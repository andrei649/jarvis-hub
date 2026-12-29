"""irreversible.py — the approval queue's irreversible tier for owner writes (H262).

Critic note 28 asked for one helper every row can reuse when a write must never happen
on a single click because what follows it cannot be undone (retention deleting owner
data for good, later a session purge or a memory forget):

* :func:`register` — a kind and the async function that applies an approved task of it.
  The kinds that ship are declared in :data:`BUILTIN_KINDS` by module path and imported
  only when used, so their modules (``retention``) stay free of the autonomy package.
* :func:`enqueue` — the owner's request as a tier-3 task, ``autonomy_level="ask"``, so it
  lands BLOCKED in the decision inbox with its ``preview`` on the card. It never falls
  back to doing the write: no autonomy worker, or a queue that refuses the task, is a
  ``{"refused": reason}`` the caller reports (and writes nothing).
* :func:`execute` — the executor handler. It applies a task only when a *human* decided
  accept or edit on it (the ``permission_ledger.apply_grant`` rule): a machine decider
  such as ``policy`` is refused, and so is any other decision.

Every built-in kind has an exact kernel registration (``kernel/registry.py``), so under
``JARVIS_TASK_MEDIATION=enforce`` its card enters the queue with a signed receipt; whatever
the kernel answers, tier three keeps it waiting for a person. ``hold`` refuses them all.
There is no prefix rule: a new kind is refused under ``enforce`` until it is registered.
"""

from __future__ import annotations

import importlib
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

logger = logging.getLogger("jarvis.autonomy.irreversible")

#: ``RiskTier.IRREVERSIBLE_OR_MONEY``: the policy always asks.
RISK_TIER = 3
#: Deciders that are not a person (``worker.MACHINE_DECIDERS``; this module stays free of it).
MACHINE_DECIDERS = frozenset({"policy", "system", "kernel", "auto", "worker", "scheduler", "",
                              "smart_approval", "owner_once", "consent", "aux_llm", "runtime"})
#: The decisions that approve a task.
HUMAN_DECISIONS = frozenset({"accept", "approve", "edit"})

Apply = Callable[[Any, Any], Awaitable[dict]]
#: The shipped kinds: kind → (module, apply function), imported on first use.
BUILTIN_KINDS: dict[str, tuple[str, str]] = {
    "settings.retention": ("agents.core.retention", "apply_approved"),   # H262
    "settings.voice_command": ("agents.core.voice.command_settings", "apply_approved"),   # H613
    "memory.forget": ("agents.core.memory.removal", "apply_approved"),
    # H218: erasing the kept copies of deleted chats, the step after which no undo is left.
    "session.purge": ("agents.core.session_prune", "apply_approved"),
    # H064: a conversation /save'd from chat while the Action Kernel is on.
    "report.export": ("agents.core.session_save", "apply_approved"),
    "backup.restore": ("agents.core.backup", "apply_approved"),   # H010: staged, then the hub restarts
    "skills.tap_add": ("agents.core.skills.taps", "apply_approved"),   # H025: a skill source is a trust root
    # H352: a repository skills may be published to, and each pull request opened or closed there.
    "skills.publish_target": ("agents.core.skills.publish_targets", "apply_target"),
    "skills.publish": ("agents.core.skills.remote_publish", "apply_approved"),
    # G21 · H142: the HUD file browser's rename, move and delete, re-walked before they apply.
    "files.delete": ("agents.core.file_browser", "apply_approved"),
    "files.rename": ("agents.core.file_browser", "apply_approved"),
    "files.move": ("agents.core.file_browser", "apply_approved"),
    "files.trash": ("agents.core.file_browser", "apply_approved"),   # H184: recoverable, still the owner's yes
    # H186: discarding changes, a commit, a push and a pull request, and taking one of them back.
    "git.action": ("agents.core.git_actions", "apply_approved"),
    # H055: a language server is third-party code; installing one is a pinned registry fetch.
    "lsp.install": ("agents.core.codeintel.lsp.install", "apply_approved"),
    # G17 · H163/H021/H514/H408: an owner hook runs a program on this machine on an event.
    "hooks.define": ("agents.core.hooks.store", "apply_approved"),
    # H566: installing a third-party author's extension package (signed, sandbox-verified).
    "extensions.install": ("agents.core.extensions.submission", "apply_approved"),
    # H356: a repository whose extensions may be found and asked for, at one commit.
    "extensions.source_add": ("agents.core.extensions.catalog", "apply_approved"),
    # H211: a page by somebody else, whose scripts run in a sealed frame.
    "ui_plugins.install": ("agents.core.ui_plugins.store", "apply_approved"),
    # H353: installing a capability Nerva generated itself, signed and sandbox-only.
    "skill.install": ("agents.core.acquisition.approval", "apply_approved"),
    # H624: updating the hub's own code, rolling it back, and which commits it may update to.
    "hub.update": ("agents.core.hub_update_apply", "apply_approved"),
    "hub.restart": ("agents.core.hub_restart_apply", "apply_approved"),
    # H160: the restart asked for in the HUD, where the owner's approval mode asks first.
    "host.control": ("agents.core.hub_restart_request", "apply_approved"),
    "hub.update_rollback": ("agents.core.hub_update_apply", "apply_approved"),
    "hub.update_trust": ("agents.core.hub_update_apply", "apply_approved"),
    "hub.update_channel": ("agents.core.hub_update_apply", "apply_approved"),
    # H174: removing the program, with or without the data; the hub stops for it.
    "system.uninstall": ("agents.core.uninstall_app", "apply_approved"),
    # A local model download starts when the owner accepts it; the hub shows how it goes.
    "model.pull": ("agents.core.llm.model_setup", "apply_approved"),
    # What the Media Director plays or stops: the kernel asks for a person each time.
    "media.present": ("agents.core.media_approval", "apply_approved"),
    "media.restore": ("agents.core.media_approval", "apply_approved"),
}
_APPLY: dict[str, Apply] = {}
#: Kinds some processes must leave for another one: kind → (module, function), the
#: function answering ``task`` with a reason to leave it APPROVED here, or None.
BUILTIN_HOLDS: dict[str, tuple[str, str]] = {
    "memory.forget": ("agents.core.memory.removal", "held_here"),
    "session.purge": ("agents.core.session_prune", "held_here"),
    "backup.restore": ("agents.core.backup", "restore_held_here"),   # H010 review r6
    # H624: only the hub can restart itself into the new (or previous) code.
    "hub.update": ("agents.core.hub_update_apply", "held_here"),
    "hub.restart": ("agents.core.hub_restart_apply", "held_here"),
    "host.control": ("agents.core.hub_restart_request", "held_here"),
    "hub.update_rollback": ("agents.core.hub_update_apply", "held_here"),
    "system.uninstall": ("agents.core.uninstall_app", "held_here"),
    # H089: only the hub has the channels an approved reply goes out on.
    "channel.reply": ("agents.core.channel_reply", "held_here"),
    "model.pull": ("agents.core.llm.model_setup", "held_here"),
    # H353: only the hub offers an installed capability to its agents.
    "skill.install": ("agents.core.acquisition.approval", "held_here"),
    # Only the hub holds the devices and what plays on them.
    "media.present": ("agents.core.media_approval", "held_here"),
    "media.restore": ("agents.core.media_approval", "held_here"),
}


def register(kind: str, apply_fn: Apply) -> None:
    """Make ``kind`` an irreversible kind applied by ``apply_fn(task, orch)``."""
    _APPLY[kind] = apply_fn


def kinds() -> tuple[str, ...]:
    """Every kind (the executor wires each one to :func:`execute`)."""
    return tuple(sorted(set(_APPLY) | set(BUILTIN_KINDS)))


def _apply_for(kind: str) -> Apply | None:
    if kind not in _APPLY and kind in BUILTIN_KINDS:
        module, name = BUILTIN_KINDS[kind]
        _APPLY[kind] = getattr(importlib.import_module(module), name)
    return _APPLY.get(kind)


#: The longest title a signed receipt binds (``mediation._title``).
TITLE_MAX = 512
#: Room the task's other signed fields (title, receipt, ids) take next to the payload.
_SIGNED_FIELDS_BYTES = 4096


def card_title(text: str, limit: int = TITLE_MAX) -> str:
    """*text* as one line a receipt can bind: a control character is written out (``\\x1b``)
    and a line over *limit* loses its middle, marked with ``…`` (a file's name and
    its folder are at the ends; the card's preview holds the whole of a title)."""
    line = "".join(f"\\x{ord(ch):02x}" if ord(ch) < 32 or ord(ch) == 127 else ch for ch in str(text)).strip()
    if len(line) <= limit:
        return line
    head = limit // 2
    return f"{line[:head]}…{line[-(limit - head - 1):]}"


def _signable(payload: dict) -> bool:
    from .mediation import MAX_CANONICAL_BYTES, canonical_json

    try:
        # One level down, as the queue signs it (``TaskQueue._task_binding``).
        return len(canonical_json({"payload": payload})) <= MAX_CANONICAL_BYTES - _SIGNED_FIELDS_BYTES
    except ValueError:
        return False


def enqueue(orch: Any, kind: str, *, title: str, payload: dict, preview: dict, private: bool = False) -> dict:
    """Queue the owner's request for a human decision: ``{"pending": task id}``, or
    ``{"refused": reason}`` (``unknown_kind``, ``approval_queue_unavailable``,
    ``approval_queue_refused``, with a ``detail`` when the Action Kernel denied it; under
    ``enforce`` also ``request_cannot_be_signed`` with one) — never a write. A *private* card is not pushed to a channel."""
    if kind not in kinds():
        return {"refused": "unknown_kind"}
    from .mediation import CANNOT_BE_SIGNED
    from .queue import HubRestartActive, HubRestartReplay, HubUpdateActive, KernelRefused

    worker = getattr(orch, "autonomy", None) if orch is not None else None
    govern = getattr(worker, "govern_enqueue", None)
    if not callable(govern):
        return {"refused": "approval_queue_unavailable"}
    card = {**payload, "risk_tier": RISK_TIER, "reversible": False, "preview": preview}
    if getattr(getattr(worker, "queue", None), "mediation_mode", "off") == "enforce" and not _signable(card):
        logger.warning("a %s request does not fit on a signed card", kind)
        return {"refused": "request_cannot_be_signed", "detail": CANNOT_BE_SIGNED}
    try:
        task_id = govern(
            agent="owner", kind=kind, title=card_title(title), payload=card,
            risk_tier=RISK_TIER, autonomy_level="ask", origin="manual",
            # Keep reviewed private memory IDs in the local decision inbox.
            **({"attention_mode": "none"} if private or kind == "memory.forget" else {}),
        )
    except HubUpdateActive:
        # A different signed update card already owns the durable singleton.
        # Never return its task ID as though it were this request's payload.
        return {"refused": "update_in_progress"}
    except HubRestartActive:
        return {"refused": "restart_in_progress"}
    except HubRestartReplay:
        return {"refused": "restart_request_seen"}
    except KernelRefused as exc:
        logger.warning("the Action Kernel refused a %s request (%s)", kind, exc.kernel_reason)
        return {"refused": KernelRefused.REASON, "detail": str(exc)}
    except Exception as exc:  # noqa: BLE001 — TaskQueueError (mediation), a store error: never write
        logger.warning("the approval queue refused a %s request (%s)", kind, type(exc).__name__)
        return {"refused": "approval_queue_refused"}
    return {"pending": int(task_id)}


#: How many waiting tasks of one kind :func:`pending` returns at most.
PENDING_MAX = 1000


def pending(orch: Any, kind: str) -> list[Any]:
    """The tasks of ``kind`` waiting for a human decision, oldest first; none when there is
    no queue to ask (H262 review: the settings route never queues a second identical card,
    and the state route names the waiting one). The queue is asked for that kind only
    (review round 2, N7), so other kinds waiting in any number never hide one."""
    worker = getattr(orch, "autonomy", None) if orch is not None else None
    lister = getattr(getattr(worker, "queue", None), "pending_decisions", None)
    if not callable(lister):
        return []
    try:
        try:
            found = lister(kind=kind, limit=PENDING_MAX)
        except TypeError:                     # a queue without the kind filter: every page
            found = lister(limit=10**9)
        return [task for task in found if getattr(task, "kind", None) == kind]
    except Exception:  # noqa: BLE001 — a queue that cannot answer holds nothing we can merge
        logger.warning("the approval queue could not list the waiting %s tasks", kind, exc_info=True)
        return []


def held_here(task: Any) -> str | None:
    """Why this process's worker must not claim ``task`` (it stays APPROVED for a worker
    in another process), or None. H010 review r6: an accepted ``backup.restore`` is left
    for the hub, the one process that can restart itself to apply it."""
    hold = BUILTIN_HOLDS.get(str(getattr(task, "kind", "") or ""))
    if hold is None:
        return None
    try:
        reason = getattr(importlib.import_module(hold[0]), hold[1])(task)
    except Exception:  # noqa: BLE001 — a broken probe never strands the task: the apply rechecks
        logger.warning("could not tell whether %s belongs to another process", hold[0], exc_info=True)
        return None
    return str(reason) if reason else None


async def execute(task: Any, *, orch: Any) -> dict:
    """Apply an approved task of a registered kind — only on a human's accept or edit."""
    kind = str(getattr(task, "kind", "") or "")
    apply = _apply_for(kind)
    if apply is None:
        return {"status": "refused", "reason": "unknown_kind"}
    decided_by = str(getattr(task, "decided_by", "") or "").strip().lower()
    decision = str(getattr(task, "decision", "") or "").strip().lower()
    if decided_by in MACHINE_DECIDERS:
        return {"status": "refused", "reason": "human_decision_required"}
    if decision not in HUMAN_DECISIONS:
        return {"status": "refused", "reason": "decision_not_approval"}
    if not isinstance(getattr(task, "payload", None), Mapping):
        return {"status": "refused", "reason": "payload_required"}
    try:
        return await apply(task, orch)
    except Exception:
        logger.exception("applying the approved %s task failed", kind)
        return {"status": "failed", "reason": "apply_failed"}


__all__ = ["HUMAN_DECISIONS", "MACHINE_DECIDERS", "RISK_TIER", "TITLE_MAX", "card_title", "enqueue", "execute", "held_here", "kinds", "pending", "register"]

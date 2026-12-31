"""Autonomy / Proactive-Cortex endpoints — extracted from web.py (CLN-3).

Covers the autonomy surface in two address spaces:

* `/api/autonomy/*` — dry-run preview (H12.5), escalation routing (H12.11),
  per-task preview, and the governed outbound-call request (H12.22).
* `/autonomy/*` — the admin proactive-cortex console (H6.x / H12.1): task list,
  queue status, OS-observer state, task submit/decision, morning brief / evening
  retro, global autonomy mode, autonomy-raise suggestions, and the reversible vs
  irreversible approval queue.

Orchestrator-only: each handler reads its subsystem off the live orchestrator
(`orch.autonomy` / `orch.autonomy_queue` / `orch.observer` / `orch.autonomy_prefs`
/ `orch.call_broker`) via `get_orch()`, with no web-module globals. The
`_approval_projection(task)` is the autonomy-local task/rollback projection shared by
the task list and approval endpoint. Leaf imports (`put_category`, `TaskQueueError`,
digest builders, …) stay inline at call time as in the originals.
"""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, UTC
from typing import Annotated, Literal, Optional

from fastapi import APIRouter, Depends, Request, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agents.core.autonomy.decision_reasons import Responder, responder_scope
from agents.core.environments.sudo_password import KEEP_SECONDS
from agents.core.routers._deps import user_guard, admin_guard
from agents.core.routers._component import require_component

from agents.core.web_helpers import nocache_json, error_json, shown_json
from agents.core.app_state import get_orch

logger = logging.getLogger("jarvis.routers.autonomy")


router = APIRouter(tags=["autonomy"])


class KanbanDispatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    board: str = Field("default", pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$", max_length=64, strict=True)
    limit: int = Field(4, ge=1, le=16, strict=True)


@router.post("/api/autonomy/kanban/dispatch", dependencies=[Depends(admin_guard)])
async def autonomy_kanban_dispatch(body: KanbanDispatchBody):
    """Ask the governed dispatcher to intake ready cards from one board."""
    from agents.core.commands import Principal

    orch = get_orch()
    coordinator = getattr(orch, "_autonomy", None) if orch is not None else None
    controller = getattr(coordinator, "kanban_dispatcher", None)
    if not callable(controller):
        return nocache_json(
            {"ok": False, "status": "refused", "reason": "governed_worker_unavailable", "queued": []},
            status_code=503,
        )
    result = await controller().request(
        Principal(channel="web", admin=True), board=body.board, limit=body.limit
    )
    return nocache_json(result, status_code=200 if result.get("ok") else 503)


@router.post("/api/autonomy/preview", dependencies=[Depends(user_guard)])
async def autonomy_preview(req: Request):
    """H12.5 — dry-run preview of an action (no execution). Body: a task dict."""
    from agents.core.autonomy.dry_run import preview_task
    try:
        body = await req.json()
    except Exception:
        body = {}
    if not (body or {}).get("kind") and not (body or {}).get("title"):
        return JSONResponse({"error": "task with kind/title required"}, status_code=400)
    return shown_json(preview_task(body))


@router.get("/api/autonomy/escalation/targets")
async def escalation_targets():
    """H12.11 — which channels would receive an escalation (governed)."""
    from agents.core.autonomy.escalation import EscalationRouter, chosen_channels
    orch = get_orch()
    channels = getattr(orch, "channels", {}) if orch else {}
    return nocache_json({"targets": EscalationRouter(channels, allow=chosen_channels(orch)).targets(),
                         "available": sorted(channels.keys())})


@router.post("/api/autonomy/escalate", dependencies=[Depends(admin_guard)])
async def escalation_send(req: Request):
    """H12.11 — deliver an escalation to governed channels (admin)."""
    from agents.core.autonomy.escalation import EscalationRouter, chosen_channels, render_escalation
    orch = get_orch()
    channels = getattr(orch, "channels", {}) if orch else {}
    try:
        body = await req.json()
    except Exception:
        body = {}
    message = (body or {}).get("message", "")
    if not message and (body or {}).get("task"):
        message = render_escalation(body["task"])
    if not message:
        return JSONResponse({"error": "message or task required"}, status_code=400)
    router_ = EscalationRouter(channels, allow=chosen_channels(orch))
    return nocache_json(await router_.escalate(message, (body or {}).get("channels")))


def _docket_parts(text: str) -> list[str]:
    """*text* in parts of at most 400 UTF-16 units, the length at which Docket cuts a value."""
    parts, units = [""], 0
    for char in text:
        size = 2 if ord(char) > 0xFFFF else 1
        if units + size > 400:
            parts.append("")
            units = 0
        parts[-1] += char
        units += size
    return parts


def _review_media(preview: dict, task) -> None:
    """The whole path or address a media card plays, or each file a storyboard joins, in the parts
    Docket shows uncut."""
    from agents.core.creative import render_job
    from agents.core.media_approval import card_lines

    lines = render_job.card_lines(task)
    if lines:
        preview["target"] = "this computer"
        preview["summary"] = "Read which pictures and clips become one video before approving."
    elif lines := card_lines(task):
        preview["target"] = dict(lines)["device"]
        preview["summary"] = "Read what plays and where before approving."
    else:
        return
    preview["effects"] = [
        {"field": name if index == 1 else f"{name} ({index})", "value": part}
        for name, value in lines for index, part in enumerate(_docket_parts(value), 1)]


def _review_goal(preview: dict, payload: dict) -> None:
    """The whole goal card, the source of every script it runs included (H463), in the
    parts Docket shows uncut."""
    if preview["kind"] != "goal.approve":
        return
    from agents.core.autonomy.goal_contract import draft_from_payload
    from agents.core.autonomy.goal_intake import card_lines

    preview["summary"] = "Read the whole goal before approving. Its checks are fixed once you do."
    try:
        lines = card_lines(draft_from_payload(payload))
    except (ValueError, RuntimeError):      # a contract or a budget that cannot be read
        preview["effects"] = [{"field": "goal", "value": "This card cannot be read as a goal. "
                               "Approving it opens nothing."}]
        return
    blocks: list[tuple[str, str]] = []
    for line in lines:
        if line.startswith("  | ") and blocks:
            field, value = blocks[-1]
            blocks[-1] = (field, value + "\n" + line[2:])
            continue
        field, found, value = line.partition(": ")
        blocks.append((field, value) if found and len(field) <= 40 else ("note", line))
    preview["effects"] = [
        {"field": field if index == 1 else f"{field} ({index})", "value": part}
        for field, value in blocks for index, part in enumerate(_docket_parts(value), 1)]


def _review_publication(preview: dict, payload: dict) -> None:
    """Everything a skill publishing card binds (H352): the repository, each file with its
    digest, the package check and the text of the pull request, in the parts Docket shows uncut.
    A card for a UI plugin (H211) the same: where it is from, its files, what it may read and ask.
    And one for a git action (H186): the files, the message, the address and what an undo does.
    For an extension and for a source of them (H148, H356): where it is from, what it asks for, its digests."""
    card = payload.get("preview")
    if (preview["kind"] not in ("skills.publish", "skills.publish_target", "ui_plugins.install", "git.action",
                                "extensions.install", "extensions.source_add")
            or not isinstance(card, dict)):
        return
    preview["summary"] = ("Read where the plugin is from and what it may do before approving. Its files are on the UI plugins page."
                          if preview["kind"] == "ui_plugins.install" else
                          "Read what is done, and to which files and branch, before approving. It is done only while everything is as shown here."
                          if preview["kind"] == "git.action" else
                          "Read what the extension asks for and where it is from before approving. Its code was shown before this was asked."
                          if preview["kind"] == "extensions.install" else
                          "Read which extensions this repository offers before approving. " + str(card.get("notice") or "")
                          if preview["kind"] == "extensions.source_add" else "Read what goes to GitHub, and where, before approving.")
    lines: list[tuple[str, str]] = []
    for name, value in card.items():
        if name == "files" and payload.get("action") == "publish" and isinstance(payload.get("files"), list):
            value = [f"{f.get('path')} · {f.get('bytes')} bytes · SHA-256 {f.get('sha256')}"
                     for f in payload["files"] if isinstance(f, dict)]
        elif isinstance(value, dict):       # what the package asks for; "more" counts what is not listed
            value = [f"{kind.replace('_', ' ')}: " + ", ".join(
                map(str, asked) if isinstance(asked, list) else [f"{n} {what}" for what, n in asked.items()])
                for kind, asked in value.items() if isinstance(asked, (list, dict)) and asked]
        field = "file" if name == "files" else name.replace("_", " ")
        lines += [(field, str(item)) for item in (value if isinstance(value, list) else [value])
                  if item not in (None, "")]
    preview["effects"] = [
        {"field": field if index == 1 else f"{field} ({index})", "value": part}
        for field, value in lines for index, part in enumerate(_docket_parts(value), 1)]


def _tree_effects(tree: object) -> list[dict]:
    """H402: the worktree that an edit is held to, and the branch it is on now."""
    from agents.core.worktrees import tree_branch

    if not isinstance(tree, str) or not tree:
        return []
    found = tree_branch(tree)
    return [{"field": name if index == 1 else f"{name} ({index})", "value": part}
            for name, value in (("tree", tree), *((("branch", found[1]),) if found else ()))
            for index, part in enumerate(_docket_parts(value), 1)]


def _review_tool_args(preview: dict, payload: dict) -> None:
    """Keep argument details on the admin card, out of shared previews and notifications."""
    from agents.core.autonomy.dry_run import (
        agent_request,
        browser_request,
        clip_request,
        code_request,
        outgoing_message,
        script_request,
    )

    agent = agent_request({"kind": preview["kind"], "payload": payload})
    if agent is not None:
        preview["target"] = agent[0][1]
        preview["summary"] = ("Starts this program on a copy of the project. It works there by itself for up to an hour, sees nothing "
                              "else of this computer and reaches only the hosts listed here. Its changes stay on its branch.")
        preview["effects"] = [{"field": name if index == 1 else f"{name} ({index})", "value": part} for name, text in agent
                              for index, part in enumerate(_docket_parts(text), 1)]
        return
    script = script_request({"kind": preview["kind"], "payload": payload})
    if script is not None:
        preview["target"] = script[1][1]
        preview["summary"] = ("Runs this script in a closed container without network, and gives it what is listed "
                              "here. Read the script on the Skills page before approving.")
        # In parts Docket shows uncut.
        lines = [(name if index == 1 else f"{name} ({index})", part) for name, text in script
                 for index, part in enumerate(_docket_parts(text), 1)]
        preview["effects"] = [{"field": name, "value": part} for name, part in lines]
        return
    code = code_request({"kind": preview["kind"], "payload": payload})
    if code is not None:
        preview["target"] = code[0][1]
        preview["summary"] = "Runs this code in a closed container. Read the code and what your yes covers before approving."
        preview["effects"] = [{"field": name if index == 1 else f"{name} ({index})", "value": part} for name, text in code
                              for index, part in enumerate(_docket_parts(text), 1)]
        return
    clip = clip_request({"kind": preview["kind"], "payload": payload})
    if clip is not None:
        preview["target"] = clip[0][1]
        preview["summary"] = "Read the whole text and who gets it before approving."
        preview["effects"] = [{"field": name if index == 1 else f"{name} ({index})", "value": part} for name, text in clip
                              for index, part in enumerate(_docket_parts(text), 1)]
        return
    plan = browser_request({"kind": preview["kind"], "payload": payload})
    if plan is not None:
        preview["effects"] += [{"field": name if index == 1 else f"{name} ({index})", "value": part} for name, text in plan
                               for index, part in enumerate(_docket_parts(text), 1)]
        return
    message = outgoing_message({"kind": preview["kind"], "payload": payload})
    if message is not None:
        to, text = message
        preview["target"] = to
        preview["summary"] = "Read the whole message and where it goes before approving."
        preview["effects"] = [{"field": "to", "value": to}, *(
            {"field": "message" if index == 1 else f"message ({index})", "value": part}
            for index, part in enumerate(_docket_parts(text), 1))]
        return
    tool = payload.get("tool")
    args = payload.get("args")
    if tool in ("file_write", "file_delete") and preview["kind"] == f"toolrpc.{tool}" and isinstance(args, dict):
        preview["effects"] += _tree_effects(args.get("tree"))
        return
    if (tool not in ("terminal_run", "file_patch") or preview["kind"] != f"toolrpc.{tool}"
            or not isinstance(args, dict)):
        return
    from agents.core.security.scanner import SecretScanner

    scanner = SecretScanner()
    fields = {}
    review = "Review the full request before approving. In Docket, open Edit, then sign to inspect the JSON."

    def show(key: str, *, quoted: bool = False) -> None:
        value = args.get(key)
        if not isinstance(value, str):
            return
        # Docket clips values at 400 UTF-16 units. Never present a fragment as the command.
        if len(value) > 400:
            fields[key + " (hidden)"] = review
            return
        shown = repr(value) if quoted or not value.isprintable() else value
        if len(shown.encode("utf-16-le")) > 800 or scanner.redact(value) != value:
            fields[key + " (hidden)"] = review
        elif not quoted and shown != value:
            fields[key + " (escaped)"] = shown
        else:
            fields[key] = shown

    if tool == "terminal_run":
        from agents.core.child_terminal import CARD, card_facts, folder_inside

        own, inside = card_facts(payload), folder_inside(payload, args.get("cwd"))
        for key in ("target", "command") if inside is not None else ("target", "cwd", "command"):
            show(key)
        if own is not None:                  # H402: shown whole or, past what Docket shows, in parts
            named = {"sub-agent's copy": own[0], "branch": own[1], **({"folder in it": inside} if inside else {})}
            for name, value in named.items():
                fields.update((name if index == 1 else f"{name} ({index})", part)
                              for index, part in enumerate(_docket_parts(value), 1))
        from agents.core.environments import terminal_sessions

        if (line := terminal_sessions.card_facts(payload)) is not None:      # H138: whether typing is part of the yes
            fields.update({"terminal": line[0], "typed input": line[1]})
        risk = preview.get("command_risk") or {}
        minutes, port = args.get("background_minutes"), args.get("ready_port")
        goes_on = ""
        if type(minutes) is int:             # H302
            fields["background_minutes"] = minutes
            from agents.core.environments.target_config import on_this_computer

            most = args.get("background_output_mb")
            if type(most) is int:            # H588
                fields["background_output_mb"] = most
            goes_on = (f"It keeps running in the background for up to {minutes} minutes"
                       + ("" if on_this_computer(args.get("target")) else " on that machine, also while this hub is off or not connected")
                       + (f", and the hub waits for port {port} to answer" if type(port) is int else "")
                       + (f". It is ended once it printed more than {most} MB" if type(most) is int else "") + ".")
        preview["summary"] = " ".join(filter(None, (
            goes_on, CARD if own is not None else "", risk.get("summary"), "Review the command and destination. Changes may be permanent.")))
    else:
        show("tree")
        fields.update((row["field"], row["value"]) for row in _tree_effects(args.get("tree")) if row["field"] == "branch")
        show("path")
        if isinstance(args.get("patch"), str) and args["patch"].strip():
            show("patch", quoted=True)
        elif isinstance(args.get("patches"), list) and args["patches"]:
            fields["patches"] = f"{len(args['patches'])} requested. {review}"
        else:
            show("old_text", quoted=True)
            show("new_text", quoted=True)
            fields["replace_all"] = bool(args.get("replace_all"))
        preview["summary"] = "Review the requested file changes before approving."
    preview["target"] = fields.get("path") or fields.get("target") or tool
    preview["effects"] = [{"field": key, "value": value} for key, value in fields.items()]


async def _review_match(preview: dict, task, payload: dict) -> None:
    """H304: say before the yes that an edit was not found word for word, or cannot be made."""
    status = task.get("status") if isinstance(task, dict) else getattr(task, "status", None)
    args = payload.get("args")
    if preview["kind"] != "toolrpc.file_patch" or payload.get("tool") != "file_patch" or not isinstance(args, dict) or (
            getattr(status, "value", status) != "blocked"):
        return
    from agents.core.file_tools import FileTools

    try:
        said = await asyncio.to_thread(lambda: FileTools.from_env().patch_outlook(args))
    except Exception:
        logger.warning("an edit is shown without how its text was found", exc_info=True)
        return
    if said:
        preview["effects"] += [{"field": "match" if index == 1 else f"match ({index})", "value": part}
                               for index, part in enumerate(_docket_parts(said), 1)]


# Admin like every sibling autonomy read (ch05 gap 7): the preview echoes the
# queued task's real payload values (to/body/amount/command/path) via effects[].
@router.get("/api/autonomy/tasks/{task_id}/preview", dependencies=[Depends(admin_guard)])
async def autonomy_task_preview(task_id: int):
    """H12.5 — dry-run preview of a queued task by id."""
    orch, q, err = require_component("autonomy_queue", "autonomy queue not available")
    if err is not None:
        return err
    task = q.get(task_id) if hasattr(q, "get") else None
    if task is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    from agents.core.autonomy.dry_run import preview_task
    preview = preview_task(task)
    payload = task.get("payload") if isinstance(task, dict) else getattr(task, "payload", None)
    if isinstance(payload, dict):
        _review_tool_args(preview, payload)
        _review_media(preview, task)
        _review_goal(preview, payload)
        _review_publication(preview, payload)
        await _review_match(preview, task, payload)
    return nocache_json(preview)


class CallRequestBody(BaseModel):
    to: str = Field(..., max_length=40)
    message: str = Field(..., max_length=2000)
    provider: str = Field("twilio", max_length=20)
    reason: str = Field("", max_length=200)
    agent: Optional[str] = Field(None, max_length=40)


@router.post("/api/autonomy/call", dependencies=[Depends(user_guard)])
async def autonomy_call(body: CallRequestBody):
    """H12.22 — request a governed outbound call (budget-gated + approval).

    Nothing dials here; on approval the worker draws an interrupt-budget slot,
    resolves the telephony credential behind approval, and places the call via an
    injectable client (live Twilio/Telnyx = host seam)."""
    from agents.core.autonomy.call_broker import CallBroker
    orch = get_orch()
    cb = getattr(orch, "call_broker", None) if orch else None
    if cb is None:
        from agents.core.routers._component import task_intake

        cb = CallBroker(enqueue=task_intake(orch))
    result = cb.request(body.to, body.message, provider=body.provider,
                        reason=body.reason, agent=body.agent)
    return nocache_json(result, status_code=200 if result.get("ok") else 422)


# ── Autonomy / Proactive Cortex (H6.1–H6.3) ─────────────────────


class AutonomyTaskBody(BaseModel):
    agent: str
    kind: str
    title: str
    payload: Optional[dict] = None
    origin: str = "generated"
    approval_deadline_at: Optional[str] = Field(None, max_length=64, strict=True)

    @field_validator("approval_deadline_at")
    @classmethod
    def approval_deadline(cls, value):
        from agents.core.autonomy.queue import normalize_approval_deadline

        stamp = normalize_approval_deadline(value)
        if stamp is not None and datetime.fromisoformat(stamp) <= datetime.now(UTC):
            raise ValueError("approval deadline must be in the future")
        return stamp


class AutonomyDecisionBody(BaseModel):
    action: str            # accept / edit / reject / defer
    payload: Optional[dict] = None
    reason: Optional[str] = Field(None, max_length=280, strict=True)


class AutonomyConsentBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    choice: Literal['session', 'always', 'deny']
    revision: str = Field(pattern=r'^[a-f0-9]{64}$', strict=True)
    reason: Optional[str] = Field(None, max_length=280, strict=True)


class AutonomyGroupRejectBody(BaseModel):
    model_config = ConfigDict(extra='forbid')
    snapshot: str = Field(min_length=32, max_length=32, strict=True)
    member_ids: list[Annotated[int, Field(strict=True, ge=1)]] = Field(min_length=2, max_length=64)
    reason: Optional[str] = Field(None, max_length=280, strict=True)


def _task_judge(orch):
    return getattr(getattr(orch, "autonomy", None), "approval_judge", None)


def _task_judge_status(orch) -> dict:
    adapter = _task_judge(orch)
    if adapter is None:
        return {}
    status = adapter.judge_status_public()
    # Preserve the original no-judge response shape.
    return {"judge": status} if status.get("configured") else {}


def _recalled_waiting(orch) -> int:
    """H484 — how many tasks `off` returned to the inbox still wait there."""
    count = getattr(getattr(orch, "autonomy_queue", None), "recalled_waiting", None)
    try:
        return int(count()) if callable(count) else 0
    except Exception:
        return 0


#: The statuses in which a task is an approval card (it waits on the owner).
_WAITING_STATUSES = frozenset({"proposed", "blocked", "deferred"})


#: What can set a mode besides the global dial (``mode.InForce.source``).
_MODE_SOURCES = frozenset({"agent", "floor", "managed", "room", "unreadable"})


def _mode_projection(orch, task) -> dict:
    """H484 — the approval mode that applies to a waiting task's agent right now
    (``approval_mode``) and the one it was held under (``asked_under``, when recorded).
    Only a card that still waits carries them."""
    from agents.core.autonomy import mode as approval_mode

    status = getattr(task, "status", None)
    if str(getattr(status, "value", status)) not in _WAITING_STATUSES:
        return {}
    room = getattr(getattr(orch, "autonomy_queue", None), "task_room", None)
    shown = {"approval_mode": approval_mode.describe(orch, getattr(task, "agent", None),
                                                     room(task.id) if callable(room) else None)}
    # The mode in force when the task was held, and whether the mode itself is why it
    # asks — recorded by the worker at that moment. Absent for a task held another way.
    lookup = getattr(getattr(orch, "autonomy_queue", None), "ask_context", None)
    asked = lookup(task.id) if callable(lookup) else None
    if (isinstance(asked, dict) and asked.get("mode") in approval_mode.MODES
            and asked.get("global") in approval_mode.MODES):
        shown["asked_under"] = {"mode": asked["mode"],
                                "source": asked["source"] if asked.get("source") in _MODE_SOURCES else "global",
                                "global": asked["global"], "by_mode": asked.get("by_mode") is True}
    if isinstance(asked, dict) and isinstance(asked.get("delegated"), dict):
        # H400 review (M2): a sub-agent asked for this, on behalf of an agent's turn.
        from agents.core.subagents import delegation_label

        delegated = asked["delegated"]
        shown["delegated_by"] = {"spawn_id": delegated.get("spawn_id", ""),
                                 "parent": delegated.get("parent", ""),
                                 "turn": delegated.get("turn", ""),
                                 "label": delegation_label(delegated)}
    return shown


def _consent_projection(queue, task) -> dict:
    """Expose reviewed choices without private producer or owner evidence."""
    from agents.core.autonomy.terminal_consent_categories import terminal_consent_descriptions
    from agents.core.autonomy.consent_types import ConsentOffer

    lookup = getattr(queue, 'pending_consent_offer', None)
    offer = lookup(task.id) if callable(lookup) else None
    if type(offer) is not ConsentOffer:
        return {}
    descriptions = terminal_consent_descriptions()
    if any(category.key not in descriptions for category in offer.categories):
        return {}
    return {'consent_offer': {
        'revision': offer.revision, 'count': len(offer.member_ids),
        'choices': ['session', 'always', 'deny'],
        'categories': [{'description': descriptions[category.key], 'permanent': category.permanent}
                       for category in offer.categories],
    }}


@router.get("/autonomy/tasks", dependencies=[Depends(admin_guard)])
async def autonomy_list(
    status: str = None, origin: str = None, limit: int = Query(100, ge=1, le=200),
    include_learning_proposals: bool = False,
):
    """List tasks. The blocked inbox can also include learning proposals awaiting review."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    tasks = orch.autonomy_queue.list(
        status=status, origin=origin, limit=limit, include_learning_proposals=include_learning_proposals,
    )
    groups = []
    if status in (None, 'blocked'):
        visible = {task.id for task in tasks}
        groups = [group for group in orch.autonomy_queue.pending_groups()
                  if set(group['member_ids']) <= visible]
    return shown_json({"tasks": [{**_approval_projection(t, _task_judge(orch)),
                                   **_consent_projection(orch.autonomy_queue, t),
                                   **_mode_projection(orch, t)} for t in tasks], "total": len(tasks),
                         **_task_judge_status(orch), **({'groups': groups} if groups else {})})


@router.get("/autonomy/status", dependencies=[Depends(admin_guard)])
async def autonomy_status():
    """Queue stats + remaining interruption budget."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    return shown_json({
        "stats": orch.autonomy_queue.stats(),
        "interrupt_budget_remaining": orch.autonomy.budget.remaining(),
        "interrupt_budget_per_day": orch.autonomy.budget.per_day,
        "pending_decisions": [t.to_dict() for t in orch.autonomy_queue.pending_decisions()],
    })


class MediationCounts(BaseModel):
    model_config = ConfigDict(extra="forbid")

    authorized_enqueue: int = Field(strict=True, ge=0)
    governed: int = Field(strict=True, ge=0)
    refused_unmediated: int = Field(strict=True, ge=0)
    ungoverned_detected: int = Field(strict=True, ge=0)


class MediationStatus(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "hold", "enforce"]
    valid: bool
    stats: MediationCounts | None


@router.get(
    "/autonomy/mediation", dependencies=[Depends(admin_guard)], response_model=MediationStatus,
)
def autonomy_mediation_status():
    """Read the queue's verified mediation counts off the event-loop thread."""
    unavailable = {"error": "mediation status unavailable"}
    try:
        _, queue, err = require_component("autonomy_queue", unavailable["error"])
        if err is not None:
            return nocache_json(unavailable, status_code=503)
        mode = queue.mediation_mode
        if mode not in {"off", "hold", "enforce"}:
            return nocache_json(unavailable, status_code=503)

        snapshot = queue.verified_mediation_stats()
        if not isinstance(snapshot, Mapping) or type(snapshot.get("valid")) is not bool:
            return nocache_json(unavailable, status_code=503)
        if snapshot["valid"] is False:
            return nocache_json({"mode": mode, "valid": False, "stats": None})

        names = (
            "authorized_enqueue", "governed", "refused_unmediated", "ungoverned_detected",
        )
        stats = {name: snapshot[name] for name in names}
        if any(type(count) is not int or count < 0 for count in stats.values()):
            return nocache_json(unavailable, status_code=503)
        return nocache_json({"mode": mode, "valid": True, "stats": stats})
    except Exception:
        return nocache_json(unavailable, status_code=503)


@router.get("/autonomy/observer", dependencies=[Depends(admin_guard)])
async def autonomy_observer_status():
    """Proactive OS Observer state: tracked signals + currently unhealthy ones."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if not orch.observer:
        return nocache_json({"enabled": False, "reason": "observer not initialized"})
    return nocache_json({
        "enabled": bool(orch.get_setting("system.observer_enabled", True)),
        **orch.observer.status(),
    })


@router.post("/autonomy/observer/run", dependencies=[Depends(admin_guard)])
async def autonomy_observer_run():
    """Trigger one observer sample now (sample → debounce → gate → queue)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    if not orch.observer:
        return JSONResponse({"error": "observer not initialized"}, status_code=503)
    summary = await orch.observer.observe()
    return nocache_json({"ok": True, "summary": summary})


@router.post("/autonomy/tasks", dependencies=[Depends(admin_guard)])
async def autonomy_submit(body: AutonomyTaskBody, request: Request):
    """Submit a task to the autonomy worker (gated through the risk policy)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy.inbox import OwnerTaskRegistrationContext

    context = OwnerTaskRegistrationContext.from_request(await request.json())
    from agents.core.autonomy.queue import IntakeRefused, TaskApprovalExpired, intake_refusal
    try:
        task = await orch.autonomy.submit(
            agent=body.agent.strip().lower(), kind=body.kind.strip(),
            title=body.title, payload=body.payload, origin=body.origin,
            **({'grouping_context': context} if context is not None else {}),
            **({'approval_deadline_at': body.approval_deadline_at} if body.approval_deadline_at else {}),
        )
    except TaskApprovalExpired as exc:
        # Return committed durable IDs, never raw exception text or an implied approval.
        return nocache_json({"error": "approval deadline elapsed",
                             "expired_task_ids": [task.id for task in exc.batch.tasks]}, status_code=409)
    except IntakeRefused as exc:
        return nocache_json({"error": str(exc), **intake_refusal(exc)}, status_code=403)
    return shown_json({"ok": True, "task": task.to_dict()})


@router.post('/autonomy/tasks/groups/{group_id}/reject', dependencies=[Depends(admin_guard)])
async def autonomy_reject_group(group_id: str, body: AutonomyGroupRejectBody):
    orch = get_orch()
    if not orch:
        return JSONResponse({'error': 'not initialized'}, status_code=503)
    from agents.core.autonomy.queue import TaskQueueError
    try:
        with responder_scope(Responder.owner_web()):
            rejected = await orch.autonomy.reject_group(group_id, snapshot=body.snapshot,
                                                        member_ids=body.member_ids, decided_by='admin',
                                                        reason=body.reason)
    except TaskQueueError as exc:
        return error_json(exc, 409, "approval group changed")
    if rejected is None:
        return JSONResponse({'error': 'approval group changed'}, status_code=409)
    return shown_json({'ok': True, 'tasks': [task.to_dict() for task in rejected]})


@router.post("/autonomy/tasks/{task_id}/decision", dependencies=[Depends(admin_guard)])
async def autonomy_decide(task_id: int, body: AutonomyDecisionBody):
    """Resolve a blocked task (accept/edit/reject/defer)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy.approval_contract import approval_mode_refusal
    from agents.core.autonomy.queue import EditHoldsMask, TaskQueueError, decision_refusal

    action_word = body.action.strip().lower()
    if action_word == "accept":
        queue = getattr(orch, "autonomy_queue", None)
        waiting_task = queue.get(task_id) if queue is not None else None
        if (
            waiting_task is not None
            and str(getattr(waiting_task.status, "value", waiting_task.status)) in {"proposed", "blocked", "deferred"}
            and (blocked_by_mode := approval_mode_refusal(orch, waiting_task)) is not None
        ):
            return JSONResponse(
                {
                    "error": blocked_by_mode[0],
                    "detail": blocked_by_mode[0],
                    "reason": "approval_mode_blocks_execution",
                },
                status_code=409,
            )
    try:
        with responder_scope(Responder.owner_web()):
            task = await orch.autonomy.apply_decision(
                task_id, action_word, decided_by="admin", payload=body.payload,
                reason=body.reason,
            )
    except EditHoldsMask as e:
        return error_json(e, 409, EditHoldsMask.__doc__)
    except TaskQueueError as e:
        told = decision_refusal(e)
        if told is not None:
            return error_json(e, 409, told["detail"], extra={"reason": told["reason"]})
        return error_json(e, 409, "decision could not be applied")
    return shown_json({"ok": True, "task": task.to_dict()})


@router.post("/autonomy/tasks/{task_id}/sudo-password", dependencies=[Depends(admin_guard)])
async def autonomy_sudo_password(task_id: int, request: Request):
    """Hold the `sudo` password the owner typed for one waiting command (H226).

    It decides nothing. It stays in memory for two minutes at most, for this exact request, and is
    used once if the owner approves it. The answer and every refusal name no part of it."""
    from agents.core.channels.pending_owner import note_prompt

    orch = get_orch()
    held = getattr(getattr(orch, "autonomy", None), "sudo_passwords", None)
    if held is None:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    try:
        body = await request.json()
    except Exception:
        body = None
    task = orch.autonomy_queue.get(task_id)
    if task is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    if str(getattr(task.status, "value", task.status)) not in _WAITING_STATUSES or not held.asks(task):
        return JSONResponse({"error": "this request takes no password"}, status_code=409)
    try:
        held.keep(task, body.get("password") if isinstance(body, dict) else None)
    except ValueError:
        return JSONResponse({"error": "password: one line of at most 1024 characters"}, status_code=400)
    await note_prompt(orch, "sudo", "answered", session=None)
    return nocache_json({"ok": True, "keeps_seconds": int(KEEP_SECONDS)})


def _consent_admin_current(request: Request, orch) -> bool:
    """Recheck the existing admin credential policy at the queue mutation seam."""
    from agents.core.routers._deps import _web

    try:
        web = _web()
        if web is None or get_orch() is not orch:
            return False
        supplied = request.headers.get('x-admin-token', '')
        if web._admin_credential_ok(supplied):
            return True
        if supplied:   # rotated since the guard let it in: a refused secret like any other
            if web._admin_configured():
                web._refuse_row(request, "admin", "invalid", web._audit_origin(request))
        elif web._owner_session_ok(request):   # H509 owner browser session
            return True
        return (not web._admin_configured()
                and web._real_client_host(request) in web._LOCALHOSTS)
    except Exception:
        return False


@router.post("/autonomy/tasks/{task_id}/consent", dependencies=[Depends(admin_guard)])
async def autonomy_consent(task_id: int, body: AutonomyConsentBody, request: Request):
    """Resolve an exact reusable offer using the authenticated owner identity."""
    from agents.core.autonomy.consent_types import OwnerConsentActor
    from agents.core.autonomy.queue import TaskQueueError

    orch = get_orch()
    apply = getattr(getattr(orch, 'autonomy', None), 'apply_consent_decision', None)
    if orch is None or not callable(apply):
        return JSONResponse({'error': 'consent runtime not initialized'}, status_code=503)
    actor = OwnerConsentActor(
        label='admin', decided_by='admin',
        live=lambda: _consent_admin_current(request, orch),
    )
    try:
        with responder_scope(Responder.owner_web()):
            result = await apply(task_id, body.revision, choice=body.choice,
                                 actor=actor, reason=body.reason)
    except TaskQueueError as exc:
        return error_json(exc, 409, 'consent offer changed')
    if result is None:
        return JSONResponse({'error': 'consent offer changed'}, status_code=409)
    return shown_json({'ok': True, 'tasks': [task.to_dict() for task in result.tasks]})


@router.get("/autonomy/brief", dependencies=[Depends(admin_guard)])
async def autonomy_brief(kind: str = "morning"):
    """Render the morning brief or evening retro (H6.4)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy.digest import build_morning_brief, build_evening_retro
    if kind == "evening":
        text = build_evening_retro(orch.autonomy_queue)
    else:
        memory_entries = []
        try:
            from agents.core.memory.store import MemoryStore
            allmem = await MemoryStore().get_all()
            for entries in (allmem or {}).values():
                memory_entries.extend(entries)
        except Exception:
            memory_entries = []
        runtime_health = None
        try:
            from agents.core.observability.runtime_log import (
                default_log_path,
                read_runtime_health,
            )
            runtime_health = read_runtime_health(default_log_path())
        except Exception:
            runtime_health = None
        text = build_morning_brief(
            orch.autonomy_queue,
            memory_entries=memory_entries,
            runtime_health=runtime_health,
        )
    return nocache_json({"kind": kind, "text": text})


@router.get("/autonomy/mode", dependencies=[Depends(admin_guard)])
async def autonomy_get_mode():
    """Current global autonomy mode (AUTO/ASK/OFF) — the HUD AutonomyMode control."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy.mode import global_mode

    return nocache_json({"mode": global_mode(orch)})


class AutonomyModeBody(BaseModel):
    mode: str


@router.post("/autonomy/mode", dependencies=[Depends(admin_guard)])
async def autonomy_set_mode(body: AutonomyModeBody):
    """Set the global autonomy mode. Persists the setting, applies it live and records
    the change in the audit log (H484 — the same path ``/approvals`` in chat takes):
    auto = balanced; ask = side-effects wait for approval; off = nothing auto-runs
    and the proactive loop is paused."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy import mode as approval_mode

    mode = str(body.mode or "").strip().lower()
    if mode not in approval_mode.MODES:
        return JSONResponse({"error": "mode must be auto|ask|off"}, status_code=422)
    try:
        result = await asyncio.to_thread(
            approval_mode.set_global_mode, orch, mode, actor="admin", surface="api")
    except approval_mode.ModeManaged as exc:      # G1: pinned by the administrator
        return JSONResponse({"error": "managed", "detail": str(exc), "mode": approval_mode.global_mode(orch)},
                            status_code=409)
    except approval_mode.ModeNotSaved:
        return JSONResponse({"error": "mode_not_saved", "mode": approval_mode.global_mode(orch)},
                            status_code=503)
    if not result["effective"]:
        # Saved, but the settings the coordinator reads still hold the old value: the
        # live policy keeps the stricter mode until they agree. Not a success.
        return JSONResponse({"error": "mode_not_effective", "requested": result["mode"],
                             "live": result["live"], "was": result["was"],
                             "held": approval_mode.stricter(result["live"], result["mode"]) == result["live"]
                             and result["live"] != result["mode"],
                             "audited": result["audited"]}, status_code=503)
    return nocache_json({"mode": result["mode"], "ok": True, "was": result["was"],
                         "audited": result["audited"], "effective": True,
                         "looser": approval_mode.looser_overrides(orch)})


@router.get("/autonomy/policy", dependencies=[Depends(admin_guard)])
async def autonomy_get_policy():
    """Per-agent autonomy modes (HUD v3) — the global default + any per-agent overrides,
    as the policy reads them (H484: an unknown value is ``ask``, never shown raw).

    An agent absent from ``agents`` runs at the global mode; one present runs at its own
    AUTO/ASK/OFF — except under a global OFF, which no override loosens. ``looser`` names
    the agents whose override lets them ask less than the global mode. ``floor`` is the
    least the hub may ask and who set it, already applied to ``global`` and ``agents``;
    ``rooms`` the least each room asks."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy import mode as approval_mode

    return nocache_json({"global": approval_mode.global_mode(orch),
                         "agents": approval_mode.agent_modes(orch),
                         "looser": approval_mode.looser_overrides(orch),
                         "floor": approval_mode.floor_in_force(orch),
                         "rooms": approval_mode.room_modes(orch)})


class AutonomyPolicyBody(BaseModel):
    agent: str = Field(..., min_length=1, max_length=64)
    mode: str   # auto | ask | off | default (clears the override → falls back to global)


@router.post("/autonomy/policy", dependencies=[Depends(admin_guard)])
async def autonomy_set_policy(body: AutonomyPolicyBody):
    """Set (or clear) one agent's autonomy mode. ``mode=default`` removes the override
    so the agent falls back to the global mode. Persists, applies live and records the
    change in the audit log (H484 — ``autonomy.mode.set_agent_mode``)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy import mode as approval_mode

    agent = body.agent
    mode = str(body.mode or "").strip().lower()
    if mode not in (*approval_mode.MODES, "default"):
        return JSONResponse({"error": "mode must be auto|ask|off|default"}, status_code=422)
    # H484: a well-formed id of an agent this hub has (or a documented special id). An
    # override that is already stored can always be cleared, whoever it names.
    problem = approval_mode.agent_id_problem(agent) or (
        None if mode == "default" else approval_mode.roster_problem(orch, agent))
    if problem:
        return JSONResponse({"error": "invalid_agent", "detail": problem}, status_code=422)
    try:
        result = await asyncio.to_thread(
            approval_mode.set_agent_mode, orch, agent, mode, actor="admin", surface="api")
    except approval_mode.ModeManaged as exc:      # G1: pinned by the administrator
        return JSONResponse({"error": "managed", "detail": str(exc)}, status_code=409)
    except approval_mode.ModeNotSaved:
        return JSONResponse({"error": "mode_not_saved"}, status_code=503)
    if not result["effective"]:
        # Saved, but not what the agent runs (safe mode serves no looser override; or the
        # store could not be read back). Not a success: say what is in force.
        return JSONResponse({"error": "mode_not_effective", "agent": agent, "requested": result["mode"],
                             "live": approval_mode.describe(orch, agent)["effective"],
                             "agents": result["agents"], "audited": result["audited"]}, status_code=503)
    return nocache_json({"ok": True, "agent": agent, "mode": result["mode"],
                         "agents": result["agents"], "audited": result["audited"],
                         "effective": True,
                         "looser": approval_mode.looser_overrides(orch)})


@router.get("/autonomy/interrupts", dependencies=[Depends(admin_guard)])
async def autonomy_interrupts():
    """Interrupt budget — the "calm-by-the-numbers" surface (HUD v3). How many
    proactive interruptions remain today vs. the daily ceiling."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    bud = getattr(orch.autonomy, "budget", None)
    if bud is None:
        return nocache_json({"remaining": None, "per_day": None, "used": None})
    remaining, per_day = bud.remaining(), bud.per_day
    return nocache_json({"remaining": remaining, "per_day": per_day,
                         "used": max(0, per_day - remaining)})


@router.get("/autonomy/preferences/suggestions", dependencies=[Depends(admin_guard)])
async def autonomy_pref_suggestions():
    """Classes consistently approved → autonomy-raise suggestions (H6.5)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    return nocache_json({"suggestions": orch.autonomy_prefs.suggest_autonomy_raise()})


# ── H12.1: reversible / irreversible approval queue + security posture ──
# RiskTier 0-1 (read-only / reversible) are undoable; 2-3 (external /
# irreversible-or-money) are not. The HUD surfaces this so the user knows which
# pending actions can be safely auto-approved vs. which need scrutiny — the
# "anti-OpenClaw" reversibility story.


def _approval_projection(task, judge=None) -> dict:
    """Annotate a queued Task with a human-facing reversibility verdict."""
    from agents.core.autonomy.policy import RiskTier
    from agents.core.capability_manifests import manifest_for_action

    tier = int(task.risk_tier)
    reversible = tier <= int(RiskTier.REVERSIBLE)
    try:
        tier_name = RiskTier(tier).name
    except ValueError:
        tier_name = "UNKNOWN"
    d = judge.project(task) if judge is not None else task.to_dict()
    d["reversible"] = reversible
    d["tier_name"] = tier_name
    d["reversibility"] = "reversible" if reversible else "irreversible"
    from agents.core.autonomy.file_undo import kept_copy

    # What the running queue does counts, not what the environment asks for.
    mode = getattr(getattr(get_orch(), "autonomy_queue", None), "mediation_mode", None)
    kept = kept_copy(task.kind, mode if isinstance(mode, str) else None)   # the tier decides who may approve it; this, what can be taken back
    manifest = manifest_for_action(str(task.kind))
    d["capability_id"] = manifest.id if manifest is not None else None
    d["rollback"] = asdict(manifest.rollback) if manifest is not None else None
    if kept is not None:
        d["kept_copy"], d["rollback"] = kept, {"description": kept["text"]}
    from agents.core.autonomy.terminal_risk import task_risk

    risk = task_risk(task)   # H481: what the command on this card would do, in every spelling
    if risk is not None:
        d["command_risk"] = risk
    # H226: the terminal that approves this card may hand over the `sudo` password it needs.
    held = getattr(getattr(get_orch(), "autonomy", None), "sudo_passwords", None)
    if held is not None and held.asks(task):
        d["sudo_password"] = True
    return d


@router.get("/autonomy/approvals", dependencies=[Depends(admin_guard)])
async def autonomy_approvals(kind: Annotated[str | None, Query(max_length=100)] = None, postponed: bool = False):
    """Pending approvals split into reversible vs irreversible buckets (H12.1). ``kind`` asks for the
    cards of one kind only, however many others wait before them, and ``postponed`` adds the deferred
    ones, which can still be answered (H021)."""
    orch = get_orch()
    if not orch:
        return JSONResponse({"error": "not initialized"}, status_code=503)
    from agents.core.autonomy import approval_contract
    from agents.core.autonomy import mode as approval_mode
    from agents.core.autonomy.irreversible import PENDING_MAX

    pending = (orch.autonomy_queue.pending_decisions(kind=kind, postponed=postponed, limit=PENDING_MAX)
               if kind or postponed else orch.autonomy_queue.pending_decisions())
    # H484: every card says which mode applies to its agent right now (_mode_projection).
    # H654: the conversation a card was asked in, so a chat that is opened again can offer it.
    asked_in = getattr(orch.autonomy_queue, "asking_chat", None)
    annotated = [{**_approval_projection(t, _task_judge(orch)),
                  **({"asked_in_chat": asked_in(t)} if callable(asked_in) else {}),
                  **_consent_projection(orch.autonomy_queue, t),
                  **_mode_projection(orch, t)} for t in pending]
    reversible = [t for t in annotated if t["reversible"]]
    irreversible = [t for t in annotated if not t["reversible"]]
    return shown_json({
        "pending": annotated,
        "mode": approval_mode.global_mode(orch),
        "recalled_waiting": _recalled_waiting(orch),
        **_task_judge_status(orch),
        "reversible": reversible,
        "irreversible": irreversible,
        # H487: what waits as a tool card (an MCP server's question, a client's request) and
        # how the last requests of either kind were answered, one shape for both.
        **await approval_contract.inbox_rows(orch),
        "counts": {
            "total": len(annotated),
            "reversible": len(reversible),
            "irreversible": len(irreversible),
        },
    })

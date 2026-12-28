"""Distributed-mesh endpoints — extracted from web.py (CLN-3).

One cohesive router for the distributed surface: E2E device sync (`/api/sync/*`,
H12.13), mic satellites + shared-inference hub (`/api/satellites/*`, H12.8),
governed execution nodes (`/api/nodes/*`, H12.17), the governed tool-RPC surface
(`/api/toolrpc/*`, H20.1), and isolated sub-agents (`/api/subagents/*`, H20.6).

Orchestrator-only: every handler reads its subsystem off the live orchestrator
(`orch.e2e_sync` / `orch.satellite_hub` / `orch.node_mesh` / `orch.tool_rpc` /
`orch.subagents`) via `get_orch()`, with no web-module globals.
"""

import asyncio
import sqlite3

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field, StrictBool

from agents.core.routers._deps import user_guard, admin_guard
from agents.core.routers._component import component_unavailable, require_component

from agents.core.session_access import without_words
from agents.core.security.store_seal import MaskedEdit, restore_edit
from agents.core.web_helpers import nocache_json, shown_json
from agents.core.app_state import get_orch


router = APIRouter(tags=["mesh"])


@router.get("/api/sync", dependencies=[Depends(user_guard)])
async def sync_status():
    """H12.13 + H040 — E2E device-sync status, label, skill policies, and peers."""
    orch = get_orch()
    s = getattr(orch, "e2e_sync", None) if orch else None
    if s is None:
        return nocache_json({"enabled": False, "available": False, "backend": "unavailable"})
    return shown_json(await asyncio.to_thread(s.status))


class SyncPushBody(BaseModel):
    records: list[dict] = Field(default_factory=list)
    kind: str = Field("memory", max_length=40)
    sync_device_state: bool = False
    include_config: bool = True
    include_skills: bool = True


@router.post("/api/sync/push", dependencies=[Depends(user_guard)])
async def sync_push(body: SyncPushBody):
    """H12.13 + H040 — encrypt records or push declared config & enabled skills."""
    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    if body.sync_device_state:
        return nocache_json(
            await asyncio.to_thread(s.push_state, include_config=body.include_config,
                                    include_skills=body.include_skills)
        )
    return nocache_json(s.build_push(body.records, kind=body.kind))


def _stop_withdrawn(orch, pulled: dict) -> dict:
    """H619 — a skill another hub withdrew leaves the running hub too, not at the next turn only."""
    from agents.core.skills import load_check

    if pulled.get("skills_withdrawn"):
        load_check.refresh(getattr(orch, "skills", None))
    return pulled


class SyncPullBody(BaseModel):
    manifest: dict = Field(default_factory=dict)
    apply_device_state: bool = False


@router.post("/api/sync/pull", dependencies=[Depends(user_guard)])
async def sync_pull(body: SyncPullBody):
    """H12.13 + H040 — decrypt an inbound E2E manifest or pull & apply config/skills."""
    orch, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    if body.apply_device_state:
        return nocache_json(await asyncio.to_thread(
            lambda: _stop_withdrawn(orch, s.pull_state(manifest=body.manifest or None))))
    return nocache_json({"records": s.apply_pull(body.manifest)})


@router.post("/api/sync/now", dependencies=[Depends(admin_guard)])
async def sync_now():
    """H040 — bidirectional sync pass (pull remote config/skills, then push local)."""
    orch, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err

    def work():
        done = s.sync_now()
        _stop_withdrawn(orch, done.get("pull") or {})
        return done

    return nocache_json(await asyncio.to_thread(work))


class SyncDeviceLabelBody(BaseModel):
    label: str = Field(..., min_length=1, max_length=80)


@router.put("/api/sync/device", dependencies=[Depends(admin_guard)])
async def sync_set_device_label(body: SyncDeviceLabelBody):
    """H040 — set human-readable label for this device in E2E sync manifests."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return shown_json(s.set_device_label(restore_edit(s.status().get("device_label"), body.label)))
    except MaskedEdit as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=422)
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


class SyncSkillPolicyBody(BaseModel):
    enabled: bool = True


class SyncUsedSkillsBody(BaseModel):
    enabled: StrictBool


@router.put("/api/sync/used-skills", dependencies=[Depends(admin_guard)])
async def sync_set_used_skills(body: SyncUsedSkillsBody):
    """H349 — send along the skills used on this hub, without naming each one. The answer lists
    what the next push takes."""
    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    return nocache_json(await asyncio.to_thread(s.set_share_used, body.enabled))


@router.put("/api/sync/skills/{skill_name}", dependencies=[Depends(admin_guard)])
async def sync_set_skill_policy(skill_name: str, body: SyncSkillPolicyBody):
    """H040 — enable or disable cross-device sync for a specific skill slug."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return nocache_json(await asyncio.to_thread(s.set_skill_sync, skill_name, body.enabled))
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


class SyncPeerBody(BaseModel):
    peer_id: str = Field(..., min_length=1, max_length=64)
    url: str = Field(..., min_length=8, max_length=300)
    label: str = Field("", max_length=80)
    #: The other hub's user token; stored encrypted, never read back.
    token: str = Field("", max_length=4096)


@router.post("/api/sync/peers", dependencies=[Depends(admin_guard)])
async def sync_add_peer(body: SyncPeerBody):
    """H040 — register an owner peer hub URL for ciphertext manifest exchange."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return shown_json(await asyncio.to_thread(s.add_peer, body.peer_id, body.url, body.label, body.token))
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


@router.delete("/api/sync/peers/{peer_id}", dependencies=[Depends(admin_guard)])
async def sync_remove_peer(peer_id: str):
    """H040 — remove an owner peer hub from cross-device sync."""
    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    from agents.core.e2e_sync import E2ESyncError

    try:
        return nocache_json({"ok": await asyncio.to_thread(s.remove_peer, peer_id), "peer_id": peer_id})
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


# ── H345: skills offered by the owner's other hubs or an organisation ────────────

class SyncOrgBody(BaseModel):
    model_config = {"extra": "forbid"}

    name: str = Field(..., min_length=1, max_length=64)
    author: str = Field(..., min_length=1, max_length=64)
    key: str = Field(..., min_length=1, max_length=512)
    folder: str = Field("", max_length=1024)
    url: str = Field("", max_length=300)
    token: str = Field("", max_length=4096)


@router.put("/api/sync/org", dependencies=[Depends(admin_guard)])
async def sync_join_org(body: SyncOrgBody):
    """H345 — use an organisation's skill mirror (its own key; a shared folder or a hub)."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return nocache_json(await asyncio.to_thread(
            s.join_org, body.name, body.author, body.key, folder=body.folder, url=body.url, token=body.token))
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


@router.delete("/api/sync/org", dependencies=[Depends(admin_guard)])
async def sync_leave_org():
    """H345 — stop using the organisation's mirror and forget its key. Installed skills stay."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return nocache_json(await asyncio.to_thread(s.leave_org))
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


@router.put("/api/sync/org/skills/{skill_name}", dependencies=[Depends(admin_guard)])
async def sync_share_with_org(skill_name: str, body: SyncSkillPolicyBody):
    """H345 — propose one installed skill to the organisation, or stop proposing it."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return nocache_json(await asyncio.to_thread(s.share_with_org, skill_name, body.enabled))
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


@router.get("/api/sync/offers", dependencies=[Depends(admin_guard)])
async def sync_offers():
    """H345 — skills other hubs offered this one, with what was decided about each."""
    from agents.core.skills import transfer

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        rows = await asyncio.to_thread(s.inbox.rows)
    except (OSError, sqlite3.Error):
        return _inbox_unavailable()
    return nocache_json({"offers": [transfer.public(row) for row in rows]})


def _inbox_unavailable():
    return nocache_json({"ok": False, "reason": "inbox_unavailable",
                         "error": "the stored offers cannot be read on this hub"}, status_code=503)


def _offer_surface():
    orch, s, err = require_component("e2e_sync", "e2e sync unavailable")
    loader = getattr(orch, "skills", None) if err is None else None
    if err is None and loader is None:
        err = component_unavailable("skills are not available")
    return s, loader, err


@router.get("/api/sync/offers/{offer_id}", dependencies=[Depends(admin_guard)])
async def sync_offer_review(offer_id: str):
    """H345 — one offered skill as the owner reads it before deciding: every file whole, what
    it asks for, its licence and source as the sender states them, and what it would replace."""
    from agents.core.skills import transfer

    s, loader, err = _offer_surface()
    if err is not None:
        return err
    try:
        return nocache_json(await asyncio.to_thread(transfer.review, s.inbox, offer_id, s.installed_dir(), loader))
    except transfer.TransferRefused as exc:
        return nocache_json({"ok": False, "reason": exc.code, "error": exc.detail}, status_code=exc.status)
    except (OSError, sqlite3.Error):
        return _inbox_unavailable()


class SyncOfferDecisionBody(BaseModel):
    model_config = {"extra": "forbid"}

    decision: str = Field(..., pattern="^(approve|reject|reconsider)$")
    #: The address the review showed: an approval is of those bytes and no others.
    address: str = Field(..., pattern=r"^sha256:[0-9a-f]{64}$")
    #: The fingerprint of the installed skill the review showed, when it would be replaced.
    replace: str = Field("", pattern=r"^(sha256:[0-9a-f]{64})?$")


@router.post("/api/sync/offers/{offer_id}", dependencies=[Depends(admin_guard)])
async def sync_offer_decide(offer_id: str, body: SyncOfferDecisionBody):
    """H345 — approve (install through ``skill.install`` and switch on), reject (never offered
    again), or reconsider a decided one (the next pull may offer it again)."""
    from agents.core.action_origin import current_action_origin
    from agents.core.security.taint import is_untrusted_source
    from agents.core.skills import transfer

    if is_untrusted_source(current_action_origin()):
        return nocache_json({"ok": False, "reason": "untrusted_origin",
                             "error": "only the owner decides about an offered skill"}, status_code=403)

    s, loader, err = _offer_surface()
    if err is not None:
        return err
    try:
        if body.decision == "approve":
            return nocache_json(await asyncio.to_thread(
                transfer.approve, s.inbox, offer_id, body.address, skills_dir=s.installed_dir(), loader=loader,
                replace=body.replace))
        state = "rejected" if body.decision == "reject" else "forgotten"
        await asyncio.to_thread(s.inbox.decide, offer_id, body.address, state)
        return nocache_json({"ok": True, "decision": body.decision, "id": offer_id})
    except transfer.TransferRefused as exc:
        return nocache_json({"ok": False, "reason": exc.code, "error": exc.detail}, status_code=exc.status)
    except (OSError, sqlite3.Error):
        return _inbox_unavailable()


class SyncMailboxBody(BaseModel):
    manifest: dict = Field(default_factory=dict)


@router.get("/api/sync/peer/mailbox", dependencies=[Depends(user_guard)])
async def sync_peer_mailbox_list():
    """H040 — machine-to-machine ciphertext-only manifest pickup."""
    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    return nocache_json({"ok": True, "manifests": s.list_peer_manifests()})


@router.post("/api/sync/peer/mailbox", dependencies=[Depends(user_guard)])
async def sync_peer_mailbox_post(body: SyncMailboxBody):
    """H040 — machine-to-machine ciphertext-only manifest deposit."""
    from agents.core.e2e_sync import E2ESyncError

    _, s, err = require_component("e2e_sync", "e2e sync unavailable")
    if err is not None:
        return err
    try:
        return nocache_json(s.accept_peer_manifest(body.manifest))
    except E2ESyncError as exc:
        return nocache_json({"ok": False, "error": str(exc)}, status_code=400)


class SatelliteRegisterBody(BaseModel):
    satellite_id: str = Field(..., max_length=80)
    meta: dict = Field(default_factory=dict)


def _paired_room(request: Request, satellite_id: str) -> bool:
    """H534: whether the owner paired this one with a key; only the owner's own page changes it."""
    rooms = getattr(request.app.state, "room_voice", None)
    return rooms is not None and rooms.is_paired(satellite_id)


def _owner_paired():
    return nocache_json({"ok": False, "error": "This is a paired room satellite. The owner changes it on the "
                                               "Support Voice page, under Room satellites."}, status_code=409)


@router.get("/api/satellites", dependencies=[Depends(user_guard)])
async def satellites_list():
    """H12.8 — registered mic satellites + shared-inference stats."""
    orch = get_orch()
    h = getattr(orch, "satellite_hub", None) if orch else None
    if h is None:
        return nocache_json({"satellites": [], "stats": {}})
    return shown_json({"satellites": h.list(), "stats": h.stats()})


@router.post("/api/satellites/register", dependencies=[Depends(user_guard)])
async def satellites_register(body: SatelliteRegisterBody, request: Request):
    """H12.8 — register a mic satellite with the shared-GPU hub."""
    _, h, err = require_component("satellite_hub", "satellite hub unavailable")
    if err is not None:
        return err
    if _paired_room(request, body.satellite_id):
        return _owner_paired()
    return shown_json({"ok": True, "satellite": h.register(body.satellite_id, body.meta)})


@router.delete("/api/satellites/{satellite_id}", dependencies=[Depends(user_guard)])
async def satellites_unregister(satellite_id: str, request: Request):
    """H12.8 — remove a satellite from the hub."""
    _, h, err = require_component("satellite_hub", "satellite hub unavailable")
    if err is not None:
        return err
    if _paired_room(request, satellite_id):
        return _owner_paired()
    return nocache_json({"ok": h.unregister(satellite_id)})


class SatelliteDispatchBody(BaseModel):
    payload: str = Field("", max_length=20000)
    kind: str = Field("transcribe", max_length=40)


@router.post("/api/satellites/{satellite_id}/dispatch", dependencies=[Depends(user_guard)])
async def satellites_dispatch(satellite_id: str, body: SatelliteDispatchBody):
    """H12.8 — forward a satellite's request to the shared inference rail."""
    _, h, err = require_component("satellite_hub", "satellite hub unavailable")
    if err is not None:
        return err
    result = await h.dispatch(satellite_id, body.payload, kind=body.kind)
    return nocache_json(result, status_code=200 if result.get("ok") else 404)


class NodeRegisterBody(BaseModel):
    node_id: str = Field(..., max_length=80)
    capabilities: list[str] = Field(default_factory=list)
    meta: dict = Field(default_factory=dict)


@router.get("/api/nodes", dependencies=[Depends(user_guard)])
async def nodes_list():
    """H12.17 — registered governed execution nodes (capabilities only, no tokens)."""
    orch = get_orch()
    h = getattr(orch, "node_mesh", None) if orch else None
    return shown_json({"nodes": h.nodes() if h is not None else []})


@router.post("/api/nodes/register", dependencies=[Depends(admin_guard)])
async def nodes_register(body: NodeRegisterBody):
    """H12.17 — register an execution node; mints a capability-scoped token (admin)."""
    _, h, err = require_component("node_mesh", "node mesh unavailable")
    if err is not None:
        return err
    from agents.core.install_identity import InstallIdentityUnavailable, UNAVAILABLE_REASON

    try:
        node = h.register_node(body.node_id, body.capabilities, body.meta)
    except InstallIdentityUnavailable:
        return nocache_json({"ok": False, "reason": UNAVAILABLE_REASON}, status_code=503)
    return shown_json({"ok": True, "node": node})


@router.delete("/api/nodes/{node_id}", dependencies=[Depends(admin_guard)])
async def nodes_unregister(node_id: str):
    """H12.17 — revoke a node and its capability token (admin)."""
    _, h, err = require_component("node_mesh", "node mesh unavailable")
    if err is not None:
        return err
    return nocache_json({"ok": h.revoke(node_id)})


class NodeDispatchBody(BaseModel):
    capability: str = Field(..., max_length=80)
    action: str = Field("", max_length=200)
    payload: dict = Field(default_factory=dict)


@router.post("/api/nodes/{node_id}/dispatch", dependencies=[Depends(user_guard)])
async def nodes_dispatch(node_id: str, body: NodeDispatchBody):
    """H12.17 — dispatch a capability-scoped action to a node (gated + approval).

    Authorized against the node's capability token + kill-switch (H17.3), then
    enqueued ask-tier; the on-device run is deferred to the node client."""
    _, h, err = require_component("node_mesh", "node mesh unavailable")
    if err is not None:
        return err
    result = h.dispatch(node_id, body.capability, body.action, body.payload)
    return nocache_json(result, status_code=200 if result.get("ok") else 422)


class ToolRPCCallBody(BaseModel):
    tool: str = Field(..., max_length=80)
    args: dict = Field(default_factory=dict)


@router.get("/api/toolrpc/tools", dependencies=[Depends(user_guard)])
async def toolrpc_tools():
    """H20.1 — tools the governed RPC surface exposes to sandboxed code."""
    orch = get_orch()
    s = getattr(orch, "tool_rpc", None) if orch else None
    return nocache_json({"tools": s.tools() if s is not None else []})


@router.post("/api/toolrpc/call", dependencies=[Depends(user_guard)])
async def toolrpc_call(body: ToolRPCCallBody):
    """H20.1 — call a tool through the governed RPC surface (allowlist + gating).

    Read-only tools return inline; gated tools return approval_required + a task
    id (they run only after approval). Mirrors what sandboxed script code does."""
    _, s, err = require_component("tool_rpc", "tool-rpc unavailable")
    if err is not None:
        return err
    result = await s.handle({"tool": body.tool, "args": body.args})
    return nocache_json(result, status_code=200 if result.get("ok") else 422)


class SubAgentSpawnBody(BaseModel):
    task: str = Field(..., max_length=4000)
    agent: str = Field("", max_length=40)
    # Typed hand-off: type/required/enum schema the child's result must satisfy.
    output_schema: dict | None = None
    # H681 — the child's own model, provider and request overrides (max_tokens,
    # temperature, extra_body); none given → autonomy.subagent_model, then the parent's.
    model: str | None = Field(None, max_length=256)
    provider: str | None = Field(None, max_length=40)
    overrides: dict | None = None
    # H608 — what this child may use at most: timeout_seconds, max_turns, max_cost_usd.
    limits: dict | None = None
    # H378 — a model chosen here passes the selection guards like any other choice.
    confirm_expensive: bool = False
    acknowledge_training: bool = False


class SubAgentBatchTask(BaseModel):
    task: str = Field(..., min_length=1, max_length=4000, pattern=r"\S")
    agent: str = Field("", max_length=40)
    output_schema: dict | None = None
    model: str | None = Field(None, max_length=256)
    provider: str | None = Field(None, max_length=40)
    overrides: dict | None = None
    limits: dict | None = None


class SubAgentBatchBody(BaseModel):
    tasks: list[SubAgentBatchTask] = Field(..., min_length=1, max_length=16)
    confirm_expensive: bool = False
    acknowledge_training: bool = False


def _invalid_selection(manager, items) -> dict | None:
    """The 422 body for the first item whose limits or selection cannot be used, checked before
    any guard asks or records anything (None when every item is valid)."""
    from agents.core.subagent_budget import limits_problem

    for index, item in enumerate(items):
        if problem := limits_problem(item.limits):
            return {"ok": False, "reason": "invalid_limits", "detail": problem,
                    **({"index": index} if len(items) > 1 else {})}
    resolve = getattr(manager, "_resolve_selection", None)
    if not callable(resolve):
        return None
    for index, item in enumerate(items):
        try:
            resolve(item.model, item.provider, item.overrides)
        except ValueError as exc:
            out = {"ok": False, "reason": "invalid_selection", "detail": str(exc)[:500]}
            if len(items) > 1:
                out["index"] = index
            return out
    return None


async def _guard_subagent_models(items, body):
    """H378 — every model a spawn names passes the selection guards before a child runs:
    409 naming what is not cleared, 503 when a required consent row could not be written,
    None to go on. A spawn that names no model is never asked (the setting it falls back
    to was guarded when it was stored)."""
    from agents.core.llm import local_fitness
    from agents.core.llm import selection_guards as sg

    choices, seen = [], set()
    for item in items:
        for choice in sg.choices_from_subagent(item.model, item.provider or ""):
            if (choice.provider, choice.model) not in seen:
                seen.add((choice.provider, choice.model))
                choices.append(choice)
    if not choices:
        return None
    await local_fitness.prepare(choices)
    try:
        findings = sg.enforce(choices, confirm_expensive=body.confirm_expensive,
                              acknowledge_training=body.acknowledge_training)
    except sg.SelectionRefused as refused:
        return nocache_json(refused.payload(), status_code=409)
    orch = get_orch()
    try:
        await asyncio.to_thread(sg.record, findings, "sub-agent", getattr(orch, "audit", None) if orch else None)
    except sg.ConsentNotRecorded as exc:
        return nocache_json({"error": "consent_not_recorded", "detail": str(exc)}, status_code=503)
    return None


# Reasons a spawn was refused at the gate (429), as opposed to a child that ran
# and failed / violated its output schema (422 — the request itself was fine).
_SPAWN_GATE_REASONS = frozenset({
    "concurrency_cap", "spawn_budget_exhausted", "recursion_depth_cap",
})


def _spawn_refusal_status(reason) -> int:
    """The status of a spawn that did not start: 409 while new spawns are stopped (the
    emergency stop, the kill switch, the owner's pause, or a state that cannot be read),
    429 at a cap, 422 otherwise (it ran and failed, or the request cannot run)."""
    from agents.core.subagents import HALT_REASONS

    if reason in HALT_REASONS:
        return 409
    return 429 if reason in _SPAWN_GATE_REASONS else 422


@router.get("/api/subagents", dependencies=[Depends(user_guard)])
async def subagents_list():
    """H20.6 — spawned sub-agents + concurrency stats."""
    orch = get_orch()
    m = getattr(orch, "subagents", None) if orch else None
    if m is None:
        return shown_json({"spawns": [], "stats": {}})
    # H435: what a sub-agent was told to do is its asker's words, and so are the shape of the
    # answer they asked for, a steer and a reason.
    out = {"spawns": without_words(m.list(), "task", "output_schema", "steers", "failure", "stop_reason",
                                   "pending_approvals", "decisions", "live_text"),
           "stats": m.stats()}
    gate_state = getattr(m, "gate_state", None)
    if callable(gate_state):
        # H400 — whether a new sub-agent would start now: the emergency stop, the kill
        # switch and the owner's pause, read off the loop.
        out["gate"] = await gate_state()
    return shown_json(out)


@router.post("/api/subagents/spawn", dependencies=[Depends(user_guard)])
async def subagents_spawn(body: SubAgentSpawnBody):
    """H20.6 — spawn an isolated sub-agent (capped; rejected past the cap)."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    invalid = _invalid_selection(m, [body])
    if invalid is not None:
        return shown_json(invalid, status_code=422)
    guarded = await _guard_subagent_models([body], body)
    if guarded is not None:
        return guarded
    result = await m.spawn(body.task, agent=body.agent, output_schema=body.output_schema,
                           model=body.model, provider=body.provider, overrides=body.overrides, limits=body.limits)
    if result.get("status") == "waiting":      # H491: it goes on once the owner has decided
        return nocache_json(result, status_code=202)
    status = 200 if result.get("ok") else _spawn_refusal_status(result.get("reason"))
    return shown_json(result, status_code=status)


@router.post("/api/subagents/batch", dependencies=[Depends(user_guard)])
async def subagents_batch(body: SubAgentBatchBody):
    """H681 — run up to 16 isolated sub-agents, within the free slots, each with its own
    optional model / provider / overrides. The answer reports every child and, when all
    of them failed because the provider does not know the model autonomy.subagent_model
    chose, one ``subagent_model_rejected`` notice naming the model, the setting and
    whether a fallback exists."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    invalid = _invalid_selection(m, body.tasks)
    if invalid is not None:
        return shown_json(invalid, status_code=422)
    guarded = await _guard_subagent_models(body.tasks, body)
    if guarded is not None:
        return guarded
    result = await m.spawn_batch([t.model_dump(exclude_none=True) for t in body.tasks])
    status = 200 if "children" in result else _spawn_refusal_status(result.get("reason"))
    return shown_json(result, status_code=status)


class SubAgentPauseBody(BaseModel):
    reason: str = Field("", max_length=200)


async def _set_spawn_pause(paused: bool, reason: str):
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    try:
        state = await m.set_paused(paused, reason=reason, actor="owner")
    except OSError as exc:
        # Nothing is claimed: the state is read again and answered as it is.
        state = await m.gate_state()
        return shown_json({"error": "pause_state_not_saved", "detail": type(exc).__name__, **state},
                            status_code=503)
    return shown_json(state)


@router.post("/api/subagents/pause", dependencies=[Depends(admin_guard)])
async def subagents_pause(body: SubAgentPauseBody | None = None):
    """H400 — pause NEW sub-agent spawns (the HTTP routes and the model's delegate_task
    alike). Running sub-agents are not touched. The pause is a file in the data root, so
    it holds across a restart; the answer is the state read back after the write."""
    return await _set_spawn_pause(True, body.reason if body is not None else "")


@router.post("/api/subagents/resume", dependencies=[Depends(admin_guard)])
async def subagents_resume():
    """H400 — lift the spawn pause. The emergency stop, when engaged, still stops new
    sub-agents: the answer's ``accepting`` says whether one would start now."""
    return await _set_spawn_pause(False, "")


class SubAgentSteerBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


def _steer_status(result: dict) -> int:
    if result.get("ok"):
        return 200
    reason = result.get("reason")
    if reason == "unknown_spawn":
        return 404
    if reason == "not_running":
        return 409
    return 422


@router.get("/api/subagents/{spawn_id}/transcript", dependencies=[Depends(admin_guard)])
async def subagents_transcript(spawn_id: str, after: int = 0, limit: int = 200):
    """G18 (H401) — a sub-agent's live transcript: its start, the tool loop's events for
    it (tool names, status, call ids, sizes — never arguments or results), steers, a
    stall and its end. Poll with ``after`` = the last ``next`` to tail a running child. H197:
    ``files`` is what it touched until now, with what became of each edit it asked for."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    found = await asyncio.to_thread(m.transcript, spawn_id, after=max(0, after), limit=limit)
    if found is None:
        return shown_json({"ok": False, "reason": "unknown_spawn", "id": spawn_id}, status_code=404)
    checkouts = getattr(getattr(get_orch(), "tool_rpc", None), "checkouts", None)
    touched = await asyncio.to_thread(m.files, spawn_id, checkouts=checkouts)
    return shown_json({**found, **(touched or {})})


@router.get("/api/subagents/history", dependencies=[Depends(admin_guard)])
async def subagents_history():
    """Read retained delegation summaries across hub boots without claiming results."""
    _, queue, err = require_component("autonomy_queue", "delegation record unavailable")
    if err is None and not hasattr(queue, "delegation_history"):
        err = component_unavailable("delegation record unavailable")
    if err is not None:
        return err
    return shown_json({"items": await asyncio.to_thread(queue.delegation_history)})


@router.get("/api/subagents/{spawn_id}/result", dependencies=[Depends(admin_guard)])
async def subagents_result(spawn_id: str):
    """G18 (H401) — the durable row of a sub-agent, its whole kept result included
    (the parent model is given at most 24 000 characters; the row keeps more). Reading
    it does not count as receiving it: delivery is the claim."""
    _, queue, err = require_component("autonomy_queue", "delegation record unavailable")
    if err is None and not hasattr(queue, "delegation_by_spawn"):
        err = component_unavailable("delegation record unavailable")
    if err is not None:
        return err
    # A delegation id (what the parent is pointed at) first, then a spawn id.
    row = await asyncio.to_thread(queue.delegation_get, spawn_id)
    if row is None:
        row = await asyncio.to_thread(queue.delegation_by_spawn, spawn_id)
    if row is None:
        return shown_json({"ok": False, "reason": "unknown_spawn", "id": spawn_id}, status_code=404)
    return shown_json(row)


@router.post("/api/subagents/completions/claim", dependencies=[Depends(admin_guard)])
async def subagents_claim():
    """G18 (H401) — receive the finished sub-agent results nobody has received yet. Each
    is handed out exactly once, whichever consumer is first (this route, the conversation
    that started it, /delegations, the model's delegate_task collect), across restarts. The
    answer of this request is the receipt; the results stay readable under ``/result``."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    rows = await m.claim_completions("http:claim")
    return shown_json({"ok": True, "claimed": len(rows), "results": rows})


@router.post("/api/subagents/{spawn_id}/resume", dependencies=[Depends(admin_guard)])
async def subagents_resume_lost(spawn_id: str):
    """H401 — run a sub-agent that a stop of the hub cut off (``lost``) once more, in the
    background and as what it was: its brief, tools, answer schema, model, limits and depth. The
    owner asks for it, because what the first run did is not known. Its result is delivered once.
    H608: also one that was stopped at its time limit or in a stall; one that is stalled and
    still running is stopped first. 404 unknown, 409 when it was not cut off, went on already,
    has not ended yet, or new sub-agents are stopped."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    result = await m.resume_lost(spawn_id, consumer="http:resume", background=True)
    if result.get("ok"):
        return shown_json(result, status_code=202)
    reason = result.get("reason")
    if reason == "unknown_spawn":
        return shown_json(result, status_code=404)
    if reason in {"not_lost", "already_resumed", "still_unwinding", "outside_agent", "agent_no_longer_here", "approval_mode_off",
                  "approval_mode_unknown", "folder_gone"}:
        return shown_json(result, status_code=409)
    return shown_json(result, status_code=503 if reason == "store_unavailable" else _spawn_refusal_status(reason))


@router.post("/api/subagents/{spawn_id}/steer", dependencies=[Depends(user_guard)])
async def subagents_steer(spawn_id: str, body: SubAgentSteerBody):
    """Steer a running sub-agent (company mode). The message is delivered to the
    child's inbox with origin=user; it is guidance, never an approval — a queue
    decision only ever comes from the inbox path (worker.apply_decision)."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    result = m.steer(spawn_id, body.message, origin="user")
    return shown_json(result, status_code=_steer_status(result))


@router.post("/api/subagents/{spawn_id}/stop", dependencies=[Depends(user_guard)])
async def subagents_stop(spawn_id: str):
    """Stop (cancel) a running sub-agent. Yields once so a child that unwinds
    immediately reports `stopped` rather than the transient `stopping`."""
    _, m, err = require_component("subagents", "sub-agents unavailable")
    if err is not None:
        return err
    result = m.stop(spawn_id, reason="operator")
    if result.get("ok"):
        await asyncio.sleep(0)
        rec = m.get(spawn_id) or {}
        result["status"] = rec.get("status", result.get("status"))
    return shown_json(result, status_code=_steer_status(result))
